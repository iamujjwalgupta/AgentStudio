"""The Sandbox: bring in an agent written for another framework, see what was understood,
test how it reasons against a real model, and add it to Agent Studio as a draft. A port of
src/lib/sandbox-bench.ts.

Tests never touch real systems. When the agent calls one of its tools the test pauses
and the tester supplies the result — a suggested sample, their own data, or an error —
so every result in a test is known to be made up."""

import time
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.export.js import UNDEFINED, or_, trim, truthy
from app.llm.calls import Usage
from app.llm.metering import Meter, assert_within_limits, record_usage
from app.sandbox.js import clean, length, opt, prop, replace, string, test
from app.sandbox.readers import DATA, SELECTABLE_TOOLS, parse_adk, parse_foundry, parse_langchain, parse_openai
from app.security.crypto import Secret, decrypt

FRAMEWORK_LABEL = {
    "adk": "Google ADK",
    "langchain": "LangChain / LangGraph",
    "openai": "OpenAI Agents / Swarm",
    "foundry": "Palantir Foundry AIP",
}


def detect_framework(code: str) -> str:
    """Which framework a piece of code was written for, from what it imports and calls."""
    c = code or ""
    if test(r"google\.adk|@google\/adk|google_adk", c, "i"):
        return "adk"
    if test(r"langgraph|langchain|create_react_agent|StateGraph|AgentExecutor", c, "i"):
        return "langchain"
    if test(
        r"\bfrom\s+swarm\b|import\s+swarm|\bSwarm\s*\(|openai[-_. ]agents|from\s+agents\s+import|transfer_to_|"
        r"handoffs?\s*[=:]|^\s*import\s+openai\b|^\s*from\s+openai\s+import|\bOpenAI\s*\(|beta\.assistants",
        c,
        "im",
    ):
        return "openai"
    if test(r"foundry|palantir|@osdk|ActionType|AipAgent|ontology", c, "i"):
        return "foundry"
    # JSON exports carry a hint of where they came from.
    if test(r"\"framework\"\s*:\s*\"(langchain|langgraph)\"", c, "i"):
        return "langchain"
    if test(r"\"framework\"\s*:\s*\"(openai|swarm)\"", c, "i"):
        return "openai"
    if test(r"\"framework\"\s*:\s*\"foundry\"", c, "i"):
        return "foundry"
    return "adk"


_STOCK = (
    r"^(google adk agent|langchain react agent|openai agent|openai swarm agent|foundry agent|foundry aip agent"
    r"|imported agent)$"
)


def _words(n: str) -> str:
    """A code identifier ("order_support", "RerouteShipment") as words."""
    if not test(r"^[A-Za-z][A-Za-z0-9]*(_[A-Za-z0-9]+)+$|^[A-Z][a-z0-9]+([A-Z][a-z0-9]+)+$", n):
        return n
    w = replace(r"([a-z0-9])([A-Z])", n.replace("_", " "), "$1 $2", "g").lower()
    return w[0].upper() + w[1:]


def parse_any(code: str, framework: Any = None, language: Any = None) -> dict[str, Any]:
    """What was understood of an agent's code, in one shape whatever the framework."""
    fw = detect_framework(code) if not framework or framework == "auto" else framework
    if fw == "langchain":
        p = parse_langchain(code, language)
    elif fw == "foundry":
        p = parse_foundry(code, language)
    elif fw == "openai":
        p = parse_openai(code, None if language == "typescript" else language)
    else:
        p = parse_adk(code, language)
    related = None
    for key, kind in (("subAgents", "sub-agents"), ("handoffs", "hand-offs"), ("graphNodes", "graph steps"),
                      ("ontologyObjects", "ontology objects")):  # fmt: skip
        if truthy(length(p.get(key, UNDEFINED))):
            related = {"kind": kind, "names": p[key]}
            break
    tools = p.get("tools") or []
    tool_names = {string(t.get("name", UNDEFINED)) for t in tools}
    raw_name = trim(string(or_(p.get("name", UNDEFINED), opt(p.get("spec"), "name"), "")))
    name = "" if not raw_name or raw_name in tool_names or test(_STOCK, raw_name, "i") else _words(raw_name)
    return clean(
        {
            "framework": fw,
            "frameworkLabel": FRAMEWORK_LABEL.get(fw, UNDEFINED),
            "language": p["language"],
            "name": name,
            "model": or_(p.get("model"), ""),
            "instruction": or_(p.get("instruction"), ""),
            "steps": p["steps"] if truthy(length(p.get("steps"))) else or_(opt(p.get("spec"), "steps"), []),
            "tools": [
                {
                    "name": string(t.get("name", UNDEFINED)),
                    "description": string(or_(t.get("description", UNDEFINED), "")),
                    "parameters": t["parameters"]
                    if truthy(t.get("parameters")) and isinstance(t.get("parameters"), (dict, list))
                    else {"type": "object", "properties": {}},
                }
                for t in tools
            ],
            "related": related,
            "spec": p["spec"],
        }
    )


# ── tools ─────────────────────────────────────────────────────────────────────────────


def tool_catalog() -> list[dict[str, Any]]:
    return [
        {"id": t["id"], "label": t["label"], "description": t["description"], "risk": t["risk"], "needs": t["needs"]}
        for t in SELECTABLE_TOOLS
    ]


_RULES = [
    (r"web[_ ]?search|search[_ ]the[_ ]web|google[_ ]search|bing", "web_search"),
    (r"\bsql\b|(query|search).*(database|\bdb\b|table|ledger)|general_ledger|journal[_ ]entr", "sql_query"),
    (r"slack", "post_message"),
    (r"teams", "post_teams_message"),
    (r"e-?mail|smtp|send_mail", "send_email"),
    (r"jira|ticket", "jira_create_issue"),
    (
        r"github[_ ]?(issue|comment|review)|(create|open|file|raise)[_ ](a[_ ])?(github[_ ])?issue|pr[_ ]review",
        "github_create_issue",
    ),
    (r"s3|upload.*(file|memo|report)|bucket", "s3_upload_file"),
    (r"read.*(document|pdf|file)|parse.*(document|pdf|file)|extract.*(pdf|document)", "read_document"),
    (r"write.*file|save.*file|generate.*(file|report|csv|xlsx|pdf)", "write_file"),
    (r"\bhttp\b|api[_ ]call|rest api|webhook", "http_request"),
]


def suggest_tool(t: dict[str, Any]) -> dict[str, Any]:
    """The Agent Studio action an imported tool most likely corresponds to, or none.
    Nothing is matched by default: a tool with no clear counterpart is left out until
    someone chooses one, rather than quietly becoming a generic web request."""
    raw = f"{t['name']} {t['description']}".lower()
    same = next((s for s in SELECTABLE_TOOLS if s["id"].lower() == t["name"].lower()), None)
    if same:
        return {"id": same["id"], "match": "same"}
    ids = {s["id"] for s in SELECTABLE_TOOLS}
    for pattern, tid in _RULES:
        if test(pattern, raw) and tid in ids:
            return {"id": tid, "match": "likely"}
    return {"id": None, "match": "none"}


async def connected_kinds(session: AsyncSession, org_id: str) -> list[str]:
    """Connection kinds this workspace already has, to say which tools are ready."""
    rows = await session.execute(
        text("select distinct kind from connections where org_id = cast(:o as uuid)"), {"o": org_id}
    )
    return [r[0] for r in rows]


def all_examples() -> list[dict[str, Any]]:
    """Example agents for every supported framework, each with a couple of test prompts."""
    return DATA["examples"]


# ── models ──────────────────────────────────────────────────────────────────────────


async def _gemini_key(
    session: AsyncSession, secret: Secret, server_key: str | None, org_id: str
) -> dict[str, str] | None:
    row = (
        await session.execute(
            text(
                "select config, secret_enc from connections where org_id = cast(:o as uuid) and kind = 'gemini' limit 1"
            ),
            {"o": org_id},
        )
    ).first()
    key = decrypt(row.secret_enc, secret) if row and row.secret_enc else (server_key or "")
    if not key:
        return None
    model = opt(row.config if row else UNDEFINED, "model")
    model = trim(model) if isinstance(model, str) else model
    return {"key": key, "model": model or "gemini-2.5-flash"}


async def available_engines(
    session: AsyncSession, secret: Secret, server_key: str | None, org_id: str
) -> list[dict[str, str]]:
    """The model this workspace can test with: Gemini, when it has the key."""
    g = await _gemini_key(session, secret, server_key, org_id)
    return [{"id": "gemini", "label": "Gemini", "model": g["model"]}] if g else []


# ── one step of a test ─────────────────────────────────────────────────────────────────


def _system_prompt(agent: dict[str, Any]) -> str:
    steps = agent["steps"]
    return "\n\n".join(
        p
        for p in (
            f'You are "{agent["name"]}".',
            f"Purpose: {agent['purpose']}" if agent.get("purpose") else "",
            f"Instructions:\n{agent['instruction']}" if agent["instruction"] else "",
            "Procedure:\n" + "\n".join(f"{i + 1}. {s}" for i, s in enumerate(steps)) if steps else "",
            "Use your tools when you need information or need to act, rather than guessing.",
        )
        if p
    )


def _object_schema(p: Any) -> dict[str, Any]:
    if truthy(p) and opt(p, "type") == "object":
        return p
    return {"type": "object", "properties": or_(opt(p, "properties"), {}), "required": or_(opt(p, "required"), [])}


def _gemini_type(t: Any) -> str:
    u = string(or_(t, "string")).upper()
    return u if u in ("STRING", "NUMBER", "INTEGER", "BOOLEAN", "ARRAY", "OBJECT") else "STRING"


def _js_id() -> str:
    """Date.now().toString(36)."""
    n, digits, out = int(time.time() * 1000), "0123456789abcdefghijklmnopqrstuvwxyz", ""
    while n:
        n, r = divmod(n, 36)
        out = digits[r] + out
    return out or "0"


class BenchError(Exception):
    pass


async def bench_step(
    session: AsyncSession,
    http: httpx.AsyncClient,
    *,
    secret: Secret,
    server_key: str | None,
    org_id: str,
    user_id: str | None,
    engine: str,
    agent: dict[str, Any],
    tools: list[Any],
    transcript: list[Any],
) -> dict[str, Any]:
    """Sends the conversation so far to the model once, and returns what it said and any
    tools it wants to call, each with a suggested sample result. The caller supplies the
    results and calls again."""
    system = _system_prompt(agent)
    g = await _gemini_key(session, secret, server_key, org_id)
    if not g:
        raise BenchError("No Gemini key is set up. Add one under Connections.")
    contents: list[dict[str, Any]] = []
    for t in transcript:
        role = prop(t, "role")
        if role == "user":
            contents.append({"role": "user", "parts": [{"text": prop(t, "text")}]})
        elif role == "agent":
            raw = prop(t, "raw")
            if prop(t, "engine") == "gemini" and isinstance(raw, list):
                parts = raw
            else:
                txt = prop(t, "text")
                parts = [{"text": txt}] if truthy(txt) else []
                for c in or_(prop(t, "calls"), []):
                    parts.append({"functionCall": {"name": prop(c, "name"), "args": _or_nullish(prop(c, "args"), {})}})
            if parts:
                contents.append({"role": "model", "parts": parts})
        else:
            contents.append(
                {
                    "role": "user",
                    "parts": [
                        {"functionResponse": {"name": prop(r, "name"), "response": {"result": prop(r, "output")}}}
                        for r in prop(t, "results")
                    ],
                }
            )
    declarations = []
    for t in tools:
        s = _object_schema(prop(t, "parameters"))
        props = or_(prop(s, "properties"), {})
        declarations.append(
            {
                "name": prop(t, "name"),
                "description": or_(prop(t, "description"), prop(t, "name")),
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        k: {"type": _gemini_type(opt(v, "type")), "description": or_(opt(v, "description"), k)}
                        for k, v in (props.items() if isinstance(props, dict) else [])
                    },
                    "required": prop(s, "required") if isinstance(prop(s, "required"), list) else [],
                },
            }
        )
    await assert_within_limits(session, secret, org_id, "gemini", None)
    body: dict[str, Any] = {
        "system_instruction": {"parts": [{"text": system}]},
        "contents": contents,
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 2048},
    }
    if declarations:
        body = {**body, "tools": [{"functionDeclarations": declarations}]}
        # Key order as the Next.js code sends it.
        body = {k: body[k] for k in ("system_instruction", "contents", "tools", "generationConfig")}
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{_encode(g['model'])}:generateContent"
    res = await http.post(
        url,
        headers={"Content-Type": "application/json", "x-goog-api-key": g["key"]},
        json=clean(body),
        timeout=60,
    )
    try:
        data = res.json()
    except ValueError:
        data = {}
    meta = (data.get("usageMetadata") if isinstance(data, dict) else None) or {}
    cached = meta.get("cachedContentTokenCount") or 0
    usage = Usage(
        (meta.get("promptTokenCount") or 0) - cached,
        (meta.get("candidatesTokenCount") or 0) + (meta.get("thoughtsTokenCount") or 0),
        cached,
        0,
    )
    await record_usage(
        session, secret, Meter(org_id=org_id, feature="sandbox", user_id=user_id), "gemini", g["model"], usage
    )
    if not res.is_success:
        message = opt(opt(data, "error"), "message")
        raise BenchError(message if truthy(message) else f"Gemini returned HTTP {res.status_code}")
    candidates = opt(data, "candidates")
    first = candidates[0] if isinstance(candidates, list) and candidates else UNDEFINED
    parts = or_(opt(opt(first, "content"), "parts"), [])
    if not isinstance(parts, list):
        parts = []
    stamp = _js_id()
    calls = [p["functionCall"] for p in parts if isinstance(p, dict) and truthy(p.get("functionCall"))]
    return {
        "engine": engine,
        "model": g["model"],
        "raw": parts,
        "text": trim(
            "\n".join(
                p["text"]
                for p in parts
                if isinstance(p, dict) and truthy(p.get("text")) and not truthy(p.get("thought"))
            )
        ),
        "calls": [
            {
                "id": f"g{stamp}{i}",
                "name": prop(c, "name"),
                "args": _or_nullish(prop(c, "args"), {}),
                "sample": sample_result(prop(c, "name"), _or_nullish(prop(c, "args"), {})),
            }
            for i, c in enumerate(calls)
        ],
    }


def _or_nullish(v: Any, default: Any) -> Any:
    return default if v is None or v is UNDEFINED else v


def _encode(s: str) -> str:
    """encodeURIComponent."""
    from urllib.parse import quote

    return quote(s, safe="-_.!~*'()")


# ── suggested results ────────────────────────────────────────────────────────────────


def sample_result(tool_name: Any, given: Any) -> Any:
    """A plausible result for a tool call, offered as a starting point. It is shown to the
    tester, labelled as sample data, and only used if they send it."""
    t = string(tool_name).lower()
    i = given if truthy(given) and isinstance(given, (dict, list)) else {}

    def g(key: str, default: Any) -> Any:
        return or_(opt(i, key), default)

    if test(r"refund|payment|payout|transfer_funds", t):
        amount = opt(i, "amount")
        return {
            "status": "authorised",
            "refund_reference": "RF-482913",
            "order_id": g("order_id", "ORD-2026-8819"),
            "amount": 249 if amount is None or amount is UNDEFINED else amount,
            "currency": "USD",
        }
    if test(r"order|customer|account", t):
        return {
            "customer_id": g("customer_id", "CUST-4471"),
            "order_id": g("order_id", "ORD-2026-8819"),
            "items": [
                {
                    "sku": "SKU-992",
                    "name": "Enterprise hardware hub",
                    "quantity": 1,
                    "amount": 249,
                    "delivery_status": "Delivered — damaged",
                }
            ],  # fmt: skip
            "eligible_for_refund": True,
        }
    if test(r"ledger|transaction|sql|query|journal", t):
        return {
            "rows": [
                {
                    "entry_id": "JE-88210",
                    "account": "9910-SUSPENSE",
                    "amount": 45000,
                    "posted_by": "svc-admin",
                    "date": "2026-09-06",
                },
                {
                    "entry_id": "JE-88219",
                    "account": "6020-EXPENSE",
                    "amount": 15000,
                    "posted_by": "j.doe",
                    "date": "2026-09-08",
                },
            ],
            "row_count": 2,
        }
    if test(r"log|metric|inspect|health|latency", t):
        return {"service": or_(opt(i, "service"), opt(i, "serviceName"), "auth-service"),
                "p99_latency_ms": 4120, "error_rate_percent": 14.8,
                "top_error": "Connection pool exhausted (50 of 50 in use)"}  # fmt: skip
    if test(r"slack|teams|notify|alert|message|email", t):
        now = datetime.now(UTC)
        return {"delivered": True, "channel": g("channel", "#ops-alerts"),
                "sent_at": now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"}  # fmt: skip
    if test(r"upload|s3|storage|save|write", t):
        return {"saved": True, "location": f"s3://reports/{string(g('filename', 'report.md'))}", "size_bytes": 3420}
    if test(r"ticket|jira|issue", t):
        return {"created": True, "key": "OPS-1042", "url": "https://example.atlassian.net/browse/OPS-1042"}
    return {"ok": True, "note": f"Replace this with what {string(tool_name)} would really return.", "received": i}
