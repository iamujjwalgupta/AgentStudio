# ruff: noqa: F811 - pytest fixtures imported from other tests
"""Skill packages on a real database: importing (checked first, over an existing one, by whom),
versions (every change, one made by the Next.js app too, and going back), files, taking a package
out, what an agent is given on both runtimes, and the copies that leave with an agent."""

import ast
import asyncio
import json
import re
import shutil
import subprocess

import pytest

from app.domain.skill_package import read_zip
from app.engine.context import ToolContext
from app.export.bundle import RUNTIMES
from app.repositories.skill_versions import record
from app.repositories.skills import skills_for
from app.tools.actions_basic import load_skill, load_skill_resource
from tests.conftest import PASSWORD, needs_db
from tests.test_engine_action_log import Model
from tests.test_engine_action_log import ws as engine_ws  # noqa: F401 - fixture
from tests.test_figures import call, no_waiting, say  # noqa: F401 - an autouse fixture
from tests.test_skill_package import MD, zipped
from tests.test_skills import audit, ws  # noqa: F401 - fixture

pytestmark = needs_db

RULES = "Tolerance is 2%, or 50 dollars, whichever is less."
FILES = {"references/rules.md": RULES, "assets/seal.bin": b"\xff\x00\x01", "scripts/match.py": "print('never run')"}
PACK = {"SKILL.md": MD, **FILES}


async def bring(client, files: dict | bytes = PACK, name="skill.zip", **form):
    data = files if isinstance(files, bytes) else zipped(files)
    return await client.post("/api/skills/import", files={"file": (name, data)}, data=form)


async def test_a_package_is_checked_then_imported_and_taken_out_the_same(ws, seed):
    org = ws["ann"]["org"]
    async with ws["as"](ws["bob"]) as client:
        looked = (await bring(client, check="1")).json()
        assert await seed.sql("select 1 from skills where org_id = cast(:o as uuid)", o=org) == [], "only looked at"
        r = await bring(client)
        assert r.status_code == 200, r.text
        sid = r.json()["skill"]["id"]
        found = (await client.get(f"/api/skills/{sid}")).json()
        listed = (await client.get("/api/skills")).json()["skills"]
        read = (await client.get(f"/api/skills/{sid}/file", params={"path": "references/rules.md"})).json()
        binary = (await client.get(f"/api/skills/{sid}/file", params={"path": "assets/seal.bin"})).json()
        nothing = await client.get(f"/api/skills/{sid}/file", params={"path": "../secrets"})
        # Taking a copy out is for admins, or by request, as before.
        copies = [
            await client.get(f"/api/skills/{sid}/package"),
            await client.get(f"/api/skills/{sid}/file", params={"path": "references/rules.md", "download": "true"}),
        ]
    async with ws["as"](ws["ada"]) as client:
        out = await client.get(f"/api/skills/{sid}/package")
        raw = await client.get(f"/api/skills/{sid}/file", params={"path": "assets/seal.bin", "download": "true"})
    assert looked["name"] == "invoice-matching" and looked["existing"] is None
    assert [f["path"] for f in looked["files"]] == sorted(FILES)
    assert any("never run" in c for c in looked["concerns"])
    assert found["skill"]["version"] == 1 and found["extra"]["license"] == "Apache-2.0"
    assert [(v["version"], v["note"], v["author"], v["files"]) for v in found["versions"]] == [
        (1, "Imported", "Bob", 3)
    ]
    assert [(s["version"], s["files"]) for s in listed] == [(1, 3)]
    assert read["text"] == RULES and binary["text"] is None
    assert nothing.status_code == 404 and [c.status_code for c in copies] == [403, 403]
    assert out.headers["content-type"] == "application/zip"
    back, sent = read_zip(out.content), read_zip(zipped(PACK))
    assert vars(back) == vars(sent)
    assert raw.content == b"\xff\x00\x01"
    assert (
        raw.headers["content-type"] == "application/octet-stream" and "attachment" in raw.headers["content-disposition"]
    )
    [entry] = await audit(seed, org, "Imported skill")
    assert entry.detail == {"name": "invoice-matching", "label": "Invoice matching", "files": 3}


async def test_an_import_never_writes_over_a_skill_unless_an_admin_says_so(ws, seed):
    async with ws["as"](ws["bob"]) as client:
        sid = (await bring(client)).json()["skill"]["id"]
        looked = (await bring(client, check="1")).json()
        again = await bring(client)
        forced = await bring(client, replace="1")
    newer = {"SKILL.md": MD.replace("does not match", "is new"), "references/rules.md": "3%"}
    async with ws["as"](ws["ada"]) as client:
        r = await bring(client, newer, replace="1")
        found = (await client.get(f"/api/skills/{sid}")).json()
        bad = [
            await bring(client, b"PK nonsense"),
            await bring(client, b"x", name="skill.exe"),
            await bring(client, b"\xff\xfe", name="SKILL.md"),
            await client.post("/api/skills/import", data={"check": "1"}),
            await bring(client, b"PK" + b"0" * (11 * 1024 * 1024)),
        ]
        alone = await bring(client, MD.replace("invoice-matching", "on-its-own").encode(), name="SKILL.md")
    assert looked["existing"]["id"] == sid and looked["canReplace"] is False
    assert again.status_code == 409 and forced.status_code == 403
    assert r.status_code == 200 and r.json()["replaced"] is True
    assert found["skill"]["version"] == 2 and "is new" in found["skill"]["instructions"]
    assert [f["path"] for f in found["files"]] == ["references/rules.md"]
    assert [b.status_code for b in bad] == [400, 400, 400, 400, 413]
    assert alone.status_code == 200


async def test_every_change_is_a_version_and_any_can_be_brought_back(ws, seed):
    org = ws["ann"]["org"]
    async with ws["as"](ws["ada"]) as client:
        sid = (await bring(client)).json()["skill"]["id"]
        at = f"/api/skills/{sid}"
        await client.patch(at, json={"instructions": "Second.", "note": "Shorter"})
        await client.patch(at, json={"instructions": "Second."})  # nothing changed: no version
        added = await client.post(
            f"{at}/files",
            files=[("files", ("eu.md", b"EU")), ("files", ("us.md", b"US"))],
            data={"folder": "references"},
        )
        out_of_place = await client.post(f"{at}/files", files={"files": ("x", b"1")}, data={"folder": "../etc"})
        removed = await client.delete(f"{at}/files", params={"path": "references/rules.md"})
        no_such = await client.delete(f"{at}/files", params={"path": "references/rules.md"})
        # The Next.js app writes the row, and knows nothing of versions.
        await seed.sql("update skills set instructions = 'Elsewhere.' where id = cast(:s as uuid)", s=sid)
        first = (await client.get(f"{at}/versions/1")).json()["version"]
        old_file = (await client.get(f"{at}/file", params={"path": "references/rules.md", "version": 1})).json()
        old_zip = read_zip((await client.get(f"{at}/package", params={"version": 1})).content)
        back = await client.post(f"{at}/versions/1/restore")
        none = await client.post(f"{at}/versions/99/restore")
        found = (await client.get(at)).json()
    async with ws["as"](ws["bob"]) as client:
        refused = [
            await client.post(f"{at}/versions/2/restore"),
            await client.post(f"{at}/files", files={"files": ("x", b"1")}),
            await client.delete(f"{at}/files", params={"path": "assets/seal.bin"}),
        ]
        assert (await client.get(f"{at}/versions/2")).json()["version"]["instructions"] == "Second."
    assert added.json() == {"version": 3} and removed.json() == {"version": 4}
    assert out_of_place.status_code == 400 and no_such.status_code == 404
    assert first["instructions"].startswith("# Matching") and old_file["text"] == RULES
    assert old_zip.files["references/rules.md"].decode() == RULES
    assert back.status_code == 200 and none.status_code == 404
    assert [r.status_code for r in refused] == [403, 403, 403]
    assert [(v["version"], v["note"]) for v in reversed(found["versions"])] == [
        (1, "Imported"),
        (2, "Shorter"),
        (3, "Added references/eu.md, added references/us.md"),
        (4, "Removed references/rules.md"),
        (5, "Changed outside the version history"),
        (6, "Version 1 brought back"),
    ]
    assert found["skill"]["instructions"] == first["instructions"]
    assert [f["path"] for f in found["files"]] == sorted(FILES)
    # One content however many versions hold it; none once the skill is gone.
    [(held,)] = await seed.sql("select count(*) from skill_blobs where org_id = cast(:o as uuid)", o=org)
    assert held == 5
    async with ws["as"](ws["ada"]) as client:
        assert (await client.request("DELETE", at, json={"password": PASSWORD})).status_code == 200
    for table in ("skill_blobs", "skill_versions"):
        assert await seed.sql(f"select 1 from {table} where org_id = cast(:o as uuid)", o=org) == []


async def test_a_skill_from_before_versions_keeps_what_it_was(ws, seed):
    """A row with no version (written by the Next.js app): what it was becomes version 1 before
    anything is changed."""
    sid = await seed.skill(ws["ann"]["org"], "House style")
    await seed.sql("update skills set instructions = 'As it was.' where id = cast(:s as uuid)", s=sid)
    async with ws["as"](ws["ada"]) as client:
        await client.patch(f"/api/skills/{sid}", json={"instructions": "New."})
        found = (await client.get(f"/api/skills/{sid}")).json()
        first = (await client.get(f"/api/skills/{sid}/versions/1")).json()["version"]
    assert [v["version"] for v in found["versions"]] == [2, 1]
    assert first["instructions"] == "As it was."


async def test_a_package_is_its_workspaces_alone(ws, seed):
    async with ws["as"](ws["ada"]) as client:
        sid = (await bring(client)).json()["skill"]["id"]
    zoe = await seed.person("Zoe")
    async with ws["as"](zoe) as client:
        at = f"/api/skills/{sid}"
        answers = [
            await client.get(at),
            await client.get(f"{at}/package"),
            await client.get(f"{at}/versions/1"),
            await client.get(f"{at}/file", params={"path": "references/rules.md"}),
            await client.post(f"{at}/versions/1/restore"),
            await client.post(f"{at}/files", files={"files": ("x", b"1")}),
            await client.delete(f"{at}/files", params={"path": "references/rules.md"}),
            await client.get("/api/skills/not-an-id/package"),
        ]
        # The same skill there is another skill.
        assert (await bring(client)).status_code == 200
    assert [a.status_code for a in answers] == [404] * 8


async def test_an_approved_copy_of_a_skill_with_files_is_the_package(ws, seed):
    async with ws["as"](ws["bob"]) as client:
        sid = (await bring(client)).json()["skill"]["id"]
        await client.post(f"/api/skills/{sid}/download-request", json={"reason": "To work offline on it."})
    [(rid,)] = await seed.sql(
        "select id::text from skill_download_requests where org_id = cast(:o as uuid)", o=ws["ann"]["org"]
    )
    async with ws["as"](ws["ada"]) as client:
        decided = await client.post(f"/api/skill-downloads/{rid}", json={"decision": "approved"})
        assert decided.status_code == 200, decided.text
        # What was asked for is what is given, whatever happens to the skill meanwhile.
        await client.delete(f"/api/skills/{sid}/files", params={"path": "references/rules.md"})
        gone = await client.request("DELETE", f"/api/skills/{sid}", json={"password": PASSWORD})
        assert gone.status_code == 200, gone.text
    async with ws["as"](ws["bob"]) as client:
        r = await client.get(f"/api/skill-downloads/{rid}/file")
        twice = await client.get(f"/api/skill-downloads/{rid}/file")
    assert r.status_code == 200, r.text
    assert read_zip(r.content).files["references/rules.md"].decode() == RULES
    assert twice.status_code != 200


# --- what agents are given --------------------------------------------------------------------


async def skill_of(engine_ws, files: dict[str, bytes] | None) -> str:
    seed, org = engine_ws["seed"], engine_ws["ann"]["org"]
    sid = await seed.skill(org, "House style")
    await seed.sql("update skills set instructions = 'Read references/tone.md.' where id = cast(:s as uuid)", s=sid)
    if files is not None:
        async with engine_ws["deps"](Model()).session() as s:
            await record(s, org, sid, None, files=files)
            await s.commit()
    return sid


def agent(sid: str, runtime: str) -> dict:
    return {
        "name": "Styler",
        "runtime": runtime,
        "steps": ["Answer."],
        "sources": [],
        "tools": [{"id": "write_file", "gate": "auto"}],
        "skills": [sid],
        "inputs": [],
        "output": {"format": "Short answer", "instructions": ""},
        "guardrails": {"maxSteps": 10},
    }


def offered(sent: dict) -> list[str]:
    return [d["name"] for t in sent["tools"] for d in t["functionDeclarations"]]


@pytest.mark.parametrize("runtime", ["classic", "adk"])
async def test_an_agent_reads_a_skill_in_three_steps(engine_ws, runtime):
    sid = await skill_of(engine_ws, {"references/tone.md": b"Plain words only.", "assets/a.bin": b"\xff"})
    model = Model(
        call(("load_skill", {"name": "house-style"})),
        call(("load_skill_resource", {"skill_name": "house-style", "file_path": "references/tone.md"})),
        say("Done."),
        say("Done."),
    )
    run = await engine_ws["start"](agent(sid, runtime), model, adk_runtime_enabled=True)
    row = await engine_ws["row"](run)
    assert row["status"] == "completed", row["error"]
    assert "load_skill_resource" in offered(model.sent[0])
    first = json.dumps(model.sent[0])
    assert "House style" in first and "Read references/tone.md." not in first and "Plain words" not in first
    opened = json.dumps(model.sent[1])
    assert "Read references/tone.md." in opened and "assets/a.bin" in opened and "Plain words" not in opened
    assert "Plain words only." in json.dumps(model.sent[2])


@pytest.mark.parametrize("runtime", ["classic", "adk"])
async def test_an_agent_whose_skills_have_no_files_is_as_before(engine_ws, runtime):
    sid = await skill_of(engine_ws, None)
    model = Model(call(("load_skill", {"name": "House Style"})), say("Done."), say("Done."))
    run = await engine_ws["start"](agent(sid, runtime), model, adk_runtime_enabled=True)
    assert (await engine_ws["row"](run))["status"] == "completed"
    assert "load_skill" in offered(model.sent[0]) and "load_skill_resource" not in json.dumps(model.sent[0])
    told = json.dumps(model.told(1))
    assert "Read references/tone.md." in told and "files" not in told


async def test_the_answers_for_files(engine_ws):
    long = "a" * 70_000
    sid = await skill_of(engine_ws, {"references/long.md": long.encode(), "assets/a.bin": b"\xff"})
    deps, org = engine_ws["deps"](Model()), engine_ws["ann"]["org"]
    async with deps.session() as s:
        skills = await skills_for(s, org, [sid])
    ctx = ToolContext(deps=deps, org_id=org, user_id="", connections={}, skills=skills)

    async def read(path: str, skill: str = "house-style"):
        return await load_skill_resource({"skill_name": skill, "file_path": path}, ctx)

    assert (await load_skill({"name": "house-style"}, ctx))["files"] == ["assets/a.bin", "references/long.md"]
    assert 60_000 <= len((await read("./references/long.md"))["content"]) < 61_000
    assert "not text (1 bytes)" in (await read("assets/a.bin"))["status"]
    for path in ("references/none.md", "../../etc/passwd", ""):
        with pytest.raises(RuntimeError, match="Its files: assets/a.bin, references/long.md"):
            await read(path)
    with pytest.raises(RuntimeError, match="house-style"):
        await read("assets/a.bin", "another-skill")
    # Another workspace's context finds nothing, whatever it holds in hand.
    other = ToolContext(
        deps=deps, org_id=(await engine_ws["seed"].person("Zoe"))["org"], user_id="", connections={}, skills=skills
    )
    with pytest.raises(RuntimeError, match="no longer there"):
        await load_skill_resource({"skill_name": "house-style", "file_path": "assets/a.bin"}, other)


# --- the copies that leave --------------------------------------------------------------------


@pytest.mark.parametrize("target", ["gcp", "aws"])
async def test_an_exported_agent_takes_the_files_that_are_text(ws, seed, target):
    """The exported agent reads them as the one here does; one whose skills have no files is as it
    always was (tests/test_export_bundle.py)."""
    async with ws["as"](ws["ada"]) as client:
        sid = (await bring(client)).json()["skill"]["id"]
        spec = {**agent(sid, "classic"), "name": "Matcher"}
        aid = await seed.agent(ws["ann"]["org"], "Matcher", spec=spec)
        got = {}
        for runtime in RUNTIMES:
            r = await client.get(
                f"/api/agents/{aid}/export", params={"runtime": runtime, "target": target, "format": "json"}
            )
            assert r.status_code == 200, r.text
            got[runtime] = {f["path"]: f["content"] for f in r.json()["bundle"]["files"]}
    async with ws["as"](ws["bob"]) as client:
        r = await client.get(f"/api/agents/{aid}/export", params={"format": "json"})
        assert "references/rules.md" not in r.text and RULES not in r.text, "withheld, with the instructions"
    ran = 0
    for files in got.values():
        assert files["skills/invoice-matching/references/rules.md"] == RULES
        assert "Not in this package, as they are not text: assets/seal.bin" in files["skills/invoice-matching.md"]
        for path, code in files.items():
            if path.endswith(".py") and "def load_skill(" in code:
                ran += 1
                tree = ast.parse(code)
                wanted = [
                    n
                    for n in tree.body
                    if (isinstance(n, ast.FunctionDef) and n.name == "load_skill")
                    or (isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") in ("SKILLS", "TOOLS"))
                ]
                space: dict = {"json": json}
                exec(compile(ast.Module(wanted, []), path, "exec"), space)  # noqa: S102 - our own export
                load = space["load_skill"]
                assert load({"name": "invoice-matching"})["files"] == ["references/rules.md", "scripts/match.py"]
                assert load({"name": "invoice-matching", "file": "references/rules.md"})["content"] == RULES
                assert "No such file" in load({"name": "invoice-matching", "file": "../x"})["error"]
                assert "file" in json.dumps(next(t for t in space["TOOLS"] if t["name"] == "load_skill"))
            elif "function loadSkill(" in code and shutil.which("node"):
                ran += 1
                start = code.index("function loadSkill(")
                function = code[start : code.index("\n}\n", start) + 3]
                skills = re.search(r"^(?:export )?const SKILLS = (.*?);\n\n?(?=\S)", code, re.M | re.S)
                assert skills, path
                script = (
                    f"const SKILLS = {skills[1]};\n{function}\n"
                    "const read = (file) => loadSkill({name: 'invoice-matching', file});"
                    "console.log(JSON.stringify("
                    "[read().files, read('references/rules.md').content, read('constructor').error]))"
                )
                done = await asyncio.to_thread(
                    subprocess.run, ["node", "-e", script], capture_output=True, text=True, check=True, timeout=30
                )
                listed, content, wrong = json.loads(done.stdout)
                assert listed == ["references/rules.md", "scripts/match.py"] and content == RULES
                assert wrong.startswith("No such file")
    assert ran, "an exported agent's own code was tried"
