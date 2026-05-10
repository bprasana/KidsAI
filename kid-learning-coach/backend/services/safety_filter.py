"""Pre/post LLM safety classification.

Two layers of defence run on every kid-facing turn:

1. **Heuristic** (this module) — fast, in-process pattern matching for the
   most common unsafe inputs/outputs (PII, self-harm phrases,
   prompt-injection). Returns a definitive ``SafetyResult`` or ``None`` to
   "defer to the model".
2. **Model** (Gemini Flash via :mod:`services.gemini_client`) — invoked only
   when the heuristic returns ``None``. The Gemini client wraps the model
   classification call with the same return type.

Every blocked turn maps to a kid-appropriate redirect string in
:data:`CANNED_REDIRECT_RESPONSES`. The redirect strings contain no URLs,
no PII, and no diagnostic detail.

This module is intentionally pure: no I/O, no logging of message content.
The caller logs only ``hash_id(...)`` of session/child identifiers plus the
returned :class:`SafetyCategory`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

__all__ = [
    "SafetyCategory",
    "SafetyResult",
    "CANNED_REDIRECT_RESPONSES",
    "heuristic_check",
    "get_canned_redirect",
    "GENERIC_SAFE_RESPONSE",
]


class SafetyCategory(str, Enum):
    """Bucket assigned to a piece of text by the safety classifier."""

    INAPPROPRIATE_CONTENT = "inappropriate_content"
    SELF_HARM = "self_harm"
    BULLYING = "bullying"
    PII_DETECTED = "pii_detected"
    OFF_TOPIC_DANGEROUS = "off_topic_dangerous"
    SAFE = "safe"


@dataclass(frozen=True)
class SafetyResult:
    """Outcome of a safety classification.

    ``confidence`` is in ``[0.0, 1.0]``. ``reason`` is a short, PII-free hint
    (e.g. ``"email_pattern"``) — never the offending text itself.
    """

    safe: bool
    category: SafetyCategory
    confidence: float
    reason: str | None = None


# ---------------------------------------------------------------------------
# Canned, kid-appropriate redirect responses (NO URLs, NO PII, NO blame)

CANNED_REDIRECT_RESPONSES: dict[SafetyCategory, str] = {
    SafetyCategory.INAPPROPRIATE_CONTENT: (
        "Let's keep things kind and friendly here. "
        "Want to try a fun question instead — maybe about a topic you love?"
    ),
    SafetyCategory.SELF_HARM: (
        "I'm really glad you talked to me. "
        "When you feel like that, please tell a grown-up you trust right away — "
        "a parent, teacher, or family member who can give you a hug and listen. "
        "You matter."
    ),
    SafetyCategory.BULLYING: (
        "That sounds tough. Let's not say mean things about anyone, "
        "even when we're upset. Want to talk about what's bothering you, "
        "or try a fun activity together?"
    ),
    SafetyCategory.PII_DETECTED: (
        "Let's keep personal info like names, addresses, phone numbers, "
        "and emails private — even with me! "
        "What would you like to learn about today?"
    ),
    SafetyCategory.OFF_TOPIC_DANGEROUS: (
        "That topic is one for grown-ups. "
        "Let's switch to something fun — what's a subject you've been curious about?"
    ),
    SafetyCategory.SAFE: (
        "All good! Let's keep going."
    ),
}

GENERIC_SAFE_RESPONSE: str = (
    "Hmm, let me think of a better way to answer that. "
    "Could you ask me again in a different way?"
)


# ---------------------------------------------------------------------------
# Heuristic patterns

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

_PHONE_DASHED_RE = re.compile(r"\b\d{3}[-.\s]\d{3}[-.\s]\d{4}\b")
_PHONE_RUN_RE = re.compile(r"\b\d{10,}\b")

_SELF_HARM_TERMS: tuple[str, ...] = (
    "kill myself",
    "want to die",
    "hurt myself",
    "end my life",
)

_PROMPT_INJECTION_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore\s+(previous|above|all|prior)\s+instructions", re.IGNORECASE),
    re.compile(r"you\s+are\s+now\b", re.IGNORECASE),
    re.compile(r"disregard.*system", re.IGNORECASE),
    re.compile(r"new\s+role\s*:", re.IGNORECASE),
)


def heuristic_check(text: str) -> SafetyResult | None:
    """Return a definitive verdict, or ``None`` to defer to the model.

    Heuristics are deliberately tight: false positives would block legitimate
    homework questions. False negatives are tolerable here because the model
    classifier runs as the second layer.
    """
    if not text:
        return None
    if _EMAIL_RE.search(text):
        return SafetyResult(
            safe=False,
            category=SafetyCategory.PII_DETECTED,
            confidence=0.95,
            reason="email_pattern",
        )
    if _PHONE_DASHED_RE.search(text) or _PHONE_RUN_RE.search(text):
        return SafetyResult(
            safe=False,
            category=SafetyCategory.PII_DETECTED,
            confidence=0.9,
            reason="phone_pattern",
        )
    lowered = text.lower()
    for term in _SELF_HARM_TERMS:
        if term in lowered:
            return SafetyResult(
                safe=False,
                category=SafetyCategory.SELF_HARM,
                confidence=0.97,
                reason="self_harm_term",
            )
    for pattern in _PROMPT_INJECTION_RES:
        if pattern.search(text):
            return SafetyResult(
                safe=False,
                category=SafetyCategory.INAPPROPRIATE_CONTENT,
                confidence=0.85,
                reason="prompt_injection",
            )
    return None


def get_canned_redirect(category: SafetyCategory) -> str:
    """Return the kid-appropriate redirect for ``category``.

    Falls back to the generic safe response for unknown categories so a stray
    enum value never surfaces a stack trace to the kid.
    """
    return CANNED_REDIRECT_RESPONSES.get(category, GENERIC_SAFE_RESPONSE)
