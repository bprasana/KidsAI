"""Post-session wiki compile pipeline (DA-7).

After a child session ends, the raw transcript is fed to Gemini Pro to
produce a structured :class:`WikiCompileResult`. Updates are applied to the
in-memory wiki pages held in :class:`EphemeralStore` so the orchestrator
(DA-5) can re-encrypt them back to disk via ``write_wiki_from_store``.

Failure modes
-------------
- **Malformed JSON / validation error**: retry once with a stricter prompt
  suffix. On the second failure, encrypt and persist the raw transcript at
  ``data/{child_id}/raw/transcripts/{session_id}.enc`` and raise
  :class:`WikiCompileError`. The wiki itself is never corrupted.
- **Idempotence**: a marker file ``.compiled_{session_id}`` makes re-runs
  on the same key return an empty result without calling Gemini.

Logging policy: never log transcript or wiki content. Only metadata,
hashed identifiers, page names, and byte sizes.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from models.wiki_models import (
    ProfileUpdates,
    WikiCompileResult,
    wiki_compile_response_schema,
)
from services.context_loader import WIKI_PAGES
from services.ephemeral_store import EphemeralStore
from services.gemini_client import GeminiClient, get_client
from services.wiki_store import WikiStore
from utils.logger import get_logger, hash_id

log = get_logger(__name__)

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
WIKI_RULES_PATH = CONFIG_DIR / "wiki_rules.md"

STRICT_SUFFIX = (
    "\n\nCRITICAL: Return ONLY a single JSON object matching the schema. "
    "No markdown, no prose, no commentary. Just the JSON."
)

MAX_RECENT_SUMMARIES = 10
PLACEHOLDER_EMPTY = "(empty until first session)"
INDEX_PLACEHOLDER = "(none yet — this child hasn't had a session)"
RECENT_HEADER = "## Recent summaries"

_REAL_DATE_BULLET = re.compile(r"^-\s+\d{4}-\d{2}-\d{2}")


__all__ = [
    "WikiCompileError",
    "apply_compile_result_to_store",
    "compile_session",
    "store_failed_transcript",
]


class WikiCompileError(Exception):
    """Raised when both compile attempts fail to produce a valid result."""


# ---------------------------------------------------------------------------
# Public entry points


async def compile_session(
    child_id: uuid.UUID,
    child_session_id: str,
    transcript: str,
    child_key: bytes,
    store: EphemeralStore,
    wiki_store: WikiStore,
    gemini: GeminiClient | None = None,
    changed_pages_out: set[str] | None = None,
) -> WikiCompileResult:
    """Compile a session transcript into structured wiki updates.

    Skips if already compiled (idempotence) or if the transcript is empty.
    Mutates the in-memory wiki pages in ``store`` and records the changed
    page names in ``changed_pages_out`` if provided. The caller (DA-5) is
    responsible for encrypting + writing the changed pages back to disk.
    """
    if wiki_store.is_compiled(child_id, child_session_id):
        log.info(
            "compile_skip_already_done",
            extra={
                "child_id_hash": hash_id(str(child_id)),
                "session_id_hash": hash_id(child_session_id),
            },
        )
        return WikiCompileResult()

    if not transcript.strip():
        log.info(
            "compile_skip_empty_transcript",
            extra={"session_id_hash": hash_id(child_session_id)},
        )
        wiki_store.mark_compiled(child_id, child_session_id)
        return WikiCompileResult()

    client = gemini or get_client()
    result = await _run_with_retry(
        client, child_id, child_session_id, transcript, child_key, wiki_store, store
    )

    local_changed: set[str] = set()
    apply_compile_result_to_store(child_session_id, result, store, local_changed)
    if changed_pages_out is not None:
        changed_pages_out.update(local_changed)
    wiki_store.mark_compiled(child_id, child_session_id)
    log.info(
        "compile_succeeded",
        extra={
            "child_id_hash": hash_id(str(child_id)),
            "session_id_hash": hash_id(child_session_id),
            "changed_pages": sorted(local_changed),
            "alerts": len(result.parent_alerts),
            "updates": len(result.learning_state_updates),
        },
    )
    return result


async def store_failed_transcript(
    child_id: uuid.UUID,
    session_id: str,
    transcript: str,
    child_key: bytes,
    wiki_store: WikiStore,
) -> None:
    """Persist an encrypted transcript for manual review on compile failure."""
    wiki_store.write_raw_transcript(child_id, session_id, transcript, child_key)
    log.warning(
        "compile_audit_raw_transcript_stored",
        extra={
            "child_id_hash": hash_id(str(child_id)),
            "session_id_hash": hash_id(session_id),
            "size": len(transcript),
        },
    )


# ---------------------------------------------------------------------------
# Compile-attempt orchestration


async def _run_with_retry(
    client: GeminiClient,
    child_id: uuid.UUID,
    child_session_id: str,
    transcript: str,
    child_key: bytes,
    wiki_store: WikiStore,
    store: EphemeralStore,
) -> WikiCompileResult:
    """Run a single attempt; on validation failure, retry with stricter prompt."""
    system_prompt = _load_system_prompt()
    user_prompt = _build_user_prompt(child_session_id, transcript, store)
    schema = wiki_compile_response_schema()
    try:
        return await _compile_attempt(client, system_prompt, user_prompt, schema)
    except WikiCompileError as first_exc:
        log.warning(
            "compile_first_attempt_invalid",
            extra={
                "session_id_hash": hash_id(child_session_id),
                "reason": str(first_exc)[:200],
            },
        )
    try:
        return await _compile_attempt(
            client, system_prompt + STRICT_SUFFIX, user_prompt, schema
        )
    except WikiCompileError as second_exc:
        await store_failed_transcript(
            child_id, child_session_id, transcript, child_key, wiki_store
        )
        log.warning(
            "compile_failed_after_retry",
            extra={
                "child_id_hash": hash_id(str(child_id)),
                "session_id_hash": hash_id(child_session_id),
                "reason": str(second_exc)[:200],
            },
        )
        raise


async def _compile_attempt(
    client: GeminiClient,
    system_prompt: str,
    user_prompt: str,
    schema: dict[str, Any],
) -> WikiCompileResult:
    """Single Gemini Pro call → parsed result (or :class:`WikiCompileError`)."""
    raw = await client.compile(
        system_prompt=system_prompt,
        transcript=user_prompt,
        response_schema=schema,
    )
    if not isinstance(raw, dict):
        raise WikiCompileError(f"compile returned non-dict: {type(raw).__name__}")
    try:
        return WikiCompileResult.model_validate(raw)
    except ValidationError as exc:
        raise WikiCompileError(f"compile result validation failed: {exc}") from exc


def _load_system_prompt() -> str:
    if WIKI_RULES_PATH.exists():
        return WIKI_RULES_PATH.read_text(encoding="utf-8")
    return "You compile wiki updates from a session transcript."


def _build_user_prompt(
    child_session_id: str, transcript: str, store: EphemeralStore
) -> str:
    """Concatenate current wiki pages + transcript into one user message."""
    parts: list[str] = ["Current wiki state:"]
    for page in WIKI_PAGES:
        value = store.get(child_session_id, page)
        if value is None:
            continue
        text = value if isinstance(value, str) else value.decode("utf-8")
        parts.append(f"### {page}\n{text}")
    parts.append("---\nSession transcript:")
    parts.append(transcript)
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# Apply result to store


def apply_compile_result_to_store(
    child_session_id: str,
    result: WikiCompileResult,
    store: EphemeralStore,
    changed_pages_out: set[str],
) -> None:
    """Mutate every relevant page in ``store`` and record changed page names.

    Pages mutated (only when the corresponding result section is non-empty):
    profile.md, interests.md, learning-state.md, strengths.md, session-log.md,
    index.md.
    """
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    if result.profile_updates is not None:
        _apply_profile_updates(store, child_session_id, result.profile_updates)
        changed_pages_out.add("profile.md")
    if result.new_interests:
        _apply_new_interests(store, child_session_id, result.new_interests, today)
        changed_pages_out.add("interests.md")
    if result.learning_state_updates:
        _apply_learning_state(store, child_session_id, result, today)
        changed_pages_out.add("learning-state.md")
    if result.new_strengths:
        _apply_new_strengths(store, child_session_id, result.new_strengths, today)
        changed_pages_out.add("strengths.md")
    if result.session_summary.strip():
        _apply_session_log(store, child_session_id, today, result.session_summary)
        changed_pages_out.add("session-log.md")
        _apply_index_refresh(store, child_session_id, today, result.session_summary)
        changed_pages_out.add("index.md")


def _apply_profile_updates(
    store: EphemeralStore, sid: str, updates: ProfileUpdates
) -> None:
    text = _read_str(store, sid, "profile.md")
    if updates.nickname is not None:
        text = _replace_field_in_markdown(text, "Nickname", updates.nickname)
    if updates.grade_band is not None:
        text = _replace_field_in_markdown(text, "Grade band", updates.grade_band)
    if updates.reading_level_hint is not None:
        text = _replace_field_in_markdown(
            text, "Reading level hint", updates.reading_level_hint
        )
    if updates.preferred_examples is not None:
        joined = ", ".join(updates.preferred_examples)
        text = _replace_field_in_markdown(text, "Preferred example themes", joined)
    store.put(sid, "profile.md", text)


def _apply_new_interests(
    store: EphemeralStore, sid: str, interests: list[str], today: str
) -> None:
    text = _read_str(store, sid, "interests.md")
    for interest in interests:
        text = _append_dated_bullet(text, interest, today)
    store.put(sid, "interests.md", text)


def _apply_learning_state(
    store: EphemeralStore, sid: str, result: WikiCompileResult, today: str
) -> None:
    text = _read_str(store, sid, "learning-state.md")
    for update in result.learning_state_updates:
        text = _upsert_topic_row(
            text, update.topic, update.mastery, update.evidence, today
        )
    store.put(sid, "learning-state.md", text)


def _apply_new_strengths(
    store: EphemeralStore, sid: str, strengths: list[str], today: str
) -> None:
    text = _read_str(store, sid, "strengths.md")
    for strength in strengths:
        line = f"- {strength} — first noticed {today} — last reinforced {today}"
        if PLACEHOLDER_EMPTY in text:
            text = text.replace(PLACEHOLDER_EMPTY, line, 1)
        else:
            text = _append_to_markdown(text, line)
    store.put(sid, "strengths.md", text)


def _apply_session_log(
    store: EphemeralStore, sid: str, today: str, summary: str
) -> None:
    text = _read_str(store, sid, "session-log.md")
    duration_min = 0
    text = _prepend_session_log(text, today, duration_min, summary)
    store.put(sid, "session-log.md", text)


def _apply_index_refresh(
    store: EphemeralStore, sid: str, today: str, summary: str
) -> None:
    text = _read_str(store, sid, "index.md")
    text = _refresh_index(text, f"- {today} — {summary}")
    store.put(sid, "index.md", text)


# ---------------------------------------------------------------------------
# Markdown helpers


def _read_str(store: EphemeralStore, sid: str, page: str) -> str:
    raw = store.get(sid, page)
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw
    return raw.decode("utf-8")


def _replace_field_in_markdown(md: str, field: str, value: str) -> str:
    """Update a ``- **field**: ...`` line in profile-style markdown."""
    needle = f"- **{field}**:"
    new_lines: list[str] = []
    matched = False
    for line in md.splitlines():
        if line.startswith(needle):
            new_lines.append(f"{needle} {value}")
            matched = True
        else:
            new_lines.append(line)
    if not matched:
        new_lines.append(f"{needle} {value}")
    out = "\n".join(new_lines)
    if md.endswith("\n") and not out.endswith("\n"):
        out += "\n"
    return out


def _append_dated_bullet(md: str, value: str, today: str) -> str:
    """Append ``- value — first mentioned today, last referenced today``."""
    line = f"- {value} — first mentioned {today}, last referenced {today}"
    return _append_to_markdown(md, line)


def _append_to_markdown(md: str, line: str) -> str:
    text = md if md.endswith("\n") else md + "\n"
    return text + line + "\n"


def _upsert_topic_row(
    md: str, topic: str, mastery: str, evidence: str, today: str
) -> str:
    """Upsert ``- topic — mastery — last touched today — evidence``."""
    needle = f"- {topic} —"
    new_row = f"- {topic} — {mastery} — last touched {today} — {evidence}"
    if PLACEHOLDER_EMPTY in md and not _topic_already_listed(md, needle):
        return md.replace(PLACEHOLDER_EMPTY, new_row, 1)
    out_lines: list[str] = []
    matched = False
    for line in md.splitlines():
        if line.startswith(needle):
            out_lines.append(new_row)
            matched = True
        else:
            out_lines.append(line)
    if not matched:
        out_lines.append(new_row)
    text = "\n".join(out_lines)
    return text + ("\n" if md.endswith("\n") and not text.endswith("\n") else "")


def _topic_already_listed(md: str, needle: str) -> bool:
    return any(line.startswith(needle) for line in md.splitlines())


def _prepend_session_log(md: str, today: str, duration_min: int, summary: str) -> str:
    """Insert a new dated entry above the most recent existing entry."""
    new_entry = f"- {today} — {duration_min} min — {summary}"
    if PLACEHOLDER_EMPTY in md:
        return md.replace(PLACEHOLDER_EMPTY, new_entry, 1)
    lines = md.splitlines()
    out: list[str] = []
    inserted = False
    for line in lines:
        if not inserted and _REAL_DATE_BULLET.match(line):
            out.append(new_entry)
            inserted = True
        out.append(line)
    if not inserted:
        out.append(new_entry)
    text = "\n".join(out)
    return text + ("\n" if not text.endswith("\n") else "")


def _refresh_index(md: str, recent_summary: str) -> str:
    """Refresh the 'Recent summaries' section, keeping the most recent N."""
    if RECENT_HEADER not in md:
        return md.rstrip() + "\n\n" + RECENT_HEADER + "\n\n" + recent_summary + "\n"
    head, _, tail = md.partition(RECENT_HEADER)
    body: list[str] = []
    for line in tail.splitlines()[1:]:
        if line.startswith("- "):
            body.append(line)
    body.insert(0, recent_summary)
    body = body[:MAX_RECENT_SUMMARIES]
    return head.rstrip() + "\n\n" + RECENT_HEADER + "\n\n" + "\n".join(body) + "\n"
