"""What a workspace masks in every run, whatever an agent's own settings say
(app/domain/security_policy.masking_of, pinned to the run by app/engine/protection.py).

An agent's own masking (app/engine/guardrails.mask_pii) matches generously, as it always has: any
nine or ten digits in a row count as a phone or ID number, invoice numbers included. That is one
builder's choice for one agent. A rule for everybody must leave ordinary figures alone, so these
patterns are exact: a card number has a valid check digit, an ID has its country's own format.
The labels are the same.

Masked: what the model is told, what it is asked to do, the run's answer, and its steps as they
are kept. Not masked: an action held for approval (it is carried out exactly as shown), files
people upload, and the tables and files a run builds straight from a database.
"""

import re
from collections.abc import Iterable
from typing import Any

CARDS, CREDENTIALS, NATIONAL_IDS, PHONES, EMAILS = KINDS = (
    "cards", "credentials", "national_ids", "phones", "emails",
)  # fmt: skip

_CARD = re.compile(
    r"(?<![\w.-])(?:[2-6]\d{3}([ -])\d{4}\1\d{4}\1\d{1,7}|3[47]\d{2}([ -])\d{6}\2\d{5}"
    r"|4\d{12}(?:\d{3}){0,2}|(?:5[1-5]|2[2-7])\d{14}|3[47]\d{13}|6(?:011|4[4-9]\d|5\d\d)\d{12}|35\d{14}"
    r"|3(?:0[0-5]|[68]\d)\d{11})(?![\w-]|\.\d)"
)
_KEYS = [
    ("PRIVATE_KEY_BLOCK", r"-----BEGIN [A-Z ]*PRIVATE KEY-----.+?-----END [A-Z ]*PRIVATE KEY-----"),
    ("BEARER_TOKEN", r"\bBearer\s+[A-Za-z0-9_\-.=+/]{20,}"),
    ("API_KEY", r"\bsk-(?:ant-|proj-|live-)?[A-Za-z0-9_-]{20,}|\b[rs]k_live_[A-Za-z0-9]{16,}"),
    ("GOOGLE_API_KEY", r"\bAIza[0-9A-Za-z_-]{35}(?![\w-])"),
    ("GITHUB_TOKEN", r"\bgh[pousr]_[A-Za-z0-9]{36,}|\bgithub_pat_[A-Za-z0-9_]{40,}"),
    ("SLACK_TOKEN", r"\bxox[abeprs]-[A-Za-z0-9-]{10,}|https://hooks\.slack\.com/services/[A-Za-z0-9/]+"),
    ("AWS_ACCESS_KEY", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ("SIGNED_TOKEN", r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
]
_KEY_PATTERNS = [(label, re.compile(p, re.S)) for label, p in _KEYS]
_SECRET_NAME = (
    r"(?:api[_-]?key|client[_-]?secret|secret(?:[_-]?(?:access[_-]?)?key)?|password|passwd|passphrase"
    r"|(?:access|auth|refresh|api|bearer)[_-]?token|private[_-]?key)"
)
# Named as a secret and given a value: only the value is hidden, so the text around it stays whole.
_NAMED = re.compile(rf"(?<![A-Za-z])({_SECRET_NAME}\\?[\"']?\s*[:=]\s*)(\\?[\"'])((?:(?!\2)[^\s\\]){{8,}})(\2)", re.I)
_SECRET_FIELD = re.compile(_SECRET_NAME, re.I)
_DIGIT = r"(?<![\w.-])"
_END = r"(?![\w-]|\.\d)"
_SSN = re.compile(rf"{_DIGIT}(?!000|666|9)\d{{3}}-(?!00)\d{{2}}-(?!0000)\d{{4}}{_END}")
_AADHAAR = re.compile(rf"{_DIGIT}[2-9]\d{{3}}([ -])\d{{4}}\1\d{{4}}{_END}(?!\1\d)")
_NINO = re.compile(rf"{_DIGIT}(?!BG|GB|NK|KN|TN|NT|ZZ)[A-CEGHJ-PR-TW-Z][A-CEGHJ-NPR-TW-Z] \d\d \d\d \d\d [A-D]{_END}")
_PHONE = re.compile(
    rf"{_DIGIT}(?:\+[1-9]\d{{0,2}}(?:[ .-]?\(?\d{{1,5}}\)?){{2,5}}|\(\d{{3}}\) ?\d{{3}}[-. ]\d{{4}}"
    rf"|\d{{3}}([-.])\d{{3}}\1\d{{4}}){_END}"
)
# "+1 234 567 890" is as likely a figure as a phone number: thousands, with a sign.
_THOUSANDS = re.compile(r"\+\d{1,3}(?:([ .])\d{3})(?:\1\d{3})*")
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,24})\b")


def _dihedral(j: int, k: int) -> int:
    """The group of order ten that Aadhaar's check digit (Verhoeff's) is worked out in."""
    a, b = j % 5, k % 5
    return ((a + b if j < 5 else a - b) % 5) + (5 if (j < 5) != (k < 5) else 0)


_D = [[_dihedral(j, k) for k in range(10)] for j in range(10)]
_P = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4]]
for _i in range(2, 8):
    _P.append([_P[_i - 1][_P[1][_n]] for _n in range(10)])


def _digits(s: str) -> list[int]:
    return [int(c) for c in s if c.isdigit()]


def luhn(s: str) -> bool:
    d = _digits(s)
    total = sum(d[-1::-2]) + sum(sum(divmod(2 * x, 10)) for x in d[-2::-2])
    return 13 <= len(d) <= 19 and total % 10 == 0 and len(set(d)) > 1


def verhoeff(s: str) -> bool:
    c = 0
    for i, n in enumerate(reversed(_digits(s))):
        c = _D[c][_P[i % 8][n]]
    return c == 0


def mask(body: str, kinds: Iterable[str]) -> str:
    """The text with everything of these kinds replaced by a label."""
    kinds = set(kinds)
    if not kinds or not body:
        return body
    if CREDENTIALS in kinds:
        for label, p in _KEY_PATTERNS:
            body = p.sub(f"[REDACTED_{label}]", body)
        body = _NAMED.sub(
            lambda m: m[0] if m[3].startswith("[REDACTED") else f"{m[1]}{m[2]}[REDACTED_SECRET]{m[4]}", body
        )
    if CARDS in kinds:
        body = _CARD.sub(
            lambda m: f"[REDACTED_CC:•••• {''.join(map(str, _digits(m[0])[-4:]))}]" if luhn(m[0]) else m[0], body
        )
    if NATIONAL_IDS in kinds:
        body = _SSN.sub("[REDACTED_SSN]", body)
        body = _AADHAAR.sub(lambda m: "[REDACTED_ID]" if verhoeff(m[0]) else m[0], body)
        body = _NINO.sub("[REDACTED_ID]", body)
    if PHONES in kinds:
        body = _PHONE.sub(_phone, body)
    if EMAILS in kinds:
        body = _EMAIL.sub(r"[REDACTED_EMAIL:••••@\1]", body)
    return body


def _phone(m: re.Match[str]) -> str:
    s = m[0]
    return "[REDACTED_PHONE]" if 8 <= len(_digits(s)) <= 15 and not _THOUSANDS.fullmatch(s) else s


def mask_values(v: Any, kinds: Iterable[str], field: str = "") -> Any:
    """A value with every text in it masked, its shape kept. A text in a field named as a secret
    ("password") is hidden whole."""
    kinds = set(kinds)
    if not kinds:
        return v
    if isinstance(v, str):
        if CREDENTIALS in kinds and len(v) >= 8 and _SECRET_FIELD.fullmatch(field) and "[REDACTED" not in v:
            return "[REDACTED_SECRET]"
        return mask(v, kinds)
    if isinstance(v, int) and v > 10**11:  # a card number a database keeps as a number
        said = mask(str(v), kinds)
        return v if said == str(v) else said
    if isinstance(v, dict):
        return {k: mask_values(x, kinds, str(k)) for k, x in v.items()}
    if isinstance(v, list):
        return [mask_values(x, kinds, field) for x in v]
    return v


def kinds_of(spec: Any) -> list[str]:
    """What the workspace masks in this run: pinned when it started."""
    p = spec.get("protection") if isinstance(spec, dict) else None
    given = p.get("mask") if isinstance(p, dict) else None
    return [k for k in given if k in KINDS] if isinstance(given, list) else []
