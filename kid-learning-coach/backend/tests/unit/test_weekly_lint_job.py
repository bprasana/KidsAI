"""Unit tests for ``jobs.weekly_lint_job`` (DA-8)."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from jobs import weekly_lint_job
from models.db_models import Base, Child, KidAccessGrant, Parent
from services.alert_service import (
    get_alert_captures,
    remember_parent_email,
    reset_alert_state,
)
from services.context_cache import ContextCache
from services.context_loader import seed_wiki_if_missing
from services.email_service import LocalCaptureProvider
from services.gemini_client import (
    GeminiClient,
    MockGeminiTransport,
    StructuredResult,
)
from services.key_manager import _reset_kek_provider_for_tests, issue_grant
from services.report_generator import REPORT_PAGE_NAME
from services.token_tracker import TokenTracker
from services.wiki_store import WikiStore

_VALID_REPORT: dict[str, Any] = {
    "week_summary": {
        "topics_covered": ["fractions"],
        "session_count": 1,
        "total_minutes": 25,
        "headline": "Curious week, lots of fraction questions.",
    },
    "curiosity_highlights": [],
    "exhibited_strengths": [],
    "progress_updates": [],
    "suggested_conversation_starters": [],
    "notes_for_parent": [],
}


class _ReportTransport(MockGeminiTransport):
    """Returns ``_VALID_REPORT`` from every ``structured_output`` call."""

    async def structured_output(
        self,
        model: str,
        contents: list[dict[str, Any]],
        system_instruction: str,
        response_schema: dict[str, Any],
        cache_id: str | None,
    ) -> StructuredResult:
        self.call_count_structured += 1
        return StructuredResult(
            data=_VALID_REPORT, input_tokens=10, output_tokens=20, cached_tokens=0
        )


# ---------------------------------------------------------------------------
# Fixtures


@pytest_asyncio.fixture
async def session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with Session() as s:
        yield s
    await engine.dispose()


@pytest.fixture(autouse=True)
def _reset_singletons() -> None:
    reset_alert_state()
    _reset_kek_provider_for_tests()
    yield
    reset_alert_state()
    _reset_kek_provider_for_tests()


@pytest.fixture
def gemini(tmp_path: Path) -> GeminiClient:
    transport = _ReportTransport()
    tracker = TokenTracker(jsonl_path=tmp_path / "tokens.jsonl")
    return GeminiClient(transport=transport, cache=ContextCache(), tracker=tracker)


@pytest.fixture
def email_provider() -> LocalCaptureProvider:
    return LocalCaptureProvider()


@pytest.fixture
def templates_dir() -> Path:
    return Path(__file__).resolve().parent.parent.parent / "config" / "wiki_templates"


# ---------------------------------------------------------------------------
# Helpers


async def _make_parent(db: AsyncSession) -> Parent:
    parent = Parent(
        email_hash="x" * 64,
        kdf_salt=b"\x00" * 16,
        wrapped_master_key=b"WMK",
        wrapped_master_key_nonce=b"\x00" * 12,
    )
    db.add(parent)
    await db.flush()
    await db.commit()
    return parent


async def _make_child(
    db: AsyncSession, parent_id: uuid.UUID, *, nickname: str = "kid"
) -> Child:
    import secrets

    child = Child(
        parent_id=parent_id,
        nickname_hint=nickname,
        wrapped_child_key_mk=b"WCK",
        wrapped_child_key_mk_nonce=b"\x00" * 12,
        link_token_nonce=secrets.token_hex(32),
        session_minutes=30,
        active_hours_start=0,
        active_hours_end=24,
    )
    db.add(child)
    await db.flush()
    await db.commit()
    return child


async def _attach_active_grant(db: AsyncSession, child_id: uuid.UUID) -> bytes:
    """Create a real wrapped grant for ``child_id`` and return the plaintext CK."""
    child_key = os.urandom(32)
    ct, nonce, version = issue_grant(child_key)
    grant = KidAccessGrant(
        child_id=child_id,
        wrapped_child_key_kek=ct,
        wrapped_child_key_kek_nonce=nonce,
        kek_version=version,
        expires_at=datetime.now(UTC) + timedelta(days=30),
    )
    db.add(grant)
    await db.flush()
    await db.commit()
    return child_key


# ---------------------------------------------------------------------------
# Tests


async def test_run_for_all_processes_one_skips_one(
    session: AsyncSession,
    tmp_path: Path,
    templates_dir: Path,
    gemini: GeminiClient,
    email_provider: LocalCaptureProvider,
) -> None:
    parent = await _make_parent(session)
    granted = await _make_child(session, parent.id, nickname="older")
    no_grant = await _make_child(session, parent.id, nickname="younger")

    child_key = await _attach_active_grant(session, granted.id)
    seed_wiki_if_missing(granted.id, child_key, tmp_path, templates_dir)
    remember_parent_email(str(parent.id), "alice@example.com")

    summary = await weekly_lint_job.run_weekly_lint_for_all(
        db=session,
        wiki_store=WikiStore(tmp_path),
        gemini=gemini,
        email_provider=email_provider,
        data_dir=tmp_path,
    )

    assert summary["processed"] == 1
    assert summary["skipped_no_grant"] == 1
    assert summary["errors"] == 0
    assert summary["alerts_sent"] == 1
    assert summary["duration_s"] >= 0.0

    # The granted child has an encrypted weekly_report.md.enc on disk.
    report_path = tmp_path / str(granted.id) / "wiki" / f"{REPORT_PAGE_NAME}.enc"
    assert report_path.exists()
    assert report_path.stat().st_size > 0

    # The non-granted child has NO weekly_report.md.enc on disk.
    no_grant_path = tmp_path / str(no_grant.id) / "wiki" / f"{REPORT_PAGE_NAME}.enc"
    assert not no_grant_path.exists()

    # Alert was attempted via the LocalCaptureProvider.
    captured = email_provider.get_last_capture("alice@example.com")
    assert captured is not None
    assert captured.purpose == "report_ready"
    captures = get_alert_captures()
    assert len(captures) == 1
    assert captures[0].child_id == str(granted.id)


async def test_run_is_idempotent_within_24h(
    session: AsyncSession,
    tmp_path: Path,
    templates_dir: Path,
    gemini: GeminiClient,
    email_provider: LocalCaptureProvider,
) -> None:
    parent = await _make_parent(session)
    child = await _make_child(session, parent.id)
    child_key = await _attach_active_grant(session, child.id)
    seed_wiki_if_missing(child.id, child_key, tmp_path, templates_dir)
    remember_parent_email(str(parent.id), "alice@example.com")

    summary1 = await weekly_lint_job.run_weekly_lint_for_all(
        db=session,
        wiki_store=WikiStore(tmp_path),
        gemini=gemini,
        email_provider=email_provider,
        data_dir=tmp_path,
    )
    assert summary1["processed"] == 1
    report_path = tmp_path / str(child.id) / "wiki" / f"{REPORT_PAGE_NAME}.enc"
    first_mtime = report_path.stat().st_mtime

    summary2 = await weekly_lint_job.run_weekly_lint_for_all(
        db=session,
        wiki_store=WikiStore(tmp_path),
        gemini=gemini,
        email_provider=email_provider,
        data_dir=tmp_path,
    )
    assert summary2["processed"] == 0
    assert summary2["skipped_recent_report"] == 1
    # Report file is unchanged.
    assert report_path.stat().st_mtime == first_mtime


async def test_run_for_child_returns_skipped_no_grant_for_unknown_child(
    session: AsyncSession,
    tmp_path: Path,
    gemini: GeminiClient,
    email_provider: LocalCaptureProvider,
) -> None:
    result = await weekly_lint_job.run_weekly_lint_for_child(
        uuid.uuid4(),
        session,
        WikiStore(tmp_path),
        gemini,
        email_provider,
        data_dir=tmp_path,
    )
    assert result["status"] == "skipped_no_grant"
    assert result["alert_sent"] is False


async def test_run_for_all_with_no_children_returns_zero(
    session: AsyncSession,
    tmp_path: Path,
    gemini: GeminiClient,
    email_provider: LocalCaptureProvider,
) -> None:
    summary = await weekly_lint_job.run_weekly_lint_for_all(
        db=session,
        wiki_store=WikiStore(tmp_path),
        gemini=gemini,
        email_provider=email_provider,
        data_dir=tmp_path,
    )
    assert summary["processed"] == 0
    assert summary["skipped_no_grant"] == 0
    assert summary["errors"] == 0
    assert summary["alerts_sent"] == 0


async def test_alert_skipped_when_email_not_cached(
    session: AsyncSession,
    tmp_path: Path,
    templates_dir: Path,
    gemini: GeminiClient,
    email_provider: LocalCaptureProvider,
) -> None:
    """If the parent has not logged in, no plaintext email is known and we
    only encrypt the report; alerts_sent stays at 0."""
    parent = await _make_parent(session)
    child = await _make_child(session, parent.id)
    child_key = await _attach_active_grant(session, child.id)
    seed_wiki_if_missing(child.id, child_key, tmp_path, templates_dir)
    # Note: NOT calling remember_parent_email here.

    summary = await weekly_lint_job.run_weekly_lint_for_all(
        db=session,
        wiki_store=WikiStore(tmp_path),
        gemini=gemini,
        email_provider=email_provider,
        data_dir=tmp_path,
    )
    assert summary["processed"] == 1
    assert summary["alerts_sent"] == 0
    # but the report itself was still written + encrypted
    report_path = tmp_path / str(child.id) / "wiki" / f"{REPORT_PAGE_NAME}.enc"
    assert report_path.exists()
