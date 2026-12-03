"""The agent page's logic gives what the Next.js code gives: what changed between two
specs (weakening first), the checks before publishing, and compiling a brief (the
prompt sent, and the spec made of each reply). Recorded from the Next.js code by
tests/fixtures/make_agent_vectors.mjs."""

import json
from pathlib import Path

import pytest

from app.domain.spec_diff import diff_specs
from app.export.js import stringify
from app.repositories.agent_edit import brief_prompt, publish_problems, spec_from_reply

V = json.loads((Path(__file__).parent / "fixtures" / "agent_vectors.json").read_text(encoding="utf-8"))
RISK = {"send_email": "medium", "http_request": "medium", "sql_execute": "high"}
SKILLS = {"k1": "Duplicate check", "k2": "Vendor rules"}
CONNS = [
    {"id": "c1", "name": "AP Ledger", "kind": "postgres", "config": {}},
    {"id": "c3", "name": "Mail", "kind": "smtp", "config": {}},
]


@pytest.mark.parametrize("v", V["diffs"], ids=lambda v: v["name"])
def test_spec_diffs_match_nextjs(v):
    got = diff_specs(v["a"], v["b"], lambda t: RISK.get(t, "low"), lambda k: SKILLS.get(k, "a skill since deleted"))
    assert json.loads(stringify(got)) == v["diff"]


@pytest.mark.parametrize("v", V["checks"], ids=lambda v: f"{v['name']}|kinds={v['withKinds']}")
def test_publish_checks_match_nextjs(v):
    assert publish_problems(v["spec"], V["kinds"] if v["withKinds"] else None) == v["fails"]


@pytest.mark.parametrize("v", V["compiles"], ids=lambda v: v["name"])
def test_compiling_a_brief_matches_nextjs(v):
    brief = "Find duplicate invoices every Monday."
    assert brief_prompt(brief, CONNS) == v["prompt"]
    assert v["opts"] == {"maxTokens": 2000, "meter": {"orgId": "org-1", "feature": "drafting", "userId": "user-1"}}
    try:
        result = {"spec": spec_from_reply(brief, v["reply"], CONNS)}
    except Exception as e:  # noqa: BLE001 - the TypeScript's failures are part of the record
        result = {"error": str(e)}
    assert result == v["result"]
