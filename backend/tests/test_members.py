"""The Members page's API and the invitation banner's, on a real database: listing,
inviting, changing roles, removing, withdrawing, and accepting or declining, with
the Next.js routes' rules, messages and audit entries."""

import uuid

import pytest

from tests.conftest import PASSWORD, needs_db

pytestmark = needs_db


@pytest.fixture
async def ws(api, seed):
    """Acme is Ann's workspace. Ada is an admin there, Bob a builder; Cat has her own
    workspace and no place at Acme."""
    ann = await seed.person("Ann", owns="Acme Finance")
    ada = await seed.person("Ada")
    bob = await seed.person("Bob")
    cat = await seed.person("Cat", owns="Cat Co")
    for p, role in ((ada, "admin"), (bob, "builder")):
        await seed.join(p["id"], ann["org"], role)
        await seed.sql(
            "update users set active_org_id = cast(:o as uuid) where id = cast(:u as uuid)", o=ann["org"], u=p["id"]
        )

    def as_(person):
        class _C:
            async def __aenter__(self):
                self.ctx = api()
                client = await self.ctx.__aenter__()
                r = await client.post("/api/auth/login", json={"email": person["email"], "password": PASSWORD})
                assert r.status_code == 200
                return client

            async def __aexit__(self, *exc):
                await self.ctx.__aexit__(*exc)

        return _C()

    return {"ann": ann, "ada": ada, "bob": bob, "cat": cat, "as": as_}


async def audit(seed, org, action):
    return await seed.sql(
        "select actor_name, entity_id, detail from audit_events where org_id = cast(:o as uuid) and action = :a",
        o=org,
        a=action,
    )


async def test_the_owner_comes_first_and_only_managers_see_invitations(ws):
    async with ws["as"](ws["ann"]) as client:
        r = await client.post("/api/members", json={"email": "New.Person@Example.test", "role": "approver"})
        assert r.status_code == 200, r.text
        owner_view = (await client.get("/api/members")).json()
    async with ws["as"](ws["bob"]) as client:
        builder_view = (await client.get("/api/members")).json()

    names = [(m["name"], m["role"], m["is_owner"]) for m in owner_view["members"]]
    assert names == [("Ann", "admin", True), ("Ada", "admin", False), ("Bob", "builder", False)]
    assert owner_view["members"][0]["created_at"].endswith("Z")
    assert owner_view["canManageMembers"] is True and owner_view["inviteDays"] == 14
    assert owner_view["viewer"] == {"id": ws["ann"]["id"], "isOwner": True, "role": "admin"}
    (inv,) = owner_view["invitations"]
    assert (inv["email"], inv["role"], inv["status"], inv["invited_by_name"], inv["expired"]) == (
        "new.person@example.test", "approver", "pending", "Ann", False
    )  # fmt: skip
    assert "token" not in inv

    assert builder_view["canManageMembers"] is False and builder_view["invitations"] == []
    assert builder_view["viewer"] == {"id": ws["bob"]["id"], "isOwner": False, "role": "builder"}


async def test_inviting(ws, seed):
    async with ws["as"](ws["ada"]) as client:
        r = await client.post("/api/members", json={"email": "  Someone@Example.TEST ", "role": "builder"})
        assert r.status_code == 200
        body = r.json()
        twice = await client.post("/api/members", json={"email": "someone@example.test", "role": "admin"})
        member = await client.post("/api/members", json={"email": ws["bob"]["email"], "role": "admin"})
        known = await client.post("/api/members", json={"email": ws["cat"]["email"], "role": "admin"})
        bad_email = await client.post("/api/members", json={"email": "not-an-address", "role": "admin"})
        bad_role = await client.post("/api/members", json={"email": "x@y.zz", "role": "owner"})
    async with ws["as"](ws["bob"]) as client:
        builder = await client.post("/api/members", json={"email": "x@y.zz", "role": "builder"})

    assert body["invitation"]["email"] == "someone@example.test" and body["hasAccount"] is False
    assert body["link"].startswith("/login?invite=") and len(body["link"]) == len("/login?invite=") + 32
    (token,) = await seed.sql("select token from invitations where id = cast(:i as uuid)", i=body["invitation"]["id"])
    assert body["link"].endswith(token[0])

    assert twice.status_code == 409 and twice.json()["detail"] == "That address already has an invitation waiting."
    assert member.status_code == 409 and member.json()["detail"] == "Bob is already in this workspace."
    assert known.status_code == 200 and known.json()["hasAccount"] is True
    assert bad_email.status_code == 400 and bad_email.json()["detail"] == "Enter a valid email address."
    assert bad_role.status_code == 400 and bad_role.json()["detail"] == "Choose a role."
    assert builder.status_code == 403
    assert builder.json()["detail"] == "Only the workspace owner and admins can invite people."

    rows = await audit(seed, ws["ann"]["org"], "Invited someone to the workspace")
    assert {r.detail["email"] for r in rows} == {"someone@example.test", ws["cat"]["email"]}
    assert {r.actor_name for r in rows} == {"Ada"}


async def test_only_the_owner_changes_roles(ws, seed):
    async with ws["as"](ws["ann"]) as client:
        r = await client.patch(f"/api/members/{ws['bob']['id']}", json={"role": "approver"})
        own = await client.patch(f"/api/members/{ws['ann']['id']}", json={"role": "builder"})
        bad = await client.patch(f"/api/members/{ws['bob']['id']}", json={"role": "owner"})
        stranger = await client.patch(f"/api/members/{ws['cat']['id']}", json={"role": "builder"})
        junk = await client.patch("/api/members/not-an-id", json={"role": "builder"})
    async with ws["as"](ws["ada"]) as client:
        admin = await client.patch(f"/api/members/{ws['bob']['id']}", json={"role": "admin"})

    assert r.status_code == 200 and r.json() == {"ok": True, "role": "approver"}
    assert own.status_code == 400 and own.json()["detail"] == "The workspace owner's role cannot be changed."
    assert bad.status_code == 400 and bad.json()["detail"] == "Choose a role."
    assert stranger.status_code == 404 and junk.status_code == 404
    assert admin.status_code == 403 and admin.json()["detail"] == "Only the workspace owner can change roles."

    (role,) = await seed.sql(
        "select role from memberships where user_id = cast(:u as uuid) and org_id = cast(:o as uuid)",
        u=ws["bob"]["id"],
        o=ws["ann"]["org"],
    )
    assert role[0] == "approver"
    (entry,) = await audit(seed, ws["ann"]["org"], "Changed a member's role")
    assert entry.entity_id == ws["bob"]["id"] and entry.detail == {"member": ws["bob"]["email"], "role": "approver"}


async def test_removing_someone_sends_them_back_to_their_own_workspace(ws, seed):
    async with ws["as"](ws["ada"]) as client:
        admin = await client.delete(f"/api/members/{ws['bob']['id']}")
    async with ws["as"](ws["ann"]) as client:
        own = await client.delete(f"/api/members/{ws['ann']['id']}")
        r = await client.delete(f"/api/members/{ws['bob']['id']}")
        again = await client.delete(f"/api/members/{ws['bob']['id']}")
    async with ws["as"](ws["bob"]) as client:
        me = (await client.get("/api/me")).json()

    assert admin.status_code == 403 and admin.json()["detail"] == "Only the workspace owner can remove members."
    assert own.status_code == 400 and own.json()["detail"] == "The workspace owner cannot be removed."
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert again.status_code == 404
    assert me["org_name"] == "Home of Bob" and [m["org_name"] for m in me["memberships"]] == ["Home of Bob"]
    (entry,) = await audit(seed, ws["ann"]["org"], "Removed a member")
    assert entry.entity_id == ws["bob"]["id"] and entry.detail == {"member": ws["bob"]["email"]}


async def test_withdrawing_an_invitation(ws, seed):
    async with ws["as"](ws["ann"]) as client:
        inv = (await client.post("/api/members", json={"email": "a@b.cc", "role": "builder"})).json()["invitation"]
    async with ws["as"](ws["bob"]) as client:
        builder = await client.delete(f"/api/invitations/{inv['id']}")
    async with ws["as"](ws["ada"]) as client:
        r = await client.delete(f"/api/invitations/{inv['id']}")
        again = await client.delete(f"/api/invitations/{inv['id']}")
        junk = await client.delete("/api/invitations/nope")
        listed = (await client.get("/api/members")).json()["invitations"]

    assert builder.status_code == 403
    assert r.status_code == 200 and listed == []
    assert again.status_code == 404 and again.json()["detail"] == "Not found, or already decided."
    assert junk.status_code == 404
    (entry,) = await audit(seed, ws["ann"]["org"], "Withdrew an invitation")
    assert entry.actor_name == "Ada" and entry.detail == {"email": "a@b.cc"}


async def test_accepting_an_invitation_joins_and_switches_workspace(ws, seed):
    async with ws["as"](ws["ann"]) as client:
        await client.post("/api/members", json={"email": ws["cat"]["email"].upper(), "role": "approver"})
    async with ws["as"](ws["cat"]) as client:
        (waiting,) = (await client.get("/api/invitations")).json()["invitations"]
        r = await client.post("/api/invitations", json={"id": waiting["id"], "action": "accept"})
        me = (await client.get("/api/me")).json()
        after = (await client.get("/api/invitations")).json()["invitations"]

    assert (waiting["org_name"], waiting["role"], waiting["invited_by_name"]) == ("Acme Finance", "approver", "Ann")
    assert r.status_code == 200 and r.json() == {"ok": True, "status": "accepted", "orgName": "Acme Finance"}
    assert me["org_name"] == "Acme Finance" and me["role"] == "approver" and after == []
    (entry,) = await audit(seed, ws["ann"]["org"], "Joined workspace")
    assert entry.actor_name == "Cat" and entry.entity_id == ws["cat"]["id"]
    assert entry.detail == {"role": "approver", "invitedBy": "Ann"}


async def test_declining_and_what_cannot_be_decided(ws, seed):
    async with ws["as"](ws["ann"]) as client:
        await client.post("/api/members", json={"email": ws["cat"]["email"], "role": "builder"})
        old = (await client.post("/api/members", json={"email": "z@z.zz", "role": "builder"})).json()["invitation"]
    await seed.sql(
        "update invitations set expires_at = now() - interval '1 day' where id = cast(:i as uuid)", i=old["id"]
    )
    async with ws["as"](ws["cat"]) as client:
        (waiting,) = (await client.get("/api/invitations")).json()["invitations"]
        bad_action = await client.post("/api/invitations", json={"id": waiting["id"], "action": "maybe"})
        not_hers = await client.post("/api/invitations", json={"id": old["id"], "action": "accept"})
        unknown = await client.post("/api/invitations", json={"id": str(uuid.uuid4()), "action": "accept"})
        junk = await client.post("/api/invitations", json={"id": "nope", "action": "accept"})
        r = await client.post("/api/invitations", json={"id": waiting["id"], "action": "decline"})
        again = await client.post("/api/invitations", json={"id": waiting["id"], "action": "accept"})
        me = (await client.get("/api/me")).json()
    async with ws["as"](ws["ann"]) as client:
        listed = (await client.get("/api/members")).json()["invitations"]

    assert bad_action.status_code == 400 and bad_action.json()["detail"] == "Choose accept or decline."
    for refused in (not_hers, unknown, junk, again):
        assert refused.status_code == 404 and refused.json()["detail"] == "That invitation is no longer valid."
    assert r.json() == {"ok": True, "status": "declined"}
    assert me["org_name"] == "Cat Co"
    # The expired one still shows to the inviter, marked as expired.
    assert [(i["email"], i["expired"]) for i in listed] == [("z@z.zz", True)]
