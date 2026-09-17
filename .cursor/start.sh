#!/usr/bin/env bash
# Cloud Agent per-boot startup for Kid Learning Coach.
# Brings PostgreSQL back up (data dir persists in the snapshot) and reconciles
# migrations. Idempotent and returns promptly; the app servers run as terminals.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_DIR="$REPO_ROOT/kid-learning-coach"
PG_VER=16

echo "==> Starting PostgreSQL cluster $PG_VER/main"
sudo pg_ctlcluster "$PG_VER" main start 2>/dev/null || true
for _ in $(seq 1 30); do
  if sudo -u postgres pg_isready -q; then break; fi
  sleep 1
done

# Ensure role/database exist even on a cold data dir.
sudo -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='klc'" | grep -q 1 \
  || sudo -u postgres psql -c "CREATE ROLE klc LOGIN PASSWORD 'klc';"
sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='klc'" | grep -q 1 \
  || sudo -u postgres psql -c "CREATE DATABASE klc OWNER klc;"

echo "==> Applying database migrations"
cd "$APP_DIR/backend"
# shellcheck disable=SC1091
source .venv/bin/activate
alembic upgrade head || true
deactivate

echo "==> Startup complete (backend + frontend run as terminals)."
