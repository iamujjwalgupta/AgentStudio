"""GET /api/agents/list on a real database. (Parity with the Next.js app's own
listAgentsPage was also checked on a 531-agent workspace: 32/32 queries identical.)"""

import pytest

from tests.conftest import PASSWORD, needs_db

pytestmark = needs_db


@pytest.fixture
async def acme(api, seed):
    """A workspace with a small, varied set of agents, and a signed-in client."""
    ann = await seed.person("Ann", owns="Acme Finance")
    a = {}
    a["invoice"] = await seed.agent(
        ann["org"],
        "Invoice matcher",
        domain="Automobile · P2P (Vendor Payment Excise)",
        description="Matches invoices to POs",
        scheduled=True,
        minutes_ago=1,
    )
    a["close"] = await seed.agent(
        ann["org"], "Close checker", archetype="sentinel", domain="Retail · R2R (Period Close)", minutes_ago=2
    )
    a["notes"] = await seed.agent(
        ann["org"], "Board notes", status="draft", archetype="author", domain="financial close", minutes_ago=3
    )
    a["old"] = await seed.agent(ann["org"], "Old 50% report", status="retired", archetype="operator", minutes_ago=4)
    run = await seed.run(ann["org"], a["invoice"], status="awaiting_approval", minutes_ago=10)
    await seed.approval(ann["org"], run)
    await seed.run(ann["org"], a["close"], minutes_ago=60 * 24 * 10)  # ten days ago
    other = await seed.person("Other", owns="Other Org")
    await seed.agent(other["org"], "Someone else's agent")
    async with api() as client:
        r = await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})
        assert r.status_code == 200
        yield client, a


async def names(client, **params):
    body = (await client.get("/api/agents/list", params=params)).json()
    return [x["name"] for x in body["agents"]], body


async def test_needs_a_session(api):
    async with api() as client:
        assert (await client.get("/api/agents/list")).status_code == 401


async def test_default_list_is_the_workspace_newest_first_with_summary_and_facets(acme):
    client, _ = acme
    got, body = await names(client)
    assert got == ["Invoice matcher", "Close checker", "Board notes", "Old 50% report"]
    assert (body["total"], body["totalAll"], body["retiredCount"], body["page"], body["pageSize"]) == (4, 4, 1, 1, 25)
    assert body["summary"] == {"live": 2, "drafts": 1, "scheduled": 1, "ranThisWeek": 1, "awaiting": 1, "retired": 1}
    facets = body["facets"]
    assert facets["types"] == {"analyst": 1, "sentinel": 1, "author": 1, "operator": 1}
    assert facets["industries"] == [{"name": "Automobile", "count": 1}, {"name": "Retail", "count": 1}]
    assert [(p["code"], p["count"], p["live"]) for p in facets["processes"]] == [("P2P", 1, 1), ("R2R", 1, 1)]
    assert facets["processes"][0]["functions"] == ["Vendor Payment Excise"]
    assert facets["otherProcess"] == 2


async def test_rows_carry_the_parsed_domain_and_activity(acme):
    client, a = acme
    _, body = await names(client)
    row = next(x for x in body["agents"] if x["id"] == a["invoice"])
    assert (row["industry"], row["process"], row["process_name"]) == ("Automobile", "P2P", "Vendor Payment Excise")
    assert row["status"] == "published" and row["published_ver"] == 1 and row["next_run_at"]
    assert (row["run_count"], row["last_run_status"], row["pending_approvals"]) == (1, "awaiting_approval", 1)
    notes = next(x for x in body["agents"] if x["id"] == a["notes"])
    # A free-text domain has no industry or code, and nulls are kept, not dropped.
    assert notes["domain"] == "financial close" and notes["industry"] is None and notes["process"] is None
    assert notes["published_ver"] is None and notes["last_run_at"] is None


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"status": "published"}, ["Invoice matcher", "Close checker"]),
        ({"status": "draft"}, ["Board notes"]),
        ({"status": "retired"}, ["Old 50% report"]),
        ({"archetype": "sentinel"}, ["Close checker"]),
        ({"industry": "Retail"}, ["Close checker"]),
        ({"process": "P2P"}, ["Invoice matcher"]),
        ({"process": "other"}, ["Board notes", "Old 50% report"]),
        ({"flag": "scheduled"}, ["Invoice matcher"]),
        ({"flag": "awaiting"}, ["Invoice matcher"]),
        ({"flag": "recent"}, ["Invoice matcher"]),
        ({"q": "invoices"}, ["Invoice matcher"]),  # description
        ({"q": "  r2r "}, ["Close checker"]),  # domain, trimmed, any case
        ({"q": "50%"}, ["Old 50% report"]),  # % is text, not a wildcard
        ({"q": "5_%"}, []),
        ({"sort": "name"}, ["Board notes", "Close checker", "Invoice matcher", "Old 50% report"]),
        ({"sort": "runs"}, ["Invoice matcher", "Close checker", "Board notes", "Old 50% report"]),
        ({"status": "nonsense", "sort": "nonsense", "archetype": "x"}, None),  # defaults
    ],
)
async def test_filters_search_and_sort(acme, params, expected):
    client, _ = acme
    got, body = await names(client, **params)
    if expected is None:
        expected = ["Invoice matcher", "Close checker", "Board notes", "Old 50% report"]
    assert got == expected
    assert body["total"] == len(expected) and body["totalAll"] == 4


async def test_paging_clamps_to_the_last_page_and_unknown_sizes_fall_back(acme):
    client, _ = acme
    _, body = await names(client, pageSize="10", page="9999")
    assert body["page"] == 1 and body["pageSize"] == 10
    _, body = await names(client, pageSize="7", page="abc")
    assert body["pageSize"] == 25 and body["page"] == 1


async def test_meta_off_leaves_out_the_summary_and_facets(acme):
    client, _ = acme
    _, body = await names(client, meta="0")
    assert "summary" not in body and "facets" not in body
    assert len(body["agents"]) == 4


async def test_another_workspace_agents_never_appear(acme):
    client, _ = acme
    got, _ = await names(client, q="Someone")
    assert got == []
