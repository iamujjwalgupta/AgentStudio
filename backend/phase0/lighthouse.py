"""What the Phase 0 lighthouse setup creates, and where: fixed ids, paths and the
database guards shared by the setup, the data generator and the eval checker.

Everything is created in the test database (agent_studio_v2) and in a disposable
copy of the AP ledger (ap_demo_test). Ids are fixed (uuid5), so the setup is
idempotent and teardown removes exactly what it made.
"""

import json
import os
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy.engine import make_url

PHASE0 = Path(__file__).resolve().parent
BACKEND = PHASE0.parent
REPO = BACKEND.parent
# The suites moved to backend/evals/suites (Phase 1a WS6): one folder per agent, holding its
# frozen fixture (agent.json), its cases (cases.json), its files and answer keys.
DATA = BACKEND / "evals" / "suites"
SAMPLES_BANK = REPO / "samples" / "finance-agents" / "bank-reconciliation"

TEST_DB = "agent_studio_v2"  # the only application database this package writes to
LEDGER_SOURCE = "ap_demo"  # read only: copied, never changed
LEDGER_DB = "ap_demo_test"  # the disposable copy agent B works on

_NS = uuid.uuid5(uuid.NAMESPACE_URL, "agent-studio/phase0")


def fixed_id(name: str) -> str:
    return str(uuid.uuid5(_NS, name))


ORG_ID = fixed_id("org")
ORG_NAME = "Phase 0 Lighthouse"
OWNER_ID = fixed_id("user/owner")
OWNER_EMAIL = "phase0-owner@example.test"
OWNER_NAME = "Phase 0 Owner"
GEMINI_CONNECTION_ID = fixed_id("connection/gemini")
LEDGER_CONNECTION_ID = fixed_id("connection/ap-ledger")
LEDGER_CONNECTION_NAME = "AP Ledger (ap_demo_test)"

# The three lighthouse agents: fixture file (data/agents/<key>.json) and eval file
# (evals/<key>.json). The fixture is a frozen copy of the published version chosen in
# Phase 0, so the cases grade a fixed spec even if the original is edited later.
AGENTS = {
    "trial_balance": {"letter": "A", "source_id": "fc51b808-dc50-4986-9ed6-7b5dea429b76", "source_version": 1},
    # The test copy runs on Gemini Pro (decided 2026-12-04 after Flash's Phase 0 results);
    # the original agent keeps Flash. Pro works more thoroughly and ran out of the spec's
    # 22 steps on B01 and B05 before writing anything, so the copy has 40.
    "ap_duplicate": {
        "letter": "B",
        "source_id": "aba79876-fb4e-412e-9c3d-85670116ce18",
        "source_version": 3,
        "model": "gemini-2.5-pro",
        "maxSteps": 40,
    },
    "bank_rec": {"letter": "C", "source_id": "85b5e1f1-1cbb-4281-b524-6b9fc9f6f3ae", "source_version": 1},
}


# Spike 1: agents that also get a twin on the ADK runtime (the same published spec, with
# runtime "adk"), so the same cases run on both runtimes.
ADK_TWINS = ("trial_balance", "ap_duplicate")


def agent_id(key: str, runtime: str = "classic") -> str:
    return fixed_id(f"agent/{key}") if runtime == "classic" else fixed_id(f"agent/{key}/{runtime}")


def skill_id(key: str) -> str:
    return fixed_id(f"skill/{key}")


def agent_fixture(key: str) -> Path:
    return DATA / key / "agent.json"


def cases_file(key: str) -> Path:
    return DATA / key / "cases.json"


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: Any) -> None:
    """Pretty JSON, UTF-8, LF line endings (the repository rule), ending with a newline."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def _env_file_value(name: str) -> str | None:
    env = BACKEND / ".env"
    if not env.exists():
        return None
    for line in env.read_text(encoding="utf-8").splitlines():
        if line.startswith(f"{name}="):
            return line.split("=", 1)[1].strip().strip('"')
    return None


def setting(name: str) -> str | None:
    """An environment variable, else its value in backend/.env (as the tests read it)."""
    return os.environ.get(name) or _env_file_value(name)


def test_database_url() -> str:
    """TEST_DATABASE_URL, refusing anything that is not the test database."""
    url = setting("TEST_DATABASE_URL")
    if not url:
        raise SystemExit("Set TEST_DATABASE_URL (the agent_studio_v2 test database).")
    if make_url(url).database != TEST_DB:
        raise SystemExit(f"TEST_DATABASE_URL must point at {TEST_DB}; it points elsewhere. Nothing was done.")
    return url


def server_dsn(url: str, database: str) -> str:
    """A plain postgresql:// DSN (asyncpg) for another database on the same server."""
    if database not in ("postgres", LEDGER_SOURCE, LEDGER_DB, TEST_DB):
        raise ValueError(f"unexpected database {database}")
    return make_url(url).set(drivername="postgresql", database=database).render_as_string(hide_password=False)
