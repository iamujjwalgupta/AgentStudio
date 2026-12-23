"""A workspace's security policy: what its owner and admins decide for everyone in it.

Stored as given in security_policies.policy, one row per workspace; whatever is missing has the
default here. Read through `access_of`, never from the JSON directly, so a value nobody
recognises can only ever mean the stricter choice.
"""

from typing import Any

# Who may add, change and remove these. "admins": the owner and admins. "builders": builders too.
ACCESS_AREAS = ("connections", "apps")
ACCESS_LEVELS = ("admins", "builders")
DEFAULT_ACCESS = {"connections": "admins", "apps": "admins"}

# After a run has read text that tries to give the agent instructions (app/security/untrusted.py):
# "given" opens only web addresses the run was given; "any" lets the agent open what it likes.
URL_RULES = ("given", "any")


class InvalidPolicy(ValueError):
    """What is wrong with a policy, in words for the admin saving it."""


def access_of(policy: Any) -> dict[str, str]:
    given = policy.get("access") if isinstance(policy, dict) else None
    given = given if isinstance(given, dict) else {}
    return {a: given[a] if given.get(a) in ACCESS_LEVELS else DEFAULT_ACCESS[a] for a in ACCESS_AREAS}


def urls_of(policy: Any) -> str:
    given = policy.get("urlsAfterWarning") if isinstance(policy, dict) else None
    return given if given in URL_RULES else URL_RULES[0]


def checked_urls(given: Any) -> str:
    if given not in URL_RULES:
        raise InvalidPolicy("Choose which addresses a warned run may open: given, or any.")
    return str(given)


def may_manage(area: str, *, is_admin: bool, role: str, policy: Any) -> bool:
    return is_admin or (role == "builder" and access_of(policy)[area] == "builders")


def checked_access(given: Any) -> dict[str, str]:
    """The access part of a policy being saved: only what is sent, each value a known one."""
    if not isinstance(given, dict):
        raise InvalidPolicy("The access settings must be an object.")
    for area, level in given.items():
        if area not in ACCESS_AREAS:
            raise InvalidPolicy(f"“{area}” is not something access can be set for.")
        if level not in ACCESS_LEVELS:
            raise InvalidPolicy(f"Choose who may manage {area}: admins, or admins and builders.")
    return dict(given)
