"""Connection secrets, encrypted at rest: a port of src/lib/crypto.ts.

AES-256-GCM with a key derived from AUTH_SECRET (SHA-256), stored as
"iv.tag.data" in base64, so either app reads what the other wrote. Secrets are
never sent to the browser.
"""

import base64
import hashlib
import os

import structlog
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

log = structlog.get_logger()

# What the TypeScript falls back to when AUTH_SECRET is unset (development only).
_DEV_SECRET = "dev-secret-change-me"


def _key(secret: str) -> bytes:
    return hashlib.sha256((secret or _DEV_SECRET).encode("utf-8")).digest()


def encrypt(plain: str, secret: str) -> str:
    iv = os.urandom(12)
    sealed = AESGCM(_key(secret)).encrypt(iv, plain.encode("utf-8"), None)
    data, tag = sealed[:-16], sealed[-16:]
    return ".".join(base64.b64encode(x).decode("ascii") for x in (iv, tag, data))


def decrypt(blob: str | None, secret: str) -> str:
    """The plain text, or "" when the blob is empty, malformed or was sealed with another key."""
    if not blob:
        return ""
    parts = blob.split(".")
    if len(parts) != 3:
        return ""
    try:
        iv, tag, data = (base64.b64decode(p) for p in parts)
        return AESGCM(_key(secret)).decrypt(iv, data + tag, None).decode("utf-8")
    except Exception:  # noqa: BLE001 - any failure means "cannot read it", as in the TypeScript
        log.warning("decryption_failed")
        return ""
