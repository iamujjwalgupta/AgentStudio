"""The keys a team's outside agents are called with, encrypted inside the agent.

A worker of `spec.swarm.workers` may carry an `apiKey`. It is sealed whenever an agent is saved
(app/security/crypto.py, the same keys as connections), together with the workspace and the
address it was entered for: copied into another agent it does not open for another workspace or
another address. It is opened only to call that address, and leaves with neither a shared nor an
exported agent. A key saved before this is plain text and still works; saving the agent, or
`python -m app.security.rotate --apply`, seals it.
"""

import json
from collections.abc import Callable
from typing import Any

from app.security.crypto import Secret, decrypt, encrypt, key_id_of

MARK = "sealed:"
PLAIN = "not encrypted"


class KeyUnreadable(Exception):
    """The stored key is not one this workspace may use at this address."""


def _each_key(spec: Any, change: Callable[[dict[str, Any], str], str | None]) -> Any:
    """The spec with every worker's key replaced by what `change` gives, or taken out for None.
    The spec given is not altered, and comes back itself when no worker has a key."""
    swarm = spec.get("swarm") if isinstance(spec, dict) else None
    workers = swarm.get("workers") if isinstance(swarm, dict) else None
    if not isinstance(workers, list) or not any(isinstance(w, dict) and "apiKey" in w for w in workers):
        return spec
    out: list[Any] = []
    for w in workers:
        if isinstance(w, dict) and "apiKey" in w:
            stored = w["apiKey"]
            kept = change(w, stored) if isinstance(stored, str) and stored.strip() else None
            w = {k: v for k, v in w.items() if k != "apiKey"} | ({"apiKey": kept} if kept else {})
        out.append(w)
    return {**spec, "swarm": {**swarm, "workers": out}}  # type: ignore[dict-item]


def seal(spec: Any, secret: Secret, org_id: str, before: Any = None) -> Any:
    """The spec to store. A key that `before` already held, unchanged, keeps its sealed text, so
    saving the same agent twice stores the same thing."""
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


def without(spec: Any) -> Any:
    """The spec without any key: what leaves the workspace."""
    return _each_key(spec, lambda _w, _stored: None)


def plain_keys(spec: Any) -> list[tuple[str, str]]:
    """(outside agent's name, address) for each key that is still plain text."""
    found: list[tuple[str, str]] = []

    def note(w: dict[str, Any], stored: str) -> str:
        if not stored.startswith(MARK):
            found.append((str(w.get("name") or ""), str(w.get("endpointUrl") or "")))
        return stored

    _each_key(spec, note)
    return found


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
