"""The action log (app/engine/actions.py): a side-effecting call happens at most once, whatever
point the process dies at and however often the run is resumed.

The crash matrix: every idempotency class, killed at every point of the log, then resumed.
A, B, C and C-int end with one effect in the world (repeated under the same key, the target
or the tool deduplicates); D is never repeated, and the resume fails closed with
ActionUncertain naming where a person checks (Phase 1b Decision 2)."""

import asyncio
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.engine.actions import (
    KILL_POINTS,
    ActionUncertain,
    idempotency_key,
    is_logged,
    perform,
    request_digest,
    verify_hint,
)
from app.engine.context import Deps
from app.tools.classes import ToolClass
from tests.conftest import make_settings, needs_db

HINT = "Look in {channel} for a message around {time} starting “{start}”."
CLASSES = {
    "natural": ToolClass("internal", "natural", "R", True),
    "keyed": ToolClass("external", "keyed", "X", True),
    "lookup": ToolClass("external", "lookup", "X", True),
    "lookup_internal": ToolClass("internal", "lookup_internal", "R", True),
    "none": ToolClass("external", "none", "X", True, HINT),
}
ARGS = {"channel": "#close", "text": "Payment run approved"}


class Crash(Exception):
    """Stands for the process dying at a kill point."""


class Target:
    """The world a call acts on, behaving as its class says it does.

    natural: setting a value (the end state is the same however often);
    keyed: the target ignores a key it has seen; lookup / lookup_internal: the tool looks for
    its key marker before creating; none: every call creates another one."""

    def __init__(self, idempotency: str) -> None:
        self.idempotency = idempotency
        self.calls = 0
        self.effects: list[str] = []

    async def execute(self, key: str) -> dict[str, Any]:
        self.calls += 1
        await asyncio.sleep(0)
        if self.idempotency == "none" or key not in self.effects:
            self.effects.append(key)
        return {"ok": True, "id": f"item-{len(self.effects)}"}


def crash_at(point: str) -> Callable[[str], None]:
    def fault(at: str) -> None:
        if at == point:
            raise Crash(at)

    return fault


@pytest.fixture
async def world(seed):
    ann = await seed.person("Ann")
    agent = await seed.agent(ann["org"], "Close checker")
    run_id = await seed.run(ann["org"], agent, status="running")
    sessions = async_sessionmaker(seed.engine, expire_on_commit=False)
    async with httpx.AsyncClient() as http:

        def deps(fault: Callable[[str], None] | None = None) -> Deps:
            return Deps(sessions, http, make_settings(), fault=fault)

        yield {"deps": deps, "run": run_id, "org": ann["org"], "seed": seed}


async def call(world: dict, target: Target, *, fault=None, call_id: str = "call-1", **kw: Any):
    return await perform(
        world["deps"](fault),
        run_id=world["run"],
        org_id=world["org"],
        tool_id="post_message",
        label="Posting to #close",
        call_id=call_id,
        args=ARGS,
        execute=target.execute,
        klass=CLASSES[target.idempotency],
        **kw,
    )


async def state(world: dict, call_id: str = "call-1") -> str | None:
    rows = await world["seed"].sql(
        "select state from action_log where idempotency_key = :k", k=idempotency_key(world["run"], call_id)
    )
    return rows[0][0] if rows else None


# --- the crash matrix --------------------------------------------------------------------

MATRIX = [pytest.param(klass, point, id=f"{klass}-{point}") for klass in CLASSES for point in KILL_POINTS]


@needs_db
@pytest.mark.parametrize(("klass", "point"), MATRIX)
async def test_a_crash_at_any_point_leaves_at_most_one_effect(world, klass, point):
    target = Target(klass)
    with pytest.raises(Crash):
        await call(world, target, fault=crash_at(point))

    ran_before_crash = point in ("after_execute", "after_done")
    assert target.calls == (1 if ran_before_crash else 0)

    if klass == "none" and point in ("after_intended", "after_execute"):
        # Started, outcome unknown, cannot be repeated: the run fails closed, every time.
        for _ in range(2):
            with pytest.raises(ActionUncertain) as e:
                await call(world, target)
            assert "Posting to #close may already have been carried out" in str(e.value)
            assert "Look in #close for a message around" in str(e.value)
            assert "starting “Payment run approved”" in str(e.value)
            assert e.value.tool_id == "post_message"
            assert e.value.key == idempotency_key(world["run"], "call-1")
        assert len(target.effects) == (0 if point == "after_intended" else 1)
        assert target.calls == (0 if point == "after_intended" else 1)
        assert await state(world) == "uncertain"
        return

    done = await call(world, target)
    assert done.error is None
    assert len(target.effects) == 1, "one end-state effect"
    assert await state(world) == "done"
    if point == "after_done":
        # Recorded before the crash: answered from the log, nothing runs again.
        assert done.from_log and target.calls == 1
        assert done.told == '{"ok":true,"id":"item-1"}'
    else:
        assert not done.from_log and done.result == {"ok": True, "id": "item-1"}

    again = await call(world, target)
    assert again.from_log and again.told == done.told
    assert len(target.effects) == 1


@needs_db
async def test_a_call_that_ran_is_answered_from_the_log(world):
    target = Target("none")
    first = await call(world, target)
    assert (first.from_log, first.told, target.calls) == (False, '{"ok":true,"id":"item-1"}', 1)
    again = await call(world, target)
    assert (again.from_log, again.told, target.calls) == (True, first.told, 1)
    other = await call(world, target, call_id="call-2")
    assert not other.from_log and target.calls == 2, "another call id is another action"


@needs_db
async def test_a_failure_is_recorded_and_not_repeated(world):
    calls = 0

    async def refuse(key: str) -> Any:
        nonlocal calls
        calls += 1
        raise RuntimeError("channel_not_found")

    common = {
        "run_id": world["run"],
        "org_id": world["org"],
        "tool_id": "post_message",
        "label": "Posting",
        "call_id": "c",
        "args": ARGS,
        "execute": refuse,
    }
    failed = await perform(world["deps"](), **common)
    assert (failed.error, failed.told, failed.from_log) == ("channel_not_found", None, False)
    again = await perform(world["deps"](), **common)
    assert (again.error, again.from_log, calls) == ("channel_not_found", True, 1)
    assert await state(world, "c") == "failed"


@needs_db
async def test_a_person_saying_it_did_not_happen_lets_it_run_once_more(world):
    target = Target("none")
    with pytest.raises(Crash):
        await call(world, target, fault=crash_at("after_intended"))
    with pytest.raises(ActionUncertain):
        await call(world, target)

    key = idempotency_key(world["run"], "call-1")
    await world["seed"].sql("update action_log set state = 'confirmed_not_done' where idempotency_key = :k", k=key)
    ran = await call(world, target)
    assert (ran.from_log, len(target.effects), await state(world)) == (False, 1, "done")
    assert (await call(world, target)).from_log


@needs_db
async def test_a_person_saying_it_happened_answers_from_the_log(world):
    target = Target("none")
    with pytest.raises(Crash):
        await call(world, target, fault=crash_at("after_execute"))
    key = idempotency_key(world["run"], "call-1")
    await world["seed"].sql("update action_log set state = 'confirmed_done' where idempotency_key = :k", k=key)
    answered = await call(world, target)
    assert (answered.from_log, answered.told, target.calls) == (True, None, 1)


@needs_db
async def test_two_processes_on_one_call_carry_it_out_once(world):
    target = Target("none")
    got = await asyncio.gather(call(world, target), call(world, target), return_exceptions=True)
    assert len(target.effects) == 1
    ran = [g for g in got if not isinstance(g, BaseException) and not g.from_log]
    assert len(ran) == 1, got
    others = [g for g in got if not any(g is r for r in ran)]
    assert all(isinstance(g, ActionUncertain) or g.from_log for g in others), got
    rows = await world["seed"].sql("select count(*) from action_log where run_id = cast(:r as uuid)", r=world["run"])
    assert rows[0][0] == 1


@needs_db
async def test_the_log_keeps_a_digest_not_the_arguments(world):
    await call(world, Target("natural"))
    rows = await world["seed"].sql(
        "select tool, tool_call_id, request_digest, result_ref from action_log where run_id = cast(:r as uuid)",
        r=world["run"],
    )
    tool, call_id, digest, told = rows[0]
    assert (tool, call_id, digest) == ("post_message", "call-1", request_digest(ARGS))
    assert "Payment run approved" not in digest
    assert told == '{"ok":true,"id":"item-1"}'


@needs_db
async def test_the_hint_is_redacted(world):
    target = Target("none")
    with pytest.raises(Crash):
        await call(world, target, fault=crash_at("after_execute"))
    with pytest.raises(ActionUncertain) as e:
        await call(world, target, redact=lambda s: s.replace("Payment run approved", "[withheld]"))
    assert "[withheld]" in str(e.value) and "Payment run approved" not in str(e.value)


# --- pure helpers ------------------------------------------------------------------------


def test_the_key_is_stable_and_names_the_run_and_call():
    k = idempotency_key("run-1", "call-1")
    assert k == idempotency_key("run-1", "call-1")
    assert len(k) == 32 and int(k, 16) >= 0
    assert k != idempotency_key("run-1", "call-2") != idempotency_key("run-2", "call-1")


def test_the_digest_ignores_key_order():
    assert request_digest({"a": 1, "b": 2}) == request_digest({"b": 2, "a": 1})
    assert request_digest({"a": 1}) != request_digest({"a": 2})


def test_which_calls_are_logged():
    assert not is_logged("web_search", {"query": "x"})
    assert not is_logged("query_files", {"sql": "select 1"})
    assert is_logged("query_files", {"sql": "select 1", "save_as": "totals"})
    assert is_logged("write_file", {"name": "a.md"})
    assert is_logged("post_message", ARGS)
    assert is_logged("mcp__someone__do_thing", {}), "an unrated tool is logged"


def test_the_hint_is_filled_from_the_arguments():
    at = "2026-12-10 09:00"
    assert verify_hint("post_message", ARGS, at) == (
        "Look in #close for a message around 2026-12-10 09:00 starting “Payment run approved”."
    )
    assert verify_hint("send_email", {"to": ["a@example.test"]}, at) == (
        "Check the recipients' inboxes or your sent mail for the subject (not recorded) around 2026-12-10 09:00."
    )
    long = "x" * 200
    assert verify_hint("post_message", {"channel": "#c", "text": long}, at).count("x") == 80
    assert verify_hint("web_search", {"query": "x"}, at) == ""
    assert verify_hint("mcp__someone__do_thing", {}, at) == (
        "Check the system this tool acts on for its effect around 2026-12-10 09:00."
    )
