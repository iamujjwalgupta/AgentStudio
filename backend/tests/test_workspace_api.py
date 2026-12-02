"""Switching workspace, starting one, and the sidebar counts, on a real database."""

from tests.conftest import PASSWORD, needs_db

pytestmark = needs_db


async def sign_in(client, person) -> None:
    r = await client.post("/api/auth/login", json={"email": person["email"], "password": PASSWORD})
    assert r.status_code == 200


async def test_switching_to_a_workspace_you_belong_to(api, seed):
    ann = await seed.person("Ann", owns="Acme Finance")
    bob = await seed.person("Bob", owns="Bob Ltd")
    await seed.join(ann["id"], bob["org"], "builder")
    async with api() as client:
        await sign_in(client, ann)
        r = await client.post("/api/workspace", json={"orgId": bob["org"]})
        assert r.status_code == 200 and r.json() == {"ok": True}
        me = (await client.get("/api/me")).json()
        assert me["org_id"] == bob["org"] and me["org_name"] == "Bob Ltd"
        assert me["role"] == "builder" and me["is_owner"] is False and me["permissions"] == []
        # And back again.
        await client.post("/api/workspace", json={"orgId": ann["org"]})
        assert (await client.get("/api/me")).json()["org_id"] == ann["org"]


async def test_cannot_switch_to_someone_elses_workspace(api, seed):
    ann = await seed.person("Ann")
    eve = await seed.person("Eve", owns="Eve Corp")
    async with api() as client:
        await sign_in(client, ann)
        for target in (eve["org"], "not-a-uuid", None):
            r = await client.post("/api/workspace", json={"orgId": target})
            assert r.status_code == 403 and r.json() == {"detail": "You are not a member of that workspace."}
        assert (await client.get("/api/me")).json()["org_id"] == ann["org"]


async def test_switching_needs_a_session(api):
    async with api() as client:
        assert (await client.post("/api/workspace", json={"orgId": "x"})).status_code == 401
        assert (await client.get("/api/nav-counts")).status_code == 401


async def test_an_admin_creates_a_workspace_and_lands_in_it(api, seed):
    ann = await seed.person("Ann")
    async with api() as client:
        await sign_in(client, ann)
        r = await client.post("/api/workspace", json={"action": "create", "name": "  New Venture  "})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True and body["name"] == "New Venture" and body["orgId"]
        seed.orgs.append(body["orgId"])  # cleaned up with the rest
        me = (await client.get("/api/me")).json()
    assert me["org_id"] == body["orgId"] and me["org_name"] == "New Venture"
    assert me["is_owner"] is True and me["role"] == "admin" and len(me["memberships"]) == 2
    audit = await seed.sql(
        "select action, detail->>'name' from audit_events where org_id = cast(:o as uuid)", o=body["orgId"]
    )
    assert [tuple(r) for r in audit] == [("Created workspace", "New Venture")]


async def test_a_long_name_is_cut_to_80_characters(api, seed):
    ann = await seed.person("Ann")
    async with api() as client:
        await sign_in(client, ann)
        body = (await client.post("/api/workspace", json={"action": "create", "name": "x" * 200})).json()
    seed.orgs.append(body["orgId"])
    assert body["name"] == "x" * 80


async def test_creating_needs_a_name(api, seed):
    ann = await seed.person("Ann")
    async with api() as client:
        await sign_in(client, ann)
        r = await client.post("/api/workspace", json={"action": "create", "name": "   "})
    assert r.status_code == 400 and r.json() == {"detail": "Give the workspace a name."}


async def test_only_admins_and_owners_create_workspaces(api, seed):
    ann = await seed.person("Ann", owns="Acme Finance")
    bob = await seed.person("Bob")
    await seed.join(bob["id"], ann["org"], "builder")
    async with api() as client:
        await sign_in(client, bob)
        await client.post("/api/workspace", json={"orgId": ann["org"]})  # Bob views Acme, as a builder
        r = await client.post("/api/workspace", json={"action": "create", "name": "Bob's other one"})
    assert r.status_code == 403 and r.json() == {"detail": "Only workspace admins can create a workspace."}


async def test_nav_counts_cover_only_what_is_waiting_in_the_workspace_being_viewed(api, seed):
    ann = await seed.person("Ann", owns="Acme Finance")
    other = await seed.person("Other", owns="Other Org")
    _, run = await seed.agent_with_run(ann["org"])  # running now
    await seed.agent_with_run(ann["org"], minutes_ago=45)  # "running" too long: stopped
    await seed.agent_with_run(ann["org"], run_status="completed")
    await seed.approval(ann["org"], run)
    await seed.approval(ann["org"], run)
    await seed.approval(ann["org"], run, status="approved")
    await seed.download_request(ann["org"], ann)  # admins see these on Approvals too
    await seed.share(other["org"], ann["id"], ann["org"])
    await seed.share(other["org"], ann["id"], ann["org"], status="accepted")
    _, other_run = await seed.agent_with_run(other["org"])
    await seed.approval(other["org"], other_run)  # another workspace: not counted
    async with api() as client:
        await sign_in(client, ann)
        r = await client.get("/api/nav-counts")
    assert r.status_code == 200 and r.json() == {"approvals": 3, "shares": 1, "running": 1}


async def test_builders_do_not_count_skill_download_requests(api, seed):
    ann = await seed.person("Ann", owns="Acme Finance")
    bob = await seed.person("Bob")
    await seed.join(bob["id"], ann["org"], "builder")
    await seed.download_request(ann["org"], ann)
    async with api() as client:
        await sign_in(client, bob)
        await client.post("/api/workspace", json={"orgId": ann["org"]})
        counts = (await client.get("/api/nav-counts")).json()
    assert counts == {"approvals": 0, "shares": 0, "running": 0}
