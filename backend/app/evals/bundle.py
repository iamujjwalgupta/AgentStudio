"""One case with its agent and recording, as one file: what CI replays (evals/bundles/,
tests/test_evals_bundles.py). Dropping an exported file there makes the case a gate for every
later change to the platform, on both runtimes, with no key and no network.

A bundle holds the agent's instructions, the case, and the recorded replies and data, so it
can hold the workspace's own data: only people who may publish export one, and it belongs in a
repository only if its data does. It never holds a key or a connection's settings.
"""

import base64
import json
import re
from typing import Any

from app.domain.security_policy import checked_masking, masking_of
from app.engine.context import Deps
from app.engine.orchestrator import engine_of
from app.evals.cases import get_case
from app.evals.runner import CASE_FIELDS, Refused, case_hash, is_team, resolve_variant, spec_hash
from app.evals.session import FORMAT
from app.export.js import stringify
from app.export.prompt import normalise_inputs
from app.repositories import skill_versions
from app.repositories.security_policy import policy_of, save_policy
from app.repositories.skills import skills_for, spec_skill_ids
from app.security import worker_keys
from app.security.crypto import encrypt

PLACEHOLDER = "00000000-0000-4000-8000-{:012d}"


async def export(deps: Deps, org_id: str, agent: dict[str, Any], case_id: Any, version: Any) -> dict[str, Any]:
    case = await get_case(deps, agent["id"], case_id)
    spec = (await resolve_variant(deps, agent, {"version": version}, "a"))["spec"]
    if is_team(spec) or any(isinstance(t, dict) and t.get("id") == "invoke_agent" for t in spec.get("tools") or []):
        raise Refused("A case of an agent that works with other agents cannot be exported yet.")
    if any(i["type"] == "file" for i in normalise_inputs(spec.get("inputs"))):
        raise Refused("A case of an agent that takes files cannot be exported yet.")
    kept = await deps.one(
        """select case_hash, data::text as data from eval_recordings
            where case_id = cast(:c as uuid) and spec_hash = :h""",
        c=case["id"],
        h=spec_hash(spec),
    )
    if not kept or kept["case_hash"] != case_hash(case):
        raise Refused("Run this case live once first: there is no up-to-date recording of it to export.")
    recording = json.loads(kept["data"])
    ids = [s.get("connectionId") for s in spec.get("sources") or [] if isinstance(s, dict)]
    connections = await deps.q(
        """select id::text as id, name, kind from connections
            where org_id = cast(:o as uuid) and id::text = any(cast(:ids as text[]))""",
        o=org_id,
        ids=[str(i) for i in ids],
    )
    async with deps.session() as s:
        skills = await skills_for(s, org_id, spec_skill_ids(spec))
        files = {
            k["id"]: {
                path: base64.b64encode(data).decode()
                for path, data in (await skill_versions.contents(s, org_id, k["files"])).items()
            }
            for k in skills
        }
        masking = masking_of(await policy_of(s, org_id))
    # The workspace's own ids mean nothing elsewhere.
    renamed = {x["id"]: PLACEHOLDER.format(n) for n, x in enumerate([*connections, *skills], 1)}
    body = {
        "format": FORMAT,
        "agent": {
            "name": agent["name"],
            "spec": {k: v for k, v in worker_keys.without(spec).items() if k != "providerConnectionId"},
        },
        "case": {k: case[k] for k in ("name", *CASE_FIELDS, "checks")},
        "connections": connections,
        "skills": [
            {
                **{k: s[k] for k in ("id", "name", "label", "description", "instructions")},
                **({"files": f} if (f := files[s["id"]]) else {}),
            }
            for s in skills
        ],
        "recording": recording,
        # Whether its model was told text from outside as marked data; a bundle that does not say
        # was recorded before that existed (app/security/untrusted.py).
        "marks": deps.settings.mark_untrusted_output,
        # What its workspace masked, which changes what the model was told too.
        "masking": masking,
    }
    return json.loads(_swap(stringify(body) or "{}", renamed))


def _swap(s: str, ids: dict[str, str]) -> str:
    return re.sub("|".join(map(re.escape, ids)), lambda m: ids[m.group(0)], s) if ids else s


async def load(deps: Deps, user: dict[str, Any], bundle: dict[str, Any]) -> tuple[str, str]:
    """Puts a bundle into an (empty) workspace: its agent as version 1, its case and its
    recording, under a key that is never sent. Returns the agent and the case."""
    if bundle.get("format") != FORMAT:
        raise Refused("This file is not an exported evaluation case of this version.")
    org = user["org_id"]
    if bundle.get("masking"):
        async with deps.session() as s:
            await save_policy(s, org, user["id"], {"masking": checked_masking(bundle["masking"])})
    ids: dict[str, str] = {}
    first = bundle["recording"]["models"][0]["request"]
    model = first["model"]
    row = await deps.one(
        """insert into connections (org_id, name, kind, config, secret_enc)
           values (cast(:o as uuid), 'Recorded model', :k, cast(:c as jsonb), :s) returning id::text as id""",
        o=org,
        k=engine_of(bundle["agent"]["spec"]),
        c=stringify(
            {
                "model": model,
                "deployment": model,
                "endpoint": "https://model.invalid",
                "baseUrl": "https://model.invalid",
            }
        ),
        s=encrypt("recorded-key-never-sent", deps.secret),
    )
    for c in bundle.get("connections") or []:
        row = await deps.one(
            """insert into connections (org_id, name, kind, config) values (cast(:o as uuid), :n, :k, '{}')
               returning id::text as id""",
            o=org,
            n=c["name"],
            k=c["kind"],
        )
        assert row is not None
        ids[c["id"]] = row["id"]
    for k in bundle.get("skills") or []:
        row = await deps.one(
            """insert into skills (org_id, name, label, description, instructions)
               values (cast(:o as uuid), :n, :l, :d, :i) returning id::text as id""",
            o=org,
            n=k["name"],
            l=k["label"],
            d=k["description"],
            i=k["instructions"],
        )
        assert row is not None
        ids[k["id"]] = row["id"]
        if k.get("files"):
            async with deps.session() as s:
                given = {path: base64.b64decode(data) for path, data in k["files"].items()}
                await skill_versions.record(s, org, row["id"], user["id"], files=given)
                await s.commit()
    spec = json.loads(_swap(stringify(bundle["agent"]["spec"]) or "{}", ids))
    case = bundle["case"]
    row = await deps.one(
        """insert into agents (org_id, name, status, draft_spec, published_ver)
           values (cast(:o as uuid), :n, 'published', cast(:s as jsonb), 1) returning id::text as id""",
        o=org,
        n=bundle["agent"]["name"],
        s=stringify(spec),
    )
    assert row is not None
    agent_id = row["id"]
    await deps.q(
        "insert into agent_versions (agent_id, version, spec) values (cast(:a as uuid), 1, cast(:s as jsonb))",
        a=agent_id,
        s=stringify(spec),
    )
    row = await deps.one(
        """insert into eval_cases (org_id, agent_id, name, message, inputs, on_approval, approval_note, answers, checks)
           values (cast(:o as uuid), cast(:a as uuid), :name, :message, cast(:inputs as jsonb), :on_approval,
                   :approval_note, cast(:answers as jsonb), cast(:checks as jsonb)) returning id::text as id""",
        o=org,
        a=agent_id,
        **{k: stringify(v) if k in ("inputs", "answers", "checks") else v for k, v in case.items()},
    )
    assert row is not None
    await deps.q(
        """insert into eval_recordings (case_id, spec_hash, case_hash, data)
           values (cast(:c as uuid), :s, :h, cast(:d as json))""",
        c=row["id"],
        s=spec_hash(spec),
        h=case_hash(case),
        d=_swap(stringify(bundle["recording"]) or "{}", ids),
    )
    return agent_id, row["id"]
