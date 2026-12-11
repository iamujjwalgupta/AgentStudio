"""Staging drills: crash, redeploy and recovery measured on a real deployment.

On only with STAGING_DRILLS_ENABLED, which the settings refuse when ENV is production. Then:

- Model calls are answered by a script in this process, after STAGING_DRILL_DELAY_SECONDS, so
  drills cost nothing and runs are mid-flight long enough to be stopped. The script reads a
  marker in the run's input, `[drill id=<id> kind=<kind> crash=<point>]`:
      kind=normal   write_file drill-<id>.md, then answer
      kind=check    post_message "drill <id>" (a class-D call: an outcome check if stopped)
      kind=family   invoke_agent "Drill child" with `[drill id=<id>.c kind=normal crash=<childcrash>]`
  crash=<point> (a KILL_POINTS name) puts `!crash:<point>!` in that call's arguments;
  delay=<seconds> makes the run's model calls that slow (a redeploy drill, to be mid-flight).
- Every other outbound call (Slack, email webhooks, anything) is answered 200 here and written
  as a receipt file under <storage>/drill/receipts/<id>/, so nothing leaves the process and a
  drill can count how often a call really went out.
- The process ends itself (os._exit, as SIGKILL: no shutdown code runs) at the kill point a
  call's arguments name, once per call: a marker file under <storage>/drill/crashes/ records
  it, so the run carried on afterwards, on any instance, is not stopped again.

drills/run.py drives the drills and measures them. Nothing here runs unless switched on.
"""

import asyncio
import json
import os
import re
import sys
import uuid
from pathlib import Path
from typing import Any

import httpx
import structlog

from app.engine import actions
from app.staging import sink

log = structlog.get_logger(__name__)

MARKER = re.compile(r"\[drill ([^\]]*)\]")
CRASH = re.compile(r"!crash:([a-z_]+)!")
DRILL_ID = re.compile(r"drill[- ]([\w.-]+)")
CHILD = "Drill child"
EXIT_CODE = 86

exit_now = os._exit  # replaced in tests


def parse(text: str) -> dict[str, str] | None:
    """The first drill marker in a text, as its key=value pairs."""
    m = MARKER.search(text or "")
    if not m:
        return None
    return dict(p.split("=", 1) for p in m.group(1).split() if "=" in p)


def _safe(name: str) -> str:
    return re.sub(r"[^\w.-]", "_", name)[:80] or "unknown"


def _texts(body: dict[str, Any]) -> list[str]:
    return [
        p["text"]
        for c in body.get("contents") or []
        if c.get("role") == "user"
        for p in c.get("parts") or []
        if isinstance(p.get("text"), str)
    ]


def _gemini(part: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [{"content": {"role": "model", "parts": [part]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5},
        },
    )


def drill_of(body: dict[str, Any]) -> dict[str, str] | None:
    return next((d for d in map(parse, _texts(body)) if d), None)


def scripted(body: dict[str, Any]) -> dict[str, Any]:
    """The model's next part for a request: a function call, or the final answer."""
    drill = drill_of(body)
    if drill is None:
        return {"text": "No drill marker: nothing to do."}
    did = drill.get("id", "unknown")
    answered = any("functionResponse" in p for c in body.get("contents") or [] for p in c.get("parts") or [])
    if answered:
        return {"text": f"Drill {did} done."}
    offered = {f.get("name") for t in body.get("tools") or [] for f in t.get("functionDeclarations") or []}
    crash = f" !crash:{drill['crash']}!" if drill.get("crash") else ""
    kind = drill.get("kind", "normal")
    if kind == "family" and "invoke_agent" in offered:
        child = (
            f"[drill id={did}.c kind=normal"
            + (f" crash={drill['childcrash']}" if drill.get("childcrash") else "")
            + "]"
        )
        return {"functionCall": {"name": "invoke_agent", "args": {"agent": CHILD, "input": child + crash}}}
    if kind == "check" and "post_message" in offered:
        return {"functionCall": {"name": "post_message", "args": {"text": f"drill {did}{crash}"}}}
    return {
        "functionCall": {
            "name": "write_file",
            "args": {"filename": f"drill-{_safe(did)}.md", "content": f"Drill {did}.{crash}"},
        }
    }


class DrillTransport(httpx.AsyncBaseTransport):
    """Answers model calls from the script and every other call with a receipt."""

    def __init__(self, root: Path, delay: float) -> None:
        self.root = root
        self.delay = delay

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        raw = await request.aread()
        if "generativelanguage" in request.url.host:
            body = json.loads(raw or b"{}")
            drill = drill_of(body) or {}
            try:  # a drill may ask for slower answers (delay=<seconds>), to be mid-flight longer
                delay = min(float(drill.get("delay", self.delay)), 120.0)
            except ValueError:
                delay = self.delay
            await asyncio.sleep(delay)
            return _gemini(scripted(body))
        text = raw.decode("utf-8", "replace")
        m = DRILL_ID.search(text)
        folder = self.root / "receipts" / _safe(m.group(1) if m else "unknown")
        folder.mkdir(parents=True, exist_ok=True)
        _durable(
            folder / f"{uuid.uuid4().hex}.json",
            json.dumps({"method": request.method, "host": request.url.host, "body": text[:2000]}),
        )
        return httpx.Response(200, text="ok")


def _durable(path: Path, content: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())


def fault_at(root: Path):  # type: ignore[no-untyped-def]
    """Deps.fault for drills: ends the process at the kill point the call's arguments name,
    the first time that call reaches it."""

    def fault(point: str) -> None:
        at = actions.faulting_action()
        if at is None:
            return
        run_id, key, args = at
        m = CRASH.search(json.dumps(args, default=str))
        if not m or m.group(1) != point:
            return
        mark = root / "crashes" / f"{_safe(key)}.{point}"
        if mark.exists():
            return
        mark.parent.mkdir(parents=True, exist_ok=True)
        _durable(mark, json.dumps({"run": run_id, "at": point}))
        log.warning("drill.crash", run_id=run_id, at=point)
        sys.stdout.flush()
        sys.stderr.flush()
        exit_now(EXIT_CODE)

    return fault


def install(state: Any, storage_root: Path, delay: float, timeout: httpx.Timeout) -> None:
    """Replaces the app's outbound client with the drill transport and sets the drill fault."""
    root = storage_root / "drill"
    root.mkdir(parents=True, exist_ok=True)
    state.http = httpx.AsyncClient(transport=DrillTransport(root, delay), timeout=timeout, follow_redirects=True)
    state.fault = fault_at(root)
    sink.arm(root)  # email, and Slack without the client: kept, never sent
    log.warning("drills.on", note="model and outbound calls are scripted in this process; drill crashes are armed")


def uninstall() -> None:
    """When the drill app stops: nothing is kept in place of sending any more."""
    sink.disarm()
