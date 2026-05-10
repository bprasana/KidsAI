"""Phase 9.1 — Task C: parent live-mirror WebSocket end-to-end.

Verifies the documented wire contract that the dashboard depends on:

    {
      "type":      "user_turn" | "assistant_turn" | "token"
                 | "time_warning" | "session_extended" | "session_end",
      "text":      str,
      "timestamp": ISO-8601 string,
      "turn_id":   str | null,
      "metadata":  dict | null,    # optional per kind
    }

The parent connects with a ``bearer.<jwt>`` subprotocol; we publish frames
to the in-process :class:`LiveSessionBus` (the orchestrator's only public
output channel for the parent mirror) and assert the parent WS receives
them in the documented shape.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from services.live_session_bus import LiveFrame, get_live_bus


def _h_subprotocol(jwt: str) -> list[str]:
    return [f"bearer.{jwt}"]


def test_parent_mirror_emits_user_turn_then_assistant_turn(
    client: TestClient,
    primed_child_session: dict[str, Any],
) -> None:
    """A user turn followed by an assistant turn lands as the documented wire shape."""
    cs_id = primed_child_session["child_session_id"]
    parent_jwt = primed_child_session["parent_jwt"]
    bus = get_live_bus()

    with client.websocket_connect(
        f"/api/dashboard/live/{cs_id}",
        subprotocols=_h_subprotocol(parent_jwt),
    ) as ws:
        bus.publish(
            cs_id,
            LiveFrame(
                role="user",
                content="hi buddy",
                timestamp=datetime.now(UTC),
                kind="user_turn",
                turn_id="t1",
            ),
        )
        bus.publish(
            cs_id,
            LiveFrame(
                role="assistant",
                content="hey friend!",
                timestamp=datetime.now(UTC),
                kind="assistant_turn",
                turn_id="t1",
            ),
        )

        first = json.loads(ws.receive_text())
        second = json.loads(ws.receive_text())

    assert first["type"] == "user_turn"
    assert first["text"] == "hi buddy"
    assert first["turn_id"] == "t1"
    assert "timestamp" in first
    assert second["type"] == "assistant_turn"
    assert second["text"] == "hey friend!"


def test_parent_mirror_forwards_token_frames_with_turn_id(
    client: TestClient,
    primed_child_session: dict[str, Any],
) -> None:
    """Streaming tokens propagate to parent with the same turn_id."""
    cs_id = primed_child_session["child_session_id"]
    parent_jwt = primed_child_session["parent_jwt"]
    bus = get_live_bus()
    turn_id = uuid.uuid4().hex

    with client.websocket_connect(
        f"/api/dashboard/live/{cs_id}",
        subprotocols=_h_subprotocol(parent_jwt),
    ) as ws:
        for chunk in ["Hey", " there", " kid!"]:
            bus.publish(
                cs_id,
                LiveFrame(
                    role="assistant",
                    content=chunk,
                    timestamp=datetime.now(UTC),
                    kind="token",
                    turn_id=turn_id,
                ),
            )

        frames = [json.loads(ws.receive_text()) for _ in range(3)]

    assert all(f["type"] == "token" for f in frames)
    assert all(f["turn_id"] == turn_id for f in frames)
    assert "".join(f["text"] for f in frames) == "Hey there kid!"


def test_parent_mirror_handles_session_extended_metadata(
    client: TestClient,
    primed_child_session: dict[str, Any],
) -> None:
    """``session_extended`` frames carry minutes_added + ends_at + extended_count."""
    cs_id = primed_child_session["child_session_id"]
    parent_jwt = primed_child_session["parent_jwt"]
    bus = get_live_bus()

    with client.websocket_connect(
        f"/api/dashboard/live/{cs_id}",
        subprotocols=_h_subprotocol(parent_jwt),
    ) as ws:
        bus.publish(
            cs_id,
            LiveFrame(
                role="system",
                content="",
                timestamp=datetime.now(UTC),
                kind="session_extended",
                metadata={
                    "minutes_added": 15,
                    "ends_at": "2026-05-09T12:00:00+00:00",
                    "extended_count": 1,
                },
            ),
        )
        frame = json.loads(ws.receive_text())

    assert frame["type"] == "session_extended"
    assert frame["metadata"]["minutes_added"] == 15
    assert frame["metadata"]["extended_count"] == 1


def test_parent_mirror_session_end_sentinel(
    client: TestClient,
    primed_child_session: dict[str, Any],
) -> None:
    """The bus's ``__ended__`` sentinel surfaces as ``{type: "session_end"}``."""
    cs_id = primed_child_session["child_session_id"]
    parent_jwt = primed_child_session["parent_jwt"]
    bus = get_live_bus()

    with client.websocket_connect(
        f"/api/dashboard/live/{cs_id}",
        subprotocols=_h_subprotocol(parent_jwt),
    ) as ws:
        bus.end(cs_id)
        frame = json.loads(ws.receive_text())

    assert frame == {"type": "session_end"}


def test_parent_mirror_without_jwt_closes(
    client: TestClient,
    primed_child_session: dict[str, Any],
) -> None:
    cs_id = primed_child_session["child_session_id"]
    with pytest.raises(Exception):
        with client.websocket_connect(
            f"/api/dashboard/live/{cs_id}",
        ) as ws:
            ws.receive_text()
