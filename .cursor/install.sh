#!/usr/bin/env bash
# Cloud Agent install for Kid Learning Coach.
# Idempotent: safe to run repeatedly and against a warm/snapshot filesystem.
# Runs natively (no Docker): PostgreSQL 16 + Python venv + Node deps.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_DIR="$REPO_ROOT/kid-learning-coach"
PG_VER=16

echo "==> [1/6] System packages (postgresql-$PG_VER, python venv, build tools)"
export DEBIAN_FRONTEND=noninteractive
sudo apt-get update -qq
sudo apt-get install -y -qq \
  "postgresql-$PG_VER" "postgresql-client-$PG_VER" libpq-dev \
  python3-venv python3-dev build-essential

echo "==> [2/6] Start PostgreSQL cluster and ensure klc role/database"
sudo pg_ctlcluster "$PG_VER" main start 2>/dev/null || true
for _ in $(seq 1 30); do
  if sudo -u postgres pg_isready -q; then break; fi
  sleep 1
done
sudo -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='klc'" | grep -q 1 \
  || sudo -u postgres psql -c "CREATE ROLE klc LOGIN PASSWORD 'klc';"
sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='klc'" | grep -q 1 \
  || sudo -u postgres psql -c "CREATE DATABASE klc OWNER klc;"

echo "==> [3/6] Generate .env with runtime secrets (mock Gemini/SMTP)"
cd "$APP_DIR"
[ -f .env ] || cp .env.example .env
python3 - "$APP_DIR/.env" <<'PY'
import base64, os, re, secrets, sys
path = sys.argv[1]
s = open(path).read()

def set_kv(text, key, value):
    pat = rf"^{re.escape(key)}=.*$"
    if re.search(pat, text, re.M):
        return re.sub(pat, f"{key}={value}", text, flags=re.M)
    return text.rstrip("\n") + f"\n{key}={value}\n"

def fill_if_empty(text, key, gen):
    m = re.search(rf"^{re.escape(key)}=(.*)$", text, re.M)
    if not m or m.group(1).strip() == "":
        return set_kv(text, key, gen())
    return text

# ENV=test enables the in-process mock Gemini + LocalCapture OTP provider and
# mounts the /dev/* helper routes, so the stack is fully usable without any
# external API keys or real email delivery.
s = set_kv(s, "ENV", "test")
# Empty Gemini + SMTP force the mock providers.
s = set_kv(s, "GEMINI_API_KEY", "")
s = set_kv(s, "SMTP_USERNAME", "")
s = set_kv(s, "SMTP_PASSWORD", "")
# Generate real crypto secrets only when unset.
s = fill_if_empty(s, "SERVER_KEK_BASE64", lambda: base64.b64encode(os.urandom(32)).decode())
s = fill_if_empty(s, "JWT_SECRET", lambda: secrets.token_urlsafe(48))
s = fill_if_empty(s, "CHILD_LINK_SECRET", lambda: secrets.token_urlsafe(48))
# pydantic-settings JSON-decodes list[str] fields before validators run, so an
# empty ADMIN_PARENT_IDS= line crashes settings load. Empty == default [], so
# comment it out to leave the default in effect.
s = re.sub(r"^ADMIN_PARENT_IDS=\s*$", "# ADMIN_PARENT_IDS=  # unset -> default empty list", s, flags=re.M)
open(path, "w").write(s)
print("   .env ready (ENV=test, secrets populated, ADMIN_PARENT_IDS left default)")
PY

# The backend loads settings from ./.env relative to its CWD (backend/), while
# the repo/docker convention keeps .env at the app root. Symlink so both work.
ln -sfn ../.env "$APP_DIR/backend/.env"

echo "==> [4/6] Backend: virtualenv + dependencies"
cd "$APP_DIR/backend"
[ -d .venv ] || python3 -m venv .venv
# shellcheck disable=SC1091
source .venv/bin/activate
pip install --upgrade pip -q
pip install -e ".[dev]" -q

echo "==> [5/6] Backend: database migrations"
alembic upgrade head
deactivate

echo "==> [6/6] Frontend: npm dependencies"
cd "$APP_DIR/frontend"
npm install --no-audit --no-fund

echo "==> Install complete."
