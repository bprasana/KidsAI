.PHONY: help install dev test test-backend test-frontend e2e e2e-stack-up e2e-stack-down migrate fmt lint clean docker-up docker-down

help:
	@echo "Kid Learning Coach -- make targets"
	@echo "  install       install backend + frontend deps"
	@echo "  dev           run backend + frontend locally (no docker)"
	@echo "  docker-up     start full stack via docker-compose"
	@echo "  docker-down   stop docker stack"
	@echo "  migrate       run alembic upgrade head"
	@echo "  test          run all unit tests (backend + frontend)"
	@echo "  test-backend  run pytest unit tests only"
	@echo "  test-frontend run vitest unit tests only"
	@echo "  integration   run TA-2 integration tests (needs docker postgres)"
	@echo "  e2e           run TA-3 Playwright journeys (needs e2e-stack-up first)"
	@echo "  e2e-stack-up  start docker stack with ENV=test + mock Gemini/SMTP"
	@echo "  e2e-stack-down stop docker stack"
	@echo "  fmt           format backend (ruff) + frontend (prettier)"
	@echo "  lint          mypy --strict + tsc --noEmit"
	@echo "  clean         remove build artifacts and caches"

install:
	cd backend && pip install -e ".[dev]"
	cd frontend && npm install

dev:
	@echo "Backend on :8000, frontend on :5173 -- run in two terminals"
	@echo "  Term 1: cd backend && uvicorn main:app --reload"
	@echo "  Term 2: cd frontend && npm run dev"

docker-up:
	docker compose up --build -d

docker-down:
	docker compose down

migrate:
	cd backend && alembic upgrade head

test: test-backend test-frontend

test-backend:
	cd backend && pytest tests/unit -q

test-frontend:
	cd frontend && npm run test

integration:
	cd backend && pytest tests/integration -q

e2e:
	cd frontend && npx playwright install chromium >/dev/null 2>&1 || true
	npm --prefix frontend run e2e

# Boots the full stack with mock Gemini + LocalCaptureProvider for OTPs and
# ENV=test so the dev-only routes (/dev/last-otp, /dev/fast-forward) mount.
# After this completes, run `make e2e` from another terminal.
#
# Idempotently ensures `ENV=test`, empty `GEMINI_API_KEY`, and empty
# `SMTP_USERNAME`/`SMTP_PASSWORD` are set in `.env` (the backend service
# reads `.env` via docker-compose's `env_file:`). Empty Gemini + SMTP
# values trigger the in-process mock + local-capture providers.
e2e-stack-up:
	@echo "Booting Kid Learning Coach stack for TA-3 E2E tests..."
	@test -f .env || cp .env.example .env
	@grep -q '^ENV=test$$' .env || (sed -i.bak '/^ENV=/d' .env && echo 'ENV=test' >> .env)
	@grep -q '^GEMINI_API_KEY=$$' .env || (sed -i.bak '/^GEMINI_API_KEY=/d' .env && echo 'GEMINI_API_KEY=' >> .env)
	@grep -q '^SMTP_USERNAME=$$' .env || (sed -i.bak '/^SMTP_USERNAME=/d' .env && echo 'SMTP_USERNAME=' >> .env)
	@grep -q '^SMTP_PASSWORD=$$' .env || (sed -i.bak '/^SMTP_PASSWORD=/d' .env && echo 'SMTP_PASSWORD=' >> .env)
	@rm -f .env.bak
	docker compose up -d --build
	@echo "Stack up. Backend on :8000 (ENV=test), frontend on :5173. Run 'make e2e' next."

e2e-stack-down:
	docker compose down

fmt:
	cd backend && ruff format . && ruff check --fix .
	cd frontend && npx prettier --write "src/**/*.{ts,tsx,css}"

lint:
	cd backend && mypy --strict .
	cd frontend && npx tsc --noEmit

clean:
	find . -type d -name __pycache__ -exec rm -rf {} +
	find . -type d -name .pytest_cache -exec rm -rf {} +
	find . -type d -name .mypy_cache -exec rm -rf {} +
	rm -rf frontend/dist frontend/node_modules/.vite
