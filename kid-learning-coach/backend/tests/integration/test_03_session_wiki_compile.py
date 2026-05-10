"""TA-2 integration scenarios 7-8 — Session → Wiki compile pipeline.

Scenarios covered (per playbook §V TA-2):

7. A short session ends → orchestrator drives the compile pipeline →
   updated wiki pages are encrypted and persisted at
   ``data/{child_id}/wiki/*.enc`` → :class:`EphemeralStore` for the
   session is purged.
8. The encrypted page on disk decrypts back to plaintext containing the
   updates produced by the (mocked) Gemini Pro compile result.

The Gemini transport is mocked (no live API). The mocked compile response
is a fixed, valid :class:`WikiCompileResult` dict that drives real wiki
mutation logic in :mod:`services.wiki_compiler`.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient

from services.ephemeral_store import get_ephemeral_store
from tests.integration.conftest import force_session_end
from utils.config import get_settings

WS_URL = "/api/chat/ws"


COMPILE_RESULT_FIXTURE: dict[str, Any] = {
    "profile_updates": None,
    "learning_state_updates": [
        {
            "topic": "single-digit addition",
            "mastery": "developing",
            "evidence": "added 5 and 3 with prompting",
        }
    ],
    "new_strengths": ["asks clarifying questions"],
    "new_interests": ["dinosaurs"],
    "struggle_updates": [],
    "session_summary": "Worked on basic addition and chatted about dinosaurs.",
    "parent_alerts": [],
    "curiosity_questions": ["why are some dinos so tall?"],
}


def _decrypt_enc_file(path: Path, key: bytes) -> str:
    """Decrypt a ``nonce(12) || ciphertext_with_tag`` blob and return UTF-8."""
    blob = path.read_bytes()
    nonce, ciphertext = blob[:12], blob[12:]
    plaintext = AESGCM(key).decrypt(nonce, ciphertext, associated_data=None)
    return plaintext.decode("utf-8")


# ---------------------------------------------------------------------------
# Helper — drive a tiny session through the WebSocket and disconnect.


def _run_short_session(
    client: TestClient,
    primed: dict[str, Any],
    pg_engine: Any,
    *,
    user_messages: tuple[str, ...] = ("Help me with 5+3", "Tell me about T-rex"),
) -> None:
    """Connect WS, consume onboarding, send messages, disconnect, finalize.

    ``TestClient`` sometimes cancels the server WS task while
    ``on_session_end`` is mid-``db.commit()`` (asyncpg connection torn down
    by anyio portal teardown). To make the assertions deterministic we
    re-drive ``orchestrator.on_session_end`` from the test thread after the
    WebSocket closes — it's a no-op if the WS path already finished and a
    full finalize otherwise.
    """
    sub = f"bearer.{primed['child_jwt']}"
    with client.websocket_connect(WS_URL, subprotocols=[sub]) as ws:
        # First frame is always the onboarding step on a brand-new session.
        first = json.loads(ws.receive_text())
        assert first["type"] == "onboarding_step"
        for content in user_messages:
            ws.send_text(json.dumps({"type": "user_message", "content": content}))
            for _ in range(50):
                frame = json.loads(ws.receive_text())
                if frame.get("type") == "done":
                    break
                if frame.get("type") in {"session_end", "error"}:
                    return

    asyncio.run(
        force_session_end(pg_engine, primed["child_session_id"], "client_close")
    )


# ---------------------------------------------------------------------------
# Scenario 7 — session end → compile → encrypted .enc files written → store purged


def test_scenario_7_session_end_compiles_and_persists_encrypted_pages(
    client: TestClient,
    primed_child_session: dict[str, Any],
    mock_gemini: Any,
    pg_engine: Any,
) -> None:
    """End a session → compile → wiki/*.enc files exist → store is empty."""
    mock_gemini.canned_response = "Sure! Let's count up: 5, 6, 7, 8."
    mock_gemini.compile_result = COMPILE_RESULT_FIXTURE

    _run_short_session(client, primed_child_session, pg_engine)

    # The settings.data_dir was redirected to a temp dir by the ``client``
    # fixture; resolve the actual on-disk wiki location through it.
    data_dir = Path(get_settings().data_dir)
    wiki_dir = data_dir / primed_child_session["child_id"] / "wiki"
    assert wiki_dir.is_dir(), f"expected wiki dir at {wiki_dir}"

    # The compile result mutates strengths.md, interests.md, learning-state.md,
    # session-log.md and index.md — at minimum each of those should exist.
    expected_pages = (
        "strengths.md.enc",
        "interests.md.enc",
        "learning-state.md.enc",
        "session-log.md.enc",
        "index.md.enc",
    )
    for page in expected_pages:
        assert (wiki_dir / page).exists(), f"missing encrypted page {page}"

    # Compile was actually invoked once.
    assert mock_gemini.call_count_structured >= 1

    # EphemeralStore for this session must be purged after on_session_end.
    store = get_ephemeral_store()
    assert store.get(primed_child_session["child_session_id"], "profile.md") is None
    assert (
        store.get(
            primed_child_session["child_session_id"],
            "_child_key",  # CK_STORE_KEY constant value
        )
        is None
    )


# ---------------------------------------------------------------------------
# Scenario 8 — decrypt an encrypted wiki page and verify content


def test_scenario_8_decrypted_wiki_page_contains_compile_updates(
    client: TestClient,
    primed_child_session: dict[str, Any],
    mock_gemini: Any,
    pg_engine: Any,
) -> None:
    """Independently decrypt strengths.md.enc and interests.md.enc; check content."""
    mock_gemini.canned_response = "Cool question!"
    mock_gemini.compile_result = COMPILE_RESULT_FIXTURE

    _run_short_session(client, primed_child_session, pg_engine)

    data_dir = Path(get_settings().data_dir)
    wiki_dir = data_dir / primed_child_session["child_id"] / "wiki"
    ck = primed_child_session["child_key"]

    strengths_md = _decrypt_enc_file(wiki_dir / "strengths.md.enc", ck)
    assert "asks clarifying questions" in strengths_md

    interests_md = _decrypt_enc_file(wiki_dir / "interests.md.enc", ck)
    assert "dinosaurs" in interests_md

    learning_state_md = _decrypt_enc_file(wiki_dir / "learning-state.md.enc", ck)
    assert "single-digit addition" in learning_state_md
    assert "developing" in learning_state_md

    session_log_md = _decrypt_enc_file(wiki_dir / "session-log.md.enc", ck)
    assert "basic addition" in session_log_md.lower() or "dinosaur" in session_log_md.lower()

    index_md = _decrypt_enc_file(wiki_dir / "index.md.enc", ck)
    assert "Recent summaries" in index_md
