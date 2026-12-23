"""Skills on a real database: listing (with the agents holding each), writing,
editing (admins), deleting (password), retiring and restoring, and taking one out as
a file: directly for admins, by request, approval and one download for others."""

import pytest

from tests.conftest import PASSWORD, needs_db

pytestmark = needs_db


@pytest.fixture
async def ws(api, seed):
    """Acme is Ann's (owner); Ada is an admin, Bob a builder there."""
    ann = await seed.person("Ann", owns="Acme Finance")
    ada = await seed.person("Ada")
    bob = await seed.person("Bob")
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

    return {"ann": ann, "ada": ada, "bob": bob, "as": as_}


async def audit(seed, org, action):
    return await seed.sql(
        "select actor_name, entity_id, detail from audit_events where org_id = cast(:o as uuid) and action = :a"
        " order by id",
        o=org,
        a=action,
    )


SKILL = {"label": " Duplicate Invoices — AP ", "description": " When matching invoices. ", "instructions": "1. Check."}


async def test_writing_listing_and_who_holds_a_skill(ws, seed):
    ann = ws["ann"]
    async with ws["as"](ws["bob"]) as client:
        r = await client.post("/api/skills", json=SKILL)
        assert r.status_code == 200, r.text
        skill = r.json()["skill"]
        sid = skill["id"]
        draft_holder = await seed.agent(ann["org"], "Drafty", status="draft", spec={"skills": [sid]})
        live_holder = await seed.agent(ann["org"], "Livey", spec={"skills": [sid]})
        await seed.agent(ann["org"], "Other", spec={"skills": ["not-it"]})
        listed = (await client.get("/api/skills")).json()
        one = (await client.get(f"/api/skills/{sid}")).json()

    assert (skill["name"], skill["label"], skill["description"]) == (
        "duplicate-invoices-ap", "Duplicate Invoices — AP", "When matching invoices."
    )  # fmt: skip
    (row,) = listed["skills"]
    assert (row["used_by"], row["status"], row["author"], row["myRequest"]) == (2, "active", "Bob", None)
    assert (listed["canEdit"], listed["canRestore"], listed["downloadWindowDays"]) == (False, False, 7)
    assert [(a["id"], a["in_draft"], a["in_live"]) for a in one["agents"]] == [
        (draft_holder, True, False),
        (live_holder, True, True),
    ]
    (entry,) = await audit(seed, ann["org"], "Created skill")
    assert entry.detail == {"name": "duplicate-invoices-ap", "label": "Duplicate Invoices — AP"}


async def test_what_cannot_be_written(ws):
    async with ws["as"](ws["bob"]) as client:

        async def post(body):
            r = await client.post("/api/skills", json=body)
            return r.status_code, r.json().get("detail")

        assert await post({"instructions": "x"}) == (400, "Give the skill a name.")
        assert await post({"label": 0, "instructions": "x"}) == (400, "Give the skill a name.")  # String(0 || "")
        assert await post({"label": "X", "instructions": "  "}) == (
            400, "A skill with no instructions has nothing to teach. Write the body."
        )  # fmt: skip
        assert await post({"label": "!!!", "instructions": "x"}) == (
            400,
            "The name needs at least one letter or digit.",
        )
        assert (await post({"label": "Month End", "instructions": "x"}))[0] == 200
        clash = (
            '"Month End" already answers to the name "month-end". Agents call a skill by that name, so pick another.'
        )
        assert await post({"label": "month-end!", "instructions": "y"}) == (409, clash)


async def test_editing_is_for_admins_and_records_what_changed(ws, seed):
    ann = ws["ann"]
    async with ws["as"](ws["bob"]) as client:
        sid = (await client.post("/api/skills", json=SKILL)).json()["skill"]["id"]
        await client.post("/api/skills", json={"label": "Taken", "instructions": "x"})
        builder = await client.patch(f"/api/skills/{sid}", json={"label": "Mine"})
    async with ws["as"](ws["ada"]) as client:
        r = await client.patch(f"/api/skills/{sid}", json={"label": "Invoice Duplicates"})
        same = await client.patch(f"/api/skills/{sid}", json={"instructions": "1. Check.\n2. Flag."})
        clash = await client.patch(f"/api/skills/{sid}", json={"label": "taken"})
        missing = await client.patch("/api/skills/nope", json={"label": "x"})
    assert (
        builder.status_code == 403
        and builder.json()["detail"] == "Only the workspace owner and admins can edit a skill."
    )
    assert r.json()["skill"]["name"] == "invoice-duplicates"
    assert r.json()["skill"]["description"] == "When matching invoices."  # kept
    assert same.json()["skill"]["instructions"] == "1. Check.\n2. Flag."
    assert (
        clash.status_code == 409
        and clash.json()["detail"] == '"Taken" already answers to the name "taken". Pick another.'
    )
    assert missing.status_code == 404
    edits = await audit(seed, ann["org"], "Edited skill")
    assert [e.detail for e in edits] == [
        {"name": "invoice-duplicates", "label": "Invoice Duplicates", "renamedFrom": "duplicate-invoices-ap",
         "instructionsChanged": False, "version": 2},
        {"name": "invoice-duplicates", "label": "Invoice Duplicates", "instructionsChanged": True, "version": 3},
    ]  # fmt: skip


async def test_retiring_restoring_and_deleting(ws, seed):
    ann = ws["ann"]
    async with ws["as"](ws["bob"]) as client:
        sid = (await client.post("/api/skills", json=SKILL)).json()["skill"]["id"]
        await seed.agent(ann["org"], "Drafty", status="draft", spec={"skills": [sid]})
        retired = await client.post(f"/api/skills/{sid}/retire", json={"action": "retire"})
        twice = await client.post(f"/api/skills/{sid}/retire", json={"action": "retire"})
        builder_restore = await client.post(f"/api/skills/{sid}/retire", json={"action": "restore"})
        bad = await client.post(f"/api/skills/{sid}/retire", json={"action": "pause"})
        no_password = await client.request("DELETE", f"/api/skills/{sid}", json={})
        wrong = await client.request("DELETE", f"/api/skills/{sid}", json={"password": "nope"})
    async with ws["as"](ws["ann"]) as client:
        restored = await client.post(f"/api/skills/{sid}/retire", json={"action": "restore"})
        not_retired = await client.post(f"/api/skills/{sid}/retire", json={"action": "restore"})
        gone = await client.request("DELETE", f"/api/skills/{sid}", json={"password": PASSWORD})
        again = await client.request("DELETE", f"/api/skills/{sid}", json={"password": PASSWORD})

    assert retired.json()["skill"]["status"] == "retired" and retired.json()["agentsAffected"] == 1
    assert twice.status_code == 409 and twice.json()["detail"] == "That skill is already retired."
    assert builder_restore.status_code == 403
    assert bad.status_code == 400 and bad.json()["detail"] == "Choose retire or restore."
    assert restored.json()["skill"]["status"] == "active" and restored.json()["skill"]["retired_at"] is None
    assert not_retired.status_code == 409 and not_retired.json()["detail"] == "That skill is not retired."
    assert no_password.status_code == 400 and no_password.json()["detail"] == "Enter your password to confirm."
    assert wrong.status_code == 403 and wrong.json()["detail"] == "That password is not correct."
    assert gone.json() == {"ok": True, "label": "Duplicate Invoices — AP", "agentsAffected": 1}
    assert again.status_code == 404
    assert [e.actor_name for e in await audit(seed, ann["org"], "Failed password confirmation on skill deletion")] == [
        "Bob"
    ]
    assert [e.detail["agentsAffected"] for e in await audit(seed, ann["org"], "Deleted skill")] == [1]


async def test_admins_download_directly(ws):
    async with ws["as"](ws["ada"]) as client:
        sid = (await client.post("/api/skills", json={**SKILL, "description": 'Say "when"'})).json()["skill"]["id"]
        r = await client.get(f"/api/skills/{sid}/download")
        no_request = await client.post(f"/api/skills/{sid}/download-request", json={"reason": "x"})
    async with ws["as"](ws["bob"]) as client:
        builder = await client.get(f"/api/skills/{sid}/download")
    assert r.headers["content-type"] == "text/markdown; charset=utf-8"
    assert r.headers["content-disposition"] == 'attachment; filename="duplicate-invoices-ap.md"'
    assert r.text == (
        '---\nname: duplicate-invoices-ap\nlabel: "Duplicate Invoices — AP"\ndescription: "Say \\"when\\""\n---\n\n'
        "# Duplicate Invoices — AP\n\n1. Check."
    )
    assert no_request.status_code == 400
    assert (
        builder.status_code == 403
        and builder.json()["detail"] == "Only the workspace owner and admins can download a skill."
    )


async def test_requesting_approving_and_one_download_of_what_was_approved(ws, seed):
    ann, bob = ws["ann"], ws["bob"]
    async with ws["as"](bob) as client:
        sid = (await client.post("/api/skills", json=SKILL)).json()["skill"]["id"]
        no_reason = await client.post(f"/api/skills/{sid}/download-request", json={"reason": " "})
        too_long = await client.post(f"/api/skills/{sid}/download-request", json={"reason": "x" * 501})
        made = await client.post(f"/api/skills/{sid}/download-request", json={"reason": "Offline audit"})
        twice = await client.post(f"/api/skills/{sid}/download-request", json={"reason": "again"})
        rid = made.json()["request"]["id"]
        mine = (await client.get("/api/skills")).json()["skills"][0]["myRequest"]
        own_queue = await client.get("/api/skill-downloads")
        early = await client.get(f"/api/skill-downloads/{rid}/file")
    async with ws["as"](ws["ada"]) as client:
        queue = (await client.get("/api/skill-downloads")).json()["requests"]
        bad = await client.post(f"/api/skill-downloads/{rid}", json={"decision": "maybe"})
        ok = await client.post(f"/api/skill-downloads/{rid}", json={"decision": "approved", "note": " Fine "})
        decided_again = await client.post(f"/api/skill-downloads/{rid}", json={"decision": "rejected"})
        # Edited after approval: the requester still gets what was approved.
        await client.patch(f"/api/skills/{sid}", json={"instructions": "CHANGED"})
        decided = (await client.get("/api/skill-downloads?status=decided")).json()["requests"]
    async with ws["as"](bob) as client:
        approved_twice = await client.post(f"/api/skills/{sid}/download-request", json={"reason": "again"})
        file = await client.get(f"/api/skill-downloads/{rid}/file")
        used = await client.get(f"/api/skill-downloads/{rid}/file")

    assert no_reason.status_code == 400 and no_reason.json()["detail"] == "Say why you need the file."
    assert too_long.json()["detail"] == "Keep the reason under 500 characters."
    assert made.json()["request"]["status"] == "pending"
    assert twice.status_code == 409 and twice.json()["detail"] == "You already have a request waiting for this skill."
    assert mine["id"] == rid and mine["status"] == "pending"
    assert own_queue.status_code == 403
    assert early.status_code == 409 and early.json()["detail"] == "This request is still waiting for an admin."
    assert [(q["id"], q["reason"], q["requested_by_name"], q["skill_status"]) for q in queue] == [
        (rid, "Offline audit", "Bob", "active")
    ]
    assert bad.status_code == 400 and bad.json()["detail"] == "Decision must be approved or rejected."
    assert ok.json() == {"ok": True}
    assert decided_again.status_code == 409
    assert decided[0]["status"] == "approved" and decided[0]["decision_note"] == "Fine" and decided[0]["expires_at"]
    assert approved_twice.json()["detail"] == "Your request is already approved — download it from the Skills page."
    assert file.headers["content-disposition"] == 'attachment; filename="duplicate-invoices-ap.md"'
    assert file.headers["cache-control"] == "no-store"
    assert file.text.endswith("1. Check.")
    assert used.status_code == 409
    assert used.json()["detail"] == "This approval has already been used. Request the download again if you need it."
    actions = [
        r.action
        for r in await seed.sql(
            "select action from audit_events where org_id = cast(:o as uuid) and entity = 'skill' order by id",
            o=ann["org"],
        )
    ]
    assert actions == [
        "Created skill", "Requested a skill download", "Approved a skill download", "Edited skill",
        "Downloaded a skill (approved)",
    ]  # fmt: skip


async def test_own_requests_and_lapsed_approvals(ws, seed):
    ann, ada = ws["ann"], ws["ada"]
    async with ws["as"](ws["bob"]) as client:
        sid = (await client.post("/api/skills", json=SKILL)).json()["skill"]["id"]
        rid = (await client.post(f"/api/skills/{sid}/download-request", json={"reason": "r"})).json()["request"]["id"]
    # Ada asks too, then tries to approve her own.
    await seed.sql("update memberships set role = 'builder' where user_id = cast(:u as uuid)", u=ada["id"])
    async with ws["as"](ada) as client:
        own = (await client.post(f"/api/skills/{sid}/download-request", json={"reason": "mine"})).json()["request"][
            "id"
        ]
    await seed.sql("update memberships set role = 'admin' where user_id = cast(:u as uuid)", u=ada["id"])
    async with ws["as"](ada) as client:
        self_decide = await client.post(f"/api/skill-downloads/{own}", json={"decision": "approved"})
        await client.post(f"/api/skill-downloads/{rid}", json={"decision": "approved"})
    await seed.sql(
        "update skill_download_requests set expires_at = now() - interval '1 hour' where id = cast(:i as uuid)", i=rid
    )
    async with ws["as"](ws["bob"]) as client:
        lapsed = await client.get(f"/api/skill-downloads/{rid}/file")
        mine = (await client.get("/api/skills")).json()["skills"][0]["myRequest"]
    assert (
        self_decide.status_code == 403
        and self_decide.json()["detail"] == "Someone else has to decide your own request."
    )
    assert lapsed.status_code == 409
    assert lapsed.json()["detail"] == "This approval expired after 7 days. Request the download again."
    assert mine["status"] == "expired"
    assert ann["org"]
