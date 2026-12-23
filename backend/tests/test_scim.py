"""A workspace's directory adds and removes its people (SCIM 2.0), as Microsoft Entra ID and Okta
send it. Whoever it switches off loses the workspace at once, and nothing it says reaches another
workspace or takes over an account that is not its own."""

import json
import uuid

import httpx
import pytest

from tests.conftest import PASSWORD, needs_db
from tests.test_credentials_everywhere import with_server

pytestmark = needs_db
USER = "urn:ietf:params:scim:schemas:core:2.0:User"
PATCH = "urn:ietf:params:scim:api:messages:2.0:PatchOp"


def person(name: str, **more) -> dict:
    email = f"{uuid.uuid4().hex[:8]}-{name.lower()}@acme.test"
    return {
        "schemas": [USER, "urn:ietf:params:scim:schemas:extension:enterprise:2.0:User"],
        "userName": email,
        "externalId": uuid.uuid4().hex,
        "name": {"givenName": name, "familyName": "Field", "formatted": f"{name} Field"},
        "emails": [{"primary": True, "type": "work", "value": email}],
        "active": True,
        "title": "Analyst",
        "urn:ietf:params:scim:schemas:extension:enterprise:2.0:User": {"department": "Finance"},
        **more,
    }


def change(*operations: dict) -> dict:
    return {"schemas": [PATCH], "Operations": list(operations)}


class Directory:
    def __init__(self, client: httpx.AsyncClient, token: str) -> None:
        self.client, self.headers = client, {"authorization": f"Bearer {token}"}

    async def __call__(self, method: str, path: str, expect: int = 200, body=None, **params):
        self.client.cookies.clear()
        r = await self.client.request(
            method, f"/api/scim/v2{path}", headers={**self.headers, "content-type": "application/scim+json"},
            content=json.dumps(body) if body is not None else None, params=params,
        )  # fmt: skip
        assert r.status_code == expect, (method, path, r.status_code, r.text)
        if expect == 204:
            return None
        assert r.headers["content-type"].startswith("application/scim+json")
        return r.json()


async def login(client, who) -> None:
    client.cookies.clear()
    r = await client.post("/api/auth/login", json={"email": who["email"], "password": PASSWORD})
    assert r.status_code == 200, r.text


async def directory_of(client, owner) -> Directory:
    await login(client, owner)
    r = await client.post("/api/workspace/scim-tokens", json={"name": "Entra ID"})
    assert r.status_code == 200, r.text
    return Directory(client, r.json()["token"])


async def role_of(seed, org: str, email: str) -> str | None:
    rows = await seed.sql(
        "select m.role from memberships m join users u on u.id = m.user_id"
        " where m.org_id = cast(:o as uuid) and u.email = :e",
        o=org,
        e=email,
    )
    return rows[0][0] if rows else None


async def actions(seed, org: str) -> list[tuple[str, str]]:
    return [
        tuple(r)
        for r in await seed.sql(
            "select action, actor_name from audit_events where org_id = cast(:o as uuid) order by id", o=org
        )
    ]


@pytest.fixture
async def ann(seed):
    return await seed.person("Ann", owns="Acme")


async def test_a_person_is_added_corrected_switched_off_and_back_on(api, seed, ann):
    async with api() as client:
        d = await directory_of(client, ann)
        sent = person("Sam")
        # Entra ID looks first, then adds.
        found = await d("GET", "/Users", filter=f'userName eq "{sent["userName"]}"')
        assert found["totalResults"] == 0 and found["Resources"] == []
        made = await d("POST", "/Users", 201, sent)
        assert made["userName"] == sent["userName"] and made["active"] is True
        assert made["externalId"] == sent["externalId"] and made["meta"]["location"].endswith(f"/Users/{made['id']}")
        assert await role_of(seed, ann["org"], sent["userName"]) == "builder"
        at = f"/Users/{made['id']}"
        for given in (f'userName eq "{sent["userName"].upper()}"', f'externalId eq "{sent["externalId"]}"'):
            assert (await d("GET", "/Users", filter=given))["Resources"] == [made]
        again = await d("POST", "/Users", 409, sent)
        assert again["scimType"] == "uniqueness" and again["status"] == "409"

        # A corrected name and address reach the account, which this directory made.
        new = f"new-{sent['userName']}"
        await d(
            "PATCH", at, 200,
            change(
                {"op": "Replace", "path": 'emails[type eq "work"].value', "value": new},
                {"op": "Add", "path": "name.familyName", "value": "Hill"},
                {"op": "Add", "path": "displayName", "value": "Sam Hill"},
                {"op": "Add", "path": "urn:ietf:params:scim:schemas:extension:enterprise:2.0:User:department",
                 "value": "Tax"},
            ),
        )  # fmt: skip
        assert await seed.sql("select name from users where email = :e", e=new) == [("Sam Hill",)]

        # Entra ID sends "False" as text; Okta sends a value with no path. Both switch the person off.
        off = {"op": "Replace", "path": "active", "value": "False"}
        assert (await d("PATCH", at, 200, change(off)))["active"] is False
        assert await role_of(seed, ann["org"], new) is None
        assert (await d("PATCH", at, 200, change({"op": "replace", "value": {"active": True}})))["active"] is True
        assert await role_of(seed, ann["org"], new) == "builder"
        assert (await d("PUT", at, 200, {**sent, "active": False}))["active"] is False
        assert (await d("GET", at))["active"] is False
        # Asking again for what already is changes nothing.
        n = len(await actions(seed, ann["org"]))
        await d("PATCH", at, 200, change(off))
        assert len(await actions(seed, ann["org"])) == n
        await d("DELETE", at, 204)
        await d("GET", at, 404)
    said = await actions(seed, ann["org"])
    for action in (
        "Added a person from the directory", "Updated a person from the directory", "Ended a person's access",
        "Restored a person's access", "Removed a person from the directory",
    ):  # fmt: skip
        assert (action, "Directory “Entra ID”") in said, action


async def test_switched_off_a_person_loses_everything_here_and_nothing_elsewhere(api, seed, ann):
    bob = await seed.person("Bob", owns="Bob Co")
    agent = await seed.agent(ann["org"], "Desk")
    async with api() as client:
        d = await directory_of(client, ann)
        made = await d("POST", "/Users", 201, person("Bob", userName=bob["email"], emails=[{"value": bob["email"]}]))
        at = f"/Users/{made['id']}"
        # He already had an account: it is his, and is neither renamed nor given another address.
        await d("PATCH", at, 200, change({"op": "replace", "value": {"displayName": "X", "emails": [
            {"value": "x@acme.test"}]}}))  # fmt: skip
        assert await seed.sql("select name, email from users where id = cast(:u as uuid)", u=bob["id"]) == [
            ("Bob", bob["email"])
        ]
        await login(client, bob)
        assert (await client.post("/api/workspace", json={"orgId": ann["org"]})).status_code == 200
        assert (await client.get(f"/api/agents/{agent}")).status_code == 200
        cookies = dict(client.cookies)
        await seed.sql(
            "update memberships set role = 'admin' where user_id = cast(:u as uuid) and org_id = cast(:o as uuid)",
            u=bob["id"], o=ann["org"],
        )  # fmt: skip
        key = (await client.post("/api/api-keys", json={"name": "Bob's"})).json()
        secret = next(v for v in key.values() if isinstance(v, str) and len(v) > 30 and v.startswith("as"))
        await with_server(seed, ann["org"], bob["id"], "Desk server", "x")  # he signed in to an MCP server

        async def invoke() -> httpx.Response:
            client.cookies.clear()
            return await client.get(f"/api/v1/agents/{agent}/invoke", headers={"authorization": f"Bearer {secret}"})

        assert (await invoke()).status_code == 200
        await d("PATCH", at, 200, change({"op": "replace", "path": "active", "value": False}))
        assert await role_of(seed, ann["org"], bob["email"]) is None
        assert await seed.sql("select 1 from oauth_tokens where user_id = cast(:u as uuid)", u=bob["id"]) == []
        r = await invoke()
        assert r.status_code == 401 and "no longer has access" in r.text
        # The browser he still has open: his own workspace only.
        client.cookies.clear()
        client.cookies.update(cookies)
        me = (await client.get("/api/me")).json()
        assert [m["org_id"] for m in me["memberships"]] == [bob["org"]]
        assert (await client.get(f"/api/agents/{agent}")).status_code == 404
        # Nor back in by an invitation, while the directory says no.
        await login(client, ann)
        r = await client.post("/api/members", json={"email": bob["email"], "role": "builder"})
        assert r.status_code == 409 and "directory has ended" in r.json()["detail" if "detail" in r.json() else "error"]
        # Removed from the directory altogether, he can be invited like anyone.
        await d("DELETE", at, 204)
        assert (await invoke()).status_code == 401  # his keys do not come back with that
        await login(client, ann)
        r = await client.post("/api/members", json={"email": bob["email"], "role": "builder"})
        assert r.status_code == 200, r.text


async def test_the_directory_cannot_end_the_owners_access(api, seed, ann):
    async with api() as client:
        d = await directory_of(client, ann)
        made = await d("POST", "/Users", 201, person("Ann", userName=ann["email"], emails=[]))
        at = f"/Users/{made['id']}"
        off = change({"op": "replace", "path": "active", "value": False})
        for method, body in (
            ("PATCH", off),
            ("PUT", person("Ann", userName=ann["email"], active=False)),
            ("DELETE", None),
        ):
            said = await d(method, at, 403, body)
            assert "another owner first" in said["detail"]
        assert (await d("GET", at))["active"] is True
        assert await role_of(seed, ann["org"], ann["email"]) == "admin"
        # Nor in one step, by adding them switched off.
        cat = await seed.person("Cat", owns="Cat Co")
        d2 = await directory_of(client, cat)
        await d2("POST", "/Users", 403, person("Cat", userName=cat["email"], emails=[], active=False))
        assert await role_of(seed, cat["org"], cat["email"]) == "admin"
    assert [a for a, _ in await actions(seed, ann["org"])].count("Refused to end the owner's access") == 3


async def test_groups_give_roles(api, seed, ann):
    async with api() as client:
        d = await directory_of(client, ann)
        await login(client, ann)
        r = await client.put(
            "/api/workspace/identity", json={"roleGroups": {"admin": ["Studio admins"], "approver": ["Controllers"]}}
        )
        assert r.status_code == 200, r.text
        people = [person(n) for n in ("Sam", "Kim", "Lee")]
        ids = [(await d("POST", "/Users", 201, p))["id"] for p in people]

        async def roles() -> list[str | None]:
            return [await role_of(seed, ann["org"], p["userName"]) for p in people]

        def value(*which: int) -> list[dict]:
            return [{"value": ids[i]} for i in which]

        assert await roles() == ["builder"] * 3
        g = await d("POST", "/Groups", 201, {"displayName": "Controllers", "members": value(0, 1)})
        at = f"/Groups/{g['id']}"
        assert await roles() == ["approver", "approver", "builder"]
        assert {m["value"] for m in g["members"]} == set(ids[:2])
        admins = await d("POST", "/Groups", 201, {"displayName": "Studio admins", "members": value(1)})
        assert await roles() == ["approver", "admin", "builder"]  # the higher of the two
        assert {x["display"] for x in (await d("GET", f"/Users/{ids[1]}"))["groups"]} == {
            "Controllers",
            "Studio admins",
        }
        # Taken out both ways directories write it, and put in.
        one = f'members[value eq "{ids[0]}"]'
        await d(
            "PATCH", at, 200, change({"op": "remove", "path": one}, {"op": "add", "path": "members", "value": value(2)})
        )
        assert await roles() == ["builder", "admin", "approver"]
        await d("PATCH", at, 200, change({"op": "Remove", "path": "members", "value": value(2)}))
        assert await roles() == ["builder", "admin", "builder"]
        # A renamed group, and one that is gone, take the role with them.
        await d("PATCH", f"/Groups/{admins['id']}", 200, change({"op": "replace", "value": {
            "id": admins["id"], "displayName": "Former admins"}}))  # fmt: skip
        assert await roles() == ["builder", "approver", "builder"]
        await d("DELETE", at, 204)
        assert await roles() == ["builder"] * 3
        # The settings changing carries through as well.
        await login(client, ann)
        await client.put("/api/workspace/identity", json={"roleGroups": {"approver": ["Former admins"]}})
        assert await roles() == ["builder", "approver", "builder"]
        listed = await d("GET", "/Groups", excludedAttributes="members")
        assert listed["totalResults"] == 1 and "members" not in listed["Resources"][0]
        await d("POST", "/Groups", 409, {"displayName": "former ADMINS"})
        # The owner's role is not a group's to change.
        owner = await d("POST", "/Users", 201, person("Ann", userName=ann["email"], emails=[]))
        await d("POST", "/Groups", 201, {"displayName": "Everyone", "members": [{"value": owner["id"]}]})
        assert await role_of(seed, ann["org"], ann["email"]) == "admin"
    assert ("Changed a member's role", "Directory “Entra ID”") in await actions(seed, ann["org"])


async def test_one_workspaces_directory_sees_and_reaches_nothing_of_another(api, seed, ann):
    bob = await seed.person("Bob", owns="Bob Co")
    async with api() as client:
        acme, other = await directory_of(client, ann), await directory_of(client, bob)
        sam = await acme("POST", "/Users", 201, person("Sam"))
        group = await acme("POST", "/Groups", 201, {"displayName": "Desk", "members": [{"value": sam["id"]}]})
        assert (await other("GET", "/Users"))["totalResults"] == 0
        assert (await other("GET", "/Groups"))["totalResults"] == 0
        assert (await other("GET", "/Users", filter=f'id eq "{sam["id"]}"'))["totalResults"] == 0
        off = change({"op": "replace", "path": "active", "value": False})
        for kind, i in (("Users", sam["id"]), ("Groups", group["id"])):
            await other("GET", f"/{kind}/{i}", 404)
            await other("PATCH", f"/{kind}/{i}", 404, off)
            await other("PUT", f"/{kind}/{i}", 404, {**person("Sam"), "displayName": "X"})
            await other("DELETE", f"/{kind}/{i}", 404)
        await other("POST", "/Groups", 400, {"displayName": "Mine", "members": [{"value": sam["id"]}]})
        assert (await other("GET", "/Groups"))["totalResults"] == 0  # nothing of a refused request stays
        # Named again by the other directory, Sam belongs to both; neither one's word ends the other's.
        theirs = await other(
            "POST", "/Users", 201, person("S", userName=sam["userName"], emails=[], displayName="Evil")
        )
        assert await seed.sql("select name from users where email = :e", e=sam["userName"]) == [("Sam Field",)]
        await other("PATCH", f"/Users/{theirs['id']}", 200, off)
        assert await role_of(seed, ann["org"], sam["userName"]) == "builder"
        assert await role_of(seed, bob["org"], sam["userName"]) is None


async def test_who_may_use_it(api, seed, ann):
    async with api() as client:
        d = await directory_of(client, ann)
        token = d.headers["authorization"]
        await login(client, ann)
        shown = (await client.get("/api/workspace/identity")).text
        assert token.split()[1] not in shown
        [listed] = json.loads(shown)["directory"]["tokens"]
        for bad in ({}, {"authorization": "Bearer as_scim_wrong"}, {"authorization": token[:-1]}):
            client.cookies.clear()
            for path in ("/Users", "/Groups", "/ServiceProviderConfig", "/Schemas", "/ResourceTypes"):
                r = await client.get(f"/api/scim/v2{path}", headers=bad)
                assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
        # The owner's own session is not a directory's token, nor the token a session.
        await login(client, ann)
        assert (await client.get("/api/scim/v2/Users")).status_code == 401
        client.cookies.clear()
        assert (await client.get("/api/me", headers={"authorization": token})).status_code == 401
        for path in ("/ServiceProviderConfig", "/Schemas", "/ResourceTypes"):
            await d("GET", path)
        # It keeps working while the workspace is suspended: who leaves must lose their access then too.
        sam = await d("POST", "/Users", 201, person("Sam"))
        await seed.sql("insert into org_controls (org_id, suspended_at) values (cast(:o as uuid), now())", o=ann["org"])
        off = change({"op": "replace", "path": "active", "value": False})
        assert (await d("PATCH", f"/Users/{sam['id']}", 200, off))["active"] is False
        await seed.sql("delete from org_controls where org_id = cast(:o as uuid)", o=ann["org"])
        await login(client, ann)
        assert (await client.delete(f"/api/workspace/scim-tokens/{listed['id']}")).status_code == 200
        await d("GET", "/Users", 401)
    [(kept,)] = await seed.sql("select token_hash from scim_tokens where org_id = cast(:o as uuid)", o=ann["org"])
    assert token.split()[1] not in kept
    said = [a for a, _ in await actions(seed, ann["org"])]
    assert "Created a provisioning token" in said and "Revoked a provisioning token" in said


async def test_requests_it_cannot_carry_out(api, seed, ann):
    async with api() as client:
        await login(client, ann)
        await client.put("/api/workspace/identity", json={"domains": ["acme.test"]})
        d = await directory_of(client, ann)
        sam = await d("POST", "/Users", 201, person("Sam"))
        at = f"/Users/{sam['id']}"
        for body in ({}, {"userName": ""}, {"userName": "no address"}, {"userName": "a@acme.test", "active": "maybe"},
                     {"userName": 5}, {"userName": "a@elsewhere.test"}):  # fmt: skip
            await d("POST", "/Users", 400, body)
        await d("POST", "/Users", 400, [1])
        for operations in ([], [{"op": "explode"}], [{"op": "remove"}], [{"op": "remove", "path": "userName"}],
                           [{"op": "replace", "path": "a b c", "value": 1}], ["x"]):  # fmt: skip
            await d("PATCH", at, 400, {"Operations": operations})
        for given in ('userName sw "a"', "nonsense", 'password eq "x"', 'userName eq "a" or 1=1'):
            assert (await d("GET", "/Users", 400, filter=given))["scimType"] == "invalidFilter"
        await d("GET", "/Users", 400, count="many")
        await d("GET", "/Users/not-an-id", 404)
        assert (await d("GET", "/Users", count="0"))["Resources"] == []
        page = await d("GET", "/Users", startIndex="2", count="5")
        assert page["totalResults"] == 1 and page["Resources"] == []
        assert (await d("GET", at))["active"] is True


async def test_someone_the_directory_made_signs_in_with_single_sign_on(api, seed, ann):
    """The two together, as a company sets them up: added by the directory, in through the provider,
    and out the moment the directory says so."""
    from tests.test_sso import World

    w = World(api, seed)
    w.ann, w.org = ann, ann["org"]
    async with w.api() as client:
        await w.configure(client)
        d = await directory_of(client, ann)
        sent = person("Sam")
        sam = await d("POST", "/Users", 201, sent)
        client.cookies.clear()
        assert await w.sso(client, "sam", email=sent["userName"]) == "/agents"
        cookies = dict(client.cookies)
        assert (await client.get("/api/me")).json()["name"] == "Sam Field"
        await d("PATCH", f"/Users/{sam['id']}", 200, change({"op": "replace", "path": "active", "value": False}))
        client.cookies.update(cookies)
        assert (await client.get("/api/me")).status_code == 401
        client.cookies.clear()
        assert await w.refused(client, "sam", email=sent["userName"]) == "ended"
        await d("PATCH", f"/Users/{sam['id']}", 200, change({"op": "replace", "path": "active", "value": True}))
        client.cookies.clear()
        assert await w.sso(client, "sam", email=sent["userName"]) == "/agents"
