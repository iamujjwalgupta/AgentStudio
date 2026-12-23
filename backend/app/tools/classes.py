"""What each tool does to the world, how a retry of it is made safe, and what may run beside
it: the classes of docs/adr/evidence/tool-inventory.md, one entry per tool in catalog.TOOLS.

Phase 1a records them and nothing reads them yet: tests/test_tool_classes.py fails when a
tool is registered without an entry, so none can be added unclassified. The action log
(Phase 1b) reads `idempotency` and `verify_hint`; the ADK adapter (Phase 2) reads
`concurrency` through `may_run_together`. Until then every turn runs one call at a time.

effect:
    none      reads only
    internal  writes platform rows or files, inside the workspace
    external  changes something outside the platform
idempotency (ADR-006 §2.3; `None` for a read, which is repeated freely):
    natural          A: the same input gives the same end state
    keyed            B: the target deduplicates on a key we send
    lookup           C: we search the target for our key marker, then create if absent
    lookup_internal  C-int: as C, the marker being the action key on the platform's own row
    none             D: neither; never retried automatically, a person checks the outcome
concurrency:
    P  no side effects, and no dependence on another call in the same turn
    R  reads or writes run-scoped state a later call in the turn may depend on
    X  an external write: runs alone, in the order the model asked
"""

from collections.abc import Iterable
from typing import Literal, NamedTuple

from app.tools import scope

Effect = Literal["none", "internal", "external"]
Idempotency = Literal["natural", "keyed", "lookup", "lookup_internal", "none"]
Concurrency = Literal["P", "R", "X"]


class ToolClass(NamedTuple):
    effect: Effect
    idempotency: Idempotency | None
    concurrency: Concurrency
    # Whether its calls go through the action log (query_files: only when it saves a view).
    logged: bool
    # Where a person looks to tell whether a class-D call happened ("Did this happen?").
    verify_hint: str | None = None
    # The class it moves to once its Phase 1b change lands (tool-inventory.md §3).
    planned: Idempotency | None = None


_READ = ToolClass("none", None, "P", False)

CLASSES: dict[str, ToolClass] = {
    "web_search": _READ,
    "fetch_url": _READ,
    "read_document": _READ,
    "load_skill": _READ,
    "load_skill_resource": _READ,
    "github_read_file": _READ,
    "jira_search_issues": _READ,
    "kv_get": _READ,
    "sql_query": _READ,
    # Upserts its saved view on (run_id, name); later calls in the run read it.
    "query_files": ToolClass("internal", "natural", "R", True),
    # Each finds its own earlier effect by the call's action key, stored on the row it makes
    # (documents.action_key, deliverables.action_key, runs.parent_action_key; Phase 1b stage 4):
    # repeated after a run stopped, it answers with that row instead of making a second one.
    "write_file": ToolClass("internal", "lookup_internal", "R", True),
    "present_result": ToolClass("internal", "lookup_internal", "R", True),
    "invoke_agent": ToolClass("internal", "lookup_internal", "R", True),
    "kv_set": ToolClass("external", "natural", "X", True),
    "s3_upload_file": ToolClass("external", "natural", "X", True),
    "send_email": ToolClass(
        "external", "none", "X", True,
        "Check the recipients' inboxes or your sent mail for the subject {subject} around {time}.",
    ),
    # D by default. Per call (call_class.py): GET/HEAD/OPTIONS are A; PUT/DELETE are A when
    # the connection says its API follows HTTP semantics; POST/PATCH are B when it says the API
    # honours an Idempotency-Key header. Every call stays X.
    "http_request": ToolClass(
        "external", "none", "X", True,
        "Check {connection}'s system for the effect of {method} {path} around {time}.",
    ),
    # C (stage 7): each issue carries the call's action key as a marker; repeated after a run
    # stopped, the tool looks for its own issue first. The hint is for when it cannot tell.
    "jira_create_issue": ToolClass(
        "external", "lookup", "X", True, "Search {project} for an issue titled {summary}."
    ),
    "github_create_issue": ToolClass(
        "external", "lookup", "X", True, "Search {repo} for an issue titled {title}."
    ),
    # Slack and Teams incoming webhooks can neither deduplicate nor be searched: D.
    "post_message": ToolClass(
        "external", "none", "X", True, "Look in {channel} for a message around {time} starting “{start}”."
    ),
    "post_teams_message": ToolClass(
        "external", "none", "X", True, "Look in {channel} for a message around {time} starting “{start}”."
    ),
    # D by default; C per call when its connection marks changes (call_class.py): the statement
    # and a marker row commit together in one transaction, so it is made at most once.
    "sql_execute": ToolClass(
        "external", "none", "X", True,
        "Check whether these {count} records already show the change: {purpose}.",
    ),
}  # fmt: skip

# A tool with no entry (an MCP tool outside a run that was given it): never retried, never beside another.
UNRATED = ToolClass("external", "none", "X", True, "Check the system this tool acts on for its effect around {time}.")


def class_of(tool_id: str) -> ToolClass:
    """The platform's own tools by the table above; an MCP tool as its admin rated it, in a run
    that was given it (app/tools/scope.py); anything else is unrated."""
    known = CLASSES.get(tool_id)
    if known is not None:
        return known
    mine = scope.current()
    rated: ToolClass | None = mine.classes.get(tool_id) if mine else None
    return rated or UNRATED


def may_run_together(tool_ids: Iterable[str]) -> bool:
    """Whether one model turn's calls may run at the same time: only when every one is P.
    Any R or X call (or an unrated tool) makes the whole turn run one call at a time."""
    ids = list(tool_ids)
    return len(ids) > 1 and all(class_of(t).concurrency == "P" for t in ids)
