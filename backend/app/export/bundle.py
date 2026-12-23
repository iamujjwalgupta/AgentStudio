"""Turns an agent into a package that runs on its own, outside Agent Studio: a
port of generateExportBundle and createExportZip (src/lib/agent-exporter.ts).

The package keeps the agent's approval rule: an action that asks first in Agent
Studio is held here too, and runs only once someone approves it. Actions that
depend on the workspace (its documents, its other agents) are left out and
listed as such.

The code templates themselves (the Node and Python runners, servers, handlers
and Dockerfiles) are not retyped: templates.json is generated from the
TypeScript file (tests/fixtures/make_export_templates.mjs), and this module
assembles them exactly as it does. Checked file by file against the TypeScript
(tests/fixtures/export_vectors.json, and every agent in a real workspace).
"""

import contextlib
import copy
import io
import json
import re
import secrets
import zipfile
from pathlib import Path
from typing import Any, Literal

from app.export.js import UNDEFINED, get, nullish, num_str, number, or_, stringify, text, truthy
from app.export.prompt import build_system_prompt
from app.security import worker_keys

T = json.loads((Path(__file__).with_name("templates.json")).read_text(encoding="utf-8"))
TOOL_DEFS: dict[str, dict[str, Any]] = {t["id"]: t for t in T["TOOLS"]}
UNKNOWN = {"works": False, "note": "Only available inside Agent Studio.", "env": []}

Target = Literal["gcp", "aws", "azure", "docker", "python"]
Runtime = Literal["container", "serverless"]
TARGETS = ("gcp", "aws", "azure", "docker", "python")
RUNTIMES = ("container", "serverless")


def slugify(value: str) -> str:
    return re.sub(r"^-+|-+$", "", re.sub(r"[^a-z0-9]+", "-", value.lower())) or "agent"


def runtime_for(target: str, runtime: str) -> str:
    """Runtime choice only means something where a platform offers both."""
    return runtime if target in ("gcp", "aws") else "container"


def _tools(spec: dict[str, Any]) -> list[Any]:
    tools = or_(get(spec, "tools"), [])
    return tools if isinstance(tools, list) else []


# ---- actions -----------------------------------------------------------------------


def export_actions(spec: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for t in _tools(spec):
        tid = get(t, "id")
        d = TOOL_DEFS.get(tid) if isinstance(tid, str) else None
        s = T["SUPPORT"].get(tid, UNKNOWN) if isinstance(tid, str) else UNKNOWN
        out.append(
            {
                "id": tid,
                "label": nullish(d["label"] if d else UNDEFINED, tid),
                "gate": "approval" if get(t, "gate") == "approval" else "auto",
                "works": bool(d) and bool(s["works"]),
                "note": s["note"],
                "env": s["env"],
            }
        )
    return out


def tool_definitions(
    actions: list[dict[str, Any]], has_skills: bool, skill_files: bool = False
) -> list[dict[str, Any]]:
    """Tool definitions for the model, without Agent Studio's own arguments."""
    out = []
    for a in actions:
        if not a["works"]:
            continue
        d = TOOL_DEFS[a["id"]]
        schema = copy.deepcopy(d["schema"])
        if isinstance(schema.get("properties"), dict):
            for k in ("connection", "document", "source_document", "drop_rows"):
                schema["properties"].pop(k, None)
        if isinstance(schema.get("required"), list):
            schema["required"] = [r for r in schema["required"] if r != "connection"]
        out.append({"name": d["id"], "description": d["description"], "input_schema": schema})
    if has_skills:
        a_file = {"type": "string", "description": "To read one of the skill's files: its path as listed"}
        out.append(
            {
                "name": "load_skill",
                "description": "Read the full instructions of one of your skills before doing the work it covers.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "The skill's name"},
                        **({"file": a_file} if skill_files else {}),
                    },
                    "required": ["name"],
                },
            }
        )
    return out


# ---- settings -------------------------------------------------------------------------


def default_model(spec: dict[str, Any]) -> str:
    model = text(or_(get(spec, "model"), ""))
    return model if model in T["GEMINI_MODELS"] else T["MODEL"]


def env_vars(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    keys = ["GEMINI_API_KEY", "AGENT_API_TOKEN", "GEMINI_MODEL"]
    if any(a["works"] and a["gate"] == "approval" for a in actions):
        keys.append("APPROVE_ALL_ACTIONS")
    for a in actions:
        if a["works"]:
            for k in a["env"]:
                if k not in keys:
                    keys.append(k)
    return [{"key": k, **T["ENV"][k]} for k in keys]


def env_example(name: str, variables: list[dict[str, Any]], token: str | None = None) -> str:
    token = token or secrets.token_hex(24)
    lines = [
        f'# Settings for "{name}". Copy to .env and fill in; never commit .env.',
        "# Lines starting with # are optional.",
        "",
    ]
    for v in variables:
        lines.append(f"# {v['description']}{'' if v['required'] else f' (optional, e.g. {v["hint"]})'}")
        if v["key"] == "AGENT_API_TOKEN":
            lines.append(f"{v['key']}={token}")
        elif v["required"]:
            lines.append(f"{v['key']}=")
        else:
            lines.append(f"# {v['key']}={v['hint']}")
        lines.append("")
    return "\n".join(lines)


def not_carried(spec: dict[str, Any], actions: list[dict[str, Any]]) -> list[str]:
    """What the agent has in Agent Studio that does not come with the package."""
    out = []
    if any(a["works"] and a["gate"] == "approval" for a in actions):
        out.append(
            "The Approvals inbox: held actions come back in the response, and you approve them with POST /approve."
        )
    out.append("Run history, the audit trail and usage limits.")
    guard = get(spec, "guardrails")
    if truthy(get(guard, "dlpEnabled")):
        out.append("Masking of personal data (DLP) on inputs and answers.")
    rpm = get(guard, "rateLimitRpm")
    if truthy(rpm):
        out.append(f"The limit of {text(rpm)} calls a minute.")
    if get(get(spec, "trigger"), "type") == "schedule":
        out.append("Its schedule: have a scheduler (Cloud Scheduler, EventBridge, cron) call POST /run.")
    if truthy(get(get(spec, "swarm"), "enabled")):
        out.append("Its team of agents: the package runs this agent alone.")
    for a in actions:
        if not a["works"]:
            out.append(f"{text(a['label'])}: {a['note']}")
    sources = or_(get(spec, "sources"), [])
    if (isinstance(sources, list) and len(sources)) or any(a["works"] and a["env"] for a in actions):
        out.append("This workspace's connections: the package uses its own settings (.env) instead.")
    return out


# ---- the runners ------------------------------------------------------------------------


def _comment_safe(s: str) -> str:
    return re.sub(r"[\r\n]+", " ", s.replace("*/", "* /"))


def _version_label(version: int | None) -> str:
    return f"version {version}" if version else "unpublished draft"


def _skill_dict(skills: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        s["name"]: {
            "name": s["name"],
            "label": s["label"],
            "instructions": s["instructions"],
            **({"files": files} if (files := _text_files(s)) else {}),
        }
        for s in skills
    }


def _text_files(skill: dict[str, Any]) -> dict[str, str]:
    """The files of a skill that an agent can read."""
    out = {}
    for path, data in (skill.get("contents") or {}).items():
        with contextlib.suppress(UnicodeDecodeError):
            out[path] = data.decode("utf-8")
    return out


# How an exported agent reads a skill's files: load_skill lists them, and gives one when asked.
# Only in an agent whose skills have files, so every other export stays as it was.
_READS_FILES = {
    "NODE_CORE": (
        "  return { skill: skill.label, instructions: skill.instructions };\n",
        "  const files = skill.files || {};\n"
        "  if (input.file) return Object.hasOwn(files, input.file) ? { file: input.file, content: files[input.file] }"
        ' : { error: "No such file. Available: " + Object.keys(files).join(", ") };\n'
        "  return { skill: skill.label, instructions: skill.instructions, files: Object.keys(files) };\n",
    ),
    "PY_CORE": (
        '    return {"skill": skill["label"], "instructions": skill["instructions"]}\n',
        '    files = skill.get("files", {})\n'
        '    if inp.get("file"):\n'
        '        if inp["file"] in files:\n'
        '            return {"file": inp["file"], "content": files[inp["file"]]}\n'
        '        return {"error": f"No such file. Available: {\', \'.join(files)}"}\n'
        '    return {"skill": skill["label"], "instructions": skill["instructions"], "files": list(files)}\n',
    ),
}


def _has_files(skills: list[dict[str, Any]]) -> bool:
    return any(_text_files(s) for s in skills)


def _agent_tools(b: dict[str, Any]) -> list[dict[str, Any]]:
    return tool_definitions(b["actions"], len(b["skills"]) > 0, _has_files(b["skills"]))


def _core(which: str, skills: list[dict[str, Any]]) -> str:
    core: str = T[which]
    if not _has_files(skills):
        return core
    before, after = _READS_FILES[which]
    assert core.count(before) == 1, which
    return core.replace(before, after)


def _action_meta(actions: list[dict[str, Any]]) -> dict[str, Any]:
    return {a["id"]: {"label": a["label"], "approval": a["gate"] == "approval"} for a in actions if a["works"]}


def _max_steps(spec: dict[str, Any]) -> str:
    n = number(get(get(spec, "guardrails"), "maxSteps"))
    return num_str(n) if truthy(n) else "12"


def _py_value(v: Any) -> str:
    """A Python expression for a JSON value: json.loads of a string literal."""
    return f"json.loads({stringify(stringify(v))})"


def build_node_runner(b: dict[str, Any]) -> str:
    working = [a for a in b["actions"] if a["works"]]
    ids = {a["id"] for a in working}

    def has(*x: str) -> bool:
        return any(i in ids for i in x)

    imports = [
        'import crypto from "crypto";',
        'import pg from "pg";' if has("sql_query", "sql_execute") else "",
        'import nodemailer from "nodemailer";' if has("send_email") else "",
        'import fs from "fs/promises";\nimport path from "path";' if has("write_file") else "",
        'import net from "net";\nimport tls from "tls";' if has("kv_get", "kv_set") else "",
    ]
    return "\n".join(
        [
            "/**",
            f" * {_comment_safe(b['name'])}: exported from Agent Studio ({_version_label(b['version'])}).",
            " * The agent's instructions, skills and actions, runnable on their own. Actions",
            " * that need approval in Agent Studio are held here too: they come back in",
            " * heldActions and run only when approved (see README.md).",
            " */",
            "",
            *[i for i in imports if i],
            "",
            "// Settings from a local .env file when there is one (Node 20.12+); platforms set them directly.",
            'if (typeof process.loadEnvFile === "function") {',
            "  try { process.loadEnvFile(); } catch { /* no .env file */ }",
            "}",
            "",
            f"export const AGENT = {stringify({'name': b['name'], 'version': b['version']})};",
            f"export const MODEL = process.env.GEMINI_MODEL || {stringify(default_model(b['spec']))};",
            f"const MAX_STEPS = {_max_steps(b['spec'])};",
            'const APPROVE_ALL = process.env.APPROVE_ALL_ACTIONS === "true";',
            "",
            f"export const SYSTEM_PROMPT = {stringify(b['system_prompt'])};",
            "",
            f"const SKILLS = {stringify(_skill_dict(b['skills']), 2)};",
            "",
            "// The actions this agent may take, and whether each waits for a person's approval.",
            f"export const ACTIONS = {stringify(_action_meta(b['actions']), 2)};",
            "",
            f"export const TOOLS = {stringify(_agent_tools(b), 2)};",
            _core("NODE_CORE", b["skills"]),
            T["NODE_JIRA"] if has("jira_create_issue", "jira_search_issues") else "",
            T["NODE_REDIS"] if has("kv_get", "kv_set") else "",
            # Array.join writes a missing entry as nothing.
            "const RUN = {" + "\n".join(T["NODE_ACTIONS"].get(a["id"], "") for a in working) + "\n};",
            T["NODE_CLI"],
        ]
    )


def build_package_json(slug: str, b: dict[str, Any], target: str, runtime: str) -> str:
    deps: dict[str, str] = {}
    for a in b["actions"]:
        if a["works"]:
            deps.update(T["SUPPORT"].get(a["id"], {}).get("node") or {})
    gcf = target == "gcp" and runtime == "serverless"
    if gcf:
        deps["@google-cloud/functions-framework"] = "^3.4.2"
    pkg: dict[str, Any] = {
        "name": slug,
        "version": text(nullish(b["version"], 0)) + ".0.0",
        "private": True,
        "description": or_(get(b["spec"], "purpose"), f"Exported agent: {b['name']}"),
        "type": "module",
        "engines": {"node": ">=20.12"},
        "scripts": {
            "start": "functions-framework --target=agentFunction" if gcf else "node server.mjs",
            "ask": "node runner.mjs",
        },
        "dependencies": deps,
    }
    if gcf:
        pkg["main"] = "handler.mjs"
    return stringify(pkg, 2) + "\n"


def build_python_runner(b: dict[str, Any]) -> str:
    working = [a for a in b["actions"] if a["works"]]
    ids = {a["id"] for a in working}

    def has(*x: str) -> bool:
        return any(i in ids for i in x)

    imports = [
        "import base64",
        "import json",
        "import os",
        "import re",
        "import sys",
        "import time",
        "from pathlib import Path",
        "import smtplib\nfrom email.message import EmailMessage" if has("send_email") else "",
        "",
        "import uuid",
        "import requests",
        "import psycopg\nfrom psycopg.rows import dict_row" if has("sql_query", "sql_execute") else "",
        "import boto3" if has("s3_upload_file") else "",
        "import redis" if has("kv_get", "kv_set") else "",
    ]
    return "\n".join(
        [
            '"""',
            f"{b['name'].replace(chr(34) * 3, chr(39) * 3)}: exported from Agent Studio "
            f"({_version_label(b['version'])}).",
            "The agent's instructions, skills and actions, runnable on their own. Actions that",
            "need approval in Agent Studio are held here too: they come back in heldActions and",
            "run only when approved (see README.md).",
            '"""',
            "",
            *[i for i in imports if i != ""],
            "",
            "try:  # settings from a local .env file when there is one; platforms set them directly",
            "    from dotenv import load_dotenv",
            "    load_dotenv()",
            "except ImportError:",
            "    pass",
            "",
            f"AGENT = {_py_value({'name': b['name'], 'version': b['version']})}",
            f'MODEL = os.environ.get("GEMINI_MODEL") or {stringify(default_model(b["spec"]))}',
            f"MAX_STEPS = {_max_steps(b['spec'])}",
            'APPROVE_ALL = os.environ.get("APPROVE_ALL_ACTIONS", "").lower() == "true"',
            "",
            f"SYSTEM_PROMPT = {_py_value(b['system_prompt'])}",
            f"SKILLS = {_py_value(_skill_dict(b['skills']))}",
            "# The actions this agent may take, and whether each waits for a person's approval.",
            f"ACTIONS = {_py_value(_action_meta(b['actions']))}",
            f"TOOLS = {_py_value(_agent_tools(b))}",
            _core("PY_CORE", b["skills"]),
            T["PY_JIRA"] if has("jira_create_issue", "jira_search_issues") else "",
            T["PY_GITHUB"] if has("github_create_issue", "github_read_file") else "",
            T["PY_REDIS"] if has("kv_get", "kv_set") else "",
            *[text(T["PY_ACTIONS"].get(a["id"], UNDEFINED)) + "\n" for a in working],
            "RUN = {" + "".join(f"\n    {stringify(a['id'])}: {a['id']}," for a in working) + "\n}",
            T["PY_RUN"],
        ]
    )


def build_python_requirements(b: dict[str, Any]) -> str:
    reqs = [
        "requests>=2.31.0",
        "fastapi>=0.110.0",
        "uvicorn[standard]>=0.28.0",
        "pydantic>=2.0.0",
        "python-dotenv>=1.0.0",
    ]
    for a in b["actions"]:
        if a["works"]:
            for r in T["SUPPORT"].get(a["id"], {}).get("python") or []:
                if r not in reqs:
                    reqs.append(r)
    return "\n".join(reqs) + "\n"


# ---- deploying ----------------------------------------------------------------------------


def _env_check(variables: list[dict[str, Any]]) -> str:
    keys = " ".join(v["key"] for v in variables if v["required"])
    return f"""if [ ! -f .env ]; then
  echo "Copy .env.example to .env and fill it in first."
  exit 1
fi
for KEY in {keys}; do
  if ! grep -q "^$KEY=." .env; then
    echo "$KEY is empty in .env. Fill it in first."
    exit 1
  fi
done
"""


def build_deploy(
    slug: str, target: str, runtime: str, variables: list[dict[str, Any]], uses_s3: bool
) -> dict[str, str]:
    lambda_ = target == "aws" and runtime == "serverless"
    head = (
        "#!/usr/bin/env bash\n"
        f"# Deploys this agent.{'' if lambda_ else ' Reads its settings from .env (copied from .env.example).'}\n"
        "set -euo pipefail\n"
        'cd "$(dirname "$0")"\n\n'
        f"{'' if lambda_ else _env_check(variables)}"
    )

    if target == "gcp":
        cmd = (
            f'gcloud run deploy "{slug}" --source . --region "$REGION" --allow-unauthenticated --timeout 900 '
            '--env-vars-file "$ENV_FILE"'
            if runtime == "container"
            else f'gcloud functions deploy "{slug}" --gen2 --runtime nodejs22 --entry-point agentFunction --source . '
            '--region "$REGION" --trigger-http --allow-unauthenticated --timeout 540 --env-vars-file "$ENV_FILE"'
        )
        return {
            "script": f"""{head}
REGION="${{REGION:-us-central1}}"
{T["GCP_ENV_FILE"]}
# Public URL; every call must still carry AGENT_API_TOKEN.
{cmd}
rm -f "$ENV_FILE"
""",
            "command": cmd.replace(' --env-vars-file "$ENV_FILE"', " --env-vars-file env.yaml", 1).replace(
                '"$REGION"', "us-central1"
            ),
        }

    if lambda_:
        s3 = (
            'echo "S3 uploads use the function\'s own role (granted in template.yaml), not access keys."\n'
            if uses_s3
            else ""
        )
        return {
            "script": f"""{head}
# SAM asks for each setting (from template.yaml) on the first deploy and remembers them.
sam build
rm -f .aws-sam/build/AgentFunction/.env
sam deploy --guided
{s3}""",
            "command": "sam build && sam deploy --guided",
        }

    if target == "aws":
        ecr = '"$ACCOUNT.dkr.ecr.$REGION.amazonaws.com"'
        return {
            "script": f"""{head}
REGION="$(aws configure get region || echo us-east-1)"
ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
IMAGE="$ACCOUNT.dkr.ecr.$REGION.amazonaws.com/{slug}:latest"

aws ecr describe-repositories --repository-names "{slug}" --region "$REGION" >/dev/null 2>&1 || \\
  aws ecr create-repository --repository-name "{slug}" --region "$REGION" >/dev/null
aws ecr get-login-password --region "$REGION" | docker login --username AWS --password-stdin {ecr}
docker build --platform linux/amd64 -t "$IMAGE" .
docker push "$IMAGE"

echo ""
echo "Image pushed: $IMAGE"
echo "Create an App Runner service from it (port 8080) and add the settings from .env"
echo "as environment variables, keeping the secret ones in Secrets Manager."
""",
            "command": "./deploy.sh  (pushes the image to ECR for App Runner)",
        }

    if target == "azure":
        return {
            "script": f"""{head}
RESOURCE_GROUP="{slug}-rg"
LOCATION="eastus"

# Settings from .env become the app's environment variables.
set --
while IFS= read -r LINE || [ -n "$LINE" ]; do
  case "$LINE" in ''|'#'*) continue ;; esac
  set -- "$@" "$LINE"
done < .env

az group create --name "$RESOURCE_GROUP" --location "$LOCATION" >/dev/null
az containerapp up \\
  --name "{slug}" \\
  --resource-group "$RESOURCE_GROUP" \\
  --location "$LOCATION" \\
  --source . \\
  --ingress external \\
  --target-port 8080 \\
  --env-vars "$@"
""",
            "command": f"az containerapp up --name {slug} --source . --ingress external --target-port 8080",
        }

    if target == "python":
        return {
            "script": f"""{head}
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python3 main.py
""",
            "command": "pip install -r requirements.txt && python3 main.py",
        }

    return {
        "script": f"""{head}
docker build -t "{slug}" .
docker rm -f "{slug}" >/dev/null 2>&1 || true
docker run -d --name "{slug}" -p 8080:8080 --env-file .env "{slug}"
echo "Running on http://localhost:8080. Logs: docker logs -f {slug}"
""",
        "command": "docker compose up --build",
    }


_LAMBDA_RESERVED = {"AWS_REGION", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"}


def _pascal(key: str) -> str:
    return "".join(p[:1].upper() + p[1:] for p in key.lower().split("_"))


def build_sam_template(slug: str, name: str, variables: list[dict[str, Any]], uses_s3: bool) -> str:
    params = [v for v in variables if v["key"] not in _LAMBDA_RESERVED]
    secret = re.compile(r"KEY|TOKEN|PASS|SECRET|URL$")
    param_text = "\n".join(
        f"  {_pascal(v['key'])}:\n    Type: String\n    Description: {stringify(v['description'])}"
        f"{'' if v['required'] else chr(10) + '    Default: ""'}"
        f"{chr(10) + '    NoEcho: true' if secret.search(v['key']) else ''}"
        for v in params
    )
    env_text = "\n".join(f"          {v['key']}: !Ref {_pascal(v['key'])}" for v in params)
    s3 = "\n      Policies:\n        - S3WritePolicy:\n            BucketName: !Ref AwsS3Bucket" if uses_s3 else ""
    return f"""AWSTemplateFormatVersion: "2010-09-09"
Transform: AWS::Serverless-2016-10-31
Description: {stringify(name + " (exported from Agent Studio)")}

Parameters:
{param_text}

Resources:
  AgentFunction:
    Type: AWS::Serverless::Function
    Properties:
      FunctionName: {slug}
      CodeUri: ./
      Handler: handler.handler
      Runtime: nodejs22.x
      Timeout: 900
      MemorySize: 512
      FunctionUrlConfig:
        AuthType: NONE
      Environment:
        Variables:
{env_text}{s3}

Outputs:
  FunctionUrl:
    Description: Call POST on this URL with Authorization Bearer AGENT_API_TOKEN
    Value: !GetAtt AgentFunctionUrl.FunctionUrl
"""


# ---- README -------------------------------------------------------------------------------


def _provider_of(spec: dict[str, Any]) -> str:
    p = get(spec, "provider")
    return p if isinstance(p, str) and p in T["PROVIDER_LABELS"] else "gemini"


def _here(a: dict[str, Any]) -> str:
    if not a["works"]:
        return "Not in this package"
    return "Waits for approval" if a["gate"] == "approval" else "Runs by itself"


def build_readme(
    b: dict[str, Any],
    target: str,
    runtime: str,
    variables: list[dict[str, Any]],
    deploy_command: str,
    carried: list[str],
) -> str:
    platform = T["PLATFORM"][f"{target}:{runtime}"]
    node = target != "python"
    working = [a for a in b["actions"] if a["works"]]
    held = [a for a in working if a["gate"] == "approval"]
    lambda_ = target == "aws" and runtime == "serverless"
    gcf = target == "gcp" and runtime == "serverless"
    fence = "```"
    fn = lambda_ or gcf
    run_url = "<function URL>" if fn else "http://localhost:8080/run"
    approve_url = "<function URL>" if fn else "http://localhost:8080/approve"
    spec = b["spec"]
    purpose = get(spec, "purpose")

    if b["actions"]:
        action_rows = "\n".join(f"| {text(a['label'])} | {_here(a)} | {a['note'] or '—'} |" for a in b["actions"])
    else:
        action_rows = "| (none) | | This agent only reads its instructions and answers. |"

    provider = _provider_of(spec)
    provider_note = (
        f"\n\n> In Agent Studio this agent runs on {T['PROVIDER_LABELS'][provider]}. The exported package runs\n"
        "> on Gemini instead: set `GEMINI_API_KEY`, and check its answers before relying on them."
        if provider != "gemini"
        else ""
    )

    approvals = ""
    if held:
        first = held[0]["id"]
        body = (
            f'{{"approve": {{"action": "{first}", "input": {{ ... }}}}}}'
            if fn
            else f'{{"action": "{first}", "input": {{ ... }}}}'
        )
        approvals = f"""
## Approvals

In Agent Studio a person approves {", ".join(text(a["label"]).lower() for a in held)} before it happens.
The package keeps that rule. When the agent reaches one of these actions it is **not carried
out**: the run finishes with `"status": "needs_approval"` and the exact request in
`heldActions`. After someone has checked it, send it back to carry it out:

{fence}bash
curl -X POST {approve_url} \\
  -H "Authorization: Bearer $AGENT_API_TOKEN" \\
  -H "Content-Type: application/json" \\
  -d '{body}'
{fence}

Only actions that need approval are accepted there. To let them run without asking,
set `APPROVE_ALL_ACTIONS=true`. Nobody will check them first.
"""

    settings_rows = "\n".join(
        f"| `{v['key']}` | {'Yes' if v['required'] else 'No'} | {v['description']} |" for v in variables
    )
    try_install = "npm install" if node else "pip install -r requirements.txt"
    try_run = (
        'node runner.mjs "What should I look at first?"' if node else 'python runner.py "What should I look at first?"'
    )
    start = ("npm start" if gcf else "node server.mjs") if node else "python main.py"
    call_url = ("http://localhost:8080" if gcf else "http://localhost:8080/run") if fn else run_url
    tail = (
        (
            "\nSAM asks for each setting on the first deploy. The function URL is public, so every call must carry "
            "`AGENT_API_TOKEN`; direct invocations from AWS (EventBridge, Step Functions) are allowed by IAM instead.\n"
            if lambda_
            else ""
        )
        + (
            "\nThe script pushes the image to Amazon ECR. Create the App Runner service from that image in the "
            "console (port 8080) and add the settings there.\n"
            if target == "aws" and runtime == "container"
            else ""
        )
        + (
            '\nThe function answers at its URL (no /run path): POST a run, or `{"approve": {...}}` to approve.\n'
            if gcf
            else ""
        )
    )
    carried_text = "\n".join(f"- {c}" for c in carried)

    return f"""# {b["name"]}

Exported from Agent Studio: {_version_label(b["version"])}, packaged for **{platform}**.
{f"{chr(10)}{text(purpose)}{chr(10)}" if truthy(purpose) else ""}
This is the agent on its own: its instructions (`system_prompt.txt`), skills and
actions, and a small service to call it. It runs on your Google Gemini key.{provider_note}

## What it can do

| Action | Here | Notes |
| :--- | :--- | :--- |
{action_rows}
{approvals}
## Settings

Copy `.env.example` to `.env` and fill it in. `AGENT_API_TOKEN` is already filled with a
random value made for this download; callers send it as `Authorization: Bearer <token>`, and
while it is empty every call is refused. Keep `.env` out of version control and out of images
(`.dockerignore` and `.gcloudignore` already leave it out).

| Setting | Needed | What it is |
| :--- | :--- | :--- |
{settings_rows}

## Try it on your computer

{fence}bash
{try_install}
{try_run}
{fence}

Or start the service{" (the same code the function uses)" if fn else ""} and call it:

{fence}bash
{start}

curl -X POST {call_url} \\
  -H "Authorization: Bearer $AGENT_API_TOKEN" \\
  -H "Content-Type: application/json" \\
  -d '{{"input": "What should I look at first?", "inputs": {{}}}}'
{fence}

The answer:

{fence}json
{{
  "status": "completed | needs_approval | stopped_at_step_limit",
  "output": "The agent's answer",
  "heldActions": [{{ "action": "...", "label": "...", "input": {{}} }}],
  "steps": [{{ "action": "...", "status": "done | held | failed | skipped", "output": {{}} }}],
  "usage": {{ "model": "...", "inputTokens": 0, "outputTokens": 0 }}
}}
{fence}

## Deploy to {platform}

{fence}bash
chmod +x deploy.sh && ./deploy.sh
{fence}

That runs: `{deploy_command}`.
{tail}
## What stays in Agent Studio

{carried_text}
"""


# ---- the bundle ----------------------------------------------------------------------------


def export_prompt(
    spec: dict[str, Any], connection_names: dict[str, str], skills: list[dict[str, Any]], actions: list[dict[str, Any]]
) -> str:
    """The system prompt, with the approval rule rewritten for a runtime nobody watches live."""
    working = {a["id"] for a in actions if a["works"]}
    runnable = {**spec, "tools": [t for t in _tools(spec) if get(t, "id") in working]}
    return (
        build_system_prompt(runnable, connection_names, skills)
        .replace("operating inside Agent Studio", "exported from Agent Studio", 1)
        .replace(
            "Call them normally; a person will review the exact payload.",
            "Call them normally; they are held until a person approves the exact request, so say in your answer "
            "what is waiting.",
            1,
        )
    )


def generate_export_bundle(
    *,
    spec: dict[str, Any],
    agent_name: Any,
    version: int | None,
    target: str,
    runtime: str,
    skills: list[dict[str, Any]],
    skills_withheld: bool = False,
    connections: list[dict[str, Any]],
    token: str | None = None,
) -> dict[str, Any]:
    """The package as files and a summary of what it does and needs. `token` fixes the
    access token written into .env.example (random otherwise, as in the TypeScript)."""
    runtime = runtime_for(target, runtime)
    spec = worker_keys.without(spec)
    name = text(or_(agent_name, get(spec, "name"), "Agent"))
    slug = slugify(name)
    connection_names = {c["id"]: c["name"] for c in connections}

    actions = export_actions(spec)
    system_prompt = export_prompt(spec, connection_names, skills, actions)
    variables = env_vars(actions)
    b = {
        "spec": spec,
        "name": name,
        "version": version,
        "system_prompt": system_prompt,
        "skills": skills,
        "actions": actions,
    }
    uses_s3 = any(a["works"] and a["id"] == "s3_upload_file" for a in actions)
    carried = not_carried(spec, actions)
    deploy = build_deploy(slug, target, runtime, variables, uses_s3)

    files: list[dict[str, str]] = []

    def add(path: str, language: str, description: str, content: str) -> None:
        files.append({"path": path, "language": language, "description": description, "content": content})

    add(
        "README.md",
        "markdown",
        "What the package does, its settings, and how to run and deploy it",
        build_readme(b, target, runtime, variables, deploy["command"], carried),
    )
    if target == "python":
        add("runner.py", "python", "The agent: its instructions, actions and the approval rule", build_python_runner(b))
        add("main.py", "python", "HTTP service: POST /run, POST /approve, GET /health", T["PY_SERVER"])
        add("requirements.txt", "text", "Python packages", build_python_requirements(b))
        add("Dockerfile", "dockerfile", "Container image", T["PY_DOCKERFILE"])
        add(
            "Procfile",
            "text",
            "Start command for Heroku-style platforms",
            "web: uvicorn main:app --host 0.0.0.0 --port ${PORT:-8080}\n",
        )
    else:
        add(
            "runner.mjs",
            "javascript",
            "The agent: its instructions, actions and the approval rule",
            build_node_runner(b),
        )
        add(
            "server.mjs", "javascript", "HTTP service: POST /run, POST /approve, GET /health", T["NODE_SERVER"].lstrip()
        )
        if target == "aws" and runtime == "serverless":
            add("handler.mjs", "javascript", "AWS Lambda entry point", T["LAMBDA_HANDLER"].lstrip())
        if target == "gcp" and runtime == "serverless":
            add("handler.mjs", "javascript", "Cloud Functions entry point", T["GCF_HANDLER"].lstrip())
        add("package.json", "json", "Node.js packages", build_package_json(slug, b, target, runtime))
        add("Dockerfile", "dockerfile", "Container image", T["NODE_DOCKERFILE"])
    if target == "aws" and runtime == "serverless":
        add(
            "template.yaml",
            "yaml",
            "AWS SAM template: the function, its URL and settings",
            build_sam_template(slug, name, variables, uses_s3),
        )

    add(
        "docker-compose.yml",
        "yaml",
        "Run the container locally",
        f'services:\n  {slug}:\n    build: .\n    ports:\n      - "8080:8080"\n    env_file:\n      - .env\n'
        "    restart: unless-stopped\n",
    )
    add(".env.example", "shell", "The settings it needs; copy to .env", env_example(name, variables, token))
    add("deploy.sh", "shell", f"Deploys to {T['PLATFORM'][f'{target}:{runtime}']}", deploy["script"])
    add("system_prompt.txt", "text", "The instructions the agent runs with", system_prompt + "\n")
    add(
        "agent.json",
        "json",
        "The agent's definition in Agent Studio",
        stringify({"name": name, "version": version, "spec": spec}, 2) + "\n",
    )
    for s in skills:
        desc = f"> {text(s.get('description'))}\n\n" if truthy(s.get("description")) else ""
        label = text(s.get("label"))
        add(
            f"skills/{s['name']}.md",
            "markdown",
            f"Skill: {label}",
            f"# {label}\n\n{desc}{text(s.get('instructions'))}\n",
        )
        readable = _text_files(s)
        for path, body in readable.items():
            add(f"skills/{s['name']}/{path}", "text", f"A file of the skill {label}", body)
        left = [p for p in s.get("contents") or {} if p not in readable]
        if left:
            files[-1 - len(readable)]["content"] += f"\nNot in this package, as they are not text: {', '.join(left)}\n"
    ignore = ".env\nnode_modules/\n.venv/\n__pycache__/\noutput/\n.aws-sam/\n"
    add(".gitignore", "text", "Keeps settings and build output out of version control", ignore)
    add(".dockerignore", "text", "Keeps settings out of the container image", ignore + ".git/\n")
    if target == "gcp":
        add(".gcloudignore", "text", "Keeps settings out of the upload to Google Cloud", ignore + ".git/\n")

    guard = get(spec, "guardrails")
    raw_inputs = or_(get(spec, "inputs"), [])
    return {
        "agentName": name,
        "slug": slug,
        "version": version,
        "target": target,
        "runtime": runtime,
        "files": files,
        "requiredEnvVars": variables,
        "deployCommand": deploy["command"],
        "actions": actions,
        "skills": [{"label": s["label"], "included": not skills_withheld} for s in skills],
        "notCarried": carried,
        "call": {
            "inputs": [
                {"key": get(i, "key"), "label": get(i, "label"), "required": truthy(get(i, "required"))}
                for i in (raw_inputs if isinstance(raw_inputs, list) else [])
            ],
            "rateLimitRpm": or_(get(guard, "rateLimitRpm"), 60),
            "dlp": truthy(get(guard, "dlpEnabled")),
        },
    }


def create_export_zip(bundle: dict[str, Any]) -> bytes:
    """Everything inside one folder named for the agent and platform; deploy.sh executable."""
    buf = io.BytesIO()
    folder = f"{bundle['slug']}-{bundle['target']}"
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in bundle["files"]:
            info = zipfile.ZipInfo(f"{folder}/{f['path']}")
            info.create_system = 3  # Unix, so the permissions below are honoured
            info.external_attr = (0o100755 if f["path"].endswith(".sh") else 0o100644) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, f["content"].encode("utf-8"))
    return buf.getvalue()
