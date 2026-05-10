"""Weekly lint + report batch job (DA-8).

Runs once per week (or on-demand via ``python -m jobs.weekly_lint_job``).
For each child with at least one active :class:`KidAccessGrant`:

1. Open an ephemeral, in-memory "service-token style" run (no actual JWT —
   the job is server-side and uses the KEK directly to unwrap CK; see
   ``docs/architecture/encryption.md`` for the rationale).
2. Decrypt every wiki page into a fresh per-child :class:`EphemeralStore`.
3. Run :func:`services.wiki_linter.lint_wiki`.
4. Generate :class:`WeeklyReport` via Gemini Pro (or skeleton fallback).
5. Encrypt the report back to disk at
   ``data/{child_id}/wiki/weekly_report.md.enc`` so the existing dashboard
   route surfaces it.
6. Try to send the generic 'report ready' alert (no PII; CTA URL only).
7. Purge the per-child :class:`EphemeralStore` to keep blast radius small.

Idempotence: a child is skipped if ``weekly_report.md.enc`` was modified
within the last 24 hours.

Budget: <5 min per child, <30 min total for 6 kids (per playbook §III/DA-8).

Logging policy: never log content. Only metadata + hashed identifiers.
"""

from __future__ import annotations

import asyncio
import secrets
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from models.db_models import Child, KidAccessGrant
from services.alert_service import send_report_ready_alert
from services.email_service import EmailProvider, get_email_provider
from services.ephemeral_store import EphemeralStore
from services.gemini_client import GeminiClient, get_client
from services.key_manager import open_grant
from services.report_generator import (
    REPORT_PAGE_NAME,
    encrypt_report_to_disk,
    generate_weekly_report,
)
from services.wiki_linter import LintFinding, lint_wiki
from services.wiki_store import WikiStore
from utils.config import get_settings
from utils.db import SessionLocal
from utils.logger import get_logger, hash_id

log = get_logger(__name__)

__all__ = [
    "run_weekly_lint_for_all",
    "run_weekly_lint_for_child",
    "main",
]

_REPORT_TTL = timedelta(hours=24)
_PER_CHILD_BUDGET_S = 300  # 5 minutes — playbook §III/DA-8
_PER_RUN_BUDGET_S = 1800   # 30 minutes total budget


def _now() -> datetime:
    return datetime.now(UTC)


def _service_token() -> str:
    """Generate a short, ephemeral correlation id.

    The playbook calls for a "1-hour TTL service token". In MVP the job
    runs server-side with direct KEK access — there is no actual JWT.
    This token is logged-only, used to correlate audit lines from a
    single run; it gives no extra capability.
    """
    return secrets.token_hex(8)


# ---------------------------------------------------------------------------
# Public entry points


async def run_weekly_lint_for_all(
    *,
    db: AsyncSession | None = None,
    wiki_store: WikiStore | None = None,
    gemini: GeminiClient | None = None,
    email_provider: EmailProvider | None = None,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Iterate every child with at least one active grant and run the pipeline.

    Returns a summary dict suitable for logging / monitoring::

        {
            "processed": int,
            "skipped_no_grant": int,
            "skipped_recent_report": int,
            "errors": int,
            "alerts_sent": int,
            "duration_s": float,
            "service_token_hash": str,
        }
    """
    settings = get_settings()
    effective_data_dir = data_dir or settings.data_path
    effective_wiki_store = wiki_store or WikiStore(effective_data_dir)
    effective_gemini = gemini if gemini is not None else _safe_get_client()
    effective_email = email_provider or get_email_provider()
    token = _service_token()
    summary: dict[str, Any] = {
        "processed": 0,
        "skipped_no_grant": 0,
        "skipped_recent_report": 0,
        "errors": 0,
        "alerts_sent": 0,
        "duration_s": 0.0,
        "service_token_hash": hash_id(token),
    }
    start = time.perf_counter()
    log.info(
        "weekly_lint_run_start",
        extra={"service_token_hash": summary["service_token_hash"]},
    )
    async with _open_db(db) as session:
        children = await _list_all_children(session)
        for child in children:
            if (time.perf_counter() - start) > _PER_RUN_BUDGET_S:
                log.warning(
                    "weekly_lint_budget_exceeded",
                    extra={
                        "service_token_hash": summary["service_token_hash"],
                        "remaining": len(children),
                    },
                )
                break
            await _process_one_child(
                child=child,
                db=session,
                wiki_store=effective_wiki_store,
                gemini=effective_gemini,
                email_provider=effective_email,
                data_dir=effective_data_dir,
                summary=summary,
            )
    summary["duration_s"] = round(time.perf_counter() - start, 3)
    log.info(
        "weekly_lint_run_done",
        extra={
            "service_token_hash": summary["service_token_hash"],
            "processed": summary["processed"],
            "skipped_no_grant": summary["skipped_no_grant"],
            "skipped_recent_report": summary["skipped_recent_report"],
            "errors": summary["errors"],
            "alerts_sent": summary["alerts_sent"],
            "duration_s": summary["duration_s"],
        },
    )
    return summary


async def run_weekly_lint_for_child(
    child_id: uuid.UUID,
    db: AsyncSession,
    wiki_store: WikiStore,
    gemini: GeminiClient | None,
    email_provider: EmailProvider,
    *,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Full per-child pipeline. Used by :func:`run_weekly_lint_for_all`."""
    settings = get_settings()
    effective_data_dir = data_dir or settings.data_path
    grant = await _load_active_grant(db, child_id)
    if grant is None:
        log.info(
            "lint_skip_no_grant",
            extra={"child_id_hash": hash_id(str(child_id))},
        )
        return {"status": "skipped_no_grant", "alert_sent": False, "findings": 0}
    if _report_recently_written(child_id, effective_data_dir):
        log.info(
            "lint_skip_recent_report",
            extra={"child_id_hash": hash_id(str(child_id))},
        )
        return {
            "status": "skipped_recent_report",
            "alert_sent": False,
            "findings": 0,
        }

    child_key = open_grant(
        grant.wrapped_child_key_kek,
        grant.wrapped_child_key_kek_nonce,
        grant.kek_version,
    )
    store = EphemeralStore()
    session_key = f"lint-{child_id}"
    try:
        return await asyncio.wait_for(
            _process_pipeline(
                child_id=child_id,
                child_key=child_key,
                db=db,
                wiki_store=wiki_store,
                gemini=gemini,
                email_provider=email_provider,
                data_dir=effective_data_dir,
                store=store,
                store_session_key=session_key,
            ),
            timeout=_PER_CHILD_BUDGET_S,
        )
    except TimeoutError:
        log.warning(
            "lint_child_timeout",
            extra={"child_id_hash": hash_id(str(child_id))},
        )
        return {"status": "timeout", "alert_sent": False, "findings": 0}
    finally:
        store.purge_session(session_key)


# ---------------------------------------------------------------------------
# Internal helpers


async def _process_one_child(
    *,
    child: Child,
    db: AsyncSession,
    wiki_store: WikiStore,
    gemini: GeminiClient | None,
    email_provider: EmailProvider,
    data_dir: Path,
    summary: dict[str, Any],
) -> None:
    try:
        result = await run_weekly_lint_for_child(
            child.id,
            db,
            wiki_store,
            gemini,
            email_provider,
            data_dir=data_dir,
        )
    except Exception as exc:
        log.error(
            "lint_child_unhandled_error",
            extra={
                "child_id_hash": hash_id(str(child.id)),
                "reason": repr(exc)[:200],
            },
        )
        summary["errors"] += 1
        return
    status = result.get("status", "ok")
    if status == "skipped_no_grant":
        summary["skipped_no_grant"] += 1
    elif status == "skipped_recent_report":
        summary["skipped_recent_report"] += 1
    elif status == "ok":
        summary["processed"] += 1
        if result.get("alert_sent"):
            summary["alerts_sent"] += 1
    elif status == "timeout":
        summary["errors"] += 1


async def _process_pipeline(
    *,
    child_id: uuid.UUID,
    child_key: bytes,
    db: AsyncSession,
    wiki_store: WikiStore,
    gemini: GeminiClient | None,
    email_provider: EmailProvider,
    data_dir: Path,
    store: EphemeralStore,
    store_session_key: str,
) -> dict[str, Any]:
    """One child: lint -> report -> encrypt -> alert. No exception handling here.

    The caller (:func:`_process_one_child`) translates exceptions into
    summary counters. ``store`` is purged by :func:`run_weekly_lint_for_child`
    in its ``finally`` clause.
    """
    pages = _decrypt_into_store(
        child_id=child_id,
        child_key=child_key,
        wiki_store=wiki_store,
        store=store,
        session_key=store_session_key,
    )
    findings = lint_wiki(pages, today=_now().date())
    _log_findings(child_id, findings)
    report = await generate_weekly_report(
        child_id, child_key, wiki_store, gemini=gemini
    )
    encrypt_report_to_disk(child_id, child_key, report, data_dir)
    parent_id = await _lookup_parent_id(db, child_id)
    alert_sent = False
    if parent_id is not None:
        # Pass the open DB session so the alert path can fall back to the
        # persistent ``parents.alerts_email_encrypted`` column on a cache
        # miss (Footgun 1 — survives backend restarts).
        alert_sent = await send_report_ready_alert(
            str(parent_id), str(child_id), email_provider, db
        )
    return {
        "status": "ok",
        "alert_sent": alert_sent,
        "findings": len(findings),
    }


def _decrypt_into_store(
    *,
    child_id: uuid.UUID,
    child_key: bytes,
    wiki_store: WikiStore,
    store: EphemeralStore,
    session_key: str,
) -> dict[str, str]:
    """Decrypt every existing wiki page under ``child_id`` into ``store``.

    Returns a plain ``dict[str, str]`` for the linter (which doesn't talk
    to the ephemeral store). The store still owns the canonical bytes so
    ``purge_session`` can zero them on exit.
    """
    out: dict[str, str] = {}
    for page in wiki_store.list_pages(child_id):
        try:
            content = wiki_store.read_page(child_id, page, child_key)
        except Exception as exc:
            log.warning(
                "lint_page_decrypt_failed",
                extra={
                    "child_id_hash": hash_id(str(child_id)),
                    "page": page,
                    "reason": repr(exc)[:120],
                },
            )
            continue
        store.put(session_key, page, content)
        out[page] = content
    return out


def _log_findings(child_id: uuid.UUID, findings: Sequence[LintFinding]) -> None:
    by_kind: dict[str, int] = {}
    for finding in findings:
        by_kind[finding.kind] = by_kind.get(finding.kind, 0) + 1
    log.info(
        "lint_findings_summary",
        extra={
            "child_id_hash": hash_id(str(child_id)),
            "by_kind": by_kind,
            "total": len(findings),
        },
    )


async def _lookup_parent_id(
    db: AsyncSession, child_id: uuid.UUID
) -> uuid.UUID | None:
    child = await db.get(Child, child_id)
    return None if child is None else child.parent_id


async def _list_all_children(db: AsyncSession) -> list[Child]:
    rows = (await db.scalars(select(Child))).all()
    return list(rows)


async def _load_active_grant(
    db: AsyncSession, child_id: uuid.UUID
) -> KidAccessGrant | None:
    grant: KidAccessGrant | None = await db.scalar(
        select(KidAccessGrant)
        .where(
            and_(
                KidAccessGrant.child_id == child_id,
                KidAccessGrant.revoked_at.is_(None),
                KidAccessGrant.expires_at > _now(),
            )
        )
        .order_by(KidAccessGrant.expires_at.desc())
        .limit(1)
    )
    return grant


def _report_recently_written(child_id: uuid.UUID, data_dir: Path) -> bool:
    path = data_dir / str(child_id) / "wiki" / f"{REPORT_PAGE_NAME}.enc"
    if not path.exists():
        return False
    try:
        mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
    except OSError:
        return False
    return (_now() - mtime) < _REPORT_TTL


def _safe_get_client() -> GeminiClient | None:
    try:
        return get_client()
    except Exception as exc:
        log.warning("lint_gemini_unavailable", extra={"reason": repr(exc)[:120]})
        return None


@asynccontextmanager
async def _open_db(db: AsyncSession | None) -> AsyncIterator[AsyncSession]:
    """Use the caller's session, or open a fresh one bound to ``SessionLocal``."""
    if db is not None:
        yield db
        return
    async with SessionLocal() as session:
        yield session


# ---------------------------------------------------------------------------
# CLI entry


def main() -> None:
    """Run the lint job once. Used by ``python -m jobs.weekly_lint_job``."""
    summary = asyncio.run(run_weekly_lint_for_all())
    log.info(
        "weekly_lint_cli_done",
        extra={"summary": summary},
    )


if __name__ == "__main__":  # pragma: no cover - CLI entry
    main()
