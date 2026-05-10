"""Parent weekly report builder (DA-8).

Pipeline (per child)::

    decrypt all wiki pages -> build prompt + schema -> call Gemini Pro
                          -> parse JSON payload -> WeeklyReport
                          -> encrypt JSON to data/{child_id}/wiki/weekly_report.md.enc

Resilience: if Gemini fails (timeout, rate-limit, parse error, anything),
:func:`generate_weekly_report` falls back to a deterministic skeleton report
that counts sessions + minutes from the session-log of the wiki.

Logging policy: never log report payload, page content, or transcript.
Only log metadata: counts, hashed identifiers, which path was taken.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from services.context_loader import WIKI_PAGES
from services.encryption_service import encrypt_file_to_path
from services.gemini_client import GeminiClient
from services.wiki_store import WikiStore
from utils.logger import get_logger, hash_id

log = get_logger(__name__)

__all__ = [
    "REPORT_PAGE_NAME",
    "WeeklyReport",
    "encrypt_report_to_disk",
    "generate_weekly_report",
    "load_report_template",
    "report_response_schema",
]

REPORT_PAGE_NAME = "weekly_report.md"

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
REPORT_TEMPLATE_PATH = CONFIG_DIR / "parent_report_template.md"

_RECENT_DAYS = 7
_LOG_ENTRY_RE = re.compile(
    r"^-\s+(\d{4}-\d{2}-\d{2})(?:\s+\d{1,2}:\d{2})?\s+—\s+(\d+)\s*min\s+—"
)


@dataclass
class WeeklyReport:
    """Compiled weekly report for one child."""

    child_id: str
    generated_at: datetime
    payload: dict[str, Any]


# ---------------------------------------------------------------------------
# Public entry points


async def generate_weekly_report(
    child_id: uuid.UUID,
    child_key: bytes,
    wiki_store: WikiStore,
    gemini: GeminiClient | None = None,
    *,
    today: date | None = None,
) -> WeeklyReport:
    """Compile a :class:`WeeklyReport` from the child's encrypted wiki.

    On any Gemini failure (no client, transport raises, parse fails, etc.)
    falls back to :func:`_skeleton_report` so the parent always gets *some*
    report and the alert can still be sent.
    """
    today_d = today or datetime.now(UTC).date()
    pages = _decrypt_pages(child_id, child_key, wiki_store)
    if gemini is None:
        log.info(
            "report_skeleton_no_gemini",
            extra={"child_id_hash": hash_id(str(child_id))},
        )
        return _skeleton_report(child_id, pages, today_d)
    try:
        payload = await _call_gemini_for_report(gemini, pages)
    except Exception as exc:
        log.warning(
            "report_gemini_failed_falling_back",
            extra={
                "child_id_hash": hash_id(str(child_id)),
                "reason": repr(exc)[:200],
            },
        )
        return _skeleton_report(child_id, pages, today_d)
    log.info(
        "report_generated",
        extra={
            "child_id_hash": hash_id(str(child_id)),
            "section_count": len(payload.keys()),
        },
    )
    return WeeklyReport(
        child_id=str(child_id),
        generated_at=datetime.now(UTC),
        payload=payload,
    )


def encrypt_report_to_disk(
    child_id: uuid.UUID,
    child_key: bytes,
    report: WeeklyReport,
    data_dir: Path,
) -> Path:
    """Persist ``report`` as an encrypted JSON blob and return the path.

    The file is written at ``data/{child_id}/wiki/weekly_report.md.enc`` so the
    existing ``GET /api/dashboard/report/{child_id}`` endpoint can surface it.
    """
    blob = json.dumps(
        {
            "child_id": report.child_id,
            "generated_at": report.generated_at.isoformat(),
            "payload": report.payload,
        },
        separators=(",", ":"),
    ).encode("utf-8")
    wiki_dir = data_dir / str(child_id) / "wiki"
    wiki_dir.mkdir(parents=True, exist_ok=True)
    dest = wiki_dir / f"{REPORT_PAGE_NAME}.enc"
    encrypt_file_to_path(blob, child_key, dest)
    log.info(
        "report_encrypted_to_disk",
        extra={
            "child_id_hash": hash_id(str(child_id)),
            "size": len(blob),
        },
    )
    return dest


def load_report_template() -> str:
    """Return the parent report system prompt; fallback if missing."""
    if REPORT_TEMPLATE_PATH.exists():
        return REPORT_TEMPLATE_PATH.read_text(encoding="utf-8")
    return (
        "You are the parent report generator. Given the child's wiki, "
        "produce a JSON object with the schema documented in the request."
    )


def report_response_schema() -> dict[str, Any]:
    """JSON Schema mirroring ``parent_report_template.md``.

    Kept minimal so Gemini's ``response_schema`` argument accepts it across
    SDK versions (no ``$defs``, ``additionalProperties``, or ``title``).
    """
    return {
        "type": "object",
        "properties": {
            "week_summary": {
                "type": "object",
                "properties": {
                    "topics_covered": {"type": "array", "items": {"type": "string"}},
                    "session_count": {"type": "integer"},
                    "total_minutes": {"type": "integer"},
                    "headline": {"type": "string"},
                },
                "required": ["session_count", "total_minutes", "headline"],
            },
            "curiosity_highlights": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "question": {"type": "string"},
                        "context": {"type": "string"},
                    },
                },
            },
            "exhibited_strengths": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "strength": {"type": "string"},
                        "moment": {"type": "string"},
                    },
                },
            },
            "progress_updates": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "topic": {"type": "string"},
                        "from": {"type": "string"},
                        "to": {"type": "string"},
                        "direction": {
                            "type": "string",
                            "enum": ["up", "steady", "needs_practice"],
                        },
                    },
                },
            },
            "suggested_conversation_starters": {
                "type": "array",
                "items": {"type": "string"},
            },
            "notes_for_parent": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "kind": {
                            "type": "string",
                            "enum": ["celebrate", "watch", "tip"],
                        },
                        "text": {"type": "string"},
                    },
                },
            },
        },
        "required": ["week_summary"],
    }


# ---------------------------------------------------------------------------
# Internals


def _decrypt_pages(
    child_id: uuid.UUID, child_key: bytes, wiki_store: WikiStore
) -> dict[str, str]:
    out: dict[str, str] = {}
    for page in WIKI_PAGES:
        if not wiki_store.page_exists(child_id, page):
            continue
        try:
            out[page] = wiki_store.read_page(child_id, page, child_key)
        except Exception as exc:
            log.warning(
                "report_page_decrypt_failed",
                extra={
                    "child_id_hash": hash_id(str(child_id)),
                    "page": page,
                    "reason": repr(exc)[:120],
                },
            )
    return out


async def _call_gemini_for_report(
    gemini: GeminiClient, pages: dict[str, str]
) -> dict[str, Any]:
    """Send the wiki to Gemini Pro and validate the parsed response."""
    transcript = "\n\n".join(f"### {name}\n{content}" for name, content in pages.items())
    payload = await gemini.compile(
        system_prompt=load_report_template(),
        transcript=transcript,
        response_schema=report_response_schema(),
    )
    if not isinstance(payload, dict):
        raise ValueError(f"report payload not a dict: {type(payload).__name__}")
    if "week_summary" not in payload:
        raise ValueError("report payload missing 'week_summary' section")
    return payload


def _skeleton_report(
    child_id: uuid.UUID, pages: dict[str, str], today: date
) -> WeeklyReport:
    """Deterministic fallback report when Gemini is unavailable."""
    session_count, total_minutes = _count_recent_sessions(
        pages.get("session-log.md", ""), today
    )
    payload: dict[str, Any] = {
        "week_summary": {
            "topics_covered": [],
            "session_count": session_count,
            "total_minutes": total_minutes,
            "headline": f"Quiet week — your child had {session_count} session(s).",
        },
        "curiosity_highlights": [],
        "exhibited_strengths": [],
        "progress_updates": [],
        "suggested_conversation_starters": [],
        "notes_for_parent": [],
    }
    return WeeklyReport(
        child_id=str(child_id),
        generated_at=datetime.now(UTC),
        payload=payload,
    )


def _count_recent_sessions(
    session_log_md: str, today: date
) -> tuple[int, int]:
    """Parse session-log entries within the last :data:`_RECENT_DAYS` days."""
    cutoff = today - timedelta(days=_RECENT_DAYS)
    count = 0
    minutes = 0
    for line in session_log_md.splitlines():
        m = _LOG_ENTRY_RE.match(line)
        if m is None:
            continue
        try:
            entry_date = date.fromisoformat(m.group(1))
        except ValueError:
            continue
        if entry_date < cutoff or entry_date > today:
            continue
        try:
            minutes += int(m.group(2))
        except ValueError:
            continue
        count += 1
    return count, minutes
