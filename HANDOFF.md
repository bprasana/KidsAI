# Kid Learning Coach — Hand-off Notes

The full playbook (`Kid_Learning_Coach_Agentic_Playbook.md`) is implemented end-to-end. Code lives in `kid-learning-coach/`. This document is the single page you (or any future agent) needs to pick the project back up.

## TL;DR — current state

- **All 6 phases complete** (see `EXECUTION_STATE.md` for the per-phase log).
- **273 backend unit tests pass**, **mypy --strict** clean across **47 source files**.
- **61 frontend unit tests pass**, **tsc --noEmit** clean.
- 10 integration scenarios + 4 Playwright E2E journeys are written; they require docker compose to actually execute (instructions below).
- Three review docs landed under `kid-learning-coach/docs/reviews/` (VA-1 code quality, VA-2 architecture, VA-3 privacy).

## How to bring the stack up locally

```bash
cd kid-learning-coach
cp .env.example .env
# Required: GEMINI_API_KEY (real or leave blank for MockGeminiTransport in tests)
# Required: SERVER_KEK_BASE64 (32 random bytes b64'd)
# Optional: SMTP_USERNAME / SMTP_PASSWORD (Gmail app password) — leave blank to use LocalCaptureProvider

docker compose up -d --build
# backend  -> http://localhost:8000
# frontend -> http://localhost:5173
# postgres -> localhost:5432
```

Visit `http://localhost:5173`, click **Parent Signup**, create a passphrase + a child, share the resulting kid URL.

## Test commands

```bash
# Backend unit (always works, no external deps)
cd kid-learning-coach/backend && source .venv/bin/activate && pytest tests/unit -q

# Backend type-check
mypy --strict .

# Backend integration (needs docker compose -f docker-compose.test.yml up -d first)
docker compose -f docker-compose.test.yml up -d
ALEMBIC_DATABASE_URL=postgresql://klc:klc@localhost:5433/klc_test alembic upgrade head
DATABASE_URL=postgresql+asyncpg://klc:klc@localhost:5433/klc_test \
  ENV=test pytest tests/integration -v

# Frontend unit
cd kid-learning-coach/frontend && npm run test
npx tsc --noEmit

# E2E (needs the full docker stack up + ENV=test on backend)
docker compose up -d --build  # in repo root, with ENV=test added to backend service env
cd kid-learning-coach/frontend && npx playwright install chromium && npx playwright test
```

## Operations

- **Weekly lint job**: `cd kid-learning-coach/backend && python -m jobs.weekly_lint_job` runs the lint + report generator across all kids with active grants. Schedule via cron / systemd / k8s CronJob.
- **Server KEK rotation**: regenerate `SERVER_KEK_BASE64`, then re-issue grants — old grants will fail to unwrap with the new KEK and the service will auto-skip them in the lint job (you'll see `lint_skip_no_grant`). Rotation strategy + dual-key support is left as v1.1 work (see `docs/reviews/VA3_privacy.md`).

## Architecture quick refs

- `kid-learning-coach/docs/architecture/encryption.md` — hybrid encryption model (PBKDF2 → MK in browser; KEK-wrapped CK on server for kid sessions)
- `kid-learning-coach/docs/architecture/agent-routing.md` — kid_buddy / homework_helper / spelling_bee_coach switching logic
- `kid-learning-coach/docs/architecture/wiki-compile.md` — Gemini Pro post-session compile flow
- `kid-learning-coach/docs/reviews/VA2_architecture.md` — module isolation map + WebSocket auth flow

## Known trade-offs (also documented in VA-3)

1. **Not true E2E** during a kid session — the server holds a KEK that can unwrap CK while a grant is active. This is the deliberate hybrid model the user chose so kids can use their unique URLs without the parent being online. Parent dashboard (settings, reports) IS zero-knowledge: only the parent's passphrase can derive MK.
2. **Single-process live bus** — the parent live-mirror WebSocket uses an in-process pub/sub. Multi-process deployments need to swap `services/live_session_bus.py` for Redis pub/sub (interface is intentionally small).
3. **Alert email best-effort** — the weekly "report ready" email only fires if the parent's plaintext email is still in the in-process `LATEST_PARENT_EMAILS` cache (populated at login). Otherwise the report is still generated and visible in the dashboard, just no email nudge. Persistent opt-in email-for-alerts is v1.1.
4. **Test E2E coverage** — Playwright specs are written and the data-testids are in place, but Playwright was not run in this session because the full docker stack wasn't booted. Specs are intended to be run as part of CI/manual QA before launch.

## File map (top level)

```
KidAI/
  Kid_Learning_Coach_Agentic_Playbook.md   # original plan
  EXECUTION_STATE.md                       # full per-phase log
  HANDOFF.md                               # you are here
  kid-learning-coach/
    backend/                               # Python 3.11+, FastAPI
    frontend/                              # React 18 + Vite + TS
    data/                                  # encrypted wikis (per child)
    vault/                                 # encrypted system files
    logs/                                  # structured JSON logs (PII-redacted)
    docs/architecture/                     # 3 deep-dive docs
    docs/reviews/                          # VA-1, VA-2, VA-3
    docker-compose.yml                     # dev stack
    docker-compose.test.yml                # postgres-test on :5433
    Makefile                               # shortcuts
    README.md                              # full project README
```

## What I'd do next

1. Boot the full docker stack and actually run the integration + E2E suites once. Wire them into CI.
2. Replace LocalCaptureProvider with a real Gmail app password in staging; smoke-test the OTP flow.
3. Replace the in-process live bus with Redis pub/sub if multi-replica backend is needed.
4. Add a real KEK rotation procedure + an admin tool that re-issues grants in batch.
5. Implement v1.1 privacy hardenings called out in `docs/reviews/VA3_privacy.md`.

Follow-ups discovered during the Phase 7 live-deployment smoke test (see `EXECUTION_STATE.md` → Phase 7 and the "Open issues" section below for full context):

6. Fix the new-device OTP delivery gap: persist a parent-controlled, opt-in alerts email in the `parents` table at signup so OTP delivery doesn't depend on the in-process `LATEST_PARENT_EMAILS` cache surviving a backend restart. Open issue #1.
7. Add a "pending device" approval UI on the dashboard so the parent can approve a new kid device inline instead of curl'ing `/api/auth/verify-otp`. Open issue #2.
8. Surface real backend status codes and bodies in `apiFetch` so 500s don't masquerade as browser "Failed to fetch". Open issue #3.
9. Add a "quick-unlock" path on the dashboard that asks only for the passphrase when the parent JWT is still valid in `sessionStorage`. Open issue #4.
10. Switch `_to_sdk_contents` / `GoogleGenAITransport.stream_text` from `list(stream)` to a true incremental yield so token streaming actually streams. Open issue #5.

Follow-ups discovered during the Phase 8 kid-chat-path debug session (see `EXECUTION_STATE.md` → Phase 8 and Open issues #6–#10 below for full context):

11. Wire a persistent `parent.alerts_email` column on the `parents` table, populated at signup, so the email cache survives backend restarts. Highest impact, smallest diff. Replaces the brittle in-process `LATEST_PARENT_EMAILS` cache. Open issue #1 / #6.
12. Disable React 18 Strict Mode in [frontend/src/main.tsx](kid-learning-coach/frontend/src/main.tsx) for dev OR add a `useRef`-based dedupe in `useChildSession` that survives the strict-mode double-mount. Open issue #7.
13. Replace `_stream_with_post_filter`'s `_collect_stream`-then-yield-all-at-once with true streaming — move safety classification to a sentence-window post-filter so safe chunks yield as they arrive. Open issue #8.
14. Add a server-side dedupe in `start_child_session`: if a non-ended session exists for `(child_id, device_id)` with `ends_at > now`, return it instead of minting a new one. Cleans up the strict-mode-double-mount noise at the source. Open issue #9.
15. Build the inline new-device-OTP approval UI on the dashboard (still open from Phase 7 #2; required before launch). Open issue #2.
16. Back off the kid-tab `child-session` polling rate from 5s to 15–30s while the device is pending approval, to reduce log noise now that the OTP-rate-limit blast radius is fixed. Open issue #10.

## Open issues

These remain open at the end of the Phase 7 live-deployment smoke test. The fixes from that session (six bugs landed, four files crypto-typed via `Base64Field`, real-Gemini smoke green, all four test gates still green) are logged in `EXECUTION_STATE.md` → Phase 7.

### 1. New-device OTP not delivered when parent's email isn't in the in-process cache

**Reproduce:** kid opens the kid URL on a device whose fingerprint doesn't match any `Device` row → `start_child_session` returns `requires_otp=true` → `_request_new_device_otp` calls `services.alert_service.get_parent_email_if_known(parent_id)` → cache miss → no email sent. Audit log shows `delivered: false`.

**Why the cache is empty in the current stack:** the backend container was force-recreated AFTER the parent logged in, which wiped `LATEST_PARENT_EMAILS` (it lives in process memory only). The parent's JWT in `sessionStorage` is still valid (24h), so the dashboard never re-authenticates and never re-populates the cache.

**Workaround for the next session:** the parent should sign out and sign back in fresh after every backend restart. The successful `verify_otp` will repopulate `LATEST_PARENT_EMAILS` and any subsequent new-device OTP will be delivered.

**Better long-term fix (not yet applied):** persist a parent-controlled, opt-in "alerts email" address in the `parents` table at signup time, falling back to the in-process cache only when no opt-in address exists. Recommendation lives in [kid-learning-coach/docs/reviews/VA3_privacy.md](kid-learning-coach/docs/reviews/VA3_privacy.md) v1.1 list.

### 2. Dashboard has no UI for approving a pending device

The OTP gets emailed (once #1 is fixed), but right now the parent has to grab the code from their inbox and POST `/api/auth/verify-otp` with `purpose="new_device"` by hand. Need a banner/modal on the dashboard when a `Device` row is pending, with an inline OTP input that calls the verify endpoint.

### 3. `apiFetch` masks backend 500s as "Failed to fetch"

Browser shows `"Failed to fetch"` instead of the real status + body because of CORS preflight behaviour. Surface the real status code and response body so future debugging doesn't require curl.

### 4. Dashboard re-prompts full email → OTP → passphrase on every reload

Because MK lives only in `cryptoService`'s module closure, page reload requires the full login dance. Add a "quick-unlock" path: if the parent JWT is still valid in `sessionStorage`, prompt for just the passphrase, call `unlockWithPassphrase`, and reseed the `cryptoService` closure. Skip the OTP step entirely on quick-unlock.

### 5. `_to_sdk_contents` defeats real Gemini streaming

`GoogleGenAITransport.stream_text` materializes the SDK stream via `list(stream)` before yielding, which buffers all tokens before they reach the frontend. Acceptable for MVP latency but should switch to a true incremental yield.

### 6. Parent email cache is wiped on every backend restart (reinforces #1)

Same root cause as #1 (the in-process `LATEST_PARENT_EMAILS` cache), but the Phase 8 session showed this is *more* impactful than originally documented because backend restarts in dev are very frequent — every code edit triggers one — and the dashboard does not re-authenticate on its own (the parent JWT in `sessionStorage` is still valid for 24h, so the cache silently stays empty). Until [backend/services/auth_service.py](kid-learning-coach/backend/services/auth_service.py) `_request_new_device_otp` can read a persistent `parent.alerts_email` column, the workaround is unchanged: parent must Sign Out → Sign In after every backend restart.

### 7. Kid-tab duplicates state under React 18 Strict Mode

`useChildSession` and `useChat` both run their start-up effects twice in dev (Strict Mode mount → cleanup → remount), so every kid-tab mount POSTs `/api/auth/child-session` twice and opens 2 WebSockets. The Phase 8 fix to [backend/routes/chat_routes.py](kid-learning-coach/backend/routes/chat_routes.py) `ws_chat` (no longer ending the session on every disconnect) makes this *safe* — no 403 cascade, no orchestrator-context loss — but it's wasteful and noisy in logs. Two acceptable fixes: (a) disable Strict Mode in [frontend/src/main.tsx](kid-learning-coach/frontend/src/main.tsx) for dev only, or (b) add server-side session dedupe in `start_child_session` (see #9 below).

### 8. `_stream_with_post_filter` collects all chunks before yielding any

In [backend/services/gemini_client.py](kid-learning-coach/backend/services/gemini_client.py), the `_stream_with_post_filter` path does `chunks = await self._collect_stream(...)` and only yields tokens once the *full* Gemini response has been received and post-filter-classified for safety. Net effect: tokens arrive in one ~50ms burst at the end instead of streaming. Functional but degrades UX. Fix is to run safety classification on a sliding window of completed sentences and yield safe chunks as they arrive.

### 9. `start_child_session` doesn't reuse a still-valid session for the same `(child_id, device_id)`

Each call to `/api/auth/child-session` mints a fresh `child_sessions` row even when an active, non-ended session already exists for the same kid + device with `ends_at > now`. Combined with #7, this means dev kid-tab mounts create extra session rows. Fix is a server-side dedupe at the top of `start_child_session`: if a matching active row exists, return it (with the same JWT) instead of inserting a new one.

### 10. Kid-tab session-status polling is 5s — back it off

The kid-tab polls `/api/auth/child-session` every 5s. Combined with the new-device OTP dedupe fix in [backend/services/auth_service.py](kid-learning-coach/backend/services/auth_service.py) `_request_new_device_otp`, this no longer trips the OTP rate limiter, but it's still noisy. Back the poll off to 15–30s while the device is in `pending_approval` state.

---

## Phase 9.1 hot-fix — `klc_device` cookie regression (rookie error)

**Symptom:** new-device OTP spam — every kid-tab poll (~7s) was minting a fresh `devices` row + a fresh `new_device` `otp_challenges` row. 8 device rows in 47s, 5+ live OTPs, parent inbox flooded. The Phase 9.1 stable-id cookie was supposed to prevent exactly this.

**Rookie error / root cause (1-2 sentences):** [`apiFetch`](kid-learning-coach/frontend/src/lib/api.ts) was calling cross-origin (`localhost:5173` → `localhost:8000`) without `credentials: "include"`, so the browser silently dropped the `klc_device` cookie on every subsequent POST. With no cookie round-trip, the backend re-minted a fresh `secrets.token_urlsafe(32)` per call, hashed each one to a different `fingerprint_hash`, and the existing `pending_device_id`-keyed dedupe in `_request_new_device_otp` couldn't see that they were the same browser.

**Fix shipped:**

- One-line frontend change in [frontend/src/lib/api.ts](kid-learning-coach/frontend/src/lib/api.ts) — added `credentials: "include"` to the global `fetch()` options inside `apiFetch`. Backend CORS is already configured with `allow_credentials=True` and an exact (non-wildcard) `Access-Control-Allow-Origin`, so the round-trip works immediately.
- Defence-in-depth in [backend/services/auth_service.py](kid-learning-coach/backend/services/auth_service.py) — `_request_new_device_otp` now also dedupes on `(parent_id, child_id_hash)` within a `NEW_DEVICE_OTP_RESEND_WINDOW_SECONDS = 60`s window. If a future regression mints distinct `devices` rows again, the second-pass window check silently drops the duplicate OTP and logs `new_device_otp_window_dedupe`. Pinned by 3 new unit tests in [tests/unit/test_new_device_otp_dedupe_window.py](kid-learning-coach/backend/tests/unit/test_new_device_otp_dedupe_window.py).

**Live verification (post-fix):** 3 consecutive `POST /api/auth/child-session` curls produced exactly **1 `devices` row + 1 `otp_challenges` row** (vs 8 + 5 pre-fix in the same time window). Backend logs showed one dispatch + one primary-key reuse + one window dedupe — the spam loop is dead.

**Lesson:** any future cross-origin endpoint that depends on cookies must explicitly opt the client into credentials. Do not rely on a primary dedupe key alone for "do not spam the user" — pair it with a per-`(parent, recipient)` rate-limit window so a single regression cannot reach the user's inbox.

---

## Production deployment artifacts shipped

The dev `Dockerfile`s + `docker-compose.yml` are unchanged (still the
right thing for local development and for the running Playwright /
integration agents). Production-grade siblings are now in place:

- **`kid-learning-coach/DEPLOYMENT.md`** — workload constraints, top-3
  platform comparison (Fly.io / Render / Cloud Run), first-deploy
  checklist (KEK backup, JWT_SECRET, Gmail App Password vs
  Postmark/SendGrid migration path, DNS+TLS, ADMIN_PARENT_IDS), and a
  "what to harden before scaling beyond 100 families" list pointing back
  to existing open issues.
- **`kid-learning-coach/docker-compose.prod.yml`** — Postgres 16 +
  `Dockerfile.prod` backend + `Dockerfile.prod` frontend, all
  `restart: unless-stopped`, no published Postgres port, mem limits set
  per the constraint spec.
- **`backend/Dockerfile.prod`** — multi-stage; `python:3.11-slim` →
  wheel build → slim runtime; non-root uid 10001; `tini` PID 1; entrypoint
  waits for DB TCP, runs `alembic upgrade head`, then exec's uvicorn with
  `--proxy-headers --forwarded-allow-ips='*' --workers $UVICORN_WORKERS`.
  Final uncompressed image **116 MB** (target was < 300 MB).
- **`frontend/Dockerfile.prod`** + **`frontend/nginx.conf`** +
  **`frontend/docker-entrypoint.sh`** — multi-stage Node→nginx; SPA
  fallback; `/api/` proxy with X-Forwarded-* + 60s read timeout;
  `/api/chat/ws` upgrade with `proxy_read_timeout 3600s`; HSTS +
  X-Content-Type-Options + X-Frame-Options + Referrer-Policy headers;
  gzip on text/css/js/json. Final uncompressed image **21 MB**.
- **Runtime config shim** (`frontend/src/lib/runtimeConfig.ts`) — same
  prod image deploys to staging + prod; the entrypoint writes
  `/runtime-config.js` from `${API_BASE}` + `${WS_BASE}` on container
  start, and `index.html` loads it BEFORE the bundled JS. `api.ts` and
  `wsUrl.ts` now read the shim at call time, falling back to
  `import.meta.env.VITE_*` so dev / vitest are byte-identical.
- **`deploy/fly/`**, **`deploy/render/`**, **`deploy/cloudrun/`** —
  ready-to-deploy starter configs + per-platform README with the exact
  CLI commands. Each pins single-instance + sticky / session-affinity
  until the in-process caches (`LATEST_PARENT_EMAILS`, live-mirror
  pubsub) are migrated to Redis (already tracked as Open issue #1 / #6
  / #11 below).
- **`.env.prod.example`** — canonical prod template; the keys map 1:1
  to Fly secrets / Render env / Cloud Run env.

### Verified

- `docker compose -f docker-compose.prod.yml build` → both images built;
  closing line ` Image klc-backend:prod Built  Image klc-frontend:prod
  Built `.
- `docker compose -f docker-compose.prod.yml config --quiet` → exit 0
  (compose file is valid).
- `cd frontend && npx tsc --noEmit` → 0 issues post-shim.
- `cd frontend && npm run test -- --run` → 155 unit tests pass; the 8
  pre-existing file-level failures are vitest mis-loading
  `frontend/e2e/*.spec.ts` (the vitest exclude only matches
  `tests/e2e/**`). Constraint forbids touching e2e — left as-is.

### Recommendation for "deploy this weekend"

**Fly.io.** Native long-lived WebSockets, Fly Volume keeps `vault/`
durable without rewriting to S3, $12–15/mo at the documented hobbyist
scale. Step-by-step in `deploy/fly/README.md`.

### Hard-coded `localhost` references found while building

(All have env-var overrides; just remember to set them in prod —
`backend/utils/config.py` defaults, `_build_link_url` in
`dashboard_routes.py`, weekly-report URL in `alert_service.py`. None
block the deploy. See `DEPLOYMENT.md` § 6.)

See `EXECUTION_STATE.md → Production deployment artifacts shipped` for
the full file tree and architecture decisions.

---

## Phase 9.2 BE gap B closed — per-child extension policy

The Phase 9.2 frontend agent shipped two Settings controls (`max-extensions`, `allow-extension-no-otp`) but had to disable them because the `Child` row had nowhere to store the values and `POST /api/chat/extend-session` only consulted the global `MAX_EXTENSIONS_PER_SESSION`. This phase closes the gap: a new `phase9_child_extension_policy` Alembic migration adds `children.max_extensions_per_session SMALLINT NULL` (NULL = inherit global, range 0..6) and `children.allow_kid_extension_without_otp BOOLEAN NOT NULL DEFAULT true` (placeholder for a future "require parent re-auth before extending" toggle); the SQLAlchemy model + `ChildDetailResponse` / `ChildSummary` Pydantic shapes round-trip both fields through every endpoint that returns a child; `UpdateChildRequest` accepts them as independently-optional fields; the PATCH handler audit-logs touches as `child_settings_updated`; the kid extend route now reads `child.max_extensions_per_session ?? MAX_EXTENSIONS_PER_SESSION` so a per-child cap of `1` rejects the 2nd extension with `400 {"detail":"Maximum 1 extensions per session."}`. The total-minutes ceiling (`MAX_TOTAL_SESSION_MINUTES`) deliberately stays global. Frontend `<Settings>` re-enables both controls (preserving the existing `data-testid`s), seeds the int from `max_extensions_per_session ?? 3`, validates 0..6 client-side, and re-reads `/api/parent/children` after save. Live curl walked PATCH 200 → GET echo → 1st extend 200 → 2nd extend 400 with the per-child cap message; an `audit_log` row with both fields' final values + a hashed `child_id_hash` was written. Test deltas: backend +3 unit tests (`test_session_policy_overrides.py`) + 5 integration tests (`test_child_settings_patch.py`); frontend +2 vitest cases on `Settings.test.tsx` (now 155 passed, was 153). All ruff + mypy --strict checks on touched files pass; the 6 pre-existing integration failures (test_01 + test_live_mirror_ws) are unchanged. See `EXECUTION_STATE.md → Phase 9.2 BE gap B closed` for the full file map and curl evidence.

---

## Phase 9 follow-up — stale integration failures cleared

Two prior Phase 9.2 backend agents flagged six pre-existing integration failures (the `Base64Field` byte-mismatch chain in `test_01_auth_encryption.py`, plus the post-9.1 live-mirror WS suite in `test_live_mirror_ws.py`) and declined to fix them. This pass roots-causes and fixes all of them; integration is now **29/29** (was 23/29) and unit stays at **345/345**.

Per-failure summary (one line each):

- `test_01_auth_encryption.py::test_scenario_1_signup_persists_wrapped_master_key` — assertions assumed a Pydantic-v2 utf-8 round-trip; after the Phase 7 `Base64Field` rollout the column stores raw pre-base64 bytes. Test now compares against the raw AES-GCM material (no backend change).
- `test_01_auth_encryption.py::test_scenario_2_login_returns_jwt_and_wrapped_mk_unwraps_to_original` — `/dev/last-otp` 404'd because `main._mount_optional_routers` only mounts the dev router when `settings.is_test`. Forced `ENV=test` in the integration `conftest.py` before any backend imports (defaults unchanged for host-side runs).
- `test_01_auth_encryption.py::test_scenario_3_child_session_starts_and_loads_ck_into_ephemeral_store` — Phase 9.1 stable-id work made the route always fold the `klc_device` cookie into the fingerprint hash, so the test's pre-approved `Device` row never matched. Test now seeds the `klc_device` cookie + recomputes `fingerprint_hash` with the same `stable_id`.
- `test_live_mirror_ws.py::test_parent_mirror_emits_user_turn_then_assistant_turn` (and the three sibling cases) — `parent_live_mirror` opened a private `SessionLocal()`, bypassing the integration test's `app.dependency_overrides[get_db]` and dialing the production Postgres. Moved to `Depends(get_db)` to match every other route in `dashboard_routes.py` and the kid-chat WS handler.
- `test_live_mirror_ws.py::test_parent_mirror_session_end_sentinel` — `LiveSessionBus.end()` early-returned when no channel existed, and a late subscriber would block forever. `end()` now `setdefault`s the channel before flipping `ended`; `subscribe()` synthesises one `__ended__` sentinel for late joiners so the WS handler can always emit `{type: session_end}` exactly once.
- Unit suite (under `docker compose exec backend pytest tests/unit`) — `aiosqlite` was missing from the image, so every fixture using `sqlite+aiosqlite:///:memory:` ERROR'd. Added `aiosqlite` to `backend/pyproject.toml` `[project.optional-dependencies].dev` and `pip install`'d into the running container.

Files changed (5 backend files, 1 dependency manifest):

- `backend/routes/dashboard_routes.py` — `parent_live_mirror` uses `Depends(get_db)`.
- `backend/services/live_session_bus.py` — `end()` materialises the channel; `subscribe()` emits a synthetic `__ended__` for late joiners.
- `backend/tests/integration/conftest.py` — force `ENV=test`; accept `KLC_TEST_PG_HOST`/`KLC_TEST_PG_PORT` overrides.
- `backend/tests/integration/test_01_auth_encryption.py` — scenario 1 asserts raw pre-base64 bytes; scenario 3 seeds the `klc_device` cookie.
- `backend/pyproject.toml` — added `aiosqlite` to dev extras.

Untouched on purpose: `backend/services/alerts_service.py`, `backend/routes/dashboard_routes.py::/alerts`, `backend/alembic/versions/phase9_child_extension_policy.py`, `backend/services/auth_service.py::_request_new_device_otp`, `frontend/src/lib/api.ts`. `.env` was not edited.

Test gates:

- `docker compose exec -e KLC_TEST_PG_HOST=klc-postgres-test -e KLC_TEST_PG_PORT=5432 -T backend pytest -q tests/integration` → **29 passed, 10 warnings** (was 6 failed / 23 passed).
- `docker compose exec -T backend pytest -q tests/unit` → **345 passed** (was 345 passed before; 138 errors when the missing `aiosqlite` was the gating issue, now fixed).
- `ruff check` + `mypy --strict` on `routes/dashboard_routes.py` + `services/live_session_bus.py` → clean.
- `docker compose up -d --force-recreate backend` followed by `curl http://localhost:8000/api/dashboard/live/sessions` → 401 (wire format unchanged).

---

## Phase 9.2 BE gap A closed — `/api/dashboard/alerts`

**Gap:** the Phase 9.2 frontend agent shipped `<AlertsPanel>` polling `GET /api/dashboard/alerts` every 10s, but the backend route was missing — the dashboard rendered the "backend gap" notice instead of pending approvals. Open issue #2 (Phase 7) explicitly called for this UI / endpoint pair.

**Fix shipped:** added a parent-JWT-gated, read-only endpoint backed by a pure `compute_pending_alerts` service in [backend/services/alerts_service.py](kid-learning-coach/backend/services/alerts_service.py). The route filters `otp_challenges` to the authenticated parent's unconsumed in-TTL `new_device` rows, cross-checks each row's `context_json["child_id_hash"]` against the parent's actual children (defence-in-depth so a buggy upstream cannot leak), resolves the wire-shape `device_id_hash` from the matching `devices.fingerprint_hash`, masks the parent email hint via the in-process `LATEST_PARENT_EMAILS` cache (e.g. `ram***@gmail.com` or `null`), orders most-recent first, and caps at 50. The route fires a best-effort `alerts_listed` `metric_events` row whenever it returns >0 alerts but never blocks the response. **No** mutation of `otp_challenges` from this path; **no** weakening of any auth check; **no** changes to the Phase 9.1 OTP dedupe logic. The wire shape matches `frontend/src/types/dashboard.ts` and `frontend/src/hooks/useAlerts.ts` one-for-one — `<AlertsPanel>`'s `endpointMissing` flag only flips on a 404, so with the route serving 200 the gap notice no longer renders.

**Files:** [backend/services/alerts_service.py](kid-learning-coach/backend/services/alerts_service.py) (new), [backend/models/dashboard_models.py](kid-learning-coach/backend/models/dashboard_models.py) (added `PendingDeviceAlert` + `AlertsResponse`), [backend/routes/dashboard_routes.py](kid-learning-coach/backend/routes/dashboard_routes.py) (new `GET /api/dashboard/alerts`), [backend/tests/unit/test_alerts_service.py](kid-learning-coach/backend/tests/unit/test_alerts_service.py) (12 tests, new), [backend/tests/integration/test_dashboard_alerts_route.py](kid-learning-coach/backend/tests/integration/test_dashboard_alerts_route.py) (5 tests, new).

**Test gates:** `pytest tests/unit -q` → **345 passed** (was 330; +15 new). `pytest tests/integration/test_dashboard_alerts_route.py -q` → **5 passed**. `ruff` + `mypy --strict` clean on all touched files.

**Live verification:** with two pending in-TTL `new_device` OTPs for child Aadhya, the route returned the documented envelope with both alerts, masking-aware `parent_email_hint`, and `device_id_hash` set to the device's `fingerprint_hash`. Open issue #2 from Phase 7 is now closed; Open issue #1 (parent email cache wiped on backend restart) is still the gating constraint for delivering the OTP itself, so the email hint will be `null` when the parent has not logged in since the last backend restart.
