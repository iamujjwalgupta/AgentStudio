"""The documents a run may open: the files it was given, and the files it wrote.

A run is given a file through one of its agent's file inputs, by the run form or a
chat message (a chat carries its files from turn to turn). It also reaches the files
it wrote itself and, in a chat, the files earlier turns wrote. Nothing else in the
workspace: an agent that could open any upload picked another period's trial balance
it had not been given (Phase 0, case A09), and in finance a file nobody handed the
agent is data nobody approved for that run.

A file given by name is the document of that name uploaded before the run started: a
file of the same name uploaded later is a different file.
"""

from typing import Any

from app.engine.context import ToolContext
from app.export.js import text, trim
from app.export.prompt import normalise_inputs

LIMIT = 200


async def given_files(ctx: ToolContext) -> list[str]:
    """The run's file input values, as given: document names or ids."""
    if not ctx.run_id:
        return []
    run = await ctx.deps.one(
        "select spec, inputs from runs where id = cast(:r as uuid) and org_id = cast(:o as uuid)",
        r=ctx.run_id,
        o=ctx.org_id,
    )
    spec = (run or {}).get("spec") or {}
    values = (run or {}).get("inputs") or {}
    out: list[str] = []
    for i in normalise_inputs(spec.get("inputs") if isinstance(spec, dict) else None):
        if i["type"] != "file" or not isinstance(i["key"], str) or not isinstance(values, dict):
            continue
        v = trim(text("" if values.get(i["key"]) is None else values.get(i["key"])))
        if v and v not in out:
            out.append(v)
    return out


async def run_documents(ctx: ToolContext) -> list[dict[str, Any]]:
    """The documents this run may open, newest first: id, name, mime, path, size_bytes."""
    if not ctx.run_id:
        return []
    given = await given_files(ctx)
    return await ctx.deps.q(
        f"""with me as (select id, chat_id, started_at from runs
                         where id = cast(:r as uuid) and org_id = cast(:o as uuid))
            select d.id::text as id, d.name, d.mime, d.path, d.size_bytes
              from documents d, me
             where d.org_id = cast(:o as uuid)
               and (d.run_id = me.id
                    or (me.chat_id is not null
                        and d.run_id in (select id from runs where chat_id = me.chat_id and org_id = cast(:o as uuid)))
                    or ((d.id::text = any(cast(:given as text[])) or lower(d.name) = any(cast(:lowered as text[])))
                        and d.created_at <= coalesce(me.started_at, now())
                        -- A file an evaluation wrote never stands in for one of the same name.
                        and not exists (select 1 from runs e where e.id = d.run_id and e.eval_result_id is not null)))
             order by d.created_at desc
             limit {LIMIT}""",
        r=ctx.run_id,
        o=ctx.org_id,
        given=given,
        lowered=[g.lower() for g in given],
    )


def find_document(docs: list[dict[str, Any]], name: Any) -> dict[str, Any] | None:
    """A document by id or name (exact, then any case), newest first."""
    want = text(name)
    return next(
        (d for d in docs if d["id"] == want or d["name"] == want),
        next((d for d in docs if d["name"].lower() == want.lower()), None),
    )


def not_given(name: Any, docs: list[dict[str, Any]], what: str = "document") -> str:
    """Why a file cannot be opened, naming only what this run may open."""
    names = list(dict.fromkeys(d["name"] for d in docs))
    listed = ", ".join(names[:20]) if names else "none"
    return (
        f'No {what} named "{text(name)}" was given to this run. An agent opens only the files given to its run '
        f"and the files it wrote. Files this run can open: {listed}"
    )


async def written_by_call(ctx: ToolContext, key: str) -> dict[str, Any] | None:
    """The file a run's call already wrote, by the call's action key (write_file under the
    action log): repeated after the run stopped, the call is answered with it."""
    return await ctx.deps.one(
        """select id::text as id, name, size_bytes from documents
            where org_id = cast(:o as uuid) and run_id = cast(:r as uuid) and action_key = :k""",
        o=ctx.org_id,
        r=ctx.run_id,
        k=key,
    )
