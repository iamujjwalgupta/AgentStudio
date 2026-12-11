# ruff: noqa: F811 - pytest fixtures imported from other test modules
"""The action log cannot be bypassed (Phase 1b, ADR-006): with ACTION_LOG_ENABLED on, every
call of a logged tool is carried out through actions.perform, which records it before and
after, so a run that stops is never left with an effect the log does not know of.

Two guards:

1. Structural. Every place in app/ that carries out a tool (`await <tool>.run(args, ctx)`) is
   inside perform's execute (orchestrator._runner), or on the branch an `is_logged(...)` test
   sends unlogged calls to, or in the ADK runtime, which keeps its own log and stays off until
   Phase 2. A new call site fails here, by file and line, until it goes through perform.
2. Behavioural. Every logged tool is called through the real engine, held for approval or
   not, with each tool's code replaced by one that records what it was given. perform hands a
   logged call its action key (ctx.extra["action_key"]) only while carrying it out, so a call
   that arrives without its own key did not come through perform."""

import ast
from pathlib import Path
from typing import Any

import pytest

from app.engine.actions import idempotency_key, is_logged
from app.engine.orchestrator import resume_after_approvals
from app.tools import registry
from app.tools.catalog import TOOLS
from app.tools.classes import class_of
from tests.conftest import needs_db
from tests.test_engine_action_log import WRITER, Model, ws  # noqa: F401 - fixtures
from tests.test_figures import call, say
from tests.test_held_actions import no_waiting  # noqa: F401 - fixtures

APP = Path(__file__).resolve().parents[1] / "app"
LOGGED = sorted(t for t in TOOLS if class_of(t).logged)

# Call sites allowed to carry out a tool without perform, and why.
ADK = {
    "adk/actions.py": "the ADK runtime's own logged path (ADR-002); ADK is off until Phase 2",
    "adk/tools.py": "the ADK runtime's tool adapter; ADK is off until Phase 2",
}


# --- 1. structural ------------------------------------------------------------------------------


def _tool_runs(tree: ast.AST) -> list[tuple[ast.Await, list[ast.AST]]]:
    """Every `await X.run(a, b)` in the module, with the nodes that enclose it."""
    found: list[tuple[ast.Await, list[ast.AST]]] = []

    def walk(node: ast.AST, path: list[ast.AST]) -> None:
        if (
            isinstance(node, ast.Await)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Attribute)
            and node.value.func.attr == "run"
            and len(node.value.args) == 2
        ):
            found.append((node, path))
        for child in ast.iter_child_nodes(node):
            walk(child, [*path, node])

    walk(tree, [])
    return found


def _calls(node: ast.AST, name: str) -> bool:
    return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == name for n in ast.walk(node))


def _allowed(node: ast.Await, path: list[ast.AST]) -> str | None:
    """Why this call site may carry out a tool, or None when nothing allows it."""
    functions = [n.name for n in path if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]
    if functions[-2:] == ["_runner", "run"]:
        return "perform's execute"
    # On the branch an is_logged(...) test sends unlogged calls to: `if ... is_logged(...): perform else: run`.
    for parent, child in zip(path, [*path[1:], node], strict=True):
        if isinstance(parent, ast.If) and _calls(parent.test, "is_logged") and child in parent.orelse:
            return "the unlogged branch of an is_logged test"
    return None


def test_every_place_that_carries_out_a_tool_goes_through_the_log():
    seen: dict[str, list[str]] = {}
    bypasses: list[str] = []
    for f in sorted(APP.rglob("*.py")):
        rel = f.relative_to(APP).as_posix()
        for node, path in _tool_runs(ast.parse(f.read_text(encoding="utf-8"))):
            why = ADK.get(rel) or _allowed(node, path)
            if why is None:
                bypasses.append(f"app/{rel}:{node.lineno}")
            else:
                seen.setdefault(why, []).append(f"{rel}:{node.lineno}")
    assert bypasses == [], f"tools carried out outside actions.perform: {bypasses}"
    # The guard is looking at the real call sites, not none at all.
    assert len(seen["perform's execute"]) == 1
    assert len(seen["the unlogged branch of an is_logged test"]) == 2, seen
    assert sorted(seen) == sorted({"perform's execute", "the unlogged branch of an is_logged test", *ADK.values()})


def test_only_the_registry_reaches_a_tools_code():
    """ToolDef.run is the one way in: nothing reads the runner table around it."""
    readers = [
        f"app/{f.relative_to(APP).as_posix()}"
        for f in APP.rglob("*.py")
        if f.name != "registry.py" and ("_RUNNERS" in (t := f.read_text(encoding="utf-8")) or "_PREFLIGHTS" in t)
    ]
    assert readers == []


def test_a_bypass_would_be_caught():
    """The structural guard itself: a direct run outside perform and outside the unlogged branch."""
    planted = ast.parse(
        "async def f(d, args, ctx):\n"
        "    if is_logged('x', args):\n"
        "        out = await perform()\n"
        "    out = await d.run(args, ctx)\n"
    )
    [(node, path)] = _tool_runs(planted)
    assert _allowed(node, path) is None
    unlogged = ast.parse(
        "async def f(d, args, ctx):\n"
        "    if is_logged('x', args):\n"
        "        out = await perform()\n"
        "    else:\n"
        "        out = await d.run(args, ctx)\n"
    )
    [(node, path)] = _tool_runs(unlogged)
    assert _allowed(node, path) == "the unlogged branch of an is_logged test"


# --- 2. behavioural -----------------------------------------------------------------------------

ARGS: dict[str, dict[str, Any]] = {"query_files": {"sql": "select 1", "save_as": "view"}}
# query_files is offered only to an agent that takes a file.
TAKES_FILE = {"query_files": [{"label": "Ledger", "key": "ledger", "type": "file"}]}


@pytest.fixture
def recorded(monkeypatch) -> list[dict[str, Any]]:
    """Every logged tool's code replaced by one that records each call and the key it carried."""
    registry._load()
    calls: list[dict[str, Any]] = []

    def stand_in(tid: str) -> Any:
        async def run(args: dict, ctx: Any) -> Any:
            calls.append({"tool": tid, "args": args, "key": ctx.extra.get("action_key"), "run": ctx.run_id})
            return {"ok": True}

        return run

    async def fine(args: dict, ctx: Any) -> None:
        return None

    for tid in LOGGED:
        monkeypatch.setitem(registry._RUNNERS, tid, stand_in(tid))
        monkeypatch.setitem(registry._PREFLIGHTS, tid, fine)
    return calls


@needs_db
@pytest.mark.parametrize("tool", LOGGED)
async def test_every_logged_tool_is_carried_out_through_perform(ws, recorded, tool):
    args = ARGS.get(tool, {"x": 1})
    assert is_logged(tool, args)
    spec = {
        **WRITER,
        "name": f"Uses {tool}",
        "tools": [{"id": tool, "gate": "auto"}],
        "inputs": TAKES_FILE.get(tool, []),
    }
    model = Model(call((tool, args)), *(say("Done.") for _ in range(4)))
    run_id = await ws["start"](spec, model)

    held = (await ws["row"](run_id))["status"] == "awaiting_approval"
    # The approval path is covered too: a high-risk action is always held, whatever its gate says.
    assert held or tool != "sql_execute"
    if held:  # held for a person (the approval floor): carried out once approved
        assert recorded == [], "nothing is carried out before it is approved"
        await ws["decide"](run_id)
        await resume_after_approvals(ws["deps"](model), run_id, ws["user"])

    r = await ws["row"](run_id)
    assert r["status"] == "completed", r["error"]
    [made] = recorded
    [(logged_tool, call_id, key, state)] = await ws["log"](run_id)
    assert (made["tool"], made["run"], logged_tool, state) == (tool, run_id, tool, "done")
    assert made["key"] == key == idempotency_key(run_id, call_id), "carried out by perform, under its own key"
