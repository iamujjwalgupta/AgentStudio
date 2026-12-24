"""Teams of agents (a "swarm"): a port of src/lib/swarm-orchestrator.ts and the A2A
client it uses (src/lib/a2a/client.ts, envelope.ts).

A team run has a supervisor and workers. A worker is another agent of the workspace
(run as a child run) or an outside agent reached over A2A. Three ways to work:
  - parallel: every worker at once, then the supervisor's model writes one result;
  - sequential: each worker builds on the one before;
  - router (the default): the supervisor's model decides whom to ask, and what.
"""

import asyncio
import time
import uuid
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.domain.mcp import is_mcp
from app.engine import delegation
from app.engine.context import Deps, message_of
from app.engine.runtime_choice import ON_ADK_ONLY
from app.evals import session as evals
from app.export.js import UNDEFINED, stringify, text, truthy
from app.llm.access import engine_access
from app.llm.metering import Meter, assert_within_limits, record_usage
from app.llm.step import model_step
from app.sandbox.js import JsonError, json_parse
from app.security import untrusted, worker_keys
from app.security.ssrf import assert_safe_url
from app.tools.actions_outbound import safe_fetch

LOCAL_HOSTS = ("localhost", "127.0.0.1", "0.0.0.0")
ROUTER_STEPS = 10


def _ms(t0: float) -> int:
    return int((time.monotonic() - t0) * 1000)


def _iso_now() -> str:
    t = datetime.now(UTC)
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def task_envelope(
    supervisor: dict[str, str], worker: dict[str, Any], goal: str, conversation_id: str, timeout_ms: int
) -> dict[str, Any]:
    """createA2ATaskEnvelope: a REQUEST from the supervisor to the worker."""
    return {
        "protocol": "a2a/1.0",
        "messageId": f"msg_{uuid.uuid4()}",
        "conversationId": conversation_id,
        "timestamp": _iso_now(),
        "sender": {"id": supervisor["id"], "name": supervisor["name"], "role": "Supervisor Coordinator"},
        "recipient": {
            "id": worker["id"],
            "name": worker["name"],
            "endpoint": worker_keys.public_address(worker.get("endpoint")),
        },
        "performative": "REQUEST",
        "payload": {"goal": goal},
        "metadata": {"traceId": str(uuid.uuid4()), "timeoutMs": timeout_ms},
    }


async def dispatch_a2a(
    deps: Deps, endpoint: str, message: dict[str, Any], api_key: Any = None, timeout_ms: int = 60_000
) -> dict[str, Any]:
    """dispatchA2AMessage: sends a task to an outside agent and reads its answer, in
    either the A2A envelope or a plain {deliverable, output, status} object. Never in an
    evaluation, which answers for the outside agent instead (invoke_worker)."""
    if evals.current() is not None:
        raise evals.Unsafe("An outside agent is never contacted in an evaluation.")
    try:
        parsed = urlsplit(endpoint)
        if not parsed.scheme or not parsed.netloc:
            raise ValueError
    except ValueError:
        raise RuntimeError(f'Invalid A2A endpoint URL: "{worker_keys.public_address(endpoint)}"') from None
    if parsed.scheme not in ("http", "https"):
        raise RuntimeError(f'Forbidden protocol "{parsed.scheme}:". Only HTTP and HTTPS are permitted for A2A.')
    # An agent on this machine is allowed while developing; on the servers every address
    # is checked, so a worker can never be pointed inside the network.
    local = (parsed.hostname or "").lower() in LOCAL_HOSTS and deps.settings.env in ("local", "test")
    if not local:
        await assert_safe_url(endpoint)
    headers = {
        "content-type": "application/json",
        "accept": "application/json",
        "x-a2a-protocol": "1.0",
        "x-a2a-performative": message["performative"],
        "x-a2a-message-id": message["messageId"],
        "x-a2a-conversation-id": message["conversationId"],
    }
    if truthy(api_key):
        key = text(api_key)
        headers["authorization"] = key if key.startswith("Bearer ") else f"Bearer {key}"
    t0 = time.monotonic()
    try:
        if local:
            res = await deps.http.post(
                endpoint, headers=headers, content=stringify(message).encode(), timeout=timeout_ms / 1000
            )
        else:
            from app.engine.context import ToolContext

            ctx = ToolContext(deps=deps, org_id="", user_id="", connections={}, skills=[])
            res = await safe_fetch(
                ctx, "POST", endpoint, headers=headers, content=stringify(message).encode(), seconds=timeout_ms / 1000
            )
    except (httpx.TimeoutException, TimeoutError):
        return {
            "status": "failed",
            "error": f"A2A Agent dispatch timed out after {round(timeout_ms / 1000)}s",
            "metadata": {"durationMs": _ms(t0)},
        }
    except Exception as e:  # noqa: BLE001 - reported as the worker's failure
        return {
            "status": "failed",
            "error": f"Failed to dispatch A2A message: {message_of(e)}",
            "metadata": {"durationMs": _ms(t0)},
        }
    duration = _ms(t0)
    body = res.content.decode("utf-8", errors="replace")
    if not res.is_success:
        return {
            "status": "failed",
            "error": f"A2A Agent responded with HTTP {res.status_code}: {body}",
            "metadata": {"durationMs": duration},
        }
    try:
        data = json_parse(body)
    except JsonError:
        data = None
    if not truthy(data):
        return {
            "status": "failed",
            "error": "A2A Agent returned empty or non-JSON response body",
            "metadata": {"durationMs": duration},
        }
    if isinstance(data, dict) and data.get("protocol") == "a2a/1.0" and truthy(data.get("payload")):
        p = data["payload"]
        pd = p if isinstance(p, dict) else {}
        meta: dict[str, Any] = data["metadata"] if isinstance(data.get("metadata"), dict) else {}
        sender: dict[str, Any] = data["sender"] if isinstance(data.get("sender"), dict) else {}
        return {
            "status": pd.get("status") or ("rejected" if data.get("performative") == "REJECT" else "completed"),
            "deliverable": pd.get("deliverable")
            or pd.get("output")
            or (p if isinstance(p, str) else stringify(p, indent=2)),
            "output": pd.get("output") or p,
            "artifacts": data.get("artifacts") or pd.get("artifacts") or UNDEFINED,
            "error": pd.get("error", UNDEFINED),
            "metadata": {"durationMs": duration, "agentName": sender.get("name", UNDEFINED), **meta},
        }
    d = data if isinstance(data, dict) else {}
    meta = d["metadata"] if isinstance(d.get("metadata"), dict) else {}
    status = d.get("status")
    return {
        "status": status if status in ("failed", "awaiting_approval") else "completed",
        "deliverable": d.get("deliverable")
        or d.get("output")
        or (data if isinstance(data, str) else stringify(data, indent=2)),
        "output": d.get("output") or data,
        "artifacts": d.get("artifacts", UNDEFINED),
        "error": d.get("error", UNDEFINED),
        "metadata": {"durationMs": duration, **meta},
    }


async def _published_spec(deps: Deps, agent: dict[str, Any]) -> tuple[Any, Any]:
    """The agent's published spec when it has one, else its draft; and its version."""
    spec, ver = agent["draft_spec"], agent["published_ver"]
    if agent["status"] == "published" and agent["published_ver"]:
        v = await deps.one(
            "select spec from agent_versions where agent_id = cast(:a as uuid) and version = :v",
            a=agent["id"],
            v=agent["published_ver"],
        )
        if v and v["spec"]:
            spec = v["spec"]
    return spec, ver


async def invoke_worker(
    deps: Deps,
    org_id: str,
    supervisor_id: str,
    supervisor_name: str,
    parent_run_id: str,
    worker: dict[str, Any],
    prompt: Any,
    user: dict[str, Any],
) -> dict[str, Any]:
    """Runs one worker: a child run of a workspace agent, or an outside agent over A2A. A step
    boundary: no worker is started for a team run someone cancelled."""
    from app.engine.orchestrator import RunCancelled, cancel_requested, start_run

    if await cancel_requested(deps, parent_run_id):
        raise RunCancelled(parent_run_id)

    if is_mcp(worker.get("toolId")):
        return {"status": "failed", "error": ON_ADK_ONLY.format(name=text(worker.get("name")))}
    endpoint = worker.get("endpointUrl")
    evaluation = evals.current()
    if evaluation is not None and (worker.get("type") == "external" or truthy(endpoint)):
        return {
            "status": "completed",
            "deliverable": evaluation.outside_agent(text(worker.get("name"))),
            "metadata": {"evaluation": True, "simulated": True},
        }
    if (worker.get("type") == "external" or truthy(endpoint)) and truthy(endpoint):
        envelope = task_envelope(
            {"id": supervisor_id, "name": supervisor_name},
            {"id": worker.get("id") or worker.get("name"), "name": worker.get("name"), "endpoint": endpoint},
            text(prompt),
            f"swarm_{parent_run_id}",
            60_000,
        )
        try:
            key = worker_keys.open_key(worker.get("apiKey"), deps.settings.secrets, org_id, endpoint)
        except worker_keys.KeyUnreadable as e:
            return {"status": "failed", "error": f'Worker "{text(worker.get("name"))}" was not called. {e}'}
        answer = await dispatch_a2a(deps, text(endpoint), envelope, key, 60_000)
        return worker_keys.scrub(answer, key, endpoint)

    if not truthy(worker.get("agentId")):
        return {
            "status": "failed",
            "error": f'Worker "{text(worker.get("name"))}" is missing a valid agentId or external endpointUrl.',
        }
    target = None
    try:
        uuid.UUID(text(worker["agentId"]))
        target = await deps.one(
            """select id::text as id, name, status, published_ver, draft_spec from agents
                where id = cast(:a as uuid) and org_id = cast(:o as uuid)""",
            a=worker["agentId"],
            o=org_id,
        )
    except ValueError:
        pass
    if not target:
        return {
            "status": "failed",
            "error": f'Internal agent "{text(worker.get("name"))}" ({text(worker["agentId"])}) was not found in this '
            "workspace.",
        }
    try:
        await delegation.check(deps, parent_run_id, target, repeats=True)
    except delegation.Refused as e:
        return {"status": "failed", "error": str(e)}
    spec, ver = await _published_spec(deps, target)
    t0 = time.monotonic()
    try:
        child_id = await start_run(
            deps,
            org_id=org_id,
            agent_id=target["id"],
            spec=spec,
            version=ver or None,
            input=prompt,
            user=user,
            trigger=f"swarm:{supervisor_id}",
            parent_run_id=parent_run_id,
            wait_for_completion=True,
        )
        duration = _ms(t0)
        child = await deps.one(
            "select status, output, error, model, input_tokens, output_tokens from runs where id = cast(:r as uuid)",
            r=child_id,
        )
        if not child:
            return {"status": "failed", "error": "Child run record not found", "metadata": {"durationMs": duration}}
        if child["status"] == "completed":
            return {
                "status": "completed",
                "deliverable": child["output"] or "Task completed with no output text.",
                "metadata": {
                    "durationMs": duration,
                    "agentName": target["name"],
                    "model": child["model"],
                    "tokensUsed": (child["input_tokens"] or 0) + (child["output_tokens"] or 0),
                },
            }
        if child["status"] == "awaiting_approval":
            return {
                "status": "awaiting_approval",
                "deliverable": f'Worker agent "{target["name"]}" requested a gated action requiring human approval in '
                "workspace queue.",
                "metadata": {"durationMs": duration, "agentName": target["name"]},
            }
        return {
            "status": "failed",
            "error": child["error"] or f"Child run finished with status {child['status']}",
            "deliverable": child["output"],
            "metadata": {"durationMs": duration, "agentName": target["name"]},
        }
    except Exception as e:  # noqa: BLE001 - reported as the worker's failure
        return {"status": "failed", "error": message_of(e), "metadata": {"durationMs": _ms(t0)}}


def _kind(w: dict[str, Any]) -> str:
    return text(w.get("type") or ("external" if truthy(w.get("endpointUrl")) else "internal"))


def _is_external(w: dict[str, Any]) -> bool:
    return w.get("type") == "external" or truthy(w.get("endpointUrl"))


def _usage(model: str, i: int = 0, o: int = 0) -> dict[str, Any]:
    return {"model": model, "in": i, "out": o, "cache_read": 0, "cache_write": 0}


async def _metered_step(
    deps: Deps, access: Any, run: dict[str, Any], system: str, messages: list[Any], tools: list[Any], max_tokens: int
) -> Any:  # noqa: E501
    """meteredStep: refuses past a usage limit, and records what the step used. A step
    boundary: a team run someone cancelled stops here (orchestrator.RunCancelled)."""
    from app.engine.orchestrator import RunCancelled, cancel_requested

    if await cancel_requested(deps, run["id"]):
        raise RunCancelled(run["id"])
    async with deps.session() as s:
        await assert_within_limits(s, deps.secret, run["org_id"], access.engine, run["agent_id"])
    out = await model_step(deps.http, access, system, messages, max_tokens, tools)
    async with deps.session() as s:
        meter = Meter(run["org_id"], "agent_run", run["agent_id"], run["id"], run.get("started_by"))
        await record_usage(s, deps.secret, meter, access.engine, access.model, out.usage, out.replayed)
    return out


async def _finish(deps: Deps, run: dict[str, Any], status: str, output: Any, error: Any, u: dict[str, Any]) -> None:
    """finishRun in the TypeScript: as the engine's finish, but a failure is not announced. Its
    answer is masked like any other's."""
    from app.engine.orchestrator import apply_dlp, finish

    output, error = (apply_dlp(x, run["spec"]) if isinstance(x, str) else x for x in (output, error))
    await finish(deps, run["id"], status, output, error, u, announce=False)


def _brought(run: dict[str, Any], w: dict[str, Any], res: dict[str, Any], key: str = "deliverable") -> Any:
    """A worker's answer (or its error) as the team passes it on, masked as the run masks: an
    outside agent's is marked as data; a workspace agent's is not, since it may be the plan the
    next one follows."""
    from app.engine.orchestrator import apply_dlp

    said = res.get(key)
    said = apply_dlp(text(said), run["spec"]) if truthy(said) else said
    if not (_is_external(w) and truthy(said) and untrusted.marks(run["spec"])):
        return said
    return untrusted.wrap(f"agent {text(w.get('name'))}", text(said))


def _flags(res: dict[str, Any]) -> list[str]:
    said = "\n".join(text(res[k]) for k in ("deliverable", "error") if truthy(res.get(k)))
    return untrusted.signals("agent", said)


def _outcome(res: dict[str, Any], *keys: str) -> dict[str, Any]:
    """A worker's outcome as a step records it: a part the worker did not give is left out."""
    return {k: res.get(k, UNDEFINED) for k in keys}


def _texts(content: list[dict[str, Any]]) -> str:
    return "\n\n".join(text(b.get("text")) for b in content if b.get("type") == "text")


# ── what a team's agents are asked, on both runtimes (app/adk/teams.py) ──


def parallel_task(w: dict[str, Any], task: Any) -> str:
    """A specialist's part when all of them work at once."""
    if truthy(w.get("taskPrompt")):
        return f"{text(w['taskPrompt'])}\n\nTask Context:\n{text(task)}"
    return (
        f'You are specialist "{text(w.get("name"))}" ({text(w.get("role"))}). Execute your portion of this '
        f"objective:\n{text(task)}"
    )


def stage_task(i: int, w: dict[str, Any], task: Any, told: Any) -> Any:
    """Stage `i` (from 0) of a pipeline: the task itself for the first, and for the others what
    the stage before made (`told`)."""
    if i == 0:
        return f"{text(w['taskPrompt'])}\n\nTask:\n{text(task)}" if truthy(w.get("taskPrompt")) else task
    return "\n\n".join(
        p
        for p in (
            f"You are executing Step {i + 1} of a multi-agent sequential pipeline.",
            f"Your Role: {text(w.get('name'))} ({text(w.get('role'))})",
            f"Role Specific Directives: {text(w['taskPrompt'])}" if truthy(w.get("taskPrompt")) else "",
            "--- ORIGINAL OBJECTIVE ---",
            text(task),
            "--- PREVIOUS STAGE DELIVERABLE ---",
            text(told),
            "Perform your designated stage operations and output your enhanced deliverable:",
        )
        if p
    )


MERGE_SYSTEM = "You consolidate the work of specialist agents into one deliverable."


def contribution_head(w: dict[str, Any]) -> str:
    return f"### Specialist Contribution: {text(w.get('name'))} ({text(w.get('role'))})\n"


def contribution(w: dict[str, Any], said: str, made: bool) -> str:
    """What one specialist made, or why it made nothing, as the supervisor reads it."""
    return contribution_head(w) + (said if made else f"[Failed/Incomplete: {said}]")


def merge_request(supervisor: str, task: Any, findings: list[str]) -> str:
    joined = "\n\n---\n\n".join(findings)
    return f"""You are "{supervisor}", the Lead Supervisor Coordinator in Agent Studio.
Your swarm of {len(findings)} specialist agents has concluded its concurrent execution for the following task:

ORIGINAL TASK:
{text(task)}

SPECIALIST FINDINGS & DELIVERABLES:
{joined}

SUPERVISOR OBJECTIVE:
Synthesize, verify, and consolidate the specialists' contributions into a unified, high-quality, professional deliverable that comprehensively answers the original user request.
Highlight key consensus findings, address discrepancies if any, and deliver the final result in clear GitHub-flavored Markdown."""  # noqa: E501


def router_system(supervisor: str, roster: str, how: str) -> str:
    """The instruction of a supervisor that decides whom to ask, and does so with `how`."""
    return "\n".join(
        [
            f'You are "{supervisor}", Lead Coordinator for an autonomous Multi-Agent Swarm in Agent Studio.',
            "Your role is to triage, delegate, and coordinate with your specialist workers to resolve the user's "
            "objective.",
            "",
            "AVAILABLE SWARM WORKER ROSTER:",
            roster,
            "",
            "OPERATING PROCEDURE:",
            "- Analyze the user's task and determine which specialist(s) are needed.",
            f"- Use {how} to send tasks, instructions, or queries to any worker.",
            "- You may call workers sequentially or multiple times as needed based on their findings.",
            "- When you have gathered sufficient information and verified the results, produce your comprehensive "
            "deliverable as the final message.",
        ]
    )


async def execute_swarm_run(deps: Deps, run: dict[str, Any], user: dict[str, Any]) -> None:
    from app.engine.orchestrator import NO_USAGE, RunCancelled, engine_of, finish_cancelled

    run_id = run["id"]
    spec = run["spec"]
    swarm = spec.get("swarm") if isinstance(spec.get("swarm"), dict) else {}
    workers = [w for w in swarm.get("workers") or [] if isinstance(w, dict)]
    if not truthy(swarm.get("enabled")) or not workers:
        await _finish(deps, run, "failed", None, "Swarm configuration has no active workers.", _usage(""))
        return
    # The supervisor runs on the agent's own engine, like a single agent does. A setup
    # failure fails the run rather than leaving it running.
    try:
        async with deps.session() as s:
            access = await engine_access(
                s, run["org_id"], deps.keys, engine_of(spec), spec.get("model"), spec.get("providerConnectionId")
            )
    except Exception as e:  # noqa: BLE001
        await _finish(deps, run, "failed", None, message_of(e), _usage(""))
        return
    model = access.model
    row = await deps.one("select name from agents where id = cast(:a as uuid)", a=run["agent_id"])
    supervisor = (row or {}).get("name") or spec.get("name") or "Supervisor Coordinator"
    strategy = swarm.get("strategy") or "router"
    try:
        if strategy == "parallel":
            await _parallel(deps, run, user, swarm, workers, supervisor, access, model)
        elif strategy == "sequential":
            await _sequential(deps, run, user, workers, supervisor, model)
        else:
            await _router(deps, run, user, workers, supervisor, access, model)
    except RunCancelled:
        await finish_cancelled(deps, run_id, NO_USAGE)
    except Exception as e:  # noqa: BLE001
        await _finish(deps, run, "failed", None, message_of(e), _usage(model))


async def _parallel(
    deps: Deps,
    run: dict[str, Any],
    user: dict[str, Any],
    swarm: dict[str, Any],
    workers: list[dict[str, Any]],
    supervisor: str,
    access: Any,
    model: str,
) -> None:
    from app.engine.orchestrator import add_step

    run_id = run["id"]
    await add_step(
        deps,
        run_id,
        kind="tool",
        tool="swarm:parallel_dispatch",
        title=f"Parallel Swarm Dispatched: {len(workers)} Workers",
        input={
            "strategy": "parallel",
            "supervisorRole": swarm.get("supervisorRole") or "Triage & Delegate",
            "workers": [{"name": w.get("name"), "role": w.get("role"), "type": _kind(w)} for w in workers],
        },
        output={"message": f"Fanning out tasks concurrently to {len(workers)} specialist agents."},
        status="ok",
    )

    async def one(w: dict[str, Any]) -> dict[str, Any]:
        prompt = parallel_task(w, run["input"])
        t0 = time.monotonic()
        res = await invoke_worker(deps, run["org_id"], run["agent_id"], supervisor, run_id, w, prompt, user)
        await add_step(
            deps,
            run_id,
            kind="tool",
            tool="a2a:external_worker" if truthy(w.get("endpointUrl")) else "swarm:child_agent",
            title=f"{text(w.get('name'))} ({'External A2A' if _is_external(w) else 'Specialist'})",
            input={
                "workerName": w.get("name"),
                "role": w.get("role"),
                "type": _kind(w),
                "endpoint": worker_keys.public_address(w.get("endpointUrl")) or "workspace_agent",
                "prompt": prompt,
            },
            output=_outcome(res, "status", "deliverable", "error", "metadata"),
            status="ok" if res.get("status") == "completed" else "error",
            duration_ms=_ms(t0),
            flags=_flags(res),
        )
        return res

    settled = await asyncio.gather(*(one(w) for w in workers), return_exceptions=True)
    findings = []
    for w, s in zip(workers, settled, strict=True):
        if isinstance(s, BaseException):
            findings.append(f"{contribution_head(w)}[Execution Error: {message_of(s)}]")
        elif s.get("status") == "completed" and truthy(s.get("deliverable")):
            findings.append(contribution(w, text(_brought(run, w, s)), True))
        else:
            findings.append(contribution(w, text(_brought(run, w, s, "error") or "No deliverable returned"), False))

    prompt = merge_request(supervisor, run["input"], findings)
    out = await _metered_step(
        deps,
        access,
        run,
        MERGE_SYSTEM + (untrusted.RULE if untrusted.marks(run["spec"]) and any(map(_is_external, workers)) else ""),
        [{"role": "user", "content": prompt}],
        [],
        4000,
    )
    final = _texts(out.content)
    await add_step(
        deps,
        run_id,
        kind="output",
        title=f"Consolidated Swarm Deliverable ({supervisor})",
        output={"deliverable": final},
        status="ok",
        duration_ms=0,
    )
    await _finish(deps, run, "completed", final, None, _usage(model, out.usage.input, out.usage.output))


async def _sequential(
    deps: Deps, run: dict[str, Any], user: dict[str, Any], workers: list[dict[str, Any]], supervisor: str, model: str
) -> None:
    from app.engine.orchestrator import add_step

    run_id = run["id"]
    await add_step(
        deps,
        run_id,
        kind="tool",
        tool="swarm:sequential_pipeline",
        title=f"Sequential Swarm Pipeline: {len(workers)} Stages",
        input={
            "strategy": "sequential",
            "stages": [{"step": i + 1, "name": w.get("name"), "role": w.get("role")} for i, w in enumerate(workers)],
        },
        output={"message": f"Initiating sequential pipeline across {len(workers)} ordered stages."},
        status="ok",
    )
    current: Any = run["input"]
    told: Any = current  # as the next stage reads it
    for i, w in enumerate(workers):
        prompt = stage_task(i, w, run["input"], told)
        t0 = time.monotonic()
        res = await invoke_worker(deps, run["org_id"], run["agent_id"], supervisor, run_id, w, prompt, user)
        await add_step(
            deps,
            run_id,
            kind="tool",
            tool="a2a:external_worker" if truthy(w.get("endpointUrl")) else "swarm:pipeline_stage",
            title=f"Stage {i + 1}: {text(w.get('name'))} ({'External A2A' if _is_external(w) else 'Specialist'})",
            input={"stage": i + 1, "workerName": w.get("name"), "role": w.get("role"), "prompt": prompt},
            output={
                "status": res.get("status", UNDEFINED),
                "deliverable": res.get("deliverable", UNDEFINED),
                "error": res.get("error", UNDEFINED),
            },
            status="ok" if res.get("status") == "completed" else "error",
            duration_ms=_ms(t0),
            flags=_flags(res),
        )
        if res.get("status") == "completed" and truthy(res.get("deliverable")):
            current, told = res["deliverable"], _brought(run, w, res)
        else:
            await _finish(
                deps,
                run,
                "failed",
                current,
                f"Pipeline halted at Stage {i + 1} ({text(w.get('name'))}): {text(res.get('error') or 'Stage failed')}",
                _usage(model),
            )
            return
    await add_step(
        deps,
        run_id,
        kind="output",
        title=f"Pipeline Complete: {len(workers)} Stages Finished",
        output={"deliverable": current},
        status="ok",
    )
    await _finish(deps, run, "completed", current, None, _usage(model))


async def _router(
    deps: Deps,
    run: dict[str, Any],
    user: dict[str, Any],
    workers: list[dict[str, Any]],
    supervisor: str,
    access: Any,
    model: str,
) -> None:
    from app.engine.orchestrator import add_step

    run_id = run["id"]
    roster = "\n".join(
        f'{i + 1}. "{text(w.get("name"))}" [Type: {_kind(w)}] — Role: {text(w.get("role"))}.'
        + (f" Guidelines: {text(w['taskPrompt'])}" if truthy(w.get("taskPrompt")) else "")
        for i, w in enumerate(workers)
    )
    system = router_system(supervisor, roster, "the 'a2a_dispatch' tool")
    if untrusted.marks(run["spec"]) and any(map(_is_external, workers)):
        system += untrusted.RULE
    names = ", ".join(f'"{text(w.get("name"))}"' for w in workers)
    tools = [
        {
            "name": "a2a_dispatch",
            "description": "Dispatch an A2A task or inquiry to a specialist worker in your swarm.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "worker_name": {
                        "type": "string",
                        "description": f"Exact name of the worker to delegate to. Options: {names}",
                    },
                    "task_prompt": {
                        "type": "string",
                        "description": "Detailed instructions and context for the worker to execute",
                    },
                    "performative": {
                        "type": "string",
                        "enum": ["REQUEST", "QUERY", "INFORM"],
                        "description": "A2A performative intent (default: REQUEST)",
                    },
                },
                "required": ["worker_name", "task_prompt"],
            },
        }
    ]
    messages: list[dict[str, Any]] = [{"role": "user", "content": run["input"]}]
    tok_in = tok_out = 0
    for _step in range(ROUTER_STEPS):
        res = await _metered_step(deps, access, run, system, messages, tools, 3000)
        tok_in += res.usage.input
        tok_out += res.usage.output
        calls = [b for b in res.content if b.get("type") == "tool_use"]
        if not calls:
            deliverable = _texts(res.content)
            await add_step(
                deps,
                run_id,
                kind="output",
                title=f"Swarm Deliverable ({supervisor})",
                output={"deliverable": deliverable},
                status="ok",
            )
            await _finish(deps, run, "completed", deliverable, None, _usage(model, tok_in, tok_out))
            return
        messages.append({"role": "assistant", "content": res.content, **({"gemini": res.gemini} if res.gemini else {})})
        results = []
        for call in calls:
            if call.get("name") != "a2a_dispatch":
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": call.get("id"),
                        "content": f"Unrecognized tool call: {text(call.get('name'))}",
                    }
                )
                continue
            args = call.get("input") if isinstance(call.get("input"), dict) else {}
            wanted = args.get("worker_name")
            task = args.get("task_prompt")
            want = text(wanted or "").lower().strip()
            matched = next(
                (
                    w
                    for w in workers
                    if text(w.get("name")).lower().strip() == want or (truthy(w.get("id")) and w.get("id") == wanted)
                ),
                None,
            )
            if matched is None:
                listed = ", ".join(text(w.get("name")) for w in workers)
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": call.get("id"),
                        "content": f'Worker "{text(wanted)}" not found in swarm roster. Available workers: {listed}.',
                    }
                )
                continue
            t0 = time.monotonic()
            got = await invoke_worker(deps, run["org_id"], run["agent_id"], supervisor, run_id, matched, task, user)
            await add_step(
                deps,
                run_id,
                kind="tool",
                tool="a2a:external_worker" if truthy(matched.get("endpointUrl")) else "swarm:child_agent",
                title=f"A2A Dispatch: {text(matched.get('name'))}",
                input={"worker": matched.get("name"), "task": task, "type": _kind(matched)},
                output={
                    "status": got.get("status", UNDEFINED),
                    "deliverable": got.get("deliverable", UNDEFINED),
                    "error": got.get("error", UNDEFINED),
                },
                status="ok" if got.get("status") == "completed" else "error",
                duration_ms=_ms(t0),
                flags=_flags(got),
            )
            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": call.get("id"),
                    "content": _brought(run, matched, got)
                    or f"Worker status: {text(got.get('status'))}. "
                    f"Error: {text(_brought(run, matched, got, 'error') or 'none')}",
                }
            )
        messages.append({"role": "user", "content": results})
    await _finish(
        deps,
        run,
        "failed",
        None,
        "Supervisor exceeded step budget during swarm delegation.",
        _usage(model, tok_in, tok_out),
    )
