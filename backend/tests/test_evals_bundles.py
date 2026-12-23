"""The generic gate: every exported evaluation case in evals/bundles/ is replayed on both
runtimes, with nothing contacted, and must pass its own checks. Export a case from an agent's
Evals tab (Export for CI) and add the file there; no code is needed. Runs in the `evals` CI
job, beside the replay gate over the lighthouse agents (tests/test_evals_replay.py)."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.engine.context import Deps
from app.evals import bundle
from app.evals.runner import start_batch
from tests.conftest import Seed, make_settings, needs_db

BUNDLES = Path(__file__).resolve().parents[1] / "evals" / "bundles"
FILES = sorted(BUNDLES.glob("*.json"))

pytestmark = [needs_db, pytest.mark.evals]


def _refuse(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"A recorded evaluation contacted {request.url}")


async def replay(seed: Seed, tmp_path: Path, exported: dict[str, Any], runtime: str) -> dict[str, Any]:
    """The bundle's one result, replayed in a workspace of its own."""
    person = await seed.person("Gate")
    user = {"id": person["id"], "name": "Gate", "org_id": person["org"]}
    async with httpx.AsyncClient(transport=httpx.MockTransport(_refuse)) as http:
        settings = make_settings(
            adk_runtime_enabled=True,
            allow_private_model_urls=True,
            storage_dir=str(tmp_path / "storage"),
            # As when it was recorded: marked text is asked about differently.
            mark_untrusted_output=exported.get("marks", False),
        )
        deps = Deps(async_sessionmaker(seed.engine, expire_on_commit=False), http, settings)
        agent, _case = await bundle.load(deps, user, exported)
        batch = await start_batch(
            deps, user, agent, mode="recorded", variants=[{"version": 1, "runtime": runtime}], wait=True
        )
        [r] = await seed.sql("select status, reason, checks from eval_results where batch_id::text = :b", b=batch)
    return {"status": r[0], "reason": r[1], "checks": r[2]}


@pytest.mark.parametrize("runtime", ["classic", "adk"])
@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
async def test_an_exported_case_still_passes(seed, tmp_path, path, runtime):
    result = await replay(seed, tmp_path, json.loads(path.read_text(encoding="utf-8")), runtime)
    assert result["status"] == "passed", result["reason"]


def test_there_is_at_least_one_bundle_so_the_gate_is_not_empty():
    assert FILES
