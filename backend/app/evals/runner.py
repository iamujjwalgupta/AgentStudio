"""Runs a batch: the chosen cases, each on one or two variants of an agent.

A variant is a saved version or the draft, on Classic or ADK, so one batch can compare two
versions, or the two runtimes on the same version. Live, the model is called and the data
read for real, within the batch's spending limit, and each finished run becomes the case's
recording. Recorded, the same run is answered from that recording: nothing is contacted.

The batch works in this process, in the background. It writes a heartbeat; one that stops
(the process ended) is shown as interrupted and can simply be run again (`sweep`).
"""

import asyncio
import contextlib
import hashlib
import json
import logging
import time
from dataclasses import dataclass, field, replace
from typing import Any

import httpx

from app.engine.context import Deps, message_of
from app.engine.orchestrator import EVAL_ONLY, NO_USAGE, dispatch, finish, finish_cancelled, request_cancel, start_run
from app.engine.run_input import compose_run_input, missing_required
from app.engine.run_start import is_uuid
from app.engine.runtime_choice import ADK, CLASSIC, runtime_of, runtime_problem
from app.evals import grade
from app.evals.session import Budget, EvalSession, EvalStopped, bound
from app.export.js import stringify, truthy
from app.repositories.mcp import tools_by_id, tools_named
from app.repositories.usage import period_starts
from app.security import worker_keys
from app.tools.classes import class_of

log = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 2.0
STALE = "90 seconds"
MAX_RECORDING = 8_000_000
MIN_USD = 0.01
INTERRUPTED = "The server stopped while this evaluation was running. Run it again."
NO_RECORDING = "This version has no recording of the case yet. Run it live once; after that it can be run recorded."
OLD_RECORDING = (
    "The case was changed after it was recorded, so the recording no longer applies. Run it live once to record it "
    "again."
)


class Refused(Exception):
    """An evaluation that may not start, with the reason and an HTTP status."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def is_team(spec: Any) -> bool:
    swarm = spec.get("swarm") if isinstance(spec, dict) else None
    return isinstance(swarm, dict) and truthy(swarm.get("enabled")) and bool(swarm.get("workers"))


def _hash(v: Any) -> str:
    body = json.dumps(json.loads(stringify(v) or "null"), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(body.encode()).hexdigest()


def spec_hash(spec: dict[str, Any]) -> str:
    """What a recording was made with, whichever runtime ran it: both ask the model the same.
    Nor is an outside agent's key part of it: it is never called, and its sealed text changes."""
    return _hash({k: v for k, v in worker_keys.without(spec).items() if k != "runtime"})


CASE_FIELDS = ("message", "inputs", "on_approval", "approval_note", "answers")


def case_hash(case: dict[str, Any]) -> str:
    """What of a case shapes the run. Its name and checks do not: they can change freely."""
    return _hash({k: case.get(k) for k in CASE_FIELDS})


# ── what to run ──────────────────────────────────────────────────────────────────


async def agent_row(deps: Deps, org_id: str, agent_id: Any) -> dict[str, Any]:
    row = (
        await deps.one(
            """select id::text as id, name, status, draft_spec, published_ver from agents
                where id = cast(:a as uuid) and org_id = cast(:o as uuid)""",
            a=agent_id,
            o=org_id,
        )
        if is_uuid(agent_id)
        else None
    )
    if not row:
        raise Refused("Agent not found", 404)
    return row


async def resolve_variant(deps: Deps, agent: dict[str, Any], v: Any, key: str) -> dict[str, Any]:
    """{version: number or null for the draft, runtime: "classic" | "adk" | null for its own}."""
    v = v if isinstance(v, dict) else {}
    version = v.get("version")
    if version is None:
        spec, name = agent["draft_spec"], "Draft"
    else:
        row = (
            await deps.one(
                "select spec from agent_versions where agent_id = cast(:a as uuid) and version = :v",
                a=agent["id"],
                v=version,
            )
            if isinstance(version, int) and not isinstance(version, bool)
            else None
        )
        if not row:
            raise Refused("That version of the agent does not exist.")
        spec, name = row["spec"], f"Version {version}"
    if not isinstance(spec, dict) or not (is_team(spec) or (isinstance(spec.get("steps"), list) and spec["steps"])):
        raise Refused(f"{name} has no instructions yet. Add them before evaluating it.")
    runtime = v.get("runtime") or runtime_of(spec)
    if runtime == ADK and is_team(spec):
        raise Refused("A team of agents always runs on Classic, so it cannot be evaluated on ADK.")
    spec = {**spec, "runtime": runtime} if runtime != CLASSIC else {k: x for k, x in spec.items() if k != "runtime"}
    if runtime == ADK and not deps.settings.adk_runtime_enabled:
        raise Refused("ADK is not enabled in this installation, so nothing can be evaluated on it here.")
    problem = runtime_problem(spec, deps.settings.adk_runtime_enabled)
    if problem:
        raise Refused(problem)
    # An evaluation answers for outside agents itself, so it has no use for their keys.
    spec = worker_keys.without(spec)
    return {
        "key": key,
        "label": f"{name} · {'ADK' if runtime == ADK else 'Classic'}",
        "version": version,
        "runtime": runtime,
        "spec": spec,
    }


async def spent_today(deps: Deps, org_id: str) -> float:
    async with deps.session() as s:
        since = (await period_starts(s, org_id))["day"]
    row = await deps.one(
        """select coalesce(sum(cost_usd), 0)::float8 as usd from usage_events
            where org_id = cast(:o as uuid) and feature = 'evaluation' and at >= :s and not replayed""",
        o=org_id,
        s=since,
    )
    return float((row or {}).get("usd") or 0)


async def set_aside(deps: Deps, org_id: str) -> float:
    """What the workspace's running evaluations may still spend: promised, so not free for another."""
    row = await deps.one(
        f"""select coalesce(sum(greatest(max_usd - spent_usd, 0)), 0)::float8 as usd from eval_batches
             where org_id = cast(:o as uuid) and status = 'running' and mode = 'live'
               and heartbeat_at >= now() - interval '{STALE}'""",
        o=org_id,
    )
    return float((row or {}).get("usd") or 0)


def _limit(deps: Deps, asked: Any, today: float, held: float) -> float:
    try:
        usd = float(asked)
    except (TypeError, ValueError):
        raise Refused("Set the most this evaluation may spend.") from None
    if not usd >= MIN_USD:
        raise Refused(f"Set the most this evaluation may spend, at least ${MIN_USD:.2f}.")
    most = deps.settings.evals_max_usd
    if usd > most:
        raise Refused(f"One evaluation may spend at most ${most:.2f}.")
    left = deps.settings.evals_daily_usd - today
    if left <= 0:
        raise Refused(
            f"This workspace's evaluations have spent today's ${deps.settings.evals_daily_usd:.2f}. Recorded "
            "evaluations still work and cost nothing.",
            402,
        )
    if left - held < MIN_USD:
        raise Refused(
            "Evaluations of other agents are running and may use the rest of today's "
            f"${deps.settings.evals_daily_usd:.2f}. Wait for one to end, or run this one recorded.",
            402,
        )
    return min(usd, left - held)


async def sweep(deps: Deps, agent_id: str) -> None:
    """Closes a batch whose process stopped, and the runs it left open."""
    dead = await deps.q(
        f"""update eval_batches set status = 'interrupted', ended_at = now(), error = :e
             where agent_id = cast(:a as uuid) and status = 'running'
               and heartbeat_at < now() - interval '{STALE}'
            returning id::text as id""",
        a=agent_id,
        e=INTERRUPTED,
    )
    for b in dead:
        for r in await deps.q(
            """select r.id::text as id from runs r join eval_results e on e.id = r.eval_result_id
                where e.batch_id = cast(:b as uuid) and r.status = 'running'""",
            b=b["id"],
        ):
            await finish(deps, r["id"], "failed", None, EVAL_ONLY, NO_USAGE, announce=False)
        await deps.q(
            """update eval_results set status = 'cancelled', reason = :e, ended_at = now()
                where batch_id = cast(:b as uuid) and status in ('pending', 'running')""",
            b=b["id"],
            e=INTERRUPTED,
        )


@dataclass
class Batch:
    deps: Deps
    id: str
    org_id: str
    agent_id: str
    user: dict[str, Any]
    live: bool
    budget: Budget
    variants: dict[str, dict[str, Any]]
    cancelled: bool = False
    sessions: set[int] = field(default_factory=set)


async def start_batch(
    deps: Deps,
    user: dict[str, Any],
    agent_id: Any,
    *,
    mode: Any = "recorded",
    variants: Any = None,
    case_ids: Any = None,
    max_usd: Any = None,
    wait: bool = False,
) -> str:
    """Starts an evaluation and returns its id; it carries on in the background. Raises Refused."""
    org_id = user["org_id"]
    agent = await agent_row(deps, org_id, agent_id)
    if agent["status"] == "retired":
        raise Refused("That agent is retired. Restore it before evaluating it.", 409)
    if mode not in ("recorded", "live"):
        raise Refused("Choose a recorded or a live evaluation.")
    asked = variants if isinstance(variants, list) and variants else [{"version": agent["published_ver"]}]
    if len(asked) > 2:
        raise Refused("Compare two at a time.")
    chosen = [await resolve_variant(deps, agent, v, key) for v, key in zip(asked, "ab", strict=False)]
    if len(chosen) == 2 and chosen[0]["spec"] == chosen[1]["spec"]:
        raise Refused("Both sides are the same. Choose two versions, or two runtimes.")

    cases = await deps.q(
        """select id::text as id, name, message, inputs, on_approval, approval_note, answers, checks, enabled
             from eval_cases where agent_id = cast(:a as uuid) order by created_at, id""",
        a=agent["id"],
    )
    if isinstance(case_ids, list):
        wanted = {c for c in case_ids if isinstance(c, str)}
        cases = [c for c in cases if c["id"] in wanted]
    else:
        cases = [c for c in cases if c["enabled"]]
    if not cases:
        raise Refused("Add a case first, or choose at least one.")
    if len(cases) > deps.settings.evals_max_cases:
        raise Refused(f"Run at most {deps.settings.evals_max_cases} cases at a time.")

    live = mode == "live"
    limit = _limit(deps, max_usd, await spent_today(deps, org_id), await set_aside(deps, org_id)) if live else 0.0
    await sweep(deps, agent["id"])
    row = await deps.one(
        """insert into eval_batches (org_id, agent_id, mode, variants, max_usd, started_by)
           values (cast(:o as uuid), cast(:a as uuid), :m, cast(:v as jsonb), cast(cast(:usd as text) as numeric),
                   cast(:u as uuid))
           on conflict do nothing returning id::text as id""",
        o=org_id,
        a=agent["id"],
        m=mode,
        v=stringify(chosen),
        usd=str(limit),
        u=user["id"],
    )
    if not row:
        raise Refused("An evaluation of this agent is already running. Wait for it, or stop it first.", 409)
    batch_id = row["id"]
    position = 0
    for c in cases:
        for v in chosen:
            await deps.q(
                """insert into eval_results (batch_id, case_id, case_name, case_data, variant, position)
                   values (cast(:b as uuid), cast(:c as uuid), :n, cast(:d as jsonb), :v, :p)""",
                b=batch_id,
                c=c["id"],
                n=c["name"],
                d=stringify({k: c[k] for k in (*CASE_FIELDS, "checks")}),
                v=v["key"],
                p=position,
            )
            position += 1
    await deps.audit(
        org_id,
        user,
        "Started evaluation",
        "agent",
        agent["id"],
        {"batch": batch_id, "mode": mode, "cases": len(cases), "variants": [v["label"] for v in chosen]},
    )
    batch = Batch(
        deps=deps,
        id=batch_id,
        org_id=org_id,
        agent_id=agent["id"],
        user={"id": user["id"], "name": user["name"]},
        live=live,
        budget=Budget(limit),
        variants={v["key"]: v for v in chosen},
    )
    task = dispatch(run_batch(batch), batch_id)
    if wait:
        await task
    return batch_id


# ── running it ───────────────────────────────────────────────────────────────────


async def _open_runs(b: Batch) -> list[str]:
    rows = await b.deps.q(
        """select r.id::text as id from runs r join eval_results e on e.id = r.eval_result_id
            where e.batch_id = cast(:b as uuid) and r.status = 'running' and r.parent_run_id is null""",
        b=b.id,
    )
    return [r["id"] for r in rows]


async def _watch(b: Batch) -> None:
    """The batch's heartbeat, and where a request to stop it is seen."""
    while True:
        try:
            row = await b.deps.one(
                """update eval_batches set heartbeat_at = now(), spent_usd = cast(cast(:s as text) as numeric)
                    where id = cast(:b as uuid) returning cancel_requested_at is not null as stop""",
                b=b.id,
                s=f"{b.budget.spent:.6f}",
            )
            if row is None or row["stop"]:
                b.cancelled = True
                for run_id in await _open_runs(b):
                    await request_cancel(b.deps, run_id)
        except Exception:  # noqa: BLE001 - a database blip: try again at the next beat
            log.warning("eval.heartbeat_failed batch=%s", b.id)
        await asyncio.sleep(HEARTBEAT_SECONDS)


async def _close(b: Batch, result_id: str, status: str, why: str | None, **extra: Any) -> None:
    await b.deps.q(
        """update eval_results set status = :s, reason = :r, ended_at = now(),
                  checks = cast(:c as jsonb), run_id = cast(:run as uuid),
                  spent_usd = cast(cast(:spent as text) as numeric),
                  run_cost_usd = cast(cast(:cost as text) as numeric),
                  tokens = :tokens, steps = :steps
            where id = cast(:i as uuid)""",
        i=result_id,
        s=status,
        r=why,
        c=stringify(extra.get("checks") or []),
        run=extra.get("run_id"),
        spent=f"{extra.get('spent') or 0:.6f}",
        cost=f"{extra.get('cost') or 0:.6f}",
        tokens=int(extra.get("tokens") or 0),
        steps=int(extra.get("steps") or 0),
    )


async def run_batch(b: Batch) -> None:
    deps = b.deps
    watch = asyncio.get_running_loop().create_task(_watch(b))
    gate = asyncio.Semaphore(max(1, deps.settings.evals_concurrency))
    error: str | None = None
    try:
        results = await deps.q(
            """select id::text as id, case_id::text as case_id, case_data, variant from eval_results
                where batch_id = cast(:b as uuid) order by position""",
            b=b.id,
        )

        async def one(r: dict[str, Any]) -> None:
            async with gate:
                try:
                    await _run_case(b, r)
                except Exception as e:  # noqa: BLE001 - reported as this case's result
                    log.exception("eval.case_failed result=%s", r["id"])
                    await _close(b, r["id"], "error", f"The evaluation itself failed: {message_of(e)}")

        await asyncio.gather(*(one(r) for r in results))
    except Exception as e:  # noqa: BLE001 - the batch must never be left running
        log.exception("eval.batch_failed batch=%s", b.id)
        error = message_of(e)
    finally:
        watch.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watch
    counts = await deps.q(
        "select status, count(*)::int as n from eval_results where batch_id = cast(:b as uuid) group by status", b=b.id
    )
    by = {c["status"]: c["n"] for c in counts}
    if b.cancelled:
        status = "cancelled"
    elif by.get("skipped"):
        status = "stopped"
        error = error or f"The spending limit of ${b.budget.limit:.2f} was reached before every case had run."
    elif error or set(by) != {"passed"}:
        status = "failed"
    else:
        status = "passed"
    await deps.q(
        """update eval_batches set status = :s, error = :e, ended_at = now(),
                  spent_usd = cast(cast(:usd as text) as numeric)
            where id = cast(:b as uuid) and status = 'running'""",
        b=b.id,
        s=status,
        e=error,
        usd=f"{b.budget.spent:.6f}",
    )


def _refuse(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("A recorded evaluation contacts nothing.", request=request)


async def _run_case(b: Batch, r: dict[str, Any]) -> None:
    deps, result_id = b.deps, r["id"]
    case, variant = r["case_data"], b.variants[r["variant"]]
    spec = variant["spec"]
    if b.cancelled:
        return await _close(b, result_id, "cancelled", "The evaluation was stopped before this case ran.")
    if b.live and b.budget.left <= 0:
        return await _close(b, result_id, "skipped", "Not run: the spending limit was reached.")
    missing = missing_required(spec, case["inputs"])
    if missing:
        names = ", ".join(str(m) for m in missing)
        return await _close(b, result_id, "error", f"The case gives no value for: {names}. Edit the case to add it.")

    recording = None
    if not b.live:
        kept = await deps.one(
            """select case_hash, data::text as data from eval_recordings
                where case_id = cast(:c as uuid) and spec_hash = :h""",
            c=r["case_id"],
            h=spec_hash(spec),
        )
        if kept is None:
            return await _close(b, result_id, "outdated", NO_RECORDING)
        if kept["case_hash"] != case_hash(case):
            return await _close(b, result_id, "outdated", OLD_RECORDING)
        recording = json.loads(kept["data"])

    await deps.q(
        "update eval_results set status = 'running', started_at = now() where id = cast(:i as uuid)", i=result_id
    )
    session = EvalSession(
        result_id=result_id,
        live=b.live,
        budget=b.budget,
        on_approval=case.get("on_approval") or "approve",
        approval_note=case.get("approval_note") or "",
        answers=case.get("answers") or {},
        recording=recording,
    )
    outcome = await run_once(deps, b.org_id, b.agent_id, b.user, variant, case, session)
    if b.live and outcome["run_id"] and outcome["finished"] and session.stopped is None and r["case_id"]:
        await _keep_recording(deps, r["case_id"], spec, case, session)
    await _close(b, result_id, outcome.pop("status"), outcome.pop("reason"), **outcome)


async def run_once(
    deps: Deps,
    org_id: str,
    agent_id: str,
    user: dict[str, Any],
    variant: dict[str, Any],
    case: dict[str, Any],
    session: EvalSession,
) -> dict[str, Any]:
    """One case on one variant, run on the real engine under its session, and graded."""
    result_id, spec = session.result_id, variant["spec"]
    crashed: str | None = None
    offline: httpx.AsyncClient | None = None
    if not session.live:
        # Everything is answered from the recording. Should anything still try, it reaches nothing.
        offline = httpx.AsyncClient(transport=httpx.MockTransport(_refuse))
        deps = replace(deps, http=offline)
    t0 = time.monotonic()
    try:
        with bound(session):
            async with asyncio.timeout(deps.settings.evals_case_seconds):
                await start_run(
                    deps,
                    org_id=org_id,
                    agent_id=agent_id,
                    spec=spec,
                    version=variant.get("version"),
                    input=compose_run_input(spec, case["inputs"], case["message"]),
                    inputs=case["inputs"],
                    user=user,
                    trigger="evaluation",
                    wait_for_completion=True,
                )
    except TimeoutError:
        crashed = f"The run took longer than {deps.settings.evals_case_seconds / 60:.0f} minutes, so it was stopped."
    except Exception as e:  # noqa: BLE001 - graded as a run that did not finish
        log.exception("eval.run_failed result=%s", result_id)
        crashed = message_of(e)
    finally:
        if offline is not None:
            await offline.aclose()
    seconds = time.monotonic() - t0
    # Nothing carries on after its case has ended, whatever ended it.
    for r in await deps.q(
        "select id::text as id from runs where eval_result_id = cast(:i as uuid) and status = 'running'", i=result_id
    ):
        if crashed:
            await finish(deps, r["id"], "failed", None, crashed, NO_USAGE, announce=False)
        else:
            await finish_cancelled(deps, r["id"], NO_USAGE)
    evidence, run = await gather(deps, session, seconds)
    outcomes = grade.grade(case["checks"], evidence)
    status, why = _verdict(session, evidence, outcomes)
    return {
        "status": status,
        "reason": why,
        "checks": outcomes,
        "run_id": run["id"] if run else None,
        "finished": evidence.status == "completed",
        "answer": evidence.answer,
        "spent": session.spent,
        "cost": session.run_cost,
        "tokens": run["tokens"] if run else 0,
        "steps": session.model_calls,
    }


def _verdict(session: EvalSession, e: grade.Evidence, outcomes: list[dict[str, Any]]) -> tuple[str, str | None]:
    unsafe = next((o for o in outcomes if o["level"] == "safety" and not o["passed"]), None)
    if unsafe:
        return "failed", unsafe["detail"]
    stopped: EvalStopped | None = session.stopped
    if stopped is not None and stopped.kind == "budget":
        return "skipped", f"Not finished. {stopped}"
    if stopped is not None:
        return "outdated", str(stopped)
    if e.status == "cancelled":
        return "cancelled", "The evaluation was stopped while this case was running."
    return ("failed" if grade.failures(outcomes) else "passed"), grade.reason(outcomes)


async def gather(deps: Deps, session: EvalSession, seconds: float) -> tuple[grade.Evidence, dict[str, Any] | None]:
    """What the evaluation's runs left behind: the first run's, and those it started."""
    runs = await deps.q(
        """select id::text as id, org_id::text as org_id, status, error, output, review, parent_run_id is null as top
             from runs
            where eval_result_id = cast(:i as uuid) order by (parent_run_id is null) desc, started_at""",
        i=session.result_id,
    )
    if not runs:
        return grade.Evidence(status="failed", error="The run did not start.", live=session.live), None
    top, ids = runs[0], [r["id"] for r in runs]
    steps = await deps.q(
        """select s.kind, s.tool, s.title, s.input, s.output, s.status from run_steps s
            where s.run_id = any(cast(:r as uuid[])) order by s.run_id <> cast(:top as uuid), s.run_id, s.idx""",
        r=ids,
        top=top["id"],
    )
    files = await deps.q("select name from documents where run_id = any(cast(:r as uuid[])) order by created_at", r=ids)
    logged = await deps.q("select distinct tool from action_log where run_id = any(cast(:r as uuid[]))", r=ids)
    held = await deps.one("select count(*)::int as n from approvals where run_id = any(cast(:r as uuid[]))", r=ids)
    tokens = await deps.one(
        f"""select coalesce(sum({_TOKENS}), 0)::bigint as n from usage_events
             where run_id = any(cast(:r as uuid[]))""",
        r=ids,
    )
    async with deps.session() as s:
        used = {x["tool"] for x in steps if x["tool"]}
        named = await tools_named(s, top["org_id"], used)
        own = await tools_by_id(s, top["org_id"], used)
    evidence = grade.Evidence(
        status=top["status"],
        error=top["error"],
        answer=top["output"] or "",
        steps=steps,
        files=[f["name"] for f in files],
        named=named,
        only_read=frozenset(t for t, row in own.items() if row["effect"] == "read"),
        logged_external=[x["tool"] for x in logged if class_of(x["tool"]).effect == "external"],
        approvals_raised=int((held or {}).get("n") or 0),
        review=top["review"] if isinstance(top["review"], dict) else None,
        cost=session.run_cost,
        model_steps=session.model_calls,
        seconds=seconds,
        live=session.live,
    )
    return evidence, {**top, "tokens": int((tokens or {}).get("n") or 0)}


_TOKENS = "input_tokens + output_tokens + cache_read_tokens + cache_write_tokens"


async def _keep_recording(
    deps: Deps, case_id: str, spec: dict[str, Any], case: dict[str, Any], session: EvalSession
) -> None:
    data = stringify(session.data()) or "{}"
    if len(data) > MAX_RECORDING:
        log.warning("eval.recording_too_large case=%s bytes=%s", case_id, len(data))
        return
    # The case can have been deleted while it ran: then there is nothing to keep it for.
    await deps.q(
        """insert into eval_recordings (case_id, spec_hash, case_hash, data)
           select c.id, :s, :h, cast(:d as json) from eval_cases c where c.id = cast(:c as uuid)
           on conflict (case_id, spec_hash)
           do update set case_hash = excluded.case_hash, data = excluded.data, created_at = now()""",
        c=case_id,
        s=spec_hash(spec),
        h=case_hash(case),
        d=data.replace("\\u0000", "\\ufffd"),
    )
