"""The kinds of connection agents can use, and what each asks for: a port of
src/lib/connection-types.ts.

The definitions themselves (labels, fields, hints, groups) are in
connection_types.json, generated from the Next.js file by
tests/fixtures/make_connection_types.mjs, so the two cannot drift. A connection
is only useful if an agent action reads it, or the platform does (the model keys).
"""

import json
from pathlib import Path
from typing import Any, Final

from app.export.js import text as js_text
from app.export.js import trim
from app.tools.catalog import TOOLS

_DATA: Final = json.loads((Path(__file__).with_name("connection_types.json")).read_text(encoding="utf-8"))

CONNECTION_GROUPS: Final[list[dict[str, Any]]] = _DATA["groups"]
CONNECTION_TYPES: Final[list[dict[str, Any]]] = _DATA["types"]
USABLE_KINDS: Final = frozenset(t["kind"] for t in CONNECTION_TYPES)
# Only one of these per workspace: the platform reads the first it finds.
SINGLE_KINDS: Final = frozenset(_DATA["single"])
# The connection kinds that are AI model keys.
MODEL_KINDS: Final = frozenset(_DATA["model"])
_BY_KIND: Final = {t["kind"]: t for t in CONNECTION_TYPES}


def type_of(kind: Any) -> dict[str, Any] | None:
    return _BY_KIND.get(kind) if isinstance(kind, str) else None


def kind_label(kind: Any) -> str:
    t = type_of(kind)
    return t["label"] if t else js_text(kind)


def missing_for(kind: Any, config: Any, has_secret: bool) -> str:
    """What is still missing for a connection of this kind, or "" when complete."""
    t = type_of(kind)
    if not t:
        return ""
    cfg = config if isinstance(config, dict) else {}
    for f in t["fields"]:
        if f.get("optional") or f.get("kind") == "checkbox":
            continue
        value = cfg.get(f["key"])
        if not trim(js_text(value if value is not None else "")):
            return f"Fill in {f['label'].lower()}."
    if not t["secret"].get("optional") and not has_secret:
        return f"Paste the {t['secret']['label'].lower()}."
    return ""


def powers() -> dict[str, list[str]]:
    """What each kind of connection lets agents (or the platform) do, as the
    Connections page lists it: the actions that need it, and for the model keys
    what runs on them."""
    out: dict[str, list[str]] = {}
    for tool in TOOLS.values():
        if tool.needs and not tool.implicit:
            out.setdefault(tool.needs, []).append(tool.label)
    out["gemini"] = ["Agent runs (the default)", "Web search", "Sandbox tests"]
    out["anthropic"] = ["Agents set to Claude", "Web search"]
    out["openai"] = ["Agents set to OpenAI", "Web search"]
    out["azure_openai"] = ["Agents set to Azure OpenAI"]
    out["openai_compatible"] = ["Agents set to this service"]
    return out
