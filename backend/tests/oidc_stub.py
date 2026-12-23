"""A company's identity provider (OpenID Connect), standing in for Entra ID, Okta and the like. It
checks what a real one checks (the redirect address, PKCE, the client's secret, a code used once)
and signs with a real key. `handle` answers the app's own calls; `sign_in` is the person at the
provider's page.

`python -m tests.oidc_stub` serves it on localhost:9100 for a trial in the browser."""

import base64
import hashlib
import json
import secrets
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, parse_qsl, unquote, urlencode, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class Idp:
    def __init__(self, issuer: str = "https://idp.test/acme", secret: str = "idp-secret") -> None:
        self.issuer = issuer
        self.client_id = "studio"
        self.secret = secret
        self.kid = "k1"
        self.key: Any = KEY
        self.codes: dict[str, dict[str, Any]] = {}
        self.asked: list[str] = []
        self.userinfo: dict[str, Any] = {}
        # Changes the claims, or signs in another way, to be refused.
        self.claims_as: Callable[[dict[str, Any]], dict[str, Any]] = lambda c: c
        self.sign: Callable[[dict[str, Any]], str] = self._sign
        self.discovery: dict[str, Any] = {}

    def _sign(self, claims: dict[str, Any]) -> str:
        return jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": self.kid})

    def sign_in(self, address: str, sub: str, **claims: Any) -> str:
        """Someone signs in at the provider: the address (path and query) it sends them back to."""
        at = urlsplit(address)
        assert f"{at.scheme}://{at.netloc}{at.path}" == f"{self.issuer}/authorize", address
        q = dict(parse_qsl(at.query))
        assert q["response_type"] == "code" and q["client_id"] == self.client_id
        assert q["code_challenge_method"] == "S256" and "openid" in q["scope"].split() and q["nonce"] and q["state"]
        code = secrets.token_urlsafe(12)
        self.codes[code] = {"q": q, "claims": {"sub": sub, **claims}}
        back = urlsplit(q["redirect_uri"])
        return f"{back.path}?{urlencode({'code': code, 'state': q['state'], 'iss': self.issuer})}"

    def handle(self, req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        self.asked.append(url)
        if url == f"{self.issuer}/.well-known/openid-configuration":
            doc = {
                "issuer": self.issuer,
                "authorization_endpoint": f"{self.issuer}/authorize",
                "token_endpoint": f"{self.issuer}/token",
                "jwks_uri": f"{self.issuer}/keys",
                "userinfo_endpoint": f"{self.issuer}/userinfo",
            }
            return httpx.Response(200, json={**doc, **self.discovery})
        if url == f"{self.issuer}/keys":
            public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
            return httpx.Response(200, json={"keys": [{**public, "kid": "k1", "use": "sig"}]})
        if url == f"{self.issuer}/token":
            return self._token(req)
        if url == f"{self.issuer}/userinfo":
            return httpx.Response(200, json=self.userinfo)
        return httpx.Response(404)

    def _token(self, req: httpx.Request) -> httpx.Response:
        basic = base64.b64decode((req.headers.get("authorization") or "Basic ").split(" ", 1)[1]).decode()
        client, _, secret = basic.partition(":")
        if (unquote(client), unquote(secret)) != (self.client_id, self.secret):
            return httpx.Response(401, json={"error": "invalid_client"})
        form = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
        began = self.codes.pop(form.get("code", ""), None)
        proof = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).decode().rstrip("=")
        if (
            began is None
            or proof != began["q"]["code_challenge"]
            or form.get("redirect_uri") != began["q"]["redirect_uri"]
        ):
            return httpx.Response(400, json={"error": "invalid_grant"})
        now = int(time.time())
        claims = {
            "iss": self.issuer, "aud": self.client_id, "iat": now, "exp": now + 300, "nonce": began["q"]["nonce"],
            **began["claims"],
        }  # fmt: skip
        return httpx.Response(
            200, json={"access_token": "at", "token_type": "Bearer", "id_token": self.sign(self.claims_as(claims))}
        )


def _serve(port: int = 9100) -> None:  # pragma: no cover - for a trial by hand
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    idp = Idp(f"http://localhost:{port}/acme", "trial-secret")

    class Page(BaseHTTPRequestHandler):
        def _do(self) -> None:
            url = f"http://localhost:{port}{self.path}"
            at, q = urlsplit(url), dict(parse_qsl(urlsplit(url).query))
            body = self.rfile.read(int(self.headers.get("content-length") or 0))
            if at.path == "/acme/authorize" and "as" not in q:
                fields = "".join(f"<input type=hidden name='{k}' value='{v}'>" for k, v in q.items())
                page = (
                    "<h1>Acme sign-in (mock)</h1><form>" + fields + "<input name=as value='sam@acme.test'>"
                    "<input name=name value='Sam Field'><input name=groups placeholder='groups, by comma'>"
                    "<button>Sign in</button></form>"
                )
                return self._answer(200, page.encode(), "text/html")
            if at.path == "/acme/authorize":
                email, name, groups = q.pop("as"), q.pop("name", ""), q.pop("groups", "")
                back = idp.sign_in(
                    f"{idp.issuer}/authorize?{urlencode(q)}", f"sub-{email}", email=email, email_verified=True,
                    name=name, groups=[g.strip() for g in groups.split(",") if g.strip()],
                )  # fmt: skip
                home = urlsplit(q["redirect_uri"])
                self.send_response(302)
                self.send_header("location", f"{home.scheme}://{home.netloc}{back}")
                self.end_headers()
                return None
            r = idp.handle(httpx.Request(self.command, url, headers=dict(self.headers.items()), content=body))
            return self._answer(r.status_code, r.content, r.headers.get("content-type", "text/plain"))

        def _answer(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("content-type", kind)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _do  # noqa: N815

    ThreadingHTTPServer(("127.0.0.1", port), Page).serve_forever()


if __name__ == "__main__":  # pragma: no cover
    _serve()
