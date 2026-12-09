"""A run opens only the files it was given and the files it (or its conversation) wrote.

Phase 0, case A09: an agent asked to check a trial balance without the prior month's
was able to open last month's file from the workspace, which nobody had given it."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.engine.context import Deps, ToolContext
from app.tools.actions_data import query_files, read_document, uploaded_table
from app.tools.run_documents import run_documents
from tests.conftest import make_settings, needs_db

pytestmark = needs_db

SPEC: dict[str, Any] = {
    "name": "Trial balance check",
    "inputs": [
        {"key": "trial_balance", "label": "Trial balance", "type": "file", "required": True},
        {"key": "prior", "label": "Prior trial balance", "type": "file"},
        {"key": "period", "label": "Period", "type": "text"},
    ],
}
CSV = "Account code,Account name,Debit,Credit\n1000,Cash,100.00,\n2000,Payables,,100.00\n"


@pytest.fixture
async def world(seed, tmp_path):
    """Ann's workspace: a run given one file, with other files around it."""
    ann = await seed.person("Ann")
    bob = await seed.person("Bob")
    org = ann["org"]
    agent = await seed.agent(org, "Trial balance check", spec=SPEC)
    path = tmp_path / "tb.csv"
    path.write_text(CSV, encoding="utf-8")

    async def doc(name: str, *, org_id: str = org, run: str | None = None, minutes: int = -5) -> str:
        [(i,)] = await seed.sql(
            """insert into documents (org_id, name, mime, path, size_bytes, run_id, created_at)
               values (cast(:o as uuid), :n, 'text/csv', :p, 10, cast(:r as uuid), now() + make_interval(mins => :m))
               returning id::text""",
            o=org_id,
            n=name,
            p=str(path),
            r=run,
            m=minutes,
        )
        return i

    async def run(chat: str | None = None, inputs: dict | None = None) -> str:
        [(i,)] = await seed.sql(
            """insert into runs (org_id, agent_id, spec, status, started_at, inputs, chat_id)
               values (cast(:o as uuid), cast(:a as uuid), cast(:s as jsonb), 'running', now(),
                       cast(:i as jsonb), cast(:c as uuid)) returning id::text""",
            o=org,
            a=agent,
            s=json.dumps(SPEC),
            i=json.dumps(inputs or {}),
            c=chat,
        )
        return i

    [(chat,)] = await seed.sql(
        """insert into chats (org_id, agent_id, user_id, title)
           values (cast(:o as uuid), cast(:a as uuid), cast(:u as uuid), 'September') returning id::text""",
        o=org,
        a=agent,
        u=ann["id"],
    )
    earlier_turn = await run(chat)
    other_chat_run = await run()
    me = await run(chat, {"trial_balance": "TB_Sep.csv", "period": "TB_Aug.csv"})
    ids = {
        "given": await doc("TB_Sep.csv"),
        "given_again_later": await doc("TB_Sep.csv", minutes=5),
        "prior_not_given": await doc("TB_Aug.csv"),
        "written_by_me": await doc("report.md", run=me, minutes=1),
        "written_earlier_in_chat": await doc("notes.md", run=earlier_turn),
        "written_elsewhere": await doc("other.md", run=other_chat_run),
        "other_workspace": await doc("TB_Sep.csv", org_id=bob["org"]),
    }
    deps = Deps(async_sessionmaker(seed.engine, expire_on_commit=False), httpx.AsyncClient(), make_settings())
    ctx = ToolContext(deps=deps, org_id=org, user_id=ann["id"], connections={}, skills=[], run_id=me)
    yield ctx, ids
    await seed.sql("delete from documents where org_id = cast(:o as uuid)", o=bob["org"])


async def test_a_run_opens_what_it_was_given_and_what_it_wrote(world):
    ctx, ids = world
    got = {d["id"] for d in await run_documents(ctx)}
    assert got == {ids["given"], ids["written_by_me"], ids["written_earlier_in_chat"]}


async def test_a_text_input_that_names_a_file_does_not_give_it(world):
    # "period" is a text input: its value names TB_Aug.csv, but only file inputs give files.
    ctx, ids = world
    assert ids["prior_not_given"] not in {d["id"] for d in await run_documents(ctx)}


async def test_files_outside_the_run_cannot_be_read_or_queried_or_named(world):
    ctx, _ = world
    with pytest.raises(RuntimeError) as e:
        await read_document({"name": "TB_Aug.csv"}, ctx)
    msg = str(e.value)
    assert msg.startswith('No document named "TB_Aug.csv" was given to this run.')
    # The refusal names what the run can open, never the rest of the workspace.
    assert "other.md" not in msg and "TB_Sep.csv" in msg
    with pytest.raises(RuntimeError, match="was given to this run"):
        await query_files({"files": ["TB_Aug.csv"], "list_tables": True}, ctx)
    with pytest.raises(RuntimeError, match="was given to this run"):
        await uploaded_table(ctx, "TB_Aug.csv")


async def test_listing_shows_only_the_run_s_files(world):
    ctx, _ = world
    listed = await read_document({}, ctx)
    assert sorted(d["name"] for d in listed["documents"]) == ["TB_Sep.csv", "notes.md", "report.md"]


async def test_the_given_file_is_the_one_uploaded_before_the_run_started(world):
    ctx, ids = world
    [table] = (await query_files({"list_tables": True}, ctx))["tables"]
    assert table["table"] == "trial_balance" and table["file"] == "TB_Sep.csv"
    assert ids["given_again_later"] not in {d["id"] for d in await run_documents(ctx)}


async def test_without_a_run_there_are_no_files(world):
    ctx, _ = world
    ctx.run_id = None
    assert await run_documents(ctx) == []
    assert (await read_document({}, ctx))["documents"] == []


def test_the_module_is_where_tools_find_documents():
    # Every tool that opens a document goes through run_documents: no other query of
    # the documents table may stand in for it.
    tools = Path(__file__).resolve().parents[1] / "app" / "tools"
    for f in tools.glob("*.py"):
        if f.name == "run_documents.py":
            continue
        assert "from documents" not in f.read_text(encoding="utf-8"), f.name
