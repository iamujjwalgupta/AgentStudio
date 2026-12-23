"""The keys of a team's outside agents: sealed when an agent is saved, opened only for the
workspace and address they were entered for, left out of what is shared or exported, and moved
with every other secret when the encryption key changes."""

import asyncio
import io
import json
import zipfile

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.domain.spec import empty_spec
from app.engine.context import Deps
from app.engine.swarm import invoke_worker
from app.evals.runner import spec_hash
from app.export.bundle import generate_export_bundle
from app.repositories import sharing
from app.security import rotate as rotation
from app.security import worker_keys as wk
from app.security.crypto import AUTH_SECRET_KEY, encrypt, keyring
from tests.conftest import PASSWORD, TEST_DATABASE_URL, make_settings, needs_db
from tests.test_encryption_keys import AUTH, K1, K2

KEY = "outside-agent-key-123"
AT = "http://localhost:9000/a2a"


def team(key=KEY, at=AT, **more):
    worker = {"id": "w", "name": "Rates", "type": "external", "endpointUrl": at}
    if key is not None:
        worker["apiKey"] = key
    swarm = {"enabled": True, "strategy": "router", "supervisorRole": "Lead", "workers": [worker]}
    return {**empty_spec(), "name": "Desk", "swarm": swarm, **more}


def key_in(spec):
    return spec["swarm"]["workers"][0].get("apiKey")


def test_a_key_opens_only_for_its_workspace_and_address():
    ring = keyring(AUTH, K1)
    given = team()
    stored = key_in(wk.seal(given, ring, "org-a"))
    assert key_in(given) == KEY and stored.startswith("sealed:v2.k1.") and KEY not in stored
    assert wk.open_key(stored, ring, "org-a", AT) == KEY
    for org, at, r in (("org-b", AT, ring), ("org-a", "https://evil.example/a2a", ring), ("org-a", AT, keyring(AUTH))):
        with pytest.raises(wk.KeyUnreadable):
            wk.open_key(stored, r, org, at)
    with pytest.raises(wk.KeyUnreadable):
        wk.open_key("sealed:made up", ring, "org-a", AT)
    # Agents saved before this keep working.
    assert wk.open_key(KEY, ring, "org-a", AT) == KEY and wk.open_key(None, ring, "org-a", AT) is None


def test_saving_again_stores_the_same_thing():
    ring = keyring(AUTH, K1)
    first = wk.seal(team(), ring, "o")
    assert wk.seal(first, ring, "o", first) == first
    assert wk.seal(team(), ring, "o", first) == first  # the page still holds what was typed
    assert key_in(wk.seal(team("another"), ring, "o", first)) != key_in(first)
    plain = empty_spec()
    assert wk.seal(plain, ring, "o") is plain and wk.without(plain) is plain
    for odd in (None, "x", {"swarm": None}, {"swarm": {"workers": "x"}}, {"swarm": {"workers": [None, {"apiKey": 5}]}}):
        assert "apiKey" not in json.dumps(wk.seal(odd, ring, "o"))


def test_it_is_not_part_of_what_is_exported_or_of_a_recording():
    ring = keyring(AUTH)
    sealed = wk.seal(team(), ring, "o")
    assert spec_hash(sealed) == spec_hash(team()) == spec_hash(team(None))
    for spec in (team(), sealed):
        out = json.dumps(
            generate_export_bundle(
                spec=spec, agent_name="Desk", target="python", runtime="container", version=1, connections=[], skills=[]
            ),
            default=str,
        )
        assert "Rates" in out and KEY not in out and "sealed:" not in out and "apiKey" not in out


async def test_the_outside_agent_is_called_with_the_key_itself(monkeypatch):
    async def not_cancelled(*_a):
        return False

    monkeypatch.setattr("app.engine.orchestrator.cancel_requested", not_cancelled)
    seen = []

    def answer(req: httpx.Request) -> httpx.Response:
        seen.append(req.headers.get("authorization"))
        return httpx.Response(200, json={"deliverable": "ok"})

    settings = make_settings(encryption_keys=K1)
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
        deps = Deps(None, http, settings)  # type: ignore[arg-type]

        async def call(spec, org="o"):
            return await invoke_worker(deps, org, "s", "Lead", "r", spec["swarm"]["workers"][0], "Go", {})

        sealed = wk.seal(team(), settings.secrets, "o")
        assert (await call(sealed))["status"] == "completed"
        assert (await call(team()))["status"] == "completed"
        assert seen == [f"Bearer {KEY}"] * 2
        # Copied into another workspace's agent: not called at all.
        refused = await call(sealed, "other")
        assert refused["status"] == "failed" and "add it again with its key" in refused["error"] and len(seen) == 2


@needs_db
async def test_saved_sealed_and_not_given_to_another_workspace(client_for, seed):
    ann, bob = await seed.person("Ann", owns="A"), await seed.person("Bob", owns="B")
    async with client_for(database_url=TEST_DATABASE_URL, encryption_keys=K1) as client:
        assert (await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})).is_success
        made = await client.post("/api/agents", json={"spec": team()})
        agent = made.json()["agent"]["id"]
        assert made.status_code == 200 and KEY not in made.text

        async def stored():
            return (await seed.sql("select draft_spec from agents where id = cast(:a as uuid)", a=agent))[0][0]

        first = await stored()
        assert key_in(first).startswith("sealed:v2.k1.")
        assert (await client.patch(f"/api/agents/{agent}", json={"spec": first})).is_success
        assert key_in(await stored()) == key_in(first)
        r = await client.post(f"/api/agents/{agent}/swarm", json={"swarm": team("changed")["swarm"]})
        assert r.is_success and "changed" not in json.dumps(await stored())
        assert "sealed:" in (await client.get(f"/api/agents/{agent}/swarm")).text

        r = await client.post("/api/shares", json={"agentId": agent, "email": bob["email"]})
        assert r.status_code == 200, r.text
        share = r.json()["id"]
        [(offered,)] = await seed.sql("select spec from agent_shares where id = cast(:s as uuid)", s=share)
        assert key_in(offered) is None and offered["swarm"]["workers"][0]["name"] == "Rates"
        # An offer made before this still carries its key: it is left out when accepted.
        await seed.sql(
            "update agent_shares set spec = cast(:s as jsonb) where id = cast(:i as uuid) returning id",
            s=json.dumps(team()),
            i=share,
        )
    maker = async_sessionmaker(seed.engine, expire_on_commit=False)
    async with maker() as s:
        got = await sharing.decide(
            s, share_id=share, action="accept", user_id=bob["id"], user_name="Bob", user_email=bob["email"],
            org_id=bob["org"],
        )  # fmt: skip
        await s.commit()
    [(copy,)] = await seed.sql("select draft_spec from agents where id = cast(:a as uuid)", a=got["agentId"])
    assert key_in(copy) is None and copy["swarm"]["workers"][0]["endpointUrl"] == AT


@needs_db
async def test_rotation_moves_them_too(seed):
    org = (await seed.person("Ann", owns="Acme"))["org"]
    plain, old, lost = await seed.agent(org, "Plain"), await seed.agent(org, "Old"), await seed.agent(org, "Lost")
    specs = {
        plain: team(),
        old: wk.seal(team(), keyring(AUTH), org),
        lost: team("sealed:v2.gone.AAAA.AAAA.AAAA"),
    }
    for a, spec in specs.items():
        await seed.sql(
            "update agents set draft_spec = cast(:s as jsonb) where id = cast(:a as uuid) returning id",
            a=a,
            s=json.dumps(spec),
        )
    await seed.sql(
        "insert into agent_versions (agent_id, version, spec) values (cast(:a as uuid), 7, cast(:s as jsonb))"
        " returning id",
        a=plain,
        s=json.dumps(team()),
    )
    for status in ("running", "completed"):
        await seed.sql(
            "insert into runs (org_id, agent_id, status, input, spec) values (cast(:o as uuid), cast(:a as uuid), :t,"
            " 'x', cast(:s as jsonb)) returning id",
            o=org,
            a=plain,
            t=status,
            s=json.dumps(team()),
        )
    maker = async_sessionmaker(seed.engine, expire_on_commit=False)
    ring = keyring(AUTH, f"{K2},{K1}")
    looked = await rotation.rotate(maker, ring, apply=False, org_id=org)
    assert looked.by_key == {wk.PLAIN: 4, AUTH_SECRET_KEY: 1, "gone": 1} and looked.outstanding == 6
    assert not any("NOT IN" in line for line in looked.lines(ring) if wk.PLAIN in line)

    # auth-secret is always readable; "gone" is reported and left as it was.
    done = await rotation.rotate(maker, ring, apply=True, org_id=org, batch=1)
    assert (done.changed, done.failed_agents, done.done) == (5, [f"agent {lost}"], False)
    rows = dict(await seed.sql("select id::text, draft_spec from agents where org_id = cast(:o as uuid)", o=org))
    for a in (plain, old):
        assert key_in(rows[a]).startswith("sealed:v2.k2.")
        assert wk.open_key(key_in(rows[a]), keyring("x", K2), org, AT) == KEY
    assert rows[lost] == specs[lost]
    [(version,)] = await seed.sql(
        "select spec from agent_versions where agent_id = cast(:a as uuid) and version = 7", a=plain
    )
    assert key_in(version).startswith("sealed:v2.k2.") and {**version, "swarm": 0} == {**team(), "swarm": 0}
    assert (await rotation.rotate(maker, ring, apply=True, org_id=org)).changed == 0
    await seed.sql("delete from runs where org_id = cast(:o as uuid) returning id", o=org)


async def _legacy(seed, org, name="Desk", at=AT):
    """A published agent as it was stored before keys were sealed."""
    agent = await seed.agent(org, name, spec=team(at=at, steps=["Check."]))
    await seed.sql(
        "update agent_versions set spec = cast(:s as jsonb) where agent_id = cast(:a as uuid) returning id",
        a=agent,
        s=json.dumps(team(at=at, steps=["Check."])),
    )
    await seed.sql(
        "update agents set status = 'published', published_ver ="
        " (select max(version) from agent_versions where agent_id = agents.id)"
        " where id = cast(:a as uuid) returning id",
        a=agent,
    )
    return agent


@needs_db
async def test_an_agent_saved_before_this_still_works_and_shows_its_key_to_nobody(client_for, seed, monkeypatch):
    ann, bob = await seed.person("Ann", owns="A"), await seed.person("Bob", owns="B")
    await seed.sql(
        "insert into connections (org_id, name, kind, config, secret_enc) values (cast(:o as uuid), 'Gemini',"
        " 'gemini', '{}', :s) returning id",
        o=ann["org"],
        s=encrypt("gk", keyring(make_settings().auth_secret.get_secret_value(), K1)),
    )
    agent = await _legacy(seed, ann["org"])
    asked: list[str | None] = []

    def outside(req: httpx.Request) -> httpx.Response:
        if "localhost" in str(req.url):
            asked.append(req.headers.get("authorization"))
            return httpx.Response(200, json={"deliverable": "USD/INR 83.2"})
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "All clean."}]}}]})

    async with client_for(database_url=TEST_DATABASE_URL, encryption_keys=K1, outside=outside) as client:

        async def sign_in(who):
            client.cookies.clear()
            assert (await client.post("/api/auth/login", json={"email": who["email"], "password": PASSWORD})).is_success

        await sign_in(ann)
        for path in ("", "/page", "/swarm", "/run-form", "/chat", "/summary", "/diff?from=1&to=draft", "/evals"):
            r = await client.get(f"/api/agents/{agent}{path}")
            assert r.status_code == 200, (path, r.text)
            assert KEY not in r.text, path
        page = (await client.get(f"/api/agents/{agent}/page")).json()
        assert key_in(page["initialSpec"]) == key_in(page["publishedSpec"])  # not a change to publish
        r = await client.get(f"/api/agents/{agent}/export", params={"format": "zip"})
        assert r.status_code == 200
        files = r.content if r.content[:2] != b"PK" else b"".join(
            zipfile.ZipFile(io.BytesIO(r.content)).read(n) for n in zipfile.ZipFile(io.BytesIO(r.content)).namelist()
        )  # fmt: skip
        assert b"Rates" in files and KEY.encode() not in files and b"sealed:" not in files

        # Run as it is stored: the outside agent gets its key, and the run does not keep it in plain text.
        spec = team(steps=["Check."])
        spec["swarm"]["strategy"] = "parallel"
        for table, column, by in (("agents", "draft_spec", "id"), ("agent_versions", "spec", "agent_id")):
            await seed.sql(
                f"update {table} set {column} = cast(:s as jsonb) where {by} = cast(:a as uuid) returning id",
                a=agent,
                s=json.dumps(spec),
            )

        async def run(agent_id):
            r = await client.post("/api/runs", json={"agentId": agent_id, "input": "Check."})
            assert r.is_success, r.text
            for _ in range(300):
                got = await client.get(f"/api/runs/{r.json()['runId']}")
                if got.json()["run"]["status"] != "running":
                    return got
                await asyncio.sleep(0.05)
            raise AssertionError("the run did not end")

        done = await run(agent)
        assert done.json()["run"]["status"] == "completed", done.text
        assert asked == [f"Bearer {KEY}"] and KEY not in done.text
        kept = await seed.sql("select spec::text from runs where org_id = cast(:o as uuid)", o=ann["org"])
        assert kept and all(KEY not in k[0] and "sealed:v2.k1." in k[0] for k in kept)

        # Publishing it again seals the new version.
        await seed.sql(
            """update agents set draft_spec = jsonb_set(draft_spec, '{tools}', '[{"id": "write_file"}]')
                where id = cast(:a as uuid) returning id""",
            a=agent,
        )
        r = await client.post(f"/api/agents/{agent}/publish", json={})
        assert r.status_code == 200 and KEY not in r.text, r.text
        [(latest,)] = await seed.sql(
            "select spec from agent_versions where agent_id = cast(:a as uuid) order by version desc limit 1", a=agent
        )
        sealed = key_in(latest)
        assert sealed.startswith("sealed:v2.k1.")

        # An offer from before keys were left out: the other workspace is not shown it.
        await seed.share(ann["org"], bob["id"], bob["org"])
        await seed.sql(
            "update agent_shares set spec = cast(:s as jsonb) where from_org_id = cast(:o as uuid) returning id",
            s=json.dumps(team()),
            o=ann["org"],
        )
        await sign_in(bob)
        shown = await client.get("/api/shares")
        assert "Rates" in shown.text and KEY not in shown.text and "apiKey" not in shown.text
        assert (await client.get(f"/api/agents/{agent}/page")).status_code == 404

        # The sealed text itself, pasted into another workspace's agent: that agent is never called.
        asked.clear()
        await seed.sql(
            "insert into connections (org_id, name, kind, config, secret_enc) values (cast(:o as uuid), 'Gemini',"
            " 'gemini', '{}', :s) returning id",
            o=bob["org"],
            s=encrypt("gk", keyring(make_settings().auth_secret.get_secret_value(), K1)),
        )
        stolen = team(sealed, steps=["Check."])
        stolen["swarm"]["strategy"] = "parallel"
        r = await client.post("/api/agents", json={"spec": stolen})
        done = await run(r.json()["agent"]["id"])
        assert asked == [] and "add it again with its key" in done.text


@needs_db
async def test_plain_keys_are_removed_from_finished_work_and_given_away_ones_named(seed):
    ann, bob = await seed.person("Ann", owns="A"), await seed.person("Bob", owns="B")
    org = ann["org"]
    agent = await seed.agent(org, "Desk")
    run = await seed.run(org, agent)
    await seed.sql(
        "update runs set spec = cast(:s as jsonb) where id = cast(:r as uuid) returning id", r=run, s=json.dumps(team())
    )
    await seed.share(org, bob["id"], bob["org"])
    await seed.sql(
        "update agent_shares set spec = cast(:s as jsonb) where from_org_id = cast(:o as uuid) returning id",
        s=json.dumps(team()),
        o=org,
    )
    variants = [{"key": "a", "label": "Draft", "spec": team()}, {"key": "b", "label": "v1", "spec": team(None)}]
    [(batch,)] = await seed.sql(
        "insert into eval_batches (org_id, agent_id, mode, status, variants, max_usd) values (cast(:o as uuid),"
        " cast(:a as uuid), 'live', 'passed', cast(:v as jsonb), 1) returning id::text",
        o=org,
        a=agent,
        v=json.dumps(variants),
    )
    maker, ring = async_sessionmaker(seed.engine, expire_on_commit=False), keyring(AUTH, K2)

    looked = await rotation.rotate(maker, ring, apply=False, org_id=org)
    assert looked.by_key == {wk.PLAIN: 3} and not looked.done
    assert any("REPLACE THIS KEY" in x and AT in x for x in looked.lines(ring))
    assert not any(KEY in x for x in looked.lines(ring))
    done = await rotation.rotate(maker, ring, apply=True, org_id=org, batch=1)
    assert done.changed == 3 and done.done and len(done.given_away) == 1

    [(kept,)] = await seed.sql("select spec from runs where id = cast(:r as uuid)", r=run)
    [(offered,)] = await seed.sql("select spec from agent_shares where from_org_id = cast(:o as uuid)", o=org)
    [(tried,)] = await seed.sql("select variants from eval_batches where id = cast(:b as uuid)", b=batch)
    # Only the key is gone.
    assert kept == offered == team(None) and tried == [{**variants[0], "spec": team(None)}, variants[1]]
    again = await rotation.rotate(maker, ring, apply=True, org_id=org)
    assert again.changed == 0 and again.done and not again.by_key


@pytest.mark.parametrize(
    ("address", "shown"),
    [
        ("https://user:pw@example.com/a2a", "https://example.com/a2a"),
        ("https://example.com/a2a?code=abc&version=2", "https://example.com/a2a?version=2"),
        ("https://example.com/a2a?api_key=abc", "https://example.com/a2a"),
        ("https://example.com/a2a?author=ann", "https://example.com/a2a?author=ann"),
        # Exactly as it was, down to how it is written.
        ("https://example.com/a2a?version=2&q=a%20b&", "https://example.com/a2a?version=2&q=a%20b&"),
        (AT, AT),
        (None, None),
        ("http://[bad", "http://[bad"),
    ],
)
def test_a_key_in_an_address_leaves_with_nothing(address, shown):
    assert wk.public_address(address) == shown
    left = wk.without(team(None, at=address))
    assert left["swarm"]["workers"][0]["endpointUrl"] == shown


def test_a_key_in_an_address_cannot_be_added_but_an_agent_that_has_one_can_be_saved():
    secret = team(None, at="https://user:pw@example.com/a2a")
    assert "Access token" in wk.address_problem(secret) and "pw" not in wk.address_problem(secret)
    assert wk.address_problem(secret, secret) == wk.address_problem(team()) == wk.address_problem({}) == ""


@needs_db
@pytest.mark.parametrize(
    ("strategy", "at", "signs_in_with"),
    [
        ("parallel", "http://localhost:9000/a2a?code=c0de99", f"Bearer {KEY}"),
        ("sequential", "http://localhost:9000/a2a?code=c0de99", f"Bearer {KEY}"),
        ("parallel", "http://user:hunter2@localhost:9000/a2a", "Basic dXNlcjpodW50ZXIy"),
    ],
)
async def test_an_outside_agent_that_repeats_its_key_does_not_put_it_in_the_run(
    client_for, seed, strategy, at, signs_in_with
):
    ann = await seed.person("Ann", owns="A")
    spec = {**team(at=at), "steps": ["Check."]}
    spec["swarm"]["strategy"] = strategy
    agent = await seed.agent(ann["org"], "Desk", spec=spec)
    await seed.sql(
        "insert into connections (org_id, name, kind, config, secret_enc) values (cast(:o as uuid), 'Gemini', 'gemini',"
        " '{}', :s) returning id",
        o=ann["org"],
        s=encrypt("model-key", keyring(AUTH, K1)),
    )
    called = []

    def outside(req):
        if req.url.host != "localhost":
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "Done."}]}}]})
        called.append(req)
        return httpx.Response(401, text=f"No: {req.headers['authorization']} at {req.url} {req.url.password}")

    async with client_for(database_url=TEST_DATABASE_URL, encryption_keys=K1, outside=outside) as client:
        await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})
        run = (await client.post("/api/runs", json={"agentId": agent, "input": "Go."})).json()["runId"]
        for _ in range(200):
            got = await client.get(f"/api/runs/{run}")
            if got.json()["run"]["status"] != "running":
                break
            await asyncio.sleep(0.05)
    assert called and called[0].headers["authorization"] == signs_in_with  # as it always did
    kept = got.text + str(await seed.sql("select output, error from runs where id = cast(:r as uuid)", r=run))
    kept += str(await seed.sql("select * from run_steps where run_id = cast(:r as uuid)", r=run))
    assert "HTTP 401" in kept
    for secret in (KEY, "hunter2", "c0de99", "dXNlcjpodW50ZXIy"):
        assert secret not in kept, kept[max(0, kept.find(secret) - 150) :][:300]


def test_an_address_shown_without_its_key_gets_it_back_until_a_new_key_is_given():
    ring, at = keyring(AUTH, K1), "https://user:hunter2@example.com/a2a"
    kept = wk.seal(team(at=at), ring, "o")
    seen = wk.shown(kept)
    assert "hunter2" not in json.dumps(seen) and key_in(seen).startswith("sealed:")
    assert wk.address_problem(seen, kept) == ""
    assert wk.seal(seen, ring, "o", kept) == kept  # saved as it was shown: nothing changes
    seen["swarm"]["workers"][0]["apiKey"] = "a new key"
    moved = wk.seal(seen, ring, "o", kept)
    assert moved["swarm"]["workers"][0]["endpointUrl"] == "https://example.com/a2a"
    assert wk.open_key(key_in(moved), ring, "o", "https://example.com/a2a") == "a new key"
    # Another outside agent at the same address does not get it.
    other = team(None, at="https://example.com/a2a")
    other["swarm"]["workers"][0] |= {"id": "other", "name": "Other"}
    assert "hunter2" not in json.dumps(wk.seal(other, ring, "o", kept))


def test_a_definition_kept_as_text_is_protected_as_well():
    ring = keyring(AUTH, K1)
    kept = json.dumps(team())
    sealed = wk.seal(kept, ring, "o")
    assert isinstance(sealed, str) and KEY not in sealed and key_in(json.loads(sealed)).startswith("sealed:")
    assert KEY not in wk.without(kept) and wk.in_the_open(kept) == [("Rates", AT)] and wk.in_the_open(sealed) == []
    assert wk.seal("not json", ring, "o") == "not json" and wk.without('"x"') == '"x"'


@needs_db
async def test_the_api_refuses_a_key_in_an_address_and_rotation_finds_older_ones(client_for, seed):
    ann = await seed.person("Ann", owns="A")
    secret = team(None, at="https://user:hunter2@example.com/a2a")
    as_text = await seed.agent(ann["org"], "Kept as text")
    await seed.sql(
        "update agents set draft_spec = to_jsonb(cast(:s as text)) where id = cast(:a as uuid) returning id",
        s=json.dumps(team()),
        a=as_text,
    )
    async with client_for(database_url=TEST_DATABASE_URL, encryption_keys=K1) as client:
        assert (await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})).is_success
        assert KEY not in (await client.get(f"/api/agents/{as_text}")).text
        agent = (await client.post("/api/agents", json={"spec": team()})).json()["agent"]["id"]
        for method, path, body in (
            ("POST", "/api/agents", {"spec": secret}),
            ("PATCH", f"/api/agents/{agent}", {"spec": secret}),
            ("POST", f"/api/agents/{agent}/swarm", {"swarm": secret["swarm"]}),
        ):
            r = await client.request(method, path, json=body)
            assert r.status_code == 400 and "Access token" in r.json()["error"], path
        # One that already has it is still saved, and shown without it where it is not edited.
        await seed.sql(
            "update agents set draft_spec = cast(:s as jsonb) where id = cast(:a as uuid) returning id",
            s=json.dumps(secret),
            a=agent,
        )
        assert (await client.patch(f"/api/agents/{agent}", json={"spec": secret})).status_code == 200
        assert "hunter2" not in (await client.get(f"/api/agents/{agent}/run-form")).text
        assert b"hunter2" not in (await client.get(f"/api/agents/{agent}/export")).content
    maker, ring = async_sessionmaker(seed.engine, expire_on_commit=False), keyring(AUTH, K1)
    report = await rotation.rotate(maker, ring, apply=True, org_id=ann["org"])
    assert report.changed == 1 and report.in_address == [f'"Rates" in agent {agent}']
    assert any("MOVE THIS KEY" in x for x in report.lines(ring)) and "hunter2" not in "".join(report.lines(ring))
    [(kept,)] = await seed.sql("select draft_spec from agents where id = cast(:a as uuid)", a=as_text)
    assert isinstance(kept, str) and wk.open_key(key_in(json.loads(kept)), ring, ann["org"], AT) == KEY
