"""Moves a workspace's agents to ADK, or back to Classic, from the server itself.

    python -m app.runtime_move list    --workspace "Acme"
    python -m app.runtime_move adk     --workspace "Acme" [--agent "Invoice checker" ...] [--apply]
    python -m app.runtime_move classic --workspace "Acme" [--agent ...] [--apply]

A rehearsal unless --apply is given: every agent is moved for real, checked, and the move undone, so
what it says is what would happen. `adk` needs ADK_RUNTIME_ENABLED, `classic` does not. The same
move as on the Agent runtime page, with the same checks and audit entries
(app/repositories/runtime_move.py).
"""

import argparse
import asyncio
import sys
from typing import Any

import httpx
from sqlalchemy import text

from app.core.config import Settings, get_settings
from app.db.session import build_engine, build_sessionmaker
from app.db.tenancy import workspace
from app.engine.context import Deps
from app.repositories import runtime_move as store

ACTOR = {"id": None, "name": "Command line on the server"}


async def run(settings: Settings, what: str, name: str, only: list[str], apply: bool) -> int:
    engine = build_engine(settings.database_url)
    try:
        async with httpx.AsyncClient() as http, build_sessionmaker(engine)() as session:
            deps = Deps(build_sessionmaker(engine), http, settings)
            found = (
                await session.execute(
                    text("select id::text, name from orgs where id::text = lower(:n) or name = :n"), {"n": name}
                )
            ).all()
            if len(found) != 1:
                why = "There is no such workspace." if not found else "Several workspaces have that name: give its id."
                print(why, file=sys.stderr)
                return 1
            org_id = found[0][0]
            with workspace(org_id):
                enabled = settings.adk_runtime_enabled
                agents = await store.overview(session, org_id, deps.keys, adk_enabled=enabled)
                await session.rollback()
                unknown = [o for o in only if not any(o in (a["id"], a["name"]) for a in agents)]
                if unknown:
                    print(f"Not an agent in use here: {', '.join(unknown)}", file=sys.stderr)
                    return 1
                agents = [a for a in agents if not only or a["id"] in only or a["name"] in only]
                if what == "list":
                    for a in agents:
                        print(_line(a))
                    return 0
                return await _move(session, deps, org_id, what, agents, apply)
    finally:
        await engine.dispose()


def _line(a: dict[str, Any]) -> str:
    where = f"v{a['version']}" if a["version"] else "draft"
    said = f"  cannot move: {' '.join(a['problems'])}" if a["problems"] else ""
    return f"{a['runtime']:<8}{where:<7}{a['name']}  ({a['id']}){said}"


async def _move(session: Any, deps: Deps, org_id: str, to: str, agents: list[dict[str, Any]], apply: bool) -> int:
    moved = kept = there = 0
    for a in agents:
        done = await store.move(
            session, org_id, ACTOR, a["id"], to, deps.keys, adk_enabled=deps.settings.adk_runtime_enabled
        )
        if apply:
            await session.commit()
        else:
            await session.rollback()
        if done.problems:
            kept += 1
            print(f"kept    {done.name}: {' '.join(done.problems)}")
        elif done.moved:
            moved += 1
            print(f"moved   {done.name}: {f'version {done.version}' if done.version else 'its draft'}")
        else:
            there += 1
    print(f"{moved} moved, {kept} kept where they are, {there} there already.")
    if not apply:
        print("A rehearsal: nothing was changed. Give --apply to carry it out.")
    return 1 if kept else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Moves a workspace's agents to ADK, or back to Classic.")
    p.add_argument("what", choices=("list", "adk", "classic"))
    p.add_argument("--workspace", required=True, help="its name or id")
    p.add_argument("--agent", action="append", default=[], help="its name or id; every agent in use when left out")
    p.add_argument("--apply", action="store_true", help="carry it out; without this it is only rehearsed")
    a = p.parse_args(argv)
    return asyncio.run(run(get_settings(), a.what, a.workspace, a.agent, a.apply))


if __name__ == "__main__":
    raise SystemExit(main())
