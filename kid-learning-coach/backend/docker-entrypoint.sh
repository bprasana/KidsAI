#!/usr/bin/env sh
# ============================================================================
# Kid Learning Coach — backend production entrypoint
# ============================================================================
# Responsibilities:
#   1. Wait for ${DATABASE_URL} (asyncpg URL) to accept TCP connections.
#   2. Run `alembic upgrade head` once (idempotent — no-op if up to date).
#   3. exec the supplied CMD (uvicorn).
#
# Uses `python -c "..."` for the wait loop so we don't have to install
# `nc` / `psql` / `wait-for-it` in the runtime image. We only parse the
# host + port from the URL — we never connect to Postgres protocol-level
# at this stage.
# ============================================================================

set -eu

# --- 1. Wait for the database TCP socket ------------------------------------

DB_URL="${DATABASE_URL:-${ALEMBIC_DATABASE_URL:-}}"
if [ -z "${DB_URL}" ]; then
    echo "[entrypoint] WARN: neither DATABASE_URL nor ALEMBIC_DATABASE_URL is set; skipping wait" >&2
else
    MAX_WAIT_SECONDS="${DB_WAIT_TIMEOUT:-60}"
    echo "[entrypoint] waiting up to ${MAX_WAIT_SECONDS}s for database TCP socket"
    python - <<'PY' "${DB_URL}" "${MAX_WAIT_SECONDS}"
import socket
import sys
import time
from urllib.parse import urlparse

raw = sys.argv[1]
deadline = time.monotonic() + float(sys.argv[2])

# Strip any SQLAlchemy `+driver` suffix (asyncpg / psycopg2) before urlparse.
scheme, _, rest = raw.partition("://")
clean_scheme = scheme.split("+", 1)[0]
parsed = urlparse(f"{clean_scheme}://{rest}")
host = parsed.hostname or "localhost"
port = parsed.port or 5432

last_err = None
while time.monotonic() < deadline:
    try:
        with socket.create_connection((host, port), timeout=2):
            print(f"[entrypoint] database reachable at {host}:{port}")
            sys.exit(0)
    except OSError as exc:
        last_err = exc
        time.sleep(1)

print(f"[entrypoint] ERROR: database {host}:{port} unreachable after timeout: {last_err}", file=sys.stderr)
sys.exit(1)
PY
fi

# --- 2. Run migrations (idempotent) -----------------------------------------

if [ "${RUN_MIGRATIONS_ON_START:-1}" = "1" ]; then
    # Alembic uses ALEMBIC_DATABASE_URL via alembic/env.py; fall back to
    # DATABASE_URL with the asyncpg dialect stripped if the operator did
    # not set ALEMBIC_DATABASE_URL.
    if [ -z "${ALEMBIC_DATABASE_URL:-}" ] && [ -n "${DATABASE_URL:-}" ]; then
        export ALEMBIC_DATABASE_URL="$(printf '%s' "${DATABASE_URL}" | sed 's|+asyncpg||')"
    fi
    echo "[entrypoint] running alembic upgrade head"
    alembic upgrade head
else
    echo "[entrypoint] RUN_MIGRATIONS_ON_START=0 — skipping alembic"
fi

# --- 3. Exec the CMD --------------------------------------------------------

# Allow uvicorn worker count to be tuned via env without rebuilding the image.
# When the supplied CMD already has --workers, we pass it through unchanged;
# otherwise we append --workers ${UVICORN_WORKERS:-2}.
if [ "$#" -eq 0 ]; then
    set -- uvicorn main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips=*
fi

case " $* " in
    *" --workers "*) ;;
    *) set -- "$@" --workers "${UVICORN_WORKERS:-2}" ;;
esac

echo "[entrypoint] exec: $*"
exec "$@"
