"""Model record/replay below `model_step` (ADR-004; Phase 0, Spike 3).

Every model call a run makes goes through `model_step`, on both runtimes. Directly under
it sits this seam:

    live      (default) the provider call, with its retries; nothing recorded
    record    the provider call, and the exchange appended to the run's cassette
    replay    the reply served from the run's cassette; no provider is ever called

The mode is set for a process by MODEL_MODE, with the cassettes in MODEL_CASSETTES (a
directory). A run's cassette is `<run_id>.json`. In replay mode a run without one claims,
on its first call, the cassette in `pending/` that starts with the same request (renamed to
the run's own, so the claim survives a restart and two runs never share one; `_claim`).
Which run is calling is bound by `bind_run`, once per run entry point (classic's
`advance`, the ADK runtime).

A cassette holds each reply whole (it is needed to replay) and each request only as a
digest and a redacted summary (it can hold customer data, and is not needed to replay).
Errors are recorded and replayed as raised. Replay serves calls in sequence and checks
each request against the recording (provider, model, the tools offered, the number of
messages): a mismatch is "cassette drift", never a wrong reply.

Production refuses every mode but live (`mode`). Cassettes are test data only, kept with
the eval suites (phase-1a-plan.md WS5); cassettes of real runs would need a table with DLP
(ADR-004 §2.5). A replayed reply is marked (`StepOut.replayed`): metered at zero cost and
left out of usage limits.
"""

import base64
import contextvars
import hashlib
import json
import os
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.domain.pricing import cost_of
from app.evals import session as evals
from app.llm.access import Access
from app.llm.calls import ModelCallError, StepOut, Usage

FORMAT = 1
_run: contextvars.ContextVar[str | None] = contextvars.ContextVar("model_transport_run", default=None)


class CassetteError(Exception):
    """A replayed call the cassette cannot serve: exhausted, or the request drifted."""


def bind_run(run_id: str | None) -> None:
    """Names the run whose model calls follow (in this task and those it starts)."""
    _run.set(run_id)


def mode() -> str:
    m = (os.environ.get("MODEL_MODE") or "live").strip().lower()
    if m not in ("live", "record", "replay"):
        raise RuntimeError(f"MODEL_MODE must be live, record or replay, not {m!r}.")
    if m != "live" and (os.environ.get("ENV") or "").lower() == "production":
        raise RuntimeError("MODEL_MODE other than live is refused in production.")
    return m


def _dir() -> Path:
    d = os.environ.get("MODEL_CASSETTES")
    if not d:
        raise RuntimeError("MODEL_CASSETTES must name a directory when MODEL_MODE is record or replay.")
    p = Path(d)
    p.mkdir(parents=True, exist_ok=True)
    return p


def _write(path: Path, value: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def digest(a: Access, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> str:
    body = json.dumps(
        {"engine": a.engine, "model": a.model, "system": system, "messages": messages, "tools": tools},
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()


_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
# A tool call's id as the platform makes one when the provider sends none (calls.new_call_id).
_CALL_ID = re.compile(r"\b(?:gm|call)_[0-9a-f]{20}\b")


def _signed(parts: Any) -> bool:
    return isinstance(parts, list) and any(
        isinstance(p, dict) and (p.get("thoughtSignature") or p.get("thought_signature")) for p in parts
    )


def _canon(v: Any) -> Any:
    """What a request means, without what differs from run to run or runtime to runtime:
    ids the run makes (documents, rows, tool calls) are masked, Gemini's own call ids
    dropped, and a thought signature written in one base64 alphabet (ADK writes the
    URL-safe one). A message's Gemini parts count only when one carries a thought
    signature: unsigned, they say what its content says (classic keeps them, ADK not)."""
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            if k == "id" and isinstance(x, str) and x.startswith(("call_", "adk-")):
                continue
            if k == "gemini" and not _signed(x):
                continue
            if k in ("thoughtSignature", "thought_signature") and isinstance(x, str):
                out["thoughtSignature"] = base64.b64encode(
                    base64.urlsafe_b64decode(x.replace("+", "-").replace("/", "_") + "=" * (-len(x) % 4))
                ).decode()
                continue
            out[k] = _canon(x)
        return out
    if isinstance(v, list):
        return [_canon(x) for x in v]
    if isinstance(v, str):
        return _CALL_ID.sub("<call>", _UUID.sub("<uuid>", v))
    return v


def canonical(a: Access, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> str:
    """The digest strict replay compares (MODEL_REPLAY_STRICT=1): equal for the same
    request from another run, or from the other runtime."""
    body = json.dumps(
        _canon({"engine": a.engine, "model": a.model, "system": system, "messages": messages, "tools": tools}),
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()


def _summary(messages: list[dict[str, Any]]) -> str:
    """For a person debugging a drift: the shape of the conversation and the start of its
    last message, digits masked."""
    if not messages:
        return "no messages"
    last = messages[-1]
    c = last.get("content")
    if isinstance(c, list):
        kinds = [str(b.get("type")) for b in c if isinstance(b, dict)]
        head = ", ".join(kinds)
    else:
        head = re.sub(r"\d", "#", str(c))[:160]
    return f"{len(messages)} messages; last {last.get('role')}: {head}"


def _request(a: Access, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "engine": a.engine,
        "model": a.model,
        "tools": sorted(t["name"] for t in tools),
        "messages": len(messages),
        "digest": digest(a, system, messages, tools),
        "canonical": canonical(a, system, messages, tools),
        "summary": _summary(messages),
    }


def _reply(out: StepOut) -> dict[str, Any]:
    return {"content": out.content, "usage": vars(out.usage).copy(), "gemini": out.gemini, "model": out.model}


def _step_out(reply: dict[str, Any]) -> StepOut:
    content = json.loads(json.dumps(reply["content"]))
    gemini = json.loads(json.dumps(reply["gemini"])) if reply.get("gemini") else None
    if gemini:
        # Live, a tool_use block's input IS its Gemini part's functionCall args (one object), so
        # an action that fills in its own arguments changes both. Replay keeps that link.
        calls = [p["functionCall"] for p in gemini if isinstance(p.get("functionCall"), dict)]
        uses = [b for b in content if b.get("type") == "tool_use"]
        for b, fc in zip(uses, calls, strict=False):
            if isinstance(fc.get("args"), dict) and fc["args"] == b.get("input"):
                b["input"] = fc["args"]
    return StepOut(
        content=content,
        usage=Usage(**reply.get("usage") or {}),
        gemini=gemini,
        model=reply.get("model"),
        replayed=True,
    )


Live = Callable[[], Awaitable[StepOut]]


async def _record(path: Path, run_id: str, a: Access, request: dict[str, Any], live: Live) -> StepOut:
    # Small local files, written once per model call: plain blocking I/O is fine for a test seam.
    cassette: dict[str, Any] = (
        _read(path)
        if path.exists()  # noqa: ASYNC240
        else {
            "format": FORMAT,
            "recorded_at": datetime.now(UTC).isoformat(),
            "run": run_id,
            "provider": a.engine,
            "model": a.model,
            "calls": [],
        }
    )
    call: dict[str, Any] = {"n": len(cassette["calls"]) + 1, "request": request, "reply": None, "error": None}
    try:
        out = await live()
    except ModelCallError as e:
        call["error"] = {"message": str(e), "status": e.status, "transient": e.transient, "retry": e.retry}
        cassette["calls"].append(call)
        _write(path, cassette)
        raise
    call["reply"] = _reply(out)
    cassette["calls"].append(call)
    _write(path, cassette)
    return out


def _first_key(cassette: dict[str, Any]) -> tuple[str, str] | None:
    """How a cassette's first recorded request is matched: its canonical form, else its digest."""
    calls = cassette.get("calls") or []
    first = (calls[0].get("request") if calls else None) or {}
    for key in ("canonical", "digest"):
        if first.get(key):
            return key, first[key]
    return None


def _claim(run_id: str, request: dict[str, Any]) -> Path:
    """The run's own cassette, claimed on its first call when it has none yet.

    The harness puts the cassettes to replay in `pending/`; a run takes the one whose first
    recorded request is the run's own first request (canonical form: equal on both runtimes,
    and across runs of the same case). Each is renamed to the run's own, once: two runs
    starting at the same moment cannot take the same one, nor the wrong case's."""
    d = _dir()
    own = d / f"{run_id}.json"
    if own.exists():
        return own
    pending = d / "pending"
    if pending.is_dir():
        for p in sorted(pending.glob("*.json")):
            try:
                found = _first_key(_read(p))
            except (OSError, ValueError):
                continue  # claimed by another run while it was read
            if found and request.get(found[0]) == found[1]:
                try:
                    os.replace(p, own)
                except FileNotFoundError:
                    continue  # another run took it first
                return own
    raise CassetteError(f"No cassette for run {run_id}: none in pending/ starts with this run's first request.")


def _replay(path: Path, request: dict[str, Any], last: Any = None) -> StepOut:
    cassette = _read(path)
    cursor = path.with_suffix(".cursor")
    served = _read(cursor)["served"] if cursor.exists() else 0
    calls = cassette["calls"]
    if served >= len(calls):
        raise CassetteError(f"Cassette exhausted: the run asked for call {served + 1}; {len(calls)} were recorded.")
    call = calls[served]
    rec = call.get("request") or {}
    drift = [
        f"{k}: recorded {rec[k]!r}, asked {request[k]!r}"
        for k in ("engine", "model", "tools", "messages")
        if k in rec and rec[k] != request[k]
    ]
    if os.environ.get("MODEL_REPLAY_STRICT") == "1":
        key = "canonical" if rec.get("canonical") else "digest"
        if rec.get(key) and rec[key] != request[key]:
            drift.append(f"{key} digest differs")
    if drift:
        raise CassetteError(f"Cassette drift at call {served + 1}: " + "; ".join(drift))
    _write(cursor, {"served": served + 1})
    if os.environ.get("MODEL_SEEN"):
        # Replay diagnostics (test data only): what each replayed call was asked.
        with path.with_suffix(".seen.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"n": served + 1, **request, "last": last}, ensure_ascii=False, default=str) + "\n")
    if call.get("error"):
        e = call["error"]
        raise ModelCallError(e["message"], status=e.get("status"), transient=e.get("transient", False), retry=False)
    return _step_out(call["reply"])


def seen(run_id: str) -> list[dict[str, Any]]:
    p = _dir() / f"{run_id}.seen.jsonl"
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


async def _evaluated(
    s: evals.EvalSession,
    a: Access,
    system: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    live: Live,
) -> StepOut:
    """One model call of an evaluation (app/evals/session.py), which keeps its own recording:
    live, within its spending limit, and kept; recorded, answered without any provider."""
    request = _request(a, system, messages, tools)
    if not s.live:
        call = s.recorded_model(request)
        if call.get("error"):
            e = call["error"]
            raise ModelCallError(e["message"], status=e.get("status"), transient=e.get("transient", False), retry=False)
        return _step_out(call["reply"])
    held = s.hold_for(a.model, system, messages, tools)
    try:
        out = await live()
    except ModelCallError as err:
        s.spend(held, 0)
        error = {"message": str(err), "status": err.status, "transient": err.transient}
        s.keep_model(request, None, error, 0)
        raise
    except BaseException:
        s.spend(held, 0)
        raise
    u = out.usage
    usd = cost_of(out.model or a.model, u.input, u.output, u.cache_read, u.cache_write)
    s.spend(held, usd)
    s.keep_model(request, _reply(out), None, usd)
    return out


async def through(
    a: Access,
    system: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    live: Live,
) -> StepOut:
    """One model call in the process's mode, or as its evaluation has it."""
    evaluation = evals.current()
    if evaluation is not None:
        return await _evaluated(evaluation, a, system, messages, tools, live)
    m = mode()
    if m == "live":
        return await live()
    run_id = _run.get()
    request = _request(a, system, messages, tools)
    if m == "record":
        if not run_id:
            return await live()
        return await _record(_dir() / f"{run_id}.json", run_id, a, request, live)
    if not run_id:
        raise CassetteError("A model call outside a run cannot be replayed.")
    # Opt-in replay diagnostics (MODEL_SEEN, test data only): each request's last message
    # goes to .seen.jsonl beside the cassette. The cassette itself never stores it.
    # MODEL_SEEN=full keeps the whole request instead, for finding where two runtimes differ.
    seen_mode = os.environ.get("MODEL_SEEN")
    if seen_mode == "full":
        last: Any = {"system": system, "tools": tools, "messages": messages}
    else:
        last = messages[-1] if messages and seen_mode else None
    return _replay(_claim(run_id, request), request, last)
