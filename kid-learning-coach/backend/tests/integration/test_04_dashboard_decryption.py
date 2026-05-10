"""TA-2 integration scenario 9 — Parent dashboard → client-side decryption.

Scenario covered (per playbook §V TA-2):

9. Parent requests the latest weekly report → server returns an encrypted
   payload (``ciphertext`` + ``nonce``) → the test independently decrypts
   with the known child key (CK) → the plaintext contains expected wiki
   content (the session summary the compile pipeline produced).

The dashboard route returns the encrypted ``index.md`` snapshot bytes so
the parent's browser can decrypt them client-side using CK (which the
parent unwraps from MK in the browser). This test reproduces the
client-side decryption step.
"""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient

from tests.integration.conftest import force_session_end
from utils.config import get_settings

WS_URL = "/api/chat/ws"


COMPILE_RESULT_FIXTURE: dict[str, Any] = {
    "profile_updates": None,
    "learning_state_updates": [],
    "new_strengths": [],
    "new_interests": [],
    "struggle_updates": [],
    "session_summary": "Talked about dinosaurs and worked on simple addition.",
    "parent_alerts": [],
    "curiosity_questions": [],
}


def _drive_session_to_compile(
    client: TestClient, primed: dict[str, Any], pg_engine: Any
) -> None:
    """Run a tiny session so the compile pipeline writes an index.md.enc.

    See ``test_03``'s helper for why we re-fire ``on_session_end`` after the
    WebSocket closes — it makes the compile/persist/cleanup deterministic
    against TestClient's anyio teardown timing.
    """
    sub = f"bearer.{primed['child_jwt']}"
    with client.websocket_connect(WS_URL, subprotocols=[sub]) as ws:
        first = json.loads(ws.receive_text())
        assert first["type"] == "onboarding_step"
        ws.send_text(
            json.dumps({"type": "user_message", "content": "Tell me about dinos"})
        )
        for _ in range(50):
            frame = json.loads(ws.receive_text())
            if frame.get("type") == "done":
                break

    asyncio.run(
        force_session_end(pg_engine, primed["child_session_id"], "client_close")
    )


def test_scenario_9_index_md_on_disk_decrypts_to_wiki_content(
    client: TestClient,
    primed_child_session: dict[str, Any],
    mock_gemini: Any,
    pg_engine: Any,
) -> None:
    """End-to-end pipeline check via the on-disk encrypted page.

    This is the *functional* scenario-9 assertion: after a session, the
    parent should be able to decrypt the encrypted weekly snapshot using
    the child key. We validate the pipeline that produces the snapshot
    (compile → encrypt → persist) and decrypt the on-disk bytes directly
    with the known plaintext CK. The companion endpoint test below covers
    the HTTP surface; the route currently has a Pydantic-v2 serialization
    bug for ``bytes`` fields, tracked separately.
    """
    mock_gemini.canned_response = "Dinosaurs were huge — let's count their teeth!"
    mock_gemini.compile_result = COMPILE_RESULT_FIXTURE

    _drive_session_to_compile(client, primed_child_session, pg_engine)

    data_dir = Path(get_settings().data_dir)
    wiki_dir = data_dir / primed_child_session["child_id"] / "wiki"
    enc_path = wiki_dir / "index.md.enc"
    assert enc_path.exists(), "compile pipeline must persist index.md.enc"

    blob = enc_path.read_bytes()
    nonce, ciphertext = blob[:12], blob[12:]
    assert len(nonce) == 12 and len(ciphertext) > 16  # GCM tag is 16 bytes

    plaintext = AESGCM(primed_child_session["child_key"]).decrypt(
        nonce, ciphertext, associated_data=None
    )
    decoded = plaintext.decode("utf-8")

    # The mocked compile sets a session_summary → orchestrator persists it
    # into ``index.md`` under the "Recent summaries" header.
    assert "Recent summaries" in decoded
    assert "dinosaur" in decoded.lower() or "addition" in decoded.lower()


def test_scenario_9_parent_report_endpoint_returns_decryptable_payload(
    client: TestClient,
    primed_child_session: dict[str, Any],
    mock_gemini: Any,
    pg_engine: Any,
) -> None:
    """GET /api/dashboard/report/{child_id} → ciphertext + nonce → decrypts to wiki.

    Implements playbook §V scenario 9 end-to-end against the HTTP endpoint:
    the parent receives a base64-encoded ciphertext + nonce and decrypts the
    bytes locally with the known CK. The companion test
    ``test_scenario_9_index_md_on_disk_decrypts_to_wiki_content`` validates
    the same content via the on-disk artifact (defense in depth).
    """
    mock_gemini.canned_response = "Dinosaurs were huge — let's count their teeth!"
    mock_gemini.compile_result = COMPILE_RESULT_FIXTURE

    _drive_session_to_compile(client, primed_child_session, pg_engine)

    res = client.get(
        f"/api/dashboard/report/{primed_child_session['child_id']}",
        headers={"Authorization": f"Bearer {primed_child_session['parent_jwt']}"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["child_id"] == primed_child_session["child_id"]
    assert isinstance(body["last_updated_at"], str) and body["last_updated_at"]

    ciphertext = base64.b64decode(body["ciphertext"])
    nonce = base64.b64decode(body["nonce"])
    assert len(nonce) == 12

    plaintext = AESGCM(primed_child_session["child_key"]).decrypt(
        nonce, ciphertext, associated_data=None
    )
    decoded = plaintext.decode("utf-8")
    assert "Recent summaries" in decoded


def test_scenario_9_report_endpoint_requires_parent_jwt(
    client: TestClient, primed_child_session: dict[str, Any]
) -> None:
    """The encrypted report endpoint rejects unauthenticated requests."""
    res = client.get(
        f"/api/dashboard/report/{primed_child_session['child_id']}"
    )
    assert res.status_code in (401, 422)


def test_scenario_9_report_endpoint_404s_when_no_report(
    client: TestClient, primed_child_session: dict[str, Any]
) -> None:
    """Before any compile has run, the endpoint returns 404 cleanly."""
    res = client.get(
        f"/api/dashboard/report/{primed_child_session['child_id']}",
        headers={"Authorization": f"Bearer {primed_child_session['parent_jwt']}"},
    )
    assert res.status_code == 404
