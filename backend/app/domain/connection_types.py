"""The kinds of connection agents can use, and what each asks for: a port of
src/lib/connection-types.ts.

The definitions themselves (labels, fields, hints, groups) are in
connection_types.json, generated from the Next.js file by
tests/fixtures/make_connection_types.mjs, so the two cannot drift. A connection
is only useful if an agent action reads it, or the platform does (the model keys).
"""

import json
import re
from pathlib import Path
from typing import Any, Final

from app.export.js import text as js_text
from app.export.js import trim
from app.tools.catalog import TOOLS

_DATA: Final = json.loads((Path(__file__).with_name("connection_types.json")).read_text(encoding="utf-8"))

# Servers whose tools agents use (app/domain/mcp.py). Not in the Next.js file, which has none.
# `when`: the page asks for a field only while another has one of these values.
_MCP_GROUP: Final = {"id": "mcp", "title": "MCP servers", "note": "Tools other systems offer to agents"}
MCP_AUTH: Final = ("none", "token", "oauth")
# Agents that run somewhere else (A2A, app/integrations/a2a.py): kept and approved as a server's tools are.
_A2A_GROUP: Final = {"id": "a2a", "title": "Outside agents", "note": "Agents other systems run, asked over A2A"}
A2A_AUTH: Final = ("none", "token")
_A2A: Final[dict[str, Any]] = {
    "kind": "a2a",
    "label": "Outside agent (A2A)",
    "group": "a2a",
    "description": "An agent another system runs. It is asked only after an admin has read its card and approved it.",
    "fields": [
        {
            "key": "url",
            "label": "Agent address",
            "hint": "https://agents.example.com, or its card's address",
        },
        {
            "key": "auth",
            "label": "How agents sign in",
            "hint": "The token or key goes to the site entered here and nowhere else.",
            "kind": "select",
            "options": [
                {"value": "token", "label": "One access token or API key for everyone"},
                {"value": "none", "label": "No sign-in"},
            ],
        },
    ],
    "secret": {
        "label": "Access token or API key",
        "hint": "Sent the way the agent's card asks for it",
        "optional": True,
        "when": {"auth": ["token"]},
    },
    "test": "Test connection",
}
_MCP: Final[dict[str, Any]] = {
    "kind": "mcp",
    "label": "MCP server",
    "group": "mcp",
    "description": "Tools another system offers. Each is used only after an admin approves it.",
    "fields": [
        {"key": "url", "label": "Server address", "hint": "https://mcp.example.com/mcp"},
        {
            "key": "auth",
            "label": "How agents sign in",
            "hint": "With a personal sign-in, each person signs in once, and an agent acts as whoever started it.",
            "kind": "select",
            "options": [
                {"value": "oauth", "label": "Each person signs in as themselves"},
                {"value": "token", "label": "One access token for everyone"},
                {"value": "none", "label": "No sign-in"},
            ],
        },
        {
            "key": "clientId",
            "label": "Client ID",
            "hint": "Only if its sign-in service needs Agent Studio registered by hand",
            "optional": True,
            "when": {"auth": ["oauth"]},
        },
        {
            "key": "scopes",
            "label": "Permissions to ask for",
            "hint": "Empty: what the server says",
            "optional": True,
            "when": {"auth": ["oauth"]},
        },
    ],
    "secret": {
        "label": "Access token or client secret",
        "hint": "The token everyone uses, or the secret that goes with the client ID",
        "optional": True,
        "when": {"auth": ["token", "oauth"]},
    },
    "test": "Test connection",
}

CONNECTION_GROUPS: Final[list[dict[str, Any]]] = [
    *(g for g in _DATA["groups"] if g["id"] != "model"),
    _MCP_GROUP,
    _A2A_GROUP,
    *(g for g in _DATA["groups"] if g["id"] == "model"),
]
CONNECTION_TYPES: Final[list[dict[str, Any]]] = [*_DATA["types"], _MCP, _A2A]
USABLE_KINDS: Final = frozenset(t["kind"] for t in CONNECTION_TYPES)
# Only one of these per workspace: the platform reads the first it finds.
SINGLE_KINDS: Final = frozenset(_DATA["single"])
# The connection kinds that are AI model keys.
MODEL_KINDS: Final = frozenset(_DATA["model"])
_BY_KIND: Final = {t["kind"]: t for t in CONNECTION_TYPES}

# What the system on the other side does with a call that arrives twice (Phase 1b,
# app/tools/call_class.py). Without them a change is never repeated blind; with them the
# action log may repeat it after an interruption. An admin's statement about that system, so
# only owners and admins set them (repositories/connections.py). Added here rather than in the
# generated connection_types.json, which mirrors the Next.js file.
REPEAT_SETTINGS: Final = frozenset({"retries", "idempotencyHeader", "markChanges"})
RETRY_CHOICES: Final = ("none", "http", "idempotency-key")
_REPEAT_FIELDS: Final[dict[str, list[dict[str, Any]]]] = {
    "postgres": [
        {
            "key": "markChanges",
            "label": "Make approved writes safe to repeat",
            "hint": "Each write statement commits together with a marker row in a table, agent_studio_changes, "
            "that Agent Studio creates in this database. If a run is interrupted it can then tell whether "
            "the write happened, and never makes it twice. The database login needs to be able to create "
            "that table.",
            "kind": "checkbox",
            "optional": True,
            "admin": True,
        }
    ],
    "http": [
        {
            "key": "retries",
            "label": "Repeated calls",
            "hint": "What this API does when the same call reaches it twice. Agent Studio repeats a change "
            "after an interruption only where you say it is safe; leave it at Never if you are not sure.",
            "kind": "select",
            "optional": True,
            "admin": True,
            "options": [
                {"value": "none", "label": "Never repeat changes (safest)"},
                {"value": "http", "label": "PUT and DELETE are safe to repeat"},
                {"value": "idempotency-key", "label": "It honours an idempotency key (POST and PATCH too)"},
            ],
        },
        {
            "key": "idempotencyHeader",
            "label": "Idempotency key header",
            "hint": "Idempotency-Key",
            "optional": True,
            "admin": True,
        },
    ],
}
for _kind, _fields in _REPEAT_FIELDS.items():
    _BY_KIND[_kind]["fields"].extend(_fields)

# A header name (RFC 9110 token), and the ones the platform sets itself.
_TOKEN: Final = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]{1,64}")
_RESERVED_HEADERS: Final = frozenset(
    {"authorization", "proxy-authorization", "cookie", "host", "content-length", "content-type",
     "transfer-encoding", "connection", "accept"}
)  # fmt: skip


def bad_setting(kind: Any, config: Any) -> str:
    """What is wrong with the settings given (config holds only what is being set), or ""."""
    cfg = config if isinstance(config, dict) else {}
    if kind == "mcp":
        if "auth" in cfg and cfg["auth"] not in MCP_AUTH:
            return "Choose how agents sign in: each person, one access token, or no sign-in."
        if any(not isinstance(cfg.get(k, ""), str) for k in ("url", "clientId", "scopes")):
            return "The server's address, client ID and permissions are text."
    if kind == "a2a":
        if "auth" in cfg and cfg["auth"] not in A2A_AUTH:
            return "Choose how agents sign in: one access token or key, or no sign-in."
        if not isinstance(cfg.get("url", ""), str):
            return "The agent's address is text."
    if kind == "http":
        retries = cfg.get("retries")
        if retries is not None and (not isinstance(retries, str) or retries.strip().lower() not in RETRY_CHOICES):
            return "Repeated calls must be never, PUT and DELETE, or an idempotency key."
        header = cfg.get("idempotencyHeader")
        if header is not None and header != "":
            if not isinstance(header, str) or not _TOKEN.fullmatch(header.strip()):
                return "The idempotency key header must be a header name, such as Idempotency-Key."
            if header.strip().lower() in _RESERVED_HEADERS:
                return f"{header.strip()} is set by Agent Studio itself; choose another header for the idempotency key."
    if "markChanges" in cfg and not isinstance(cfg["markChanges"], bool):
        return "Make approved writes safe to repeat is either on or off."
    return ""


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
    if kind in ("mcp", "a2a") and cfg.get("auth") == "token" and not has_secret:
        return "Paste the access token agents use."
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
    out["mcp"] = ["The server's tools, once an admin approves them"]
    out["a2a"] = ["Asking this agent, once an admin approves it", "A place in a team that runs on ADK"]
    out["gemini"] = ["Agent runs (the default)", "Web search", "Sandbox tests"]
    out["anthropic"] = ["Agents set to Claude", "Web search"]
    out["openai"] = ["Agents set to OpenAI", "Web search"]
    out["azure_openai"] = ["Agents set to Azure OpenAI"]
    out["openai_compatible"] = ["Agents set to this service"]
    return out
