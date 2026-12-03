"""What model calls cost: a port of src/lib/pricing.ts (the rate table and how a
model id is priced).

Rates are US dollars per million tokens at each provider's list price: an estimate
for the dashboard; the provider's invoice is the record. Writing to the prompt
cache costs about 1.25x the input rate and reading from it about 0.1x."""

from dataclasses import dataclass
from typing import Final


@dataclass(frozen=True)
class Rate:
    input: float
    output: float


# Per million tokens. A model id is priced by the longest entry it starts with
# ("claude-opus-5-5" as "claude-opus-5").
RATES: Final[dict[str, Rate]] = {
    "claude-fable-5": Rate(10, 50),
    "claude-mythos-5": Rate(10, 50),
    "claude-opus-5": Rate(5, 25),
    "claude-opus-4-8": Rate(5, 25),
    "claude-opus-4-7": Rate(5, 25),
    "claude-opus-4-6": Rate(5, 25),
    "claude-sonnet-5": Rate(2, 10),
    "claude-sonnet-4-6": Rate(3, 15),
    "claude-haiku-4-5": Rate(1, 5),
    # Google Gemini (standard tier, prompts under 200k tokens).
    "gemini-2.5-pro": Rate(1.25, 10),
    "gemini-2.5-flash": Rate(0.3, 2.5),
    "gemini-2.5-flash-lite": Rate(0.1, 0.4),
    "gemini-2.0-flash": Rate(0.1, 0.4),
    "gemini-1.5-pro": Rate(1.25, 5),
    "gemini-1.5-flash": Rate(0.075, 0.3),
    # OpenAI list prices. Azure deployments carry their own names, so they are
    # priced only when the name starts with the model's.
    "gpt-4.1": Rate(2, 8),
    "gpt-4.1-mini": Rate(0.4, 1.6),
    "gpt-4.1-nano": Rate(0.1, 0.4),
    "gpt-4o": Rate(2.5, 10),
    "gpt-4o-mini": Rate(0.15, 0.6),
    "o3": Rate(2, 8),
    "o4-mini": Rate(1.1, 4.4),
}

# Used when the configured model is not in the table, so spend is never silently zero.
FALLBACK_MODEL: Final = "claude-sonnet-4-6"
CACHE_WRITE_MULTIPLIER: Final = 1.25
CACHE_READ_MULTIPLIER: Final = 0.1


def rate_for(model: str) -> tuple[Rate, bool]:
    """The rate for a model id, and whether it is in the table (or a family of one)."""
    if model in RATES:
        return RATES[model], True
    family = sorted((k for k in RATES if model.startswith(f"{k}-")), key=len, reverse=True)
    if family:
        return RATES[family[0]], True
    # An unlisted Gemini model is priced like Flash rather than like Claude.
    return RATES["gemini-2.5-flash" if model.startswith("gemini") else FALLBACK_MODEL], False


def cost_of(model: str, input_tokens: int, output_tokens: int, cache_read: int = 0, cache_write: int = 0) -> float:
    """What a call cost in US dollars, as costOf in src/lib/pricing.ts: cached input
    written at 1.25x the input rate, read at 0.1x."""
    rate, _known = rate_for(model)
    per = 1_000_000
    return (
        input_tokens * (rate.input / per)
        + output_tokens * (rate.output / per)
        + cache_write * (rate.input / per) * CACHE_WRITE_MULTIPLIER
        + cache_read * (rate.input / per) * CACHE_READ_MULTIPLIER
    )
