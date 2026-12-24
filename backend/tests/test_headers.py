"""The security headers of every kind of response (app/core/headers.py): the app's own pages, the
API, the bridge script other sites load, and the API's own documentation. Pages passed on from
other apps are in test_apps.py. No database needed."""

from pathlib import Path

import pytest


def rules(response) -> dict[str, str]:
    policy = response.headers["content-security-policy"]
    return {name: rest for name, _, rest in (d.partition(" ") for d in policy.split("; "))}


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    for folder in ("static", "sdk"):
        (tmp_path / folder).mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>Agent Studio</title>")
    (tmp_path / "static" / "index-abc.js").write_text("console.log(1)")
    (tmp_path / "sdk" / "agent-studio-bridge.js").write_text("/* bridge */")
    return tmp_path


async def test_a_page_runs_only_its_own_scripts_and_no_site_may_frame_it(client_for, dist):
    async with client_for(frontend_dist=str(dist)) as client:
        for path in ("/", "/login", "/agents/abc/chat", "/static/index-abc.js", "/no/such/page"):
            r = await client.get(path)
            assert r.status_code == 200
            csp = rules(r)
            assert csp["frame-ancestors"] == "'none'" and r.headers["x-frame-options"] == "DENY"
            # No inline script, no eval, no other site's script.
            assert csp["script-src"] == "'self'"
            assert (csp["object-src"], csp["base-uri"], csp["form-action"]) == ("'none'", "'none'", "'self'")
            assert csp["connect-src"] == "'self'"
            assert r.headers["x-content-type-options"] == "nosniff"
            assert r.headers["referrer-policy"] == "strict-origin-when-cross-origin"
            # What the app does load: its fonts, and the apps a workspace adds, in frames.
            assert "https://fonts.googleapis.com" in csp["style-src"] and csp["font-src"].endswith("fonts.gstatic.com")
            assert csp["frame-src"] == "'self' https: http:"
            # Signing in to an app in a window of its own still works.
            assert r.headers["cross-origin-opener-policy"] == "same-origin-allow-popups"
            # A device feature given to an app on its frame must not be taken back here.
            for given in ("camera", "microphone", "clipboard", "display-capture", "storage-access", "publickey"):
                assert given not in r.headers["permissions-policy"]


async def test_an_api_answer_is_data_that_can_run_nothing(client_for):
    async with client_for() as client:
        for r in (await client.get("/api/me"), await client.get("/api/no-such-thing"), await client.post("/api/auth")):
            csp = rules(r)
            assert csp["default-src"] == "'none'" and csp["frame-ancestors"] == "'none'" and "sandbox" in csp
            assert r.headers["x-frame-options"] == "DENY" and r.headers["x-content-type-options"] == "nosniff"
            assert r.headers["cross-origin-resource-policy"] == "same-origin"


async def test_other_sites_may_load_the_bridge_script(client_for, dist):
    async with client_for(frontend_dist=str(dist)) as client:
        r = await client.get("/sdk/agent-studio-bridge.js")
    assert r.text == "/* bridge */" and r.headers["cross-origin-resource-policy"] == "cross-origin"
    assert "javascript" in r.headers["content-type"] and r.headers["x-content-type-options"] == "nosniff"


async def test_a_routes_own_stricter_header_is_kept(client_for):
    """A sign-in's return address carries a one-time code, so that route sends no referrer at all."""
    async with client_for() as client:
        r = await client.get("/api/auth/sso/callback", params={"state": "x", "code": "secret"})
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers.get_list("referrer-policy") == ["no-referrer"]


async def test_only_https_places_ask_for_https(client_for):
    async with client_for() as client:
        assert "strict-transport-security" not in (await client.get("/api/me")).headers
    async with client_for(env="production") as client:
        assert (await client.get("/api/me")).headers["strict-transport-security"] == "max-age=31536000"


async def test_the_documentation_page_works_where_there_is_one(client_for):
    async with client_for() as client:
        r = await client.get("/api/docs")
        schema = await client.get("/api/openapi.json")
    assert r.status_code == 200 and "cdn.jsdelivr.net" in rules(r)["script-src"]
    assert rules(r)["frame-ancestors"] == "'none'"
    assert rules(schema)["default-src"] == "'none'"
