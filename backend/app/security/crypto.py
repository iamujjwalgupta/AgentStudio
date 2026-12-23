"""Connection secrets, encrypted at rest (AES-256-GCM). Never sent to the browser.

Two formats are read:

* ``iv.tag.data``, as src/lib/crypto.ts writes it: the key is derived from AUTH_SECRET, so
  either app reads what the other wrote. Written while ENCRYPTION_KEYS is not set.
* ``v2.<key id>.iv.tag.data``: sealed with a key of its own, named in the text. Written once
  ENCRYPTION_KEYS is set. The format and the key's id are authenticated with the data.

ENCRYPTION_KEYS is a list: the first key seals everything new, the others are only read. That
is what makes a rotation safe: a new key is added before it is used, and an old one is removed
only when nothing is sealed with it any more (app/security/rotate.py, backend/README.md).
"""

import base64
import binascii
import hashlib
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

import structlog
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

log = structlog.get_logger()

# What the TypeScript falls back to when AUTH_SECRET is unset (development only).
_DEV_SECRET = "dev-secret-change-me"

VERSION = "v2"
# The id reported for text sealed with the key derived from AUTH_SECRET.
AUTH_SECRET_KEY = "auth-secret"
_KEY_ID = re.compile(r"[A-Za-z0-9_-]{1,32}")
KEY_BYTES = 32


@dataclass(frozen=True)
class Keyring:
    """The keys this app holds. Never printed: a key in a log is a key given away."""

    auth_secret: str = field(repr=False)
    keys: Mapping[str, bytes] = field(default_factory=dict, repr=False)
    current: str | None = None

    def __post_init__(self) -> None:
        if self.current is not None and self.current not in self.keys:
            raise ValueError("The current encryption key is not in the key ring.")

    @property
    def current_id(self) -> str:
        """The id of the key new text is sealed with."""
        return self.current or AUTH_SECRET_KEY

    def reads(self, key_id: str) -> bool:
        return key_id == AUTH_SECRET_KEY or key_id in self.keys


# What seals and opens: a key ring, or AUTH_SECRET alone (the first format only).
Secret = str | Keyring


def parse_keys(value: str) -> list[tuple[str, bytes]]:
    """ENCRYPTION_KEYS: "id:key,id:key", each key 32 bytes in base64, the current one first.
    "auth-secret" on its own may stand first: go on sealing with AUTH_SECRET, and only read the
    rest. Its errors name the entry, never the key."""
    out: list[tuple[str, bytes]] = []
    for n, entry in enumerate((e.strip() for e in value.split(",")), start=1):
        if not entry or (n == 1 and entry == AUTH_SECRET_KEY):
            continue
        key_id, sep, encoded = entry.partition(":")
        key_id = key_id.strip()
        if not sep or not _KEY_ID.fullmatch(key_id):
            raise ValueError(
                f"ENCRYPTION_KEYS entry {n} must be written id:key, with an id of letters, numbers, - and _."
            )
        if key_id == AUTH_SECRET_KEY:
            raise ValueError(f'ENCRYPTION_KEYS entry {n}: "{AUTH_SECRET_KEY}" is reserved. Choose another id.')
        if key_id in (k for k, _ in out):
            raise ValueError(f'ENCRYPTION_KEYS has the id "{key_id}" twice.')
        try:
            key = base64.b64decode(encoded.strip().replace("-", "+").replace("_", "/"), validate=True)
        except (binascii.Error, ValueError):
            key = b""
        if len(key) != KEY_BYTES:
            raise ValueError(f'ENCRYPTION_KEYS: the key "{key_id}" must be {KEY_BYTES} bytes in base64.')
        if key in (k for _, k in out):
            raise ValueError(f'ENCRYPTION_KEYS: "{key_id}" is the same key as another entry.')
        out.append((key_id, key))
    return out


def keyring(auth_secret: str, encryption_keys: str = "") -> Keyring:
    keys = parse_keys(encryption_keys)
    derived_first = encryption_keys.split(",")[0].strip() == AUTH_SECRET_KEY
    return Keyring(auth_secret, dict(keys), keys[0][0] if keys and not derived_first else None)


def _derived(secret: str) -> bytes:
    return hashlib.sha256((secret or _DEV_SECRET).encode("utf-8")).digest()


def _ring(secret: Secret) -> Keyring:
    return secret if isinstance(secret, Keyring) else Keyring(secret)


def _aad(key_id: str) -> bytes:
    return f"{VERSION}.{key_id}".encode("ascii")


def key_id_of(blob: str | None) -> str | None:
    """Which key a stored secret is sealed with, or None when it is in neither format."""
    parts = (blob or "").split(".")
    if len(parts) == 5 and parts[0] == VERSION and _KEY_ID.fullmatch(parts[1]):
        return parts[1]
    return AUTH_SECRET_KEY if len(parts) == 3 else None


def encrypt(plain: str, secret: Secret) -> str:
    ring = _ring(secret)
    iv = os.urandom(12)
    if ring.current is None:
        prefix, key, aad = "", _derived(ring.auth_secret), None
    else:
        prefix, key, aad = f"{VERSION}.{ring.current}.", ring.keys[ring.current], _aad(ring.current)
    sealed = AESGCM(key).encrypt(iv, plain.encode("utf-8"), aad)
    data, tag = sealed[:-16], sealed[-16:]
    return prefix + ".".join(base64.b64encode(x).decode("ascii") for x in (iv, tag, data))


def decrypt(blob: str | None, secret: Secret) -> str:
    """The plain text, or "" when the blob is empty, malformed or was sealed with a key this
    app does not hold."""
    if not blob:
        return ""
    ring = _ring(secret)
    key_id = key_id_of(blob)
    if key_id is None:
        return ""
    if not ring.reads(key_id):
        # Not the same as damaged text: the key was removed too early, or not added here yet.
        log.error("decryption_key_missing", key_id=key_id)
        return ""
    try:
        iv, tag, data = (base64.b64decode(p) for p in blob.split(".")[-3:])
        if key_id == AUTH_SECRET_KEY:
            return AESGCM(_derived(ring.auth_secret)).decrypt(iv, data + tag, None).decode("utf-8")
        return AESGCM(ring.keys[key_id]).decrypt(iv, data + tag, _aad(key_id)).decode("utf-8")
    except Exception:  # noqa: BLE001 - any failure means "cannot read it", as in the TypeScript
        log.warning("decryption_failed", key_id=key_id)
        return ""
