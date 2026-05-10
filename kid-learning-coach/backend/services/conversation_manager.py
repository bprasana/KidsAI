"""Conversation window for an active child chat session.

The orchestrator records every kid + buddy turn here. The deque is bounded so
the oldest turn is dropped automatically once the window grows beyond
``max_turns`` (15 by default — keeps the Gemini context window small).

Logging policy: this module never logs ``content`` or ``transcript`` —
that's enforced by :mod:`utils.logger`'s redaction filter as defence in
depth, but callers MUST also avoid passing turn content into ``extra``.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from services.gemini_client import ChatMessage

Role = Literal["user", "assistant", "system"]


@dataclass(frozen=True)
class Turn:
    """One conversation turn (kid or buddy) plus optional image reference."""

    role: Role
    content: str
    timestamp: datetime
    image_id: str | None = None


class ConversationManager:
    """Bounded conversation window. Drops the oldest turn beyond ``max_turns``."""

    def __init__(self, max_turns: int = 15) -> None:
        if max_turns < 1:
            raise ValueError("max_turns must be >= 1")
        self._max_turns = max_turns
        self._turns: deque[Turn] = deque(maxlen=max_turns)

    @property
    def max_turns(self) -> int:
        return self._max_turns

    def append(self, turn: Turn) -> None:
        """Append ``turn``; oldest turn is auto-dropped if the cap is exceeded."""
        self._turns.append(turn)

    def turn_count(self) -> int:
        return len(self._turns)

    def to_chat_messages(self) -> list[ChatMessage]:
        """Return only kid + buddy turns shaped for ``GeminiClient.chat_stream``."""
        out: list[ChatMessage] = []
        for turn in self._turns:
            if turn.role == "user":
                out.append(ChatMessage(role="user", content=turn.content))
            elif turn.role == "assistant":
                out.append(ChatMessage(role="assistant", content=turn.content))
        return out

    def transcript_text(self) -> str:
        """Render the window as a plain-text transcript for the wiki compiler."""
        speakers: dict[str, str] = {"user": "kid", "assistant": "buddy", "system": "sys"}
        lines: list[str] = []
        for turn in self._turns:
            ts = turn.timestamp.strftime("%H:%M:%S")
            speaker = speakers.get(turn.role, turn.role)
            suffix = f" [image:{turn.image_id}]" if turn.image_id else ""
            lines.append(f"[{ts}] {speaker}{suffix}: {turn.content}")
        return "\n".join(lines)

    def turns(self) -> list[Turn]:
        """Snapshot of current turns (oldest first)."""
        return list(self._turns)
