"""Turning a correction into a skill, on a real database: drafting needs a note and a
working workspace AI key, and saving puts the skill in the library and, unless told
not to, in the agent's draft. Answers and prompts are compared with the Next.js routes
by the parity runs; these check the pieces fit."""

import json

import httpx
import pytest

from app.llm.drafting import correction_prompt
from tests.conftest import PASSWORD, needs_db

pytestmark = needs_db


@pytest.fixture
async def ws(api, seed):
    ann = await seed.person("Ann", owns="Acme")
    agent = await seed.agent(ann["org"], "AP mailer", spec={"name": "AP mailer", "skills": []})
    [(run,)] = await seed.sql(
        """insert into runs (org_id, agent_id, spec, status, input) values
           (cast(:o as uuid), cast(:a as uuid), '{}', 'completed', 'Email the duplicates.') returning id::text""",
        o=ann["org"],
        a=agent,
    )
    [(approval,)] = await seed.sql(
        """insert into approvals (run_id, org_id, tool, tool_use_id, payload, status, comment)
           values (cast(:r as uuid), cast(:o as uuid), 'send_email', 't1', '{"to": "all@acme.test"}', 'rejected',
                   'Use the AP list.') returning id::text""",
        r=run,
        o=ann["org"],
    )
    return {"ann": ann, "agent": agent, "approval": approval}


def _gemini_says(reply: dict) -> object:
    def answer(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": json.dumps(reply)}]}}],
                "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5},
            },
        )

    return answer


async def test_drafting_from_a_rejection(api, seed, ws):
    async with api(
        gemini_api_key="server-key", outside=_gemini_says({"label": "AP List Rule", "instructions": "## Rule"})
    ) as client:
        await client.post("/api/auth/login", json={"email": ws["ann"]["email"], "password": PASSWORD})
        r = await client.post("/api/skills/synthesize", json={"approvalId": ws["approval"]})
        missing = await client.post(
            "/api/skills/synthesize", json={"approvalId": "00000000-0000-0000-0000-000000000000"}
        )
        bare = await client.post("/api/skills/synthesize", json={"comment": "  "})
    assert r.status_code == 200
    assert r.json() == {
        "draft": {"label": "AP List Rule", "name": "ap-list-rule", "description": "", "instructions": "## Rule"},
        "agentId": ws["agent"],
    }
    assert (missing.status_code, missing.json()) == (404, {"error": "Approval record not found."})
    assert bare.status_code == 400 and "reviewer comment" in bare.json()["error"]


async def test_saving_attaches_to_the_agent(api, seed, ws):
    async with api() as client:
        await client.post("/api/auth/login", json={"email": ws["ann"]["email"], "password": PASSWORD})
        first = await client.post(
            "/api/skills/save-and-attach",
            json={"label": " AP List Rule ", "instructions": "## Rule", "agentId": ws["agent"]},
        )
        again = await client.post(
            "/api/skills/save-and-attach",
            json={"label": "AP List Rule", "instructions": "x", "attachImmediately": False},
        )
        empty = await client.post("/api/skills/save-and-attach", json={"label": "X", "instructions": " "})
    body = first.json()
    assert body["attached"] is True and body["agentName"] == "AP mailer" and body["skill"]["name"] == "ap-list-rule"
    # The same name again keeps both, the second with a short suffix.
    assert again.json()["attached"] is False and again.json()["skill"]["name"].startswith("ap-list-rule-")
    assert empty.json() == {"error": "A skill with no instructions has nothing to teach."}
    [(skills,)] = await seed.sql("select draft_spec->'skills' from agents where id = cast(:a as uuid)", a=ws["agent"])
    assert skills == [body["skill"]["id"]]
    trail = await seed.sql(
        "select detail from audit_events where org_id = cast(:o as uuid)"
        " and action = 'Created skill from human feedback' order by at",
        o=ws["ann"]["org"],
    )
    assert {"attachedToAgentId": ws["agent"], "attachedToAgentName": "AP mailer"}.items() <= trail[0][0].items()


def test_the_prompt_carries_the_correction():
    p = correction_prompt(
        {
            "agentName": "AP mailer",
            "tool": "send_email",
            "payload": {"to": "x"},
            "comment": "Use the AP list.",
            "runInput": "",
        }
    )
    assert '- Agent Purpose: "General enterprise automation"' in p
    assert '"Use the AP list."' in p and '"to": "x"' in p and "Triggering Run Input" not in p
