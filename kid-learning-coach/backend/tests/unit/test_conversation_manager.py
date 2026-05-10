"""Unit tests for :mod:`services.conversation_manager` (DA-5)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from services.conversation_manager import ConversationManager, Turn
from services.gemini_client import ChatMessage


def _ts() -> datetime:
    return datetime.now(UTC)


def test_max_turns_must_be_positive() -> None:
    with pytest.raises(ValueError):
        ConversationManager(max_turns=0)


def test_append_increments_turn_count() -> None:
    cm = ConversationManager(max_turns=15)
    assert cm.turn_count() == 0
    cm.append(Turn(role="user", content="hi", timestamp=_ts()))
    assert cm.turn_count() == 1
    cm.append(Turn(role="assistant", content="hey", timestamp=_ts()))
    assert cm.turn_count() == 2


def test_caps_at_max_turns_and_drops_oldest() -> None:
    cm = ConversationManager(max_turns=15)
    for i in range(20):
        cm.append(Turn(role="user", content=f"msg {i}", timestamp=_ts()))
    assert cm.turn_count() == 15
    snapshot = cm.turns()
    contents = [turn.content for turn in snapshot]
    assert contents[0] == "msg 5"
    assert contents[-1] == "msg 19"


def test_to_chat_messages_excludes_system_turns() -> None:
    cm = ConversationManager(max_turns=10)
    cm.append(Turn(role="system", content="(internal)", timestamp=_ts()))
    cm.append(Turn(role="user", content="hi", timestamp=_ts()))
    cm.append(Turn(role="assistant", content="hey", timestamp=_ts()))
    out = cm.to_chat_messages()
    assert len(out) == 2
    assert isinstance(out[0], ChatMessage)
    assert out[0].role == "user" and out[0].content == "hi"
    assert out[1].role == "assistant" and out[1].content == "hey"


def test_transcript_text_formats_each_turn() -> None:
    cm = ConversationManager(max_turns=10)
    ts = datetime(2026, 5, 8, 12, 30, 0, tzinfo=UTC)
    cm.append(Turn(role="user", content="hello", timestamp=ts))
    cm.append(Turn(role="assistant", content="hi friend!", timestamp=ts))
    text = cm.transcript_text()
    assert "kid: hello" in text
    assert "buddy: hi friend!" in text
    assert "12:30:00" in text


def test_transcript_text_includes_image_id() -> None:
    cm = ConversationManager(max_turns=10)
    ts = datetime(2026, 5, 8, 12, 30, 0, tzinfo=UTC)
    cm.append(
        Turn(role="user", content="check this", timestamp=ts, image_id="abc123")
    )
    text = cm.transcript_text()
    assert "image:abc123" in text


def test_to_chat_messages_after_dropping_oldest() -> None:
    cm = ConversationManager(max_turns=3)
    cm.append(Turn(role="user", content="oldest", timestamp=_ts()))
    cm.append(Turn(role="assistant", content="ans", timestamp=_ts()))
    cm.append(Turn(role="user", content="middle", timestamp=_ts()))
    cm.append(Turn(role="assistant", content="latest", timestamp=_ts()))
    out = cm.to_chat_messages()
    assert [(m.role, m.content) for m in out] == [
        ("assistant", "ans"),
        ("user", "middle"),
        ("assistant", "latest"),
    ]


def test_transcript_empty_when_no_turns() -> None:
    cm = ConversationManager(max_turns=10)
    assert cm.transcript_text() == ""
