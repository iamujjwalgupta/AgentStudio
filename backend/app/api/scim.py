"""Where a company's directory (Entra ID, Okta and others) adds and removes people: SCIM 2.0 at
/api/scim/v2, with a token the workspace's owner made. What it does is app/repositories/scim.py.

It keeps working while a workspace is suspended: somebody who left must lose their access then too.
"""

import json
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import structlog
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.exc import IntegrityError

from app.api.deps import Session
from app.db import tenancy
from app.repositories import scim
from app.repositories.scim import ScimError

log = structlog.get_logger(__name__)
router = APIRouter(prefix="/scim/v2", tags=["provisioning"])

MEDIA = "application/scim+json"
MAX_BODY = 2_000_000


@dataclass(frozen=True)
class Directory:
    org_id: str
    by: str  # as the audit trail names it
    base: str


def _answer(body: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, media_type=MEDIA)


def _refuse(e: ScimError) -> JSONResponse:
    return _answer(
        {
            "schemas": ["urn:ietf:params:scim:api:messages:2.0:Error"],
            "status": str(e.status),
            **({"scimType": e.kind} if e.kind else {}),
            "detail": e.detail,
        },
        e.status,
    )


def base_of(request: Request) -> str:
    app_url = request.app.state.settings.app_url.rstrip("/")
    return f"{app_url or str(request.base_url).rstrip('/')}/api/scim/v2"


async def _with_directory(request: Request, session: Any, work: Callable[[Directory], Awaitable[Response]]) -> Response:
    """Does the work for the workspace whose token it is, all of it or none."""
    m = re.fullmatch(r"Bearer\s+(\S+)", request.headers.get("authorization") or "", re.I)
    found = await scim.workspace_of(session, m.group(1)) if m else None
    if found is None:
        r = _refuse(ScimError(401, "Send the workspace's provisioning token (Authorization: Bearer as_scim_…)."))
        r.headers["www-authenticate"] = "Bearer"
        return r
    tenancy.enter(found["org_id"])
    try:
        answer = await work(Directory(found["org_id"], f"Directory “{found['name']}”", base_of(request)))
        await session.commit()
        return answer
    except ScimError as e:
        await session.rollback()
        return _refuse(e)
    except IntegrityError:  # two requests about the same person or group at once
        await session.rollback()
        return _refuse(ScimError(409, "That was changed at the same moment. Try again.", "uniqueness"))


async def _body(request: Request) -> dict[str, Any]:
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BODY:
            raise ScimError(413, "That is more than can be read at once.")
    try:
        body = json.loads(bytes(raw))
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise ScimError(400, "Send the request as a JSON object.", "invalidSyntax")
    return body


def _id(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise ScimError(404, "No such resource.") from None


def _page(request: Request) -> tuple[int, int]:
    def whole(name: str, default: int) -> int:
        given = request.query_params.get(name)
        if given is None:
            return default
        if not re.fullmatch(r"-?\d{1,9}", given):
            raise ScimError(400, f"{name} must be a whole number.", "invalidValue")
        return int(given)

    return max(1, whole("startIndex", 1)), min(scim.PAGE, max(0, whole("count", 100)))


def _with_members(request: Request) -> bool:
    left_out = (request.query_params.get("excludedAttributes") or "").lower().split(",")
    return "members" not in [x.strip() for x in left_out]


# ── what this server can do ────────────────────────────────────────────────────

_YES, _NO = {"supported": True}, {"supported": False}


@router.get("/ServiceProviderConfig", operation_id="scimConfig", response_model=None)
async def config(request: Request, session: Session) -> Response:
    async def work(d: Directory) -> Response:
        return _answer(
            {
                "schemas": ["urn:ietf:params:scim:schemas:core:2.0:ServiceProviderConfig"],
                "patch": _YES,
                "bulk": {**_NO, "maxOperations": 0, "maxPayloadSize": 0},
                "filter": {**_YES, "maxResults": scim.PAGE},
                "changePassword": _NO,
                "sort": _NO,
                "etag": _NO,
                "authenticationSchemes": [
                    {
                        "type": "oauthbearertoken",
                        "name": "Provisioning token",
                        "description": "A token made by the workspace's owner in Agent Studio.",
                        "primary": True,
                    }
                ],
            }
        )

    return await _with_directory(request, session, work)


@router.get("/ResourceTypes", operation_id="scimResourceTypes", response_model=None)
async def resource_types(request: Request, session: Session) -> Response:
    async def work(d: Directory) -> Response:
        kinds = [
            {
                "schemas": ["urn:ietf:params:scim:schemas:core:2.0:ResourceType"],
                "id": name,
                "name": name,
                "endpoint": f"/{name}s",
                "schema": schema,
                "meta": {"resourceType": "ResourceType", "location": f"{d.base}/ResourceTypes/{name}"},
            }
            for name, schema in (("User", scim.USER), ("Group", scim.GROUP))
        ]
        return _answer(scim.listing(kinds, len(kinds), 1))

    return await _with_directory(request, session, work)


def _attribute(name: str, kind: str = "string", **more: Any) -> dict[str, Any]:
    return {
        "name": name, "type": kind, "multiValued": False, "required": False, "caseExact": False,
        "mutability": "readWrite", "returned": "default", "uniqueness": "none", **more,
    }  # fmt: skip


@router.get("/Schemas", operation_id="scimSchemas", response_model=None)
async def schemas(request: Request, session: Session) -> Response:
    value = _attribute("value")

    async def work(d: Directory) -> Response:
        out = [
            {
                "schemas": ["urn:ietf:params:scim:schemas:core:2.0:Schema"],
                "id": schema,
                "name": name,
                "attributes": attributes,
                "meta": {"resourceType": "Schema", "location": f"{d.base}/Schemas/{schema}"},
            }
            for name, schema, attributes in (
                (
                    "User",
                    scim.USER,
                    [
                        _attribute("userName", required=True, uniqueness="server"),
                        _attribute(
                            "name", "complex", subAttributes=[_attribute("givenName"), _attribute("familyName")]
                        ),
                        _attribute("displayName"),
                        _attribute("emails", "complex", multiValued=True, subAttributes=[value]),
                        _attribute("active", "boolean"),
                    ],
                ),
                (
                    "Group",
                    scim.GROUP,
                    [
                        _attribute("displayName", required=True, uniqueness="server"),
                        _attribute("members", "complex", multiValued=True, subAttributes=[value]),
                    ],
                ),
            )
        ]
        return _answer(scim.listing(out, len(out), 1))

    return await _with_directory(request, session, work)


# ── people ─────────────────────────────────────────────────────────────────────


@router.get("/Users", operation_id="scimListUsers", response_model=None)
async def list_users(request: Request, session: Session) -> Response:
    async def work(d: Directory) -> Response:
        start, count = _page(request)
        given = request.query_params.get("filter")
        return _answer(await scim.list_users(session, d.org_id, given, start, count, d.base))

    return await _with_directory(request, session, work)


@router.post("/Users", operation_id="scimAddUser", response_model=None)
async def add_user(request: Request, session: Session) -> Response:
    async def work(d: Directory) -> Response:
        scim_id = await scim.add_user(session, d.org_id, scim.user_from(await _body(request)), d.by)
        return _answer(await scim.show_user(session, d.org_id, scim_id, d.base), 201)

    return await _with_directory(request, session, work)


@router.get("/Users/{scim_id}", operation_id="scimGetUser", response_model=None)
async def get_user(scim_id: str, request: Request, session: Session) -> Response:
    async def work(d: Directory) -> Response:
        return _answer(await scim.show_user(session, d.org_id, _id(scim_id), d.base))

    return await _with_directory(request, session, work)


@router.put("/Users/{scim_id}", operation_id="scimReplaceUser", response_model=None)
async def put_user(scim_id: str, request: Request, session: Session) -> Response:
    async def work(d: Directory) -> Response:
        body = await _body(request)
        await scim.change_user(session, d.org_id, _id(scim_id), scim.user_from(body), d.by)
        return _answer(await scim.show_user(session, d.org_id, _id(scim_id), d.base))

    return await _with_directory(request, session, work)


@router.patch("/Users/{scim_id}", operation_id="scimPatchUser", response_model=None)
async def patch_user(scim_id: str, request: Request, session: Session) -> Response:
    async def work(d: Directory) -> Response:
        body = await _body(request)
        now = scim.patched_user(await scim.get_user(session, d.org_id, _id(scim_id), hold=True), body)
        await scim.change_user(session, d.org_id, _id(scim_id), now, d.by)
        return _answer(await scim.show_user(session, d.org_id, _id(scim_id), d.base))

    return await _with_directory(request, session, work)


@router.delete("/Users/{scim_id}", operation_id="scimRemoveUser", response_model=None)
async def delete_user(scim_id: str, request: Request, session: Session) -> Response:
    async def work(d: Directory) -> Response:
        await scim.remove_user(session, d.org_id, _id(scim_id), d.by)
        return Response(status_code=204)

    return await _with_directory(request, session, work)


# ── groups ─────────────────────────────────────────────────────────────────────


@router.get("/Groups", operation_id="scimListGroups", response_model=None)
async def list_groups(request: Request, session: Session) -> Response:
    async def work(d: Directory) -> Response:
        start, count = _page(request)
        given = request.query_params.get("filter")
        members = _with_members(request)
        return _answer(await scim.list_groups(session, d.org_id, given, start, count, d.base, members=members))

    return await _with_directory(request, session, work)


@router.post("/Groups", operation_id="scimAddGroup", response_model=None)
async def add_group(request: Request, session: Session) -> Response:
    async def work(d: Directory) -> Response:
        group_id = await scim.add_group(session, d.org_id, await _body(request), d.by)
        return _answer(await scim.show_group(session, d.org_id, group_id, d.base), 201)

    return await _with_directory(request, session, work)


@router.get("/Groups/{group_id}", operation_id="scimGetGroup", response_model=None)
async def get_group(group_id: str, request: Request, session: Session) -> Response:
    async def work(d: Directory) -> Response:
        members = _with_members(request)
        return _answer(await scim.show_group(session, d.org_id, _id(group_id), d.base, members=members))

    return await _with_directory(request, session, work)


@router.put("/Groups/{group_id}", operation_id="scimReplaceGroup", response_model=None)
async def put_group(group_id: str, request: Request, session: Session) -> Response:
    async def work(d: Directory) -> Response:
        await scim.change_group(session, d.org_id, _id(group_id), await _body(request), d.by, whole=True)
        return _answer(await scim.show_group(session, d.org_id, _id(group_id), d.base))

    return await _with_directory(request, session, work)


@router.patch("/Groups/{group_id}", operation_id="scimPatchGroup", response_model=None)
async def patch_group(group_id: str, request: Request, session: Session) -> Response:
    async def work(d: Directory) -> Response:
        await scim.change_group(session, d.org_id, _id(group_id), await _body(request), d.by, whole=False)
        return _answer(await scim.show_group(session, d.org_id, _id(group_id), d.base))

    return await _with_directory(request, session, work)


@router.delete("/Groups/{group_id}", operation_id="scimRemoveGroup", response_model=None)
async def delete_group(group_id: str, request: Request, session: Session) -> Response:
    async def work(d: Directory) -> Response:
        await scim.remove_group(session, d.org_id, _id(group_id), d.by)
        return Response(status_code=204)

    return await _with_directory(request, session, work)
