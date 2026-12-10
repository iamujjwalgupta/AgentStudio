"""What a finished run left behind, in a form two runs can be compared on (promoted from
Phase 0's replay.py, ADR-004).

A snapshot holds the run's status and output, its steps (kind, tool, title, input, output,
status, in order), its usage (the run's tokens and each metered call's), its deliverable,
and a hash of each text file it wrote. Values that name the run itself (ids, times) are
normalised, so a replay of a recording compares equal to the recording when the platform
did the same thing. Cost is left out: a replay is priced at nothing (WS5), so it is checked
on its own, not against the recording's.
"""

import hashlib
import json
import re
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
_TS = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(\.\d+)?([+-]\d{2}:?\d{2}|Z)?")
# Written files whose text is compared (by hash); others only by name.
_TEXT = (".md", ".csv", ".txt", ".json", ".html")
PARTS = ("status", "output", "steps", "usage", "deliverable", "files")


def normalise(v: Any, run_id: str) -> Any:
    s = json.dumps(v, ensure_ascii=False, sort_keys=True, default=str)
    s = s.replace(run_id, "<run>")
    s = _UUID.sub("<id>", s)
    s = _TS.sub("<time>", s)
    return json.loads(s)


async def snapshot(engine: AsyncEngine, settings: Settings, run_id: str) -> dict[str, Any]:
    async with engine.connect() as c:
        await c.execute(text("set transaction read only"))

        async def rows(sql: str) -> list[dict[str, Any]]:
            return [dict(r) for r in (await c.execute(text(sql), {"r": run_id})).mappings().all()]

        [run] = await rows("select * from runs where id = cast(:r as uuid)")
        steps = await rows("select * from run_steps where run_id = cast(:r as uuid) order by idx")
        delivered = await rows("select spec from deliverables where run_id = cast(:r as uuid) order by created_at desc")
        [metered] = await rows(
            """select count(*)::int as calls, coalesce(sum(input_tokens), 0)::int as input,
                      coalesce(sum(output_tokens), 0)::int as output,
                      coalesce(sum(cache_read_tokens), 0)::int as cache_read
                 from usage_events where run_id = cast(:r as uuid)"""
        )
        files: dict[str, str] = {}
        for s in steps:
            out = s["output"] if isinstance(s["output"], dict) else {}
            if s["tool"] == "write_file" and out.get("downloadUrl"):
                doc_id = out["downloadUrl"].rsplit("/", 1)[-1]
                found = (
                    await c.execute(text("select name, path from documents where id::text = :d"), {"d": doc_id})
                ).first()
                if found:
                    path = settings.stored_path(found[1])
                    body = path.read_bytes() if path.suffix.lower() in _TEXT and path.exists() else b""
                    files[found[0]] = hashlib.sha256(body).hexdigest()[:16]
    return {
        "status": run["status"],
        "output": normalise(run["output"], run_id),
        "steps": [
            normalise({k: s[k] for k in ("kind", "tool", "title", "input", "output", "status")}, run_id) for s in steps
        ],
        "usage": {
            "run": [run["input_tokens"], run["output_tokens"], run["cache_read_tokens"]],
            "metered": metered,
        },
        "deliverable": normalise(delivered[0]["spec"] if delivered else None, run_id),
        "files": dict(sorted(files.items())),
    }


def differences(expected: dict[str, Any], actual: dict[str, Any]) -> dict[str, str]:
    """Each part that differs, with where; empty when the runs are the same."""
    out: dict[str, str] = {}
    for k in PARTS:
        a, b = expected.get(k), actual.get(k)
        if a == b:
            continue
        if k == "steps" and isinstance(a, list) and isinstance(b, list):
            first = next((i for i, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), min(len(a), len(b)))
            x = a[first] if first < len(a) else None
            y = b[first] if first < len(b) else None
            out[k] = f"{len(a)} vs {len(b)} steps; first difference at step {first}: {str(x)[:400]} vs {str(y)[:400]}"
        else:
            out[k] = f"{str(a)[:400]} vs {str(b)[:400]}"
    return out
