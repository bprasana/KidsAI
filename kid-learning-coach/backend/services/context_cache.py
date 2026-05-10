"""Per-session context cache for the Gemini layer.

A *cached context* is a stable handle that lets the Gemini SDK reuse a
previously uploaded system prompt + safety rules + agent prompt across all
turns in a single child session. The actual SDK-side cache plumbing lives
in :mod:`services.gemini_client` (it depends on whether the installed
``google-genai`` SDK exposes a ``client.caches`` API). What this module
guarantees, regardless of the SDK:

- the same ``(child_session_id, system_prompt)`` returns the same
  ``cache_id`` until the entry expires or is invalidated;
- expiry produces a brand-new ``cache_id`` on the next ``get_or_create``;
- hit / miss counters power the "cache effectiveness" telemetry in the
  parent dashboard.

The cache is in-process only — the Gemini API holds its own copy keyed by
the cache_id we send.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache

from utils.logger import get_logger

log = get_logger(__name__)

__all__ = [
    "CachedContext",
    "ContextCache",
    "get_context_cache",
]


@dataclass(frozen=True)
class CachedContext:
    """One cached system-prompt entry tied to a single child session."""

    cache_id: str
    child_session_id: str
    system_prompt_hash: str
    created_at: datetime
    expires_at: datetime


def _hash_prompt(system_prompt: str) -> str:
    return hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(UTC)


class ContextCache:
    """In-process LRU-ish cache keyed by ``child_session_id``.

    Thread-safe: a single :class:`threading.Lock` guards the dict. The
    expected hot path is one cache lookup per chat turn, so a coarse lock
    is fine.
    """

    def __init__(self) -> None:
        self._entries: dict[str, CachedContext] = {}
        self._lock = threading.Lock()
        self._hits = 0
        self._misses = 0

    def get_or_create(
        self,
        child_session_id: str,
        system_prompt: str,
        ttl_seconds: int,
    ) -> CachedContext:
        """Return the cached entry, or mint a new one if absent / expired.

        ``ttl_seconds`` is honoured at lookup time; we don't run a sweeper.
        """
        prompt_hash = _hash_prompt(system_prompt)
        now = _now()
        with self._lock:
            existing = self._entries.get(child_session_id)
            if (
                existing is not None
                and existing.system_prompt_hash == prompt_hash
                and existing.expires_at > now
            ):
                self._hits += 1
                log.debug(
                    "context_cache_hit",
                    extra={"cache_id": existing.cache_id},
                )
                return existing
            self._misses += 1
            entry = CachedContext(
                cache_id=f"ctx_{secrets.token_hex(12)}",
                child_session_id=child_session_id,
                system_prompt_hash=prompt_hash,
                created_at=now,
                expires_at=now + timedelta(seconds=ttl_seconds),
            )
            self._entries[child_session_id] = entry
            log.info(
                "context_cache_miss",
                extra={
                    "cache_id": entry.cache_id,
                    "ttl_s": ttl_seconds,
                },
            )
            return entry

    def invalidate(self, child_session_id: str) -> None:
        """Drop the entry for ``child_session_id``. No-op if not present."""
        with self._lock:
            self._entries.pop(child_session_id, None)

    def hits(self) -> int:
        """Total cache hits since process start (or last :meth:`reset`)."""
        with self._lock:
            return self._hits

    def misses(self) -> int:
        """Total cache misses (and hence Gemini-side cache creations)."""
        with self._lock:
            return self._misses

    def reset(self) -> None:
        """Drop all entries + zero the counters. Tests use this."""
        with self._lock:
            self._entries.clear()
            self._hits = 0
            self._misses = 0


@lru_cache(maxsize=1)
def get_context_cache() -> ContextCache:
    """Return the process-wide :class:`ContextCache` singleton."""
    return ContextCache()


def _reset_context_cache_for_tests() -> None:
    """Drop the cached singleton; next call rebuilds."""
    get_context_cache.cache_clear()
