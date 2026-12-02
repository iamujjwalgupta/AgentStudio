"""Approvals: the held actions waiting for a person, and deciding them.

Listing is answered here. Deciding is handed to the Next.js app's own route
(POST {LEGACY_APP_URL}/api/approvals/{id}) with the person's own session: a
decision carries out the approved action and resumes the run, and the run engine
has not moved yet. That route checks who may decide, records the decision and the
audit entries, and resumes the run, exactly as it does today; its answer is passed
back unchanged. The hand-off goes away when the run engine moves to this backend.
"""

import uuid

import httpx
import structlog
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from app.api.deps import CurrentUser, Session
from app.repositories.approvals import list_approvals
from app.security.sessions import COOKIE

router = APIRouter(tags=["approvals"])
log = structlog.get_logger(__name__)


@router.get("/approvals", operation_id="listApprovals")
async def get_approvals(user: CurrentUser, session: Session, status: str | None = None) -> dict:
    """status=pending (the default, oldest first), decided (the last 50) or all (the last 100).
    Everyone in the workspace sees them; each says whether this person may decide it, and why not."""
    return await list_approvals(
        session, org_id=user.org_id, user_id=user.id, is_owner=user.is_owner, role=user.role, status=status
    )


class DecisionIn(BaseModel):
    decision: str | None = None
    comment: str | None = None


@router.post("/approvals/{approval_id}", operation_id="decideApproval", response_model=None)
async def decide_approval(approval_id: str, body: DecisionIn, request: Request, _signed_in: CurrentUser) -> Response:
    """Approve or reject a held action ({"decision": "approved" | "rejected", "comment"}).
    Answers as the Next.js route does: {ok, runId, selfApproved, resumeError}, or its error.
    Someone not signed in is turned away here, before anything is handed on."""
    if body.decision not in ("approved", "rejected"):
        raise HTTPException(status_code=400, detail="Decision must be approved or rejected.")
    try:
        approval_id = str(uuid.UUID(approval_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Not found") from None

    client: httpx.AsyncClient = request.app.state.legacy
    try:
        res = await client.post(
            f"/api/approvals/{approval_id}",
            json={"decision": body.decision, "comment": body.comment},
            # Only the session: the Next.js app checks it exactly as for its own pages.
            headers={"cookie": f"{COOKIE}={request.cookies.get(COOKIE, '')}"},
        )
    except (httpx.ConnectError, httpx.ConnectTimeout) as e:
        # Never reached it: safe to say nothing happened.
        log.warning("approvals.handoff_unreachable", approval=approval_id, error=type(e).__name__)
        raise HTTPException(status_code=502, detail=UNREACHABLE) from None
    except httpx.HTTPError as e:
        # Sent, but no answer (e.g. it took too long): it may well have been decided.
        log.warning("approvals.handoff_no_answer", approval=approval_id, error=type(e).__name__)
        raise HTTPException(status_code=504, detail=UNCERTAIN) from None
    if "application/json" not in res.headers.get("content-type", ""):
        log.warning("approvals.handoff_unexpected", approval=approval_id, status=res.status_code)
        raise HTTPException(status_code=502, detail=UNCERTAIN)
    return JSONResponse(res.json(), status_code=res.status_code)


UNREACHABLE = "The decision could not be sent to the current app, so nothing was decided. Try again shortly."
UNCERTAIN = (
    "No clear answer came back from the current app. The decision may have been recorded: "
    "check the list (or the run) before deciding again."
)
