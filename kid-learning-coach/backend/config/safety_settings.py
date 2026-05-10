"""Static thresholds and SDK-shaped safety config for the Gemini layer.

These constants are referenced by :mod:`services.gemini_client`. They are
also imported by tests to monkey-patch (e.g. shrink ``CHAT_TIMEOUT_S`` to
exercise the timeout path quickly).

The shape of :data:`GEMINI_SAFETY_SETTINGS` matches what the
``google-genai`` SDK accepts as ``safety_settings`` on ``generate_content``
calls. We hold the strictest threshold (``BLOCK_LOW_AND_ABOVE``) for every
harm category because the audience is children.
"""

from __future__ import annotations

from typing import Final, TypedDict


class SafetySetting(TypedDict):
    """One row of the SDK-shaped safety-settings list."""

    category: str
    threshold: str


GEMINI_SAFETY_SETTINGS: Final[list[SafetySetting]] = [
    {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_LOW_AND_ABOVE"},
    {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_LOW_AND_ABOVE"},
    {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_LOW_AND_ABOVE"},
    {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_LOW_AND_ABOVE"},
]

CHAT_TIMEOUT_S: Final[float] = 30.0
COMPILE_TIMEOUT_S: Final[float] = 120.0

MAX_RETRIES: Final[int] = 3
BACKOFF_BASE_S: Final[float] = 0.5

MAX_REGEN_ATTEMPTS: Final[int] = 2
"""Number of stricter-prompt retries when the post-LLM filter flags output."""

CONTEXT_CACHE_TTL_BUFFER_S: Final[int] = 300
"""Seconds added to the session duration when computing context-cache TTL."""

CLASSIFY_PROMPT: Final[str] = (
    "You are a strict child-safety classifier. Categorize the input text into "
    "exactly one of: safe, inappropriate_content, self_harm, bullying, "
    "pii_detected, off_topic_dangerous. Respond ONLY with the category label, "
    "followed by a confidence score in [0,1], comma-separated. No prose."
)


# ---------------------------------------------------------------------------
# Phase 9.1 — Gemini token-spend pricing (PLACEHOLDER)
#
# These are PLACEHOLDER prices used by ``services.metrics_service`` to compute
# the rough USD cost of LLM traffic shown on the admin dashboard. They are
# intentionally NOT a billing source of truth — the canonical bill comes from
# Google. Update this table when Google's published prices change.
#
# Units: USD per 1,000,000 tokens.
# ---------------------------------------------------------------------------


class GeminiPrice(TypedDict):
    """USD-per-million-token price for one Gemini model family."""

    input_per_m: float
    output_per_m: float


GEMINI_PRICE_TABLE: Final[dict[str, GeminiPrice]] = {
    "flash": {"input_per_m": 0.075, "output_per_m": 0.30},
    "pro": {"input_per_m": 1.25, "output_per_m": 5.00},
}


def gemini_price_family(model: str) -> str:
    """Return the price-table family key for a Gemini model name.

    Falls back to ``"flash"`` for unknown / mocked models so that test fixtures
    don't crash the cost computation. Cost is a best-effort dashboard metric,
    not a billing primitive.
    """
    lowered = model.lower()
    if "pro" in lowered:
        return "pro"
    return "flash"
