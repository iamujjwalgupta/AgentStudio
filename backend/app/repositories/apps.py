"""The workspace's apps: web apps, dashboards and agent front-ends opened inside Agent
Studio. A port of src/lib/apps.ts with the same rules, answers and stored rows.

Five sample apps are built in. A workspace sees them until it removes one (recorded in
workspace_hidden_apps); editing or reordering one stores the workspace's own copy in
`apps` under the sample's id.

Differences from the Next.js code, on purpose:
- No in-memory stand-in when the database fails. There, a failed write still answered
  as if it had been saved (an app that vanished on restart, or never reached anyone
  else); here the failure is an error.
- Fields of the wrong type are read as text (or, for a position, ignored) instead of
  failing half way or landing in that stand-in. A `null` permissions setting is the
  default, where Next.js failed to store it.
- No `create table if not exists` at run time: the tables are part of the schema."""

from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.schedule import to_iso_string
from app.export.js import text as js_text
from app.export.js import trim, truthy

SANDBOX_PERMISSIONS = "allow-scripts allow-same-origin allow-forms allow-popups allow-downloads"
_BUILT = "2026-01-01T00:00:00Z"


def _builtin(i: int, id_: str, name: str, description: str, url: str, category: str, icon: str) -> dict[str, Any]:
    return {
        "id": id_,
        "org_id": "system",
        "name": name,
        "description": description,
        "url": url,
        "category": category,
        "icon": icon,
        "display_mode": "canvas",
        "permissions": SANDBOX_PERMISSIONS,
        "position": i,
        "is_builtin": True,
        "created_at": _BUILT,
        "updated_at": _BUILT,
    }


BUILTIN_APPS: list[dict[str, Any]] = [
    _builtin(
        0,
        "builtin-langgraph-studio",
        "LangGraph State Visualizer",
        "Interactive state graph inspector and multi-agent workflow visualizer for reasoning cycles.",
        "https://langchain-ai.github.io/langgraph/",
        "agent-ui",
        "bot",
    ),
    _builtin(
        1,
        "builtin-gradio-playground",
        "Gradio AI Assistant Playground",
        "Interactive agent testbed with streaming chat, prompt inspections, and multi-modal attachments.",
        "https://gradio.app/",
        "agent-ui",
        "sparkles",
    ),
    _builtin(
        2,
        "builtin-grafana-metrics",
        "Grafana Agent Observability",
        "Real-time token consumption, LLM execution latency, cost metrics, and error rates.",
        "https://play.grafana.org/d/000000012/grafana-play-home",
        "dashboard",
        "chart",
    ),
    _builtin(
        3,
        "builtin-swagger-console",
        "Swagger / OpenAPI Live Console",
        "Live REST API testbed and interactive schema viewer for enterprise tool endpoints.",
        "https://petstore.swagger.io/",
        "dev-tools",
        "terminal",
    ),
    _builtin(
        4,
        "builtin-streamlit-hub",
        "Streamlit Operations Hub",
        "Interactive data dashboards, workflow triggers, and operational telemetry for agent pipelines.",
        "https://share.streamlit.io/",
        "analytics",
        "database",
    ),
]
_TEMPLATES = {a["id"]: a for a in BUILTIN_APPS}

_COLUMNS = """id, org_id, name, description, url, category, icon, display_mode, permissions,
              position, created_by, created_at, updated_at"""


def _is_builtin_id(app_id: str) -> bool:
    return app_id.startswith("builtin-") or app_id in _TEMPLATES


def _row(r: Any, *, with_builtin: bool = True) -> dict[str, Any]:
    d = dict(r)
    for k in ("org_id", "created_by"):
        if d.get(k) is not None:
            d[k] = str(d[k])
    for k in ("created_at", "updated_at"):
        if isinstance(d.get(k), datetime):
            d[k] = to_iso_string(d[k])
    if with_builtin:
        d["is_builtin"] = d["id"].startswith("builtin-")
    return d


def _url(v: Any) -> str:
    """Trimmed, with https:// put in front of an address given without a scheme."""
    url = trim(js_text(v))
    return url if url.startswith(("http://", "https://")) else "https://" + url


def _str_or(v: Any, default: str) -> str:
    """`v || default`, as text."""
    return js_text(v) if truthy(v) else default


def _position(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


async def _hidden(session: AsyncSession, org_id: str) -> set[str]:
    rows = await session.execute(
        text("select app_id from workspace_hidden_apps where org_id = cast(:o as uuid)"), {"o": org_id}
    )
    return {r[0] for r in rows}


async def list_apps(session: AsyncSession, org_id: str) -> list[dict[str, Any]]:
    """The workspace's apps in its order: its own, then any sample it has not removed
    or stored a copy of. Ties keep the newest first, samples after the workspace's own."""
    hidden = await _hidden(session, org_id)
    rows = await session.execute(
        text(
            f"""select {_COLUMNS},
                       (select name from users where id = apps.created_by) as created_by_name
                  from apps
                 where org_id = cast(:o as uuid)
                 order by position asc, created_at desc"""
        ),
        {"o": org_id},
    )
    own = [_row(r, with_builtin=False) for r in rows.mappings() if r["id"] not in hidden]
    stored = {a["id"] for a in own}
    samples = [dict(b) for b in BUILTIN_APPS if b["id"] not in hidden and b["id"] not in stored]
    combined = [{**a, "is_builtin": bool(a.get("is_builtin") or a["id"].startswith("builtin-"))} for a in own + samples]
    combined.sort(key=lambda a: a.get("position") or 0)  # stable, as Array.prototype.sort
    return combined


async def get_app(session: AsyncSession, org_id: str, app_id: str) -> dict[str, Any] | None:
    """One app of this workspace: its own row, else the sample of that id. None when it
    was removed or does not exist."""
    if app_id in await _hidden(session, org_id):
        return None
    r = (
        (
            await session.execute(
                text(f"select {_COLUMNS} from apps where id = :id and org_id = cast(:o as uuid)"),
                {"id": app_id, "o": org_id},
            )
        )
        .mappings()
        .first()
    )
    if r:
        return _row(r)
    template = _TEMPLATES.get(app_id)
    return dict(template) if template else None


async def create_app(session: AsyncSession, org_id: str, user_id: str | None, data: dict[str, Any]) -> dict[str, Any]:
    """A new app at the end of the list. `data["name"]` and `data["url"]` are checked
    by the caller."""
    permissions = data.get("permissions")
    max_pos = (
        await session.execute(text("select max(position) from apps where org_id = cast(:o as uuid)"), {"o": org_id})
    ).scalar()
    r = (
        (
            await session.execute(
                text(
                    f"""insert into apps (org_id, name, description, url, category, icon, display_mode, permissions,
                                      position, created_by)
                    values (cast(:o as uuid), :name, :description, :url, :category, :icon, :mode, :permissions,
                            :position, cast(:u as uuid))
                    returning {_COLUMNS}"""
                ),
                {
                    "o": org_id,
                    "name": trim(js_text(data.get("name") or "")),
                    "description": trim(_str_or(data.get("description"), "")),
                    "url": _url(data.get("url") or ""),
                    "category": _str_or(data.get("category"), "custom"),
                    "icon": _str_or(data.get("icon"), "globe"),
                    "mode": _str_or(data.get("display_mode"), "canvas"),
                    "permissions": js_text(permissions) if permissions not in (None, "") else "unrestricted",
                    "position": (max_pos or 0) + 1,
                    "u": user_id,
                },
            )
        )
        .mappings()
        .one()
    )
    return _row(r, with_builtin=False)


async def update_app(session: AsyncSession, org_id: str, app_id: str, data: dict[str, Any]) -> dict[str, Any]:
    """Change an app; given fields only. Editing an app brings it back if it had been
    removed. A sample's first edit stores the workspace's copy of it; so does editing
    an id that does not exist, as in Next.js."""
    await session.execute(
        text("delete from workspace_hidden_apps where org_id = cast(:o as uuid) and app_id = :id"),
        {"o": org_id, "id": app_id},
    )

    def given(key: str) -> str | None:
        v = data.get(key)
        return None if v is None else js_text(v)

    url = _url(data["url"]) if truthy(data.get("url")) else None
    name = given("name")
    description = given("description")
    fields = {
        "name": trim(name) if name is not None else None,
        "description": trim(description) if description is not None else None,
        "url": url,
        "category": given("category"),
        "icon": given("icon"),
        "mode": given("display_mode"),
        "permissions": given("permissions"),
        "position": _position(data.get("position")),
    }
    exists = (
        await session.execute(
            text("select 1 from apps where id = :id and org_id = cast(:o as uuid)"), {"id": app_id, "o": org_id}
        )
    ).first()
    if exists:
        r = (
            (
                await session.execute(
                    text(
                        f"""update apps
                           set name = coalesce(:name, name),
                               description = coalesce(:description, description),
                               url = coalesce(:url, url),
                               category = coalesce(:category, category),
                               icon = coalesce(:icon, icon),
                               display_mode = coalesce(:mode, display_mode),
                               permissions = coalesce(:permissions, permissions),
                               position = coalesce(cast(:position as integer), position),
                               updated_at = now()
                         where id = :id and org_id = cast(:o as uuid)
                     returning {_COLUMNS}"""
                    ),
                    {**fields, "id": app_id, "o": org_id},
                )
            )
            .mappings()
            .one()
        )
        return _row(r)

    t = _TEMPLATES.get(app_id, {})
    r = (
        (
            await session.execute(
                text(
                    f"""insert into apps (id, org_id, name, description, url, category, icon, display_mode, permissions,
                                      position)
                    values (:id, cast(:o as uuid), :name, :description, :url, :category, :icon, :mode, :permissions,
                            :position)
                    on conflict (id, org_id) do update
                      set name = excluded.name, description = excluded.description, url = excluded.url,
                          category = excluded.category, icon = excluded.icon, display_mode = excluded.display_mode,
                          permissions = excluded.permissions, position = excluded.position, updated_at = now()
                    returning {_COLUMNS}"""
                ),
                {
                    "id": app_id,
                    "o": org_id,
                    "name": trim(name if name is not None else t.get("name", "Custom App")),
                    "description": trim(description if description is not None else t.get("description", "")),
                    "url": url if url is not None else t.get("url", ""),
                    "category": fields["category"] if fields["category"] is not None else t.get("category", "agent-ui"),
                    "icon": fields["icon"] if fields["icon"] is not None else t.get("icon", "globe"),
                    "mode": fields["mode"] if fields["mode"] is not None else t.get("display_mode", "canvas"),
                    "permissions": (
                        fields["permissions"]
                        if fields["permissions"] is not None
                        else t.get("permissions", "unrestricted")
                    ),
                    "position": fields["position"] if fields["position"] is not None else t.get("position", 0),
                },
            )
        )
        .mappings()
        .one()
    )
    return _row(r)


async def delete_app(session: AsyncSession, org_id: str, app_id: str) -> None:
    """Take an app off the workspace's list. A sample stays off until the samples are
    restored; the app itself, wherever it runs, is untouched."""
    await session.execute(
        text("delete from apps where id = :id and org_id = cast(:o as uuid)"), {"id": app_id, "o": org_id}
    )
    if _is_builtin_id(app_id):
        await session.execute(
            text(
                """insert into workspace_hidden_apps (org_id, app_id) values (cast(:o as uuid), :id)
                   on conflict (org_id, app_id) do nothing"""
            ),
            {"o": org_id, "id": app_id},
        )


async def reorder_apps(session: AsyncSession, org_id: str, app_ids: list[str]) -> None:
    """The order everyone in the workspace sees. A sample's place is kept by storing
    the workspace's copy of it."""
    for index, app_id in enumerate(app_ids):
        t = _TEMPLATES.get(app_id)
        if t:
            await session.execute(
                text(
                    """insert into apps (id, org_id, name, description, url, category, icon, display_mode,
                                         permissions, position)
                       values (:id, cast(:o as uuid), :name, :description, :url, :category, :icon, :mode,
                               :permissions, :position)
                       on conflict (id, org_id) do update set position = excluded.position, updated_at = now()"""
                ),
                {
                    "id": app_id,
                    "o": org_id,
                    "name": t["name"],
                    "description": t["description"],
                    "url": t["url"],
                    "category": t["category"],
                    "icon": t["icon"],
                    "mode": t["display_mode"],
                    "permissions": t["permissions"],
                    "position": index,
                },
            )
        else:
            await session.execute(
                text("update apps set position = :p, updated_at = now() where id = :id and org_id = cast(:o as uuid)"),
                {"p": index, "id": app_id, "o": org_id},
            )


async def removed_samples(session: AsyncSession, org_id: str) -> int:
    """How many of the samples the workspace removed."""
    return len({b["id"] for b in BUILTIN_APPS} & await _hidden(session, org_id))


async def restore_samples(session: AsyncSession, org_id: str) -> None:
    """Bring back every sample app the workspace removed."""
    await session.execute(text("delete from workspace_hidden_apps where org_id = cast(:o as uuid)"), {"o": org_id})
