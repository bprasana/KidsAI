"""Unit tests for ``models.wiki_models`` (DA-7)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from models.wiki_models import (
    LearningStateUpdate,
    ParentAlert,
    ProfileUpdates,
    StruggleUpdate,
    WikiCompileResult,
    wiki_compile_response_schema,
)


def test_wiki_compile_result_validates_full_sample_dict() -> None:
    payload = {
        "profile_updates": {
            "nickname": "Sparky",
            "grade_band": "3-5",
            "preferred_examples": ["space", "soccer"],
        },
        "learning_state_updates": [
            {
                "topic": "fractions",
                "mastery": "developing",
                "evidence": "Got 3 of 4 right when we tried halves and quarters.",
            }
        ],
        "new_strengths": ["asks great clarifying questions"],
        "new_interests": ["volcanoes"],
        "struggle_updates": [
            {"topic": "long division", "detail": "regrouping mid-problem"},
        ],
        "session_summary": "Talked about fractions and volcanoes.",
        "parent_alerts": [
            {
                "type": "topic_curiosity",
                "message": "Loved talking volcanoes — could come up at school.",
                "urgency": "low",
            }
        ],
        "curiosity_questions": ["Why is lava red?"],
    }
    result = WikiCompileResult.model_validate(payload)
    assert result.profile_updates is not None
    assert result.profile_updates.nickname == "Sparky"
    assert len(result.learning_state_updates) == 1
    assert result.learning_state_updates[0].mastery == "developing"
    assert result.parent_alerts[0].urgency == "low"
    assert result.session_summary.startswith("Talked")


def test_wiki_compile_result_defaults_all_collections_empty() -> None:
    result = WikiCompileResult.model_validate({})
    assert result.profile_updates is None
    assert result.learning_state_updates == []
    assert result.new_strengths == []
    assert result.new_interests == []
    assert result.struggle_updates == []
    assert result.parent_alerts == []
    assert result.curiosity_questions == []
    assert result.session_summary == ""


def test_mastery_value_outside_literal_set_rejected() -> None:
    with pytest.raises(ValidationError):
        LearningStateUpdate.model_validate(
            {"topic": "x", "mastery": "wizard", "evidence": "y"}
        )


def test_urgency_value_outside_literal_set_rejected() -> None:
    with pytest.raises(ValidationError):
        ParentAlert.model_validate(
            {"type": "x", "message": "y", "urgency": "panic"}
        )


def test_evidence_max_length_enforced() -> None:
    too_long = "x" * 250
    with pytest.raises(ValidationError):
        LearningStateUpdate.model_validate(
            {"topic": "topic", "mastery": "learning", "evidence": too_long}
        )


def test_struggle_update_round_trips() -> None:
    s = StruggleUpdate(topic="phonics", detail="confused 'th' and 'sh'")
    assert s.topic == "phonics"
    assert s.detail.startswith("confused")


def test_profile_updates_all_optional() -> None:
    p = ProfileUpdates()
    assert p.nickname is None
    assert p.preferred_examples is None


def test_response_schema_returns_dict_with_required_and_properties() -> None:
    schema = wiki_compile_response_schema()
    assert isinstance(schema, dict)
    assert schema["type"] == "object"
    assert "properties" in schema
    assert "required" in schema
    for key in (
        "learning_state_updates",
        "new_strengths",
        "new_interests",
        "struggle_updates",
        "session_summary",
        "parent_alerts",
        "curiosity_questions",
    ):
        assert key in schema["properties"]
        assert key in schema["required"]


def test_response_schema_constrains_mastery_and_urgency_enums() -> None:
    schema = wiki_compile_response_schema()
    learning_item = schema["properties"]["learning_state_updates"]["items"]
    assert learning_item["properties"]["mastery"]["enum"] == [
        "new",
        "learning",
        "developing",
        "strong",
        "mastered",
    ]
    alert_item = schema["properties"]["parent_alerts"]["items"]
    assert alert_item["properties"]["urgency"]["enum"] == ["low", "medium", "high"]


def test_response_schema_has_no_dollar_defs_keys() -> None:
    """Gemini SDK rejects $defs/additionalProperties; we hand-build to avoid them."""
    import json

    schema = wiki_compile_response_schema()
    serialised = json.dumps(schema)
    assert "$defs" not in serialised
    assert "additionalProperties" not in serialised
