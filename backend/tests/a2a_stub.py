"""An agent that runs somewhere else, stood in for: A2A 1.0 and 0.3 over JSON-RPC, as the official
SDKs speak them. It says what it was asked, by whom, and how often it did the work."""

import json
from typing import Any

import httpx

from app.domain import mcp
from app.integrations.a2a import as_tool, read_card
from app.repositories import mcp as store
from app.security.crypto import encrypt
from tests.conftest import make_settings

SITE = "https://agents.test"
CARD = "/.well-known/agent-card.json"


class A2aStub:
    def __init__(self, version: str = "1.0", *, token: str | None = None, key_header: str | None = None) -> None:
        self.version = version
        self.token = token
        self.key_header = key_header
        self.name = "Rates"
        self.description = "Knows exchange rates."
        self.at = f"{SITE}/a2a"
        #: How a message is answered: "message" at once, or a task's states in the order they are seen.
        self.how: list[str] | str = "message"
        self.says = "USD/INR 83.2"
        #: Each task it was given: (message id, text, who asked).
        self.asked: list[tuple[str, str, str]] = []
        self.methods: list[str] = []
        self.seen: list[httpx.Request] = []
        #: Set to answer (or raise) in its place: called with (request, body).
        self.instead: Any = None
        self._left: list[str] = []

    def card(self) -> dict[str, Any]:
        card: dict[str, Any] = {
            "name": self.name,
            "description": self.description,
            "version": "1",
            "capabilities": {},
            "skills": [{"id": "fx", "name": "FX", "description": "Spot rates by pair.", "tags": []}],
        }
        if self.version == "1.0":
            card["supportedInterfaces"] = [
                {"url": self.at, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"},
            ]
            if self.key_header:
                scheme = {"apiKeySecurityScheme": {"location": "header", "name": self.key_header}}
                card["securitySchemes"] = {"key": scheme}
        else:
            card |= {"url": self.at, "preferredTransport": "JSONRPC", "protocolVersion": "0.3.0"}
            if self.key_header:
                card["securitySchemes"] = {"key": {"type": "apiKey", "in": "header", "name": self.key_header}}
        return card

    def __call__(self, req: httpx.Request) -> httpx.Response | None:
        if req.url.host != "agents.test":
            return None
        self.seen.append(req)
        if req.method == "GET":
            return httpx.Response(200, json=self.card()) if req.url.path == CARD else httpx.Response(404)
        body = json.loads(req.content)
        self.methods.append(body["method"])
        if self.instead and (r := self.instead(req, body)) is not None:
            return r
        given = req.headers.get(self.key_header or "authorization", "").removeprefix("Bearer ")
        if self.token and given != self.token:
            return httpx.Response(401)
        new = self.version == "1.0"
        assert (req.headers.get("a2a-version") == "1.0") == new
        what = body["method"]
        params = body["params"]
        if what == ("SendMessage" if new else "message/send"):
            m = params["message"]
            how = params["configuration"]  # its name is wanted at once, so long work can be stopped
            assert (how["returnImmediately"] is True) if new else (how["blocking"] is False)
            assert m["role"] == ("ROLE_USER" if new else "user")
            self.asked.append((m["messageId"], m["parts"][0]["text"], given or "anyone"))
            if self.how == "message":
                said = {"messageId": "r1", "role": "ROLE_AGENT" if new else "agent", "parts": self._parts(self.says)}
                return self._ok(body, {"message": said} if new else {"kind": "message", **said})
            self._left = list(self.how)
            task = self._task(self._left.pop(0))
            return self._ok(body, {"task": task} if new else task)
        if what == ("GetTask" if new else "tasks/get"):
            return self._ok(body, self._task(self._left.pop(0) if self._left else self.how[-1]))
        assert what == ("CancelTask" if new else "tasks/cancel")
        self.how = ["canceled"]
        self._left = []
        return self._ok(body, self._task("canceled"))

    def _parts(self, text: str) -> list[dict[str, Any]]:
        return [{"text": text} if self.version == "1.0" else {"kind": "text", "text": text}]

    def _task(self, state: str) -> dict[str, Any]:
        new = self.version == "1.0"
        named = "TASK_STATE_" + state.replace("-", "_").upper() if new else state
        task: dict[str, Any] = {"id": "t1", "contextId": "c1", "status": {"state": named}}
        if state == "completed":
            task["artifacts"] = [{"artifactId": "a", "parts": self._parts(self.says)}]
        elif state in ("input-required", "failed", "rejected"):
            role = "ROLE_AGENT" if new else "agent"
            task["status"]["message"] = {"messageId": "s", "role": role, "parts": self._parts(self.says)}
        return task if new else {"kind": "task", **task}

    @staticmethod
    def _ok(body: dict[str, Any], result: dict[str, Any]) -> httpx.Response:
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})


async def approved(
    ws: dict, deps: Any, stub: A2aStub, effect: str = "write", *, repeatable: bool = False
) -> tuple[str, str]:
    """The stub as an outside agent an admin has approved: (the id of asking it, its connection)."""
    org, name = ws["ann"]["org"], stub.name
    [(cid,)] = await ws["seed"].sql(
        """insert into connections (org_id, name, kind, config, secret_enc)
           values (cast(:o as uuid), :n, 'a2a', cast(:c as jsonb), :s) returning id::text""",
        o=org,
        n=name,
        c=json.dumps({"url": SITE, "auth": "token" if stub.token else "none"}),
        s=encrypt(stub.token, make_settings().auth_secret.get_secret_value()) if stub.token else None,
    )
    async with deps.session() as s:
        card = mcp.offered(as_tool(read_card(stub.card(), SITE, name)))
        await store.store_offered(s, org, {"id": cid, "name": name, "kind": "a2a"}, [card])
        [t] = await store.workspace_tools(s, org, cid)
        await store.rate(
            s, org, t["id"], user_id=ws["ann"]["id"], status="approved", effect=effect, repeatable=repeatable,
            digest=t["digest"],
        )  # fmt: skip
    return t["tool_id"], cid
