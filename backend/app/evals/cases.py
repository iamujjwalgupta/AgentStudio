"""The cases of an agent: what a person may write, a case taken from a past run, and what the
Evals tab shows about them."""

from typing import Any

from app.domain.mcp import is_mcp
from app.engine.context import Deps
from app.engine.run_input import compose_run_input
from app.engine.run_start import is_uuid
from app.evals.grade import clean_checks
from app.evals.runner import CASE_FIELDS, Refused, case_hash, spec_hash
from app.export.js import stringify, text, trim
from app.repositories.mcp import tools_by_id, tools_named
from app.tools.catalog import TOOLS
from app.tools.classes import class_of

MAX_CASES = 200
MAX_MESSAGE = 20_000
MAX_ANSWER = 20_000

CASE_COLUMNS = """c.id::text as id, c.name, c.message, c.inputs, c.on_approval, c.approval_note, c.answers, c.checks,
  c.enabled, c.source_run_id::text as source_run_id, c.created_at, c.updated_at, u.name as created_by"""


def _str(body: dict[str, Any], key: str, most: int, what: str) -> str:
    v = body.get(key)
    if v is None:
        return ""
    if not isinstance(v, str):
        raise Refused(f"{what} is text.")
    if len(v) > most:
        raise Refused(f"{what} is too long: use at most {most:,} characters.")
    return v.replace("\x00", "")


def _answers(raw: Any) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise Refused("The pretend answers are not in the expected form.")
    out: dict[str, str] = {}
    for tool, v in raw.items():
        known = is_mcp(tool) or (tool in TOOLS and class_of(tool).effect != "internal")
        if not (known or tool == "a2a" or tool.startswith("a2a:")):
            raise Refused(f"A pretend answer cannot be given for “{text(tool)[:60]}”.")
        s = v if isinstance(v, str) else stringify(v) or ""
        if len(s) > MAX_ANSWER:
            raise Refused(f"A pretend answer is too long: use at most {MAX_ANSWER:,} characters.")
        if s.strip():
            out[tool] = s.replace("\x00", "")
    return out


def clean_case(body: dict[str, Any], before: dict[str, Any] | None = None) -> dict[str, Any]:
    """A case as stored, from what was sent over what it was. Raises Refused with what to fix."""
    b = {**(before or {}), **body}
    name = _str(b, "name", 120, "The name").strip()
    if not name:
        raise Refused("Give the case a name.")
    inputs = b.get("inputs") or {}
    if not isinstance(inputs, dict) or len(stringify(inputs) or "") > MAX_MESSAGE:
        raise Refused("The input values are not in the expected form, or are too long.")
    if b.get("on_approval", "approve") not in ("approve", "reject"):
        raise Refused("Choose whether approvals are given or refused.")
    try:
        checks = clean_checks(b.get("checks"))
    except ValueError as e:
        raise Refused(str(e)) from None
    return {
        "name": name,
        "message": _str(b, "message", MAX_MESSAGE, "The request"),
        "inputs": {k: v if isinstance(v, str) else text(v) for k, v in inputs.items() if v is not None},
        "on_approval": b.get("on_approval", "approve"),
        "approval_note": _str(b, "approval_note", 500, "The reviewer's note").strip(),
        "answers": _answers(b.get("answers")),
        "checks": checks,
        "enabled": bool(b.get("enabled", True)),
    }


def _params(case: dict[str, Any]) -> dict[str, Any]:
    return {k: stringify(v) if k in ("inputs", "answers", "checks") else v for k, v in case.items()}


async def get_case(deps: Deps, agent_id: str, case_id: Any) -> dict[str, Any]:
    row = (
        await deps.one(
            f"""select {CASE_COLUMNS} from eval_cases c left join users u on u.id = c.created_by
                 where c.id = cast(:c as uuid) and c.agent_id = cast(:a as uuid)""",
            c=case_id,
            a=agent_id,
        )
        if is_uuid(case_id)
        else None
    )
    if not row:
        raise Refused("That case no longer exists.", 404)
    return row


async def create_case(
    deps: Deps, user: dict[str, Any], agent: dict[str, Any], case: dict[str, Any], source_run: str | None = None
) -> dict[str, Any]:
    n = await deps.one("select count(*)::int as n from eval_cases where agent_id = cast(:a as uuid)", a=agent["id"])
    if n and n["n"] >= MAX_CASES:
        raise Refused(f"An agent can have at most {MAX_CASES} cases. Delete some first.")
    row = await deps.one(
        """insert into eval_cases (org_id, agent_id, name, message, inputs, on_approval, approval_note, answers, checks,
                                   enabled, source_run_id, created_by)
           values (cast(:o as uuid), cast(:a as uuid), :name, :message, cast(:inputs as jsonb), :on_approval,
                   :approval_note, cast(:answers as jsonb), cast(:checks as jsonb), :enabled, cast(:run as uuid),
                   cast(:u as uuid))
           returning id::text as id""",
        o=user["org_id"],
        a=agent["id"],
        run=source_run,
        u=user["id"],
        **_params(case),
    )
    assert row is not None
    await deps.audit(
        user["org_id"], user, "Added evaluation case", "agent", agent["id"], {"case": row["id"], "name": case["name"]}
    )
    return await get_case(deps, agent["id"], row["id"])


async def update_case(
    deps: Deps, user: dict[str, Any], agent: dict[str, Any], case_id: Any, body: dict[str, Any]
) -> dict[str, Any]:
    before = await get_case(deps, agent["id"], case_id)
    fields = ("name", *CASE_FIELDS, "checks", "enabled")
    case = clean_case({k: v for k, v in body.items() if k in fields}, {k: before[k] for k in fields})
    await deps.q(
        """update eval_cases set name = :name, message = :message, inputs = cast(:inputs as jsonb),
                  on_approval = :on_approval, approval_note = :approval_note, answers = cast(:answers as jsonb),
                  checks = cast(:checks as jsonb), enabled = :enabled, updated_at = now()
            where id = cast(:c as uuid)""",
        c=case_id,
        **_params(case),
    )
    await deps.audit(
        user["org_id"], user, "Changed evaluation case", "agent", agent["id"], {"case": case_id, "name": case["name"]}
    )
    return await get_case(deps, agent["id"], case_id)


async def delete_case(deps: Deps, user: dict[str, Any], agent: dict[str, Any], case_id: Any) -> None:
    case = await get_case(deps, agent["id"], case_id)
    await deps.q("delete from eval_cases where id = cast(:c as uuid)", c=case_id)
    await deps.audit(
        user["org_id"], user, "Deleted evaluation case", "agent", agent["id"], {"case": case_id, "name": case["name"]}
    )


async def case_from_run(deps: Deps, agent: dict[str, Any], run_id: Any) -> dict[str, Any]:
    """A case made of a finished run: what it was asked, how its approvals were decided, what
    its outside actions answered, and checks that it does the same again. Not stored yet: the
    person reads it and saves it."""
    run = (
        await deps.one(
            """select id::text as id, org_id::text as org_id, status, input, inputs, spec, started_at from runs
                where id = cast(:r as uuid) and agent_id = cast(:a as uuid) and eval_result_id is null""",
            r=run_id,
            a=agent["id"],
        )
        if is_uuid(run_id)
        else None
    )
    if not run:
        raise Refused("That run was not found.", 404)
    if run["status"] != "completed":
        raise Refused("Only a run that finished can be turned into a case.")
    spec, inputs = run["spec"] or {}, run["inputs"] if isinstance(run["inputs"], dict) else {}
    asked = run["input"] or ""
    given = compose_run_input(spec, inputs)
    message = "" if asked == given else trim(asked[len(given) :]) if asked.startswith(given + "\n\n") else asked
    steps = await deps.q(
        "select kind, tool, input, output, status from run_steps where run_id = cast(:r as uuid) order by idx",
        r=run["id"],
    )
    rejected = await deps.one(
        """select comment from approvals where run_id = cast(:r as uuid) and status = 'rejected' and kind = 'action'
            order by decided_at limit 1""",
        r=run["id"],
    )
    files = await deps.q("select name from documents where run_id = cast(:r as uuid) order by created_at", r=run["id"])
    checks: list[dict[str, Any]] = []
    answers: dict[str, str] = {}
    async with deps.session() as session:
        used = {s["tool"] for s in steps if s["tool"]}
        named = await tools_named(session, run["org_id"], used)
        reads = {t for t, row in (await tools_by_id(session, run["org_id"], used)).items() if row["effect"] == "read"}
    for s in steps:
        tool = s["tool"]
        if tool not in named or s["kind"] != "tool" or s["status"] in ("error", "skipped"):
            continue
        if tool == "present_result":
            check = {"type": "presents_result"}
        elif tool == "write_file":
            continue
        else:
            check = {"type": "uses_tool", "tool": tool, "contains": ""}
        if check not in checks:
            checks.append(check)
        answer = stringify(s["output"]) or ""
        if class_of(tool).effect == "external" and tool not in {*answers, *reads} and 2 < len(answer) <= 2000:
            answers[tool] = answer
    for tool in dict.fromkeys(s["tool"] for s in steps if s["kind"] == "approval" and s["tool"] in named):
        checks.append({"type": "asks_approval", "tool": tool})
    if files:
        ends = {f["name"].rsplit(".", 1)[-1] for f in files if "." in f["name"]}
        checks.append({"type": "produces_file", "contains": f".{ends.pop()}" if len(ends) == 1 else ""})
    first = trim(message or asked).split("\n")[0]
    return {
        **clean_case(
            {
                "name": (first[:80] or "From a past run"),
                "message": message,
                "inputs": inputs,
                "on_approval": "reject" if rejected else "approve",
                "approval_note": text((rejected or {}).get("comment") or "")[:500],
                "answers": answers,
                "checks": checks[:20],
            }
        ),
        "source_run_id": run["id"],
    }


# ── what the tab shows ───────────────────────────────────────────────────────────

BATCH_COLUMNS = """b.id::text as id, b.mode, b.status, b.variants, b.max_usd::float8 as max_usd,
  b.spent_usd::float8 as spent_usd, b.error, b.started_at, b.ended_at, b.started_by::text as started_by_id,
  u.name as started_by"""


def _variants(b: dict[str, Any]) -> dict[str, Any]:
    """Without each side's whole spec, which the page does not need."""
    return {**b, "variants": [{k: v for k, v in x.items() if k != "spec"} for x in b["variants"]]}


async def overview(deps: Deps, agent: dict[str, Any]) -> dict[str, Any]:
    """The cases, which versions have an up-to-date recording of each, and the last evaluations."""
    cases = await deps.q(
        f"""select {CASE_COLUMNS} from eval_cases c left join users u on u.id = c.created_by
             where c.agent_id = cast(:a as uuid) order by c.created_at, c.id""",
        a=agent["id"],
    )
    versions = await deps.q(
        "select version, spec from agent_versions where agent_id = cast(:a as uuid) order by version", a=agent["id"]
    )
    hashes: list[tuple[int | None, str]] = [(v["version"], spec_hash(v["spec"] or {})) for v in versions]
    hashes.append((None, spec_hash(agent["draft_spec"] or {})))
    kept = await deps.q(
        """select r.case_id::text as case_id, r.spec_hash, r.case_hash from eval_recordings r
             join eval_cases c on c.id = r.case_id where c.agent_id = cast(:a as uuid)""",
        a=agent["id"],
    )
    recorded = {(k["case_id"], k["spec_hash"], k["case_hash"]) for k in kept}
    # In a comparison, the side being evaluated (b) speaks for the case, not its baseline (a).
    last = await deps.q(
        """select distinct on (e.case_id) e.case_id::text as case_id, e.status, e.reason, e.batch_id::text as batch_id,
                  e.ended_at
             from eval_results e join eval_batches b on b.id = e.batch_id
            where b.agent_id = cast(:a as uuid) and e.case_id is not null
              and e.status in ('passed', 'failed', 'error', 'outdated')
            order by e.case_id, b.started_at desc, e.variant desc""",
        a=agent["id"],
    )
    latest = {x.pop("case_id"): x for x in last}
    batches = await deps.q(
        f"""select {BATCH_COLUMNS},
                   (select coalesce(jsonb_object_agg(s.k, s.n), '{{}}'::jsonb) from (
                      select e.variant || ':' || e.status as k, count(*)::int as n from eval_results e
                       where e.batch_id = b.id group by 1) s) as counts
              from eval_batches b left join users u on u.id = b.started_by
             where b.agent_id = cast(:a as uuid) order by b.started_at desc limit 20""",
        a=agent["id"],
    )
    return {
        "cases": [
            {
                **c,
                # Versions (null: the draft) whose recording still fits the case as it is now.
                "recorded": [v for v, h in hashes if (c["id"], h, case_hash(c)) in recorded],
                "last": latest.get(c["id"]),
            }
            for c in cases
        ],
        "batches": [_variants(b) for b in batches],
    }


async def batch_detail(deps: Deps, agent: dict[str, Any], batch_id: Any) -> dict[str, Any]:
    b = (
        await deps.one(
            f"""select {BATCH_COLUMNS} from eval_batches b left join users u on u.id = b.started_by
                 where b.id = cast(:b as uuid) and b.agent_id = cast(:a as uuid)""",
            b=batch_id,
            a=agent["id"],
        )
        if is_uuid(batch_id)
        else None
    )
    if not b:
        raise Refused("That evaluation was not found.", 404)
    results = await deps.q(
        """select e.id::text as id, e.case_id::text as case_id, e.case_name, e.variant, e.position, e.status, e.reason,
                  e.checks, e.run_id::text as run_id, e.spent_usd::float8 as spent_usd,
                  e.run_cost_usd::float8 as run_cost_usd, e.tokens, e.steps, e.started_at, e.ended_at,
                  r.output as answer, e.case_data->>'message' as message
             from eval_results e left join runs r on r.id = e.run_id
            where e.batch_id = cast(:b as uuid) order by e.position""",
        b=batch_id,
    )
    return {**_variants(b), "results": results}
