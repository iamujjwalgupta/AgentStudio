"""The class of one call (Phase 1b stage 7): for most tools it is the tool's (classes.py), but
two tools are safe to repeat for some calls and not others, depending on what the call does
and on what its connection declares.

http_request, by method and by the connection's `retries` setting:
    GET, HEAD, OPTIONS          A  reads: repeating changes nothing
    PUT, DELETE                 A  when retries is "http" or "idempotency-key": the API follows
                                   HTTP semantics (RFC 9110 §9.2.2), so a repeat leaves the same state
    POST, PATCH                 B  when retries is "idempotency-key": the call sends
                                   `Idempotency-Key: <action key>` (or the connection's
                                   `idempotencyHeader`) and the API deduplicates on it
    anything else               D  (no setting, or "none")

sql_execute, by the connection's `markChanges` setting (true):
    C  the statement and a marker row (agent_studio_changes, in that database) commit in one
       transaction, so a repeat finds the marker and changes nothing (actions_data.py)

The settings are an admin's statement about the system on the other side; without them a call
stays D and is never repeated blind. Anything unexpected (a connection that cannot be found, an
odd value) gives the tool's own class, which is never less safe.
"""

from collections.abc import Mapping
from typing import Any

from app.engine.context import ToolContext
from app.export.js import text
from app.tools.classes import ToolClass, class_of

_HTTP = class_of("http_request")
HTTP_READ = ToolClass("external", "natural", "X", True, _HTTP.verify_hint)
HTTP_REPEATABLE = ToolClass("external", "natural", "X", True, _HTTP.verify_hint)
HTTP_KEYED = ToolClass("external", "keyed", "X", True, _HTTP.verify_hint)
SQL_MARKED = ToolClass("external", "lookup", "X", True, class_of("sql_execute").verify_hint)

READS = frozenset({"GET", "HEAD", "OPTIONS"})
IDEMPOTENT = frozenset({"PUT", "DELETE"})
RETRIES = frozenset({"none", "http", "idempotency-key"})


def http_retries(config: Mapping[str, Any]) -> str:
    """What an HTTP connection says its API does with a repeated call: none, http or
    idempotency-key (anything else is none)."""
    value = text(config.get("retries") or "none").strip().lower()
    return value if value in RETRIES else "none"


def http_class(method: Any, config: Mapping[str, Any]) -> ToolClass:
    m = text(method or "").strip().upper()
    retries = http_retries(config)
    if m in READS:
        return HTTP_READ
    if m in IDEMPOTENT and retries in ("http", "idempotency-key"):
        return HTTP_REPEATABLE
    if retries == "idempotency-key":
        return HTTP_KEYED
    return _HTTP


def marks_changes(config: Mapping[str, Any]) -> bool:
    return config.get("markChanges") is True or config.get("markChanges") == "yes"


def _config(ctx: ToolContext, kind: str, name: Any) -> Mapping[str, Any] | None:
    from app.tools.actions_data import config_of, conn_of

    try:
        return config_of(conn_of(ctx, kind, name))
    except Exception:  # noqa: BLE001 - no such connection: the tool will say so when it runs
        return None


def call_class(tool_id: str, args: Any, ctx: ToolContext) -> ToolClass:
    """The class this call is carried out under (actions.perform)."""
    given = args if isinstance(args, Mapping) else {}
    if tool_id == "http_request":
        cfg = _config(ctx, "http", given.get("connection"))
        return http_class(given.get("method"), cfg) if cfg is not None else class_of(tool_id)
    if tool_id == "sql_execute":
        cfg = _config(ctx, "postgres", given.get("connection"))
        return SQL_MARKED if cfg is not None and marks_changes(cfg) else class_of(tool_id)
    return class_of(tool_id)
