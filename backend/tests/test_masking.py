"""What a workspace masks in every run (app/security/masking.py): what is found and, as much,
what is left alone; the settings; new and existing workspaces; and a run on each runtime."""

import json
import uuid

import httpx
import pytest

from app.domain.security_policy import masking_of
from app.engine.guardrails import mask_pii
from app.engine.orchestrator import apply_dlp
from app.security.masking import KINDS, mask, mask_values
from tests.conftest import PASSWORD, needs_db
from tests.test_run_engine import SPEC, answer, no_waiting, settled, ws  # noqa: F401 - fixtures


@pytest.mark.parametrize(
    ("kind", "body", "masked"),
    [
        ("cards", "card 4111 1111 1111 1111 ok", "card [REDACTED_CC:•••• 1111] ok"),
        ("cards", "5555-5555-5555-4444", "[REDACTED_CC:•••• 4444]"),
        ("cards", '{"pan": 378282246310005}', '{"pan": [REDACTED_CC:•••• 0005]}'),
        ("cards", "3782 822463 10005", "[REDACTED_CC:•••• 0005]"),
        ("national_ids", "SSN 536-22-8145.", "SSN [REDACTED_SSN]."),
        ("national_ids", "Aadhaar 2341 2341 2346", "Aadhaar [REDACTED_ID]"),
        ("national_ids", "NI AB 12 34 56 C", "NI [REDACTED_ID]"),
        ("credentials", "Authorization: Bearer abcdefghijklmnop.qrstuv", "Authorization: [REDACTED_BEARER_TOKEN]"),
        ("credentials", '{"password": "hunter2hunter2", "a": 1}', '{"password": "[REDACTED_SECRET]", "a": 1}'),
        ("credentials", r'{"t": "{\"api_key\": \"abcd1234efgh\"}"}', r'{"t": "{\"api_key\": \"[REDACTED_SECRET]\"}"}'),
        ("credentials", "AKIAIOSFODNN7EXAMPLE", "[REDACTED_AWS_ACCESS_KEY]"),
        ("phones", "call +44 20 7946 0958 or (555) 010-2834", "call [REDACTED_PHONE] or [REDACTED_PHONE]"),
        ("phones", "555-019-2834", "[REDACTED_PHONE]"),
        ("emails", "to ann.lee+x@corp.example.com", "to [REDACTED_EMAIL:••••@corp.example.com]"),
    ],
)
def test_what_is_masked(kind, body, masked):
    assert mask(body, [kind]) == masked
    assert mask(masked, KINDS) == masked  # masking what is masked changes nothing
    assert mask(body, [k for k in KINDS if k != kind and k != "phones"]) == body  # and only that kind


@pytest.mark.parametrize(
    "body",
    [
        "Invoice 123456789 for 1234567890, order 4111111111111112",  # no valid check digit
        "Totals: 536 228 145 | 1,234,567,890.12 | -100-200-3000 | 555.019.28",
        "Variance +1 234 567 890 against +12.345.678",
        "GSTIN 27AAPFU0939F1ZV, PAN AAPFU0939F, IFSC HDFC0001234",
        "2026-12-23T10:11:12.123456Z 192.168.100.200 v4.111.1111",
        f"id {uuid.UUID(int=0x4111111111111111_1111111111111111)} and 0000 0000 0000 0000",
        '{"nextPageToken": "abcdefghijklmnopqrstuvwxyz", "secretary": "Ann Lee Smith"}',
        "The password policy: use at least twelve characters. risk-assessment-for-the-year-2026",
        "0.4111111111111111",
    ],
)
def test_ordinary_figures_and_text_are_left_alone(body):
    assert mask(body, KINDS) == body


def test_the_agents_own_masking_is_as_it_was_and_the_workspaces_comes_on_top():
    line = "Invoice 123456789, card 4111 1111 1111 1111, ann@corp.com"
    own = {"guardrails": {"dlpEnabled": True, "redactCreditCards": False, "redactEmails": False}}
    generous = mask_pii(line, {"enabled": True, "redactCreditCards": False, "redactEmails": False})["text"]
    assert apply_dlp(line, own) == generous and "123456789" not in generous
    assert apply_dlp(line, {"guardrails": {}}) == line
    # The agent has cards off; the workspace has them on, and the workspace decides.
    assert "4111" not in apply_dlp(line, {**own, "protection": {"mask": ["cards"]}})
    assert apply_dlp(line, {"protection": {"mask": ["cards"]}}).startswith("Invoice 123456789, card [REDACTED_CC")


def test_values_keep_their_shape():
    v = {
        "password": "open sesame",
        "rows": [{"card": "4111111111111111", "n": 4111111111111111, "id": 4111111111111112}],
        "ok": None,
    }
    assert mask_values(v, KINDS) == {
        "password": "[REDACTED_SECRET]",
        "rows": [{"card": "[REDACTED_CC:•••• 1111]", "n": "[REDACTED_CC:•••• 1111]", "id": 4111111111111112}],
        "ok": None,
    }
    assert mask_values(v, []) is v


def test_a_value_nobody_recognises_masks():
    assert masking_of({"masking": {"cards": "maybe", "emails": False}}) == {k: k == "cards" for k in KINDS}


@needs_db
async def test_new_workspaces_start_masked_and_existing_ones_are_unchanged(api, seed):
    ann = await seed.person("Ann", owns="Existing")
    async with api() as client:
        await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})
        assert not any((await client.get("/api/workspace/security")).json()["masking"].values())
        # One is switched on: the rest stay as they were, and the trail says what changed.
        r = await client.put("/api/workspace/security", json={"masking": {"cards": True}})
        assert r.json()["masking"] == {k: k == "cards" for k in KINDS}
        for bad in ({"cards": "yes"}, {"faces": True}, []):
            assert (await client.put("/api/workspace/security", json={"masking": bad})).status_code == 400
        [[detail]] = await seed.sql(
            """select detail from audit_events
                where org_id = cast(:o as uuid) and action = 'Changed security settings'""",
            o=ann["org"],
        )
        assert detail["masking"]["to"]["cards"] is True and detail["masking"]["from"]["cards"] is False

        starts = {"cards": True, "credentials": True, "national_ids": True, "phones": False, "emails": False}
        made = await client.post("/api/workspace", json={"action": "create", "name": f"Second {uuid.uuid4().hex[:6]}"})
        assert made.status_code in (200, 201), made.text
        [[second]] = await seed.sql("select active_org_id::text from users where id = cast(:u as uuid)", u=ann["id"])
        assert second != ann["org"]
        seed.orgs.append(second)
        assert (await client.get("/api/workspace/security")).json()["masking"] == starts


CARD = "4111 1111 1111 1111"
PAGE = "https://pay.example/customer"


@needs_db
@pytest.mark.parametrize("runtime", ["classic", "adk"])
async def test_a_run_never_shows_the_model_or_its_readers_what_is_masked(api, ws, seed, monkeypatch, runtime):  # noqa: F811
    async def public(_url: str) -> None:
        return None

    monkeypatch.setattr("app.tools.actions_basic.assert_safe_url", public)
    org = ws["ann"]["org"]
    await seed.policy(org, {"masking": {"cards": True, "national_ids": True}})
    replies = [
        answer(calls=[("fetch_url", {"url": PAGE})]),
        answer(f"Checked. The model made up {CARD}."),
        answer(f"The card is {CARD}, invoice 123456789."),
    ]
    sent: list[str] = []

    def outside(req: httpx.Request) -> httpx.Response:
        if "generativelanguage" in req.url.host:
            sent.append(json.dumps(json.loads(req.content), ensure_ascii=False))
            return replies.pop(0)
        return httpx.Response(200, text=f"Paid with {CARD}, SSN 536-22-8145, invoice 123456789")

    # The agent's own masking is off: the workspace's applies all the same.
    spec = {**SPEC, "inputs": [], "tools": [{"id": "fetch_url", "gate": "auto"}]}
    agent = await ws["agent"]({**spec, "runtime": "adk"} if runtime == "adk" else spec)
    async with api(outside=outside, adk_runtime_enabled=True) as client:
        await client.post("/api/auth/login", json={"email": ws["ann"]["email"], "password": PASSWORD})
        r = await client.post("/api/runs", json={"agentId": agent, "input": f"Check {PAGE} for {CARD}"})
        body = await settled(client, r.json()["runId"])

    assert body["run"]["status"] == "completed", body["run"]["error"]
    assert body["run"]["output"] == "The card is [REDACTED_CC:•••• 1111], invoice 123456789."
    assert CARD not in body["run"]["input"] and "[REDACTED_CC" in body["run"]["input"]
    assert "Paid with [REDACTED_CC:•••• 1111], SSN [REDACTED_SSN], invoice 123456789" in sent[1]
    assert not any("Paid with 4111" in s or "536-22-8145" in s for s in sent)
    steps = json.dumps(body["steps"], ensure_ascii=False)
    assert CARD not in steps and "536-22-8145" not in steps and "invoice 123456789" in steps
