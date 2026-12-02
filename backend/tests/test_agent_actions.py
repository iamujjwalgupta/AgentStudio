"""Export, share and delete on a real database: the rules, messages and records of the
Next.js routes (api/agents/[id]/export, api/shares, DELETE api/agents/[id])."""

import io
import json
import zipfile
from pathlib import Path

import pytest

from app.security.crypto import decrypt, encrypt
from tests.conftest import PASSWORD, make_settings

SPEC = {
    "name": "Invoice matcher",
    "domain": "Automobile · P2P",
    "purpose": "Match invoices.",
    "steps": ["Read", "Match"],
    "sources": [],
    "inputs": [{"label": "Bank file"}],
    "tools": [{"id": "sql_query", "gate": "auto"}, {"id": "post_message", "gate": "approval"}],
    "output": {"format": "markdown"},
    "guardrails": {"maxSteps": 10},
}


@pytest.fixture
async def ws(api, seed):
    """Ann owns Acme; Bob is a builder there; Cat has her own workspace elsewhere."""
    ann = await seed.person("Ann", owns="Acme Finance")
    bob = await seed.person("Bob")
    cat = await seed.person("Cat", owns="Cat Co")
    await seed.join(bob["id"], ann["org"], "builder")
    await seed.sql(
        "update users set active_org_id = cast(:o as uuid) where id = cast(:u as uuid)", o=ann["org"], u=bob["id"]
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

    return {"ann": ann, "bob": bob, "cat": cat, "as": as_}


async def audit(seed, org, action):
    return await seed.sql(
        "select actor_name, entity_id, detail from audit_events where org_id = cast(:o as uuid) and action = :a",
        o=org,
        a=action,
    )


# ---- crypto ---------------------------------------------------------------------------


def test_reads_secrets_sealed_by_nextjs():
    fx = json.loads((Path(__file__).parent / "fixtures" / "node_crypto.json").read_text(encoding="utf-8"))
    for s in fx["sealed"]:
        assert decrypt(s["blob"], fx["secret"]) == s["plain"]
    assert decrypt(fx["sealed"][1]["blob"], "another-secret") == ""
    assert decrypt("not.a-blob", fx["secret"]) == "" and decrypt("", fx["secret"]) == ""
    assert decrypt(encrypt("round trip ✓", "k"), "k") == "round trip ✓"


# ---- export ---------------------------------------------------------------------------


async def test_export_preview_is_the_published_version(ws, seed):
    org = ws["ann"]["org"]
    agent = await seed.agent(org, "Invoice matcher", spec=SPEC)
    # A newer draft that is not published must not leak into the package.
    await seed.sql(
        "update agents set draft_spec = cast(:s as jsonb) where id = cast(:a as uuid)",
        s=json.dumps({**SPEC, "purpose": "UNPUBLISHED DRAFT"}),
        a=agent,
    )
    async with ws["as"](ws["ann"]) as client:
        r = await client.get(f"/api/agents/{agent}/export?format=json")
        bogus = await client.get(f"/api/agents/{agent}/export?format=json&target=mars&runtime=quantum")
    assert r.status_code == 200
    b = r.json()["bundle"]
    assert (b["target"], b["runtime"], b["version"], b["slug"]) == ("gcp", "container", 1, "invoice-matcher")
    paths = [f["path"] for f in b["files"]]
    assert paths[:3] == ["README.md", "runner.mjs", "server.mjs"] and ".gcloudignore" in paths
    assert all("UNPUBLISHED DRAFT" not in f["content"] for f in b["files"])
    assert [(a["id"], a["gate"], a["works"]) for a in b["actions"]] == [
        ("sql_query", "auto", True),
        ("post_message", "approval", True),
    ]
    assert bogus.json()["bundle"]["target"] == "gcp"  # unknown choices fall back, as in Next.js
    # A preview is not a download: nothing recorded.
    assert await audit(seed, org, "Exported agent") == []


async def test_export_download_is_a_zip_and_is_recorded(ws, seed):
    org = ws["ann"]["org"]
    agent = await seed.agent(org, "Invoice matcher", spec=SPEC)
    async with ws["as"](ws["ann"]) as client:
        r = await client.get(f"/api/agents/{agent}/export?target=aws&runtime=serverless")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert r.headers["content-disposition"] == 'attachment; filename="invoice-matcher-aws.zip"'
    assert r.headers["cache-control"] == "no-store"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert "invoice-matcher-aws/template.yaml" in z.namelist()
    assert (z.getinfo("invoice-matcher-aws/deploy.sh").external_attr >> 16) & 0o777 == 0o755
    rows = await audit(seed, org, "Exported agent")
    assert rows[0][0] == "Ann" and rows[0][2] == {
        "name": "Invoice matcher",
        "version": 1,
        "target": "aws",
        "runtime": "serverless",
        "skillsWithheld": False,
    }


async def test_only_admins_export_skill_instructions(ws, seed):
    org = ws["ann"]["org"]
    skill = await seed.skill(org, "Matching rules")
    await seed.sql("update skills set instructions = 'SECRET METHOD' where id = cast(:s as uuid)", s=skill)
    agent = await seed.agent(org, "Invoice matcher", spec={**SPEC, "skills": [skill]})
    async with ws["as"](ws["bob"]) as client:
        as_builder = (await client.get(f"/api/agents/{agent}/export?format=json")).json()["bundle"]
    async with ws["as"](ws["ann"]) as client:
        as_admin = (await client.get(f"/api/agents/{agent}/export?format=json")).json()["bundle"]

    def skill_file(b):
        return next(f["content"] for f in b["files"] if f["path"] == "skills/matching-rules.md")

    assert "SECRET METHOD" in skill_file(as_admin) and as_admin["skills"] == [
        {"label": "Matching rules", "included": True}
    ]
    assert "SECRET METHOD" not in json.dumps(as_builder)
    assert "Instructions withheld from this export" in skill_file(as_builder)
    assert as_builder["skills"] == [{"label": "Matching rules", "included": False}]


async def test_export_refusals(ws, seed):
    theirs = await seed.agent(ws["cat"]["org"], "Not yours", spec=SPEC)
    broken = await seed.agent(ws["ann"]["org"], "Broken", status="draft", spec={"name": "Broken"})
    async with ws["as"](ws["ann"]) as client:
        r = await client.get(f"/api/agents/{theirs}/export?format=json")
        assert r.status_code == 404 and r.json() == {"detail": "Agent not found"}
        r = await client.get(f"/api/agents/{broken}/export?format=json")
        assert r.status_code == 400
        assert r.json() == {"detail": "This agent's definition is incomplete, so it cannot be exported."}


# ---- delete ---------------------------------------------------------------------------


async def test_admin_deletes_a_published_agent_with_its_runs(ws, seed):
    org = ws["ann"]["org"]
    agent = await seed.agent(org, "Invoice matcher", spec=SPEC)
    await seed.run(org, agent)
    await seed.run(org, agent)
    async with ws["as"](ws["ann"]) as client:
        r = await client.request("DELETE", f"/api/agents/{agent}", json={"password": PASSWORD})
    assert r.status_code == 200 and r.json() == {"ok": True, "name": "Invoice matcher"}
    left = await seed.sql(
        "select (select count(*) from agents where id = cast(:a as uuid)),"
        " (select count(*) from runs where agent_id = cast(:a as uuid)),"
        " (select count(*) from agent_versions where agent_id = cast(:a as uuid))",
        a=agent,
    )
    assert tuple(left[0]) == (0, 0, 0)
    rows = await audit(seed, org, "Deleted agent")
    assert rows[0][1] == agent and rows[0][2] == {"name": "Invoice matcher", "runsRemoved": 2, "wasPublished": True}


async def test_who_may_delete(ws, seed):
    org = ws["ann"]["org"]
    published = await seed.agent(org, "Live one", spec=SPEC, owner_id=ws["bob"]["id"])
    others_draft = await seed.agent(org, "Ann's draft", status="draft", spec=SPEC, owner_id=ws["ann"]["id"])
    own_draft = await seed.agent(org, "Bob's draft", status="draft", spec=SPEC, owner_id=ws["bob"]["id"])
    async with ws["as"](ws["bob"]) as client:
        r = await client.request("DELETE", f"/api/agents/{published}", json={"password": PASSWORD})
        assert r.status_code == 403
        assert r.json()["detail"] == "Only an admin can delete an agent that has been published. Retire it instead."
        r = await client.request("DELETE", f"/api/agents/{others_draft}", json={"password": PASSWORD})
        assert r.status_code == 403
        assert r.json()["detail"] == "Only the person who created this draft, or an admin, can delete it."
        # Their own work in progress, they may.
        r = await client.request("DELETE", f"/api/agents/{own_draft}", json={"password": PASSWORD})
        assert r.status_code == 200
    remaining = await seed.sql("select name from agents where org_id = cast(:o as uuid) order by name", o=org)
    assert [x[0] for x in remaining] == ["Ann's draft", "Live one"]


async def test_delete_needs_the_right_password(ws, seed):
    org = ws["ann"]["org"]
    agent = await seed.agent(org, "Invoice matcher", spec=SPEC)
    async with ws["as"](ws["ann"]) as client:
        r = await client.request("DELETE", f"/api/agents/{agent}", json={})
        assert r.status_code == 400 and r.json() == {"detail": "Enter your password to confirm."}
        r = await client.request("DELETE", f"/api/agents/{agent}", json={"password": "wrong-password"})
        assert r.status_code == 403 and r.json() == {"detail": "That password is not correct."}
        r = await client.request("DELETE", "/api/agents/not-a-uuid", json={"password": PASSWORD})
        assert r.status_code == 404
    assert (await seed.sql("select count(*) from agents where id = cast(:a as uuid)", a=agent))[0][0] == 1
    failed = await audit(seed, org, "Failed password confirmation on agent deletion")
    assert len(failed) == 1 and failed[0][1] == agent


# ---- share ----------------------------------------------------------------------------


async def test_share_offers_the_published_version_and_records_both_sides(ws, seed):
    org, cat = ws["ann"]["org"], ws["cat"]
    agent = await seed.agent(org, "Invoice matcher", spec=SPEC)
    await seed.sql(
        "update agents set draft_spec = cast(:s as jsonb) where id = cast(:a as uuid)",
        s=json.dumps({**SPEC, "purpose": "draft only"}),
        a=agent,
    )
    async with ws["as"](ws["ann"]) as client:
        r = await client.post(
            "/api/shares", json={"agentId": agent, "email": f"  {cat['email'].upper()} ", "note": "x" * 600}
        )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["to"] == {"name": "Cat", "org": "Cat Co"}
    share = await seed.sql(
        "select agent_name, spec, source_version, from_user_name, from_org_name, to_org_id::text, note, status"
        " from agent_shares where id = cast(:i as uuid)",
        i=body["id"],
    )
    name, spec, version, from_user, from_org, to_org, note, status = share[0]
    assert (name, version, from_user, from_org, to_org, status) == (
        "Invoice matcher", 1, "Ann", "Acme Finance", cat["org"], "pending"
    )  # fmt: skip
    assert spec["purpose"] == "Match invoices." and len(note) == 500
    sent = await audit(seed, org, "Shared agent")
    assert sent[0][2] == {"agent": "Invoice matcher", "to": cat["email"], "toWorkspace": "Cat Co", "version": 1}
    got = await audit(seed, cat["org"], "Received a shared agent")
    assert got[0][0] == "Ann" and got[0][2]["fromWorkspace"] == "Acme Finance"
    # Cat's workspace has no email connection: the attempt is recorded as skipped.
    log = await seed.sql(
        "select event, channel, status, detail, subject, entity_id from notifications where org_id = cast(:o as uuid)",
        o=cat["org"],
    )
    assert [tuple(x) for x in log] == [
        ("share_received", "email", "skipped", "No email connection in this workspace.", "Ann shared an agent with you",
         body["id"]),
    ]  # fmt: skip


async def test_a_mail_server_that_fails_does_not_fail_the_share(ws, seed, api):
    cat = ws["cat"]
    # Sealed with the same AUTH_SECRET the test app runs with.
    secret = make_settings().auth_secret.get_secret_value()
    await seed.sql(
        "insert into connections (org_id, name, kind, config, secret_enc)"
        " values (cast(:o as uuid), 'Mail', 'smtp', cast(:c as jsonb), :s)",
        o=cat["org"],
        c=json.dumps({"host": "127.0.0.1", "port": 1, "user": "mailer"}),
        s=encrypt("pw", secret),
    )
    await seed.sql("update orgs set notify = cast(:n as jsonb) where id = cast(:o as uuid)",
                   n=json.dumps({"share_received": ["email", "slack"]}), o=cat["org"])  # fmt: skip
    agent = await seed.agent(ws["ann"]["org"], "Invoice matcher", spec=SPEC)
    async with ws["as"](ws["ann"]) as client:
        r = await client.post("/api/shares", json={"agentId": agent, "email": cat["email"]})
    assert r.status_code == 200
    log = await seed.sql(
        "select channel, status, recipient from notifications where org_id = cast(:o as uuid) order by channel",
        o=cat["org"],
    )
    assert [(c, s) for c, s, _ in log] == [("email", "failed"), ("slack", "skipped")]
    assert log[0][2] == cat["email"]


async def test_share_refusals(ws, seed):
    org = ws["ann"]["org"]
    agent = await seed.agent(org, "Invoice matcher", spec=SPEC)
    theirs = await seed.agent(ws["cat"]["org"], "Not yours", spec=SPEC)
    async with ws["as"](ws["ann"]) as client:

        async def share(**body):
            r = await client.post("/api/shares", json=body)
            return r.status_code, r.json().get("detail")

        missing = "Choose an agent and enter the person's email address."
        assert await share(agentId=agent, email="  ") == (400, missing)
        assert await share(email=ws["cat"]["email"]) == (400, missing)
        assert await share(agentId=theirs, email=ws["cat"]["email"]) == (404, "Not found")
        assert await share(agentId=agent, email="nobody@example.test") == (
            404, "No one with that email address has an account. They need to sign up first."
        )  # fmt: skip
        assert await share(agentId=agent, email=ws["ann"]["email"]) == (400, "That is your own account.")
        assert await share(agentId=agent, email=ws["bob"]["email"]) == (
            400, "Bob is already in this workspace and can see this agent."
        )  # fmt: skip
        assert (await share(agentId=agent, email=ws["cat"]["email"]))[0] == 200
        assert await share(agentId=agent, email=ws["cat"]["email"]) == (
            409, "Cat already has this agent waiting to be accepted."
        )  # fmt: skip
    assert (await seed.sql("select count(*) from agent_shares where agent_id = cast(:a as uuid)", a=agent))[0][0] == 1
