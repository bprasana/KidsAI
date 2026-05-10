"""Pydantic models for the wiki compile pipeline (DA-7).

The compile pipeline calls Gemini Pro with a JSON Schema ``response_schema``
that mirrors :class:`WikiCompileResult`. We hand-build the schema in
:func:`wiki_compile_response_schema` because Gemini's ``response_schema``
argument does not accept the ``$defs`` / ``additionalProperties`` / ``title``
keys that ``BaseModel.model_json_schema()`` emits in some SDK versions. The
hand-built schema is intentionally minimal: ``type``, ``properties``,
``required``, and ``enum`` for the closed-set Literals.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

Mastery = Literal["new", "learning", "developing", "strong", "mastered"]
Urgency = Literal["low", "medium", "high"]

_MASTERY_VALUES: list[str] = ["new", "learning", "developing", "strong", "mastered"]
_URGENCY_VALUES: list[str] = ["low", "medium", "high"]


class LearningStateUpdate(BaseModel):
    """One topic's mastery update plus a short evidence snippet."""

    topic: str
    mastery: Mastery
    evidence: str = Field(..., max_length=200)


class StruggleUpdate(BaseModel):
    """A topic the kid struggled with this session, factually framed."""

    topic: str
    detail: str


class ParentAlert(BaseModel):
    """Parent-facing alert. Use sparingly — see ``wiki_rules.md`` rules."""

    type: str
    message: str
    urgency: Urgency


class ProfileUpdates(BaseModel):
    """Optional inferred edits to ``profile.md``. All fields optional."""

    nickname: str | None = None
    grade_band: str | None = None
    reading_level_hint: str | None = None
    preferred_examples: list[str] | None = None


class WikiCompileResult(BaseModel):
    """Full structured output of a single compile call."""

    profile_updates: ProfileUpdates | None = None
    learning_state_updates: list[LearningStateUpdate] = Field(default_factory=list)
    new_strengths: list[str] = Field(default_factory=list)
    new_interests: list[str] = Field(default_factory=list)
    struggle_updates: list[StruggleUpdate] = Field(default_factory=list)
    session_summary: str = ""
    parent_alerts: list[ParentAlert] = Field(default_factory=list)
    curiosity_questions: list[str] = Field(default_factory=list)


class WikiPage(BaseModel):
    """Lightweight in-memory representation of a wiki page (used by tests)."""

    child_id: str
    page_name: str
    content: str
    updated_at: datetime


def wiki_compile_response_schema() -> dict[str, Any]:
    """Hand-built JSON Schema mirroring :class:`WikiCompileResult`.

    Kept minimal so the Gemini SDK's ``response_schema`` argument accepts it
    across versions. We avoid ``$defs``, ``additionalProperties``, and
    ``title`` keys that Pydantic's auto-schema emits.
    """
    return {
        "type": "object",
        "properties": {
            "profile_updates": {
                "type": "object",
                "properties": {
                    "nickname": {"type": "string"},
                    "grade_band": {"type": "string"},
                    "reading_level_hint": {"type": "string"},
                    "preferred_examples": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
            },
            "learning_state_updates": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "topic": {"type": "string"},
                        "mastery": {"type": "string", "enum": _MASTERY_VALUES},
                        "evidence": {"type": "string"},
                    },
                    "required": ["topic", "mastery", "evidence"],
                },
            },
            "new_strengths": {"type": "array", "items": {"type": "string"}},
            "new_interests": {"type": "array", "items": {"type": "string"}},
            "struggle_updates": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "topic": {"type": "string"},
                        "detail": {"type": "string"},
                    },
                    "required": ["topic", "detail"],
                },
            },
            "session_summary": {"type": "string"},
            "parent_alerts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "type": {"type": "string"},
                        "message": {"type": "string"},
                        "urgency": {"type": "string", "enum": _URGENCY_VALUES},
                    },
                    "required": ["type", "message", "urgency"],
                },
            },
            "curiosity_questions": {"type": "array", "items": {"type": "string"}},
        },
        "required": [
            "learning_state_updates",
            "new_strengths",
            "new_interests",
            "struggle_updates",
            "session_summary",
            "parent_alerts",
            "curiosity_questions",
        ],
    }


__all__ = [
    "LearningStateUpdate",
    "Mastery",
    "ParentAlert",
    "ProfileUpdates",
    "StruggleUpdate",
    "Urgency",
    "WikiCompileResult",
    "WikiPage",
    "wiki_compile_response_schema",
]
