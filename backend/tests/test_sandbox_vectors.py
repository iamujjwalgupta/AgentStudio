"""The Sandbox's logic does exactly what the Next.js code does, on answers recorded from
that code by tests/fixtures/make_sandbox_vectors.mjs: JSON.parse and its messages; what
each code reader makes of every example under every framework and language, of agents
Agent Studio exported, and of awkward hand-written code (errors included); the suggested
action for imported tools; sample tool results; framework detection; and one step of a
test against a scripted Gemini (the request sent, usage recorded, the answer)."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.export.bundle import generate_export_bundle
from app.sandbox import bench
from app.sandbox.bench import detect_framework, parse_any, sample_result, suggest_tool
from app.sandbox.js import clean, json_parse

V = json.loads((Path(__file__).parent / "fixtures" / "sandbox_vectors.json").read_text(encoding="utf-8"))


def outcome(f: Any) -> dict[str, Any]:
    try:
        return {"ok": clean(f())}
    except Exception as e:  # noqa: BLE001 - errors are part of what is compared
        return {"error": str(e)}


def want(v: dict[str, Any]) -> dict[str, Any]:
    return {k: v[k] for k in ("ok", "error") if k in v}


def parsed(code: str, framework: Any = None, language: Any = None) -> dict[str, Any]:
    agent = parse_any(code, framework, language)
    return {"agent": agent, "suggestions": [suggest_tool(t) for t in agent["tools"]]}


@pytest.mark.parametrize("v", V["json"], ids=lambda v: ascii(v["input"])[:40])
def test_json_parse_matches_v8(v):
    assert outcome(lambda: json_parse(v["input"])) == want(v)


@pytest.mark.parametrize("v", V["parses"], ids=lambda v: v["label"])
def test_reading_code_matches_nextjs(v):
    assert outcome(lambda: parsed(v["code"], v["framework"], v["language"])) == want(v)


def _exported_files() -> list[dict[str, Any]]:
    """The code files of the agents exported for the vectors, in the same order."""
    out, seen = [], set()
    for a in V["exportedAgents"].values():
        for target in ("gcp", "aws", "azure", "docker", "python"):
            for runtime in ("container", "serverless"):
                b = generate_export_bundle(
                    spec=a["spec"], agent_name=a["name"], version=2, target=target, runtime=runtime,
                    skills=[], skills_withheld=False, connections=[], token="t",
                )  # fmt: skip
                for f in b["files"]:
                    path, content = f["path"], f["content"]
                    if not path.endswith((".py", ".ts", ".mjs", ".js", ".json")) or path == "package.json":
                        continue
                    if content in seen:
                        continue
                    seen.add(content)
                    out.extend({"path": path, "content": content, "framework": fw} for fw in ("auto", "adk"))
    return out


def test_reading_exported_agents_matches_nextjs():
    files = _exported_files()
    assert [(f["path"], f["framework"]) for f in files] == [(v["path"], v["framework"]) for v in V["exported"]]
    for f, v in zip(files, V["exported"], strict=True):
        assert outcome(lambda f=f: parsed(f["content"], f["framework"])) == want(v), f["path"]


@pytest.mark.parametrize("v", V["suggestions"], ids=lambda v: v["tool"]["name"] + "|" + v["tool"]["description"])
def test_suggested_actions_match_nextjs(v):
    assert suggest_tool(v["tool"]) == v["out"]


@pytest.mark.parametrize("v", V["samples"], ids=lambda v: f"{v['name']}|{json.dumps(v['input'])}")
def test_sample_results_match_nextjs(v):
    out = sample_result(v["name"], v["input"])
    if isinstance(out, dict) and isinstance(out.get("sent_at"), str):
        out = {**out, "sent_at": "<now>"}
    assert out == v["out"]
    assert json.dumps(out) == json.dumps(v["out"])  # whole numbers stay whole


def test_framework_detection_matches_nextjs():
    assert [detect_framework(d["code"]) for d in V["detections"]] == [d["out"] for d in V["detections"]]


class _Session:
    """Answers the one query the bench makes (the workspace's Gemini connection)."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    async def execute(self, *_: Any, **__: Any) -> Any:
        rows = [SimpleNamespace(**r) for r in self.rows]
        return SimpleNamespace(first=lambda: rows[0] if rows else None)


@pytest.mark.parametrize("v", V["bench"], ids=lambda v: v["name"])
async def test_a_test_step_matches_nextjs(v, monkeypatch):
    calls: list[list[Any]] = []

    async def limits(session, secret, org_id, provider, agent_id):
        calls.append(["limits", org_id, provider])
        if v["limit"]:
            raise RuntimeError(v["limit"])

    async def usage(session, secret, meter, provider, model, u):
        calls.append(["usage", {"orgId": meter.org_id, "feature": meter.feature, "userId": meter.user_id}, provider,
                      model, {"input": u.input, "output": u.output, "cacheRead": u.cache_read}])  # fmt: skip

    monkeypatch.setattr(bench, "assert_within_limits", limits)
    monkeypatch.setattr(bench, "record_usage", usage)
    monkeypatch.setattr(bench, "decrypt", lambda blob, secret: "dec:" + blob)
    sent: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        sent.append(
            {
                "url": str(req.url),
                "method": req.method,
                "headers": {
                    "Content-Type": req.headers["content-type"],
                    "x-goog-api-key": req.headers["x-goog-api-key"],
                },
                "body": json.loads(req.content),
            }
        )
        r = v["reply"]
        return httpx.Response(r.get("status", 200), content=r["text"] if "text" in r else json.dumps(r.get("json", {})))

    session = _Session(v["rows"])
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        try:
            s = await bench.bench_step(
                session, http, secret="s", server_key=v["env"], org_id="org-1", user_id="user-1", engine="gemini",
                agent={"name": "Order support", "purpose": "Help with orders.",
                       "instruction": "Look up the order first.",
                       "steps": ["Find the order", "Decide"]},
                tools=v["tools"], transcript=v["transcript"],
            )  # fmt: skip
            s["calls"] = [
                {
                    **c,
                    "id": f"<id{i}>",
                    "sample": {**c["sample"], "sent_at": "<now>"} if "sent_at" in c["sample"] else c["sample"],
                }
                for i, c in enumerate(s["calls"])
            ]
            got: dict[str, Any] = {"ok": clean(s)}
        except Exception as e:  # noqa: BLE001
            got = {"error": str(e)}
        engines = await bench.available_engines(session, "s", v["env"], "org-1")

    assert sent == v["requests"]
    assert calls == v["calls"]
    assert got == want(v)
    assert engines == v["engines"]
