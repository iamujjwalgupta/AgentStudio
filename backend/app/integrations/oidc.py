"""Signing people in through a company's identity provider (OpenID Connect Core 1.0, code flow
with PKCE).

The provider's own document says where everything is; its id token is believed only when it is
signed with a key it publishes, for this client, for the sign-in this browser began (nonce), and
is still fresh. Symmetric and unsigned tokens are never taken. The provider's words are shown to
nobody: a refusal is one of ours.
"""

import asyncio
import base64
import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit, urlunsplit

import httpx
import jwt

from app.integrations.oauth import Check, Client, OAuthError, _json, _post, _reason
from app.security.ssrf import UnsafeUrl, assert_safe_url

ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA")
LEEWAY = 60
SCOPE = "openid email profile"


class OidcError(OAuthError):
    """Why a sign-in could not be completed, in words for the workspace's owner."""


@dataclass(frozen=True)
class Provider:
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    userinfo_endpoint: str | None
    auth_methods: tuple[str, ...]


@dataclass(frozen=True)
class Person:
    """Who the provider says signed in."""

    subject: str
    email: str
    email_verified: bool | None  # None: it did not say
    name: str
    groups: tuple[str, ...] | None  # None: it did not say


def address_check(allow_private: bool) -> Callable[[str], Awaitable[None]]:
    async def check(url: str) -> None:
        try:
            parts = urlsplit(url)
            host = parts.hostname
        except ValueError:
            host = None
        if not host or parts.scheme not in ("http", "https") or parts.username is not None:
            raise UnsafeUrl("That is not a web address.")
        if allow_private:
            return
        if parts.scheme != "https":
            raise UnsafeUrl("The address must start with https://.")
        await assert_safe_url(url)

    return check


async def discover(http: httpx.AsyncClient, issuer: str, check: Check) -> Provider:
    base = issuer.rstrip("/")
    status, doc = await _json(http, "GET", f"{base}/.well-known/openid-configuration", check)
    if status != 200 or not isinstance(doc, dict):
        raise OidcError("No identity provider was found at that address. Check the issuer address.")
    said = doc.get("issuer")
    if not isinstance(said, str) or said.rstrip("/") != base:
        raise OidcError(
            "The identity provider gives a different issuer address for itself. Enter the exact one it gives "
            "(for Microsoft Entra ID, the address with your own tenant's ID in it)."
        )
    for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        if not isinstance(doc.get(key), str):
            raise OidcError(f"The identity provider does not give its {key.replace('_', ' ')}.")
        await check(doc[key])
    methods = doc.get("token_endpoint_auth_methods_supported")
    userinfo = doc.get("userinfo_endpoint")
    return Provider(
        issuer=said,
        authorization_endpoint=doc["authorization_endpoint"],
        token_endpoint=doc["token_endpoint"],
        jwks_uri=doc["jwks_uri"],
        userinfo_endpoint=userinfo if isinstance(userinfo, str) else None,
        auth_methods=tuple(str(m) for m in methods) if isinstance(methods, list) else ("client_secret_basic",),
    )


def client_of(p: Provider, client_id: str, secret: str) -> Client:
    if not secret:
        return Client(client_id)
    post = "client_secret_basic" not in p.auth_methods and "client_secret_post" in p.auth_methods
    return Client(client_id, secret, "client_secret_post" if post else "client_secret_basic")


def authorize_address(
    p: Provider, client_id: str, *, redirect: str, state: str, nonce: str, verifier: str, scope: str = SCOPE
) -> str:
    query = urlencode(
        {
            "response_type": "code",
            "response_mode": "query",
            "client_id": client_id,
            "redirect_uri": redirect,
            "scope": scope,
            "state": state,
            "nonce": nonce,
            "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("="),
            "code_challenge_method": "S256",
        }
    )
    at = urlsplit(p.authorization_endpoint)
    return urlunsplit((at.scheme, at.netloc, at.path, "&".join(q for q in (at.query, query) if q), ""))


async def finish(
    http: httpx.AsyncClient,
    p: Provider,
    client: Client,
    check: Check,
    *,
    code: str,
    redirect: str,
    verifier: str,
    nonce: str,
    groups_claim: str,
    want_groups: bool,
) -> Person:
    """Trades the code for who signed in."""
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect, "code_verifier": verifier}
    status, doc = await _post(http, p.token_endpoint, client, check, form)
    if status != 200 or not isinstance(doc, dict):
        raise OidcError(f"The identity provider did not complete the sign-in ({_reason(status, doc)}).")
    token = doc.get("id_token")
    if not isinstance(token, str):
        raise OidcError("The identity provider did not say who signed in.")
    claims = await _claims(http, p, client.client_id, check, token, nonce)
    access = doc.get("access_token")
    missing = not claims.get("email") or (want_groups and groups_claim not in claims)
    if missing and p.userinfo_endpoint and isinstance(access, str):
        # Some providers leave these out of the token and answer them here.
        status, more = await _json(
            http, "GET", p.userinfo_endpoint, check, headers={"authorization": f"Bearer {access}"}
        )
        if status == 200 and isinstance(more, dict) and more.get("sub") == claims["sub"]:
            taken = ("email", "email_verified") if not claims.get("email") else ()
            claims = {
                **claims,
                **{k: more[k] for k in (*taken, "name", groups_claim) if k in more and (k in taken or k not in claims)},
            }
    return _person(claims, groups_claim)


async def _claims(
    http: httpx.AsyncClient, p: Provider, client_id: str, check: Check, token: str, nonce: str
) -> dict[str, Any]:
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError:
        raise OidcError("The identity provider's answer could not be read.") from None
    algorithm, kid = header.get("alg"), header.get("kid")
    if algorithm not in ALGORITHMS:
        raise OidcError("The identity provider signs with a method that is not accepted. Use RS256 or ES256.")
    status, doc = await _json(http, "GET", p.jwks_uri, check)
    keys = doc.get("keys") if status == 200 and isinstance(doc, dict) else None
    fit = [
        k
        for k in (keys if isinstance(keys, list) else [])
        if isinstance(k, dict) and k.get("use", "sig") == "sig" and k.get("kty") != "oct"
        and (kid is None or k.get("kid") == kid)
    ]  # fmt: skip
    if len(fit) != 1:
        raise OidcError("The identity provider's signing key could not be found.")
    try:
        key = jwt.PyJWK(fit[0], algorithm=algorithm)
        claims: dict[str, Any] = await asyncio.to_thread(
            jwt.decode,
            token,
            key.key,
            algorithms=[algorithm],
            audience=client_id,
            issuer=p.issuer,
            leeway=LEEWAY,
            options={"require": ["exp", "iat", "aud", "iss", "sub"]},
        )
    except (jwt.PyJWTError, ValueError, TypeError):
        raise OidcError("The identity provider's answer did not pass its checks, so it was not trusted.") from None
    audience = claims["aud"]
    party = claims.get("azp")
    if (isinstance(audience, list) and len(audience) > 1 and party is None) or (
        party is not None and party != client_id
    ):
        raise OidcError("The identity provider's answer was meant for another application.")
    if not isinstance(claims["sub"], str) or not claims["sub"] or claims.get("nonce") != nonce:
        raise OidcError("The identity provider's answer was not for this sign-in.")
    return claims


def _person(claims: dict[str, Any], groups_claim: str) -> Person:
    said = claims.get("email_verified")
    # Some providers send it as text. Anything else that is not plainly true is no.
    verified = None if said is None else said is True or (isinstance(said, str) and said.lower() == "true")
    email = claims.get("email")
    given = claims.get(groups_claim)
    if isinstance(given, str):
        given = [given]
    name = claims.get("name") or " ".join(
        str(claims[k]) for k in ("given_name", "family_name") if isinstance(claims.get(k), str)
    )
    return Person(
        subject=claims["sub"],
        email=email.strip().lower() if isinstance(email, str) else "",
        email_verified=verified,
        name=str(name or "").strip()[:200],
        groups=tuple(g for g in given if isinstance(g, str)) if isinstance(given, list) else None,
    )
