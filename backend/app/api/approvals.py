"""Approvals: the held actions waiting for a person, and deciding them. Same paths,
rules and answers as the Next.js app (src/app/api/approvals).

Deciding records the decision, then resumes the run: the approved action is carried
out and the agent carries on, until it finishes or holds another action. The answer
comes once that is done. If the run cannot resume, the decision still stands and the
answer says why.

An outcome check ("Did this happen?", app/engine/outcome_checks.py) is answered on the same
path with {"outcome": "happened" | "did_not_happen" | "stop"}, never with a decision: it is a
statement of fact, so Approve and Reject are refused for it, and four-eyes does not apply.
"""

import uuid
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.api.deps import CurrentUser, Session
from app.engine.context import Deps, message_of
from app.engine.orchestrator import resume_after_approvals, resume_after_outcome_check, stop_at_outcome_check
from app.engine.outcome_checks import ANSWERS, answer_check, check_of
from app.repositories.approvals import CANNOT_DECIDE, can_decide, decision_check, list_approvals
from app.repositories.mcp import tools_named

router = APIRouter(tags=["approvals"])

DECIDED = "That approval has already been decided."
ANSWERED = "That check has already been answered."
NOT_A_DECISION = "This asks whether an action happened: answer happened, did_not_happen or stop, not approve or reject."
NOT_AN_OUTCOME = "This is an approval: decide it with approved or rejected."
NOTE_NEEDED = "Say how you checked: a high-risk action is run again only with a note."


@router.get("/approvals", operation_id="listApprovals")
async def get_approvals(user: CurrentUser, session: Session, status: str | None = None) -> dict:
    """status=pending (the default, oldest first), decided (the last 50) or all (the last 100).
    Everyone in the workspace sees them; each says whether this person may decide it, and why not."""
    return await list_approvals(
        session, org_id=user.org_id, user_id=user.id, is_owner=user.is_owner, role=user.role, status=status
    )


@router.post("/approvals/{approval_id}", operation_id="decideApproval", response_model=None)
async def decide_approval(
    approval_id: str, request: Request, user: CurrentUser, session: Session
) -> dict | JSONResponse:
    """Approve or reject a held action ({"decision": "approved" | "rejected", "comment"}).
    Answers {ok, runId, selfApproved, resumeError}; or {error}: 400 not a decision, 404 no
    such approval here, 409 already decided, 403 this person may not decide it."""
    try:
        body: Any = await request.json()
    except ValueError:
        body = None
    body = body if isinstance(body, dict) else {}
    try:
        approval_id = str(uuid.UUID(approval_id))
    except ValueError:
        if "outcome" in body:
            return JSONResponse({"error": "Not found"}, status_code=404)
        approval_id = ""
    deps = Deps.of(request.app)

    # Read before writing: who may decide depends on who started the run, and what is asked
    # (an approval or an outcome check) on the row's kind.
    pending = (
        await deps.one(
            """select ap.id::text as id, ap.status, ap.tool, ap.run_id::text as run_id, ap.kind, ap.impact,
                      r.started_by::text as started_by
                 from approvals ap join runs r on r.id = ap.run_id
                where ap.id = cast(:a as uuid) and ap.org_id = cast(:o as uuid)""",
            a=approval_id,
            o=user.org_id,
        )
        if approval_id
        else None
    )
    if pending and pending["kind"] == "outcome_check":
        return await _answer_check(deps, user, pending, body)
    if "outcome" in body and "decision" not in body:
        if not pending:
            return JSONResponse({"error": "Not found"}, status_code=404)
        return JSONResponse({"error": NOT_AN_OUTCOME}, status_code=400)
    decision = body.get("decision")
    if decision not in ("approved", "rejected"):
        return JSONResponse({"error": "Decision must be approved or rejected."}, status_code=400)
    if not pending:
        return JSONResponse({"error": "Not found"}, status_code=404)
    if pending["status"] != "pending":
        return JSONResponse({"error": DECIDED}, status_code=409)

    allowed, self_approved, reason = await decision_check(
        session,
        org_id=user.org_id,
        user_id=user.id,
        is_owner=user.is_owner,
        role=user.role,
        started_by=pending["started_by"],
    )
    actor = {"id": user.id, "name": user.name}
    if not allowed:
        await deps.audit(
            user.org_id,
            actor,
            "Approval decision refused",
            "approval",
            approval_id,
            {"tool": pending["tool"], "runId": pending["run_id"], "reason": reason},
        )
        return JSONResponse({"error": reason}, status_code=403)

    comment = body.get("comment")
    decided = await deps.one(
        """update approvals set status = :d, comment = :c, decided_by = cast(:u as uuid), decided_at = now(),
                  self_approved = :s
            where id = cast(:a as uuid) and org_id = cast(:o as uuid) and status = 'pending'
            returning tool, run_id::text as run_id""",
        a=approval_id,
        o=user.org_id,
        d=decision,
        c=comment or None,
        u=user.id,
        s=self_approved,
    )
    if not decided:
        return JSONResponse({"error": DECIDED}, status_code=409)

    await deps.audit(
        user.org_id,
        actor,
        "Approved action" if decision == "approved" else "Rejected action",
        "approval",
        approval_id,
        {
            "tool": decided["tool"],
            "runId": decided["run_id"],
            **({"comment": comment} if "comment" in body else {}),
            # Visible in the trail precisely because nobody else could review it.
            **({"selfApproved": True} if self_approved else {}),
        },
    )
    # The decision is recorded and stands. Resuming the run is a separate step: if it
    # fails, that is reported without discarding the decision.
    resume_error: str | None = None
    try:
        await resume_after_approvals(deps, decided["run_id"], actor)
    except Exception as e:  # noqa: BLE001 - reported in the answer and the audit trail
        resume_error = message_of(e)
        await deps.audit(
            user.org_id,
            actor,
            "Run could not resume after a decision",
            "run",
            decided["run_id"],
            {"error": resume_error},
        )
    return {"ok": True, "runId": decided["run_id"], "selfApproved": self_approved, "resumeError": resume_error}


async def _answer_check(deps: Deps, user: Any, pending: dict[str, Any], body: dict[str, Any]) -> dict | JSONResponse:
    """Answers "Did this happen?" (app/engine/outcome_checks.py). 400 for a decision or an
    unknown answer, 409 once answered, 403 for someone who may not decide approvals."""
    outcome = body.get("outcome")
    if "decision" in body or outcome not in ANSWERS:
        return JSONResponse({"error": NOT_A_DECISION}, status_code=400)
    if pending["status"] != "pending":
        return JSONResponse({"error": ANSWERED}, status_code=409)
    actor = {"id": user.id, "name": user.name}
    if not can_decide(user.is_owner, user.role):
        await deps.audit(
            user.org_id,
            actor,
            "Outcome check answer refused",
            "approval",
            pending["id"],
            {"tool": pending["tool"], "runId": pending["run_id"], "reason": CANNOT_DECIDE},
        )
        return JSONResponse({"error": CANNOT_DECIDE}, status_code=403)
    comment = body.get("comment") if isinstance(body.get("comment"), str) else None
    async with deps.session() as s:
        tool = (await tools_named(s, user.org_id, [pending["tool"]])).get(pending["tool"])
    # Running a high-risk action again needs a word on how the person checked (D4).
    if outcome == "did_not_happen" and tool and tool.risk == "high" and not (comment or "").strip():
        return JSONResponse({"error": NOTE_NEEDED}, status_code=400)

    answered = await answer_check(
        deps, check_id=pending["id"], org_id=user.org_id, answer=outcome, comment=comment, user=actor
    )
    if not answered:
        return JSONResponse({"error": ANSWERED}, status_code=409)
    check = check_of(answered["impact"])
    label = check.get("label") or pending["tool"]
    await deps.audit(
        user.org_id,
        actor,
        {
            "happened": "Outcome confirmed: happened",
            "did_not_happen": "Outcome confirmed: did not happen — action run again",
            "stop": "Run stopped at an outcome check",
        }[outcome],
        "approval",
        pending["id"],
        {
            "tool": pending["tool"],
            "runId": pending["run_id"],
            "key": check.get("key"),
            **({"comment": comment} if comment else {}),
        },
    )
    if outcome == "did_not_happen":
        from app.engine.orchestrator import add_step

        await add_step(
            deps,
            pending["run_id"],
            kind="approval",
            tool=pending["tool"],
            title=f"{label} — confirmed not done by {user.name}; carried out once more",
            output={"comment": comment} if comment else None,
            status="ok",
        )
    elif outcome == "happened":
        from app.engine.orchestrator import add_step

        await add_step(
            deps,
            pending["run_id"],
            kind="approval",
            tool=pending["tool"],
            title=f"{label} — confirmed done by {user.name}; not repeated",
            output={"comment": comment} if comment else None,
            status="ok",
        )

    resume_error: str | None = None
    try:
        if outcome == "stop":
            await stop_at_outcome_check(deps, pending["run_id"], actor, label)
        else:
            await resume_after_outcome_check(deps, pending["run_id"], actor)
    except Exception as e:  # noqa: BLE001 - reported in the answer and the audit trail, as for decisions
        resume_error = message_of(e)
        await deps.audit(
            user.org_id,
            actor,
            "Run could not resume after an outcome check",
            "run",
            pending["run_id"],
            {"error": resume_error},
        )
    return {"ok": True, "runId": pending["run_id"], "outcome": outcome, "resumeError": resume_error}
