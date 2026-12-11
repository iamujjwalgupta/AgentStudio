"""Staging drills: nothing leaves the process by another way either.

The drill transport (drills.py) answers every call made through the app's HTTP client. Email
goes by SMTP instead, and a Slack notice whose caller had no client to hand would open its own,
so each such path asks here first: armed, it keeps what it would have sent as a file under
<storage>/drill/notices/<channel>/ and sends nothing. The paths: notify's email and Slack, the
send_email tool, and the SMTP connection test.

Armed by drills.install, in a process with STAGING_DRILLS_ENABLED (which the settings refuse in
production), and disarmed when that app stops. Process-wide on purpose: a caller that forgets
to pass the drill's client still cannot send a real notification.
"""

import json
import os
import re
import uuid
from pathlib import Path
from typing import Any, Literal

_root: Path | None = None

DRILL_ID = re.compile(r"drill[- ]([\w.-]+)")


def arm(root: Path) -> None:
    global _root
    _root = root


def disarm() -> None:
    global _root
    _root = None


def armed() -> bool:
    return _root is not None


def _safe(name: str) -> str:
    return re.sub(r"[^\w.-]", "_", name)[:80] or "unknown"


def keep(channel: Literal["email", "slack"], *, to: Any, subject: str, body: str) -> Path:
    """Keeps a notice that would have been sent, filed by the drill it names (else unknown)."""
    if _root is None:
        raise RuntimeError("the drill sink is not armed")
    m = DRILL_ID.search(f"{subject}\n{body}")
    folder = _root / "notices" / channel / _safe(m.group(1) if m else "unknown")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{uuid.uuid4().hex}.json"
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps({"channel": channel, "to": to, "subject": subject, "body": body[:2000]}))
        f.flush()
        os.fsync(f.fileno())
    return path
