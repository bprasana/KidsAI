"""In-process pub/sub for live parent dashboard mirroring.

The orchestrator pushes one frame per chat turn into the buffer for a child
session. Parent WebSocket connections subscribe and receive frames in real
time. Buffer is bounded (last 100 frames) so a parent who joins mid-session
sees recent history.

This is intentionally NOT durable. For multi-process deployments, swap with
Redis pub/sub. The interface stays the same.

NEVER persist message content here. The buffer is in-memory only and is
purged on session end.

Frame kinds
-----------
``LiveFrame.kind`` carries the wire shape the parent dashboard expects:

- ``user_turn``       — completed kid turn (full text)
- ``assistant_turn``  — completed buddy turn (full text)
- ``token``           — incremental assistant token chunk while streaming
- ``time_warning``    — kid is approaching session end (one-shot)
- ``session_extended``— kid extended the session (one frame per extension)
- ``system``          — internal markers (e.g. ``__ended__``); the WS layer
                       interprets these and converts to ``session_end``.

``role`` is kept for backwards compat with code paths that still write the
plain ``user/assistant/system`` shape; it's derived from ``kind`` when
unset. The parent WS handler reads ``kind`` first.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from utils.logger import get_logger

log = get_logger(__name__)

_MAX_HISTORY = 100

FrameKind = Literal[
    "user_turn",
    "assistant_turn",
    "token",
    "time_warning",
    "session_extended",
    "system",
]


@dataclass
class LiveFrame:
    """One frame on the live mirror bus.

    The legacy two-field shape (``role`` + ``content``) is preserved for
    callers that still emit ``role="user"|"assistant"|"system"``; new code
    SHOULD set ``kind`` explicitly. ``turn_id`` is a stable per-turn
    identifier that lets the parent UI group ``token`` frames under the
    eventual ``assistant_turn`` frame.
    """

    role: Literal["user", "assistant", "system"]
    content: str
    timestamp: datetime
    kind: FrameKind | None = None
    turn_id: str | None = None
    metadata: dict[str, Any] | None = None

    def resolved_kind(self) -> FrameKind:
        """Return ``kind`` if set, else infer from ``role`` for legacy frames."""
        if self.kind is not None:
            return self.kind
        if self.role == "user":
            return "user_turn"
        if self.role == "assistant":
            return "assistant_turn"
        return "system"

    def to_wire_dict(self) -> dict[str, Any]:
        """Render as the JSON shape the parent dashboard WS expects.

        Output contract (frozen — frontend depends on it):

            {
              "type":      "user_turn" | "assistant_turn" | "token"
                         | "time_warning" | "session_extended" | "session_end",
              "text":      str,
              "timestamp": ISO-8601 string,
              "turn_id":   str | null,
              "metadata":  dict | null,
            }
        """
        kind = self.resolved_kind()
        out: dict[str, Any] = {
            "type": kind,
            "text": self.content,
            "timestamp": self.timestamp.isoformat(),
            "turn_id": self.turn_id,
        }
        if self.metadata is not None:
            out["metadata"] = self.metadata
        return out


@dataclass
class _SessionChannel:
    history: deque[LiveFrame] = field(default_factory=lambda: deque(maxlen=_MAX_HISTORY))
    subscribers: list[asyncio.Queue[LiveFrame]] = field(default_factory=list)
    ended: bool = False


class LiveSessionBus:
    """Per-session ring buffer + fan-out to N parent subscribers."""

    def __init__(self) -> None:
        self._channels: dict[str, _SessionChannel] = {}

    def publish(self, child_session_id: str, frame: LiveFrame) -> None:
        chan = self._channels.setdefault(child_session_id, _SessionChannel())
        if chan.ended:
            return
        chan.history.append(frame)
        for q in list(chan.subscribers):
            try:
                q.put_nowait(frame)
            except asyncio.QueueFull:
                log.warning("live_subscriber_full", extra={"session_hash": child_session_id[:12]})

    async def subscribe(
        self, child_session_id: str
    ) -> AsyncIterator[LiveFrame]:
        chan = self._channels.setdefault(child_session_id, _SessionChannel())
        q: asyncio.Queue[LiveFrame] = asyncio.Queue(maxsize=200)
        for f in chan.history:
            await q.put(f)
        chan.subscribers.append(q)
        # Phase 9 follow-up — if a subscriber joins AFTER ``end()`` was
        # already called, the existing publish/end fan-out has nobody to
        # notify and the new subscriber would silently see an empty stream
        # (no ``__ended__`` sentinel → the parent WS handler can never
        # emit ``{type: session_end}``). Synthesize the sentinel locally so
        # late joiners always observe the end-of-stream marker exactly once.
        emitted_end = False
        try:
            while True:
                if chan.ended and q.empty():
                    if not emitted_end:
                        yield LiveFrame(
                            role="system",
                            content="__ended__",
                            timestamp=datetime.now(UTC),
                            kind="system",
                        )
                        emitted_end = True
                    return
                frame = await q.get()
                if frame.role == "system" and frame.content == "__ended__":
                    emitted_end = True
                yield frame
        finally:
            if q in chan.subscribers:
                chan.subscribers.remove(q)

    def end(self, child_session_id: str) -> None:
        # Phase 9 follow-up — always materialise the channel before flipping
        # ``ended``. Otherwise a subscriber that joins AFTER ``end()`` for a
        # never-published-to session would get a brand-new channel with
        # ``ended=False`` and block forever on ``q.get()``.
        chan = self._channels.setdefault(child_session_id, _SessionChannel())
        chan.ended = True
        for q in chan.subscribers:
            try:
                q.put_nowait(
                    LiveFrame(
                        role="system",
                        content="__ended__",
                        timestamp=datetime.now(UTC),
                        kind="system",
                    )
                )
            except asyncio.QueueFull:
                pass

    def purge(self, child_session_id: str) -> None:
        chan = self._channels.pop(child_session_id, None)
        if chan is not None:
            chan.history.clear()
            chan.subscribers.clear()

    def list_active(self) -> list[str]:
        """Return child_session_ids that have at least one open subscriber.

        Used by ``/api/dashboard/live/sessions`` to mark a DB-authoritative
        row with ``has_open_ws=True`` when the kid actually has a live
        WebSocket open. NEVER used as the source of truth for whether the
        session is active — that's the DB's job (Task B in Phase 9.1).
        """
        return [
            sid
            for sid, chan in self._channels.items()
            if not chan.ended and chan.subscribers
        ]


_bus: LiveSessionBus | None = None


def get_live_bus() -> LiveSessionBus:
    global _bus
    if _bus is None:
        _bus = LiveSessionBus()
    return _bus
