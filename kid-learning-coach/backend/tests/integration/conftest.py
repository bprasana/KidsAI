"""Fixtures for TA-2 integration tests.

These tests exercise real cross-service flows against a real Postgres
instance (the docker-compose ``postgres-test`` service on :5433). Gemini
and email are still mocked so the suite never makes external calls.

If postgres-test is not reachable, every test in this directory skips
cleanly with a helpful message. Collection always succeeds — the tests
themselves are valuable as a spec even when the database isn't running.

Spin up the test database with::

    docker compose -f docker-compose.test.yml up -d
"""

from __future__ import annotations

import os

# Phase 9 follow-up — integration tests rely on the dev-only /dev/last-otp +
# /dev/fast-forward routes (mounted by main.py only when ``settings.is_test``).
# Force ENV=test BEFORE any backend imports so the cached Settings sees it.
# Use unconditional assignment because docker-compose's ``env_file: .env``
# preloads ENV=dev into the container; ``setdefault`` would no-op there.
os.environ["ENV"] = "test"

import socket  # noqa: E402
import uuid  # noqa: E402
from collections.abc import AsyncIterator, Iterator  # noqa: E402
from datetime import UTC, datetime, timedelta  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool  # noqa: E402

# ---------------------------------------------------------------------------
# Postgres-test connection details (docker-compose.test.yml).
#
# Host-side runs default to 127.0.0.1:5433 (the published port). Inside the
# backend container ``klc-postgres-test:5432`` is the right address, so we
# allow ``KLC_TEST_PG_HOST`` / ``KLC_TEST_PG_PORT`` overrides (Phase 9
# follow-up — lets ``docker compose exec backend pytest`` work without a
# host Python install).

PG_HOST = os.environ.get("KLC_TEST_PG_HOST", "127.0.0.1")
PG_PORT = int(os.environ.get("KLC_TEST_PG_PORT", "5433"))
PG_USER = "klc"
PG_PASS = "klc"  # noqa: S105 — local-only test db, never deployed
PG_DB = "klc_test"

SYNC_URL = f"postgresql://{PG_USER}:{PG_PASS}@{PG_HOST}:{PG_PORT}/{PG_DB}"
ASYNC_URL = f"postgresql+asyncpg://{PG_USER}:{PG_PASS}@{PG_HOST}:{PG_PORT}/{PG_DB}"

# Order matters for TRUNCATE ... CASCADE — children before parents, etc.
ALL_TABLES: tuple[str, ...] = (
    "audit_log",
    "kid_access_grants",
    "child_sessions",
    "parent_sessions",
    "otp_challenges",
    "devices",
    "children",
    "parents",
)

SKIP_MSG = (
    f"postgres-test not reachable on :{PG_PORT} — "
    "start `docker compose -f docker-compose.test.yml up -d`"
)


# ---------------------------------------------------------------------------
# Reachability + alembic helpers


def _postgres_reachable() -> bool:
    """Best-effort TCP probe so collection can skip without psycopg/asyncpg."""
    try:
        with socket.create_connection((PG_HOST, PG_PORT), timeout=1.0):
            return True
    except OSError:
        return False


def _run_alembic_upgrade(database_url: str) -> None:
    """Run ``alembic upgrade head`` against ``database_url`` via the Python API.

    Avoids shelling out so the test suite has no implicit ``alembic`` PATH
    dependency. Resolves ``alembic.ini`` and ``script_location`` to absolute
    paths because pytest may run from any working directory.
    """
    from alembic.config import Config

    from alembic import command

    backend_dir = Path(__file__).resolve().parent.parent.parent
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    # The env.py also reads ALEMBIC_DATABASE_URL — keep them in sync.
    os.environ["ALEMBIC_DATABASE_URL"] = database_url
    command.upgrade(cfg, "head")


# ---------------------------------------------------------------------------
# pg_engine — module-scoped real-postgres engine + alembic upgrade


@pytest.fixture(scope="module")
def pg_engine() -> Iterator[Any]:
    """Async engine pointed at postgres-test on :5433.

    Skips the whole module if the database is unreachable. Runs
    ``alembic upgrade head`` once, then yields the engine. NullPool means
    each session opens a fresh asyncpg connection in the caller's event
    loop, which keeps TestClient-based and pytest-asyncio tests happy
    without sharing connections across loops.
    """
    if not _postgres_reachable():
        pytest.skip(SKIP_MSG, allow_module_level=False)
    _run_alembic_upgrade(SYNC_URL)
    engine = create_async_engine(ASYNC_URL, poolclass=NullPool, future=True)
    yield engine
    # NullPool closes connections eagerly; no async dispose needed for tests.


# ---------------------------------------------------------------------------
# Truncate-between-tests so every test starts from an empty schema


@pytest_asyncio.fixture(autouse=True)
async def _truncate_tables(pg_engine: Any) -> AsyncIterator[None]:
    """Wipe every domain table between tests. Schema stays intact."""
    yield
    sql = (
        f"TRUNCATE TABLE {', '.join(ALL_TABLES)} RESTART IDENTITY CASCADE"
    )
    async with pg_engine.begin() as conn:
        await conn.execute(text(sql))


# ---------------------------------------------------------------------------
# pg_session — function-scoped AsyncSession yielded straight from pg_engine


@pytest_asyncio.fixture
async def pg_session(pg_engine: Any) -> AsyncIterator[AsyncSession]:
    """Yield a fresh :class:`AsyncSession` bound to ``pg_engine``."""
    factory = async_sessionmaker(pg_engine, expire_on_commit=False, class_=AsyncSession)
    async with factory() as session:
        yield session


# ---------------------------------------------------------------------------
# app_with_pg — the FastAPI app with ``get_db`` overridden to use pg_engine


@pytest.fixture(scope="module")
def app_with_pg(pg_engine: Any) -> Iterator[Any]:
    """Module-scoped FastAPI app whose ``get_db`` yields sessions from pg_engine."""
    from main import app
    from utils.db import get_db

    factory = async_sessionmaker(pg_engine, expire_on_commit=False, class_=AsyncSession)

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = override_get_db
    yield app
    app.dependency_overrides.pop(get_db, None)


# ---------------------------------------------------------------------------
# Singleton/state resets shared by the client + mock fixtures


def _reset_runtime_singletons() -> None:
    """Drop all process-global state that would leak across tests."""
    from services import gemini_client as gc
    from services import orchestrator
    from services.agent_router import _reset_caches_for_tests as reset_prompt_cache
    from services.email_service import reset_email_provider
    from services.ephemeral_store import get_ephemeral_store
    from services.live_session_bus import get_live_bus

    orchestrator._reset_for_tests()
    gc._reset_client_for_tests()
    gc._reset_transport_for_tests()
    reset_email_provider()
    reset_prompt_cache()
    store = get_ephemeral_store()
    for sid in list(store._sessions.keys()):
        store.purge_session(sid)
    bus = get_live_bus()
    bus._channels.clear()


# ---------------------------------------------------------------------------
# client — function-scoped TestClient with a tmp data_dir + clean singletons


@pytest.fixture
def client(
    app_with_pg: Any, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[TestClient]:
    """Wrap ``app_with_pg`` in a :class:`TestClient`, reset singletons, tmp data dir.

    The settings ``data_dir`` is repointed to a per-test temp directory so
    encrypted wiki files don't pollute the repo's ``data/`` directory.
    """
    from utils.config import get_settings

    _reset_runtime_singletons()
    settings = get_settings()
    original_data_dir = settings.data_dir
    settings.data_dir = str(tmp_path_factory.mktemp("klc_data"))
    with TestClient(app_with_pg) as test_client:
        yield test_client
    settings.data_dir = original_data_dir
    _reset_runtime_singletons()


# ---------------------------------------------------------------------------
# mock_gemini — configurable MockGeminiTransport with subject + compile hooks


class IntegrationMockGeminiTransport:
    """Test seam wrapping :class:`MockGeminiTransport` with extra knobs.

    Public attributes the tests can flip:

    - ``canned_response``        default streamed text
    - ``response_queue``         pop-left-to-right text overrides for streaming
    - ``compile_result``         dict returned by ``structured_output`` (or
                                 ``None`` to fall through to the schema-min
                                 default produced by the mock)
    - ``classify_safety_label``  shape the safety verdict (``safe`` / category)
    - ``subject_label``          shape the subject classifier
    """

    def __init__(self) -> None:
        from services.gemini_client import MockGeminiTransport

        self._inner = MockGeminiTransport()
        self.compile_result: dict[str, Any] | None = None
        self.classify_safety_label: str = "safe"
        self.classify_safety_confidence: float = 0.97
        self.subject_label: str = "chitchat"

    # ----- configurable text streaming ------------------------------------

    @property
    def canned_response(self) -> str:
        return self._inner.canned_response

    @canned_response.setter
    def canned_response(self, value: str) -> None:
        self._inner.canned_response = value

    @property
    def response_queue(self) -> list[str]:
        return self._inner.response_queue

    # ----- counters delegated ---------------------------------------------

    @property
    def call_count_stream(self) -> int:
        return self._inner.call_count_stream

    @property
    def call_count_classify(self) -> int:
        return self._inner.call_count_classify

    @property
    def call_count_structured(self) -> int:
        return self._inner.call_count_structured

    @property
    def last_cache_id(self) -> str | None:
        return self._inner.last_cache_id

    # ----- transport methods ----------------------------------------------

    def stream_text(
        self,
        model: str,
        contents: list[dict[str, Any]],
        system_instruction: str,
        cache_id: str | None,
    ) -> Any:
        return self._inner.stream_text(model, contents, system_instruction, cache_id)

    async def structured_output(
        self,
        model: str,
        contents: list[dict[str, Any]],
        system_instruction: str,
        response_schema: dict[str, Any],
        cache_id: str | None,
    ) -> Any:
        from services.gemini_client import StructuredResult

        # bump the inner counter so call_count_structured stays accurate
        self._inner.call_count_structured += 1
        if self.compile_result is not None:
            return StructuredResult(
                data=dict(self.compile_result),
                input_tokens=max(len(system_instruction) // 4, 1),
                output_tokens=120,
                cached_tokens=0,
            )
        # Fallback to the schema-derived default on the inner mock.
        # We already incremented the counter; call inner without re-incrementing.
        self._inner.call_count_structured -= 1
        return await self._inner.structured_output(
            model, contents, system_instruction, response_schema, cache_id
        )

    async def classify(
        self,
        model: str,
        text: str,
        classify_prompt: str,
    ) -> Any:
        from services.gemini_client import ClassifyResult

        self._inner.call_count_classify += 1
        if "Classify the subject" in classify_prompt:
            return ClassifyResult(label=self.subject_label, confidence=0.9)
        return ClassifyResult(
            label=self.classify_safety_label,
            confidence=self.classify_safety_confidence,
        )


@pytest.fixture
def mock_gemini(monkeypatch: pytest.MonkeyPatch) -> IntegrationMockGeminiTransport:
    """Replace ``services.gemini_client.get_transport`` with a configurable mock.

    Both ``services.gemini_client`` and ``services.orchestrator`` resolve the
    transport via their own module-level ``get_transport`` reference, so we
    patch both. The cached ``GeminiClient`` singleton is reset so it picks
    up the new transport on next call.
    """
    from services import gemini_client as gc
    from services import orchestrator

    fake = IntegrationMockGeminiTransport()
    monkeypatch.setattr(gc, "get_transport", lambda: fake)
    monkeypatch.setattr(orchestrator, "get_transport", lambda: fake)
    gc._reset_client_for_tests()
    return fake


# ---------------------------------------------------------------------------
# mock_email — installs a LocalCaptureProvider as the process singleton


@pytest.fixture
def mock_email(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Install a fresh :class:`LocalCaptureProvider` as the email singleton.

    Setting ``services.email_service._singleton`` works regardless of which
    callsite (auth_routes, dev_routes, alert_service) imported the module —
    they all defer to the singleton via :func:`get_email_provider`.
    """
    from services import email_service

    cap = email_service.LocalCaptureProvider()
    monkeypatch.setattr(email_service, "_singleton", cap)
    return cap


# ---------------------------------------------------------------------------
# Helpers + fixtures for tests that need a primed child session


def _new_ck() -> bytes:
    """Generate a 32-byte random child key for tests."""
    return os.urandom(32)


async def force_session_end(
    pg_engine: Any, child_session_id: str, reason: str = "client_close"
) -> None:
    """Idempotently drive ``orchestrator.on_session_end`` to completion.

    The :class:`TestClient` WebSocket teardown sometimes cancels the server
    task while ``on_session_end`` is awaiting ``db.commit()``, which leaves
    the :class:`EphemeralStore` and ``_SESSIONS`` populated and the
    ``child_sessions`` row's ``ended_at`` ``NULL``. Re-firing
    ``on_session_end`` from a fresh ``AsyncSession`` is safe:

    - if the original run already finished, ``_SESSIONS`` is empty and the
      function returns at the very first check;
    - if it was cancelled mid-flight, the second run completes the DB
      update (``ended_at``/``end_reason`` are still ``NULL``), purges the
      store, and pops ``_SESSIONS``;
    - the wiki compiler honours its on-disk ``compile_marker`` so it never
      re-runs Gemini for the same session.
    """
    from services import orchestrator

    factory = async_sessionmaker(pg_engine, expire_on_commit=False, class_=AsyncSession)
    async with factory() as db:
        await orchestrator.on_session_end(child_session_id, reason, db)


@pytest_asyncio.fixture
async def primed_child_session(
    pg_engine: Any, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[dict[str, Any]]:
    """Insert a parent + child + active grant + child_session row.

    Returns a dict with ``parent_id``, ``child_id``, ``child_session_id``,
    ``child_jwt``, ``parent_jwt``, ``child_key`` (plaintext CK) and
    ``ends_at``. Also monkeypatches
    :func:`services.orchestrator._open_active_grant_ck` to return the
    plaintext CK so tests don't need a real KEK-wrapped grant.
    """
    from models.db_models import (
        Child,
        ChildSession,
        KidAccessGrant,
        Parent,
        ParentSession,
    )
    from services import orchestrator
    from utils.config import get_settings
    from utils.jwt_helpers import issue_child_jwt, issue_parent_jwt

    plaintext_ck = _new_ck()
    factory = async_sessionmaker(pg_engine, expire_on_commit=False, class_=AsyncSession)
    settings = get_settings()
    async with factory() as db:
        parent = Parent(
            email_hash="a" * 64,
            kdf_salt=b"\x01" * 16,
            kdf_iterations=600_000,
            wrapped_master_key=b"WMK_PLACEHOLDER",
            wrapped_master_key_nonce=b"\x00" * 12,
        )
        db.add(parent)
        await db.flush()
        child = Child(
            parent_id=parent.id,
            wrapped_child_key_mk=b"WCK_PLACEHOLDER",
            wrapped_child_key_mk_nonce=b"\x00" * 12,
            link_token_nonce=uuid.uuid4().hex + uuid.uuid4().hex[:32],
            session_minutes=30,
        )
        db.add(child)
        await db.flush()
        grant = KidAccessGrant(
            child_id=child.id,
            wrapped_child_key_kek=b"\x00" * 48,
            wrapped_child_key_kek_nonce=b"\x00" * 12,
            kek_version=1,
            expires_at=datetime.now(UTC) + timedelta(days=30),
        )
        db.add(grant)

        cs_id = uuid.uuid4()
        ends_at = datetime.now(UTC) + timedelta(minutes=30)
        cs_jti = uuid.uuid4().hex
        cs = ChildSession(
            id=cs_id,
            child_id=child.id,
            jwt_jti=cs_jti,
            ends_at=ends_at,
        )
        db.add(cs)

        # Issue a parent session for tests that need a parent JWT (test_04).
        ps_jti = uuid.uuid4().hex
        ps = ParentSession(
            parent_id=parent.id,
            jwt_jti=ps_jti,
            expires_at=datetime.now(UTC) + timedelta(hours=settings.jwt_ttl_hours),
        )
        db.add(ps)

        await db.commit()

        child_jwt, _ = issue_child_jwt(
            str(child.id), str(cs_id), jti=cs_jti, ttl_minutes=30
        )
        parent_jwt, _ = issue_parent_jwt(
            str(parent.id), jti=ps_jti, ttl_hours=settings.jwt_ttl_hours
        )
        parent_id = parent.id
        child_id_val = child.id

    async def _fake_open_grant(_cid: uuid.UUID, _db: AsyncSession) -> bytes:
        return plaintext_ck

    monkeypatch.setattr(orchestrator, "_open_active_grant_ck", _fake_open_grant)

    yield {
        "parent_id": str(parent_id),
        "child_id": str(child_id_val),
        "child_session_id": str(cs_id),
        "child_jwt": child_jwt,
        "parent_jwt": parent_jwt,
        "child_key": plaintext_ck,
        "ends_at": ends_at,
    }
