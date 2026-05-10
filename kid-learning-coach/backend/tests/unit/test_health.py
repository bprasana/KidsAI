"""Smoke test that the FastAPI app boots."""

from __future__ import annotations

from fastapi.testclient import TestClient

from main import app


def test_health() -> None:
    client = TestClient(app)
    res = client.get("/api/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
