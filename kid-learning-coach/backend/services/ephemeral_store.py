"""In-memory plaintext store for the lifetime of a child session.

This module holds *decrypted* material (Child Keys, wiki page text, etc.)
keyed first by ``session_id`` then by a string field name. It is deliberately
process-local: nothing here ever touches disk, network, or another process.

Defense-in-depth memory hygiene
-------------------------------
Bytes are stored inside ``bytearray`` so :meth:`EphemeralStore.purge_session`
can zero the underlying buffer in place. Strings are encoded to UTF-8 and
held in a ``bytearray`` for the same reason. CPython does not guarantee that
no copies leak (interned strings, GC, swap), so this is best-effort -- it
materially reduces the window of plaintext-in-RAM exposure but it is not a
substitute for OS-level memory protections.

Auto-expiry
-----------
Every public ``put``/``get``/``keys`` call first runs :meth:`purge_expired`.
The default TTL is::

    settings.default_session_minutes * 60 + settings.ephemeral_ttl_seconds_buffer

(30 min + 60 s for the MVP defaults.)
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from utils.config import get_settings
from utils.logger import get_logger, hash_id

logger = get_logger(__name__)


@dataclass
class _Entry:
    """Single value held in the store. ``storage`` is mutable so we can zero it."""

    storage: bytearray
    is_str: bool
    expires_at: float  # ``time.monotonic`` instant


def _default_ttl_seconds() -> int:
    """Total session-lifetime TTL, including the post-session buffer."""
    settings = get_settings()
    return settings.default_session_minutes * 60 + settings.ephemeral_ttl_seconds_buffer


def _zero(buf: bytearray) -> None:
    """Overwrite every byte of ``buf`` in place with 0."""
    for index in range(len(buf)):
        buf[index] = 0


class EphemeralStore:
    """Per-process, session-scoped store of decrypted bytes/strings."""

    def __init__(self) -> None:
        self._sessions: dict[str, dict[str, _Entry]] = {}

    def put(
        self,
        session_id: str,
        key: str,
        value: bytes | str,
        ttl_s: int | None = None,
    ) -> None:
        """Insert ``value`` under ``(session_id, key)``.

        If a value already exists at that slot, its underlying bytearray is
        zeroed before being replaced. ``ttl_s`` falls back to the
        session-lifetime default.
        """
        self.purge_expired()
        if isinstance(value, str):
            storage = bytearray(value.encode("utf-8"))
            is_str = True
        else:
            storage = bytearray(value)
            is_str = False
        ttl = ttl_s if ttl_s is not None else _default_ttl_seconds()
        expires_at = time.monotonic() + ttl
        session = self._sessions.setdefault(session_id, {})
        previous = session.get(key)
        if previous is not None:
            _zero(previous.storage)
        session[key] = _Entry(storage=storage, is_str=is_str, expires_at=expires_at)
        logger.debug(
            "ephemeral_put",
            extra={
                "op": "ephemeral_put",
                "session_hash": hash_id(session_id),
                "field_hash": hash_id(key),
                "size": len(storage),
                "ttl_s": ttl,
            },
        )

    def get(self, session_id: str, key: str) -> bytes | str | None:
        """Return the stored value, or ``None`` if absent or expired."""
        self.purge_expired()
        session = self._sessions.get(session_id)
        if session is None:
            return None
        entry = session.get(key)
        if entry is None:
            return None
        if entry.is_str:
            return entry.storage.decode("utf-8")
        return bytes(entry.storage)

    def keys(self, session_id: str) -> list[str]:
        """Return the (currently-live) field names stored for ``session_id``."""
        self.purge_expired()
        session = self._sessions.get(session_id)
        if session is None:
            return []
        return list(session.keys())

    def purge_session(self, session_id: str) -> None:
        """Zero every value for ``session_id`` and drop the session."""
        session = self._sessions.pop(session_id, None)
        if session is None:
            return
        for entry in session.values():
            _zero(entry.storage)
        logger.debug(
            "ephemeral_purge_session",
            extra={
                "op": "ephemeral_purge_session",
                "session_hash": hash_id(session_id),
                "count": len(session),
            },
        )

    def purge_expired(self) -> int:
        """Drop and zero all entries past their TTL. Returns count purged."""
        now = time.monotonic()
        purged = 0
        for session_id in list(self._sessions.keys()):
            session = self._sessions[session_id]
            for key in list(session.keys()):
                if session[key].expires_at <= now:
                    _zero(session[key].storage)
                    del session[key]
                    purged += 1
            if not session:
                del self._sessions[session_id]
        if purged:
            logger.debug(
                "ephemeral_purge_expired",
                extra={"op": "ephemeral_purge_expired", "count": purged},
            )
        return purged

    def __del__(self) -> None:
        # Best-effort finalizer. May run during interpreter shutdown when
        # logging / dependencies are partially torn down -- swallow.
        try:
            for session_id in list(self._sessions.keys()):
                self.purge_session(session_id)
        except Exception:  # noqa: BLE001
            pass


_store: EphemeralStore | None = None


def get_ephemeral_store() -> EphemeralStore:
    """Return the process-wide :class:`EphemeralStore` singleton."""
    global _store
    if _store is None:
        _store = EphemeralStore()
    return _store
