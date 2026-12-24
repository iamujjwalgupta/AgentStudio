"""Moving agents that already exist to ADK, and back to Classic.

Moving publishes the live version again as the next version, with its runtime changed and nothing
else: the database copies the spec, so instructions, sources, tools and their approvals, skills,
limits, masking, the output, the schedule and the team are the same to the letter. The draft
gets the same change, and keeps whatever else was being edited in it. Everything that belongs to the
agent rather than to a version (its runs, chats, API keys, shares, apps, evaluations and their
recordings, its next scheduled run) is not touched. A run under way ends on the runtime it began on:
it works from its own copy of the spec.

- To ADK: only an agent that could be published on ADK as it stands (publish_checks), so one that
  could not work there stays where it is, with the reasons.
- Back to Classic: whenever Classic can run it, whatever else is wrong with it. It also works while
  ADK is switched off.

Each agent is moved in a transaction of its own by whoever may publish, and each move is in the
audit trail.
"""

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.runtime_choice import ADK, ADK_NOT_HERE, CLASSIC, RUNTIMES, classic_problem, runtime_of, team_of
from app.llm.access import Keys
from app.repositories.agent_edit import publish_checks
from app.repositories.identity import write_audit

NOTE = {
    ADK: "Moved to ADK. Nothing else changed.",
    CLASSIC: "Moved back to Classic. Nothing else changed.",
}
ACTION = {ADK: "Moved agent to ADK", CLASSIC: "Moved agent back to Classic"}
RETIRED = "It is retired. Restore it first."
# The one change, made by the database on the stored spec.
CHANGED = {ADK: """({0} || '{{"runtime": "adk"}}'::jsonb)""", CLASSIC: "({0} - 'runtime')"}


@dataclass
class Moved:
    id: str
    name: str = ""
    #: Whether anything was changed. False with no problems: it was there already.
    moved: bool = False
    #: The version published for it; None when only a draft was there to change.
    version: int | None = None
    problems: list[str] = field(default_factory=list)


def _on(spec: Any, runtime: str) -> dict[str, Any]:
    """The spec as it would be on that runtime, for the checks."""
    kept = {k: v for k, v in (spec if isinstance(spec, dict) else {}).items() if k != "runtime"}
    return {**kept, "runtime": ADK} if runtime == ADK else kept


async def _problems(
    session: AsyncSession, org_id: str, agent_id: str, spec: Any, to: str, keys: Keys, adk_enabled: bool
) -> list[str]:
    if to == CLASSIC:
        why = classic_problem(spec)
        return [why] if why else []
    if not adk_enabled:
        return [ADK_NOT_HERE]
    return await publish_checks(session, org_id, _on(spec, ADK), keys, adk_runtime_enabled=True, agent_id=agent_id)


async def move(
    session: AsyncSession,
    org_id: str,
    user: dict[str, Any],
    agent_id: str,
    to: str,
    keys: Keys,
    *,
    adk_enabled: bool,
) -> Moved:
    """Moves one agent, or says why not. The caller commits. `user`: id (None on the command line)
    and name. An agent that was never published has only its draft changed: nothing runs it but the
    person drafting it, so it is checked when it is published, as any draft is."""
    assert to in RUNTIMES
    row = (
        (
            await session.execute(
                # Locked: two moves, or a move and a publish, are carried out one after the other.
                text(
                    """select id::text as id, name, status, published_ver, draft_spec from agents
                        where id = cast(:a as uuid) and org_id = cast(:o as uuid) for update"""
                ),
                {"a": agent_id, "o": org_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        return Moved(agent_id, problems=["It is not an agent of this workspace."])
    out = Moved(row["id"], row["name"])
    if row["status"] == "retired":
        out.problems = [RETIRED]
        return out
    live = (
        (
            await session.execute(
                text("select spec from agent_versions where agent_id = cast(:a as uuid) and version = :v"),
                {"a": agent_id, "v": row["published_ver"]},
            )
        ).scalar()
        if row["published_ver"]
        else None
    )
    live_moves = live is not None and runtime_of(live) != to
    if not live_moves and runtime_of(row["draft_spec"]) == to:
        return out
    if live_moves:
        out.problems = await _problems(session, org_id, agent_id, live, to, keys, adk_enabled)
    elif to == ADK and not adk_enabled:
        out.problems = [ADK_NOT_HERE]
    if out.problems:
        return out
    if live_moves:
        out.version = (
            await session.execute(
                text(
                    f"""insert into agent_versions (agent_id, version, spec, note, created_by)
                        select v.agent_id,
                               (select max(x.version) + 1 from agent_versions x where x.agent_id = v.agent_id),
                               {CHANGED[to].format("v.spec")}, :n, cast(:u as uuid)
                          from agent_versions v where v.agent_id = cast(:a as uuid) and v.version = :v
                        returning version"""
                ),
                {"a": agent_id, "v": row["published_ver"], "n": NOTE[to], "u": user["id"]},
            )
        ).scalar_one()
    await session.execute(
        text(
            f"""update agents set draft_spec = {CHANGED[to].format("draft_spec")},
                       published_ver = coalesce(cast(:v as int), published_ver), updated_at = now()
                 where id = cast(:a as uuid) and org_id = cast(:o as uuid)"""
        ),
        {"a": agent_id, "o": org_id, "v": out.version},
    )
    out.moved = True
    await write_audit(
        session, org_id, user["id"], user["name"], ACTION[to], "agent", agent_id,
        {"name": row["name"], "wasVersion": row["published_ver"], "version": out.version},
    )  # fmt: skip
    return out


async def overview(session: AsyncSession, org_id: str, keys: Keys, *, adk_enabled: bool) -> list[dict[str, Any]]:
    """Every agent in use: where its live version runs (its draft, if it was never published), what
    keeps it from moving, how it did when it was evaluated on ADK, and its runs since it was
    published as it is."""
    p = {"o": org_id}
    agents = (
        (
            await session.execute(
                text(
                    """select a.id::text as id, a.name, a.status, a.published_ver as version, a.draft_spec, v.spec,
                              v.created_at as since
                         from agents a
                         left join agent_versions v on v.agent_id = a.id and v.version = a.published_ver
                        where a.org_id = cast(:o as uuid) and a.status <> 'retired' order by lower(a.name), a.id"""
                ),
                p,
            )
        )
        .mappings()
        .all()
    )
    tested: dict[str, dict[str, Any]] = {}
    for r in (
        await session.execute(
            text(
                # The latest evaluation of the live version on ADK that ended by itself.
                """select b.agent_id::text as agent_id, b.id::text as batch, b.ended_at, b.mode,
                          count(*)::int as cases, count(*) filter (where r.status = 'passed')::int as passed
                     from eval_batches b
                     join agents a on a.id = b.agent_id
                     cross join lateral jsonb_array_elements(b.variants) as t(v)
                     join eval_results r on r.batch_id = b.id and r.variant = t.v->>'key'
                    where b.org_id = cast(:o as uuid) and b.status in ('passed', 'failed')
                      and t.v->>'runtime' = 'adk' and t.v->>'version' = a.published_ver::text
                    group by b.agent_id, b.id, b.ended_at, b.mode
                    order by b.ended_at, b.id"""
            ),
            p,
        )
    ).mappings():
        tested[r["agent_id"]] = {k: r[k] for k in ("batch", "ended_at", "mode", "cases", "passed")}
    runs = {
        r["agent_id"]: {k: r[k] for k in ("total", "failed", "waiting")}
        for r in (
            await session.execute(
                text(
                    """select r.agent_id::text as agent_id, count(*)::int as total,
                              count(*) filter (where r.status = 'failed')::int as failed,
                              count(*) filter (where r.status = 'awaiting_approval')::int as waiting
                         from runs r join agents a on a.id = r.agent_id and a.published_ver = r.version
                        where r.org_id = cast(:o as uuid) and r.eval_result_id is null
                        group by r.agent_id"""
                ),
                p,
            )
        ).mappings()
    }
    out = []
    for a in agents:
        spec = a["spec"] if a["version"] and a["spec"] is not None else a["draft_spec"]
        runtime = runtime_of(spec)
        to = CLASSIC if runtime == ADK else ADK
        # A draft is checked when it is published.
        problems = (
            await _problems(session, org_id, a["id"], spec, to, keys, adk_enabled)
            if a["version"] and (to == CLASSIC or adk_enabled)
            else []
        )
        out.append(
            {
                "id": a["id"],
                "name": a["name"],
                "status": a["status"],
                "version": a["version"],
                "runtime": runtime,
                "draftRuntime": runtime_of(a["draft_spec"]),
                "team": team_of(spec) is not None,
                "problems": problems,
                "tested": tested.get(a["id"]),
                "since": a["since"],
                "runs": runs.get(a["id"], {"total": 0, "failed": 0, "waiting": 0}),
            }
        )
    return out
