# ruff: noqa: F811 - pytest fixtures imported from the action-log tests
"""Staging drills (app/staging/drills.py): the scripted model, receipts, the drill crash, and that
none of it can be switched on in production."""

import json
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from app.engine import actions
from app.engine.orchestrator import start_run
from app.engine.recovery import recover_once
from app.staging import drills
from tests.conftest import TEST_DATABASE_URL, make_settings, needs_db
from tests.test_engine_action_log import WRITER, ws  # noqa: F401 - fixtures
from tests.test_held_actions import no_waiting  # noqa: F401 - fixtures
from tests.test_recovery import stale


def body(text: str, *, answered: bool = False, tools: tuple[str, ...] = ("write_file",)) -> dict:
    contents = [{"role": "user", "parts": [{"text": text}]}]
    if answered:
        contents += [
            {"role": "model", "parts": [{"functionCall": {"name": tools[0], "args": {}}}]},
            {"role": "user", "parts": [{"functionResponse": {"name": tools[0], "response": {}}}]},
        ]
    return {"contents": contents, "tools": [{"functionDeclarations": [{"name": t} for t in tools]}]}


def test_a_marker_is_read_from_the_run_input():
    assert drills.parse("INPUT: [drill id=ab12 kind=check crash=after_intended] please") == {
        "id": "ab12",
        "kind": "check",
        "crash": "after_intended",
    }
    assert drills.parse("no marker") is None


def test_the_script_names_the_crash_in_the_call_it_stops_at():
    part = drills.scripted(body("[drill id=ab12 kind=normal crash=after_execute]"))
    assert part["functionCall"]["name"] == "write_file"
    assert part["functionCall"]["args"]["filename"] == "drill-ab12.md"
    assert "!crash:after_execute!" in part["functionCall"]["args"]["content"]
    assert drills.scripted(body("[drill id=ab12 kind=normal]", answered=True)) == {"text": "Drill ab12 done."}

    check = drills.scripted(body("[drill id=cd34 kind=check]", tools=("post_message",)))
    assert check["functionCall"] == {"name": "post_message", "args": {"text": "drill cd34"}}


def test_a_family_passes_the_crash_to_the_child_and_not_to_the_parent():
    part = drills.scripted(body("[drill id=ef56 kind=family childcrash=after_execute]", tools=("invoke_agent",)))
    call = part["functionCall"]
    assert call["name"] == "invoke_agent" and call["args"]["agent"] == drills.CHILD
    assert "!crash:" not in json.dumps(call["args"]), "the parent's own call is not stopped"
    child = drills.scripted(body(call["args"]["input"]))
    assert "!crash:after_execute!" in child["functionCall"]["args"]["content"]


async def test_model_calls_are_scripted_and_every_other_call_is_a_receipt(tmp_path: Path):
    t = drills.DrillTransport(tmp_path, delay=0)
    async with httpx.AsyncClient(transport=t) as c:
        r = await c.post(
            "https://generativelanguage.googleapis.com/v1beta/models/x:generateContent",
            json=body("[drill id=ab12 kind=normal delay=0]"),
        )
        assert r.json()["candidates"][0]["content"]["parts"][0]["functionCall"]["name"] == "write_file"
        for _ in range(2):
            assert (await c.post("https://hooks.slack.com/services/DRILL", json={"text": "drill ab12"})).text == "ok"
    assert len(list((tmp_path / "receipts" / "ab12").iterdir())) == 2


class Ended(BaseException):
    pass


@pytest.fixture
def ended(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    codes: list[int] = []

    def exit_now(code: int) -> None:
        codes.append(code)
        raise Ended(code)

    monkeypatch.setattr(drills, "exit_now", exit_now)
    return codes


class _Deps:
    def __init__(self, fault):  # type: ignore[no-untyped-def]
        self.fault = fault


async def test_the_drill_crash_ends_the_process_once_per_call_at_its_point(tmp_path: Path, ended: list[int]):
    deps = _Deps(drills.fault_at(tmp_path))
    args = {"content": "Drill ab12. !crash:after_execute!"}
    await actions._fault(deps, "after_intended", "r1", "k1", args)  # type: ignore[arg-type]
    assert ended == [], "not its point"
    with pytest.raises(Ended):
        await actions._fault(deps, "after_execute", "r1", "k1", args)  # type: ignore[arg-type]
    assert ended == [drills.EXIT_CODE]
    await actions._fault(deps, "after_execute", "r1", "k1", args)  # type: ignore[arg-type]
    assert ended == [drills.EXIT_CODE], "carried on afterwards: not stopped again"
    await actions._fault(deps, "after_execute", "r1", "k2", {"content": "no drill"})  # type: ignore[arg-type]
    assert actions.faulting_action() is None


def test_drills_are_refused_in_production():
    with pytest.raises(ValidationError, match="refused when ENV is production"):
        make_settings(env="production", staging_drills_enabled=True)
    assert make_settings(env="staging", staging_drills_enabled=True).staging_drills_enabled


@needs_db
async def test_the_app_says_drills_are_on_and_arms_its_crash(client_for):
    from app.engine.context import Deps

    async with client_for(database_url=TEST_DATABASE_URL, staging_drills_enabled=True) as c:
        assert (await c.get("/api/health")).json()["drills"] is True
        app = c._transport.app  # type: ignore[attr-defined]
        assert Deps.of(app).fault is not None
        assert isinstance(app.state.http._transport, drills.DrillTransport)
    async with client_for(database_url=TEST_DATABASE_URL) as c:
        assert "drills" not in (await c.get("/api/health")).json()
        assert Deps.of(c._transport.app).fault is None  # type: ignore[attr-defined]


@needs_db
async def test_a_run_stopped_by_a_drill_is_carried_on_without_a_second_file(ws, ended, tmp_path: Path):  # noqa: F811
    root = Path(ws["storage"]) / "drill"
    model = drills.DrillTransport(root, delay=0)

    def deps():  # type: ignore[no-untyped-def]
        d = ws["deps"](lambda req: httpx.Response(500))
        d.http = httpx.AsyncClient(transport=model)
        d.fault = drills.fault_at(root)
        return d

    agent = await ws["seed"].agent(ws["ann"]["org"], WRITER["name"], spec=WRITER)
    with pytest.raises(Ended):
        await start_run(
            deps(),
            org_id=ws["ann"]["org"],
            agent_id=agent,
            spec=WRITER,
            version=1,
            input="[drill id=ab12 kind=normal crash=after_execute]",
            user=ws["user"],
            wait_for_completion=True,
        )
    [(run_id,)] = await ws["seed"].sql("select id::text from runs where agent_id = cast(:a as uuid)", a=agent)
    [mark] = (root / "crashes").iterdir()
    assert json.loads(mark.read_text())["run"] == run_id and mark.suffix == ".after_execute"

    await stale(ws, run_id)
    assert (await recover_once(deps()))["runs"] == {run_id: "resumed"}
    r = await ws["row"](run_id)
    assert (r["status"], r["output"]) == ("completed", "Drill ab12 done.")
    assert await ws["files"](run_id) == 1
    assert ended == [drills.EXIT_CODE], "stopped once"
