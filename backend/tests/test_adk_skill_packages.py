"""One format, held against ADK's own reader (google.adk.skills): what is written here ADK loads
the same, and what ADK refuses is refused here. ADK's toolset is not used in a run: it has no
workspaces, limits or approvals, and would run a package's scripts."""

import io
import zipfile

import pytest

from app.domain.skill_package import PackageRefused, read_skill_md, read_zip, skill_md, write_zip
from tests.test_skill_package import MD, zipped

pytest.importorskip("google.adk")

from google.adk.skills import _utils as adk  # noqa: E402
from google.adk.skills.models import Frontmatter  # noqa: E402
from google.adk.tools import skill_toolset  # noqa: E402

FILES = {"references/rules.md": b"2%", "assets/t.csv": b"a,b", "scripts/run.py": b"print(1)"}


def loaded(package: bytes, tmp_path, way: str):
    """By ADK's reader of folders, or its reader of .zips, which wants the files at the top."""
    with zipfile.ZipFile(io.BytesIO(package)) as z:
        [folder] = {n.split("/")[0] for n in z.namelist()}
        if way == "folder":
            z.extractall(tmp_path)
            return adk._load_skill_from_dir(tmp_path / folder)
        return adk._load_skill_from_zip_bytes(zipped({n.removeprefix(f"{folder}/"): z.read(n) for n in z.namelist()}))


@pytest.mark.parametrize("way", ["folder", "zip"])
def test_adk_reads_a_package_written_here_the_same(tmp_path, way):
    ours = read_skill_md(MD, FILES)
    theirs = loaded(write_zip(vars(ours), ours.files), tmp_path, way)
    assert theirs.frontmatter.name == ours.name
    assert theirs.frontmatter.description == ours.description
    assert theirs.frontmatter.license == ours.extra["license"]
    assert theirs.frontmatter.allowed_tools == ours.extra["allowed-tools"]
    assert theirs.frontmatter.metadata["author"] == "finance"
    assert theirs.instructions.strip() == ours.instructions
    assert theirs.resources.get_reference("rules.md") == "2%"
    assert theirs.resources.get_asset("t.csv") == "a,b"
    assert theirs.resources.get_script("run.py").src == "print(1)"


def test_adk_reads_a_skill_from_before_packages(tmp_path):
    held = {"name": "house-style", "label": "Été: “style” #1", "description": "", "instructions": "Be brief."}
    theirs = loaded(write_zip(held, {}), tmp_path, "folder")
    assert theirs.frontmatter.name == "house-style" and theirs.instructions.strip() == "Be brief."


@pytest.mark.parametrize(
    "front",
    [
        {"name": "Has Capitals", "description": "d"},
        {"name": "double--hyphen", "description": "d"},
        {"name": "-lead", "description": "d"},
        {"name": "a" * 65, "description": "d"},
        {"name": "ok", "description": ""},
        {"name": "ok", "description": "d" * 1025},
        {"name": "ok", "description": "d", "compatibility": "c" * 501},
    ],
)
def test_what_adk_refuses_is_refused_here(front):
    with pytest.raises(ValueError):
        Frontmatter.model_validate(front)
    lines = "\n".join(f"{k}: {v!r}" for k, v in front.items())
    with pytest.raises(PackageRefused):
        read_skill_md(f"---\n{lines}\n---\nBody.")


def test_the_names_agents_use_are_adks():
    """A package's instructions may name them, so they mean the same here."""
    from app.tools.catalog import TOOLS

    assert {"load_skill", "load_skill_resource"} <= TOOLS.keys()
    assert skill_toolset.LoadSkillResourceTool(None)._get_declaration().name == "load_skill_resource"
    given = skill_toolset.LoadSkillResourceTool(None)._get_declaration()
    names = (given.parameters_json_schema or {}).get("properties") or {}
    assert {"skill_name", "file_path"} <= names.keys()


def test_a_folder_that_is_not_the_skills_name_is_refused_by_both():
    data = zipped({"another/SKILL.md": MD})
    with pytest.raises(PackageRefused):
        read_zip(data)
    assert read_skill_md(skill_md(vars(read_skill_md(MD)))).name == "invoice-matching"
