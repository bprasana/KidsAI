# Kid Learning Coach

A safe, private AI learning buddy for kids — supervised by parents.

- **Frontend** — React 18 + TypeScript + Vite
- **Backend** — Python 3.11 + FastAPI (async) + Postgres 16
- **AI** — Google Gemini 2.5 (Flash for chat, Pro for compile/lint)
- **Crypto** — AES-256-GCM at rest with a hybrid key model: parent-passphrase Master Key (zero-knowledge dashboard) + server-managed Kid Access Grants (kids can use their URL anytime without the parent online)

This repo implements the [Kid_Learning_Coach_Agentic_Playbook.md](../Kid_Learning_Coach_Agentic_Playbook.md). Build status and resume instructions live at [EXECUTION_STATE.md](../EXECUTION_STATE.md). Validation reviews live under [`docs/reviews/`](docs/reviews/).

---

## Quickstart — one-command bootstrap (Docker)

Postgres + backend + frontend in one shot.

```bash
cp .env.example .env

# Generate a real KEK + JWT secrets — paste each value into .env
python3 -c "import os, base64; print('SERVER_KEK_BASE64=' + base64.b64encode(os.urandom(32)).decode())"
python3 -c "import secrets; print('JWT_SECRET=' + secrets.token_urlsafe(48))"
python3 -c "import secrets; print('CHILD_LINK_SECRET=' + secrets.token_urlsafe(48))"

# Then fill GEMINI_API_KEY + SMTP_* (see "Required env vars" below)

docker compose up --build
```

That brings up:

| Service | Port | What it is |
|---|---:|---|
| `klc-postgres` | 5432 | Postgres 16 (auto-migrated on backend start) |
| `klc-backend`  | 8000 | FastAPI + uvicorn `--reload` |
| `klc-frontend` | 5173 | Vite dev server |

Open <http://localhost:5173>.

---

## Local dev (no Docker)

Prereqs: Python 3.11+, Node 20+, Postgres 16 listening on `:5432`.

**Terminal 1 — backend:**

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
alembic upgrade head
uvicorn main:app --reload      # binds :8000
```

**Terminal 2 — frontend:**

```bash
cd frontend
npm install
npm run dev                    # binds :5173
```

The `Makefile` wraps the common flows (`make install`, `make migrate`, `make test`, `make e2e-stack-up`, etc.) — `make help` lists everything.

---

## Required env vars

All settings flow through `backend/utils/config.py` (`pydantic-settings`); `.env.example` is the source of truth. Copy it to `.env` and fill in the secrets below.

| Var | Purpose | Required for |
|---|---|---|
| `JWT_SECRET`           | ≥ 32-byte random string for parent + child JWTs.                     | always |
| `JWT_ALGORITHM`        | Defaults to `HS256`.                                                 | always |
| `JWT_TTL_HOURS`        | Parent JWT lifetime (default 24 hours).                              | always |
| `CHILD_LINK_SECRET`    | ≥ 32-byte random string for the kid URL signature.                   | always |
| `SERVER_KEK_BASE64`    | 32 bytes base64-encoded — server's KEK for Kid Access Grants. Generate with `python -c "import os, base64; print(base64.b64encode(os.urandom(32)).decode())"`. NEVER hardcode. | always |
| `GEMINI_API_KEY`       | Google Gemini API key. Empty value forces the in-process mock transport (useful for tests). | prod / live |
| `GEMINI_MODEL_FLASH`   | Defaults to `gemini-2.5-flash`.                                      | always |
| `GEMINI_MODEL_PRO`     | Defaults to `gemini-2.5-pro`.                                        | always |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_USERNAME` / `SMTP_PASSWORD` / `SMTP_FROM` | Gmail SMTP (with App Password) for OTP delivery. Leave `SMTP_USERNAME` + `SMTP_PASSWORD` empty to fall back to the in-process `LocalCaptureProvider` (tests only). | prod / live |
| `DATABASE_URL` / `ALEMBIC_DATABASE_URL` | Postgres connection strings (async + sync, respectively).            | always |
| `ALLOWED_ORIGINS`      | Comma-separated CORS origins. Defaults to `http://localhost:5173`.   | always |
| `DATA_DIR` / `VAULT_DIR` / `AUDIT_LOG_DIR` | Filesystem roots for encrypted data, wrapped keys, and audit metadata. | always |
| `DEFAULT_SESSION_MINUTES` | Default kid-session length (30 min).                              | always |
| `DEFAULT_GRANT_DAYS`   | Default Kid Access Grant lifetime (30 days, parent-configurable).    | always |
| `EPHEMERAL_TTL_SECONDS_BUFFER` | Extra TTL on the in-memory plaintext cache (60 s).           | always |
| `RUN_LIVE_GEMINI` / `RUN_LIVE_SMTP` | Test-only escape hatches (only honored when `ENV=test`). | tests |

### Gmail App Password setup (for OTP delivery)

1. Enable 2-Step Verification on the Gmail account: <https://myaccount.google.com/security>
2. Visit <https://myaccount.google.com/apppasswords>
3. Generate an app password for "Mail" / "Other (custom name)" → copy the 16-char password.
4. Set `SMTP_USERNAME=<the-gmail-address>` and `SMTP_PASSWORD=<the-app-password>` in `.env`.
5. Caveat: Gmail caps ~500 emails/day per account. For production, swap to a transactional provider — the `EmailProvider` interface in `services/email_service.py` is already abstracted.

---

## Tests

Three layers, all wired through `make` targets:

```bash
make test           # unit  — backend pytest (273 tests) + frontend vitest (61 tests)
make test-backend   # backend only        (cd backend && pytest tests/unit -q)
make test-frontend  # frontend only       (cd frontend && npm run test)
make integration    # cross-service tests (TA-2; needs docker postgres)
make e2e-stack-up   # boots docker stack with ENV=test + mock Gemini + LocalCaptureProvider
make e2e            # Playwright journeys (TA-3; needs e2e-stack-up first)
make lint           # mypy --strict + tsc --noEmit
```

Coverage (last run, `make test-backend` + `pytest --cov=. --cov-report=term`): **86 %** total. The wiki / crypto / orchestrator core is at 95 %+; route handlers (covered by integration tests) are the lower bands. See [`docs/reviews/VA1_code_quality.md`](docs/reviews/VA1_code_quality.md) §3 for the per-module breakdown.

---

## Architecture overview

The system is split into three layers — kid runtime, parent dashboard, and a session-end pipeline that compiles Layer-3 wiki updates from Layer-1 chat transcripts. The hybrid encryption model lets kids learn anytime (no parent online required) while keeping the parent's dashboard view zero-knowledge from the server. See:

- [docs/architecture/encryption.md](docs/architecture/encryption.md) — key derivation, wrap/unwrap flows, threat model.
- [docs/architecture/agent-routing.md](docs/architecture/agent-routing.md) — the `kid_buddy` / `homework_helper` / `spelling_bee_coach` decision rules.
- [docs/architecture/wiki-compile.md](docs/architecture/wiki-compile.md) — post-session pipeline + structured-output schema for Gemini Pro.

Validation reports live under [`docs/reviews/`](docs/reviews/) — one file per Validation Agent (VA-1 Code Quality, VA-2 Architecture, VA-3 Privacy).

---

## Operations

### Run the weekly lint + report job

```bash
cd backend && source .venv/bin/activate
python -m jobs.weekly_lint_job
```

The job is **idempotent** — it skips any child whose `weekly_report.md.enc` was written < 24 hours ago. It runs per-child with a 5-minute time budget; if the budget is exceeded, the child is logged as `lint_child_timeout` and the next iteration tries again.

To schedule, point an external scheduler (cron, SystemD timer, Kubernetes `CronJob`, etc.) at the same command. The job picks up `SERVER_KEK_BASE64` from the env, so the runner needs the same KEK as the API.

### Rotate `SERVER_KEK_BASE64`

The Kid Access Grants table (`kid_access_grants`) carries a `kek_version` column (default `1`) so the rotation can be staged. The MVP does **not** ship a one-shot rotation script — to rotate today:

1. Generate a new KEK: `python -c "import os, base64; print(base64.b64encode(os.urandom(32)).decode())"`.
2. **Pause** all kid sessions (operationally, e.g. by revoking grants in the parent UI or setting `link_revoked = true` on the relevant `children` rows).
3. For every active grant: load it under the **old** KEK, unwrap the CK, re-wrap under the **new** KEK, write back with `kek_version = 2`. Pseudo-code lives in `services/key_manager.py` (`unwrap_child_key_with_kek` + `wrap_child_key_with_kek`).
4. Roll out the new `SERVER_KEK_BASE64` to the backend env, restart the API process(es).

Recommended v1.1 work: ship a `python -m jobs.rotate_kek` script that does steps 3–4 atomically, plus a multi-version env-var loader (e.g. `SERVER_KEK_BASE64=v1=...,v2=...`) so the rotation can be performed without an outage. See [`docs/reviews/VA3_privacy.md`](docs/reviews/VA3_privacy.md) §8 recommendation #3.

---

## Limitations (current trade-offs)

- **Hybrid (not fully E2E) encryption.** The server can decrypt a child's wiki (a) during an active kid chat session and (b) during the weekly lint job. Both windows purge `EphemeralStore` immediately after. Pure zero-knowledge would require the parent to be online for every kid session — an explicit UX rejection. See [docs/architecture/encryption.md](docs/architecture/encryption.md).
- **Single-process `LiveSessionBus`.** The parent live-mirror pub/sub lives in process memory (`services/live_session_bus.py`). Multi-worker / horizontally-scaled deployments need a Redis swap-in (the interface is identical: `publish` + `subscribe`).
- **Gmail-only OTP transport for MVP.** ~500 emails/day cap. Switch to a transactional ESP for production via the `EmailProvider` interface.
- **No frontend ESLint.** `npm run lint` is currently `tsc --noEmit`. Adding `@typescript-eslint/recommended` is on the v1.1 list — see [`docs/reviews/VA1_code_quality.md`](docs/reviews/VA1_code_quality.md) §6 recommendation #3.
- **Forgotten passphrase = lost dashboard view.** Past wiki history becomes unrecoverable for the parent (kid sessions still work under existing grants). v1.1 should add a passphrase-wrapped recovery code printed at signup. See [docs/architecture/encryption.md](docs/architecture/encryption.md).
- **CTA URLs in alert emails embed `child_id` UUIDs.** They unlock nothing without the parent's passphrase, but mailbox theft would correlate UUIDs across leaks. v1.1: server-side opaque short tokens with a 302 redirect. See [`docs/reviews/VA3_privacy.md`](docs/reviews/VA3_privacy.md) §6.

---

## Project layout

```
kid-learning-coach/
├── backend/                 FastAPI app, async Python 3.11+ (47 source files)
│   ├── alembic/             schema migrations (baseline = 0001_baseline.py)
│   ├── config/              system + agent prompts, wiki rules, safety settings
│   ├── jobs/                weekly_lint_job + future scheduled jobs
│   ├── middleware/          JWT deps, device fingerprint, session clock
│   ├── models/              SQLAlchemy + Pydantic schemas
│   ├── routes/              auth, chat (WS), dashboard, dev-only
│   ├── services/            crypto, orchestrator, gemini, wiki store/compiler/linter, alert
│   ├── tests/               unit (TA-1), integration (TA-2)
│   ├── utils/               logger (PII-redacting), config, db, jwt helpers
│   └── main.py              FastAPI entrypoint
├── frontend/                React 18 + TS + Vite (15 unit-test files)
│   ├── src/components/      Auth/, Chat/ (DA-1), Dashboard/ (DA-2)
│   ├── src/hooks/           useAuth, useChat, useSessionTimer, useDecryption, …
│   ├── src/lib/             Web Crypto wrappers, fetch helper, structured logger
│   ├── src/services/        cryptoService (MK closure)
│   └── tests/               vitest (unit) + Playwright (e2e — TA-3)
├── docs/
│   ├── architecture/        encryption / agent-routing / wiki-compile design notes
│   └── reviews/             VA-1 Code Quality, VA-2 Architecture, VA-3 Privacy
├── data/                    encrypted child data on disk (data/{child_id}/wiki|raw/)
├── vault/                   placeholder for production KEK swap-in (AWS KMS / Vault)
├── logs/                    audit metadata + token tracking (no content)
├── docker-compose.yml       postgres + backend + frontend
├── docker-compose.test.yml  test-only overrides (mock Gemini, LocalCaptureProvider)
├── Makefile                 install / dev / test / lint / e2e wrappers
├── CONTRIBUTING.md          how to add a new agent / module
└── .env.example             every required environment variable, documented
```

---

## License

Internal MVP. Not for distribution.
