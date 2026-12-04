"""Figures come from the data. An agent that can query data may not type figures in:
the dashboard refuses typed numbers, a file stating a figure no query returned is
refused, and a final answer stating one is sent back once and then recorded for
review. Phase 0 found a run whose dashboard, report and answer all carried a total
₹1.28 crore away from the file's own."""

import asyncio
import json
from decimal import Decimal
from typing import Any

import httpx
import pytest

from app.engine.figures import Known, figures_in, queries_data, untraced
from app.llm import step
from tests.conftest import PASSWORD, needs_db

# ── what counts as a figure, and what supports one ───────────────────────────────


def test_figures_are_amounts_percentages_and_large_numbers():
    text = (
        "Proposed: 145 lines totalling ₹5,83,73,832.41 (run PR-20261007-01 of 2026-10-07, 16:45). "
        "Row 13 (INV-1893) differs: 966191.80 against 957191.80. Held: ₹52.44 lakh, 8.3% of the run, "
        "and 1234567 more. File F110_payment_proposal_2026-10-07.csv, model gemini-2.5-pro."
    )
    assert [f.raw for f in figures_in(text)] == [
        "₹5,83,73,832.41",
        "966191.80",
        "957191.80",
        "₹52.44 lakh",
        "8.3%",
        "1234567",
    ]


def test_a_figure_is_supported_as_written_or_rounded():
    known = Known()
    known.add({"rows": [{"total": "45573702.91", "share": 0.0832}, {"held": 5243622.78}]})
    for shown in ("₹4,55,73,702.91", "45573702.91", "₹4.56 crore", "₹455.74 lakh", "₹4,55,73,703", "8.3%"):
        assert untraced(shown, known) == [], shown
    assert untraced("₹5,83,73,832.41 and ₹4.57 crore", known) == ["₹5,83,73,832.41", "₹4.57 crore"]
    assert Known().supports(figures_in("₹1,000.00")[0]) is False


def test_numbers_in_data_are_read_however_written():
    known = Known()
    known.add_text('INV-1,Acme Ltd,"1,25,000.50"\n{"n": 4.5E7}')
    assert {Decimal("125000.50"), Decimal("4.5E7")} <= known.values


def test_agents_that_can_query_data():
    assert queries_data({"tools": [{"id": "sql_query"}]})
    assert queries_data({"inputs": [{"key": "f", "label": "File", "type": "file"}]})
    assert not queries_data({"tools": [{"id": "send_email"}], "inputs": [{"key": "t", "label": "Topic"}]})


# ── in a run ──────────────────────────────────────────────────────────────────────

CSV = 'Invoice No,Vendor,Amount\nINV-1,Acme Ltd,"1,25,000.50"\nINV-2,Beta,7500\nINV-3,Acme Ltd,"1,25,000.50"\n'
SPEC: dict[str, Any] = {
    "name": "Payment checker",
    "steps": ["Total the payment run.", "Report it."],
    "sources": [],
    "tools": [{"id": "write_file", "gate": "auto"}],
    "inputs": [{"key": "payment_run", "label": "Payment run", "type": "file", "required": True}],
    "output": {"format": "markdown", "instructions": ""},
    "guardrails": {"maxSteps": 12},
}


def call(*calls: tuple[str, dict]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [{"content": {"parts": [{"functionCall": {"name": n, "args": a}} for n, a in calls]}}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5},
        },
    )


def say(text: str) -> httpx.Response:
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}}]})


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(step, "BACKOFF_SECONDS", 0)


async def _run(api, seed, tmp_path, replies: list[httpx.Response]) -> tuple[dict, list[dict], str]:
    from app.security.crypto import encrypt
    from tests.conftest import make_settings

    ann = await seed.person("Ann")
    await seed.sql(
        """insert into connections (org_id, name, kind, config, secret_enc)
           values (cast(:o as uuid), 'Gemini', 'gemini', '{}', :s)""",
        o=ann["org"],
        s=encrypt("gk", make_settings().auth_secret.get_secret_value()),
    )
    upload = tmp_path / "uploads" / "run.csv"
    upload.parent.mkdir(exist_ok=True)
    upload.write_text(CSV, encoding="utf-8")
    await seed.sql(
        """insert into documents (org_id, name, mime, path, size_bytes)
           values (cast(:o as uuid), 'payment_run.csv', 'text/csv', :p, 10)""",
        o=ann["org"],
        p=str(upload),
    )
    agent = await seed.agent(ann["org"], "Payment checker", spec=SPEC)
    sent: list[dict] = []

    def outside(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content))
        return replies.pop(0)

    async with api(outside=outside, storage_dir=str(tmp_path / "storage")) as client:
        assert (await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})).is_success
        r = await client.post("/api/runs", json={"agentId": agent, "values": {"payment_run": "payment_run.csv"}})
        run_id = r.json()["runId"]
        for _ in range(400):
            body = (await client.get(f"/api/runs/{run_id}")).json()
            if body["run"]["status"] != "running":
                break
            await asyncio.sleep(0.05)
    return body, sent, run_id


def _answer_to(sent: list[dict], n: int) -> str:
    """What the engine told the model in request n (a tool result, or a message)."""
    part = sent[n]["contents"][-1]["parts"][0]
    if "functionResponse" in part:
        r = part["functionResponse"]["response"]
        return r.get("result") or r.get("error")
    return part["text"]


# The engine's own look back comes first: an agent that never used an action it was
# given is asked once whether it meant to.
UNUSED_ACTIONS_NUDGE = say("Nothing else is needed.")


TOTAL = "select sum(amount) as total from payment_run"


@needs_db
async def test_typed_figures_and_invented_totals_are_refused(api, seed, tmp_path):
    replies = [
        # A typed figure on the dashboard is refused, and nothing is shown.
        call(("present_result", {"title": "Run", "kpis": [{"label": "Total", "value": "300000"}]})),
        # From a query it is shown.
        call(("present_result", {"title": "Run", "kpis": [{"label": "Total", "sql": TOTAL, "format": "currency"}]})),
        # A report stating a total no query returned is refused …
        call(("write_file", {"filename": "report.md", "content": "# Run\nTotal: ₹3,00,000.00"})),
        # … and the one that states the queried total is written.
        call(("write_file", {"filename": "report.md", "content": "# Run\nTotal: ₹2,57,501.00 across 3 lines"})),
        say("The run totals ₹2,57,501.00; the report is written."),
    ]
    body, sent, run_id = await _run(api, seed, tmp_path, replies)

    assert body["run"]["status"] == "completed", body["run"]["error"]
    assert "typed figures are not accepted" in _answer_to(sent, 1)
    assert "nothing was shown" in _answer_to(sent, 1)
    shown = json.loads(_answer_to(sent, 2))
    assert shown["shown"]["figures"] == ["Total: ₹2,57,501.00"]
    assert "₹3,00,000.00" in _answer_to(sent, 3) and "no query or document in this run returned" in _answer_to(sent, 3)
    assert json.loads(_answer_to(sent, 4))["file"] == "report.md"
    # The agent was told the rule up front.
    assert "Figures that no query returned are refused" in sent[0]["system_instruction"]["parts"][0]["text"]
    [(kpis,)] = await _sql("select spec->'kpis' from deliverables where run_id = cast(:r as uuid)", r=run_id)
    assert kpis[0]["value"] == 257501


@needs_db
async def test_an_answer_with_an_invented_figure_is_sent_back_once(api, seed, tmp_path):
    replies = [
        call(("query_files", {"sql": TOTAL})),
        UNUSED_ACTIONS_NUDGE,
        say("The run totals ₹5,83,73,832.41."),
        say("The run totals ₹2,57,501.00."),
    ]
    body, sent, run_id = await _run(api, seed, tmp_path, replies)

    assert body["run"]["status"] == "completed"
    assert body["run"]["output"] == "The run totals ₹2,57,501.00."
    assert "₹5,83,73,832.41" in _answer_to(sent, 3) and "Then answer again" in _answer_to(sent, 3)
    # The refused answer is shown as reasoning; only the accepted one is the deliverable.
    titles = await _sql("select title from run_steps where run_id = cast(:r as uuid) and kind = 'model'", r=run_id)
    assert [t for (t,) in titles].count("Deliverable") == 1
    [(state,)] = await _sql("select state from runs where id = cast(:r as uuid)", r=run_id)
    assert "untracedFigures" not in state


@needs_db
async def test_an_answer_that_keeps_an_invented_figure_is_recorded(api, seed, tmp_path):
    replies = [
        call(("query_files", {"sql": TOTAL})),
        UNUSED_ACTIONS_NUDGE,
        say("The run totals ₹5,83,73,832.41."),
        say("I stand by ₹5,83,73,832.41."),
    ]
    body, _, run_id = await _run(api, seed, tmp_path, replies)

    # The run completed; what it stated is recorded so the run can be marked for review.
    assert body["run"]["status"] == "completed"
    [(state,)] = await _sql("select state from runs where id = cast(:r as uuid)", r=run_id)
    assert state["untracedFigures"] == ["₹5,83,73,832.41"]


async def _sql(sql: str, **params: Any) -> list[tuple]:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    from tests.conftest import TEST_DATABASE_URL

    engine = create_async_engine(TEST_DATABASE_URL)  # type: ignore[arg-type]
    try:
        async with engine.connect() as c:
            return [tuple(r) for r in (await c.execute(text(sql), params)).all()]
    finally:
        await engine.dispose()
