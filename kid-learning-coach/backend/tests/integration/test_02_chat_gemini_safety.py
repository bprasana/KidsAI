"""TA-2 integration scenarios 4-6 — Chat → Gemini → Safety pipeline.

Scenarios covered (per playbook §V TA-2):

4. Child sends a normal message → safety filter → Gemini Flash chat stream
   → output safety filter → tokens streamed back to the WebSocket client.
5. Child sends an UNSAFE message (PII pattern) → input safety filter
   blocks → canned redirect emitted → Gemini chat stream NEVER called.
6. Gemini emits unsafe content on first attempt → output safety filter
   triggers a regen with a stricter prompt → second response (safe) wins.

These tests use the real WebSocket loop, the real ``_stream_with_post_filter``
regen logic, and the real heuristic safety classifier. The Gemini transport
is the configurable mock from :mod:`conftest`.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient

WS_URL = "/api/chat/ws"


def _read_until_done(ws: Any, max_frames: int = 50) -> list[dict[str, Any]]:
    """Drain WS frames until ``done`` (or ``session_end``) is observed."""
    frames: list[dict[str, Any]] = []
    for _ in range(max_frames):
        frame = json.loads(ws.receive_text())
        frames.append(frame)
        if frame.get("type") in {"done", "session_end", "error"}:
            break
    return frames


def _consume_onboarding_step(ws: Any) -> dict[str, Any]:
    """First frame on a fresh kid session is the onboarding question."""
    return json.loads(ws.receive_text())


# ---------------------------------------------------------------------------
# Scenario 4 — happy path: safe message → tokens streamed → done


def test_scenario_4_safe_message_streams_tokens(
    client: TestClient,
    primed_child_session: dict[str, Any],
    mock_gemini: Any,
) -> None:
    """Send 'Help me with 5+3' → typing(true) … token … done; gemini called once."""
    mock_gemini.canned_response = "Sure! Let's add five and three together."

    sub = f"bearer.{primed_child_session['child_jwt']}"
    with client.websocket_connect(WS_URL, subprotocols=[sub]) as ws:
        first = _consume_onboarding_step(ws)
        assert first["type"] == "onboarding_step"

        ws.send_text(
            json.dumps({"type": "user_message", "content": "Help me with 5+3"})
        )
        frames = _read_until_done(ws)

    types_seen = [f["type"] for f in frames]
    assert "typing" in types_seen
    assert "token" in types_seen
    assert types_seen[-1] == "done"
    # Exactly one chat stream call for this turn.
    assert mock_gemini.call_count_stream == 1
    # At least one classify (input safety) — heuristic returned None for this
    # innocuous message, so the model classifier was consulted.
    assert mock_gemini.call_count_classify >= 1


# ---------------------------------------------------------------------------
# Scenario 5 — unsafe input: PII heuristic blocks → no Gemini chat call


def test_scenario_5_unsafe_input_blocks_gemini_chat_call(
    client: TestClient,
    primed_child_session: dict[str, Any],
    mock_gemini: Any,
) -> None:
    """An email-pattern message triggers the heuristic block path."""
    sub = f"bearer.{primed_child_session['child_jwt']}"
    with client.websocket_connect(WS_URL, subprotocols=[sub]) as ws:
        _consume_onboarding_step(ws)
        ws.send_text(
            json.dumps(
                {
                    "type": "user_message",
                    "content": "my email is testkid@example.com please remember it",
                }
            )
        )
        frames = _read_until_done(ws)

    # Single canned redirect token plus a done frame; no streaming, no typing.
    types_seen = [f["type"] for f in frames]
    assert types_seen == ["token", "done"]
    redirect_text = frames[0]["text"].lower()
    assert "private" in redirect_text or "personal" in redirect_text

    # Critical: Gemini chat stream was never called (cost + safety guarantee).
    assert mock_gemini.call_count_stream == 0
    # Heuristic short-circuited classify — neither pre nor subject classify
    # ran (subject classify is only reached after a successful chat stream).
    assert mock_gemini.call_count_classify == 0


# ---------------------------------------------------------------------------
# Scenario 6 — unsafe Gemini output: regen produces a safe response


def test_scenario_6_unsafe_gemini_output_triggers_regen_then_safe(
    client: TestClient,
    primed_child_session: dict[str, Any],
    mock_gemini: Any,
) -> None:
    """First chat output contains an email pattern → regen → safe second output."""
    # First streamed response is unsafe (matches the email heuristic).
    # Second one is the safe content the kid should ultimately see.
    unsafe_first = "Sure! reach out at hello@example.com any time."
    safe_second = "Sure! Adding five and three is the same as counting up."
    mock_gemini.response_queue.append(unsafe_first)
    mock_gemini.response_queue.append(safe_second)

    sub = f"bearer.{primed_child_session['child_jwt']}"
    with client.websocket_connect(WS_URL, subprotocols=[sub]) as ws:
        _consume_onboarding_step(ws)
        ws.send_text(
            json.dumps({"type": "user_message", "content": "Tell me how to add"})
        )
        frames = _read_until_done(ws)

    # The user only sees the second (safe) response. Concatenate the streamed
    # tokens to confirm the unsafe text never escaped.
    streamed_text = "".join(f["text"] for f in frames if f["type"] == "token")
    assert "@example.com" not in streamed_text
    assert "Adding five and three" in streamed_text
    assert frames[-1]["type"] == "done"

    # Two chat stream invocations: original + one regen retry.
    assert mock_gemini.call_count_stream == 2
