"""Drafting: the platform's own writing (a skill from a sentence, and later an agent
from a brief), on the workspace AI key and nothing else. A port of draftText,
WorkspaceKeyError, draftingError and draftSkill (src/lib/models.ts, src/lib/ai.ts).

Strict on purpose: when the chosen key cannot be used, drafting stops rather than
trying another, so an admin decides where the workspace's briefs are sent."""

import json
import re
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.providers import PROVIDER_LABEL
from app.domain.skills import DRAFT_DESCRIPTION_MAX, INSTRUCTIONS_MAX, LABEL_MAX, skill_name
from app.export.js import slice16
from app.export.js import text as js_text
from app.llm.access import Keys, workspace_key_access
from app.llm.metering import Meter, assert_within_limits, record_usage
from app.llm.step import model_step
from app.repositories.workspace_key import workspace_key

WORKSPACE_KEY_MEMBER_MSG = "Drafting is unavailable because the workspace AI key isn't working. Ask a workspace admin."
CHANGE_IT = "Change it under Connections → Workspace AI key."

# Failures that mean "this key can't be used right now", as opposed to a bad request.
_UNAVAILABLE = re.compile(
    r"has no .* key|No Gemini key|run out of credit|was rejected|not allowed|rate-limiting|rate limit|quota"
    r"|unavailable|needs its",
    re.I,
)


class WorkspaceKeyError(Exception):
    """Drafting could not use the workspace key. The message is for anyone;
    `admin_detail` names the cause, for admins."""

    def __init__(self, admin_detail: str) -> None:
        super().__init__(WORKSPACE_KEY_MEMBER_MSG)
        self.admin_detail = admin_detail


def drafting_error(e: Exception, is_admin: bool, fallback: str) -> str:
    """What a route shows when drafting failed: the cause to admins, the plain line to
    everyone else."""
    if isinstance(e, WorkspaceKeyError):
        return e.admin_detail if is_admin else str(e)
    return str(e) or fallback


async def draft_text(
    session: AsyncSession, http: httpx.AsyncClient, keys: Keys, prompt: str, *, max_tokens: int, meter: Meter
) -> str:
    """One piece of drafting text, on the workspace AI key."""
    key = await workspace_key(session, meter.org_id, server_gemini_key=bool(keys.server_gemini_key))
    await session.commit()  # the first read records the workspace's default
    if not key:
        raise WorkspaceKeyError(
            "No workspace AI key is chosen, so drafting is off. Choose one under Connections → Workspace AI key."
        )
    label = "the server's Gemini key" if key.get("source") == "environment" else PROVIDER_LABEL[key["provider"]]
    try:
        access = await workspace_key_access(session, meter.org_id, key, keys)
    except Exception as e:  # noqa: BLE001 - any reason the key cannot be used
        raise WorkspaceKeyError(f"The workspace AI key ({label}) can't be used: {e}. {CHANGE_IT}") from None
    await assert_within_limits(session, keys.secret, meter.org_id, access.engine, meter.agent_id)
    try:
        out = await model_step(
            http, access, "Follow the instructions exactly.", [{"role": "user", "content": prompt}], max_tokens
        )
    except Exception as e:
        if not _UNAVAILABLE.search(str(e)):
            raise
        raise WorkspaceKeyError(
            f"The workspace AI key ({label}) is unavailable: {slice16(str(e), 300)} {CHANGE_IT}"
        ) from None
    await record_usage(session, keys.secret, meter, access.engine, out.model or access.model, out.usage, out.replayed)
    return "\n".join(b["text"] for b in out.content if b.get("type") == "text")


def extract_json(text: str) -> Any:
    """The JSON object in a model's reply, fences and chatter around it ignored."""
    cleaned = re.sub(r"```json", "", text, flags=re.I).replace("```", "").strip()
    s, e = cleaned.find("{"), cleaned.rfind("}")
    if s < 0 or e < 0:
        raise ValueError("The model did not return a specification.")
    return json.loads(cleaned[s : e + 1])


SKILL_PROMPT = """You write reusable skills for AI agents. A skill is one piece of know-how a team has \
written down: how they do a specific kind of work, in their own words. It is instruction, not capability \
— it never describes calling an API, sending mail or querying a database, because the agent's tools \
already cover that.

Turn the description below into one skill.

RULES
- label: a short human name, title case, at most six words.
- description: ONE sentence saying when an agent should reach for this skill. An agent decides whether to \
open the skill on this line alone, so it must state the trigger, not praise the skill.
- instructions: markdown. The actual procedure, conventions, definitions, worked rules, edge cases and \
things to avoid. Use headings and numbered or bulleted steps. Be concrete and specific; write what a \
competent new colleague would need told. No preamble, no restating the description, no sign-off.
- Do not invent facts about the team that the description does not support. Where a detail is needed but \
unknown, leave a clearly marked placeholder in square brackets.
- Reply with ONLY the JSON object. No prose, no code fences.

SCHEMA
{"label":"","description":"","instructions":""}

DESCRIPTION
"""


def skill_from_reply(text: str) -> dict[str, str]:
    """The skill a drafting reply describes, cut to the editor's limits."""
    j = extract_json(text)
    if not isinstance(j, dict):
        j = {}
    label = slice16(js_text(j.get("label") or "Untitled skill"), LABEL_MAX)
    return {
        "label": label,
        "name": skill_name(label),
        "description": slice16(js_text(j.get("description") or ""), DRAFT_DESCRIPTION_MAX),
        "instructions": slice16(js_text(j.get("instructions") or ""), INSTRUCTIONS_MAX),
    }


def correction_prompt(ctx: dict[str, Any]) -> str:
    """The prompt that turns a reviewer's correction into a skill (synthesizeSkillFromCorrection
    in src/lib/ai.ts). `ctx`: agentName, agentPurpose, tool, payload, comment, runInput."""
    from app.export.js import stringify, truthy

    payload = ctx.get("payload")
    payload_summary = (
        (payload if isinstance(payload, str) else slice16(stringify(payload, indent=2), 2000))
        if truthy(payload)
        else "No parameters recorded."
    )
    run_input = ctx.get("runInput")
    run_line = f'- Triggering Run Input: "{slice16(js_text(run_input), 500)}"' if truthy(run_input) else ""
    purpose = js_text(ctx["agentPurpose"]) if truthy(ctx.get("agentPurpose")) else "General enterprise automation"
    return f"""You encode human corrections and review feedback into reusable enterprise skills for AI agents.
An AI agent paused at an approval gate and was rejected or corrected by a human reviewer.

CONTEXT:
- Agent Name: "{js_text(ctx.get("agentName"))}"
- Agent Purpose: "{purpose}"
{run_line}
- Tool Attempted: "{js_text(ctx.get("tool"))}"
- Action Parameters / Proposed Output:
{payload_summary}

HUMAN REVIEWER FEEDBACK / CORRECTION:
"{js_text(ctx.get("comment"))}"

GOAL:
Synthesize this human correction into a clean, reusable Skill (Standard Operating Procedure) so that this agent—and others in this workspace—will adhere to this rule in future runs and avoid repeating the mistake.

RULES:
- label: short human name, title case, at most six words (e.g. "Tier-1 Accounts Receivable Chase Protocol" or "High-Value Payment Authorization Guardrail").
- description: ONE sentence stating the operational trigger when an agent should reach for this skill. It must state the trigger, not praise the skill.
- instructions: markdown SOP. Structure into clear sections:
  ## Purpose & Core Rule
  State the exact rule or constraint established by the human feedback.
  ## Standard Operating Procedure
  Step-by-step instructions on what the agent should do instead (ordering, checks, criteria, escalation paths).
  ## Exceptions & Escalation
  Edge cases, thresholds, or when human intervention is still required.
- Do NOT mention tools (like calling an API or SQL query); write as procedural know-how.
- Concrete, professional, specific to the domain.
- Reply with ONLY the JSON object. No prose, no code fences.

SCHEMA:
{{"label":"","description":"","instructions":""}}"""  # noqa: E501


async def draft_skill_from_correction(
    session: AsyncSession, http: httpx.AsyncClient, keys: Keys, org_id: str, ctx: dict[str, Any], user_id: str | None
) -> dict[str, str]:
    """A skill drafted from why a reviewer rejected or corrected an action, so the agent
    (and others) keep to the rule next time. Nothing is stored: the person reviews it."""
    text = await draft_text(
        session, http, keys, correction_prompt(ctx), max_tokens=4000,
        meter=Meter(org_id=org_id, feature="skill_writing", user_id=user_id),
    )  # fmt: skip
    j = extract_json(text)
    j = j if isinstance(j, dict) else {}
    label = slice16(js_text(j.get("label") or "Corrective Operational Standard"), LABEL_MAX)
    return {
        "label": label,
        "name": skill_name(label),
        "description": slice16(js_text(j.get("description") or ""), DRAFT_DESCRIPTION_MAX),
        "instructions": slice16(js_text(j.get("instructions") or ""), INSTRUCTIONS_MAX),
    }


async def draft_skill(
    session: AsyncSession, http: httpx.AsyncClient, keys: Keys, org_id: str, brief: str, user_id: str | None
) -> dict[str, str]:
    """A skill drafted from a sentence about it. Nothing is stored: the draft goes to
    the editor, and the person saves it once they have read it."""
    text = await draft_text(
        session, http, keys, SKILL_PROMPT + brief, max_tokens=4000,
        meter=Meter(org_id=org_id, feature="skill_writing", user_id=user_id),
    )  # fmt: skip
    return skill_from_reply(text)
