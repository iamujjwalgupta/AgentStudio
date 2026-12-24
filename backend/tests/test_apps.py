"""Apps on a real database: the sample apps, adding, editing, arranging, removing and
restoring, the audit trail, and loading an app "via Agent Studio" with the holes the
Next.js proxy had closed (see app/api/app_proxy.py)."""

import httpx
import pytest

from tests.conftest import PASSWORD, needs_db

pytestmark = needs_db

SAMPLES = [
    "builtin-langgraph-studio",
    "builtin-gradio-playground",
    "builtin-grafana-metrics",
    "builtin-swagger-console",
    "builtin-streamlit-hub",
]
# A public address written as an IP, so the safety check needs no DNS lookup.
OUTSIDE = "https://93.184.216.34"


@pytest.fixture
async def ws(api, seed):
    """Ann owns Acme and Bob builds there, where builders may manage the apps; Zed has a workspace
    of his own."""
    ann = await seed.person("Ann", owns="Acme Finance")
    bob = await seed.person("Bob")
    zed = await seed.person("Zed", owns="Zed Ltd")
    await seed.join(bob["id"], ann["org"], "builder")
    await seed.policy(ann["org"], {"access": {"apps": "builders"}})
    await seed.sql(
        "update users set active_org_id = cast(:o as uuid) where id = cast(:u as uuid)", o=ann["org"], u=bob["id"]
    )

    def as_(person, **kw):
        class _C:
            async def __aenter__(self):
                self.ctx = api(**kw)
                client = await self.ctx.__aenter__()
                r = await client.post("/api/auth/login", json={"email": person["email"], "password": PASSWORD})
                assert r.status_code == 200
                return client

            async def __aexit__(self, *exc):
                await self.ctx.__aexit__(*exc)

        return _C()

    yield {"ann": ann, "bob": bob, "zed": zed, "as": as_}
    for org in (ann["org"], zed["org"]):
        await seed.sql("delete from apps where org_id = cast(:o as uuid)", o=org)
        await seed.sql("delete from workspace_hidden_apps where org_id = cast(:o as uuid)", o=org)


async def trail(seed, org):
    rows = await seed.sql(
        "select action, actor_name, entity_id, detail from audit_events where org_id = cast(:o as uuid)"
        " and entity = 'app' order by id",
        o=org,
    )
    return [(r.action, r.actor_name, r.entity_id, r.detail) for r in rows]


async def test_a_new_workspace_sees_the_samples(ws):
    async with ws["as"](ws["bob"]) as client:
        apps = (await client.get("/api/apps")).json()["apps"]
        one = await client.get("/api/apps/builtin-gradio-playground")
        missing = await client.get("/api/apps/nope")
    assert [a["id"] for a in apps] == SAMPLES
    assert all(a["is_builtin"] and a["org_id"] == "system" and a["display_mode"] == "canvas" for a in apps)
    assert [a["position"] for a in apps] == [0, 1, 2, 3, 4]
    assert one.json()["app"]["name"] == "Gradio AI Assistant Playground"
    assert (missing.status_code, missing.json()) == (404, {"error": "Application not found."})


async def test_adding_an_app(ws, seed):
    async with ws["as"](ws["bob"]) as client:
        no_name = await client.post("/api/apps", json={"name": "  ", "url": "x.example"})
        no_url = await client.post("/api/apps", json={"name": "Recon"})
        r = await client.post(
            "/api/apps", json={"name": " Recon ", "url": " recon.example/app ", "description": " Bank "}
        )
        second = await client.post(
            "/api/apps", json={"name": "Other", "url": "http://o.example", "permissions": "proxy"}
        )
        apps = (await client.get("/api/apps")).json()["apps"]

    assert (no_name.status_code, no_name.json()) == (400, {"error": "Please provide an application name."})
    assert (no_url.status_code, no_url.json()) == (400, {"error": "Please provide a valid web application URL."})
    assert r.status_code == 201
    app = r.json()["app"]
    assert (app["name"], app["url"], app["description"]) == ("Recon", "https://recon.example/app", "Bank")
    assert (app["category"], app["icon"], app["display_mode"], app["permissions"], app["position"]) == (
        "custom", "globe", "canvas", "unrestricted", 1
    )  # fmt: skip
    assert "is_builtin" not in app and app["created_by"] == ws["bob"]["id"]
    assert second.json()["app"]["position"] == 2
    # Positions 0–4 are the samples', so the new apps sit among them by number.
    assert [a["id"] for a in apps][:3] == [SAMPLES[0], app["id"], SAMPLES[1]]
    listed = next(a for a in apps if a["id"] == app["id"])
    assert (listed["created_by_name"], listed["is_builtin"]) == ("Bob", False)
    assert await trail(seed, ws["ann"]["org"]) == [
        ("app.create", "Bob", app["id"], {"name": "Recon", "url": "https://recon.example/app", "category": "custom"}),
        (
            "app.create",
            "Bob",
            second.json()["app"]["id"],
            {"name": "Other", "url": "http://o.example", "category": "custom"},
        ),
    ]


async def test_editing_removing_and_restoring(ws, seed):
    org = ws["ann"]["org"]
    async with ws["as"](ws["bob"]) as client:
        own = (await client.post("/api/apps", json={"name": "Recon", "url": "https://r.example"})).json()["app"]
        edited = (await client.put(f"/api/apps/{own['id']}", json={"url": "r2.example", "permissions": "proxy"})).json()
        sample = (await client.put("/api/apps/builtin-grafana-metrics", json={"name": " Our Grafana "})).json()
        removed = await client.delete("/api/apps/builtin-swagger-console")
        listed = (await client.get("/api/apps")).json()
        after_remove = [a["id"] for a in listed["apps"]]
        assert listed["removedSamples"] == 1
        gone = await client.get("/api/apps/builtin-swagger-console")
        await client.delete(f"/api/apps/{own['id']}")
        restored = (await client.post("/api/apps/restore")).json()
        assert (await client.get("/api/apps")).json()["removedSamples"] == 0

    assert (edited["app"]["url"], edited["app"]["permissions"], edited["app"]["name"]) == (
        "https://r2.example", "proxy", "Recon"
    )  # fmt: skip
    # A sample's first edit stores the workspace's copy, with the sample's other details.
    s = sample["app"]
    assert (s["id"], s["name"], s["is_builtin"], s["position"], s["org_id"]) == (
        "builtin-grafana-metrics", "Our Grafana", True, 2, org
    )  # fmt: skip
    assert s["url"] == "https://play.grafana.org/d/000000012/grafana-play-home"
    assert removed.json() == {"ok": True}
    assert "builtin-swagger-console" not in after_remove and gone.status_code == 404
    assert [a["id"] for a in restored["apps"]] == SAMPLES and restored["success"] is True
    assert [a["name"] for a in restored["apps"]][2] == "Our Grafana"
    assert [(a, n, e) for a, n, e, _ in await trail(seed, org)] == [
        ("app.create", "Bob", own["id"]),
        ("app.update", "Bob", own["id"]),
        ("app.update", "Bob", "builtin-grafana-metrics"),
        ("app.delete", "Bob", "builtin-swagger-console"),
        ("app.delete", "Bob", own["id"]),
        ("app.restore_defaults", "Bob", "defaults"),
    ]
    details = [d for *_, d in await trail(seed, org)]
    assert details[1] == {"name": "Recon", "url": "https://r2.example"}
    assert details[3] == {"name": "Swagger / OpenAPI Live Console"}
    assert details[5] == {}


async def test_editing_brings_a_removed_sample_back(ws):
    async with ws["as"](ws["ann"]) as client:
        await client.delete("/api/apps/builtin-streamlit-hub")
        await client.put("/api/apps/builtin-streamlit-hub", json={"description": "Ops"})
        apps = (await client.get("/api/apps")).json()["apps"]
    assert [a["description"] for a in apps if a["id"] == "builtin-streamlit-hub"] == ["Ops"]


async def test_arranging(ws):
    async with ws["as"](ws["ann"]) as client:
        own = (await client.post("/api/apps", json={"name": "Mine", "url": "m.example"})).json()["app"]
        bad = await client.put("/api/apps/reorder", json={"appIds": []})
        order = [own["id"], *reversed(SAMPLES)]
        r = await client.put("/api/apps/reorder", json={"appIds": order})
        apps = (await client.get("/api/apps")).json()["apps"]
    assert (bad.status_code, bad.json()) == (400, {"error": "Missing appIds array."})
    assert r.json() == {"success": True, "appIds": order}
    assert [a["id"] for a in apps] == order and [a["position"] for a in apps] == list(range(6))


async def test_the_page_that_opens_an_app(ws, seed):
    org = ws["ann"]["org"]
    await seed.agent(org, "Zeta checker")
    await seed.agent(org, "Alpha reviewer")
    async with ws["as"](ws["bob"]) as client:
        r = (await client.get("/api/apps/builtin-gradio-playground/canvas")).json()
        missing = await client.get("/api/apps/nope/canvas")
    assert r["app"]["id"] == "builtin-gradio-playground" and [a["id"] for a in r["apps"]] == SAMPLES
    assert [a["name"] for a in r["agents"]] == ["Alpha reviewer", "Zeta checker"]
    assert set(r["agents"][0]) == {"id", "name", "archetype", "description"}
    assert (missing.status_code, missing.json()) == (404, {"error": "Application not found."})


async def test_workspaces_do_not_see_each_others_apps(ws):
    async with ws["as"](ws["ann"]) as client:
        own = (await client.post("/api/apps", json={"name": "Mine", "url": "m.example"})).json()["app"]
        await client.delete("/api/apps/builtin-gradio-playground")
    async with ws["as"](ws["zed"]) as client:
        listed = [a["id"] for a in (await client.get("/api/apps")).json()["apps"]]
        one = await client.get(f"/api/apps/{own['id']}")
    assert listed == SAMPLES and one.status_code == 404


# ── loading an app via Agent Studio ─────────────────────────────────────────────


async def _app(client, url=OUTSIDE + "/start", **extra):
    r = await client.post("/api/apps", json={"name": "Recon", "url": url, "permissions": "proxy", **extra})
    return r.json()["app"]["id"]


async def test_proxy_needs_sign_in_and_this_workspaces_app(ws, api):
    async with ws["as"](ws["ann"]) as client:
        app_id = await _app(client)
    async with api() as anon:
        r = await anon.get(f"/api/apps/{app_id}/proxy")
        assets = await anon.get("/assets/index.js")
    async with ws["as"](ws["zed"]) as client:
        other = await client.get(f"/api/apps/{app_id}/proxy")
    assert r.status_code == 401 and assets.status_code == 401
    assert (other.status_code, other.json()) == (404, {"error": "Embedded application not found"})


async def test_proxy_serves_the_page_without_our_sign_in(ws):
    sent: list[httpx.Request] = []

    def outside(req: httpx.Request) -> httpx.Response:
        sent.append(req)
        return httpx.Response(
            200,
            headers=[
                ("content-type", "text/html; charset=utf-8"),
                ("x-frame-options", "DENY"),
                ("set-cookie", "sid=abc; Domain=93.184.216.34; Secure; SameSite=None; Path=/"),
                ("set-cookie", "as_session=stolen; Path=/"),
            ],
            text=(
                '<html><head><link href="/assets/a.css"></head><body><script src="/assets/a.js"></script></body></html>'
            ),
        )

    async with ws["as"](ws["ann"], outside=outside) as client:
        app_id = await _app(client)
        client.cookies.set("sid", "abc")
        r = await client.get(f"/api/apps/{app_id}/proxy?tab=2", headers={"metadata-flavor": "Google"})

    (req,) = sent
    assert str(req.url) == OUTSIDE + "/start?tab=2"
    assert req.headers["host"] == "93.184.216.34" and req.headers["origin"] == OUTSIDE
    assert "metadata-flavor" not in req.headers
    # The app's own cookie goes to it; Agent Studio's sign-in never does.
    assert req.headers["cookie"] == "sid=abc"
    assert r.status_code == 200
    # Its own refusal to be framed is replaced: Agent Studio may show it, and no other site.
    assert r.headers.get_list("x-frame-options") == ["SAMEORIGIN"]
    assert r.headers.get_list("content-security-policy") == ["frame-ancestors 'self'"]
    body = r.text
    assert f'href="/api/apps/{app_id}/proxy/assets/a.css"' in body
    assert f'src="/api/apps/{app_id}/proxy/assets/a.js"' in body
    assert body.index('data-agent-studio-proxy="true"') < body.index("<link")
    cookies = r.headers.get_list("set-cookie")
    assert cookies == [
        "sid=abc; SameSite=Lax; Path=/",
        f"agent_studio_proxy_app_id={app_id}; Path=/; SameSite=Lax; Max-Age=86400",
    ]


async def test_proxy_redirects_files_and_refusals(ws):
    hosts: list[str] = []

    def outside(req: httpx.Request) -> httpx.Response:
        hosts.append(f"{req.url.host}{req.url.path}")
        if req.url.path == "/login":
            return httpx.Response(302, headers={"location": OUTSIDE + "/home?x=1"})
        if req.url.path == "/away":
            return httpx.Response(302, headers={"location": "https://elsewhere.example/"})
        if req.url.path == "/api/v1/items":
            return httpx.Response(200, json={"items": [1]})
        if req.url.path == "/assets/app.js":
            return httpx.Response(200, headers={"content-type": "text/javascript"}, text="1")
        return httpx.Response(
            200, headers={"content-type": "application/json", "content-security-policy": "x"}, json={"ok": 1}
        )

    async with ws["as"](ws["ann"], outside=outside) as client:
        app_id = await _app(client)
        inside = await client.get(f"/api/apps/{app_id}/proxy/login")
        away = await client.get(f"/api/apps/{app_id}/proxy/away")
        data = await client.get(f"/api/apps/{app_id}/proxy/data.json")
        sneaky = await client.get(f"/api/apps/{app_id}/proxy//elsewhere.example/x")
        v1 = await client.get("/api/v1/items")  # the cookie set above says which app
        asset = await client.get("/assets/app.js")
        public_api = await client.post("/api/v1/agents/a1/invoke")
        private = await _app(client, url="http://127.0.0.1:9000")
        blocked = await client.get(f"/api/apps/{private}/proxy")

    assert inside.status_code == 302
    assert inside.headers["location"] == f"http://test/api/apps/{app_id}/proxy/home?x=1"
    assert away.headers["location"] == "https://elsewhere.example/"
    assert data.json() == {"ok": 1} and data.headers["content-security-policy"] == "frame-ancestors 'self'"
    assert data.headers["access-control-allow-origin"] == "*"
    # A doubled slash stays on the app's own site.
    assert sneaky.status_code == 200 and "93.184.216.34/elsewhere.example/x" in hosts
    assert not any(h.startswith("elsewhere") for h in hosts)
    assert v1.json() == {"items": [1]}
    # Passed on as they are, wherever the page asked for them.
    for r in (inside, data, v1, asset):
        assert r.headers["x-frame-options"] == "SAMEORIGIN" and "x-content-type-options" not in r.headers
    assert public_api.headers["x-frame-options"] == "DENY"
    assert (asset.text, asset.headers["cache-control"]) == ("1", "public, max-age=86400, immutable")
    assert public_api.status_code == 404
    assert blocked.status_code == 403
    assert blocked.json()["error"].startswith("Blocked upstream: Access to private/internal IPv4 address")


async def test_an_app_cannot_speak_for_the_whole_site(ws):
    """Its pages come from Agent Studio's own address, so what a site says about itself is not
    passed on: least of all leave to put a script of its own in front of every page here."""
    says = {
        "service-worker-allowed": "/",
        "clear-site-data": '"*"',
        "strict-transport-security": "max-age=0",
        "cross-origin-opener-policy": "unsafe-none",
        "cross-origin-embedder-policy": "require-corp",
        "permissions-policy": "camera=()",
        "report-to": "{}",
    }

    def outside(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/javascript", "x-own": "kept", **says}, text="1")

    async with ws["as"](ws["ann"], outside=outside) as client:
        app_id = await _app(client)
        for path in (f"/api/apps/{app_id}/proxy/sw.js", "/api/v1/sw.js", "/assets/sw.js"):
            r = await client.get(path)
            assert r.text == "1" and not set(says) & set(r.headers), path
        kept = await client.get(f"/api/apps/{app_id}/proxy/sw.js")
    assert kept.headers["x-own"] == "kept"
