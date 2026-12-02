"""The Python exporter builds exactly the packages the Next.js app does.

fixtures/export_vectors.json holds what src/lib/agent-exporter.ts itself produced
(fixtures/make_export_vectors.mjs) for awkward agents (every action, unknown ones,
odd names, missing fields) on every target and runtime: each file's SHA-256 and
the rest of the bundle as is.
"""

import hashlib
import io
import json
import re
import zipfile
from pathlib import Path

import pytest

from app.export.bundle import create_export_zip, generate_export_bundle
from app.export.js import stringify

V = json.loads((Path(__file__).parent / "fixtures" / "export_vectors.json").read_text(encoding="utf-8"))


def build(case: dict, token: str | None = None) -> dict:
    a = V["agents"][case["agent"]]
    return generate_export_bundle(
        spec=a["spec"],
        agent_name=a["name"],
        version=a["version"],
        target=case["target"],
        runtime=case["runtime"],
        skills=a["skills"],
        skills_withheld=case["withheld"],
        connections=V["connections"],
        token=token,
    )


def digest(path: str, content: str) -> str:
    if path == ".env.example":
        content = re.sub(r"^AGENT_API_TOKEN=.*$", "AGENT_API_TOKEN=<token>", content, count=1, flags=re.M)
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


@pytest.mark.parametrize(
    "case",
    V["cases"],
    ids=lambda c: f"{c['agent']}-{c['target']}-{c['runtime']}{'-withheld' if c['withheld'] else ''}",
)
def test_bundle_matches_nextjs(case):
    got = json.loads(stringify(build(case)))  # as the API sends it
    want = case["bundle"]
    files = [
        {
            "path": f["path"],
            "language": f["language"],
            "description": f["description"],
            "sha256": digest(f["path"], f["content"]),
        }
        for f in got.pop("files")
    ]
    assert [f["path"] for f in files] == [f["path"] for f in want["files"]]
    for mine, theirs in zip(files, want["files"], strict=True):
        assert mine == theirs, f"{mine['path']} differs"
    assert got == {k: v for k, v in want.items() if k != "files"}


def test_each_download_gets_its_own_token():
    case = V["cases"][0]
    tokens = set()
    for _ in range(3):
        env = next(f["content"] for f in build(case)["files"] if f["path"] == ".env.example")
        tokens.add(re.search(r"^AGENT_API_TOKEN=([0-9a-f]{48})$", env, re.M).group(1))
    assert len(tokens) == 3


def test_zip_has_one_folder_and_an_executable_deploy_script():
    case = next(c for c in V["cases"] if c["agent"] == "everything" and c["target"] == "aws")
    bundle = build(case, token="t" * 48)
    z = zipfile.ZipFile(io.BytesIO(create_export_zip(bundle)))
    names = z.namelist()
    assert all(n.startswith("invoice-matcher-aws/") for n in names)
    assert len(names) == len(bundle["files"])
    info = z.getinfo("invoice-matcher-aws/deploy.sh")
    assert (info.external_attr >> 16) & 0o777 == 0o755
    readme = z.read("invoice-matcher-aws/README.md").decode()
    assert readme == next(f["content"] for f in bundle["files"] if f["path"] == "README.md")
