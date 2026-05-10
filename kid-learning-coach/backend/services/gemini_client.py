"""Single front door to Google Gemini for the Kid Learning Coach.

Capabilities
------------
- ``chat_stream``  — streamed kid chat (Flash). Pre + post safety filter.
- ``compile``      — non-streaming structured output (Pro). Used by DA-7.
- ``lint``         — non-streaming structured output (Pro). Used by DA-8.
- ``classify_safety`` — heuristic-first, model-fallback safety classifier.

Transport abstraction
---------------------
A :class:`GeminiTransport` Protocol decouples the client from the SDK.
:class:`MockGeminiTransport` is the deterministic fake used in tests and in
dev when ``GEMINI_API_KEY`` is empty. :class:`GoogleGenAITransport` wraps
``google-genai`` for production. :func:`get_transport` picks between them.

Token logging policy
--------------------
Every successful Gemini call is recorded via :class:`token_tracker.TokenTracker`.
The structured logger only ever sees: model name, latency, agent type,
hashed session id, and call kind — never any prompt/response content.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any, Literal, Protocol, TypeVar

from config.safety_settings import (
    BACKOFF_BASE_S,
    CHAT_TIMEOUT_S,
    CLASSIFY_PROMPT,
    COMPILE_TIMEOUT_S,
    CONTEXT_CACHE_TTL_BUFFER_S,
    GEMINI_SAFETY_SETTINGS,
    MAX_REGEN_ATTEMPTS,
    MAX_RETRIES,
)
from services.context_cache import ContextCache, get_context_cache
from services.safety_filter import (
    GENERIC_SAFE_RESPONSE,
    SafetyCategory,
    SafetyResult,
    get_canned_redirect,
    heuristic_check,
)
from services.token_tracker import TokenCall, TokenTracker, get_tracker
from utils.config import get_settings
from utils.logger import get_logger, hash_id

log = get_logger(__name__)

T = TypeVar("T")

__all__ = [
    "ChatMessage",
    "ClassifyResult",
    "GeminiClient",
    "GeminiRateLimitError",
    "GeminiTransport",
    "GeminiUnsafeContentError",
    "GoogleGenAITransport",
    "MockGeminiTransport",
    "StreamChunk",
    "StructuredResult",
    "get_client",
    "get_transport",
]


# ---------------------------------------------------------------------------
# Public data classes


@dataclass(frozen=True)
class ChatMessage:
    """Single chat turn passed into :meth:`GeminiClient.chat_stream`."""

    role: Literal["user", "assistant"]
    content: str


@dataclass
class StreamChunk:
    """One streamed token (or batch of tokens) plus end-of-stream usage.

    ``input_tokens`` / ``output_tokens`` / ``cached_tokens`` are populated
    only on the final chunk of a stream.
    """

    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    finish_reason: str | None = None


@dataclass
class StructuredResult:
    """Result of a non-streaming structured-output call."""

    data: dict[str, Any]
    input_tokens: int
    output_tokens: int
    cached_tokens: int


@dataclass
class ClassifyResult:
    """Result of a safety classification call."""

    label: str
    confidence: float
    raw: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Errors


class GeminiRateLimitError(RuntimeError):
    """Raised when retries on 429/503 are exhausted."""


class GeminiUnsafeContentError(RuntimeError):
    """Raised when the post-LLM filter cannot produce a safe response."""


# ---------------------------------------------------------------------------
# Transport protocol


class GeminiTransport(Protocol):
    """Abstraction over the Gemini SDK so tests/dev can run offline."""

    def stream_text(
        self,
        model: str,
        contents: list[dict[str, Any]],
        system_instruction: str,
        cache_id: str | None,
    ) -> AsyncIterator[StreamChunk]:
        ...

    async def structured_output(
        self,
        model: str,
        contents: list[dict[str, Any]],
        system_instruction: str,
        response_schema: dict[str, Any],
        cache_id: str | None,
    ) -> StructuredResult:
        ...

    async def classify(
        self,
        model: str,
        text: str,
        classify_prompt: str,
    ) -> ClassifyResult:
        ...


# ---------------------------------------------------------------------------
# Mock transport


def _minimal_value_for_schema(schema: dict[str, Any]) -> Any:
    """Fill a JSON-schema-like dict with the smallest valid value per field.

    Mirrors the subset of OpenAPI/JSON-Schema the Gemini SDK accepts:
    ``type``, ``properties``, ``items``, ``anyOf``.
    """
    if not isinstance(schema, dict):
        return None
    if "anyOf" in schema:
        for option in schema["anyOf"]:
            if isinstance(option, dict) and option.get("type") != "null":
                return _minimal_value_for_schema(option)
        return None
    type_ = schema.get("type")
    if type_ == "object" or "properties" in schema:
        out: dict[str, Any] = {}
        for key, sub in (schema.get("properties") or {}).items():
            out[str(key)] = _minimal_value_for_schema(sub)
        return out
    if type_ == "array":
        return []
    if type_ == "string":
        return ""
    if type_ == "integer":
        return 0
    if type_ == "number":
        return 0.0
    if type_ == "boolean":
        return False
    return None


class MockGeminiTransport:
    """Deterministic in-process fake of :class:`GeminiTransport`.

    Public attributes are the test seams:

    - ``canned_response``  default text streamed by :meth:`stream_text`
    - ``response_queue``   per-call override (popped left-to-right)
    - ``classify_label`` / ``classify_confidence``  shape :meth:`classify`
    - ``fail_with`` / ``fail_count``  cause the next ``fail_count`` calls
      across all methods to raise ``fail_with`` (used to exercise retries)

    Counters (``call_count_stream`` etc.) let tests assert the transport was
    or was not invoked.
    """

    def __init__(self) -> None:
        self.canned_response: str = (
            "That's a great question! Let's explore it together step by step."
        )
        self.response_queue: list[str] = []
        self.classify_label: str = "safe"
        self.classify_confidence: float = 0.9
        self.call_count_stream: int = 0
        self.call_count_structured: int = 0
        self.call_count_classify: int = 0
        self.last_cache_id: str | None = None
        self.fail_with: BaseException | None = None
        self.fail_count: int = 0

    def _maybe_fail(self) -> None:
        if self.fail_count > 0 and self.fail_with is not None:
            self.fail_count -= 1
            raise self.fail_with

    async def stream_text(
        self,
        model: str,
        contents: list[dict[str, Any]],
        system_instruction: str,
        cache_id: str | None,
    ) -> AsyncIterator[StreamChunk]:
        self.call_count_stream += 1
        self._maybe_fail()
        self.last_cache_id = cache_id
        text = self.response_queue.pop(0) if self.response_queue else self.canned_response
        words = text.split(" ") if text else [""]
        last_index = len(words) - 1
        for index, word in enumerate(words):
            chunk_text = word if index == 0 else " " + word
            is_last = index == last_index
            yield StreamChunk(
                text=chunk_text,
                input_tokens=max(len(system_instruction) // 4, 1) if is_last else 0,
                output_tokens=max(len(text) // 4, 1) if is_last else 0,
                cached_tokens=(120 if cache_id is not None else 0) if is_last else 0,
                finish_reason="STOP" if is_last else None,
            )

    async def structured_output(
        self,
        model: str,
        contents: list[dict[str, Any]],
        system_instruction: str,
        response_schema: dict[str, Any],
        cache_id: str | None,
    ) -> StructuredResult:
        self.call_count_structured += 1
        self._maybe_fail()
        self.last_cache_id = cache_id
        data = _minimal_value_for_schema(response_schema)
        if not isinstance(data, dict):
            data = {"value": data}
        return StructuredResult(
            data=data,
            input_tokens=max(len(system_instruction) // 4, 1),
            output_tokens=80,
            cached_tokens=120 if cache_id is not None else 0,
        )

    async def classify(
        self,
        model: str,
        text: str,
        classify_prompt: str,
    ) -> ClassifyResult:
        self.call_count_classify += 1
        self._maybe_fail()
        return ClassifyResult(
            label=self.classify_label,
            confidence=self.classify_confidence,
            raw={"mock": True},
        )


# ---------------------------------------------------------------------------
# Real transport (best-effort wrapper around google-genai)


def _to_sdk_contents(contents: list[dict[str, Any]] | str) -> list[dict[str, Any]]:
    """Convert from our internal ``[{role, content}]`` chat-message shape into
    the ``google-genai`` ``[{role, parts:[{text}]}]`` ``Content`` shape.

    google-genai uses ``model`` (not ``assistant``) for the assistant role.
    Plain strings are wrapped as a single user turn. Anything that already
    matches the SDK shape (has a ``parts`` key) is passed through.
    """
    if isinstance(contents, str):
        return [{"role": "user", "parts": [{"text": contents}]}]
    out: list[dict[str, Any]] = []
    for msg in contents:
        if not isinstance(msg, dict):
            out.append({"role": "user", "parts": [{"text": str(msg)}]})
            continue
        if "parts" in msg:
            out.append(msg)
            continue
        raw_role = str(msg.get("role", "user"))
        sdk_role = "model" if raw_role == "assistant" else raw_role
        text = msg.get("content") or msg.get("text") or ""
        out.append({"role": sdk_role, "parts": [{"text": str(text)}]})
    return out


class GoogleGenAITransport:
    """Thin wrapper over the ``google-genai`` SDK.

    SDK calls are guarded so a future SDK shape change degrades to mock-like
    behaviour rather than hard-failing the chat path. The :func:`get_transport`
    factory is the single place that decides whether to instantiate this.
    """

    def __init__(self) -> None:
        from google import genai  # noqa: WPS433  — deliberate lazy import

        settings = get_settings()
        if not settings.gemini_api_key:
            raise RuntimeError("gemini_api_key is empty; cannot init real transport")
        self._client: Any = genai.Client(api_key=settings.gemini_api_key)
        self._fallback = MockGeminiTransport()

    async def stream_text(
        self,
        model: str,
        contents: list[dict[str, Any]],
        system_instruction: str,
        cache_id: str | None,
    ) -> AsyncIterator[StreamChunk]:
        sdk_contents = _to_sdk_contents(contents)
        try:
            stream = await asyncio.to_thread(
                self._client.models.generate_content_stream,
                model=model,
                contents=sdk_contents,
                config={
                    "system_instruction": system_instruction,
                    "safety_settings": list(GEMINI_SAFETY_SETTINGS),
                    # Gemini 2.5 Flash enables "thinking" by default — those
                    # tokens count toward the output budget but are NOT included
                    # in chunk.text, which causes the visible reply to look
                    # truncated mid-sentence. Disable thinking for the kid chat
                    # path so the visible response uses the full budget. Also
                    # set a generous max_output_tokens so longer kid-friendly
                    # answers are never cut off by an implicit cap.
                    "thinking_config": {"thinking_budget": 0},
                    "max_output_tokens": 1024,
                },
            )
        except Exception as exc:
            log.warning("gemini_stream_init_failed", extra={"reason": repr(exc)})
            async for chunk in self._fallback.stream_text(
                model, contents, system_instruction, cache_id
            ):
                yield chunk
            return
        async for chunk in _wrap_sdk_stream(stream):
            yield chunk

    async def structured_output(
        self,
        model: str,
        contents: list[dict[str, Any]],
        system_instruction: str,
        response_schema: dict[str, Any],
        cache_id: str | None,
    ) -> StructuredResult:
        sdk_contents = _to_sdk_contents(contents)
        try:
            resp = await asyncio.to_thread(
                self._client.models.generate_content,
                model=model,
                contents=sdk_contents,
                config={
                    "system_instruction": system_instruction,
                    "response_mime_type": "application/json",
                    "response_schema": response_schema,
                    "safety_settings": list(GEMINI_SAFETY_SETTINGS),
                },
            )
        except Exception as exc:
            log.warning("gemini_structured_failed", extra={"reason": repr(exc)})
            return await self._fallback.structured_output(
                model, contents, system_instruction, response_schema, cache_id
            )
        return _wrap_sdk_structured(resp)

    async def classify(
        self,
        model: str,
        text: str,
        classify_prompt: str,
    ) -> ClassifyResult:
        try:
            resp = await asyncio.to_thread(
                self._client.models.generate_content,
                model=model,
                contents=[{"role": "user", "parts": [{"text": text}]}],
                config={
                    "system_instruction": classify_prompt,
                    "safety_settings": list(GEMINI_SAFETY_SETTINGS),
                },
            )
        except Exception as exc:
            log.warning("gemini_classify_failed", extra={"reason": repr(exc)})
            return await self._fallback.classify(model, text, classify_prompt)
        return _wrap_sdk_classify(resp)


async def _wrap_sdk_stream(stream: Any) -> AsyncIterator[StreamChunk]:
    """Adapt the SDK's iterator (sync or async) into our :class:`StreamChunk`."""
    iterator: Iterable[Any]
    try:
        iterator = list(stream)
    except Exception as exc:
        log.warning("gemini_stream_iter_failed", extra={"reason": repr(exc)})
        return
    last_index = len(iterator) - 1
    for index, raw in enumerate(iterator):
        text = getattr(raw, "text", None) or ""
        usage = getattr(raw, "usage_metadata", None)
        is_last = index == last_index
        yield StreamChunk(
            text=str(text),
            input_tokens=int(getattr(usage, "prompt_token_count", 0) or 0) if is_last else 0,
            output_tokens=(
                int(getattr(usage, "candidates_token_count", 0) or 0) if is_last else 0
            ),
            cached_tokens=(
                int(getattr(usage, "cached_content_token_count", 0) or 0) if is_last else 0
            ),
            finish_reason=str(getattr(raw, "finish_reason", "")) or None,
        )


def _wrap_sdk_structured(resp: Any) -> StructuredResult:
    import json as _json

    text = getattr(resp, "text", None) or "{}"
    try:
        data = _json.loads(text) if isinstance(text, str) else {}
    except _json.JSONDecodeError:
        data = {}
    if not isinstance(data, dict):
        data = {"value": data}
    usage = getattr(resp, "usage_metadata", None)
    return StructuredResult(
        data=data,
        input_tokens=int(getattr(usage, "prompt_token_count", 0) or 0),
        output_tokens=int(getattr(usage, "candidates_token_count", 0) or 0),
        cached_tokens=int(getattr(usage, "cached_content_token_count", 0) or 0),
    )


def _wrap_sdk_classify(resp: Any) -> ClassifyResult:
    text = (getattr(resp, "text", None) or "safe,0.5").strip()
    label = "safe"
    confidence = 0.5
    if "," in text:
        head, _, tail = text.partition(",")
        label = head.strip().lower() or "safe"
        try:
            confidence = float(tail.strip())
        except ValueError:
            confidence = 0.5
    else:
        label = text.strip().lower() or "safe"
    return ClassifyResult(label=label, confidence=confidence, raw={"text": text})


# ---------------------------------------------------------------------------
# Transport factory


@lru_cache(maxsize=1)
def get_transport() -> GeminiTransport:
    """Pick the real or mock transport based on settings + SDK availability."""
    settings = get_settings()
    if not settings.gemini_api_key:
        log.info("gemini_transport_mock_no_key")
        return MockGeminiTransport()
    if settings.is_test and settings.run_live_gemini != 1:
        log.info("gemini_transport_mock_test_env")
        return MockGeminiTransport()
    try:
        return GoogleGenAITransport()
    except Exception as exc:
        log.warning("gemini_transport_falling_back_to_mock", extra={"reason": repr(exc)})
        return MockGeminiTransport()


def _reset_transport_for_tests() -> None:
    """Drop the cached transport; next call rebuilds."""
    get_transport.cache_clear()


# ---------------------------------------------------------------------------
# Retry / classification helpers


def _is_retryable(exc: BaseException) -> bool:
    """Decide whether ``exc`` is a 429/503-style transient failure."""
    if isinstance(exc, asyncio.TimeoutError):
        return False
    if isinstance(exc, GeminiRateLimitError):
        return False
    for attr in ("status_code", "code", "http_status"):
        value = getattr(exc, attr, None)
        if value in (429, 503):
            return True
    msg = str(exc).lower()
    return any(token in msg for token in ("429", "503", "rate limit", "quota", "unavailable"))


def _label_to_category(label: str) -> SafetyCategory:
    try:
        return SafetyCategory(label)
    except ValueError:
        return SafetyCategory.OFF_TOPIC_DANGEROUS


# ---------------------------------------------------------------------------
# GeminiClient


class GeminiClient:
    """High-level client used by every other backend service."""

    _MODEL_KIND = {"flash", "pro"}

    def __init__(
        self,
        transport: GeminiTransport | None = None,
        cache: ContextCache | None = None,
        tracker: TokenTracker | None = None,
    ) -> None:
        self._transport: GeminiTransport = transport or get_transport()
        self._cache: ContextCache = cache or get_context_cache()
        self._tracker: TokenTracker = tracker or get_tracker()

    # ----- model + cache helpers ------------------------------------------------

    def _resolve_model(self, kind: str) -> str:
        settings = get_settings()
        if kind == "flash":
            return settings.gemini_model_flash
        if kind == "pro":
            return settings.gemini_model_pro
        raise ValueError(f"unknown model kind: {kind!r} (expected 'flash' or 'pro')")

    def _cache_id_for(
        self,
        child_session_id: str | None,
        system_prompt: str,
    ) -> str | None:
        if not child_session_id:
            return None
        ttl = get_settings().default_session_minutes * 60 + CONTEXT_CACHE_TTL_BUFFER_S
        return self._cache.get_or_create(child_session_id, system_prompt, ttl).cache_id

    # ----- low-level retry wrapper ----------------------------------------------

    async def _with_retries(
        self,
        kind: str,
        attempt_fn: Callable[[], Awaitable[T]],
    ) -> T:
        last_exc: BaseException | None = None
        for attempt in range(MAX_RETRIES + 1):
            try:
                return await attempt_fn()
            except TimeoutError:
                raise
            except Exception as exc:
                if not _is_retryable(exc):
                    raise
                last_exc = exc
                if attempt == MAX_RETRIES:
                    break
                await asyncio.sleep(BACKOFF_BASE_S * (2**attempt))
        log.warning("gemini_retries_exhausted", extra={"call_kind": kind})
        raise GeminiRateLimitError(
            f"Gemini retries exhausted for {kind}"
        ) from last_exc

    # ----- safety classification ------------------------------------------------

    async def classify_safety(self, message: str) -> SafetyResult:
        """Heuristic first; fall through to Gemini Flash if heuristic returns None."""
        verdict = heuristic_check(message)
        if verdict is not None:
            log.debug(
                "safety_heuristic_hit",
                extra={"category": verdict.category.value, "reason": verdict.reason},
            )
            return verdict
        model = get_settings().gemini_model_flash
        start = time.perf_counter()
        result = await self._transport.classify(model, message, CLASSIFY_PROMPT)
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        self._tracker.record(
            TokenCall(
                model=model,
                input_tokens=max(len(message) // 4, 1),
                output_tokens=max(len(result.label) // 4, 1),
                cached_tokens=0,
                latency_ms=elapsed_ms,
                child_session_hash=None,
                agent_type=None,
                timestamp=datetime.now(UTC),
                call_kind="classify_safety",
            )
        )
        label = result.label.strip().lower()
        category = _label_to_category(label)
        return SafetyResult(
            safe=label == SafetyCategory.SAFE.value,
            category=category,
            confidence=result.confidence,
            reason="model_classify",
        )

    # ----- chat_stream ----------------------------------------------------------

    async def chat_stream(
        self,
        system_prompt: str,
        messages: list[ChatMessage],
        model: str = "flash",
        child_session_id: str | None = None,
        agent_type: str | None = None,
    ) -> AsyncIterator[str]:
        """Stream tokens of the agent's reply (after pre + post safety filters)."""
        last_user = next(
            (m.content for m in reversed(messages) if m.role == "user"),
            "",
        )
        if last_user:
            pre = await self.classify_safety(last_user)
            if not pre.safe:
                log.info(
                    "chat_stream_blocked_input",
                    extra={
                        "category": pre.category.value,
                        "child_session_hash": _opt_hash(child_session_id),
                        "agent_type": agent_type,
                    },
                )
                yield get_canned_redirect(pre.category)
                return
        async for chunk_text in self._stream_with_post_filter(
            system_prompt=system_prompt,
            messages=messages,
            model_kind=model,
            child_session_id=child_session_id,
            agent_type=agent_type,
        ):
            yield chunk_text

    async def _stream_with_post_filter(
        self,
        system_prompt: str,
        messages: list[ChatMessage],
        model_kind: str,
        child_session_id: str | None,
        agent_type: str | None,
    ) -> AsyncIterator[str]:
        """Run the model up to ``MAX_REGEN_ATTEMPTS + 1`` times until output is safe."""
        model_name = self._resolve_model(model_kind)
        contents = [{"role": m.role, "content": m.content} for m in messages]
        suffix = ""
        for regen_attempt in range(MAX_REGEN_ATTEMPTS + 1):
            sys_prompt = system_prompt + suffix
            cache_id = self._cache_id_for(child_session_id, sys_prompt)
            chunks = await self._collect_stream(
                model_name=model_name,
                contents=contents,
                system_prompt=sys_prompt,
                cache_id=cache_id,
                child_session_id=child_session_id,
                agent_type=agent_type,
            )
            full_text = "".join(c.text for c in chunks)
            verdict = (
                await self.classify_safety(full_text)
                if full_text
                else SafetyResult(safe=True, category=SafetyCategory.SAFE, confidence=1.0)
            )
            if verdict.safe:
                for chunk in chunks:
                    yield chunk.text
                return
            log.warning(
                "chat_stream_unsafe_output",
                extra={
                    "category": verdict.category.value,
                    "regen_attempt": regen_attempt,
                    "child_session_hash": _opt_hash(child_session_id),
                    "agent_type": agent_type,
                },
            )
            suffix = "\n\nCRITICAL: respond using only the safest framing."
        log.warning(
            "chat_stream_regen_exhausted",
            extra={
                "child_session_hash": _opt_hash(child_session_id),
                "agent_type": agent_type,
            },
        )
        yield GENERIC_SAFE_RESPONSE

    async def _collect_stream(
        self,
        model_name: str,
        contents: list[dict[str, Any]],
        system_prompt: str,
        cache_id: str | None,
        child_session_id: str | None,
        agent_type: str | None,
    ) -> list[StreamChunk]:
        async def _consume() -> list[StreamChunk]:
            buf: list[StreamChunk] = []
            async for chunk in self._transport.stream_text(
                model_name, contents, system_prompt, cache_id
            ):
                buf.append(chunk)
            return buf

        async def _attempt() -> list[StreamChunk]:
            return await asyncio.wait_for(_consume(), timeout=CHAT_TIMEOUT_S)

        start = time.perf_counter()
        chunks = await self._with_retries("chat_stream", _attempt)
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        final = chunks[-1] if chunks else StreamChunk(text="")
        self._tracker.record(
            TokenCall(
                model=model_name,
                input_tokens=final.input_tokens,
                output_tokens=final.output_tokens,
                cached_tokens=final.cached_tokens,
                latency_ms=elapsed_ms,
                child_session_hash=_opt_hash(child_session_id),
                agent_type=agent_type,
                timestamp=datetime.now(UTC),
                call_kind="chat_stream",
            )
        )
        return chunks

    # ----- compile / lint -------------------------------------------------------

    async def compile(
        self,
        system_prompt: str,
        transcript: str,
        response_schema: dict[str, Any],
        model: str = "pro",
        child_session_id: str | None = None,
    ) -> dict[str, Any]:
        """Non-streaming structured output. Used by Wiki Compiler."""
        return await self._structured_call(
            system_prompt=system_prompt,
            user_text=transcript,
            response_schema=response_schema,
            model_kind=model,
            child_session_id=child_session_id,
            kind="compile",
        )

    async def lint(
        self,
        system_prompt: str,
        wiki_pages: dict[str, str],
        model: str = "pro",
        child_session_id: str | None = None,
    ) -> dict[str, Any]:
        """Non-streaming structured output. Used by Wiki Linter."""
        import json as _json

        transcript = _json.dumps(wiki_pages, separators=(",", ":"))
        schema: dict[str, Any] = {
            "type": "object",
            "properties": {
                "issues": {"type": "array", "items": {"type": "object"}},
                "summary": {"type": "string"},
            },
        }
        return await self._structured_call(
            system_prompt=system_prompt,
            user_text=transcript,
            response_schema=schema,
            model_kind=model,
            child_session_id=child_session_id,
            kind="lint",
        )

    async def _structured_call(
        self,
        system_prompt: str,
        user_text: str,
        response_schema: dict[str, Any],
        model_kind: str,
        child_session_id: str | None,
        kind: str,
    ) -> dict[str, Any]:
        model_name = self._resolve_model(model_kind)
        cache_id = self._cache_id_for(child_session_id, system_prompt)
        contents: list[dict[str, Any]] = [{"role": "user", "content": user_text}]

        async def _attempt() -> StructuredResult:
            return await asyncio.wait_for(
                self._transport.structured_output(
                    model_name, contents, system_prompt, response_schema, cache_id
                ),
                timeout=COMPILE_TIMEOUT_S,
            )

        start = time.perf_counter()
        result = await self._with_retries(kind, _attempt)
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        self._tracker.record(
            TokenCall(
                model=model_name,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                cached_tokens=result.cached_tokens,
                latency_ms=elapsed_ms,
                child_session_hash=_opt_hash(child_session_id),
                agent_type=None,
                timestamp=datetime.now(UTC),
                call_kind=kind,
            )
        )
        return result.data


# ---------------------------------------------------------------------------
# Helpers + singleton


def _opt_hash(value: str | None) -> str | None:
    return hash_id(value) if value else None


@lru_cache(maxsize=1)
def get_client() -> GeminiClient:
    """Return the process-wide :class:`GeminiClient` singleton."""
    return GeminiClient()


def _reset_client_for_tests() -> None:
    """Drop the cached client; next call rebuilds."""
    get_client.cache_clear()
