"""DA-5 — orchestrates a child chat session end-to-end.

Responsibilities (per playbook §III/DA-5):

- ``on_session_start`` — decrypt or seed the wiki, build the conversation
  window, set up the agent state (default ``kid_buddy``).
- ``on_user_message`` — pre-filter for safety, stream Gemini Flash via
  :class:`GeminiClient`, classify subject after each turn, possibly switch
  the agent prompt for the next turn, enforce the session timer.
- ``on_user_image`` — same path as ``on_user_message`` but forces the
  ``homework_helper`` agent and skips subject classification.
- ``on_onboarding_answer`` — write the kid's answer into the wiki and emit
  the next onboarding step.
- ``on_session_end`` — invoke the wiki compiler if available, encrypt
  changed pages, update DB, purge the ephemeral store.

Logging policy: never log message content, prompt content, wiki content, or
agent responses. Only log metadata + ``hash_id(...)`` of identifiers.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.db_models import ChildSession, KidAccessGrant
from services import auth_service
from services.agent_router import (
    AgentState,
    decide_next_agent,
    load_agent_prompts,
    load_system_prompt,
)
from services.context_loader import (
    build_wiki_context,
    load_wiki_to_store,
    seed_wiki_if_missing,
    write_wiki_from_store,
)
from services.conversation_manager import ConversationManager, Turn
from services.ephemeral_store import EphemeralStore, get_ephemeral_store
from services.gemini_client import (
    GeminiClient,
    get_client,
    get_transport,
)
from services.live_session_bus import LiveFrame, get_live_bus
from services.safety_filter import get_canned_redirect
from utils.config import get_settings
from utils.db import SessionLocal
from utils.logger import get_logger, hash_id

log = get_logger(__name__)

__all__ = [
    "AgentState",
    "CK_STORE_KEY",
    "ONBOARDING_QUESTIONS",
    "OrchestratorError",
    "SessionContext",
    "get_session",
    "on_onboarding_answer",
    "on_session_end",
    "on_session_start",
    "on_user_image",
    "on_user_message",
]

# ---------------------------------------------------------------------------
# Module constants

CK_STORE_KEY = "_child_key"

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
DEFAULT_PROMPTS_DIR = CONFIG_DIR / "agent_prompts"
DEFAULT_SCHEMA_DIR = CONFIG_DIR / "schema"
DEFAULT_TEMPLATES_DIR = CONFIG_DIR / "wiki_templates"

ONBOARDING_QUESTIONS: list[dict[str, Any]] = [
    {
        "step": 1,
        "total": 5,
        "question": "Hi! What should I call you? (Pick a fun nickname — no real names!)",
    },
    {
        "step": 2,
        "total": 5,
        "question": "What grade are you in?",
        "options": ["K", "1", "2", "3", "4", "5", "6", "7", "8"],
    },
    {
        "step": 3,
        "total": 5,
        "question": "What's something you love? (animals, space, sports, art, anything!)",
    },
    {
        "step": 4,
        "total": 5,
        "question": "What's a subject you wish was easier?",
        "options": [
            "math", "reading", "spelling", "writing",
            "science", "social studies", "none",
        ],
    },
    {
        "step": 5,
        "total": 5,
        "question": "Awesome! Ready to start? Type yes or anything you want to chat about.",
    },
]

CLASSIFY_SUBJECT_PROMPT = (
    "Classify the subject of this short message into exactly one of: "
    "chitchat, math, science, reading, history, spelling, vocab, words, other. "
    "Reply with just the label."
)

_VALID_SUBJECTS: frozenset[str] = frozenset(
    {"chitchat", "math", "science", "reading", "history",
     "spelling", "vocab", "words", "other"}
)

WRAP_UP_THRESHOLD_S: int = 60


# ---------------------------------------------------------------------------
# Errors


class OrchestratorError(Exception):
    """Base class for orchestrator failures."""


# ---------------------------------------------------------------------------
# Session context


@dataclass
class SessionContext:
    """In-memory state for one live child session.

    ``warned_5min`` and ``kid_emit`` were added in Phase 9.1 to support the
    one-shot ``time_warning`` push from both the WS loop (which self-ticks
    every 30s) and the session janitor (which sweeps every 60s). Both
    sources gate on ``warned_5min`` so the kid never sees the warning
    twice. ``kid_emit`` is the live WS's emit-callable; the WS layer sets
    it on connect and clears it on disconnect.
    """

    child_id: uuid.UUID
    child_session_id: str
    agent_state: AgentState
    conversation: ConversationManager
    ends_at: datetime
    onboarding_step: int = 0
    onboarding_done: bool = False
    changed_pages: set[str] = field(default_factory=set)
    is_first_session: bool = False
    warned_5min: bool = False
    kid_emit: Callable[[dict[str, Any]], Awaitable[None]] | None = None
    extended_count: int = 0


_SESSIONS: dict[str, SessionContext] = {}


def get_session(child_session_id: str) -> SessionContext | None:
    """Return the live :class:`SessionContext` for ``child_session_id``."""
    return _SESSIONS.get(child_session_id)


# ---------------------------------------------------------------------------
# Helpers


def _now() -> datetime:
    return datetime.now(UTC)


def _wrap_up_suffix() -> str:
    return (
        "\n\nIMPORTANT: Time is almost up — wrap this exchange in 1-2 sentences "
        "and say a warm goodbye. Reference one positive thing the child did today."
    )


def _emit_onboarding_step(step_dict: dict[str, Any]) -> dict[str, Any]:
    frame: dict[str, Any] = {
        "type": "onboarding_step",
        "step": int(step_dict["step"]),
        "total": int(step_dict["total"]),
        "question": str(step_dict["question"]),
    }
    if "options" in step_dict:
        frame["options"] = list(step_dict["options"])
    return frame


def _build_system_prompt(
    ctx: SessionContext, store: EphemeralStore, *, wrap_up: bool
) -> str:
    prompts = load_agent_prompts(DEFAULT_PROMPTS_DIR)
    sys_base = load_system_prompt(DEFAULT_SCHEMA_DIR)
    agent_md = prompts.get(ctx.agent_state.current_agent, "")
    wiki_ctx = build_wiki_context(ctx.child_session_id, store)
    parts = [sys_base, agent_md, "## Wiki context\n" + wiki_ctx]
    if wrap_up:
        parts.append(_wrap_up_suffix())
    return "\n\n".join(p for p in parts if p)


async def _is_first_session(
    child_id: uuid.UUID, child_session_id: str, db: AsyncSession
) -> bool:
    try:
        rows = await db.scalars(
            select(ChildSession).where(ChildSession.child_id == child_id)
        )
        sessions = list(rows.all())
    except Exception as exc:
        log.warning("first_session_check_failed", extra={"reason": repr(exc)})
        return False
    others = [s for s in sessions if str(s.id) != child_session_id]
    return not any(s.ended_at is not None for s in others)


async def _classify_subject(text: str) -> str:
    """Return a subject label in :data:`_VALID_SUBJECTS` (defaulting to ``other``)."""
    transport = get_transport()
    settings = get_settings()
    try:
        result = await transport.classify(
            settings.gemini_model_flash, text, CLASSIFY_SUBJECT_PROMPT
        )
        label = result.label.strip().lower()
    except Exception as exc:
        log.warning("subject_classify_failed", extra={"reason": repr(exc)})
        return "other"
    return label if label in _VALID_SUBJECTS else "other"


# ---------------------------------------------------------------------------
# Public lifecycle


async def on_session_start(
    child_id: uuid.UUID,
    child_session_id: str,
    ends_at: datetime,
    child_key: bytes,
    db: AsyncSession,
    *,
    data_dir: Path | None = None,
    templates_dir: Path | None = None,
) -> SessionContext:
    """Seed/load the wiki, prime the conversation, register the ``SessionContext``."""
    settings = get_settings()
    data_dir = data_dir or settings.data_path
    templates_dir = templates_dir or DEFAULT_TEMPLATES_DIR

    seed_wiki_if_missing(child_id, child_key, data_dir, templates_dir)

    store = get_ephemeral_store()
    ttl = settings.default_session_minutes * 60 + settings.ephemeral_ttl_seconds_buffer
    store.put(child_session_id, CK_STORE_KEY, child_key, ttl_s=ttl)
    load_wiki_to_store(child_id, child_session_id, child_key, data_dir, store)

    is_first = await _is_first_session(child_id, child_session_id, db)
    ctx = SessionContext(
        child_id=child_id,
        child_session_id=child_session_id,
        agent_state=AgentState(),
        conversation=ConversationManager(max_turns=15),
        ends_at=ends_at,
        is_first_session=is_first,
        onboarding_done=not is_first,
    )
    _SESSIONS[child_session_id] = ctx
    log.info(
        "orchestrator_session_started",
        extra={
            "child_id_hash": hash_id(str(child_id)),
            "child_session_id_hash": hash_id(child_session_id),
            "is_first_session": is_first,
        },
    )
    return ctx


# ---------------------------------------------------------------------------
# Helpers


def _record_turn(
    ctx: SessionContext, role: str, content: str, *, turn_id: str | None = None
) -> None:
    """Append to conversation AND publish to the live bus for parent mirroring.

    Emits a typed LiveFrame whose ``kind`` is the documented wire shape
    (``user_turn`` or ``assistant_turn``); see
    :meth:`LiveFrame.to_wire_dict` for the contract the parent dashboard
    consumes.
    """
    now = _now()
    ctx.conversation.append(Turn(role=role, content=content, timestamp=now))  # type: ignore[arg-type]
    kind = "user_turn" if role == "user" else (
        "assistant_turn" if role == "assistant" else "system"
    )
    get_live_bus().publish(
        ctx.child_session_id,
        LiveFrame(
            role=role,  # type: ignore[arg-type]
            content=content,
            timestamp=now,
            kind=kind,  # type: ignore[arg-type]
            turn_id=turn_id,
        ),
    )


def _publish_token(ctx: SessionContext, chunk: str, turn_id: str) -> None:
    """Forward a single Gemini token chunk to the parent live mirror.

    Emitted per chunk (Gemini chunks already arrive sentence-ish-sized in
    Phase 8 thinking-budget=0 mode, so we don't add a debounce). The
    ``turn_id`` lets the parent UI group these under the eventual
    ``assistant_turn`` frame; the kid UI never sees ``token`` LiveFrames
    (those flow to the parent only — the kid already gets ``token`` frames
    via the chat WS as the canonical content stream).
    """
    get_live_bus().publish(
        ctx.child_session_id,
        LiveFrame(
            role="assistant",
            content=chunk,
            timestamp=_now(),
            kind="token",
            turn_id=turn_id,
        ),
    )


def publish_session_extended(
    child_session_id: str, *, minutes_added: int, ends_at: datetime, extended_count: int
) -> None:
    """Push a ``session_extended`` frame to the parent live mirror.

    Module-public so :mod:`routes.chat_routes` can call it from the
    extend-session endpoint without taking a service-layer dependency.
    """
    get_live_bus().publish(
        child_session_id,
        LiveFrame(
            role="system",
            content="",
            timestamp=_now(),
            kind="session_extended",
            metadata={
                "minutes_added": minutes_added,
                "ends_at": ends_at.isoformat(),
                "extended_count": extended_count,
            },
        ),
    )


# ---------------------------------------------------------------------------
# on_user_message


async def on_user_message(
    child_session_id: str,
    content: str,
    emit: Callable[[dict[str, Any]], Awaitable[None]],
    db: AsyncSession,
) -> None:
    """Run the safety + Gemini stream + agent-routing loop for one user turn."""
    ctx = _SESSIONS.get(child_session_id)
    if ctx is None:
        await emit({"type": "error", "message": "Session not started."})
        return

    if (ctx.ends_at - _now()).total_seconds() <= 0:
        await _emit_time_up(ctx, emit, db)
        return

    gemini = get_client()
    pre_verdict = await gemini.classify_safety(content)
    if not pre_verdict.safe:
        redirect = get_canned_redirect(pre_verdict.category)
        await emit({"type": "token", "text": redirect})
        await emit({"type": "done"})
        _record_turn(ctx, "user", content)
        _record_turn(ctx, "assistant", redirect)
        log.info(
            "user_message_blocked",
            extra={
                "child_session_id_hash": hash_id(child_session_id),
                "category": pre_verdict.category.value,
            },
        )
        return

    _record_turn(ctx, "user", content)
    await _stream_response(ctx, gemini, emit)
    await _post_turn_subject_routing(ctx, content, had_image_upload=False)
    if (ctx.ends_at - _now()).total_seconds() <= 0:
        await _emit_time_up(ctx, emit, db)


async def _stream_response(
    ctx: SessionContext,
    gemini: GeminiClient,
    emit: Callable[[dict[str, Any]], Awaitable[None]],
) -> None:
    """Stream Gemini chunks through ``emit`` and append the assistant turn.

    A fresh ``turn_id`` is generated for each assistant turn so the parent
    live mirror can group its incoming ``token`` frames under the eventual
    ``assistant_turn`` frame.
    """
    store = get_ephemeral_store()
    remaining = (ctx.ends_at - _now()).total_seconds()
    sys_prompt = _build_system_prompt(ctx, store, wrap_up=remaining <= WRAP_UP_THRESHOLD_S)
    await emit({"type": "typing", "value": True})
    full_response = ""
    turn_id = uuid.uuid4().hex
    try:
        async for chunk in gemini.chat_stream(
            system_prompt=sys_prompt,
            messages=ctx.conversation.to_chat_messages(),
            child_session_id=ctx.child_session_id,
            agent_type=ctx.agent_state.current_agent,
        ):
            await emit({"type": "token", "text": chunk, "turn_id": turn_id})
            _publish_token(ctx, chunk, turn_id)
            full_response += chunk
    except Exception as exc:
        log.warning(
            "chat_stream_error",
            extra={
                "reason": repr(exc),
                "child_session_id_hash": hash_id(ctx.child_session_id),
            },
        )
        await emit({"type": "error", "message": "My brain blanked. Try again?"})
        await emit({"type": "typing", "value": False})
        return
    await emit({"type": "typing", "value": False})
    await emit({"type": "done", "turn_id": turn_id})
    if full_response:
        _record_turn(ctx, "assistant", full_response, turn_id=turn_id)


async def _post_turn_subject_routing(
    ctx: SessionContext, latest_user_text: str, *, had_image_upload: bool
) -> None:
    """Classify the latest user turn's subject and possibly switch the agent."""
    if had_image_upload:
        ctx.agent_state.subject_history.append("math")
    else:
        subject = await _classify_subject(latest_user_text)
        ctx.agent_state.subject_history.append(subject)
    next_agent = decide_next_agent(
        ctx.agent_state,
        latest_subject=ctx.agent_state.subject_history[-1],
        latest_user_text=latest_user_text,
        had_image_upload=had_image_upload,
    )
    if next_agent != ctx.agent_state.current_agent:
        log.info(
            "agent_switched",
            extra={
                "child_session_id_hash": hash_id(ctx.child_session_id),
                "from_agent": ctx.agent_state.current_agent,
                "to_agent": next_agent,
            },
        )
        ctx.agent_state.current_agent = next_agent


async def _emit_time_up(
    ctx: SessionContext,
    emit: Callable[[dict[str, Any]], Awaitable[None]],
    db: AsyncSession,
) -> None:
    await emit(
        {
            "type": "session_end",
            "reason": "time_up",
            "message": "Time's up! See you next time — that was fun.",
        }
    )
    await on_session_end(ctx.child_session_id, "time_up", db)


# ---------------------------------------------------------------------------
# on_user_image


async def on_user_image(
    child_session_id: str,
    image_id: str,
    caption: str | None,
    emit: Callable[[dict[str, Any]], Awaitable[None]],
    db: AsyncSession,
) -> None:
    """Force ``homework_helper`` and treat the upload as a user turn."""
    ctx = _SESSIONS.get(child_session_id)
    if ctx is None:
        await emit({"type": "error", "message": "Session not started."})
        return
    if (ctx.ends_at - _now()).total_seconds() <= 0:
        await _emit_time_up(ctx, emit, db)
        return

    ctx.agent_state.current_agent = "homework_helper"
    text = caption or "Here's my homework — can you help me think it through?"
    ctx.conversation.append(
        Turn(role="user", content=text, timestamp=_now(), image_id=image_id)
    )
    get_live_bus().publish(
        ctx.child_session_id,
        LiveFrame(
            role="user",
            content=f"[image:{image_id}] {text}",
            timestamp=_now(),
            kind="user_turn",
            metadata={"image_id": image_id},
        ),
    )
    gemini = get_client()
    await _stream_response(ctx, gemini, emit)
    await _post_turn_subject_routing(ctx, text, had_image_upload=True)


# ---------------------------------------------------------------------------
# on_onboarding_answer


async def on_onboarding_answer(
    child_session_id: str,
    step: int,
    answer: str,
    emit: Callable[[dict[str, Any]], Awaitable[None]],
    db: AsyncSession,
) -> None:
    """Record the answer in the wiki and emit the next onboarding step."""
    ctx = _SESSIONS.get(child_session_id)
    if ctx is None:
        await emit({"type": "error", "message": "Session not started."})
        return
    if step < 1 or step > len(ONBOARDING_QUESTIONS):
        await emit({"type": "error", "message": "Out of order."})
        return
    store = get_ephemeral_store()
    _record_onboarding_answer(ctx, store, step, answer)
    next_step = step + 1
    if next_step > len(ONBOARDING_QUESTIONS):
        ctx.onboarding_done = True
        ctx.onboarding_step = len(ONBOARDING_QUESTIONS)
        await emit({"type": "onboarding_done"})
        return
    ctx.onboarding_step = next_step
    await emit(_emit_onboarding_step(ONBOARDING_QUESTIONS[next_step - 1]))


def _record_onboarding_answer(
    ctx: SessionContext, store: EphemeralStore, step: int, answer: str
) -> None:
    """Write the answer into ``profile.md`` / ``interests.md`` (in the store)."""
    cleaned = answer.strip()
    if step == 1:
        _set_profile_field(store, ctx.child_session_id, "Nickname", cleaned)
        ctx.changed_pages.add("profile.md")
    elif step == 2:
        _set_profile_field(store, ctx.child_session_id, "Grade band", cleaned)
        ctx.changed_pages.add("profile.md")
    elif step == 3:
        _append_interest(store, ctx.child_session_id, cleaned)
        ctx.changed_pages.add("interests.md")
    elif step == 4:
        _set_profile_field(store, ctx.child_session_id, "Pacing notes", f"wishes {cleaned} were easier")
        ctx.changed_pages.add("profile.md")
    # step 5 is just confirmation -- no wiki write


def _set_profile_field(
    store: EphemeralStore, child_session_id: str, field_name: str, value: str
) -> None:
    raw = store.get(child_session_id, "profile.md")
    text = raw if isinstance(raw, str) else (raw.decode("utf-8") if raw else "")
    new_lines: list[str] = []
    matched = False
    needle = f"- **{field_name}**:"
    for line in text.splitlines():
        if line.startswith(needle):
            new_lines.append(f"{needle} {value}")
            matched = True
        else:
            new_lines.append(line)
    if not matched:
        new_lines.append(f"{needle} {value}")
    store.put(child_session_id, "profile.md", "\n".join(new_lines))


def _append_interest(
    store: EphemeralStore, child_session_id: str, interest: str
) -> None:
    raw = store.get(child_session_id, "interests.md")
    text = raw if isinstance(raw, str) else (raw.decode("utf-8") if raw else "")
    today = _now().strftime("%Y-%m-%d")
    new_line = f"- {interest} — first mentioned {today}, last referenced {today}, notes: from onboarding"
    if text and not text.endswith("\n"):
        text += "\n"
    store.put(child_session_id, "interests.md", text + new_line + "\n")


# ---------------------------------------------------------------------------
# on_session_end


async def on_session_end(
    child_session_id: str,
    reason: str,
    db: AsyncSession,
    *,
    data_dir: Path | None = None,
) -> None:
    """Compile (if available), persist changed pages, update DB, purge memory."""
    ctx = _SESSIONS.get(child_session_id)
    if ctx is None:
        return
    settings = get_settings()
    data_dir = data_dir or settings.data_path
    store = get_ephemeral_store()
    child_key = _retrieve_child_key(store, child_session_id)
    transcript = ctx.conversation.transcript_text()
    compile_ok = await _maybe_compile(ctx, transcript, child_key, store, data_dir)
    if compile_ok and child_key is not None and ctx.changed_pages:
        try:
            write_wiki_from_store(
                ctx.child_id, child_session_id, child_key,
                data_dir, store, only_changed=ctx.changed_pages,
            )
        except Exception as exc:
            log.warning("wiki_persist_failed", extra={"reason": repr(exc)})
    elif child_key is not None and ctx.changed_pages:
        # compile not available but onboarding edits exist — persist them anyway
        try:
            write_wiki_from_store(
                ctx.child_id, child_session_id, child_key,
                data_dir, store, only_changed=ctx.changed_pages,
            )
        except Exception as exc:
            log.warning("wiki_persist_failed_no_compile", extra={"reason": repr(exc)})
    await _update_db_session_end(db, child_session_id, reason)
    store.purge_session(child_session_id)
    _SESSIONS.pop(child_session_id, None)
    bus = get_live_bus()
    bus.end(child_session_id)
    bus.purge(child_session_id)
    log.info(
        "orchestrator_session_ended",
        extra={
            "child_session_id_hash": hash_id(child_session_id),
            "reason": reason,
            "turn_count": ctx.conversation.turn_count(),
        },
    )


def _retrieve_child_key(store: EphemeralStore, child_session_id: str) -> bytes | None:
    raw = store.get(child_session_id, CK_STORE_KEY)
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw)
    return None


async def _maybe_compile(
    ctx: SessionContext,
    transcript: str,
    child_key: bytes | None,
    store: EphemeralStore,
    data_dir: Path,
) -> bool:
    """Best-effort lazy import of the wiki compiler; returns True iff it ran."""
    try:
        from services.wiki_compiler import compile_session
        from services.wiki_store import WikiStore
    except (ImportError, ModuleNotFoundError):
        log.info(
            "compile_skipped",
            extra={"child_session_id_hash": hash_id(ctx.child_session_id)},
        )
        return False
    if child_key is None:
        return False
    wiki_store = WikiStore(data_dir)
    try:
        await compile_session(
            ctx.child_id,
            ctx.child_session_id,
            transcript,
            child_key,
            store,
            wiki_store,
            changed_pages_out=ctx.changed_pages,
        )
    except Exception as exc:
        log.warning("compile_failed", extra={"reason": repr(exc)})
        return False
    return True


async def _update_db_session_end(
    db: AsyncSession, child_session_id: str, reason: str
) -> None:
    try:
        sess_obj = await db.get(ChildSession, uuid.UUID(child_session_id))
        if sess_obj is None:
            return
        if sess_obj.ended_at is None:
            sess_obj.ended_at = _now()
        if sess_obj.end_reason is None:
            sess_obj.end_reason = reason
        await db.commit()
    except Exception as exc:
        log.warning("session_end_db_update_failed", extra={"reason": repr(exc)})


# ---------------------------------------------------------------------------
# Auth-service callback wiring


def _on_child_session_created(
    child_session_id: uuid.UUID,
    child_id: uuid.UUID,
    ends_at: datetime,
) -> None:
    """Sync hook fired by ``auth_service.start_child_session``.

    Schedules an asyncio task to load CK from the active grant and warm up
    the :class:`SessionContext`. Best-effort: the WS handler retries if this
    didn't succeed (no grant, no event loop, etc.).
    """
    if get_settings().is_test:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        log.info("orchestrator_callback_no_loop")
        return
    loop.create_task(_async_warm_session(child_session_id, child_id, ends_at))


async def _async_warm_session(
    child_session_id: uuid.UUID,
    child_id: uuid.UUID,
    ends_at: datetime,
) -> None:
    try:
        async with SessionLocal() as db:
            child_key = await _open_active_grant_ck(child_id, db)
            if child_key is None:
                log.info("orchestrator_warm_skip_no_grant")
                return
            await on_session_start(
                child_id=child_id,
                child_session_id=str(child_session_id),
                ends_at=ends_at,
                child_key=child_key,
                db=db,
            )
    except Exception as exc:
        log.warning("orchestrator_warm_failed", extra={"reason": repr(exc)})


async def _open_active_grant_ck(
    child_id: uuid.UUID, db: AsyncSession
) -> bytes | None:
    """Return the plaintext CK from the most recent active grant, or ``None``."""
    grant = await db.scalar(
        select(KidAccessGrant)
        .where(
            (KidAccessGrant.child_id == child_id)
            & (KidAccessGrant.revoked_at.is_(None))
            & (KidAccessGrant.expires_at > _now())
        )
        .order_by(KidAccessGrant.expires_at.desc())
        .limit(1)
    )
    if grant is None:
        return None
    from services.key_manager import open_grant
    return open_grant(
        grant.wrapped_child_key_kek,
        grant.wrapped_child_key_kek_nonce,
        grant.kek_version,
    )


def _reset_for_tests() -> None:
    """Drop all in-memory sessions. Tests only."""
    _SESSIONS.clear()


auth_service.register_child_session_callback(_on_child_session_created)
