"""The agent spec's defaults: a port of emptySpec (src/lib/types.ts). Same keys, same
order, same values, so a spec completed here reads the same as one completed there."""

from typing import Any


def empty_spec() -> dict[str, Any]:
    return {
        "name": "",
        "archetype": "analyst",
        "purpose": "",
        "brief": "",
        "domain": "",
        "sources": [],
        "steps": [],
        "tools": [],
        "skills": [],
        "inputs": [],
        "output": {"format": "Markdown summary", "instructions": ""},
        "trigger": {"type": "manual"},
        "guardrails": {
            "maxSteps": 12,
            "requireCitations": True,
            "escalateOnAmbiguity": True,
            "stayInScope": True,
            "extra": "",
            "dlpEnabled": False,
            "redactCreditCards": True,
            "redactEmails": True,
            "redactCredentials": True,
            "redactPhoneNumbers": True,
            "rateLimitRpm": 60,
        },
        "swarm": {
            "enabled": False,
            "strategy": "router",
            "supervisorRole": "Triage & Delegate",
            "workers": [],
        },
    }
