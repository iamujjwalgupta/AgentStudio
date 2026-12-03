"""The audit trail: who did what, and when. Same path, filters, answers and CSV as the
Next.js app (src/app/api/audit). Everyone in the workspace may read it."""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from app.api.deps import CurrentUser, Session
from app.repositories.audit import AuditFilters, BadCursor, audit_csv, audit_events, audit_summary, csv_filename

router = APIRouter(tags=["audit"])


@router.get("/audit", operation_id="auditTrail", response_model=None)
async def get_audit(request: Request, user: CurrentUser, session: Session) -> Response | dict:
    """The audit trail, filtered (q, category, actor, flag, days, entity, entityId) and
    paged newest first (cursor, limit). summary=1 adds the numbers for the period.
    With format=csv, the same filtered list (up to 10,000 events) as a download."""
    qp = request.query_params
    # The first value of each, as URLSearchParams.get gives it.
    first = lambda name: v[0] if (v := qp.getlist(name)) else None  # noqa: E731
    f = AuditFilters.from_params(first)
    try:
        if first("format") == "csv":
            f.cursor, f.limit = "", 10000
            page = await audit_events(session, user.org_id, f)
            return Response(
                audit_csv(page["events"]),
                media_type="text/csv; charset=utf-8",
                headers={"content-disposition": f'attachment; filename="{csv_filename()}"'},
            )
        page = await audit_events(session, user.org_id, f)
    except BadCursor:
        raise HTTPException(status_code=400, detail="That page marker is not valid; start from the top.") from None
    summary = await audit_summary(session, user.org_id, f.days) if first("summary") == "1" else None
    return {**page, "summary": summary, "timezone": user.timezone or "UTC"}
