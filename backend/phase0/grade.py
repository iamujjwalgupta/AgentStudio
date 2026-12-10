"""The Phase 0 lighthouse workspace's view of the grader, which moved to evals/grade.py
(Phase 1a WS6). Kept so the Phase 0 scripts run until teardown (R15).

    uv run python -m phase0.grade --run <run id> --case B01 [--json out.json]
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from evals.grade import Record, find_case, report, show
from evals.grade import gather as _gather
from phase0.lighthouse import LEDGER_DB, ORG_ID, server_dsn, test_database_url

__all__ = ["Record", "find_case", "gather", "grade_run", "show"]


async def gather(run_id: str, ledger: bool) -> Record:
    url = test_database_url()
    engine = create_async_engine(url)
    try:
        return await _gather(engine, get_settings(), run_id, server_dsn(url, LEDGER_DB) if ledger else None, ORG_ID)
    finally:
        await engine.dispose()


async def grade_run(run_id: str, case_id: str) -> dict[str, Any]:
    suite, case = find_case(case_id)
    return report(case, await gather(run_id, ledger=suite == "ap_duplicate"))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--run", required=True)
    p.add_argument("--case", required=True)
    p.add_argument("--json", type=Path, help="also write the report here")
    a = p.parse_args()
    out = asyncio.run(grade_run(a.run, a.case))
    show(out)
    if a.json:
        a.json.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    sys.exit(0 if out["passed"] else 1)


if __name__ == "__main__":
    main()
