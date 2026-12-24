"""Building an agent: the agent page's data, creating and saving drafts, publishing,
the Brief step's lookups, version diffs, team settings, and compiling a brief into a
spec. Ports of the Next.js agent page (src/app/(app)/agents/[id]/page.tsx) and its
routes (src/app/api/agents, src/app/api/compile), with src/lib/agent-list.ts
(domainTaxonomy, similarAgents, agentNamed, skillUsage), enginesFor in
src/lib/models.ts and compileBrief in src/lib/ai.ts.
"""

import contextlib
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain import mcp
from app.domain.providers import PROVIDER_LABEL
from app.domain.spec import empty_spec
from app.engine import delegation
from app.export.js import get, or_, trim, truthy
from app.export.js import text as js_text
from app.llm.access import AccessError, Keys, engine_access, gemini_access
from app.llm.drafting import draft_text, extract_json
from app.llm.metering import Meter
from app.repositories import mcp as mcp_store
from app.repositories.agents import BASE
from app.repositories.skills import skills_for, spec_skill_ids
from app.repositories.workspace_key import DEFAULT_MODEL
from app.tools.registry import tool_by_id

MODEL_KINDS = ("gemini", "anthropic", "openai", "azure_openai", "openai_compatible")
ARCHETYPES = ("analyst", "author", "operator", "sentinel")


def selectable_tools() -> list[dict[str, Any]]:
    """The tools a person may grant an agent (implicit ones are the runtime's business)."""
    from app.tools.catalog import TOOLS

    out = []
    for tid, t in TOOLS.items():
        if t.implicit:
            continue
        d = tool_by_id(tid)
        assert d is not None
        out.append({"id": t.id, "label": t.label, "description": d.description, "risk": t.risk, "needs": t.needs})
    return out


async def grantable_tools(session: AsyncSession, org_id: str) -> list[dict[str, Any]]:
    """selectable_tools, and the MCP tools an admin of this workspace has approved: each with the
    server it belongs to, which the agent has to be given as well."""
    own = [r for r in await mcp_store.workspace_tools(session, org_id) if not mcp_store.problem_of(r, r["tool_id"])]
    out = selectable_tools()
    for r in own:
        t = mcp.as_tool(r)
        out.append(
            {
                "id": t.id,
                "label": t.label,
                "description": r["description"],
                "risk": t.risk,
                "needs": t.needs,
                "connectionId": r["connection_id"],
            }
        )
    return out


async def _rows(session: AsyncSession, sql: str, **p: Any) -> list[dict[str, Any]]:
    return [dict(r) for r in (await session.execute(text(sql), p)).mappings().all()]


async def _one(session: AsyncSession, sql: str, **p: Any) -> dict[str, Any] | None:
    rows = await _rows(session, sql, **p)
    return rows[0] if rows else None


# ── the Brief step's lists ───────────────────────────────────────────────────────


async def domain_taxonomy(session: AsyncSession, org_id: str) -> list[dict[str, Any]]:
    """Every industry, process and function combination in use, with how many agents use it."""
    return await _rows(
        session,
        f"""with b as ({BASE})
            select industry, process, process_name, count(*)::int as n
              from b
             where b.status <> 'retired' and (industry is not null or process is not null)
             group by 1, 2, 3
             order by n desc""",
        org=org_id,
    )


async def similar_agents(
    session: AsyncSession, org_id: str, industry: str | None, process: str | None, exclude: str | None
) -> list[dict[str, Any]]:
    """Live agents in the same industry and/or process, whose brief can be copied."""
    where = ["b.status = 'published'", "coalesce(a2.draft_spec->>'brief', '') <> ''"]
    params: dict[str, Any] = {"org": org_id}
    if industry:
        where.append("b.industry = :industry")
        params["industry"] = industry
    if process:
        where.append("b.process = :process")
        params["process"] = process
    if exclude:
        where.append("b.id <> cast(:exclude as uuid)")
        params["exclude"] = exclude
    return await _rows(
        session,
        f"""with b as ({BASE})
            select b.id::text as id, b.name, a2.draft_spec->>'brief' as brief, b.domain
              from b join agents a2 on a2.id = b.id
             where {" and ".join(where)}
             order by b.updated_at desc
             limit 12""",
        **params,
    )


async def agent_named(session: AsyncSession, org_id: str, name: str, exclude: str | None) -> dict[str, Any] | None:
    """Another agent in the workspace with this name, ignoring case and outer spaces."""
    return await _one(
        session,
        """select id::text as id, name from agents
            where org_id = cast(:o as uuid) and lower(trim(name)) = lower(trim(:n))
              and (cast(:x as uuid) is null or id <> cast(:x as uuid))
            limit 1""",
        o=org_id,
        n=name,
        x=exclude,
    )


async def skill_usage(session: AsyncSession, org_id: str) -> list[dict[str, Any]]:
    """How many agents that are not retired hold each skill, split by process code."""
    return await _rows(
        session,
        f"""with b as ({BASE})
            select s.skill_id, b.process, count(*)::int as n
              from b
              join agents a2 on a2.id = b.id
              cross join lateral jsonb_array_elements_text(
                case when jsonb_typeof(a2.draft_spec->'skills') = 'array' then a2.draft_spec->'skills'
                     else '[]'::jsonb end
              ) as s(skill_id)
             where b.status <> 'retired'
             group by 1, 2""",
        org=org_id,
    )


async def engines_for(session: AsyncSession, org_id: str, keys: Keys) -> list[dict[str, Any]]:
    """The providers this workspace has keys for, each with the model it would use by default."""
    out: list[dict[str, Any]] = []
    with contextlib.suppress(AccessError):  # no Gemini key
        gemini = await gemini_access(session, org_id, keys)
        out.append({"id": "gemini", "label": PROVIDER_LABEL["gemini"], "model": gemini.model})
    rows = await _rows(
        session,
        """select id::text as id, name, kind, config from connections
            where org_id = cast(:o as uuid) and kind in ('anthropic', 'openai', 'azure_openai', 'openai_compatible')
              and (secret_enc is not null or kind = 'openai_compatible')
            order by kind, created_at""",
        o=org_id,
    )
    for r in rows:
        c = r["config"] if isinstance(r["config"], dict) else {}
        e = r["kind"]
        model = (
            js_text(c.get("deployment") or "")
            if e == "azure_openai"
            else js_text(c.get("model") or DEFAULT_MODEL.get(e) or "")
        )  # noqa: E501
        out.append(
            {
                "id": e,
                "label": r["name"] if e == "openai_compatible" else PROVIDER_LABEL[e],
                "model": model,
                "connectionId": r["id"],
                "connectionName": r["name"],
                **({"preset": js_text(c["preset"])} if c.get("preset") else {}),
            }
        )
    return out


# ── the page ─────────────────────────────────────────────────────────────────────


async def page_data(
    session: AsyncSession, org_id: str, agent_id: str, user: Any, keys: Keys, *, adk_enabled: bool = False
) -> dict[str, Any] | None:
    """Everything the agent page shows, as the Next.js page hands it to the builder."""
    from app.domain.agent_perms import can_delete_agent

    agent = await _one(
        session,
        """select a.id::text as id, a.status, a.published_ver, a.draft_spec, a.updated_at, a.created_at,
                  a.next_run_at, a.schedule_caveat, a.owner_id::text as owner_id, us.name as owner_name
             from agents a left join users us on us.id = a.owner_id
            where a.id = cast(:a as uuid) and a.org_id = cast(:o as uuid)""",
        a=agent_id,
        o=org_id,
    )
    if not agent:
        return None
    connections = await _rows(
        session,
        f"""select id::text as id, name, kind, config from connections
             where org_id = cast(:o as uuid) and kind not in {MODEL_KINDS!r} order by name""".replace('"', "'"),
        o=org_id,
    )
    versions = await _rows(
        session,
        """select v.version, v.note, v.created_at, us.name as by from agent_versions v
             left join users us on us.id = v.created_by where v.agent_id = cast(:a as uuid) order by v.version desc""",
        a=agent_id,
    )
    published = (
        await _one(
            session,
            "select spec from agent_versions where agent_id = cast(:a as uuid) and version = :v",
            a=agent_id,
            v=agent["published_ver"],
        )
        if agent["published_ver"]
        else None
    )
    runs = await _rows(
        session,
        """select id::text as id, status, started_at, ended_at, input, trigger, version, dry_run,
                  cost_usd::float8 as cost_usd
             from runs where agent_id = cast(:a as uuid) and eval_result_id is null
            order by started_at desc limit 50""",
        a=agent_id,
    )
    stats = (
        await _one(
            session,
            """select count(*)::int as total,
                  count(*) filter (where status = 'completed')::int as completed,
                  count(*) filter (where status in ('failed', 'rejected'))::int as failed,
                  count(*) filter (where status = 'awaiting_approval')::int as awaiting,
                  count(*) filter (where status = 'running')::int as running,
                  coalesce(sum(cost_usd), 0)::float8 as cost,
                  (avg(extract(epoch from (ended_at - started_at))) filter (where ended_at is not null) * 1000)::float8
                    as avg_ms
             from runs where agent_id = cast(:a as uuid) and eval_result_id is null""",
            a=agent_id,
        )
        or {}
    )
    pending = await _one(
        session,
        """select count(*)::int as n from approvals ap join runs r on r.id = ap.run_id
            where r.agent_id = cast(:a as uuid) and ap.status = 'pending'""",
        a=agent_id,
    )
    skills = await _rows(
        session,
        """select id::text as id, name, label, description, instructions, status from skills
            where org_id = cast(:o as uuid) order by label""",
        o=org_id,
    )
    workspace_agents = await _rows(
        session,
        """select id::text as id, name, description, archetype, status from agents
            where org_id = cast(:o as uuid) and id <> cast(:a as uuid) and status <> 'retired' order by name""",
        o=org_id,
        a=agent_id,
    )
    try:
        taxonomy = await domain_taxonomy(session, org_id)
    except Exception:  # noqa: BLE001 - the page works without it
        await session.rollback()
        taxonomy = []
    try:
        usage = await skill_usage(session, org_id)
    except Exception:  # noqa: BLE001
        await session.rollback()
        usage = []
    draft = agent["draft_spec"] if isinstance(agent["draft_spec"], dict) else {}
    return {
        "agentId": agent["id"],
        "initialSpec": {**empty_spec(), **draft},
        "status": agent["status"],
        "publishedVer": agent["published_ver"],
        "updatedAt": agent["updated_at"],
        "tools": await grantable_tools(session, org_id),
        "connections": connections,
        "skills": skills,
        "versions": versions,
        "runs": runs,
        "timezone": user.timezone,
        "publishedSpec": (published or {}).get("spec"),
        "canPublish": user.can_publish,
        "canDelete": can_delete_agent(user.id, user.can_publish, agent),
        "workspaceAgents": workspace_agents,
        "meta": {
            "ownerName": agent["owner_name"],
            "createdAt": agent["created_at"],
            "nextRunAt": agent["next_run_at"],
            "scheduleCaveat": agent["schedule_caveat"] or "",
            "pendingApprovals": (pending or {}).get("n", 0),
            "runCount": stats.get("total", 0),
            "runStats": {
                "completed": stats.get("completed", 0),
                "failed": stats.get("failed", 0),
                "awaiting": stats.get("awaiting", 0),
                "running": stats.get("running", 0),
                "costUsd": stats.get("cost", 0),
                "avgMs": stats.get("avg_ms"),
            },
        },
        "taxonomy": taxonomy,
        "engines": await engines_for(session, org_id, keys),
        "skillUsage": usage,
        # Whether the builder offers ADK as the agent's runtime (ADK_RUNTIME_ENABLED).
        "adkEnabled": adk_enabled,
    }


#: The process code in a domain such as "Finance · OTC (Order to cash)".
_PROCESS_RX = r"· *([A-Za-z0-9]{2,6}) *(?:\(|$)"


async def start_data(
    session: AsyncSession, org_id: str, user: Any, keys: Keys, *, adk_enabled: bool = False
) -> dict[str, Any]:
    """What the New agent page needs (src/app/(app)/agents/new/page.tsx): briefs of live
    agents to start from, a few per process with the most common processes first, the
    workspace AI key a new agent starts on, and what the builder chooses from."""
    from app.repositories.workspace_key import workspace_key

    try:
        templates = await _rows(
            session,
            """with b as (
                 select name, draft_spec->>'brief' as brief, draft_spec->>'domain' as domain, updated_at,
                        substring(draft_spec->>'domain' from :rx) as process
                   from agents
                  where org_id = cast(:o as uuid) and status = 'published' and coalesce(draft_spec->>'brief', '') <> ''
               ), r as (
                 select b.*, row_number() over (partition by process order by updated_at desc) as rn,
                        count(*) over (partition by process) as n
                   from b where process is not null
               )
               select name, brief, domain, process from r where rn <= 6 order by n desc, process, rn limit 60""",
            o=org_id,
            rx=_PROCESS_RX,
        )
    except Exception:  # noqa: BLE001 - the page works without them
        await session.rollback()
        templates = []
    connections = await _rows(
        session,
        f"""select id::text as id, name, kind, config from connections
             where org_id = cast(:o as uuid) and kind not in {MODEL_KINDS!r} order by name""".replace('"', "'"),
        o=org_id,
    )
    skills = await _rows(
        session,
        """select id::text as id, name, label, description, instructions, status from skills
            where org_id = cast(:o as uuid) order by label""",
        o=org_id,
    )
    workspace_agents = await _rows(
        session,
        """select id::text as id, name, description, archetype, status from agents
            where org_id = cast(:o as uuid) and status <> 'retired' order by name""",
        o=org_id,
    )
    try:
        taxonomy = await domain_taxonomy(session, org_id)
    except Exception:  # noqa: BLE001
        await session.rollback()
        taxonomy = []
    try:
        usage = await skill_usage(session, org_id)
    except Exception:  # noqa: BLE001
        await session.rollback()
        usage = []
    engines = await engines_for(session, org_id, keys)
    # A new agent starts on the workspace AI key; the builder can switch it to any other key.
    try:
        key = await workspace_key(session, org_id, server_gemini_key=bool(keys.server_gemini_key))
    except Exception:  # noqa: BLE001
        await session.rollback()
        key = None
    default_key = (
        {
            "provider": key["provider"],
            **(
                {"providerConnectionId": key["connectionId"]}
                if key["provider"] != "gemini" and key.get("connectionId")
                else {}
            ),
        }
        if key
        else None
    )
    return {
        "templates": templates,
        "defaultKey": default_key,
        "ctx": {
            "tools": await grantable_tools(session, org_id),
            "connections": connections,
            "skills": skills,
            "workspaceAgents": workspace_agents,
            "timezone": user.timezone,
            "canPublish": user.can_publish,
            "taxonomy": taxonomy,
            "skillUsage": usage,
            "engines": engines,
            "adkEnabled": adk_enabled,
        },
    }


# ── publishing ───────────────────────────────────────────────────────────────────


def _led_on_adk(spec: Any) -> bool:
    """Whether the agent leads a team on ADK, which uses its members and none of its own tools."""
    from app.engine.runtime_choice import ADK, runtime_of, team_of

    return runtime_of(spec) == ADK and team_of(spec) is not None


def publish_problems(
    spec: Any, conn_kind_by_id: dict[str, str] | None = None, own_tools: dict[str, dict[str, Any]] | None = None
) -> list[str]:
    """Why a spec may not be published yet: the same checks the Review step shows. `own_tools`:
    the workspace's MCP tools among those it was granted."""
    fails: list[str] = []
    if not truthy(trim(js_text(get(spec, "name") or ""))):
        fails.append("The agent needs a name.")
    steps = get(spec, "steps")
    if not truthy(steps) or not len(steps) or any(not trim(js_text(s)) for s in steps):
        fails.append("Every instruction step must be filled in.")
    tools = get(spec, "tools")
    if (not truthy(tools) or not len(tools)) and not _led_on_adk(spec):
        fails.append("Grant the agent at least one tool.")
    sources = get(spec, "sources")
    for t in tools if isinstance(tools, list) else []:
        if mcp.is_mcp(get(t, "id")):
            fails += _mcp_problems(t, sources, own_tools or {})
            continue
        d = tool_by_id(get(t, "id"))
        if d is None:
            fails.append(f"Unknown tool {js_text(get(t, 'id'))}.")
        elif d.risk != "low" and get(t, "gate") != "approval":
            fails.append(f"{d.label} is {d.risk} risk and must require approval.")
        elif d.needs:
            if not truthy(sources) or not len(sources):
                fails.append(f"{d.label} needs a {d.needs} connection.")
            elif conn_kind_by_id is not None and not any(
                conn_kind_by_id.get(get(s, "connectionId")) == d.needs for s in sources
            ):
                fails.append(f'{d.label} requires an attached connection of type "{d.needs}".')
    trigger = get(spec, "trigger")
    if get(trigger, "type") == "schedule" and not truthy(get(trigger, "schedule")):
        fails.append("Set the schedule.")
    return fails


def _mcp_problems(t: Any, sources: Any, own: dict[str, dict[str, Any]]) -> list[str]:
    row = own.get(get(t, "id"))
    problem = mcp_store.problem_of(row, get(t, "id"))
    if problem or row is None:
        return [problem]
    d = mcp.as_tool(row)
    if d.risk != "low" and get(t, "gate") != "approval":
        return [f"{d.label} is {d.risk} risk and must require approval."]
    if not any(get(s, "connectionId") == row["connection_id"] for s in (sources if isinstance(sources, list) else [])):
        return [f"{d.label} needs {row['connection']} attached."]
    return []


async def team_problems(session: AsyncSession, org_id: str, spec: Any, agent_id: str | None = None) -> list[str]:
    """Why the agent's team could not do its work as things stand. On classic a team is not
    checked before it runs, as before; only a member it could never ask is named."""
    from app.engine.runtime_choice import ADK, ON_ADK_ONLY, runtime_of, team_of

    team = team_of(spec)
    if team is None:
        return []
    names = [js_text(w.get("name") or "A team member") for w in team["workers"]]
    outside = [w.get("toolId") for w in team["workers"]]
    if runtime_of(spec) != ADK:
        return [ON_ADK_ONLY.format(name=n) for n, t in zip(names, outside, strict=True) if mcp.is_mcp(t)]
    rows = await mcp_store.tools_by_id(session, org_id, [t for t in outside if isinstance(t, str)])
    agents = {
        r["id"]: r
        for r in await _rows(
            session,
            "select id::text as id, name, status from agents where org_id = cast(:o as uuid) and id::text = any(:a)",
            o=org_id,
            a=[js_text(w.get("agentId") or "").lower() for w in team["workers"]],
        )
    }
    fails = []
    for w, name in zip(team["workers"], names, strict=True):
        tool = w.get("toolId")
        if mcp.is_mcp(tool):
            row = rows.get(tool)
            problem = mcp_store.problem_of(row, tool)
            if not problem and row is not None and mcp.as_tool(row).risk != "low" and w.get("gate") == "auto":
                problem = f"{name} may change something, so each task for it must require approval."
            fails += [problem] if problem else []
        elif truthy(w.get("endpointUrl")):
            fails.append(delegation.ADDRESS_ONLY.format(name=name))
        else:
            other = agents.get(js_text(w.get("agentId") or "").lower())
            if other is None:
                fails.append(f"{name} is in the team but not an agent of this workspace any more.")
            elif other["id"] == agent_id:
                fails.append("An agent cannot be in its own team.")
            elif other["status"] != "published":
                fails.append(f"{other['name']} is in the team but not published. Publish it first.")
    return fails


async def publish_checks(
    session: AsyncSession,
    org_id: str,
    spec: Any,
    keys: Keys,
    *,
    adk_runtime_enabled: bool = False,
    agent_id: str | None = None,
) -> list[str]:
    """publish_problems, the runtime it asks for must be enabled here, and the model it runs on
    must be reachable: published means anyone can run it."""
    from app.engine.orchestrator import engine_of
    from app.engine.runtime_choice import runtime_problem

    kinds = {
        r["id"]: r["kind"]
        for r in await _rows(
            session, "select id::text as id, kind from connections where org_id = cast(:o as uuid)", o=org_id
        )
    }  # noqa: E501
    granted = get(spec, "tools")
    ids = [get(t, "id") for t in granted] if isinstance(granted, list) else []
    fails = publish_problems(spec, kinds, await mcp_store.tools_by_id(session, org_id, ids))
    fails += await team_problems(session, org_id, spec, agent_id)
    runtime = runtime_problem(spec, adk_runtime_enabled)
    if runtime:
        fails.insert(0, runtime)
    engine = engine_of(spec)
    try:
        await engine_access(
            session, org_id, keys, engine, get(spec, "model") or None, get(spec, "providerConnectionId") or None
        )  # noqa: E501
    except Exception as e:  # noqa: BLE001 - reported with the other problems
        fails.append(
            str(e)
            or f"It runs on {PROVIDER_LABEL[engine]}, and this workspace has no key for it. An admin can add one "
            "under Connections."
        )
    return fails


async def granted_skills(session: AsyncSession, org_id: str, spec: dict[str, Any]) -> list[str]:
    """The spec's skills this workspace owns; others are dropped on save, as a run would drop them."""
    return [s["id"] for s in await skills_for(session, org_id, spec_skill_ids(spec))]


# ── compiling a brief ────────────────────────────────────────────────────────────


def needs(t: dict[str, Any]) -> str:
    return f", requires a {t['needs']} connection" if t["needs"] else ""


def brief_prompt(brief: str, connections: list[dict[str, Any]]) -> str:
    conn_lines = (
        "\n".join(f'- id "{c["id"]}" · {c["name"]} ({c["kind"]})' for c in connections)
        if connections
        else "- (none connected yet)"
    )
    tool_lines = "\n".join(f"- {t['id']} [risk: {t['risk']}{needs(t)}] {t['description']}" for t in selectable_tools())
    return f"""You configure autonomous agents. Convert the user's plain-English brief into a strict agent specification.

CONNECTIONS AVAILABLE TO THIS WORKSPACE
{conn_lines}

TOOLS AVAILABLE
{tool_lines}

RULES
- Only reference connection ids from the list. If the brief needs a source that is not connected, leave sources empty and mention it in purpose.
- Only reference tool ids from the list.
- gate must be "approval" for every tool whose risk is medium or high. Low risk tools may be "auto".
- archetype: analyst (investigates and answers), author (produces a document or message), operator (carries out a process), sentinel (watches for a condition).
- trigger.type: "manual" unless the brief names a cadence ("every Monday", "daily at 8am"), then "schedule" with that cadence in schedule. A sentinel checks on a schedule.
- steps: 3 to 6 plain imperative sentences describing the work in order. No mention of prompts, models or JSON.
- inputs: things the person must supply at run time, if any. Empty array if the agent needs nothing.
- domain: two or three words naming the field of work, e.g. "customer support", "market research", "devops".
- output.format: short label such as "Markdown report", "CSV file", "Email draft", "Short answer".
- Reply with ONLY the JSON object. No prose, no code fences.

SCHEMA
{{"name":"","archetype":"","domain":"","purpose":"","sources":[{{"connectionId":"","scope":""}}],"steps":[""],"tools":[{{"id":"","gate":"auto|approval"}}],"inputs":[{{"label":"","hint":""}}],"output":{{"format":"","instructions":""}},"trigger":{{"type":"manual|schedule","schedule":""}}}}

BRIEF
{brief}"""  # noqa: E501


def spec_from_reply(brief: str, reply: str, connections: list[dict[str, Any]]) -> dict[str, Any]:
    """The spec a model's reply makes, kept to what this workspace has and the rules allow."""
    j = extract_json(reply)
    if not isinstance(j, dict):
        j = {}
    base = empty_spec()
    valid = {c["id"] for c in connections}
    selectable = {t["id"]: t for t in selectable_tools()}
    tools = []
    for t in j.get("tools") or []:
        if not isinstance(t, dict) or t.get("id") not in selectable:
            continue
        low = selectable[t["id"]]["risk"] == "low"
        tools.append(
            {"id": t["id"], "gate": ("approval" if t.get("gate") == "approval" else "auto") if low else "approval"}
        )
    output: dict[str, Any] = j["output"] if isinstance(j.get("output"), dict) else {}
    trigger: dict[str, Any] = j["trigger"] if isinstance(j.get("trigger"), dict) else {}
    return {
        **base,
        "brief": brief,
        "name": or_(j.get("name"), "Untitled agent"),
        "archetype": j.get("archetype") if j.get("archetype") in ARCHETYPES else "analyst",
        "domain": or_(j.get("domain"), ""),
        "purpose": or_(j.get("purpose"), ""),
        "sources": [s for s in (j.get("sources") or []) if isinstance(s, dict) and s.get("connectionId") in valid],
        "steps": [s for s in j["steps"] if truthy(s)][:8] if isinstance(j.get("steps"), list) else [],
        "tools": tools,
        "inputs": j["inputs"][:5] if isinstance(j.get("inputs"), list) else [],
        "output": {
            "format": or_(output.get("format"), "Markdown summary"),
            "instructions": or_(output.get("instructions"), ""),
        },  # noqa: E501
        # Nothing starts a run from an event, so only on-demand and scheduled triggers are offered.
        "trigger": {"type": "schedule", "schedule": js_text(trigger["schedule"])}
        if trigger.get("type") == "schedule" and truthy(trigger.get("schedule"))
        else base["trigger"],
    }


async def compile_brief(
    session: AsyncSession, http: Any, keys: Keys, org_id: str, user_id: str, brief: str
) -> dict[str, Any]:
    # The model key is not a data source, so it is never offered to the compiler.
    connections = await _rows(
        session,
        f"""select id::text as id, name, kind, config from connections
             where org_id = cast(:o as uuid) and kind not in {MODEL_KINDS!r}""".replace('"', "'"),
        o=org_id,
    )
    reply = await draft_text(
        session, http, keys, brief_prompt(brief, connections), max_tokens=2000,
        meter=Meter(org_id, "drafting", None, None, user_id),
    )  # fmt: skip
    return spec_from_reply(brief, reply, connections)
