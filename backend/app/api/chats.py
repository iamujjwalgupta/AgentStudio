"""Talking to an agent: conversations whose turns are ordinary runs. Ports of
src/app/api/chats (list, start, read, follow up, remove) and the chat page's data
(src/app/(app)/agents/[id]/chat/page.tsx).
"""

import json
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.deps import CurrentUser, Session
from app.api.runs import js_row, js_value
from app.engine.context import Deps
from app.engine.orchestrator import RunRefused
from app.engine.run_start import Refused, is_uuid, start_agent_run
from app.export.js import text as js_text
from app.export.js import trim
from app.export.prompt import normalise_inputs
from app.repositories import chats as c
from app.repositories.runs import recovers

router = APIRouter(tags=["chats"])

NOT_FOUND = {"error": "Not found"}
AGENT_GONE = {"error": "The agent for this conversation no longer exists."}


def _plain(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_plain(x) for x in v]
    return js_value(v)


async def _body(request: Request) -> dict[str, Any] | None:
    try:
        body = json.loads(await request.body() or b"{}")
    except ValueError:
        return None
    return body if isinstance(body, dict) else {}


def _message(v: Any) -> str:
    """String(message ?? "").trim()"""
    return trim("" if v is None else js_text(v))


def _values(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


async def _own_chat(session: Any, user: Any, chat_id: str) -> dict[str, Any] | None:
    if not is_uuid(chat_id):
        return None
    row = (
        (
            await session.execute(
                text(
                    """select id, agent_id, title, created_at, updated_at from chats
                        where id = cast(:c as uuid) and org_id = cast(:o as uuid) and user_id = cast(:u as uuid)"""
                ),
                {"c": chat_id, "o": user.org_id, "u": user.id},
            )
        )
        .mappings()
        .first()
    )
    return js_row(row) if row else None


def _who(user: Any) -> dict[str, Any]:
    return {"id": user.id, "name": user.name, "org_id": user.org_id}


async def _start(request: Request, user: Any, **kw: Any) -> tuple[str, dict[str, Any]] | JSONResponse:
    try:
        r = await start_agent_run(Deps.of(request.app), _who(user), **kw)
    except RunRefused as e:
        return JSONResponse({"error": str(e)}, status_code=429)
    if isinstance(r, Refused):
        return JSONResponse(r.body(), status_code=r.status)
    return r


BUSY = {
    "running": "The agent is still working on your last message. Wait for it to finish, then ask again.",
    "awaiting_approval": "The last turn is waiting for an approval. Decide it first, then carry on.",
    "awaiting_outcome_check": "The last turn is waiting for someone to confirm whether an action happened. Answer "
    "it under Approvals first, then carry on.",
}


@router.get("/agents/{agent_id}/chat", operation_id="chatPage", response_model=None)
async def chat_page(agent_id: str, user: CurrentUser, session: Session) -> dict | JSONResponse:
    """What the chat page needs: the agent as the chat runs it, and what it asks for."""
    agent = await c.chat_agent(session, user.org_id, str(agent_id)) if is_uuid(agent_id) else None
    if not agent:
        return JSONResponse(NOT_FOUND, status_code=404)
    try:
        inputs = normalise_inputs(agent["spec"].get("inputs"))
    except Exception:  # noqa: BLE001 - a spec too broken to read asks for nothing
        inputs = []
    return _plain(
        {
            "agent": {
                "id": agent["id"],
                "name": agent["name"],
                "purpose": agent["spec"].get("purpose") or "",
                "published": agent["published"],
                "retired": agent["status"] == "retired",
            },
            "inputs": inputs,
        }
    )


@router.get("/chats", operation_id="listChats", response_model=None)
async def list_chats(request: Request, user: CurrentUser, session: Session) -> dict | JSONResponse:
    """This person's conversations with one agent, newest first."""
    agent_id = request.query_params.get("agentId")
    if not agent_id:
        return JSONResponse({"error": "Which agent?"}, status_code=400)
    if not is_uuid(agent_id):
        return {"chats": []}
    rows = (
        (
            await session.execute(
                text(
                    """select c.id, c.title, c.updated_at,
                              (select r.status from runs r where r.chat_id = c.id order by r.started_at desc limit 1)
                                as last_status,
                              (select count(*)::int from runs r where r.chat_id = c.id) as turns
                         from chats c
                        where c.org_id = cast(:o as uuid) and c.user_id = cast(:u as uuid)
                          and c.agent_id = cast(:a as uuid)
                        order by c.updated_at desc
                        limit 50"""
                ),
                {"o": user.org_id, "u": user.id, "a": agent_id},
            )
        )
        .mappings()
        .all()
    )
    return {"chats": [js_row(r) for r in rows]}


@router.post("/chats", operation_id="startChat", response_model=None)
async def start_chat(request: Request, user: CurrentUser, session: Session) -> JSONResponse:
    """Starts a conversation: the chat, and its first turn."""
    body = await _body(request)
    if body is None:
        return JSONResponse({"error": "Send the message as JSON."}, status_code=400)
    agent_id = body.get("agentId")
    agent = await c.chat_agent(session, user.org_id, str(agent_id)) if is_uuid(agent_id) else None
    if not agent:
        return JSONResponse({"error": "Agent not found"}, status_code=404)

    msg = _message(body.get("message"))
    supplied = _values(body.get("values"))
    files = [js_text(v) for k in c.file_input_keys(agent["spec"]) if (v := supplied.get(k))]

    chat_id = (
        await session.execute(
            text(
                """insert into chats (org_id, agent_id, user_id, title)
                   values (cast(:o as uuid), cast(:a as uuid), cast(:u as uuid), :t) returning id::text"""
            ),
            {"o": user.org_id, "a": agent["id"], "u": user.id, "t": c.chat_title(msg, files)},
        )
    ).scalar_one()
    # The run refers to the chat, and is started on its own connection.
    await session.commit()
    r = await _start(
        request,
        user,
        agent_id=agent["id"],
        input=msg,
        values=supplied,
        dry_run=bool(body.get("dryRun")),
        use_draft=not agent["published"],
        chat_id=chat_id,
        message=msg,
    )
    if isinstance(r, JSONResponse):
        # Nothing was started, so there is no conversation to keep.
        await session.execute(text("delete from chats where id = cast(:c as uuid)"), {"c": chat_id})
        await session.commit()
        return r
    return JSONResponse({"chatId": chat_id, "runId": r[0]}, status_code=202)


@router.get("/chats/{chat_id}", operation_id="getChat", response_model=None)
async def get_chat(chat_id: str, request: Request, user: CurrentUser, session: Session) -> dict | JSONResponse:
    """The conversation, turn by turn."""
    chat = await _own_chat(session, user, chat_id)
    if not chat:
        return JSONResponse(NOT_FOUND, status_code=404)
    agent = await c.chat_agent(session, user.org_id, chat["agent_id"])
    if not agent:
        return JSONResponse(AGENT_GONE, status_code=404)
    turns = await c.chat_turns(
        session, user, chat_id, c.file_input_keys(agent["spec"]), recovers(request.app.state.settings)
    )
    return _plain({"chat": chat, "turns": turns})


@router.post("/chats/{chat_id}", operation_id="followUpChat", response_model=None)
async def follow_up(chat_id: str, request: Request, user: CurrentUser, session: Session) -> JSONResponse:
    """A follow-up: a new turn that knows what was said and found before."""
    chat = await _own_chat(session, user, chat_id)
    if not chat:
        return JSONResponse(NOT_FOUND, status_code=404)
    agent = await c.chat_agent(session, user.org_id, chat["agent_id"])
    if not agent:
        return JSONResponse(AGENT_GONE, status_code=404)

    body = await _body(request)
    if body is None:
        return JSONResponse({"error": "Send the message as JSON."}, status_code=400)
    msg = _message(body.get("message"))
    supplied = _values(body.get("values"))
    keys = c.file_input_keys(agent["spec"])
    if not msg and not any(supplied.get(k) for k in keys):
        return JSONResponse({"error": "Write a message or attach a file."}, status_code=400)

    turns = await c.chat_turns(session, user, chat_id, keys, recovers(request.app.state.settings))
    last = turns[-1] if turns else None
    # One turn at a time: while the last is working, or waiting for a person (an approval, or an
    # answer to "Did this happen?"), a new message would start a second line of work beside it.
    if last and not last["stuck"] and last["status"] in BUSY:
        return JSONResponse({"error": BUSY[last["status"]]}, status_code=409)

    # What was given before carries forward — the same file, the same period —
    # unless this message brings something new for it.
    carried: dict[str, Any] = dict(last["values"]) if last else {}
    for k, v in supplied.items():
        if trim("" if v is None else js_text(v)):
            carried[k] = v

    views = (
        (
            await session.execute(
                text(
                    """select distinct v.name from file_views v join runs r on r.id = v.run_id
                    where r.chat_id = cast(:c as uuid) and r.org_id = cast(:o as uuid) order by v.name"""
                ),
                {"c": chat_id, "o": user.org_id},
            )
        )
        .scalars()
        .all()
    )
    context = c.follow_up_context(turns, list(views))
    asks = f"The user now asks: {msg or '(no message — see the files given above)'}"
    await session.commit()
    r = await _start(
        request,
        user,
        agent_id=agent["id"],
        input="\n\n".join(x for x in (context, asks) if x),
        values=carried,
        dry_run=bool(body.get("dryRun")),
        use_draft=not agent["published"],
        chat_id=chat_id,
        message=msg,
        follow_up=len(turns) > 0,
    )
    if isinstance(r, JSONResponse):
        return r
    await session.execute(text("update chats set updated_at = now() where id = cast(:c as uuid)"), {"c": chat_id})
    await session.commit()
    return JSONResponse({"runId": r[0]}, status_code=202)


@router.delete("/chats/{chat_id}", operation_id="deleteChat", response_model=None)
async def delete_chat(chat_id: str, user: CurrentUser, session: Session) -> dict | JSONResponse:
    """Removes the conversation. Its runs stay in the run history."""
    chat = await _own_chat(session, user, chat_id)
    if not chat:
        return JSONResponse(NOT_FOUND, status_code=404)
    await session.execute(text("delete from chats where id = cast(:c as uuid)"), {"c": chat_id})
    await session.commit()
    return {"ok": True}
