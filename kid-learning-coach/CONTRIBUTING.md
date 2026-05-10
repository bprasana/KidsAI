# Contributing

## Project layout

- `frontend/` — React 18 + TypeScript + Vite + Vitest + Playwright
- `backend/` — Python 3.11+ + FastAPI + Postgres + pytest
- `data/`, `vault/`, `logs/` — runtime artifacts (gitignored except `.gitkeep`)
- `docs/architecture/` — locked architectural decisions
- `docs/reviews/` — VA-1/VA-2/VA-3 sign-off records (one per Dev Agent component)

## Conventions

- **Python**: ruff format + mypy --strict. Type hints on every public signature. Functions ≤50 lines, classes ≤200 lines.
- **TypeScript**: strict mode, no `any`. Prefer interfaces for object shapes.
- **Logging**: NEVER `print` or `logging.getLogger` directly. Use `from utils.logger import get_logger; log = get_logger(__name__)`. Log only PII-free metadata (`extra={"parent_hash": hash_id(...)}`).
- **Crypto**: NEVER reuse a nonce. ALWAYS verify the auth tag (raise on `InvalidTag`). Wrap in `EphemeralStore` for plaintext that can be purged.
- **Errors**: friendly to users, structured to logs. No stack traces in HTTP responses.

## Adding a migration

```bash
cd backend
alembic revision -m "add_my_thing"
# edit alembic/versions/<rev>_add_my_thing.py
alembic upgrade head
```

## Running tests

```bash
make test           # unit (backend + frontend)
make integration    # cross-service, needs docker compose -f docker-compose.test.yml up -d
make e2e            # Playwright, needs docker compose up -d
make lint           # mypy --strict + tsc --noEmit
```

## Commit hygiene

- Small, focused commits. Reference the DA / VA / TA the change belongs to.
- Don't commit `.env`, anything under `data/`, `vault/`, or `logs/`.
