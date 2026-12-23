"""The keys a team's outside agents are called with, encrypted inside the agent.

A worker of `spec.swarm.workers` may carry an `apiKey`. It is sealed whenever an agent is saved
(app/security/crypto.py, the same keys as connections), together with the workspace and the
address it was entered for: copied into another agent it does not open for another workspace or
another address. It is opened only to call that address, and leaves with neither a shared nor an
exported agent. A key saved before this is plain text and still works; saving the agent, or
`python -m app.security.rotate --apply`, seals it.
"""

import base64
import json
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from app.security.crypto import Secret, decrypt, encrypt, key_id_of

MARK = "sealed:"
PLAIN = "not encrypted"


class KeyUnreadable(Exception):
    """The stored key is not one this workspace may use at this address."""


def _each_worker(spec: Any, change: Callable[[dict[str, Any]], dict[str, Any]]) -> Any:
    """The spec with `change` made to every worker. The spec given is not altered, and comes back
    itself when nothing changed. One stored as JSON text (the older app did) comes back as text."""
    if isinstance(spec, str):
        try:
            inner = json.loads(spec)
        except ValueError:
            return spec
        new = _each_worker(inner, change) if isinstance(inner, dict) else inner
        return spec if new is inner else json.dumps(new)
    swarm = spec.get("swarm") if isinstance(spec, dict) else None
    workers = swarm.get("workers") if isinstance(swarm, dict) else None
    if not isinstance(workers, list):
        return spec
    out = [change(w) if isinstance(w, dict) else w for w in workers]
    if all(a is b for a, b in zip(out, workers, strict=True)):
        return spec
    return {**spec, "swarm": {**swarm, "workers": out}}  # type: ignore[dict-item]


def _each_key(spec: Any, change: Callable[[dict[str, Any], str], str | None]) -> Any:
    """The spec with every worker's key replaced by what `change` gives, or taken out for None."""

    def of(w: dict[str, Any]) -> dict[str, Any]:
        if "apiKey" not in w:
            return w
        stored = w["apiKey"]
        kept = change(w, stored) if isinstance(stored, str) and stored.strip() else None
        if kept is not None and kept == stored:
            return w
        return {k: v for k, v in w.items() if k != "apiKey"} | ({"apiKey": kept} if kept else {})

    return _each_worker(spec, of)


_SECRET_PARAMETER = re.compile(r"key|token|secret|passw|pwd|auth(?!or)|credential|^(?:code|sig|signature|sas)$", re.I)


def public_address(address: Any) -> Any:
    """An outside agent's address without a sign-in or key written into it (https://user:pass@...,
    ?code=...). One without any is returned exactly as it is."""
    if not isinstance(address, str):
        return address
    try:
        parts = urlsplit(address)
        given = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        return address
    kept = [(k, v) for k, v in given if not _SECRET_PARAMETER.search(k)]
    if "@" not in parts.netloc and len(kept) == len(given):
        return address
    query = parts.query if len(kept) == len(given) else urlencode(kept)
    return urlunsplit((parts.scheme, parts.netloc.rpartition("@")[2], parts.path, query, parts.fragment))


def scrub(said: Any, key: Any, address: Any) -> Any:
    """What an outside agent, or a failure to reach it, said: without the credentials it was called
    with. Servers do repeat them ("invalid key abc"), and what they say is kept with the run."""
    if isinstance(said, dict):
        return {scrub(k, key, address): scrub(v, key, address) for k, v in said.items()}
    if isinstance(said, list):
        return [scrub(v, key, address) for v in said]
    if not isinstance(said, str):
        return said
    held = [key.removeprefix("Bearer ").strip()] if isinstance(key, str) else []
    if isinstance(address, str) and public_address(address) != address:
        said = said.replace(address, public_address(address))
        parts = urlsplit(address)
        sign_in = f"{unquote(parts.username or '')}:{unquote(parts.password or '')}"
        held += [base64.b64encode(sign_in.encode()).decode()] if len(sign_in) > 1 else []
        held += [
            parts.password or "",
            unquote(parts.password or ""),
            *(v for k, v in parse_qsl(parts.query) if _SECRET_PARAMETER.search(k)),
        ]
    for secret in held:
        if len(secret) >= 4:  # shorter ones are in ordinary words
            said = said.replace(secret, "[key]")
    return said


def _open_addresses(spec: Any) -> list[tuple[str, str]]:
    """(outside agent's name, address without it) for each address that has a credential in it."""
    found: list[tuple[str, str]] = []

    def note(w: dict[str, Any]) -> dict[str, Any]:
        at = w.get("endpointUrl")
        if public_address(at) != at:
            found.append((str(w.get("name") or ""), str(public_address(at))))
        return w

    _each_worker(spec, note)
    return found


def address_problem(spec: Any, before: Any = None) -> str:
    """Why a spec may not be saved, or "". An address is shown wherever the agent is, so a
    credential does not belong in it. Agents that already have one keep working and saving."""
    known = _open_addresses(before)
    new = [name for name, at in _open_addresses(spec) if (name, at) not in known]
    if not new:
        return ""
    return (
        f"The address of {new[0] or 'an outside agent'} has a password or key in it."
        " Put it in the Access token field instead."
    )


def seal(spec: Any, secret: Secret, org_id: str, before: Any = None) -> Any:
    """The spec to store. A key that `before` already held, unchanged, keeps its sealed text, so
    saving the same agent twice stores the same thing. An address `shown` without the credential
    `before` has in it gets it back, until a new key is given for that outside agent."""
    addresses: dict[tuple[Any, Any], tuple[str, Any]] = {}

    def remember(w: dict[str, Any]) -> dict[str, Any]:
        at = w.get("endpointUrl")
        if isinstance(at, str) and public_address(at) != at:
            addresses[(w.get("id") or w.get("name"), public_address(at))] = (at, w.get("apiKey"))
        return w

    def restored(w: dict[str, Any]) -> dict[str, Any]:
        at, key = addresses.get((w.get("id") or w.get("name"), w.get("endpointUrl")), (None, None))
        given = w.get("apiKey")
        new = isinstance(given, str) and given.strip() and not given.startswith(MARK) and given != key
        return w if at is None or new else {**w, "endpointUrl": at}

    _each_worker(before, remember)
    if addresses:
        spec = _each_worker(spec, restored)
    held: list[tuple[str, Any]] = []
    _each_key(before, lambda w, stored: held.append((stored, w.get("endpointUrl"))) or stored)  # type: ignore[func-returns-value]

    def sealed(w: dict[str, Any], stored: str) -> str:
        if stored.startswith(MARK):
            return stored
        address = w.get("endpointUrl")
        for old, at in held:
            if old.startswith(MARK) and at == address and _open(old, secret) == [org_id, address, stored]:
                return old
        return MARK + encrypt(json.dumps([org_id, address, stored]), secret)

    return _each_key(spec, sealed)


def _open(stored: str, secret: Secret) -> Any:
    try:
        return json.loads(decrypt(stored.removeprefix(MARK), secret) or "null")
    except ValueError:
        return None


def open_key(stored: Any, secret: Secret, org_id: str, address: Any) -> Any:
    """The key to call `address` with, for a run of this workspace."""
    if not isinstance(stored, str) or not stored.startswith(MARK):
        return stored
    held = _open(stored, secret)
    if not isinstance(held, list) or held[:2] != [org_id, address]:
        raise KeyUnreadable("Its key could not be used here. Remove it from the team and add it again with its key.")
    return held[2]


def shown(spec: Any) -> Any:
    """A stored spec for the browser: its keys are sealed, and addresses have no credential."""

    def bare(w: dict[str, Any]) -> dict[str, Any]:
        at = w.get("endpointUrl")
        return w if public_address(at) == at else {**w, "endpointUrl": public_address(at)}

    return _each_worker(spec, bare)


def without(spec: Any) -> Any:
    """The spec without any key, or one written into an address: what leaves the workspace."""

    return shown(_each_key(spec, lambda _w, _stored: None))


def keys(spec: Any) -> list[str]:
    """Every worker's key as it is stored."""
    found: list[str] = []
    _each_key(spec, lambda _w, stored: found.append(stored) or stored)  # type: ignore[func-returns-value]
    return found


def in_the_open(spec: Any) -> list[tuple[str, str]]:
    """(outside agent's name, address) for each credential that is plain text: a key not sealed,
    or one written into the address, which is given here without it."""
    found: list[tuple[str, str]] = []

    def note(w: dict[str, Any], stored: str) -> str:
        if not stored.startswith(MARK):
            found.append((str(w.get("name") or ""), str(public_address(w.get("endpointUrl")) or "")))
        return stored

    _each_key(spec, note)
    return found + _open_addresses(spec)


def addresses_with_a_key(spec: Any) -> list[str]:
    return [name for name, _ in _open_addresses(spec)]


def key_of(stored: str) -> str | None:
    """Which encryption key a stored worker key is sealed with; PLAIN when with none."""
    return key_id_of(stored.removeprefix(MARK)) if stored.startswith(MARK) else PLAIN


def reseal(spec: Any, secret: Secret, org_id: str, current: str) -> tuple[Any, int, int]:
    """The spec with every key on the current encryption key: (spec, changed, could not be opened)."""
    changed = failed = 0

    def move(w: dict[str, Any], stored: str) -> str:
        nonlocal changed, failed
        if key_of(stored) == current:
            return stored
        held = _open(stored, secret) if stored.startswith(MARK) else [org_id, w.get("endpointUrl"), stored]
        new = MARK + encrypt(json.dumps(held), secret)
        # Read back before it replaces the only copy there is.
        if not isinstance(held, list) or _open(new, secret) != held:
            failed += 1
            return stored
        changed += 1
        return new

    return _each_key(spec, move), changed, failed
