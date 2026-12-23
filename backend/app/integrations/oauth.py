"""Signing a person in to an MCP server: the OAuth 2.1 code flow as MCP's authorization
specification (2026-07-28) sets it out for a client. Only the exchanges with the other side are
here; what is kept, sealed and for whom is in app/repositories/mcp.py.

    discover    who signs people in for this server (RFC 9728, then RFC 8414 or OpenID discovery)
    register    how Agent Studio is known there (its own metadata address, or RFC 7591)
    authorize   the address the person is sent to, with PKCE (S256), `state` and `resource`
    exchange    the code for tokens; `refresh` for new ones; `revoke` (RFC 7009)

Everything a server says about where to go next is an address someone else chose, so each one
passes `check` (app/security/ssrf.py) before it is called or a person is sent to it. The sign-in
service must be the one its own metadata names, must support S256, and must say so again (`iss`)
when it sends the person back. A token is only ever sent to the server it was issued for.
"""

import base64
import hashlib
import json
import re
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

import httpx

Check = Callable[[str], Awaitable[None]]
MAX_BYTES = 256 * 1024
SECONDS = 15.0


class OAuthError(RuntimeError):
    """What went wrong, in words for the person signing in. Never holds a secret or a token."""


class SignInLost(OAuthError):
    """The sign-in service no longer accepts this sign-in: the person has to sign in again."""


@dataclass(frozen=True)
class Service:
    """The sign-in service of one MCP server."""

    # The server a token is for (RFC 8707), and who issues it.
    resource: str
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    registration_endpoint: str | None = None
    revocation_endpoint: str | None = None
    # What to ask for: the server's own challenge, or everything it lists. None: say nothing.
    scope: str | None = None
    offline_access: bool = False
    says_issuer: bool = False
    metadata_client: bool = False
    auth_methods: tuple[str, ...] = ("client_secret_basic",)

    def stored(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def of(cls, d: dict[str, Any]) -> "Service":
        return cls(**{**d, "auth_methods": tuple(d.get("auth_methods") or ())})


@dataclass(frozen=True)
class Client:
    """How Agent Studio is known to a sign-in service."""

    client_id: str
    secret: str | None = None
    # none, client_secret_basic or client_secret_post
    method: str = "none"


@dataclass(frozen=True)
class Tokens:
    access: str
    refresh: str | None
    expires_in: int | None
    scope: str | None


# ── discovery ──────────────────────────────────────────────────────────────────


_PARAM = re.compile(r'([\w-]+)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^\s,"]+))')


def challenge_param(challenge: str, name: str) -> str | None:
    """One parameter of a WWW-Authenticate: Bearer challenge."""
    for line in challenge.split("\n"):
        at = re.search(r"\bbearer\b", line, re.I)
        if not at:
            continue
        # Each parameter in turn, so that one quoted inside another's value is not taken for it.
        for m in _PARAM.finditer(line, at.end()):
            if m.group(1).lower() == name:
                return re.sub(r"\\(.)", r"\1", m.group(2)) if m.group(2) is not None else m.group(3)
    return None


def canonical(url: str) -> str:
    """The server's address as the `resource` a token is asked for: no fragment, and scheme and
    host in lower case."""
    p = urlsplit(url)
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), "" if p.path == "/" else p.path, p.query, ""))


def _origin(url: str) -> str:
    p = urlsplit(url)
    return f"{p.scheme.lower()}://{p.netloc.lower()}"


def _well_known(url: str, name: str) -> list[str]:
    """The well-known addresses for something at `url`: with its path, then without."""
    path = urlsplit(url).path.rstrip("/")
    base = f"{_origin(url)}/.well-known/{name}"
    return [base + path, base] if path else [base]


async def _json(http: httpx.AsyncClient, method: str, url: str, check: Check, **kw: Any) -> tuple[int, Any]:
    """One exchange: its status and its JSON (None when it is not JSON). No redirect is followed."""
    await check(url)
    headers = {"accept": "application/json", **kw.pop("headers", {})}
    out = bytearray()
    try:
        async with http.stream(method, url, headers=headers, timeout=SECONDS, follow_redirects=False, **kw) as r:
            async for chunk in r.aiter_bytes():
                out += chunk
                if len(out) > MAX_BYTES:
                    raise OAuthError(f"{_origin(url)} sent more than can be read.")
            status = r.status_code
    except httpx.HTTPError as e:
        raise OAuthError(f"{_origin(url)} could not be reached ({type(e).__name__}).") from None
    try:
        return status, json.loads(bytes(out))
    except ValueError:
        return status, None


def _covers(resource: Any, url: str) -> bool:
    """Whether metadata about `resource` is about the server at `url`: the same address, or one
    above it on the same host."""
    if not isinstance(resource, str) or _origin(resource) != _origin(url):
        return False
    have, want = urlsplit(resource).path.rstrip("/"), urlsplit(url).path.rstrip("/")
    return want == have or want.startswith(have + "/")


async def discover(http: httpx.AsyncClient, url: str, challenge: str, check: Check) -> Service:
    """Who signs people in for the server at `url`, whose 401 said `challenge`."""
    named = challenge_param(challenge, "resource_metadata")
    about: dict[str, Any] | None = None
    for at in [named] if named else _well_known(url, "oauth-protected-resource"):
        status, doc = await _json(http, "GET", at, check)
        if status == 200 and isinstance(doc, dict):
            about = doc
            break
    if about is not None:
        if not _covers(about.get("resource"), url):
            raise OAuthError("The server's sign-in details are for a different address, so they were not used.")
        issuers = [i for i in about.get("authorization_servers") or [] if isinstance(i, str) and i]
        if not issuers:
            raise OAuthError("The server does not say who signs people in for it.")
        issuer = issuers[0]
        resource = str(about["resource"])
    elif named:
        raise OAuthError("The server's sign-in details could not be read.")
    else:
        # Servers from before RFC 9728 was required sign people in themselves.
        issuer, resource = _origin(url), canonical(url)

    scopes = (about or {}).get("scopes_supported")
    scope = challenge_param(challenge, "scope") or (
        " ".join(s for s in scopes if isinstance(s, str)) if isinstance(scopes, list) else None
    )
    meta = await _issuer_metadata(http, issuer, check, exact=about is not None)
    methods = meta.get("code_challenge_methods_supported")
    if not isinstance(methods, list) or "S256" not in methods:
        raise OAuthError("Its sign-in service does not support PKCE (S256), which a safe sign-in needs.")
    for key in ("authorization_endpoint", "token_endpoint"):
        if not isinstance(meta.get(key), str):
            raise OAuthError(f"Its sign-in service does not give its {key.replace('_', ' ')}.")
    await check(meta["authorization_endpoint"])  # a person's browser is sent there
    offered = meta.get("scopes_supported")
    auth = meta.get("token_endpoint_auth_methods_supported")
    return Service(
        resource=resource,
        issuer=str(meta["issuer"]),
        authorization_endpoint=meta["authorization_endpoint"],
        token_endpoint=meta["token_endpoint"],
        registration_endpoint=_text(meta.get("registration_endpoint")),
        revocation_endpoint=_text(meta.get("revocation_endpoint")),
        scope=scope or None,
        offline_access=isinstance(offered, list) and "offline_access" in offered,
        says_issuer=meta.get("authorization_response_iss_parameter_supported") is True,
        metadata_client=meta.get("client_id_metadata_document_supported") is True,
        auth_methods=tuple(str(m) for m in auth) if isinstance(auth, list) and auth else ("client_secret_basic",),
    )


def _text(v: Any) -> str | None:
    return v if isinstance(v, str) and v else None


async def _issuer_metadata(http: httpx.AsyncClient, issuer: str, check: Check, *, exact: bool) -> dict[str, Any]:
    path = urlsplit(issuer).path.rstrip("/")
    base = _origin(issuer)
    places = [f"{base}/.well-known/oauth-authorization-server{path}", f"{base}/.well-known/openid-configuration{path}"]
    if path:
        places.append(f"{base}{path}/.well-known/openid-configuration")
    for at in places:
        status, doc = await _json(http, "GET", at, check)
        if status == 200 and isinstance(doc, dict):
            said = doc.get("issuer")
            # Compared as it stands (RFC 8414 §3.3). Where the issuer was worked out from the
            # server's address rather than given, a closing slash is not a difference.
            same = said == issuer or (not exact and isinstance(said, str) and said.rstrip("/") == issuer.rstrip("/"))
            if not same:
                raise OAuthError("Its sign-in service gives a different name for itself, so it was not trusted.")
            return doc
    raise OAuthError("Its sign-in service could not be found.")


# ── registration ───────────────────────────────────────────────────────────────


def client_metadata(app_url: str) -> dict[str, Any]:
    """What Agent Studio says about itself, at the address that is its client id."""
    return {
        "client_id": metadata_address(app_url),
        "client_name": "Agent Studio",
        "client_uri": app_url.rstrip("/"),
        "redirect_uris": [redirect_address(app_url)],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "application_type": "web",
    }


def metadata_address(app_url: str) -> str:
    return f"{app_url.rstrip('/')}/api/oauth/client.json"


def redirect_address(app_url: str) -> str:
    return f"{app_url.rstrip('/')}/api/oauth/callback"


def method_for(service: Service, has_secret: bool) -> str:
    """How the client proves itself at the token endpoint."""
    if not has_secret:
        return "none"
    if "client_secret_basic" not in service.auth_methods and "client_secret_post" in service.auth_methods:
        return "client_secret_post"
    return "client_secret_basic"


async def register(http: httpx.AsyncClient, service: Service, app_url: str, check: Check) -> Client:
    """The client Agent Studio is at this service, where no admin entered one."""
    if service.metadata_client and app_url.startswith("https://"):
        return Client(metadata_address(app_url))
    if not service.registration_endpoint:
        raise OAuthError(
            "Its sign-in service does not let Agent Studio register itself. Register it there by hand, with the "
            f"redirect address {redirect_address(app_url)}, and enter the client ID it gives on the connection."
        )
    wanted = {k: v for k, v in client_metadata(app_url).items() if k != "client_id"}
    if not app_url.startswith("https://"):
        wanted["application_type"] = "native"  # a developer's own machine
    if "none" not in service.auth_methods:
        wanted["token_endpoint_auth_method"] = method_for(service, True)
    if service.scope:
        wanted["scope"] = service.scope
    status, doc = await _json(http, "POST", service.registration_endpoint, check, json=wanted)
    if status not in (200, 201) or not isinstance(doc, dict) or not _text(doc.get("client_id")):
        raise OAuthError(f"Its sign-in service refused to register Agent Studio ({_reason(status, doc)}).")
    secret = _text(doc.get("client_secret"))
    method = doc.get("token_endpoint_auth_method") or wanted["token_endpoint_auth_method"]
    if method not in ("client_secret_basic", "client_secret_post"):
        method = method_for(service, bool(secret))
    return Client(doc["client_id"], secret, method if secret else "none")


# ── the code flow ──────────────────────────────────────────────────────────────


def new_verifier() -> str:
    return secrets.token_urlsafe(48)


def authorize_address(
    service: Service, client: Client, *, redirect: str, state: str, verifier: str, scope: str | None
) -> str:
    asked = set((scope or "").split())
    if asked and service.offline_access:
        asked.add("offline_access")
    query = {
        "response_type": "code",
        "client_id": client.client_id,
        "redirect_uri": redirect,
        "state": state,
        "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("="),
        "code_challenge_method": "S256",
        "resource": service.resource,
        **({"scope": " ".join(sorted(asked))} if asked else {}),
    }
    p = urlsplit(service.authorization_endpoint)
    return urlunsplit((p.scheme, p.netloc, p.path, "&".join(q for q in (p.query, urlencode(query)) if q), ""))


def came_from(service: Service, iss: str | None) -> bool:
    """Whether the person was sent back by the service they were sent to (RFC 9207)."""
    return iss == service.issuer if iss is not None else not service.says_issuer


async def exchange(
    http: httpx.AsyncClient, service: Service, client: Client, check: Check, *, code: str, redirect: str, verifier: str
) -> Tokens:
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect, "code_verifier": verifier}
    status, doc = await _token(http, service, client, check, form)
    if status != 200:
        raise OAuthError(f"The sign-in could not be completed ({_reason(status, doc)}). Try again.")
    return _tokens(doc)


async def refresh(http: httpx.AsyncClient, service: Service, client: Client, check: Check, token: str) -> Tokens:
    form = {"grant_type": "refresh_token", "refresh_token": token}
    status, doc = await _token(http, service, client, check, form)
    if status in (400, 401, 403):
        raise SignInLost("The sign-in has ended. Sign in again.")
    if status != 200:
        raise OAuthError(f"The sign-in could not be renewed ({_reason(status, doc)}).")
    return _tokens(doc)


async def revoke(http: httpx.AsyncClient, service: Service, client: Client, check: Check, token: str) -> bool:
    """Tells the service a token is no longer wanted. True when it said yes."""
    if not service.revocation_endpoint:
        return False
    form = {"token": token}
    try:
        status, _ = await _post(http, service.revocation_endpoint, client, check, form)
    except Exception:  # noqa: BLE001 - what is kept here is deleted either way
        return False
    return status == 200


async def _token(
    http: httpx.AsyncClient, service: Service, client: Client, check: Check, form: dict[str, str]
) -> tuple[int, Any]:
    return await _post(http, service.token_endpoint, client, check, {**form, "resource": service.resource})


async def _post(
    http: httpx.AsyncClient, url: str, client: Client, check: Check, form: dict[str, str]
) -> tuple[int, Any]:
    headers = {}
    # With a Basic header too: the official SDK's sign-in service (1.x) refuses a request without it.
    form = {**form, "client_id": client.client_id}
    if client.method == "client_secret_basic" and client.secret:
        pair = f"{quote(client.client_id, safe='')}:{quote(client.secret, safe='')}"
        headers["authorization"] = f"Basic {base64.b64encode(pair.encode()).decode()}"
    elif client.method == "client_secret_post" and client.secret:
        form["client_secret"] = client.secret
    return await _json(http, "POST", url, check, data=form, headers=headers)


def _tokens(doc: Any) -> Tokens:
    access = _text(doc.get("access_token")) if isinstance(doc, dict) else None
    if not access or str(doc.get("token_type") or "").lower() != "bearer" or not re.fullmatch(r"[\x21-\x7e]+", access):
        raise OAuthError("Its sign-in service did not give a token that can be used.")
    lasts = doc.get("expires_in")
    seconds = int(float(lasts)) if re.fullmatch(r"\d{1,9}(\.\d+)?", str(lasts)) else None
    return Tokens(access, _text(doc.get("refresh_token")), seconds, _text(doc.get("scope")))


def _reason(status: int, doc: Any) -> str:
    """The error code a service gave (a fixed word such as invalid_grant), never its own prose."""
    code = doc.get("error") if isinstance(doc, dict) else None
    return code if isinstance(code, str) and re.fullmatch(r"[a-z_]{1,60}", code) else f"HTTP {status}"
