"""The ADK pin and the packages held back for it (ADR-001 amendment; phase-1a-plan.md WS1/WS2).

The installed environment must match pyproject.toml: google-adk exactly at its pin, and every
held package within its constraint. A failure means the environment drifted from the lock, or a
hold was changed without the upgrade procedure in backend/README.md."""

import tomllib
from importlib.metadata import version
from pathlib import Path

from packaging.requirements import Requirement

PYPROJECT = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8"))
PROCEDURE = "See 'Upgrading ADK' in backend/README.md."


def test_adk_is_installed_at_its_exact_pin():
    [pin] = [Requirement(d) for d in PYPROJECT["project"]["dependencies"] if d.startswith("google-adk")]
    assert str(pin.specifier).startswith("=="), f"google-adk must be pinned exactly. {PROCEDURE}"
    assert version("google-adk") in pin.specifier, f"google-adk {version('google-adk')} is not {pin}. {PROCEDURE}"


def test_every_held_package_is_within_its_hold():
    holds = [Requirement(c) for c in PYPROJECT["tool"]["uv"]["constraint-dependencies"]]
    assert {h.name for h in holds} >= {"websockets", "tenacity", "opentelemetry-api", "opentelemetry-sdk"}
    for h in holds:
        assert version(h.name) in h.specifier, f"{h.name} {version(h.name)} is outside its hold {h}. {PROCEDURE}"
