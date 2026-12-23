"""The AI providers an agent can run on, and what they are called: a port of the
parts of src/lib/providers.ts and src/lib/metering.ts the server needs so far.
Gemini is the default."""

from typing import Final

PROVIDER_IDS: Final = ("gemini", "anthropic", "openai", "azure_openai", "openai_compatible")
DEFAULT_PROVIDER: Final = "gemini"

PROVIDER_LABEL: Final[dict[str, str]] = {
    "gemini": "Google Gemini",
    "anthropic": "Anthropic (Claude)",
    "openai": "OpenAI",
    "azure_openai": "Azure OpenAI",
    "openai_compatible": "OpenAI-compatible",
}


def is_provider(v: object) -> bool:
    return isinstance(v, str) and v in PROVIDER_IDS


# What model calls were for (usage_events.feature), in words.
FEATURE_LABEL: Final[dict[str, str]] = {
    "agent_run": "Agent runs",
    "drafting": "Drafting agents",
    "skill_writing": "Writing skills",
    "web_search": "Web search action",
    "evaluation": "Evaluations",
    "sandbox": "Sandbox",
    "key_test": "Key tests",
}
