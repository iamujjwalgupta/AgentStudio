"""Login lock-out, as in the Next.js app: 5 failures lock that IP + email for 5 minutes.

Kept in this process's memory for now (each instance counts on its own), like the
current app. Moving it to Postgres so it holds across instances is a later step.
"""

import time
from dataclasses import dataclass

MAX_FAILURES = 5
LOCK_SECONDS = 5 * 60


@dataclass
class _Record:
    count: int = 0
    lock_until: float = 0.0


class LoginLimiter:
    def __init__(self) -> None:
        self._records: dict[str, _Record] = {}

    def retry_after(self, key: str, now: float | None = None) -> int | None:
        """Seconds until this key may try again, or None if it may try now."""
        now = time.time() if now is None else now
        record = self._records.get(key)
        if record and record.lock_until > now:
            return int(record.lock_until - now) + 1
        return None

    def failed(self, key: str, now: float | None = None) -> None:
        now = time.time() if now is None else now
        record = self._records.setdefault(key, _Record())
        record.count += 1
        if record.count >= MAX_FAILURES:
            record.lock_until = now + LOCK_SECONDS

    def succeeded(self, key: str) -> None:
        self._records.pop(key, None)
