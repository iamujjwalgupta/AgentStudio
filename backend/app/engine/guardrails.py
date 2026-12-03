"""Masking personal data and secrets, and the per-agent rate limit: a port of
src/lib/guardrails.ts (maskPII, checkRateLimit).

The patterns are the TypeScript's own regular expressions, read with JavaScript's
rules (app.sandbox.js.rx), so a run masks exactly what it masked before.
"""

import logging
import math
import re
import time
from dataclasses import dataclass, field
from typing import Any

from app.export.js import truthy
from app.sandbox.js import rx

log = logging.getLogger(__name__)

_CREDIT_CARD = (
    r"\b(?:4[0-9]{12}(?:[0-9]{3})?|5[1-5][0-9]{14}|6(?:011|5[0-9][0-9])[0-9]{12}|3[47][0-9]{13}"
    r"|3(?:0[0-5]|[68][0-9])[0-9]{11}|(?:2131|1800|35\d{3})\d{11})\b"
)
_GENERIC_CC = r"\b(?:\d{4}[ -]?){3}\d{4}\b"
_EMAIL = r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,7}\b"
# High-entropy credentials, API keys, bearer tokens, private keys: (name, pattern, flags).
_API_KEYS = [
    ("Bearer Token", r"Bearer\s+[A-Za-z0-9_\-\.]{20,}", ""),
    ("Anthropic / OpenAI API Key", r"\b(sk-(?:ant|proj|live)?[a-zA-Z0-9_\-]{20,})\b", ""),
    ("Google API Key", r"\b(AIza[0-9A-Za-z_\-]{35})\b", ""),
    ("GitHub Token", r"\b(gh[pousr]_[A-Za-z0-9_]{36,})\b", ""),
    ("AWS Access Key", r"\b(AKIA[0-9A-Z]{16})\b", ""),
    (
        "Generic Secret / Key",
        r"""(?:api[_-]?key|secret|password|token)["']?\s*[:=]\s*["']([A-Za-z0-9_\-!@#$%^&*]{16,})["']""",
        "i",
    ),
    ("RSA / Private Key Block", r"-----BEGIN [A-Z ]+PRIVATE KEY-----[^-]+-----END [A-Z ]+PRIVATE KEY-----", ""),
]
_PHONE = r"\b(?:\+?\d{1,3}[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b"
_SSN = r"\b\d{3}[-]?\d{2}[-]?\d{4}\b"


def _sub(pattern: re.Pattern[str], s: str, repl: Any) -> tuple[str, int]:
    """String.replace(/…/g, fn): every match, with a count."""
    return pattern.subn(repl, s)


def _last4(match: re.Match[str]) -> str:
    return re.sub(r"\D", "", match.group(0), flags=re.ASCII)[-4:]


def _custom(pattern: str) -> re.Pattern[str]:
    # JavaScript writes a named group (?<name>…); Python (?P<name>…).
    return rx(re.sub(r"\(\?<(?![=!])", "(?P<", pattern), "i")


def mask_pii(text: str, options: dict[str, Any] | None = None) -> dict[str, Any]:
    """maskPII(text, options): {text, detections, hasRedactions}. `options` holds the
    guardrail flags (enabled, redactCreditCards, …, customPatterns); a flag left out
    counts as on, as in the TypeScript."""
    o = options or {}
    if not truthy(o.get("enabled")) or not text:
        return {"text": text, "detections": [], "hasRedactions": False}

    masked = text
    detections: list[dict[str, Any]] = []

    if o.get("redactCreditCards") is not False:
        cc = 0
        for p in (_CREDIT_CARD, _GENERIC_CC):
            masked, n = _sub(rx(p), masked, lambda m: f"[REDACTED_CC:•••• {_last4(m)}]")
            cc += n
        if cc:
            detections.append({"type": "credit_card", "name": "Credit Card", "count": cc})

    if o.get("redactEmails") is not False:

        def email(m: re.Match[str]) -> str:
            parts = m.group(0).split("@")
            return f"[REDACTED_EMAIL:••••@{parts[1] if len(parts) > 1 and parts[1] else 'domain.com'}]"

        masked, n = _sub(rx(_EMAIL), masked, email)
        if n:
            detections.append({"type": "email", "name": "Email Address", "count": n})

    if o.get("redactCredentials") is not False:
        creds = 0
        for name, p, flags in _API_KEYS:
            label = "[REDACTED_" + re.sub(r"\s+", "_", name.upper()) + "]"
            masked, n = _sub(rx(p, flags), masked, lambda _m, label=label: label)
            creds += n
        if creds:
            detections.append({"type": "credential", "name": "API Key / Secret Token", "count": creds})

    if o.get("redactPhoneNumbers") is not False:
        masked, n1 = _sub(rx(_PHONE), masked, lambda _m: "[REDACTED_PHONE]")
        masked, n2 = _sub(rx(_SSN), masked, lambda _m: "[REDACTED_SSN]")
        if n1 + n2:
            detections.append({"type": "phone", "name": "Phone / SSN", "count": n1 + n2})

    custom = o.get("customPatterns")
    if isinstance(custom, list):
        for c in custom:
            try:
                pattern = _custom(c["pattern"])
                name = c.get("name")

                def replacement(_m: re.Match[str], c: Any = c, name: Any = name) -> str:
                    return c.get("replacement") or f"[REDACTED_{name.upper()}]"

                masked, n = _sub(pattern, masked, replacement)
                if n:
                    detections.append({"type": "custom", "name": name, "count": n})
            except Exception:  # noqa: BLE001 - a bad pattern is skipped, as in the TypeScript
                log.warning("dlp.invalid_custom_pattern")

    return {"text": masked, "detections": detections, "hasRedactions": bool(detections)}


def dlp_options(guardrails: Any) -> dict[str, Any]:
    """The masking options an agent's guardrails ask for (as the orchestrator passes them)."""
    g = guardrails if isinstance(guardrails, dict) else {}
    return {
        "enabled": True,
        "redactCreditCards": g.get("redactCreditCards"),
        "redactEmails": g.get("redactEmails"),
        "redactCredentials": g.get("redactCredentials"),
        "redactPhoneNumbers": g.get("redactPhoneNumbers"),
        "customPatterns": g.get("customDlpPatterns"),
    }


# ── the per-agent rate limit ─────────────────────────────────────────────────────


@dataclass
class _Bucket:
    timestamps: list[float] = field(default_factory=list)
    token_count: float = 0
    last_reset: float = 0


_buckets: dict[str, _Bucket] = {}


def _now_ms() -> float:
    return time.time() * 1000


def check_rate_limit(agent_id: str, limit_rpm: Any = 60, limit_tpm: Any = None, estimated_tokens: float = 0) -> dict:
    """A sliding one-minute window per agent, in this process's memory, as in the
    TypeScript: {allowed, remainingRpm, remainingTpm?, retryAfterSeconds}."""
    now = _now_ms()
    window = 60_000
    bucket = _buckets.get(agent_id)
    if bucket is None:
        bucket = _buckets[agent_id] = _Bucket(last_reset=now)
    bucket.timestamps = [t for t in bucket.timestamps if now - t < window]
    if now - bucket.last_reset >= window:
        bucket.token_count = 0
        bucket.last_reset = now
    requests, tokens = len(bucket.timestamps), bucket.token_count

    if limit_rpm and limit_rpm > 0 and requests >= limit_rpm:
        oldest = bucket.timestamps[0] if bucket.timestamps else now
        return {
            "allowed": False,
            "remainingRpm": 0,
            "retryAfterSeconds": max(1, math.ceil((oldest + window - now) / 1000)),
        }
    if limit_tpm and limit_tpm > 0 and tokens + estimated_tokens > limit_tpm:
        return {
            "allowed": False,
            "remainingRpm": max(0, limit_rpm - requests),
            "remainingTpm": 0,
            "retryAfterSeconds": max(1, math.ceil((bucket.last_reset + window - now) / 1000)),
        }
    bucket.timestamps.append(now)
    bucket.token_count += estimated_tokens
    return {
        "allowed": True,
        "remainingRpm": max(0, limit_rpm - len(bucket.timestamps)),
        "remainingTpm": max(0, limit_tpm - bucket.token_count) if limit_tpm else None,
        "retryAfterSeconds": 0,
    }
