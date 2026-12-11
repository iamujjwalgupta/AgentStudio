"""Staging drills: the run lifecycle, crashes and redeploys on a real deployment, measured.

    python -m drills.run --target local                  two app processes on this machine
    python -m drills.run --target cloudrun --url URL --service NAME --region R --bucket-dir gs://B/staging

The target must run with STAGING_DRILLS_ENABLED (app/staging/drills.py): scripted model, no
outside calls, crashes at the kill points the drills name. The harness refuses a target whose
/api/health does not say `drills: true`, and a database whose name is not agent_studio_v2 or
ends in _staging.

Settings come from the environment:
    DRILL_DATABASE_URL   the target's database (postgresql+asyncpg://…), read for measurements
                         and written only to seed the drill workspace and remove it afterwards
    DRILL_AUTH_SECRET    the target's AUTH_SECRET (session cookie, the Slack connection's secret)
    DRILL_STORAGE        local only: the storage folder the processes share

Three stages switch the flags on one at a time, as the rollout would:
    1 log       ACTION_LOG_ENABLED                         lifecycle; a crash leaves the run stopped
    2 checks    + OUTCOME_CHECKS_ENABLED                   + class-D calls; a crash still stops the run
    3 recovery  + RECOVERY_ENABLED                         runs left stopped in 1-2 carried on; crashes at
                                                           every kill point, outcome checks answered,
                                                           parent/child, approvals, a redeploy mid-run
Prints one JSON report (also written to --report).
"""

import argparse
import asyncio
import calendar
import json
import os
import re
import secrets
import signal
import statistics
import subprocess
import sys
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.security.crypto import encrypt
from app.security.sessions import COOKIE, issue_token

BACKEND = Path(__file__).resolve().parent.parent
LEASE_S = 300
WRITE = {
    "steps": ["Do what the input says."],
    "sources": [],
    "inputs": [],
    "output": {"format": "Short answer", "instructions": ""},
    "guardrails": {"maxSteps": 6},
}
AGENTS = {
    "writer": {**WRITE, "name": "Drill writer", "tools": [{"id": "write_file", "gate": "auto"}]},
    "approver": {**WRITE, "name": "Drill approver", "tools": [{"id": "write_file", "gate": "approval"}]},
    "checker": {**WRITE, "name": "Drill checker", "tools": [{"id": "post_message", "gate": "auto"}]},
    "parent": {**WRITE, "name": "Drill parent", "tools": [{"id": "invoke_agent", "gate": "auto"}]},
    "child": {**WRITE, "name": "Drill child", "tools": [{"id": "write_file", "gate": "auto"}]},
}
STAGES = {
    "log": {"ACTION_LOG_ENABLED": "true", "OUTCOME_CHECKS_ENABLED": "false", "RECOVERY_ENABLED": "false"},
    "checks": {"ACTION_LOG_ENABLED": "true", "OUTCOME_CHECKS_ENABLED": "true", "RECOVERY_ENABLED": "false"},
    "recovery": {"ACTION_LOG_ENABLED": "true", "OUTCOME_CHECKS_ENABLED": "true", "RECOVERY_ENABLED": "true"},
}
KILL_POINTS = ("before_intended", "after_intended", "after_execute", "after_done")
OPEN = ("running", "awaiting_approval", "awaiting_outcome_check")


def say(*a: Any) -> None:
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# --- where the app runs ------------------------------------------------------------------


class Local:
    """Two app processes on this machine, as two Cloud Run instances: a process that ends is
    started again after `restart_s`, as Cloud Run replaces a crashed instance."""

    def __init__(self, db_url: str, secret: str, storage: Path, delay: float, restart_s: float = 3) -> None:
        self.db_url, self.secret, self.delay, self.restart_s = db_url, secret, delay, restart_s
        self.storage = storage.resolve()
        self.ports = [8013, 8014]
        self.procs: dict[int, subprocess.Popen] = {}
        self.flags: dict[str, str] = {}
        self.logs = storage.parent / "drill-logs"
        self.logs.mkdir(parents=True, exist_ok=True)
        self.generation = 0
        self.crashes: list[float] = []
        self._watch: asyncio.Task | None = None

    @property
    def urls(self) -> list[str]:
        return [f"http://127.0.0.1:{p}" for p in self.ports]

    async def headers(self) -> dict[str, str]:
        return {}

    def _start(self, port: int) -> None:
        self.generation += 1
        env = {
            **os.environ,
            "ENV": "staging",
            "DATABASE_URL": self.db_url,
            "AUTH_SECRET": self.secret,
            "STORAGE_DIR": str(self.storage),
            "STAGING_DRILLS_ENABLED": "true",
            "STAGING_DRILL_DELAY_SECONDS": str(self.delay),
            "GEMINI_API_KEY": "drill",
            "SCHEDULER_ENABLED": "false",
            "LOG_LEVEL": "INFO",
            **self.flags,
        }
        out = open(self.logs / f"app-{port}-{self.generation}.log", "w", encoding="utf-8")  # noqa: SIM115
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)  # Windows: so CTRL_BREAK reaches it alone
        self.procs[port] = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:create_app",
                "--factory",
                "--port",
                str(port),
                "--timeout-graceful-shutdown",
                "3",
            ],
            cwd=BACKEND,
            env=env,
            stdout=out,
            stderr=subprocess.STDOUT,
            creationflags=flags,
        )

    def _stop(self, p: subprocess.Popen) -> None:
        if p.poll() is None:
            p.send_signal(getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM))  # uvicorn's stop signal on Windows
            try:
                p.wait(20)
            except subprocess.TimeoutExpired:
                p.kill()

    async def _up(self, url: str) -> None:
        async with httpx.AsyncClient() as c:
            for _ in range(120):
                try:
                    if (await c.get(url + "/api/health")).status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.5)
        raise RuntimeError(f"{url} did not start")

    async def _supervise(self) -> None:
        while True:
            await asyncio.sleep(0.5)
            for port, p in list(self.procs.items()):
                if p.poll() is not None:
                    self.crashes.append(time.time())
                    say(f"instance :{port} ended (exit {p.returncode}); starting a new one in {self.restart_s}s")
                    await asyncio.sleep(self.restart_s)
                    self._start(port)

    async def set_flags(self, flags: dict[str, str]) -> None:
        """A deploy with new settings: every instance replaced, one at a time."""
        self.flags = dict(flags)
        if self._watch is None:
            for port in self.ports:
                self._start(port)
            self._watch = asyncio.create_task(self._supervise())
        else:
            await self.redeploy()
        for u in self.urls:
            await self._up(u)

    async def redeploy(self) -> None:
        """A rolling redeploy: each old instance stopped (SIGTERM, then 3 s) after its replacement starts."""
        old = dict(self.procs)
        for port, p in old.items():
            self.procs.pop(port)
            await asyncio.to_thread(self._stop, p)
            self._start(port)
        for u in self.urls:
            await self._up(u)

    async def receipts(self) -> Counter:
        root = self.storage / "drill" / "receipts"
        return Counter({d.name: len(list(d.iterdir())) for d in root.iterdir()} if root.exists() else {})

    async def crash_marks(self) -> dict[str, float]:
        root = self.storage / "drill" / "crashes"
        out = {}
        for f in root.iterdir() if root.exists() else []:
            run = json.loads(f.read_text(encoding="utf-8")).get("run")
            out[f"{run}:{f.suffix[1:]}"] = f.stat().st_mtime
        return out

    async def mark_count(self) -> int:
        root = self.storage / "drill" / "crashes"
        return len(list(root.iterdir())) if root.exists() else 0

    async def worker_lines(self) -> list[dict[str, Any]]:
        lines = []
        for f in sorted(self.logs.glob("app-*.log")):
            for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
                if "recovery.pass" in line or "run.handed_back" in line or "drill.crash" in line:
                    lines.append({"instance": f.stem, "line": line[-300:]})
        return lines

    async def close(self) -> None:
        if self._watch:
            self._watch.cancel()
        for p in self.procs.values():
            await asyncio.to_thread(self._stop, p)


class CloudRun:
    """The staging Cloud Run service (deploy/5-staging-drill.sh deploys it). Cloud Run replaces a
    crashed instance by itself; flags and redeploys are new revisions."""

    def __init__(self, url: str, service: str, region: str, bucket_dir: str) -> None:
        self.url, self.service, self.region, self.bucket_dir = url.rstrip("/"), service, region, bucket_dir.rstrip("/")
        self.rev = 0
        self.crashes: list[float] = []

    @property
    def urls(self) -> list[str]:
        return [self.url]

    async def _gcloud(self, *args: str) -> str:
        p = await asyncio.create_subprocess_exec(
            "gcloud", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        out, err = await p.communicate()
        if p.returncode:
            raise RuntimeError(f"gcloud {' '.join(args[:3])}: {err.decode()[-500:]}")
        return out.decode()

    async def headers(self) -> dict[str, str]:
        token = (await self._gcloud("auth", "print-identity-token")).strip()
        return {"authorization": f"Bearer {token}"}

    async def _update(self, env: dict[str, str]) -> None:
        self.rev += 1
        pairs = ",".join(f"{k}={v}" for k, v in {**env, "DRILL_REVISION": f"{int(time.time())}-{self.rev}"}.items())
        await self._gcloud(
            "run",
            "services",
            "update",
            self.service,
            f"--region={self.region}",
            f"--update-env-vars={pairs}",
            "--quiet",
        )

    async def set_flags(self, flags: dict[str, str]) -> None:
        await self._update(flags)

    async def redeploy(self) -> None:
        await self._update({})

    async def receipts(self) -> Counter:
        try:
            out = await self._gcloud("storage", "ls", f"{self.bucket_dir}/drill/receipts/**")
        except RuntimeError:
            return Counter()
        return Counter(line.rstrip("/").split("/")[-2] for line in out.splitlines() if line.endswith(".json"))

    async def crash_marks(self) -> dict[str, float]:
        try:
            out = await self._gcloud("storage", "ls", "-l", f"{self.bucket_dir}/drill/crashes/**")
        except RuntimeError:
            return {}
        marks: dict[str, float] = {}
        for line in out.splitlines():
            parts = line.split()
            if len(parts) == 3 and parts[2].startswith("gs://"):
                body = await self._gcloud("storage", "cat", parts[2])
                run = json.loads(body).get("run")
                point = parts[2].rsplit(".", 1)[-1]
                marks[f"{run}:{point}"] = calendar.timegm(time.strptime(parts[1][:19], "%Y-%m-%dT%H:%M:%S"))
        return marks

    async def mark_count(self) -> int:
        try:
            out = await self._gcloud("storage", "ls", f"{self.bucket_dir}/drill/crashes/**")
        except RuntimeError:
            return 0
        return sum(1 for line in out.splitlines() if line.startswith("gs://"))

    async def worker_lines(self) -> list[dict[str, Any]]:
        out = await self._gcloud(
            "logging",
            "read",
            f'resource.type="cloud_run_revision" AND resource.labels.service_name="{self.service}" AND '
            '(textPayload:"recovery.pass" OR jsonPayload.event="recovery.pass" OR textPayload:"run.handed_back" '
            'OR jsonPayload.event="run.handed_back" OR textPayload:"drill.crash" OR jsonPayload.event="drill.crash")',
            "--freshness=3h",
            "--limit=5000",
            "--format=json",
        )
        return [
            {
                "instance": (e.get("labels") or {}).get("instanceId", "")[-12:],
                "line": json.dumps(e.get("jsonPayload") or e.get("textPayload"))[-300:],
            }
            for e in json.loads(out or "[]")
        ]

    async def close(self) -> None:
        pass


# --- the drill workspace --------------------------------------------------------------------


@dataclass
class Run:
    id: str
    kind: str
    stage: str
    crash: str | None = None
    drill: str = ""
    started: float = 0.0
    expect_stuck: bool = False
    owners: list[str] = field(default_factory=list)
    done_at: float | None = None
    status: str = ""


class Drill:
    def __init__(self, platform: Any, engine: AsyncEngine, secret: str, n: int, load: int) -> None:
        self.p, self.db, self.secret, self.n, self.load = platform, engine, secret, n, load
        self.redeploy_delay = 40.0  # the redeploy runs' model delay: long enough to outlast the deploy
        self.org = ""
        self.user = ""
        self.approver = ""  # a second person: nobody approves their own run
        self.agents: dict[str, str] = {}
        self.runs: dict[str, Run] = {}
        self.answered: set[str] = set()
        self.samples: list[dict[str, Any]] = []
        self.report: dict[str, Any] = {"stages": {}}
        self.rr = 0

    async def sql(self, q: str, **p: Any) -> list[Any]:
        async with self.db.begin() as c:
            res = await c.execute(text(q), p)
            return list(res.fetchall()) if res.returns_rows else []

    async def seed(self) -> None:
        tag = secrets.token_hex(3)
        [(self.org,)] = await self.sql("insert into orgs (name) values (:n) returning id::text", n=f"Drill {tag}")
        self.user, self.approver = str(uuid.uuid4()), str(uuid.uuid4())
        for uid, who, role in ((self.user, "runner", "admin"), (self.approver, "approver", "approver")):
            await self.sql(
                """insert into users (id, org_id, active_org_id, email, name, password_hash, role)
                   values (cast(:u as uuid), cast(:o as uuid), cast(:o as uuid), :e, :n, :h, :r)""",
                u=uid,
                o=self.org,
                e=f"drill-{who}-{tag}@drill.invalid",
                n=f"Drill {who}",
                h="!" + secrets.token_hex(16),
                r=role,
            )
            await self.sql(
                "insert into memberships (user_id, org_id, role) values (cast(:u as uuid), cast(:o as uuid), :r)",
                u=uid,
                o=self.org,
                r=role,
            )
        [(slack,)] = await self.sql(
            """insert into connections (org_id, name, kind, config, secret_enc)
               values (cast(:o as uuid), 'Drill Slack', 'slack', cast(:c as jsonb), :s) returning id::text""",
            o=self.org,
            c=json.dumps({"channel": "#drill"}),
            s=encrypt("https://hooks.slack.com/services/DRILL", self.secret),
        )
        for key, base in AGENTS.items():
            spec = dict(base)
            if key == "checker":  # granted the Slack connection, as an agent's sources grant it
                spec["sources"] = [{"connectionId": slack, "name": "Drill Slack", "kind": "slack"}]
            [(aid,)] = await self.sql(
                """insert into agents (org_id, name, description, archetype, status, draft_spec,
                                      published_ver, owner_id)
                   values (cast(:o as uuid), :n, 'Staging drill', 'analyst', 'published', cast(:s as jsonb),
                           1, cast(:u as uuid))
                   returning id::text""",
                o=self.org,
                n=spec["name"],
                s=json.dumps(spec),
                u=self.user,
            )
            await self.sql(
                "insert into agent_versions (agent_id, version, spec) values (cast(:a as uuid), 1, cast(:s as jsonb))",
                a=aid,
                s=json.dumps(spec),
            )
            self.agents[key] = aid

    async def cleanup_all(self) -> None:
        """Removes every drill workspace in this database (one left by a drill that was stopped)."""
        rows = await self.sql(
            """select distinct o.id::text from orgs o join users u on u.org_id = o.id
                where o.name like 'Drill %' and u.email like 'drill-%@drill.invalid'"""
        )
        for (org,) in rows:
            self.org = org
            await self.cleanup()
        say(f"removed {len(rows)} drill workspace(s)")

    async def cleanup(self) -> None:
        if not self.org:
            return
        o = {"o": self.org}
        for q in (
            "delete from action_log where org_id = cast(:o as uuid)",
            "delete from approvals where org_id = cast(:o as uuid)",
            "delete from documents where org_id = cast(:o as uuid)",
            "delete from deliverables where org_id = cast(:o as uuid)",
            "delete from usage_events where org_id = cast(:o as uuid)",
            "delete from audit_events where org_id = cast(:o as uuid)",
            "update runs set parent_run_id = null where org_id = cast(:o as uuid)",
            "delete from runs where org_id = cast(:o as uuid)",
            "delete from agent_versions where agent_id in (select id from agents where org_id = cast(:o as uuid))",
            "delete from agents where org_id = cast(:o as uuid)",
            "delete from connections where org_id = cast(:o as uuid)",
            "delete from memberships where org_id = cast(:o as uuid)",
            "update users set active_org_id = null where org_id = cast(:o as uuid)",
            "delete from users where org_id = cast(:o as uuid)",
            "delete from orgs where id = cast(:o as uuid)",
        ):
            try:
                await self.sql(q, **o)
            except Exception as e:  # noqa: BLE001 - a table this database lacks
                say("cleanup:", q.split(" where")[0], "-", str(e).splitlines()[0][:120])

    # --- talking to the app ---------------------------------------------------------------

    async def call(self, method: str, path: str, body: Any = None, *, as_user: str = "") -> httpx.Response:
        who = as_user or self.user
        headers = {**await self.p.headers(), "cookie": f"{COOKIE}={issue_token(who, self.secret)}"}
        async with httpx.AsyncClient(timeout=60) as c:
            for attempt in range(30):
                url = self.p.urls[self.rr % len(self.p.urls)]
                self.rr += 1
                try:
                    return await c.request(method, url + path, json=body, headers=headers)
                except httpx.HTTPError:  # an instance that just stopped: the next one, as a load balancer would
                    if attempt == 29:
                        raise
                    await asyncio.sleep(1)
        raise RuntimeError("unreachable")

    async def start(
        self,
        stage: str,
        agent: str,
        kind: str,
        *,
        crash: str | None = None,
        childcrash: str | None = None,
        expect_stuck: bool = False,
        delay: float | None = None,
    ) -> Run:
        did = secrets.token_hex(4)
        marker = (
            f"[drill id={did} kind={kind}"
            + (f" crash={crash}" if crash else "")
            + (f" childcrash={childcrash}" if childcrash else "")
            + (f" delay={delay}" if delay else "")
            + "]"
        )
        r = await self.call("POST", "/api/runs", {"agentId": self.agents[agent], "input": marker})
        if r.status_code != 202:
            raise RuntimeError(f"start {agent}: {r.status_code} {r.text[:300]}")
        run = Run(r.json()["runId"], f"{agent}/{kind}", stage, crash or childcrash, did, time.time(), expect_stuck)
        self.runs[run.id] = run
        return run

    async def answer_pending(self) -> None:
        """Approvals approved; outcome checks answered as a careful person would: from what
        reached Slack (the receipts)."""
        rows = await self.sql(
            """select a.id::text, a.run_id::text, a.kind from approvals a
                where a.org_id = cast(:o as uuid) and a.status = 'pending'""",
            o=self.org,
        )
        receipts = None
        for aid, run_id, kind in rows:
            if aid in self.answered:
                continue
            if kind == "outcome_check":
                receipts = receipts if receipts is not None else await self.p.receipts()
                run = self.runs.get(run_id)
                sent = receipts.get(run.drill, 0) if run else 0
                body = {"outcome": "happened" if sent else "did_not_happen", "comment": f"drill: {sent} receipt(s)"}
            else:
                body = {"decision": "approved", "comment": "drill"}
            r = await self.call("POST", f"/api/approvals/{aid}", body, as_user=self.approver)
            if r.status_code not in (200, 409):
                say(f"answer refused for {run_id[:8]}: {r.status_code} {r.text[:200]}")
            if r.status_code in (200, 409):
                self.answered.add(aid)
                say(
                    f"answered {kind} for {run_id[:8]}: {body.get('outcome') or body.get('decision')} ({r.status_code})"
                )

    async def sample(self) -> None:
        rows = await self.sql(
            "select id::text, status, coalesce(lease_owner::text, '') from runs where org_id = cast(:o as uuid)",
            o=self.org,
        )
        now = time.time()
        for rid, status, owner in rows:
            run = self.runs.get(rid)
            if run is None:
                continue
            run.status = status
            if owner and (not run.owners or run.owners[-1] != owner):
                run.owners.append(owner)
            if status not in OPEN and run.done_at is None:
                run.done_at = now
        [(backends, lock_waits)] = await self.sql(
            """select count(*) filter (where datname = current_database()),
                      count(*) filter (where datname = current_database() and wait_event_type = 'Lock')
                 from pg_stat_activity"""
        )
        self.samples.append({"t": now, "backends": backends, "lock_waits": lock_waits})

    async def settle(self, runs: list[Run], seconds: float) -> None:
        """Answers what is pending and samples until every run that should end has ended."""
        t0 = time.monotonic()
        while time.monotonic() - t0 < seconds:
            await self.answer_pending()
            await self.sample()
            if all(r.status and r.status not in OPEN for r in runs if not r.expect_stuck):
                return
            await asyncio.sleep(1)

    async def db_stats(self) -> dict[str, int]:
        [row] = await self.sql(
            """select xact_commit, xact_rollback, tup_inserted, tup_updated, tup_deleted, deadlocks, temp_files
                 from pg_stat_database where datname = current_database()"""
        )
        return dict(
            zip(("commits", "rollbacks", "inserted", "updated", "deleted", "deadlocks", "temp_files"), row, strict=True)
        )

    # --- stages -------------------------------------------------------------------------------

    async def lifecycle(self, stage: str) -> list[Run]:
        runs = []
        for _ in range(self.n):
            runs.append(await self.start(stage, "writer", "normal"))
            runs.append(await self.start(stage, "approver", "normal"))
            runs.append(await self.start(stage, "parent", "family"))
            if stage != "log":
                runs.append(await self.start(stage, "checker", "check"))
        return runs

    async def crash(self, stage: str, agent: str, kind: str, *, expect_stuck: bool = False, **how: Any) -> Run:
        """One run stopped by a crash, waiting until the instance has ended: crashes happen one
        at a time, so one never stops another drill's run before that run reaches its own
        kill point (runs already in flight on the instance are stopped with it, as in life)."""
        seen = await self.p.mark_count()
        run = await self.start(stage, agent, kind, expect_stuck=expect_stuck, **how)
        t0 = time.monotonic()
        while time.monotonic() - t0 < 120:
            await self.answer_pending()  # an approval run crashes once approved
            if await self.p.mark_count() > seen:
                break
            await asyncio.sleep(1)
        else:
            say(f"no crash seen for {run.id[:8]} ({how})")
        return run

    async def healthy(self) -> None:
        async with httpx.AsyncClient(timeout=30) as c:
            for _ in range(60):
                try:
                    h = await c.get(self.p.urls[0] + "/api/health", headers=await self.p.headers())
                    if h.status_code == 200:
                        if h.json().get("drills") is not True:
                            raise SystemExit("Refusing: the target does not run with STAGING_DRILLS_ENABLED.")
                        return
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(2)
        raise RuntimeError("the target is not answering /api/health")

    async def stage(self, name: str) -> None:
        say(f"stage {name}: {STAGES[name]}")
        t_flags = time.time()
        await self.p.set_flags(STAGES[name])
        await self.healthy()
        deploy_s = time.time() - t_flags
        before = await self.db_stats()
        s0 = len(self.samples)
        t0 = time.time()
        runs = await self.lifecycle(name)
        await self.settle(runs, 300)
        if name in ("log", "checks"):
            # A crash with recovery off: the run stays stopped (carried on in stage 3).
            agent, kind, point = (
                ("writer", "normal", "after_execute") if name == "log" else ("checker", "check", "after_intended")
            )
            for _ in range(self.n):
                runs.append(await self.crash(name, agent, kind, crash=point, expect_stuck=True))
            await asyncio.sleep(10)
            await self.sample()
            stopped = [r for r in self.runs.values() if r.status in OPEN]
            self.report.setdefault("left_stopped", {})[name] = len(stopped)
        else:
            # Runs stopped in stages 1-2 (and any stopped with them) are carried on now.
            leftovers = [r for r in self.runs.values() if r.status in OPEN and r not in runs]
            self.report["leftovers"] = {"runs": len(leftovers), "recovery_on_at": t_flags}
            for r in leftovers:
                r.expect_stuck = False
            crashed = []
            for i in range(self.n * len(KILL_POINTS)):
                crashed.append(await self.crash(name, "writer", "normal", crash=KILL_POINTS[i % len(KILL_POINTS)]))
            for _ in range(self.n):
                crashed.append(await self.crash(name, "checker", "check", crash="after_intended"))
                crashed.append(await self.crash(name, "checker", "check", crash="after_execute"))
                crashed.append(await self.crash(name, "parent", "family", childcrash="after_execute"))
                crashed.append(await self.crash(name, "approver", "normal", crash="after_execute"))
            for i in range(self.load):
                crashed.append(await self.crash(name, "writer", "normal", crash=KILL_POINTS[i % len(KILL_POINTS)]))
            self.report["crash_backlog"] = len(crashed)
            await self.settle(runs + crashed + leftovers, 1200)
            # A redeploy while runs are mid-flight (slow model): they are handed back and carried on.
            batch = [await self.start(name, "writer", "normal", delay=self.redeploy_delay) for _ in range(2 * self.n)]
            await asyncio.sleep(5)
            t_re = time.time()
            await self.p.redeploy()
            self.report["redeploy"] = {
                "at": t_re,
                "deploy_s": round(time.time() - t_re, 1),
                "runs": [r.id for r in batch],
            }
            await self.settle(batch, 900)
            runs += crashed + batch + leftovers
        await self.sample()
        after = await self.db_stats()
        window = self.samples[s0:]
        self.report["stages"][name] = {
            "flags_deploy_s": round(deploy_s, 1),
            "runs": len(runs),
            "seconds": round(time.time() - t0, 1),
            "db": {k: after[k] - before[k] for k in after}
            | {
                "max_backends": max((s["backends"] for s in window), default=0),
                "max_lock_waits": max((s["lock_waits"] for s in window), default=0),
            },
        }

    # --- the report -----------------------------------------------------------------------------

    async def measure(self) -> None:
        receipts = await self.p.receipts()
        marks = await self.p.crash_marks()
        files = dict(
            await self.sql(
                """select run_id::text, count(*) from documents where org_id = cast(:o as uuid) and name like 'drill-%'
                group by 1""",
                o=self.org,
            )
        )
        if not files:
            files = dict(
                await self.sql(
                    "select run_id::text, count(*) from documents where org_id = cast(:o as uuid) group by 1",
                    o=self.org,
                )
            )
        children = dict(
            await self.sql(
                "select parent_run_id::text, count(*) from runs"
                " where org_id = cast(:o as uuid) and parent_run_id is not null group by 1",
                o=self.org,
            )
        )
        attempts = dict(
            await self.sql("select id::text, recovery_attempts from runs where org_id = cast(:o as uuid)", o=self.org)
        )
        log_states = Counter(
            dict(
                await self.sql(
                    "select state, count(*) from action_log where org_id = cast(:o as uuid) group by 1", o=self.org
                )
            )
        )
        checks = Counter(
            dict(
                await self.sql(
                    "select status, count(*) from approvals"
                    " where org_id = cast(:o as uuid) and kind = 'outcome_check' group by 1",
                    o=self.org,
                )
            )
        )

        kids = await self.sql(
            "select id::text, parent_run_id::text, status from runs"
            " where org_id = cast(:o as uuid) and parent_run_id is not null",
            o=self.org,
        )
        parent_of = {k: p for k, p, _ in kids}
        dup, wrong = [], []
        for r in self.runs.values():
            if r.kind.endswith("/check"):
                got = receipts.get(r.drill, 0)
            elif r.kind.endswith("/family"):
                got = max([children.get(r.id, 0)] + [files.get(k, 0) for k, p, _ in kids if p == r.id])
            else:
                got = files.get(r.id, 0)
            if got > 1:
                dup.append({"run": r.id, "kind": r.kind, "count": got})
            if r.status != "completed":
                wrong.append({"run": r.id, "kind": r.kind, "stage": r.stage, "crash": r.crash, "status": r.status})
        crashed = [r for r in self.runs.values() if r.crash]
        recovery_s = []
        for r in crashed:
            t_crash = next(
                (t for k, t in marks.items() if k.split(":")[0] == r.id or parent_of.get(k.split(":")[0]) == r.id), None
            )
            if t_crash and r.done_at:
                recovery_s.append(r.done_at - t_crash)
        redeploy = self.report.get("redeploy", {})
        redeploy_s = [self.runs[i].done_at - redeploy["at"] for i in redeploy.get("runs", []) if self.runs[i].done_at]
        normal = [
            r.done_at - r.started
            for r in self.runs.values()
            if not r.crash and r.done_at and r.id not in redeploy.get("runs", [])
        ]

        def dist(xs: list[float]) -> dict[str, float]:
            if not xs:
                return {}
            xs = sorted(xs)
            return {
                "n": len(xs),
                "min": round(xs[0], 1),
                "median": round(statistics.median(xs), 1),
                "p90": round(xs[int(0.9 * (len(xs) - 1))], 1),
                "max": round(xs[-1], 1),
            }

        lines = await self.p.worker_lines()
        self.report.update(
            runs=len(self.runs),
            completed=sum(1 for r in self.runs.values() if r.status == "completed"),
            not_completed=wrong,
            duplicates=dup,
            child_runs=dict(Counter(st for _, _, st in kids)),
            crashed_runs=len(crashed),
            crashed_completed=sum(1 for r in crashed if r.status == "completed"),
            recovery_success_rate=round(sum(1 for r in crashed if r.status == "completed") / len(crashed), 3)
            if crashed
            else None,
            crash_to_completed_s=dist(recovery_s),
            redeploy_to_completed_s=dist(redeploy_s),
            # Redeploy runs carried on by a new instance (handed back mid-run), not finished before the stop.
            redeploy_taken_over=sum(1 for i in redeploy.get("runs", []) if len(self.runs[i].owners) > 1),
            normal_run_s=dist(normal),
            instance_restarts=len(self.p.crashes) if isinstance(self.p, Local) else None,
            recovery_attempts=dict(Counter(attempts.values())),
            claims_per_run=dict(Counter(len(r.owners) for r in self.runs.values())),
            action_log=dict(log_states),
            outcome_checks=dict(checks),
            receipts_total=sum(receipts[r.drill] for r in self.runs.values() if r.kind.endswith("/check")),
            check_runs=sum(1 for r in self.runs.values() if r.kind.endswith("/check")),
            worker_log_lines=Counter(
                "recovery.pass"
                if "recovery.pass" in w["line"]
                else "handed_back"
                if "handed_back" in w["line"]
                else "drill.crash"
                for w in lines
            ),
            passes_per_instance=dict(Counter(w["instance"] for w in lines if "recovery.pass" in w["line"])),
            carried_on_per_instance=self._carried(lines),
        )
        self.report["ok"] = not dup and not wrong

    @staticmethod
    def _carried(lines: list[dict[str, Any]]) -> dict[str, int]:
        out: Counter = Counter()
        for w in lines:
            m = re.search(r"carried_on[\"=:\s\\]+(\d+)", w["line"])
            if "recovery.pass" in w["line"] and m:
                out[w["instance"]] += int(m.group(1))
        return dict(out)


def _db_name(url: str) -> str:
    return url.rsplit("/", 1)[-1].split("?", 1)[0]


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", choices=("local", "cloudrun"), required=True)
    ap.add_argument("--url")
    ap.add_argument("--service")
    ap.add_argument("--region")
    ap.add_argument("--bucket-dir")
    ap.add_argument("--n", type=int, default=2, help="runs of each kind per stage")
    ap.add_argument("--load", type=int, default=12, help="extra crashed runs in stage 3")
    ap.add_argument("--delay", type=float, default=2.0, help="local: the scripted model's delay")
    ap.add_argument("--redeploy-delay", type=float, default=40.0, help="model delay of the runs a redeploy catches")
    ap.add_argument("--report", default="drill-report.json")
    ap.add_argument("--keep", action="store_true", help="leave the drill workspace in the database")
    ap.add_argument("--cleanup-only", action="store_true", help="remove drill workspaces left by a stopped drill")
    a = ap.parse_args()

    db_url, secret = os.environ["DRILL_DATABASE_URL"], os.environ["DRILL_AUTH_SECRET"]
    name = _db_name(db_url)
    if not (name == "agent_studio_v2" or name.endswith("_staging")):
        sys.exit(f"Refusing: the drill database must be agent_studio_v2 or end in _staging, not {name!r}.")
    engine = create_async_engine(db_url, pool_size=3)
    if a.cleanup_only:  # needs only the database
        await Drill(None, engine, secret, 0, 0).cleanup_all()
        await engine.dispose()
        return
    if a.target == "local":
        platform: Any = Local(db_url, secret, Path(os.environ["DRILL_STORAGE"]), a.delay)
    else:
        if not (a.url and a.service and a.region and a.bucket_dir):
            sys.exit("--target cloudrun needs --url, --service, --region and --bucket-dir")
        platform = CloudRun(a.url, a.service, a.region, a.bucket_dir)
    drill = Drill(platform, engine, secret, a.n, a.load)
    drill.redeploy_delay = a.redeploy_delay
    [(open_runs,)] = await drill.sql(f"select count(*) from runs where resumable and status in {OPEN}")
    if open_runs:
        sys.exit(
            f"Refusing: {open_runs} resumable runs are already open in {name};"
            " a drill's recovery worker would take them."
        )
    t0 = time.time()
    try:
        await drill.seed()
        for st in STAGES:
            await drill.stage(st)
        await drill.measure()
    finally:
        drill.report["total_s"] = round(time.time() - t0, 1)
        await platform.close()
        if not a.keep:
            await drill.cleanup()
        await engine.dispose()
    with open(a.report, "w", encoding="utf-8") as f:  # noqa: ASYNC230 - once, at the end
        json.dump(drill.report, f, indent=2, default=str)
    print(json.dumps({k: v for k, v in drill.report.items() if k != "redeploy"}, indent=2, default=str))


if __name__ == "__main__":
    asyncio.run(main())
