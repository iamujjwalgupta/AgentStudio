"""What the platform administrators decide for every workspace.

Stored as given in platform_settings.policy, one row for the installation; whatever is missing
has the default here, which is how everything worked before. Read only through `Policy.of`, so a
value nobody recognises can only ever mean the stricter choice.
"""

import fnmatch
import re
from dataclasses import dataclass
from typing import Any

from app.domain.providers import PROVIDER_IDS, PROVIDER_LABEL

# Who may make an account without an invitation: anyone, addresses in some domains, or nobody.
SIGN_UPS = ("open", "domains", "invited")
# Who may start another workspace: workspace admins, or platform administrators only.
CREATORS = ("admins", "platform")
# MCP servers and outside agents: any an admin approves, only on listed hosts, or none.
OUTSIDE = ("any", "listed", "off")
USD_MAX = 9_999_999_999.99  # numeric(12,2)

_DOMAIN = re.compile(r"(?!-)[a-z0-9-]{1,63}(?<!-)(\.(?!-)[a-z0-9-]{1,63}(?<!-))+")
_HOST = re.compile(r"(\*\.)?[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?")
_MODEL = re.compile(r"[A-Za-z0-9._:/@*-]{1,120}")


class InvalidPolicy(ValueError):
    """What is wrong with a policy, in words for the administrator saving it."""


def _choice(given: dict[str, Any], key: str, options: tuple[str, ...]) -> str:
    """What was chosen; the default (the first) when nothing was, the strictest (the last) when
    it is not one of the options."""
    if key not in given:
        return options[0]
    return given[key] if given[key] in options else options[-1]


def _words(given: Any) -> tuple[str, ...]:
    return tuple(v for v in given if isinstance(v, str)) if isinstance(given, list) else ()


def _usd(given: Any) -> float | None:
    if given is None:
        return None
    if isinstance(given, bool) or not isinstance(given, (int, float)) or not 0 <= given <= USD_MAX:
        return 0.0
    return float(given)


def _object(given: Any) -> dict[str, Any]:
    return given if isinstance(given, dict) else {}


@dataclass(frozen=True)
class Outside:
    """The rule for MCP servers, or for outside agents."""

    allow: str
    hosts: tuple[str, ...]

    def permits(self, host: str) -> bool:
        return self.allow == "any" or (self.allow == "listed" and any(matches_host(host, h) for h in self.hosts))


@dataclass(frozen=True)
class Policy:
    sign_ups: str
    sign_up_domains: tuple[str, ...]
    creators: str
    monthly_usd: float | None  # for a workspace that has no limit of its own; None: no limit
    providers: tuple[str, ...] | None  # None: every provider
    models: tuple[str, ...]  # patterns; none: every model
    mcp: Outside
    a2a: Outside

    @classmethod
    def of(cls, policy: Any) -> "Policy":
        p = _object(policy)

        def outside(key: str) -> Outside:
            o = _object(p.get(key, {}))
            return Outside(_choice(o, "allow", OUTSIDE), _words(o.get("hosts")))

        providers = p.get("providers")
        return cls(
            sign_ups=_choice(p, "signUps", SIGN_UPS),
            sign_up_domains=_words(p.get("signUpDomains")),
            creators=_choice(p, "creators", CREATORS),
            monthly_usd=_usd(p.get("monthlyUsd")),
            providers=None if providers is None else tuple(x for x in _words(providers) if x in PROVIDER_IDS),
            # Something there that is no list names no model at all.
            models=_words(p["models"]) if isinstance(p.get("models"), list) else ("",) if p.get("models") else (),
            mcp=outside("mcp"),
            a2a=outside("a2a"),
        )

    def as_json(self) -> dict[str, Any]:
        return {
            "signUps": self.sign_ups,
            "signUpDomains": list(self.sign_up_domains),
            "creators": self.creators,
            "monthlyUsd": self.monthly_usd,
            "providers": None if self.providers is None else list(self.providers),
            "models": list(self.models),
            "mcp": {"allow": self.mcp.allow, "hosts": list(self.mcp.hosts)},
            "a2a": {"allow": self.a2a.allow, "hosts": list(self.a2a.hosts)},
        }

    def may_sign_up(self, email: str) -> str:
        """Why this address may not make an account without an invitation, or ""."""
        if self.sign_ups == "open":
            return ""
        if self.sign_ups == "domains" and domain_of(email) in self.sign_up_domains:
            return ""
        return NOT_OPEN if self.sign_ups == "invited" else NOT_THAT_DOMAIN

    def refuses_model(self, provider: str, model: str) -> str:
        """Why this model may not be used, or ""."""
        if self.providers is not None and provider not in self.providers:
            return (
                f"{PROVIDER_LABEL.get(provider, provider)} is not one of the AI providers your platform administrator "
                "allows. Choose another provider in the builder."
            )
        if self.models and not any(fnmatch.fnmatchcase(model.lower(), m.lower()) for m in self.models):
            return (
                f"The model {model} is not one your platform administrator allows. Choose another model in the builder."
            )
        return ""


NOT_OPEN = "New accounts here need an invitation. Ask a workspace admin to invite you."
NOT_THAT_DOMAIN = (
    "New accounts here are for some email domains only, and this is not one of them. Ask a workspace admin to "
    "invite you."
)


def domain_of(email: str) -> str:
    return email.rsplit("@", 1)[-1].strip().lower() if "@" in email else ""


def matches_host(host: str, allowed: str) -> bool:
    return host.endswith(allowed[1:]) if allowed.startswith("*.") else host == allowed


# ── a policy being saved ───────────────────────────────────────────────────────


def _list(given: Any, what: str, pattern: re.Pattern[str], *, lower: bool = True, most: int = 200) -> list[str]:
    if not isinstance(given, list) or not all(isinstance(v, str) for v in given):
        raise InvalidPolicy(f"Give the {what} as a list.")
    out: list[str] = []
    for v in given:
        word = v.strip().lower() if lower else v.strip()
        if not word:
            continue
        if not pattern.fullmatch(word):
            raise InvalidPolicy(f"“{v.strip()[:80]}” is not one of the {what} that can be listed.")
        if word not in out:
            out.append(word)
    if len(out) > most:
        raise InvalidPolicy(f"List at most {most} {what}.")
    return out


def checked_domains(given: Any) -> list[str]:
    return _list(given, "email domains", _DOMAIN)


def checked_usd(given: Any) -> float | None:
    """A monthly limit in dollars; None is no limit."""
    if given is None:
        return None
    if isinstance(given, bool) or not isinstance(given, (int, float)) or not 0 <= given <= USD_MAX:
        raise InvalidPolicy("Enter the monthly limit in dollars, 0 or more, or leave it empty for no limit.")
    return round(float(given), 2)


def _one_of(given: Any, options: tuple[str, ...], message: str) -> str:
    if given not in options:
        raise InvalidPolicy(message)
    return str(given)


def checked(before: Any, given: dict[str, Any]) -> dict[str, Any]:
    """The policy to store: what was, with only what is sent changed."""
    out = Policy.of(before).as_json()
    if "signUps" in given:
        out["signUps"] = _one_of(given["signUps"], SIGN_UPS, "Choose who may sign up: open, domains or invited.")
    if "signUpDomains" in given:
        out["signUpDomains"] = checked_domains(given["signUpDomains"])
    if out["signUps"] == "domains" and not out["signUpDomains"]:
        raise InvalidPolicy("Add at least one email domain, or choose another sign-up rule.")
    if "creators" in given:
        out["creators"] = _one_of(given["creators"], CREATORS, "Choose who may create workspaces: admins or platform.")
    if "monthlyUsd" in given:
        out["monthlyUsd"] = checked_usd(given["monthlyUsd"])
    if "providers" in given:
        chosen = given["providers"]
        if chosen is not None and (
            not isinstance(chosen, list) or any(p not in PROVIDER_IDS for p in chosen) or not chosen
        ):
            raise InvalidPolicy("Choose at least one AI provider, or allow all of them.")
        out["providers"] = None if chosen is None else [p for p in PROVIDER_IDS if p in chosen]
    if "models" in given:
        out["models"] = _list(given["models"], "model names", _MODEL, lower=False)
    for key, what in (("mcp", "MCP servers"), ("a2a", "outside agents")):
        if key not in given:
            continue
        rule = _object(given[key])
        allow = _one_of(rule.get("allow", out[key]["allow"]), OUTSIDE, f"Choose which {what} are allowed.")
        hosts = _list(rule.get("hosts", out[key]["hosts"]), "host names", _HOST)
        if allow == "listed" and not hosts:
            raise InvalidPolicy(f"List at least one host for {what}, or switch them off.")
        out[key] = {"allow": allow, "hosts": hosts}
    return out
