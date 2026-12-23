"""MCP tools as the platform sees them: what a server says about a tool, what an admin decides
about it, and what that makes it to the engine.

A server describes its own tools, and can change that description at any time. So nothing it says
is taken on trust: a tool can be used only once an admin has approved it as it stands, saying what
it does (its rating); the description is kept with a digest, and a tool whose description changes
cannot be used until an admin has approved it again.
"""

import hashlib
import json
import re
import unicodedata
from typing import Any, Final, NamedTuple

from app.integrations.mcp import param_headers
from app.security import untrusted
from app.tools.catalog import Tool
from app.tools.classes import ToolClass

PREFIX: Final = "mcp__"
#: An outside agent (kind "a2a", app/integrations/a2a.py) is a server with one tool: asking it.
AGENT_PREFIX: Final = "a2a__"
#: The kinds of connection whose tools are found, approved and used this way.
KINDS: Final = ("mcp", "a2a")
# What a model provider accepts as an action's name.
MAX_ID: Final = 64
MAX_DESCRIPTION: Final = 6000
MAX_SCHEMA: Final = 40_000

EFFECTS: Final = ("read", "write", "destructive")
#: What an admin's rating makes a tool: its risk, which decides whether a person is asked first.
#: Anything that changes something is always held for approval (app/engine/run_input.py).
RISK: Final[dict[str, Any]] = {"read": "low", "write": "medium", "destructive": "high"}


class Offered(NamedTuple):
    """A tool as its server describes it."""

    name: str
    title: str
    description: str
    schema: dict[str, Any]
    annotations: dict[str, Any]

    @property
    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def is_mcp(tool_id: Any) -> bool:
    """Whether it is a tool of another system: an MCP server's, or an outside agent."""
    return isinstance(tool_id, str) and tool_id.startswith((PREFIX, AGENT_PREFIX))


def _plain(v: Any, most: int) -> str:
    """One line of text for a label: no control or invisible characters."""
    s = "".join(" " if unicodedata.category(c)[0] in "CZ" else c for c in v) if isinstance(v, str) else ""
    return " ".join(s.split())[:most]


def offered(raw: dict[str, Any]) -> Offered:
    """A server's description of a tool, or ValueError saying why it cannot be used."""
    name = raw["name"]
    if len(name) > 128 or not re.fullmatch(r"[\x21-\x7e]+", name):
        raise ValueError("its name is too long or has characters that are not allowed")
    schema = raw.get("inputSchema")
    if not isinstance(schema, dict) or schema.get("type", "object") != "object":
        raise ValueError("it does not say what it needs to be given")
    if len(json.dumps(schema)) > MAX_SCHEMA:
        raise ValueError("the description of what it needs is too long")
    description = raw.get("description")
    description = description if isinstance(description, str) else ""
    if len(description) > MAX_DESCRIPTION:
        raise ValueError("its description is too long")
    if "$ref" in json.dumps(schema) and _outside_ref(schema):
        raise ValueError("the description of what it needs is kept somewhere else")
    param_headers(schema)
    notes = raw.get("annotations")
    notes = notes if isinstance(notes, dict) else {}
    hints = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")
    return Offered(
        name=name,
        title=_plain(raw.get("title"), 80) or _plain(notes.get("title"), 80) or name[:80],
        description=description.replace("\x00", ""),
        schema={"type": "object", "properties": {}, **_clean(schema)},
        annotations={k: notes[k] for k in hints if isinstance(notes.get(k), bool)},
    )


def _outside_ref(node: Any) -> bool:
    if isinstance(node, list):
        return any(_outside_ref(x) for x in node)
    if not isinstance(node, dict):
        return False
    ref = node.get("$ref")
    return (isinstance(ref, str) and not ref.startswith("#")) or any(_outside_ref(v) for v in node.values())


def _clean(v: Any) -> Any:
    """Without the character a database refuses."""
    if isinstance(v, str):
        return v.replace("\x00", "")
    if isinstance(v, list):
        return [_clean(x) for x in v]
    return {str(_clean(k)): _clean(x) for k, x in v.items()} if isinstance(v, dict) else v


def suggested(annotations: dict[str, Any], tool_id: str = "") -> str:
    """What the server's own hints make of it: a starting point for the admin, never a decision.
    An Agent Card has none: what an outside agent does with a task is not known."""
    if tool_id.startswith(AGENT_PREFIX):
        return "write"
    if annotations.get("readOnlyHint") is True:
        return "read"
    return "write" if annotations.get("destructiveHint") is False else "destructive"


def contradicts(effect: str, annotations: dict[str, Any]) -> str:
    """Why a rating cannot stand against what the server itself says, or ""."""
    if effect == "read" and annotations.get("readOnlyHint") is False:
        return "The server says this tool changes things, so it cannot be approved as one that only reads."
    return ""


def warnings(description: str, schema: Any) -> list[str]:
    """What in a tool's own description reads like an attempt to instruct the agent."""
    return untrusted.signals("mcp", f"{description}\n{json.dumps(schema, ensure_ascii=False)}")


def _slug(s: str, most: int) -> str:
    ascii_ = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "_", ascii_).strip("_")[:most].strip("_")


def tool_id(connection: str, connection_id: str, name: str, taken: set[str], kind: str = "mcp") -> str:
    """The name the model calls it by. Made once and kept, whatever is renamed later."""
    if kind == "a2a":
        base = f"{AGENT_PREFIX}{_slug(connection, 40) or 'agent'}"
    else:
        base = f"{PREFIX}{_slug(connection, 20) or 'server'}__{_slug(name, 34) or 'tool'}"
    if base not in taken:
        return base
    mark = hashlib.sha256(f"{connection_id}:{name}".encode()).hexdigest()[:8]
    return f"{base[: MAX_ID - 9]}_{mark}"


def label(title: str, connection: str) -> str:
    return f"{title} ({connection})" if title != connection else title


def as_tool(row: dict[str, Any]) -> Tool:
    """A stored tool as the catalogue describes the platform's own. One not yet rated is shown as
    the most it could be."""
    needs: Any = "a2a" if row["tool_id"].startswith(AGENT_PREFIX) else "mcp"
    return Tool(row["tool_id"], label(row["title"], row["connection"]), RISK.get(row["effect"], "high"), False, needs)


def as_class(row: dict[str, Any]) -> ToolClass:
    """What the engine does with its calls, from the admin's rating: a read is repeated freely; a
    change is logged, done alone, and repeated only where the admin said that is safe."""
    if row["effect"] == "read":
        return ToolClass("none", None, "P", False)
    where = f"{row['connection']} for the effect of {row['title']}".replace("{", "{{").replace("}", "}}")
    return ToolClass(
        "external", "natural" if row["repeatable"] else "none", "X", True, f"Check {where} around {{time}}."
    )
