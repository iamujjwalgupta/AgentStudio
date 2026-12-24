"""The ADK pin and the packages held back for it (ADR-001 amendment; phase-1a-plan.md WS1/WS2).

The installed environment must match pyproject.toml: google-adk exactly at its pin, and every
held package within its constraint. A failure means the environment drifted from the lock, or a
hold was changed without the upgrade procedure in backend/README.md."""

import ast
import sys
import tomllib
from importlib.metadata import packages_distributions, version
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

PYPROJECT_DIR = Path(__file__).parents[1]
PYPROJECT = tomllib.loads((PYPROJECT_DIR / "pyproject.toml").read_text(encoding="utf-8"))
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


def test_everything_the_app_imports_is_declared():
    """A package that only came along with another vanishes when that one goes: the traces' OTLP exporter
    was here only because Langfuse was."""
    declared = {canonicalize_name(Requirement(d).name) for d in PYPROJECT["project"]["dependencies"]}
    provides = packages_distributions()
    missing = {}
    for file in (PYPROJECT_DIR / "app").rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                modules = [node.module]
            else:
                continue
            for module in modules:
                top = module.split(".")[0]
                if top in sys.stdlib_module_names or top == "app":
                    continue
                if top == "google":  # ADK and the model library it pins
                    packages = {"google-adk"}
                elif module.startswith("opentelemetry.exporter."):
                    packages = {"opentelemetry-exporter-otlp-proto-http"}
                elif module.startswith("opentelemetry.sdk"):
                    packages = {"opentelemetry-sdk"}
                elif top == "opentelemetry":
                    packages = {"opentelemetry-api"}
                else:
                    packages = {canonicalize_name(p) for p in provides.get(top, [])}
                if not packages & declared:
                    missing[module] = file.name
    assert missing == {}
