"""The Sandbox's code readers: what an agent written for Google ADK, LangChain, OpenAI
Agents / Swarm or Palantir Foundry AIP does, read from its source (Python, TypeScript or
JSON) without running it. A port of src/lib/adk-parser.ts, langchain-parser.ts,
openai-parser.ts and foundry-parser.ts, kept close to them so the two can be compared
line by line; tests/test_sandbox_vectors.py checks every answer, error messages
included, against the Next.js code itself.

The readers take JSON values as JSON.parse gives them, so a field may hold anything;
where the Next.js code would fail on an odd value, this fails with the same message."""

import copy
import json
from pathlib import Path
from typing import Any

from app.export.js import UNDEFINED, or_, trim, truthy
from app.sandbox.js import (
    is_object,
    iterate,
    join,
    json_parse,
    len16,
    length,
    lower,
    match,
    opt,
    prop,
    replace,
    rx,
    split,
    string,
    test,
)

DATA = json.loads((Path(__file__).parent / "data.json").read_text(encoding="utf-8"))
SELECTABLE_TOOLS: list[dict[str, Any]] = DATA["tools"]
_BY_ID = {t["id"]: t for t in SELECTABLE_TOOLS}
_EMPTY_OBJECT_SCHEMA = {"type": "object", "properties": {}, "required": []}


def empty_spec() -> dict[str, Any]:
    return copy.deepcopy(DATA["emptySpec"])


def find_tool(tool_id: Any) -> dict[str, Any] | None:
    """SELECTABLE_TOOLS.find((st) => st.id === tool_id)."""
    return _BY_ID.get(tool_id) if isinstance(tool_id, str) else None


def _schema() -> dict[str, Any]:
    return copy.deepcopy(_EMPTY_OBJECT_SCHEMA)


def spread(v: Any) -> dict[str, Any]:
    """The keys {...v} copies."""
    if isinstance(v, dict):
        return dict(v)
    if isinstance(v, list):
        return {str(i): x for i, x in enumerate(v)}
    if isinstance(v, str):
        units = v.encode("utf-16-le", "surrogatepass")
        return {str(i): units[i * 2 : i * 2 + 2].decode("utf-16-le", "surrogatepass") for i in range(len(units) // 2)}
    return {}


def first_line(v: Any, expr: str) -> str:
    """v.split("\\n")[0]."""
    if not isinstance(v, str):
        _not_a_function(v, f"{expr}.split")
    return v.split("\n")[0]


def _not_a_function(v: Any, expr: str) -> None:
    if v is None or v is UNDEFINED:
        raise TypeError(
            f"Cannot read properties of {'null' if v is None else 'undefined'} (reading '{expr.rsplit('.', 1)[1]}')"
        )
    raise TypeError(f"{expr} is not a function")


def map_list(v: Any, expr: str) -> list[Any]:
    """v.map(...) needs a list."""
    if not isinstance(v, list):
        _not_a_function(v, f"{expr}.map")
    return v


def _steps_from(instruction: Any, marker: str) -> list[str]:
    if not isinstance(instruction, str):
        _not_a_function(instruction, "instruction.split")
    lines = [trim(line) for line in instruction.split("\n")]
    numbered: list[str] = []
    for line in (x for x in lines if x):
        m = match(rf"^({marker})\s+(.*)$", line)
        if m and len16(m.group(2)) > 10:
            numbered.append(trim(m.group(2)))
    return numbered


def _sentences(instruction: str) -> list[str]:
    parts = split(r"(?<=[.?!])\s+", replace(r"[\n\r]+", instruction, " ", "g"))
    return [s for s in (trim(p) for p in parts) if len16(s) > 15 and not test(r"^(you are|your role)", s, "i")]


def _text(name: Any, instruction: Any, tools: list[dict[str, Any]]) -> str:
    return f"{string(name)} {string(instruction)} {join([prop(t, 'name') for t in tools], ' ')}".lower()


def _dedupe(result: list[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[str] = set()
    out = []
    for item in result:
        if item["id"] not in seen:
            seen.add(item["id"])
            out.append(item)
    return out


def _original_spec(obj: Any) -> Any:
    """An Agent Studio spec carried in the JSON: under "spec", or the object itself."""
    spec = prop(obj, "spec")
    if truthy(spec) and is_object(spec) and truthy(or_(prop(spec, "tools"), prop(spec, "steps"), prop(spec, "brief"))):
        return spec
    if truthy(prop(obj, "tools")) and truthy(
        or_(prop(obj, "steps"), prop(obj, "purpose"), prop(obj, "brief"), prop(obj, "archetype"))
    ):
        return obj
    return UNDEFINED


def _guarded(extra: str, orig: Any) -> dict[str, Any]:
    return {
        "maxSteps": 12,
        "requireCitations": True,
        "escalateOnAmbiguity": True,
        "stayInScope": True,
        "extra": extra,
        **spread(or_(opt(orig, "guardrails"), {})),
    }


def _rest(orig: Any) -> dict[str, Any]:
    return {
        "inputs": or_(opt(orig, "inputs"), []),
        "skills": or_(opt(orig, "skills"), []),
        "sources": or_(opt(orig, "sources"), []),
        "trigger": or_(opt(orig, "trigger"), {"type": "manual"}),
    }


def _py_params(raw_params: str, *, booleans: bool) -> tuple[dict[str, Any], list[str]]:
    properties: dict[str, Any] = {}
    required: list[str] = []
    if trim(raw_params):
        for p in raw_params.split(","):
            cleaned = trim(p)
            if not cleaned or cleaned in ("self", "cls"):
                continue
            eq = cleaned.split("=")
            name_part, default = eq[0], eq[1] if len(eq) > 1 else None
            colon = [trim(x) for x in name_part.split(":")]
            p_name, p_type = colon[0], colon[1] if len(colon) > 1 else None
            if p_name:
                t = (p_type or "").lower() if p_type is not None else None
                if t is not None and ("int" in t or "float" in t):
                    kind = "number"
                elif booleans and t is not None and "bool" in t:
                    kind = "boolean"
                else:
                    kind = "string"
                properties[p_name] = {"type": kind, "description": f"Parameter {p_name}"}
                if not default:
                    required.append(p_name)
    return properties, required


_PY_TOOL = (
    r"@tool(?:\([^\)]*\))?\s+def\s+([a-zA-Z0-9_]+)\s*\(([^)]*)\)(?:\s*->\s*([a-zA-Z0-9_\[\], ]+))?:"
    r"(?:\s*\"\"\"([\s\S]*?)\"\"\"|\s*'''([\s\S]*?)''')?"
)


def _spec_tools(orig: Any) -> list[dict[str, Any]]:
    """Tools from an embedded spec: the catalogue's description and schema when known."""
    tools: list[dict[str, Any]] = []
    if truthy(length(opt(orig, "tools"))):
        for t in iterate(prop(orig, "tools"), "originalSpec.tools"):
            tid = prop(t, "id")
            d = find_tool(tid)
            tools.append(
                {
                    "name": tid,
                    "description": d["description"] if d else f"Tool {string(tid)}",
                    "parameters": or_(d["schema"] if d else UNDEFINED, _schema()),
                    "isCustom": not d,
                }
            )
    return tools


# ── Google ADK ──────────────────────────────────────────────────────────────────────


def _adk_steps(instruction: Any) -> list[str]:
    numbered = _steps_from(instruction, r"\d+[\.\)]|\-|\*")
    if len(numbered) >= 2:
        return numbered[:8]
    sentences = _sentences(instruction)
    return sentences[:6] if sentences else ["Follow instructions according to assigned goals."]


def _adk_archetype(name: Any, instruction: Any, tools: list[dict[str, Any]]) -> str:
    text = _text(name, instruction, tools)
    if test(r"sentinel|watch|alert|monitor|detect|guard|incident|security|anomaly", text, "i"):
        return "sentinel"
    if test(r"operator|process|refund|execute|transfer|reconcil|action|run|provision", text, "i"):
        return "operator"
    if test(r"author|draft|write|email|document|memo|newsletter|summarize", text, "i"):
        return "author"
    return "analyst"


def _adk_python(code: str) -> dict[str, Any]:
    original: Any = UNDEFINED
    m = match(r"SPEC\s*=\s*json\.loads\(\s*([\"'][\s\S]*?[\"'])\s*\)", code)
    if m:
        try:
            decoded = json_parse(m.group(1))
            original = json_parse(decoded) if isinstance(decoded, str) else decoded
        except Exception:  # noqa: BLE001, S110 - a spec that does not parse is ignored, as in Next.js
            pass

    runner = match(r"Standalone Agent Studio (?:Python )?Runner for [\"']([^\"']+)[\"']", code, "i")
    name_m = match(r"name\s*=\s*[\"']([^\"']+)[\"']", code, "i")
    key_m = match(r"agent\s*=\s*[\"']([^\"']+)[\"']", code, "i")
    name = or_(
        opt(original, "name"),
        trim(runner.group(1)) if runner
        else trim(name_m.group(1)) if name_m
        else trim(key_m.group(1)) if key_m
        else "Google ADK Agent",
    )  # fmt: skip
    model_m = match(r"model\s*=\s*[\"']([^\"']+)[\"']", code, "i")
    model = trim(model_m.group(1)) if model_m else "gemini-2.5-flash"

    sys_triple = match(r'SYSTEM_PROMPT\s*=\s*"""([\s\S]*?)"""', code)
    sys_single = match(r"SYSTEM_PROMPT\s*=\s*[\"']([\s\S]*?)[\"']", code)
    triple_single = match(r"instruction\s*=\s*'''([\s\S]*?)'''", code)
    triple_double = match(r'instruction\s*=\s*"""([\s\S]*?)"""', code)
    single_line = match(r"instruction\s*=\s*[\"']([^\"']+)[\"']", code)
    if truthy(opt(original, "brief")):
        instruction = prop(original, "brief")
    elif truthy(opt(original, "purpose")):
        instruction = prop(original, "purpose")
    elif sys_triple:
        instruction = trim(sys_triple.group(1))
    elif sys_single:
        instruction = trim(sys_single.group(1))
    elif triple_double:
        instruction = trim(triple_double.group(1))
    elif triple_single:
        instruction = trim(triple_single.group(1))
    elif single_line:
        instruction = trim(single_line.group(1))
    else:
        instruction = "Execute tasks according to Google ADK specification."

    tools = _spec_tools(original)
    for t in rx(_PY_TOOL).finditer(code):
        fn = t.group(1)
        properties, required = _py_params(t.group(2), booleans=True)
        if not any(x.get("name") == fn for x in tools):
            tools.append(
                {
                    "name": fn,
                    "description": trim(t.group(4) or t.group(5) or "") or f"Execute {fn}",
                    "parameters": {"type": "object", "properties": properties, "required": required},
                    "returnType": t.group(3) or "any",
                    "isCustom": True,
                }
            )

    listed = match(r"tools\s*=\s*\[([^\]]*)\]", code)
    if listed:
        for item in (trim(x) for x in listed.group(1).split(",")):
            if item and not any(x.get("name") == item for x in tools):
                tools.append(
                    {
                        "name": item,
                        "description": f'Google ADK tool "{item}"',
                        "parameters": _schema(),
                        "isCustom": True,
                    }
                )

    sub = match(r"sub_agents\s*=\s*\[([^\]]*)\]", code, "i")
    sub_agents = [s for s in (trim(x) for x in sub.group(1).split(",")) if s] if sub else []
    return {"name": name, "model": model, "instruction": instruction, "tools": tools, "subAgents": sub_agents,
            "originalSpec": original}  # fmt: skip


def _adk_typescript(code: str) -> dict[str, Any]:
    original: Any = UNDEFINED
    m = match(r"(?:export\s+)?const\s+SPEC\s*=\s*(\{[\s\S]*?\n\s*\});", code)
    if m:
        try:  # noqa: SIM105 - the same shape as the Python reader above
            original = json_parse(m.group(1))
        except Exception:  # noqa: BLE001, S110
            pass

    runner = match(r"Standalone Agent Studio Runner for [\"']([^\"']+)[\"']", code, "i")
    returned = match(r"agent\s*:\s*[\"']([^\"']+)[\"']", code, "i")
    adk_name = match(
        r"(?:new\s+Agent|createReactAgent|Agent)\s*\(\s*\{[\s\S]*?name\s*:\s*[\"']([^\"']+)[\"']", code, "i"
    )
    top_name = match(r"^[ \t]*name\s*:\s*[\"']([^\"']+)[\"']", code, "im")
    name = or_(
        opt(original, "name"),
        trim(runner.group(1)) if runner
        else trim(returned.group(1)) if returned
        else trim(adk_name.group(1)) if adk_name
        else trim(top_name.group(1)) if top_name
        else "Google ADK Agent",
    )  # fmt: skip
    model_m = match(r"model\s*:\s*[\"']([^\"']+)[\"']", code, "i")
    model = trim(model_m.group(1)) if model_m else "gemini-2.5-flash"

    sys_m = match(r"SYSTEM_PROMPT\s*=\s*([\"'`])([\s\S]*?)\1;", code)
    backtick = match(r"instruction\s*:\s*`([\s\S]*?)`", code)
    quoted = match(r"instruction\s*:\s*[\"']([^\"']+)[\"']", code)
    if truthy(opt(original, "brief")):
        instruction = prop(original, "brief")
    elif truthy(opt(original, "purpose")):
        instruction = prop(original, "purpose")
    elif sys_m:
        instruction = trim(sys_m.group(2))
    elif backtick:
        instruction = trim(backtick.group(1))
    elif quoted:
        instruction = trim(quoted.group(1))
    else:
        instruction = "Execute tasks according to Google ADK specification."

    tools = _spec_tools(original)
    for b in rx(r"tool\s*\(\s*\{([\s\S]*?)\}\s*\)").finditer(code):
        body = b.group(1)
        n = match(r"name\s*:\s*[\"']([^\"']+)[\"']", body)
        d = match(r"description\s*:\s*[\"']([^\"']+)[\"']", body)
        if n and not any(x.get("name") == n.group(1) for x in tools):
            tools.append(
                {
                    "name": n.group(1),
                    "description": d.group(1) if d else f"Tool {n.group(1)}",
                    "parameters": _schema(),
                    "isCustom": True,
                }
            )

    arr = match(r"export\s+const\s+TOOLS\s*=\s*\[([\s\S]*?)\];", code)
    if arr:
        for item in rx(r"name\s*:\s*[\"']([^\"']+)[\"'][\s\S]*?description\s*:\s*[\"']([^\"']+)[\"']").finditer(
            arr.group(1)
        ):
            tool_name, desc = item.group(1), item.group(2)
            if tool_name != "load_skill" and not any(x.get("name") == tool_name for x in tools):
                tools.append(
                    {
                        "name": tool_name,
                        "description": desc,
                        "parameters": _schema(),
                        "isCustom": tool_name not in _BY_ID,
                    }
                )

    sub = match(r"subAgents\s*:\s*\[([^\]]*)\]", code, "i")
    sub_agents = [s for s in (trim(x) for x in sub.group(1).split(",")) if s] if sub else []
    return {"name": name, "model": model, "instruction": instruction, "tools": tools, "subAgents": sub_agents,
            "originalSpec": original}  # fmt: skip


def _adk_json(code: str) -> dict[str, Any]:
    clean = trim(code)
    if clean.startswith("```"):
        clean = trim(replace(r"```\s*$", replace(r"^```(?:json)?\s*", clean, "", "i"), ""))
    try:
        parsed = json_parse(clean)
    except Exception as err:  # noqa: BLE001
        try:
            relaxed = replace(
                r"'([^'\\]*(?:\\.[^'\\]*)*)'", replace(r",\s*([\]}])", clean, "$1", "g"), '"$1"', "g"
            )  # fmt: skip
            parsed = json_parse(relaxed)
        except Exception:  # noqa: BLE001
            raise ValueError(f"Invalid JSON syntax: {err}. Ensure valid JSON structure.") from None

    original = _original_spec(parsed)
    name = or_(opt(original, "name"), prop(parsed, "name"), prop(parsed, "agent_name"), prop(parsed, "agentName"),
               "Google ADK Agent")  # fmt: skip
    model = or_(prop(parsed, "model"), prop(parsed, "model_name"), prop(parsed, "modelName"), "gemini-2.5-flash")
    instruction = or_(
        opt(original, "brief"), opt(original, "instructions"), opt(original, "purpose"), prop(parsed, "instruction"),
        prop(parsed, "system_instruction"), prop(parsed, "instructions"), prop(parsed, "systemInstruction"), "",
    )  # fmt: skip
    raw_tools = or_(
        opt(original, "tools"), prop(parsed, "tools"), prop(parsed, "tools_list"), prop(parsed, "functions"), []
    )
    tools: list[dict[str, Any]] = []
    if isinstance(raw_tools, list):
        for t in raw_tools:
            is_str = isinstance(t, str)
            tid = t if is_str else or_(prop(t, "id"), prop(t, "name"), opt(prop(t, "function"), "name"), "custom_tool")
            d = find_tool(tid)
            tools.append(
                {
                    "name": tid,
                    "description": or_(
                        d["description"] if d else UNDEFINED,
                        prop(t, "description"),
                        opt(prop(t, "function"), "description"),
                        f"Execute {t}" if is_str else "Custom ADK Tool",
                    ),  # fmt: skip
                    "parameters": or_(
                        d["schema"] if d else UNDEFINED,
                        prop(t, "parameters"),
                        prop(t, "input_schema"),
                        opt(prop(t, "function"), "parameters"),
                        _schema(),
                    ),  # fmt: skip
                    "isCustom": not d,
                }
            )
    subs = or_(prop(parsed, "sub_agents"), prop(parsed, "subAgents"))
    sub_agents = [s if isinstance(s, str) else prop(s, "name") for s in subs] if isinstance(subs, list) else []
    return {"name": name, "model": model, "instruction": instruction, "tools": tools, "subAgents": sub_agents,
            "originalSpec": original}  # fmt: skip


def _adk_studio_tools(tools: list[dict[str, Any]], orig: Any) -> list[dict[str, str]]:
    result: list[dict[str, Any]] = []
    for t in tools:
        raw = lower(t.get("name", UNDEFINED), "t.name")
        direct = next((st for st in SELECTABLE_TOOLS if st["id"] == raw or st["id"].lower() == raw), None)
        if direct:
            listed = opt(orig, "tools")
            if isinstance(listed, list):
                found = next((x for x in listed if or_(prop(x, "id"), prop(x, "name")) == direct["id"]), UNDEFINED)
            elif listed is UNDEFINED or listed is None:
                found = UNDEFINED
            else:
                raise TypeError("originalSpec?.tools?.find is not a function")
            gate = or_(opt(found, "gate"), "auto" if direct["risk"] == "low" else "approval")
            result.append({"id": direct["id"], "gate": gate})
            continue
        rules = [
            (r"order.*refund|refund|payment|transfer", "http_request", "approval"),
            (r"ledger|sql|database|query_.*transaction", "sql_query", "auto"),
            (r"upload.*memo|s3|storage", "s3_upload_file", "approval"),
            (r"log|inspect|metric", "http_request", "auto"),
            (r"slack", "post_message", "approval"),
            (r"teams|alert_channel|notify", "post_teams_message", "approval"),
            (r"jira|ticket|issue", "jira_create_issue", "approval"),
            (r"github", "github_create_issue", "approval"),
            (r"document|pdf|read_file|parse_file", "read_document", "auto"),
            (r"write_file|generate_file|save_file", "write_file", "auto"),
        ]
        for pattern, tid, gate in rules:
            if test(pattern, raw, "i"):
                result.append({"id": tid, "gate": gate})
                break
        else:
            result.append({"id": "http_request", "gate": "approval"})
    if not result:
        result.append({"id": "web_search", "gate": "auto"})
    return _dedupe(result)


def parse_adk(raw: str, forced: Any = None) -> dict[str, Any]:
    language = forced or "python"
    trimmed = trim(raw)
    if language == "json" and not trimmed.startswith(("{", "[", "```json")):
        if test(r"\b(def\s+|from\s+google|import\s+google|@tool)\b", raw):
            language = "python"
        elif test(r"\b(import\s+.*from|const\s+|let\s+|export\s+|new\s+Agent|tool\s*\()\b", raw):
            language = "typescript"
    elif not forced:
        if trimmed.startswith("{") and trimmed.endswith("}"):
            language = "json"
        elif test(r"\b(import\s+.*from\s+[\"']@google\/adk|export\s+const|const\s+.*=\s*tool|new\s+Agent)", raw):
            language = "typescript"
        else:
            language = "python"

    try:
        if language == "json":
            data = _adk_json(raw)
        elif language == "typescript":
            data = _adk_typescript(raw)
        else:
            data = _adk_python(raw)
    except Exception as err:  # noqa: BLE001
        if language != "json":
            raise ValueError(f"Failed to parse Google ADK {language} code: {err}") from None
        try:
            if test(r"\b(def\s+|from\s+|import\s+google|@tool)\b", raw):
                data = _adk_python(raw)
                language = "python"
            elif test(r"\b(const\s+|export\s+|new\s+Agent|tool\s*\()\b", raw):
                data = _adk_typescript(raw)
                language = "typescript"
            else:
                raise err
        except Exception:  # noqa: BLE001
            raise ValueError(f"Failed to parse Google ADK JSON code: {err}") from None

    orig = data["originalSpec"]
    steps = prop(orig, "steps") if truthy(length(opt(orig, "steps"))) else _adk_steps(data["instruction"])
    archetype = or_(opt(orig, "archetype"), _adk_archetype(data["name"], data["instruction"], data["tools"]))
    studio_tools = _adk_studio_tools(data["tools"], orig)
    model = data["model"]
    by_archetype = {"sentinel": "DevOps & SRE", "analyst": "Financial Close"}
    spec = {
        **empty_spec(),
        **spread(or_(orig, {})),
        "name": or_(data["name"], opt(orig, "name"), "Google ADK Agent"),
        "archetype": archetype,
        "domain": or_(opt(orig, "domain"), by_archetype.get(archetype, "Customer Operations")),
        "purpose": or_(
            opt(orig, "purpose"),
            first_line(data["instruction"], "parsedData.instruction"),
            f"Autonomous agent converted from Google ADK ({string(model)}).",
        ),
        "brief": or_(opt(orig, "brief"), data["instruction"]),
        "steps": steps,
        "tools": studio_tools,
        "guardrails": _guarded(f"Originally authored in Google ADK ({string(model)}). Follow strict procedures.", orig),
        "output": {
            "format": "Markdown summary report",
            "instructions": "Include clear status, cited figures, and step-by-step confirmation of actions taken.",
            **spread(or_(opt(orig, "output"), {})),
        },
        **_rest(orig),
    }
    return {
        "name": data["name"], "model": model, "instruction": data["instruction"], "steps": steps,
        "tools": data["tools"], "subAgents": data["subAgents"], "archetype": archetype, "language": language,
        "spec": spec,
    }  # fmt: skip


# ── LangChain / LangGraph ───────────────────────────────────────────────────────────


def _lc_steps(instruction: Any) -> list[str]:
    numbered = _steps_from(instruction, r"\d+[\.\)]|\-|\*|#+")
    if len(numbered) >= 2:
        return numbered[:8]
    sentences = _sentences(instruction)
    return (
        sentences[:6]
        if sentences
        else [
            "Analyze incoming request and identify primary goal.",
            "Select and execute appropriate tools to gather evidence.",
            "Formulate structured deliverable and report back to user.",
        ]
    )


def _lc_archetype(name: Any, instruction: Any, tools: list[dict[str, Any]]) -> str:
    text = _text(name, instruction, tools)
    if test(r"sentinel|watch|alert|monitor|detect|guard|incident|security|anomaly", text, "i"):
        return "sentinel"
    if test(r"operator|process|refund|execute|transfer|reconcil|action|run|provision|sql", text, "i"):
        return "operator"
    if test(r"author|draft|write|email|document|memo|newsletter|summarize", text, "i"):
        return "author"
    return "analyst"


def _lc_python(code: str) -> dict[str, Any]:
    name = "LangChain ReAct Agent"
    name_m = match(r"name\s*=\s*[\"']([^\"']+)[\"']", code, "i")
    if name_m:
        name = trim(name_m.group(1))
    elif test(r"financial", code, "i"):
        name = "Financial Research StateGraph"
    elif test(r"customer.*support", code, "i"):
        name = "Customer Support ReAct Agent"
    model_m = match(r"model(?:_name)?\s*=\s*[\"']([^\"']+)[\"']", code, "i")
    model = trim(model_m.group(1)) if model_m else "gemini-2.5-flash"

    triple_double = match(r'(?:prompt|instruction|system_message)\s*=\s*"""([\s\S]*?)"""', code)
    triple_single = match(r"(?:prompt|instruction|system_message)\s*=\s*'''([\s\S]*?)'''", code)
    comment = match(r"#\s*Workflow Instruction:\s*\n((?:#.*\n?)+)", code, "i")
    if triple_double:
        instruction = trim(triple_double.group(1))
    elif triple_single:
        instruction = trim(triple_single.group(1))
    elif comment:
        instruction = trim(replace(r"#\s?", comment.group(1), "", "g"))
    else:
        instruction = "Execute multi-step ReAct reasoning using configured tools."

    tools = []
    for t in rx(_PY_TOOL).finditer(code):
        properties, required = _py_params(t.group(2), booleans=False)
        tools.append(
            {
                "name": t.group(1),
                "description": trim(t.group(4) or t.group(5) or "") or f"Execute {t.group(1)}",
                "parameters": {"type": "object", "properties": properties, "required": required},
                "returnType": t.group(3) or "any",
                "isCustom": True,
            }
        )
    return {"name": name, "model": model, "instruction": instruction, "tools": tools, "originalSpec": UNDEFINED}


def _lc_typescript(code: str) -> dict[str, Any]:
    name_m = match(r"name\s*:\s*[\"']([^\"']+)[\"']", code, "i")
    name = trim(name_m.group(1)) if name_m else "LangChain TypeScript Agent"
    model_m = match(r"model\s*:\s*[\"']([^\"']+)[\"']", code, "i")
    model = trim(model_m.group(1)) if model_m else "gemini-2.5-flash"
    backtick = match(r"(?:messageModifier|systemMessage|prompt)\s*:\s*`([\s\S]*?)`", code)
    quoted = match(r"(?:messageModifier|systemMessage|prompt)\s*:\s*[\"']([^\"']+)[\"']", code)
    if backtick:
        instruction = trim(backtick.group(1))
    elif quoted:
        instruction = trim(quoted.group(1))
    else:
        instruction = "Execute multi-step ReAct reasoning using configured tools."
    tools = [
        {"name": t.group(1), "description": t.group(2), "parameters": _schema(), "isCustom": True}
        for t in rx(r"name\s*:\s*[\"']([^\"']+)[\"'][\s\S]*?description\s*:\s*[\"']([^\"']+)[\"']").finditer(code)
    ]
    return {"name": name, "model": model, "instruction": instruction, "tools": tools, "originalSpec": UNDEFINED}


def _lc_json(raw: str) -> dict[str, Any]:
    obj = json_parse(raw)
    orig = _original_spec(obj)
    raw_tools = or_(opt(orig, "tools"), prop(obj, "tools"), [])
    name = or_(opt(orig, "name"), prop(obj, "name"), "LangChain JSON Agent")
    model = or_(prop(obj, "model"), "gemini-2.5-flash")
    instruction = or_(
        opt(orig, "brief"), opt(orig, "instructions"), opt(orig, "purpose"), prop(obj, "instruction"),
        prop(obj, "prompt"), "",
    )  # fmt: skip
    tools = []
    for t in map_list(raw_tools, "rawTools"):
        tid = t if isinstance(t, str) else or_(prop(t, "id"), prop(t, "name"), "custom_tool")
        d = find_tool(tid)
        tools.append(
            {
                "name": tid,
                "description": or_(d["description"] if d else UNDEFINED, prop(t, "description"), ""),
                "parameters": or_(d["schema"] if d else UNDEFINED, prop(t, "parameters"), {}),
                "isCustom": not d,
            }
        )
    return {"name": name, "model": model, "instruction": instruction, "tools": tools, "originalSpec": orig}


def _lc_studio_tools(tools: list[dict[str, Any]]) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    for t in tools:
        raw = lower(t.get("name", UNDEFINED), "t.name")
        direct = _BY_ID.get(raw)
        if direct:
            result.append({"id": direct["id"], "gate": "auto" if direct["risk"] == "low" else "approval"})
        elif test(r"refund|payment|transfer", raw, "i"):
            result.append({"id": "http_request", "gate": "approval"})
        elif test(r"sql|database|table", raw, "i"):
            result.append({"id": "sql_query", "gate": "auto"})
        elif test(r"upload|s3|storage", raw, "i"):
            result.append({"id": "s3_upload_file", "gate": "approval"})
        elif test(r"sec|filing|research", raw, "i"):
            result.append({"id": "web_search", "gate": "auto"})
        else:
            result.append({"id": "http_request", "gate": "approval"})
    if not result:
        result.append({"id": "web_search", "gate": "auto"})
    return _dedupe(result)


def parse_langchain(raw: str, forced: Any = None) -> dict[str, Any]:
    language = forced or "python"
    trimmed = trim(raw)
    if not forced:
        if trimmed.startswith("{") and trimmed.endswith("}"):
            language = "json"
        elif test(r"\b(import\s+.*from\s+[\"']@langchain|const\s+.*=\s*tool|export\s+const)", raw):
            language = "typescript"
        else:
            language = "python"
    try:
        if language == "typescript":
            data = _lc_typescript(raw)
        elif language == "json":
            data = _lc_json(raw)
        else:
            data = _lc_python(raw)
    except Exception as err:  # noqa: BLE001
        raise ValueError(f"Failed to parse LangChain agent: {err}") from None

    orig = data["originalSpec"]
    steps = prop(orig, "steps") if truthy(length(opt(orig, "steps"))) else _lc_steps(data["instruction"])
    archetype = or_(opt(orig, "archetype"), _lc_archetype(data["name"], data["instruction"], data["tools"]))
    studio_tools = _lc_studio_tools(data["tools"])
    by_archetype = {"sentinel": "DevOps & SRE", "analyst": "Financial Research"}
    spec = {
        **empty_spec(),
        **spread(or_(orig, {})),
        "name": or_(data["name"], opt(orig, "name"), "LangChain Agent"),
        "archetype": archetype,
        "domain": or_(opt(orig, "domain"), by_archetype.get(archetype, "Customer Operations")),
        "purpose": or_(
            opt(orig, "purpose"),
            first_line(data["instruction"], "parsed.instruction"),
            "Execute designated LangChain task sequence.",
        ),
        "brief": or_(opt(orig, "brief"), data["instruction"]),
        "steps": steps,
        "tools": prop(orig, "tools") if truthy(length(opt(orig, "tools"))) else studio_tools,
        "guardrails": _guarded("Transpiled from LangChain ReAct loop.", orig),
        "output": {
            "format": "Markdown summary",
            "instructions": "Detail reasoning steps and tool execution results.",
            **spread(or_(opt(orig, "output"), {})),
        },
        **_rest(orig),
    }
    return {
        "name": data["name"], "model": data["model"], "instruction": data["instruction"], "steps": steps,
        "tools": data["tools"], "archetype": archetype, "language": language, "spec": spec,
    }  # fmt: skip


# ── OpenAI Agents / Swarm ───────────────────────────────────────────────────────────


def _oa_steps(instruction: Any) -> list[str]:
    numbered = _steps_from(instruction, r"\d+[\.\)]|\-|\*")
    if len(numbered) >= 2:
        return numbered[:8]
    return [
        "Analyze incoming request and extract relevant parameters.",
        "Execute diagnostic queries or delegate via handoff routines.",
        "Formulate structured deliverable and post resolution to user.",
    ]


def _oa_archetype(name: Any, instruction: Any, tools: list[dict[str, Any]]) -> str:
    text = _text(name, instruction, tools)
    if test(r"security|review|pr|vuln|scan|audit", text, "i"):
        return "sentinel"
    if test(r"refund|billing|transfer|handoff|order", text, "i"):
        return "operator"
    return "analyst"


def parse_openai(raw: str, forced: Any = None) -> dict[str, Any]:
    language = forced or "python"
    trimmed = trim(raw)
    if not forced and trimmed.startswith("{") and trimmed.endswith("}"):
        language = "json"

    name: Any = "OpenAI Swarm Agent"
    model: Any = "gpt-4o"
    instruction: Any = ""
    tools: list[dict[str, Any]] = []
    handoffs: list[str] = []
    orig: Any = UNDEFINED

    if language == "json":
        try:
            obj = json_parse(raw)
            orig = _original_spec(obj)
            name = or_(opt(orig, "name"), prop(obj, "name"), name)
            model = or_(prop(obj, "model"), model)
            instruction = or_(
                opt(orig, "brief"), opt(orig, "instructions"), opt(orig, "purpose"), prop(obj, "instructions"),
                prop(obj, "instruction"), "",
            )  # fmt: skip
            for t in iterate(or_(opt(orig, "tools"), prop(obj, "tools"), prop(obj, "functions"), []), "rawTools"):
                tools.append(
                    {
                        "name": t if isinstance(t, str) else or_(prop(t, "id"), prop(t, "name")),
                        "description": or_(prop(t, "description"), ""),
                        "parameters": or_(prop(t, "parameters"), {}),
                    }
                )
        except Exception as err:  # noqa: BLE001
            raise ValueError(f"Invalid JSON syntax in OpenAI agent: {err}") from None
    else:
        name_m = match(r"[\"']?\bname[\"']?\s*[=:]\s*[\"']([^\"'\n]+)[\"']", raw, "i")
        if name_m:
            name = trim(name_m.group(1))
        model_m = match(r"[\"']?\bmodel[\"']?\s*[=:]\s*[\"']([^\"'\n]+)[\"']", raw, "i")
        if model_m:
            model = trim(model_m.group(1))
        inst = match(r"[\"']?\binstructions?[\"']?\s*[=:]\s*(?:\"\"\"([\s\S]*?)\"\"\"|'''([\s\S]*?)''')", raw)
        instruction = (
            trim(inst.group(1) if inst.group(1) is not None else inst.group(2) if inst.group(2) is not None else "")
            if inst
            else "Execute OpenAI Swarm agent instructions."
        )
        fn_rx = rx(
            r"def\s+([a-zA-Z0-9_]+)\s*\(([^)]*)\)(?:\s*->\s*([a-zA-Z0-9_\[\], ]+))?:"
            r"(?:\s*\"\"\"([\s\S]*?)\"\"\"|\s*'''([\s\S]*?)''')?"
        )
        for f in fn_rx.finditer(raw):
            fn = f.group(1)
            is_handoff = fn.startswith("transfer_to_")
            if is_handoff:
                handoffs.append(fn)
            tools.append(
                {
                    "name": fn,
                    "description": f.group(4)
                    or f.group(5)
                    or ("Handoff to specialist" if is_handoff else f"Execute {fn}"),
                    "parameters": {},
                    "isHandoff": is_handoff,
                }
            )

    steps = prop(orig, "steps") if truthy(length(opt(orig, "steps"))) else _oa_steps(instruction)
    archetype = or_(opt(orig, "archetype"), _oa_archetype(name, instruction, tools))
    if truthy(length(opt(orig, "tools"))):
        studio_tools = prop(orig, "tools")
    else:
        studio_tools = []
        for t in tools:
            low = lower(t.get("name", UNDEFINED), "t.name")
            if "github" in low:
                studio_tools.append({"id": "github_create_issue", "gate": "approval"})
            elif "order" in low or "sql" in low:
                studio_tools.append({"id": "sql_query", "gate": "auto"})
            else:
                studio_tools.append({"id": "http_request", "gate": "auto" if t.get("isHandoff") else "approval"})
    spec = {
        **empty_spec(),
        **spread(or_(orig, {})),
        "name": or_(name, opt(orig, "name"), "OpenAI Agent"),
        "archetype": archetype,
        "domain": or_(
            opt(orig, "domain"),
            "DevSecOps & Code Integrity" if archetype == "sentinel" else "Customer Success Operations",
        ),
        "purpose": or_(
            opt(orig, "purpose"), first_line(instruction, "instruction"), "Complete Swarm delegation pipeline."
        ),
        "brief": or_(opt(orig, "brief"), instruction),
        "steps": steps,
        "tools": studio_tools,
        "guardrails": _guarded("Transpiled from OpenAI Swarm routine.", orig),
        "output": {
            "format": "Markdown report",
            "instructions": "Detail swarm handoffs and action outcomes.",
            **spread(or_(opt(orig, "output"), {})),
        },
        **_rest(orig),
    }
    return {
        "name": name, "model": model, "instruction": instruction, "steps": steps, "tools": tools,
        "handoffs": handoffs, "archetype": archetype, "language": language, "spec": spec,
    }  # fmt: skip


# ── Palantir Foundry AIP ────────────────────────────────────────────────────────────


def _fd_steps(instruction: Any) -> list[str]:
    numbered = _steps_from(instruction, r"\d+[\.\)]|\-|\*")
    if len(numbered) >= 2:
        return numbered[:8]
    return [
        "Query enterprise Ontology objects according to operational filters.",
        "Evaluate governance thresholds and business constraints.",
        "Submit held ActionType mutations for supervisor approval.",
        "Record audit trail and broadcast operational memo.",
    ]


def _fd_archetype(name: Any, instruction: Any, tools: list[dict[str, Any]]) -> str:
    text = _text(name, instruction, tools)
    if test(r"sentinel|watch|alert|monitor|detect|guard|incident|aog|vital", text, "i"):
        return "sentinel"
    if test(r"operator|reroute|shipment|action|order|dispatch|maintenance", text, "i"):
        return "operator"
    if test(r"author|memo|brief|report", text, "i"):
        return "author"
    return "analyst"


def _fd_code(code: str) -> dict[str, Any]:
    name_m = match(r"name\s*[:=]\s*[\"']([^\"']+)[\"']", code, "i")
    name = trim(name_m.group(1)) if name_m else "Palantir Foundry AIP Agent"
    model_m = match(r"model\s*[:=]\s*[\"']([^\"']+)[\"']", code, "i")
    model = trim(model_m.group(1)) if model_m else "gemini-2.5-flash"
    backtick = match(r"instruction\s*[:=]\s*`([\s\S]*?)`", code)
    triple_double = match(r'instruction\s*[:=]\s*"""([\s\S]*?)"""', code)
    quoted = match(r"instruction\s*[:=]\s*[\"']([^\"']+)[\"']", code)
    if backtick:
        instruction = trim(backtick.group(1))
    elif triple_double:
        instruction = trim(triple_double.group(1))
    elif quoted:
        instruction = trim(quoted.group(1))
    else:
        instruction = "Execute Palantir Foundry AIP Ontology actions."

    onto = match(r"ontology(?:_objects|Objects)\s*[:=]\s*\[([^\]]*)\]", code, "i")
    objects = [o for o in (trim(replace(r"[\"']", x, "", "g")) for x in onto.group(1).split(",")) if o] if onto else []

    tools: list[dict[str, Any]] = []
    for a in rx(r"(?:new\s+ActionType\s*\(\s*\{|@ActionType\s*\()([\s\S]*?)(?:\}\s*\)|\):)").finditer(code):
        block = a.group(1)
        n = match(r"name\s*[:=]\s*[\"']([^\"']+)[\"']", block)
        d = match(r"description\s*[:=]\s*[\"']([^\"']+)[\"']", block)
        if n:
            tools.append(
                {
                    "name": n.group(1),
                    "description": d.group(1) if d else f"Foundry Action {n.group(1)}",
                    "parameters": _schema(),
                    "requiresApproval": test(r"requires(?:_approval|Approval)\s*[:=]\s*true", block, "i"),
                }
            )
    if not tools:
        tools = [
            {"name": "query_ontology_objects", "description": "Read-only query of enterprise Foundry Ontology objects",
             "parameters": {}, "requiresApproval": False},
            {"name": "execute_ontology_action", "description": "Execute mutation action against target Ontology object",
             "parameters": {}, "requiresApproval": True},
        ]  # fmt: skip
    return {"name": name, "model": model, "instruction": instruction, "tools": tools, "ontologyObjects": objects,
            "originalSpec": UNDEFINED}  # fmt: skip


def _fd_json(raw: str) -> dict[str, Any]:
    obj = json_parse(raw)
    orig = _original_spec(obj)
    raw_tools = or_(opt(orig, "tools"), prop(obj, "actions"), prop(obj, "tools"), [])
    name = or_(opt(orig, "name"), prop(obj, "name"), "Foundry AIP Agent")
    model = or_(prop(obj, "model"), "gemini-2.5-flash")
    instruction = or_(opt(orig, "brief"), opt(orig, "instructions"), opt(orig, "purpose"), prop(obj, "instruction"), "")
    tools = []
    for a in map_list(raw_tools, "rawTools"):
        # Fields in the order the Next.js object literal reads them, so an odd value
        # fails on the same one.
        tool_name = a if isinstance(a, str) else or_(prop(a, "id"), prop(a, "name"), "custom_action")
        description = or_(prop(a, "description"), "")
        parameters = or_(prop(a, "parameters"), {})
        approval: Any = prop(a, "requiresApproval")
        if approval is None or approval is UNDEFINED:
            approval = prop(a, "requires_approval")
        if approval is None or approval is UNDEFINED:
            approval = prop(a, "gate") == "approval"
        tools.append(
            {
                "name": tool_name,
                "description": description,
                "parameters": parameters,
                "requiresApproval": truthy(approval),
            }
        )
    return {
        "name": name, "model": model, "instruction": instruction, "tools": tools,
        "ontologyObjects": or_(prop(obj, "ontologyObjects"), prop(obj, "ontology_objects"), []), "originalSpec": orig,
    }  # fmt: skip


def _fd_studio_tools(tools: list[dict[str, Any]]) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    for t in tools:
        raw = lower(t.get("name", UNDEFINED), "t.name")
        gate = "approval" if t.get("requiresApproval") else "auto"
        if test(r"query|telemetry|metric|delayed", raw, "i"):
            result.append({"id": "sql_query", "gate": "auto"})
        else:
            result.append({"id": "http_request", "gate": gate})
    if not result:
        result.append({"id": "sql_query", "gate": "auto"})
    return _dedupe(result)


def parse_foundry(raw: str, forced: Any = None) -> dict[str, Any]:
    language = forced or "typescript"
    trimmed = trim(raw)
    if not forced:
        if trimmed.startswith("{") and trimmed.endswith("}"):
            language = "json"
        elif test(r"\b(def\s+|from\s+foundry|import\s+foundry|@ActionType)\b", raw):
            language = "python"
        else:
            language = "typescript"
    try:
        data = _fd_json(raw) if language == "json" else _fd_code(raw)
    except Exception as err:  # noqa: BLE001
        raise ValueError(f"Failed to parse Palantir Foundry AIP code: {err}") from None

    orig = data["originalSpec"]
    steps = prop(orig, "steps") if truthy(length(opt(orig, "steps"))) else _fd_steps(data["instruction"])
    archetype = or_(opt(orig, "archetype"), _fd_archetype(data["name"], data["instruction"], data["tools"]))
    studio_tools = prop(orig, "tools") if truthy(length(opt(orig, "tools"))) else _fd_studio_tools(data["tools"])
    spec = {
        **empty_spec(),
        **spread(or_(orig, {})),
        "name": or_(data["name"], opt(orig, "name"), "Foundry AIP Agent"),
        "archetype": archetype,
        "domain": or_(
            opt(orig, "domain"), "Operational Integrity" if archetype == "sentinel" else "Enterprise Logistics"
        ),
        "purpose": or_(
            opt(orig, "purpose"),
            first_line(data["instruction"], "parsed.instruction"),
            "Execute Foundry Ontology actions.",
        ),
        "brief": or_(opt(orig, "brief"), data["instruction"]),
        "steps": steps,
        "tools": studio_tools,
        "guardrails": _guarded("Human-in-the-loop governance required for Palantir ActionTypes.", orig),
        "output": {
            "format": "Palantir AIP Action Memo",
            "instructions": "Document impacted Ontology objects and human approval gates.",
            **spread(or_(opt(orig, "output"), {})),
        },
        **_rest(orig),
    }
    return {
        "name": data["name"], "model": data["model"], "instruction": data["instruction"], "steps": steps,
        "tools": data["tools"], "ontologyObjects": data["ontologyObjects"], "archetype": archetype,
        "language": language, "spec": spec,
    }  # fmt: skip
