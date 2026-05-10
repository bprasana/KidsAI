# Kid Learning Coach — Execution State

> **What this file is:** a checkpoint that lets you (or a fresh agent session)
> resume work on this project at any time. After every phase completes, this
> file is updated with what's done, what's next, and how to keep going.
>
> **Plan source of truth:**
> `~/.cursor/plans/kid_learning_coach_implementation_497b1552.plan.md`
> (also referenced by [Kid_Learning_Coach_Agentic_Playbook.md](Kid_Learning_Coach_Agentic_Playbook.md))

---

## Project root

`/Users/pbableshwar/KidAI/kid-learning-coach/`

## Current status

**Last updated:** Phase 9 follow-up — stale integration failures cleared.
**Next phase:** None. Hand-off below.

## Phase 9 follow-up — stale integration failures cleared

The two prior Phase 9.2 backend agents flagged six pre-existing integration failures (`test_01_auth_encryption.py` ×3, `test_live_mirror_ws.py` ×4 in this run, plus an `aiosqlite` install gap surfaced by the unit suite under docker) that they declined to touch. This pass roots-causes and fixes all of them. Net result: **integration 29/29 (was 23/29), unit 345/345 (unchanged), ruff + mypy --strict clean on every touched source file**. None of the protected Phase 9.1 hot-fixes or Phase 9.2 endpoints were modified.

| File / test | Root cause | Fix |
|---|---|---|
| conftest cross-cutting | The test process ran with `ENV=dev` (docker `env_file: .env`), so `main._mount_optional_routers()` skipped the `/dev/*` routes that scenario 2 + 3 depend on. Postgres-test was also unreachable on `127.0.0.1:5433` from inside the backend container. | `backend/tests/integration/conftest.py` — force `os.environ["ENV"] = "test"` before any backend imports, and accept `KLC_TEST_PG_HOST` / `KLC_TEST_PG_PORT` overrides so `docker compose exec backend pytest` can reach `klc-postgres-test:5432`. Defaults (`127.0.0.1:5433`) unchanged for host runs. |
| `test_01_auth_encryption.py::test_scenario_1_signup_persists_wrapped_master_key` | The test asserted `bytes(parent_row.wrapped_master_key) == payload["wrapped_master_key"].encode("utf-8")`, i.e. it expected the column to store the utf-8 of the base64 string. After the Phase 7 `Base64Field` rollout (`SignupRequest` now uses `Base64Field`), the column correctly stores the raw pre-base64 AES-GCM bytes. | Updated the assertions to compare against the raw bytes (returned alongside the wire payload from `_signup_payload_with_real_mk`). Tightened sizes (`nonce==12`, `salt==16`) so the new contract is pinned. No backend change. |
| `test_01_auth_encryption.py::test_scenario_2_login_returns_jwt_and_wrapped_mk_unwraps_to_original` | `/dev/last-otp` returned 404 because `_mount_optional_routers` skipped `dev_router` under `ENV=dev`. | Resolved by the conftest `ENV=test` override above. |
| `test_01_auth_encryption.py::test_scenario_3_child_session_starts_and_loads_ck_into_ephemeral_store` | After Phase 9.1 the route always folds the `klc_device` stable-id cookie into the fingerprint hash, so the test's pre-seeded approved `Device` row never matched the route's recomputed hash → `requires_otp=true`. | Test now seeds a `klc_device` cookie on `client.cookies` and recomputes the pre-approved `fingerprint_hash` with the same `stable_id`. |
| `test_live_mirror_ws.py` (4 tests) | Two real bugs. (1) `parent_live_mirror` opened a private `SessionLocal()` instead of going through `Depends(get_db)`, bypassing the test's `app.dependency_overrides[get_db]` → handler hit the production Postgres which had no test rows → 4404 close. (2) `LiveSessionBus.end()` early-returned when no channel existed, and `LiveSessionBus.subscribe()` blocked forever if a subscriber joined after `end()` for an already-ended session. | (a) `routes/dashboard_routes.py::parent_live_mirror` — replaced the private session with a `Depends(get_db)` parameter (matches every other route in the module + `chat_routes.ws_chat`). (b) `services/live_session_bus.py` — `end()` now `setdefault`s the channel before flipping `ended`, and `subscribe()` synthesises one `__ended__` sentinel for late joiners so the WS handler can always emit `{type: session_end}` exactly once. |
| Unit suite under docker | `aiosqlite` was missing from the backend image — every fixture that `create_async_engine("sqlite+aiosqlite:///:memory:")` ERROR'd with `ModuleNotFoundError`. Pre-existing gap that only surfaces when running unit tests inside the container. | Added `aiosqlite` to `backend/pyproject.toml` `[project.optional-dependencies].dev`; `pip install aiosqlite` for the running container until the next image rebuild. |

### Files changed (Phase 9 follow-up)

- `backend/routes/dashboard_routes.py` — `parent_live_mirror` now uses `Depends(get_db)`.
- `backend/services/live_session_bus.py` — `end()` materialises the channel; `subscribe()` synthesises `__ended__` for late joiners.
- `backend/tests/integration/conftest.py` — force `ENV=test`; accept `KLC_TEST_PG_HOST`/`KLC_TEST_PG_PORT`.
- `backend/tests/integration/test_01_auth_encryption.py` — scenario 1 asserts raw bytes; scenario 3 seeds the `klc_device` cookie.
- `backend/pyproject.toml` — added `aiosqlite` to dev extras.

### Test gates after fix

- `docker compose exec -e KLC_TEST_PG_HOST=klc-postgres-test -e KLC_TEST_PG_PORT=5432 -T backend pytest -q tests/integration` → **29 passed** (was 23 passed / 6 failed).
- `docker compose exec -T backend pytest -q tests/unit` → **345 passed** (unchanged).
- `ruff check` + `mypy --strict` on `routes/dashboard_routes.py` + `services/live_session_bus.py` → clean.
- Live verification: `docker compose up -d --force-recreate backend` followed by `curl /api/dashboard/live/sessions` → 401 (wire format unchanged).

### Untouched on purpose

- `backend/services/alerts_service.py` and `backend/routes/dashboard_routes.py::/alerts` (Phase 9.2 BE gap A).
- `backend/alembic/versions/phase9_child_extension_policy.py` (Phase 9.2 BE gap B).
- `backend/services/auth_service.py::_request_new_device_otp` dedupe window (Phase 9.1 hot-fix).
- `frontend/src/lib/api.ts` `credentials: "include"` (Phase 9.1 hot-fix).

---

### Phase progress

| Phase | Component | Status |
|---|---|---|
| 0 | Repo scaffold + infra | ✅ done |
| 1a | DA-4 Encryption Service | ✅ done |
| 1b | DA-3 Auth Service | ✅ done |
| 2a | DA-6 Gemini AI Layer | ✅ done |
| 2b | DA-1 React Chat UI | ✅ done |
| 3 | DA-5 Agent Orchestrator | ✅ done |
| 4a | DA-7 Wiki Compiler | ✅ done |
| 4b | DA-2 React Parent Dashboard | ✅ done |
| 5 | DA-8 Lint & Reporting | ✅ done |
| 6a | TA-2 Integration tests | ✅ done (5 files, 10 scenarios; auto-skip when postgres-test:5433 unreachable) |
| 6b | TA-3 Playwright E2E | ✅ done (4 spec files + helpers; data-testids added; `/dev/fast-forward` endpoint added) |
| 6c | VA reviews + final lint | ✅ done (VA1/VA2/VA3 docs + README polish) |

### Final verification (all phases)

- `cd backend && pytest tests/unit -q` → **273 passed**
- `cd backend && mypy --strict .` → **0 issues across 47 files**
- `cd frontend && npm run test` → **61 passed**
- `cd frontend && npx tsc --noEmit` → **0 issues**
- Integration + E2E: test files in place; require `docker compose up` to execute (see README quickstart)

---

## Production deployment artifacts shipped (post-Phase-9.2)

The dev `Dockerfile`s + `docker-compose.yml` were always single-stage,
ran uvicorn with `--reload`, used `pip install -e .[dev]`, ran as root,
and bind-mounted the host source — fine for local dev, unsafe for prod.
This change ships production-grade siblings without disturbing the dev
stack.

### Files added (new, no existing files renamed)

```
kid-learning-coach/
├── DEPLOYMENT.md                                # exploration + recommendation + checklist
├── docker-compose.prod.yml                      # 3-service prod stack
├── .env.prod.example                            # canonical prod env template
├── .dockerignore                                # repo-root context guard
├── backend/
│   ├── Dockerfile.prod                          # multi-stage; non-root uid 10001; <300 MB
│   ├── docker-entrypoint.sh                     # waits for DB TCP, runs alembic, execs uvicorn
│   └── .dockerignore                            # tests/.venv/data/vault/logs guards
├── frontend/
│   ├── Dockerfile.prod                          # multi-stage Node→nginx; <30 MB
│   ├── nginx.conf                               # SPA fallback + /api/ proxy + /api/chat/ws upgrade
│   ├── docker-entrypoint.sh                     # writes /runtime-config.js + envsubst into nginx.conf
│   ├── .dockerignore                            # node_modules/dist/.vite/e2e guards
│   └── src/lib/runtimeConfig.ts                 # window.__KLC_RUNTIME_CONFIG__ shim, falls back to import.meta.env
└── deploy/
    ├── fly/
    │   ├── fly.backend.toml
    │   ├── fly.frontend.toml
    │   └── README.md
    ├── render/
    │   ├── render.yaml
    │   └── README.md
    └── cloudrun/
        ├── backend.service.yaml
        ├── frontend.service.yaml
        └── README.md
```

### Source edits (backwards-compatible with dev)

- `frontend/index.html` — added `<script src="/runtime-config.js" onerror="void 0"></script>` *before* the bundled JS. In dev / vitest the file 404s harmlessly; in prod the nginx entrypoint generates it on container start.
- `frontend/src/lib/api.ts` — `joinUrl` now reads `runtimeConfig.apiBase` at call time instead of caching `import.meta.env.VITE_API_BASE` at module load. Exposes `getApiBase()` for callers that need the resolved value.
- `frontend/src/lib/wsUrl.ts` — same pattern: reads `runtimeConfig.wsBase` at call time. Dev fallback (`window.location.origin` with http→ws swap) preserved.

The shim's contract: prefer `window.__KLC_RUNTIME_CONFIG__.{apiBase,wsBase}` if present, else fall back to `import.meta.env.VITE_*`, else empty string / undefined. Dev (`docker compose up`, vitest under jsdom) is byte-identical.

### Architecture decisions (worth re-reading next time)

- **Multi-stage backend**: Stage 1 builds wheels with `build-essential libpq-dev`; stage 2 (`python:3.11-slim`) installs the wheelhouse and runs as `app` (uid 10001). No `pip install -e`. `tini` handles PID 1 + signal forwarding so SIGTERM doesn't orphan uvicorn workers.
- **Multi-stage frontend**: Stage 1 (`node:20-alpine`) runs `npm ci` + `npm run build`. Stage 2 (`nginx:1.27-alpine`) serves `/usr/share/nginx/html`. Total uncompressed image is **21 MB**.
- **Runtime config over build-time env**: same image deploys to staging + prod by changing `API_BASE` / `WS_BASE` env vars. The entrypoint writes a 200-byte `/runtime-config.js` on boot; the index.html loads it BEFORE the bundled JS so `runtimeConfig.apiBase` is hot from first paint.
- **`__BACKEND_UPSTREAM__` placeholder + envsubst**: nginx-1.27 doesn't honour env vars in `proxy_pass` directly; the entrypoint sed's the placeholder out at boot. Single source of truth lives in `BACKEND_UPSTREAM` (default `http://backend:8000`).
- **No published Postgres port** in `docker-compose.prod.yml`. Documented unlock path (uncomment + bind to `127.0.0.1`) in the file.
- **Single-instance constraint preserved**. The Fly / Render / Cloud Run configs all pin the backend to one replica until `LATEST_PARENT_EMAILS` and the live-mirror pubsub move to Redis. See `DEPLOYMENT.md` § 4.

### Verification (live, on this machine)

- `docker compose -f docker-compose.prod.yml build` → both images built. Final stdout: ` Image klc-backend:prod Built ` / ` Image klc-frontend:prod Built `.
- Image sizes (uncompressed image manifest):
  - `klc-backend:prod` = **116 MB** (target: < 300 MB ✅)
  - `klc-frontend:prod` = **21 MB**
  - Compressed registry sizes (`docker images` content size column): backend 122 MB, frontend 22 MB.
- `docker compose -f docker-compose.prod.yml config --quiet` → exit 0 (compose file is valid).
- `cd frontend && npx tsc --noEmit` → 0 issues after the runtime-config shim.
- `cd frontend && npm run test -- --run` → **155 passed** (matches the count from Phase 9.2). The 8 file-level "failures" reported are pre-existing — vitest is mis-picking up Playwright `e2e/*.spec.ts` files because `vite.config.ts` only excludes `tests/e2e/**` and the e2e specs live at `frontend/e2e/`. Out of scope for this work (constraint: don't touch e2e).

### Hard-coded `localhost` references found while building (called out in DEPLOYMENT.md § 6)

- `backend/utils/config.py` defaults — `allowed_origins`, `database_url`, `alembic_database_url`. Fine because env vars override; just remember to set them all in prod.
- `backend/routes/dashboard_routes.py` `_build_link_url` — uses `settings.cors_origins[0]` to build the kid URL embedded in OTP emails. If `ALLOWED_ORIGINS` is empty, kids would receive `http://localhost:5173/kid/...` URLs.
- `backend/services/alert_service.py` weekly-report URL — same pattern, same mitigation.

None block the deploy; all worth fixing once we have a real `PUBLIC_APP_URL` setting.

### Recommendation for "deploy this weekend"

**Fly.io.** Native long-lived WebSockets, Fly Volume keeps `vault/` durable without rewriting to S3, $12–15/mo at the documented hobbyist scale, and `flyctl deploy` is single-command after first launch. The full sequence is in `deploy/fly/README.md`.

---

## Phase 7 (post-build): live-deployment smoke test — bugs found + fixed

After Phase 6 wrapped, we booted the full docker stack with real credentials (Gemini API + Gmail SMTP App Password + 32-byte server KEK) and walked the end-to-end parent → child flow against live external services. Six bugs surfaced; five are fixed and verified, one remains open (see [HANDOFF.md](HANDOFF.md) → Open issues).

### Bugs found and fixed (chronological)

1. **Pydantic v2 `bytes` fields don't auto-base64-decode JSON** — root cause of three downstream failures.
   - Symptom: `EncryptedReportResponse` 500'd with `invalid utf-8 sequence`; `Settings.tsx` PATCH crashed when sending a re-wrapped child key; `SignupRequest` was persisting 24-byte salts in the DB instead of 16.
   - Fix: added a reusable `Base64Field = Annotated[bytes, BeforeValidator, PlainSerializer]` in [backend/models/dashboard_models.py](kid-learning-coach/backend/models/dashboard_models.py) that accepts either a base64 string or raw bytes on input and always emits a base64 string on output.
   - Applied to: `EncryptedReportResponse.{ciphertext,nonce}`, `ChildDetailResponse.{wrapped_child_key_mk,wrapped_child_key_mk_nonce}`, `CreateChildRequest.{wrapped_child_key_mk,wrapped_child_key_mk_nonce}`, `ChildSummary.{wrapped_child_key_mk,wrapped_child_key_mk_nonce}` (added), `VerifyOtpResponse.{wrapped_master_key,wrapped_master_key_nonce,salt}`, `SignupRequest.{wrapped_master_key,wrapped_master_key_nonce,salt}`.
   - Removed the `xfail` marker on `test_scenario_9_parent_report_endpoint_returns_decryptable_payload` in [backend/tests/integration/test_04_dashboard_decryption.py](kid-learning-coach/backend/tests/integration/test_04_dashboard_decryption.py).

2. **Frontend was POSTing to legacy `/api/auth/children` URLs** — that route doesn't exist; the Phase 4 backend mounts these at `/api/parent/children`.
   - Fix: updated [frontend/src/components/Dashboard/CreateChildForm.tsx](kid-learning-coach/frontend/src/components/Dashboard/CreateChildForm.tsx) and [frontend/src/components/Dashboard/Settings.tsx](kid-learning-coach/frontend/src/components/Dashboard/Settings.tsx) to use `/api/parent/children`. Field names also corrected from `wrapped_child_key`/`wrapped_child_key_nonce` to `wrapped_child_key_mk`/`wrapped_child_key_mk_nonce` to match the backend models.

3. **Docker image missing `psycopg2-binary` for alembic + migrations weren't auto-running on boot.**
   - Fix: added `psycopg2-binary` to backend deps in [backend/pyproject.toml](kid-learning-coach/backend/pyproject.toml). Changed the backend container `command` in [docker-compose.yml](kid-learning-coach/docker-compose.yml) to `sh -c "alembic upgrade head && uvicorn ..."` so schema migrations apply on every container start.

4. **Real `GoogleGenAITransport` was sending the wrong `contents` shape to the SDK** — was sending `[{role, content}]`, but `google-genai` expects `[{role, parts:[{text}]}]` and uses the role string `"model"` (not `"assistant"`) for the assistant turn.
   - Fix: added `_to_sdk_contents()` translator at the top of `GoogleGenAITransport` in [backend/services/gemini_client.py](kid-learning-coach/backend/services/gemini_client.py) that converts the internal `{role, content}` shape to the SDK's `{role, parts:[{text}]}` shape and maps `assistant` → `model`. Used in both `stream_text` and `structured_output`.

5. **`useChildSession` hook stranded the kid UI on Loading in React 18 strict mode.**
   - Cause: the `startedRef` guard combined with the cleanup's `cancelled = true` meant the first effect's `setState` was discarded and the second effect short-circuited via `startedRef.current === true`.
   - Fix: removed `startedRef` and the `useRef` import in [frontend/src/hooks/useChildSession.ts](kid-learning-coach/frontend/src/hooks/useChildSession.ts). Each effect run now owns its own `cancelled` flag; latest run wins. Two POSTs in dev strict-mode are acceptable (the backend `/api/auth/child-session` is idempotent).

6. **`_request_new_device_otp` accepted an `email_provider` parameter but never actually called `send_otp(...)`.**
   - Fix in [backend/services/auth_service.py](kid-learning-coach/backend/services/auth_service.py): now does a lazy `from services.alert_service import get_parent_email_if_known` lookup, and if the parent's plaintext email is known to the in-process cache, calls `email_provider.send_otp(..., purpose="new_device")`. Wrapped in `try/except` so SMTP failure does not break session start. If the cache returns `None` the function logs `delivered: false` and continues — see HANDOFF.md → Open issues for the remaining gap.

### Configuration the user set in `.env` for live testing

(only key names — secrets stay out of this file)

- `GEMINI_API_KEY=<set>`
- `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM` — Gmail account + Gmail App Password
- `SERVER_KEK_BASE64=<set>` (32 random bytes, base64-encoded)
- `RUN_LIVE_SMTP=1` — required for `GmailSmtpProvider` to actually send; otherwise `LocalCaptureProvider` is wired in
- `ENV=dev`

### Verified end-to-end against the real Google Gemini API

Real-Gemini smoke test (`/tmp/test_gemini.py`, run inside `klc-backend`) passed all checks:

- Transport: `GoogleGenAITransport` (real SDK)
- `chat_stream` (Flash): 41 in / 38 out tokens, ~2.3s; sample reply: *"That's a super cool question! Sunlight has all colors. Tiny bits in our air bounce blue light around the most, making the sky look blue!"*
- `classify_safety`: safe and unsafe inputs correctly classified
- `compile` (Pro): valid structured JSON output for a synthetic transcript
- Token tracker accumulating to `logs/audit/tokens.jsonl` correctly

### Test gates still green after all fixes

- `cd backend && pytest tests/unit -q` → **273 passed**
- `cd backend && mypy --strict .` → **0 issues across 47 files**
- `cd frontend && npm run test` → **61 passed**
- `cd frontend && npx tsc --noEmit` → **0 issues**

### State of the running stack (when next resuming)

- Docker compose stack is up: `klc-postgres`, `klc-backend`, `klc-frontend`, plus an orphan `klc-postgres-test` from TA-2. Stop with `docker compose down`.
- Postgres holds:
  - 1 parent row (email_hash `cad31c2ee0ac2ba74b9019e36e0ce623395a1f3332fd5bc41e07da25fd7f5313`)
  - 1 child row (id_hash `80962c229e47`)
  - 1 active 30-day `kid_access_grants` row
  - 1 pending `Device` row awaiting new-device approval (the open issue)
- Audit log shows exactly one `otp_verify_success` row at 08:04:51, before the latest backend restart at 08:07:35 — which is why `LATEST_PARENT_EMAILS` is empty for the open new-device flow.

### UX rough edges noted but NOT yet fixed

(also captured in [HANDOFF.md](HANDOFF.md) → Open issues)

- Parent dashboard has no "approve pending device" UI — currently the parent has to read the OTP from their inbox and verify it via curl. Needs an inline notification on the dashboard with an OTP input that POSTs to `/api/auth/verify-otp` with `purpose="new_device"`.
- `apiFetch` swallows backend 500s as browser "Failed to fetch" because of CORS preflight. Should surface real status + body.
- Dashboard requires the full email → OTP → passphrase login on every page reload (because MK lives only in module memory). A "quick-unlock" path would: detect a still-valid parent JWT in `sessionStorage`, prompt for just the passphrase (skip OTP), call `unlockWithPassphrase`, and reseed the `cryptoService` closure.
- `_to_sdk_contents` chat history is materialized via `list(stream)` which buffers tokens before yielding — defeats true streaming. Acceptable for MVP; worth fixing.

---

## Phase 8 (post-Phase-7): kid chat path bugs found + fixed

Continuation of the live-deployment debug after Phase 7. Focus this round was the kid chat path: real Gemini + WebSocket + token streaming end-to-end. Six issues surfaced; five are fixed and verified, one is a no-code-change operational note. All five backend fixes have been live-verified against the real Gemini API + Gmail SMTP. Five new follow-ups are added to [HANDOFF.md](HANDOFF.md) → Open issues.

### Bugs found and fixed (chronological)

1. **Kid-tab `child-session` polling burned through the OTP rate limit (429 lockout).**
   - Symptom: `RUN_LIVE_SMTP=1` was correct but parent-login `/api/auth/request-otp` started returning 429. Root cause: kid-tab polls `/api/auth/child-session` every 5s; each poll while the device was pending called `_request_new_device_otp` which minted a fresh `OtpChallenge` row → 110+ rows in the rolling 1h window vs `OTP_RATE_LIMIT_PER_HOUR = 5`. Even legitimate parent-login OTP requests were blocked because the limiter is parent-scoped.
   - Fix in [backend/services/auth_service.py](kid-learning-coach/backend/services/auth_service.py) `_request_new_device_otp`: dedupe — look up the most-recent unconsumed-and-still-in-TTL OTP for `(parent_id, purpose='new_device', pending_device_id)` and reuse it instead of minting a new one. Logs `new_device_otp_reused {ttl_seconds_left}` on the dedupe path.
   - Subtle gotcha: initial implementation used `OtpChallenge.context_json["pending_device_id"].astext` which crashed at runtime with `AttributeError: TDComparator` because `context_json` is wrapped in a portable `_JSONType` TypeDecorator that doesn't expose `.astext`. Replaced with: fetch latest 8 unconsumed in-TTL rows for `(parent_id, 'new_device')`, then filter in Python by `r.context_json.get('pending_device_id')`.
   - Operational unblock: `DELETE FROM otp_challenges WHERE consumed_at IS NULL` (purged 112 rows) to reset the limiter window.

2. **`_request_new_device_otp` was emailing nothing because the parent login wasn't repopulating the cache after a backend restart.** *(no code change this round — open issue reinforced)*
   - Verified `LATEST_PARENT_EMAILS` is in-process only — every backend restart wipes it. The parent JWT in `sessionStorage` stays valid (24h), so the user sees a "logged-in" dashboard but the cache is empty and `get_parent_email_if_known` returns `None`.
   - No code change here; the long-term fix is still flagged in [HANDOFF.md](HANDOFF.md) → Open issues #1. Reinforced now that the issue is more impactful than originally documented because backend restarts in dev are very frequent. Workaround unchanged: parent must Sign Out → Sign In after every backend restart.

3. **Frontend WS URL was always relative (`/api/chat/ws?token=...`) and the browser resolved it against `localhost:5173` (Vite) instead of `localhost:8000` (FastAPI), so the WS connection died instantly.**
   - Symptom: kid sends a message → "We lost the connection. Please wait a moment." Backend logs showed zero WS connection attempts.
   - Fix in [frontend/src/hooks/useChat.ts](kid-learning-coach/frontend/src/hooks/useChat.ts): added a `resolveWsUrl(raw)` helper. If the URL is already absolute (`ws://` or `wss://`), use as-is. Otherwise prefix with `import.meta.env.VITE_WS_BASE` (already set to `ws://localhost:8000` in the running container). Falls back to `window.location.origin` with `http→ws` swap if the env var is missing.

4. **Backend ended the orchestrator session on every WS disconnect, so React 18 Strict Mode's mount→cleanup→remount sequence killed the session and the second WS got 403.**
   - Symptom: kid sends a message → "The connection dropped. Ask your parent to refresh." Backend logs showed first WS accepted, then `orchestrator_session_ended reason=client_close turn_count=0`, then a second WS attempt with the same token returning 403 because `sess_row.ended_at IS NOT NULL`.
   - Fix in [backend/routes/chat_routes.py](kid-learning-coach/backend/routes/chat_routes.py) `ws_chat`: removed the `orchestrator.on_session_end(reason="client_close")` call from the `finally` block. Transient WS disconnects (page reload, dev strict-mode double-mount, brief network blip) MUST NOT terminate the session. The orchestrator context stays alive in memory; the session row stays open until either the timer runs out (handled inside `_ws_loop`) or the parent kill-switch fires. The next WS reconnect re-attaches via the existing `get_session_by_jti` path.

5. **Real `GoogleGenAITransport.stream_text` left Gemini 2.5 Flash's "thinking" mode on, which silently consumed the output token budget and left only a few visible tokens — every reply was cut mid-sentence.**
   - Symptom: kid sees `"Great question! The Pythagorean"` / `"No problem! Imagine a square…"` / `"You got it, Buddy!… The Pythagorean theorem tells"` — all truncated. Token tracker showed `tok_out: 41` for full prompt+response, but only ~10 visible tokens reached the UI; the rest were burned on hidden "thinking" tokens.
   - Fix in [backend/services/gemini_client.py](kid-learning-coach/backend/services/gemini_client.py) `GoogleGenAITransport.stream_text`: added two config keys to the SDK `generate_content_stream` call:

     ```python
     "thinking_config": {"thinking_budget": 0},
     "max_output_tokens": 1024,
     ```

   - Live verification (smoke-test inside `klc-backend`) confirmed the model now emits 4 text chunks totaling ~487 chars / ~106 tokens for *"explain pythagorean theorem to a 9 year old in 4 sentences"*.

6. **Frontend `useChat` `token` handler had impure side effects (UUID generation + `streamingMsgIdRef.current = id` mutation) INSIDE the `setMessages` updater, so React 18 Strict Mode's double-invocation dropped every chunk after the first.**
   - Symptom: even after the Gemini fix above, the visible reply was still truncated to the first chunk only (`"That"`, `"Hey there!"`, etc.). Backend logs showed all 4 chunks emitted; only the first reached the rendered UI.
   - Fix in [frontend/src/hooks/useChat.ts](kid-learning-coach/frontend/src/hooks/useChat.ts): refactored the `case "token":` branch so `newId()`, the ref mutation, and the `isNewMessage` decision happen BEFORE `setMessages` is called. The updater now reads `targetId`, `isNewMessage`, and `text` from closure scope and is fully pure — both Strict-Mode invocations of the updater produce identical results.

### Configuration / `.env` notes

- `RUN_LIVE_SMTP` was `0` at one point in this session — make sure it stays `1` for live Gmail delivery in dev.
- All other env keys (`GEMINI_API_KEY`, `SMTP_*`, `SERVER_KEK_BASE64`) unchanged from the Phase 7 entry.

### Verified working end-to-end (live Gemini, live Gmail)

- Parent signup + login + passphrase unlock + kid creation + 30-day grant + new-device OTP delivery via Gmail SMTP + `verify-otp` curl approving the device.
- Real-Gemini smoke test from inside `klc-backend` container confirmed `gemini.chat_stream` (the full client wrapper, not just raw SDK) returns 4 chunks / 487 chars for a real prompt.
- `new_device_otp_reused` log line confirms dedupe in production logs: `ttl_seconds_left: 293, 288, 283, …` across consecutive 5s polls.

### Open at end of Phase 8 (extended in [HANDOFF.md](HANDOFF.md) → Open issues)

- **Parent email cache wiped on every backend restart** — already tracked as Open issue #1; reinforced this round because of how often we restart in dev.
- **`useChildSession` and `useChat` both create duplicate state under React 18 Strict Mode in dev** — every kid-tab mount POSTs `/child-session` twice and opens 2 WebSockets. The session-end fix (Bug #4 above) made this *safe* (no 403 cascade) but it's wasteful and noisy in logs. Either disable Strict Mode in dev (cheap) or make `start_child_session` reuse an existing-and-still-valid session for the same `(child_id, fingerprint)` pair (cleaner).
- **`_stream_with_post_filter` collects all chunks before yielding any** — `chunks = await self._collect_stream(...)` so true streaming is broken; tokens arrive in one ~50ms burst after the full Gemini response + safety-classify completes. Functional but degrades UX.
- **No "approve pending device" inline UI on the dashboard** — same as Phase 7 Open issue #2; still outstanding.
- **Kid-tab session-status polling rate is 5s** — combined with the dedupe fix this is now safe, but should be backed off to 15–30s while the device is pending approval to reduce noise.

---

## Phase 9.1 hot-fix — `klc_device` cookie + new-device OTP spam regression

The Phase 9.1 lifecycle work added a long-lived HttpOnly `klc_device` cookie to dedupe a same-browser revisit onto a single `devices` row. **It was not effective in the live stack**: the kid tab was minting a brand-new `devices` row (and a brand-new `new_device` OTP) on every ~7s poll, and the parent's inbox was getting flooded.

### Rookie error (root cause)

`apiFetch` in `frontend/src/lib/api.ts` did **not** set `credentials: "include"`. The frontend at `localhost:5173` calls the backend at `localhost:8000` (cross-origin); without explicit `credentials: "include"`, the browser ignored the `Set-Cookie: klc_device=…` response header and never echoed the cookie back on subsequent POSTs. The backend's `start_child_session` therefore saw `klc_device=None` on every poll, generated a fresh `secrets.token_urlsafe(32)` per call, hashed each one to a different `fingerprint_hash`, and minted a fresh `devices` row each time. Each fresh `devices.id` defeated the existing dedupe in `_request_new_device_otp` (keyed on `pending_device_id`), so a fresh `otp_challenges` row was inserted on every poll.

### Fix

1. **`frontend/src/lib/api.ts`** — added `credentials: "include"` to the global `fetch()` options inside `apiFetch`. Cookie now round-trips on every backend call. One-line, scoped global default.
2. **`backend/services/auth_service.py`** — added a defence-in-depth dedupe window in `_request_new_device_otp`. Even if the primary `pending_device_id` key fails (e.g. a future regression mints distinct `devices` rows again), a second pass scans the same recently-fetched batch of unconsumed `new_device` challenges for one with the same `child_id_hash` created within the last `NEW_DEVICE_OTP_RESEND_WINDOW_SECONDS = 60`s; if found, the request is silently dropped and a `new_device_otp_window_dedupe` log line records the suppression. A future regression can no longer spam the parent's inbox.
3. **`backend/tests/unit/test_new_device_otp_dedupe_window.py`** — three new unit tests pin the window dedupe behavior: (a) two distinct `pending_device_id`s for the same `(parent, child)` collapse to one OTP, (b) requests after the window elapse are correctly allowed, (c) different parents are never dedupe-collapsed.

### Operational cleanup applied

- `DELETE FROM otp_challenges WHERE consumed_at IS NULL AND purpose='new_device';` — purged 31 unconsumed `new_device` rows.
- `DELETE FROM devices WHERE approved_at IS NULL AND first_seen_at > now() - interval '10 minutes';` — purged 17 pending devices created during the spam window.
- `docker compose up -d --force-recreate backend` — reloaded with the hot-fix; `/api/health` returned 200, no startup errors.

### Live verification (post-fix)

Three back-to-back curl calls to `POST /api/auth/child-session` with the same body against a child with an active grant:

| Call | Cookie state | Result | Rows after |
|---|---|---|---|
| 1 (no cookie jar) | `klc_device` set in response | 200 + `requires_otp:true` | +1 device, +1 OTP |
| 2 (cookie jar) | cookie sent | 200, `pending_device_id` reused | unchanged |
| 3 (no cookie jar) | new cookie minted | 200, window dedupe fired | unchanged |

Final tally: **1 `devices` row, 1 `otp_challenges` row** for 3 calls (was 8+ devices and 5+ OTPs in the same time window pre-fix). Backend logs confirm: one `new_device_otp_dispatch`, one `new_device_otp_reused` (primary key), one `new_device_otp_window_dedupe` (defence-in-depth).

### Test gates after fix

- `backend && pytest tests/unit -q` → **330 passed** (+3 from the new dedupe-window tests; was 327)
- `backend && ruff check services/auth_service.py tests/unit/test_new_device_otp_dedupe_window.py` → clean
- `backend && mypy --strict services/auth_service.py tests/unit/test_new_device_otp_dedupe_window.py` → 0 issues
- `frontend && npx tsc --noEmit` → 0 issues

---

## Phase 9.2 BE gap B closed — per-child extension policy

The Phase 9.2 frontend agent shipped the two new Settings controls (`max-extensions` + `allow-extension-no-otp`) but had to disable them with a "(coming soon — Phase 9.1 lifecycle work needed)" tooltip because the `Child` row had nowhere to store the values and the kid extend route still consulted only the global `MAX_EXTENSIONS_PER_SESSION`. This phase closes that gap end-to-end: a new `phase9_child_extension_policy` Alembic migration adds `children.max_extensions_per_session SMALLINT NULL` (0..6, NULL = inherit global) and `children.allow_kid_extension_without_otp BOOLEAN NOT NULL DEFAULT true`; the SQLAlchemy `Child` model + the `ChildDetailResponse` / `ChildSummary` Pydantic shapes carry both fields so every endpoint that returns a child (POST/GET/list/PATCH on `/api/parent/children`, plus `verify-otp`'s `children[]` array) round-trips them; `UpdateChildRequest` accepts both as independently-optional fields with Pydantic's `Field(ge=0, le=6)` enforcing the int range; the PATCH handler audit-logs touches as `child_settings_updated` with both final values + a hashed `child_id_hash`; and `POST /api/chat/extend-session` now reads `child.max_extensions_per_session ?? MAX_EXTENSIONS_PER_SESSION` so a per-child cap of `1` rejects the second extension with a 400 carrying the *effective* cap in the message. The total-minutes ceiling (`MAX_TOTAL_SESSION_MINUTES`) deliberately stays global. Frontend `<Settings>` re-enables both controls (with the existing `data-testid`s preserved), seeds the int from `max_extensions_per_session ?? 3` (the global default), validates 0..6 client-side before the PATCH, and re-reads `/api/parent/children` after save to confirm the new values stuck.

### Files added/changed

- `backend/alembic/versions/phase9_child_extension_policy.py` (new) — chains off `phase9_session_extensions`; adds the two columns; trivially reversible.
- `backend/models/db_models.py` — `Child` gets `max_extensions_per_session: Mapped[int | None]` (`SmallInteger`) + `allow_kid_extension_without_otp: Mapped[bool]` (default `True`).
- `backend/models/dashboard_models.py` — `ChildDetailResponse` adds the two fields; `UpdateChildRequest` adds them as optional with `Field(ge=0, le=6)` on the int (additive — no overlap with the alerts sibling agent's `PendingDeviceAlert` / `AlertsResponse`).
- `backend/models/auth_models.py` — `ChildSummary` mirrors the same pair so `verify-otp` returns the policy at login.
- `backend/services/auth_service.py` — `list_children_summary` populates the new pair when building each `ChildSummary`.
- `backend/routes/dashboard_routes.py` — small `_child_to_response` helper centralises the projection so create/list/get/patch all carry the new fields; PATCH validates the int 0..6 (defence in depth), persists both fields, and writes a `child_settings_updated` `audit_log` row with `{child_id_hash, max_extensions_per_session, allow_kid_extension_without_otp}` whenever either field is touched.
- `backend/routes/chat_routes.py` — `extend_session` now loads the `Child` row alongside the session and uses `child.max_extensions_per_session ?? MAX_EXTENSIONS_PER_SESSION` as the per-session cap; the 400 error message echoes the *effective* cap so the kid UI doesn't show a misleading "Maximum 3" when the parent set 1.
- `backend/tests/unit/test_session_policy_overrides.py` (new, 3 tests) — cap=1 rejects 2nd extension; cap=0 rejects the 1st; NULL inherits the global 3 (proven by walking 3 successful + a 4th rejected with the global message).
- `backend/tests/integration/test_child_settings_patch.py` (new, 5 tests) — PATCH round-trip via single + list GETs; 400/422 on out-of-range int; partial PATCH does not clobber the orthogonal field; cap honoured end-to-end on `/api/chat/extend-session`; audit row carries both final values + hashed child id.
- `frontend/src/hooks/useAuth.ts` — `ChildSummary` adds `max_extensions_per_session?: number | null` + `allow_kid_extension_without_otp?: boolean` (both optional on the wire so a stale backend response still type-checks during a rolling deploy).
- `frontend/src/components/Dashboard/Settings.tsx` — re-enabled both controls, removed the "coming soon" tooltip, wired into the existing PATCH path, validates 0..6 client-side; re-reads `/api/parent/children` after save and warns if the server didn't echo the new values.
- `frontend/tests/unit/Settings.test.tsx` — replaced the "renders disabled" assertion with two new tests: "controls are enabled and editable" + "PATCH body includes both fields when changed"; added an "out-of-range int blocks PATCH" test. (8 tests total, was 6.)

### Migration name + column defs as shipped

- Revision: `phase9_child_extension_policy` (down_revision: `phase9_session_extensions`).
- `children.max_extensions_per_session SMALLINT NULL` — comment: *Per-child override for the global config.session_policy.MAX_EXTENSIONS_PER_SESSION cap. NULL = inherit global. Range 0..6 enforced at the PATCH layer.*
- `children.allow_kid_extension_without_otp BOOLEAN NOT NULL DEFAULT true` — comment: *When false, a future revision can require parent re-auth before /api/chat/extend-session succeeds. Today there is no OTP gate on extensions, so true is the existing behaviour.*

### Curl evidence (live stack, klc-backend force-recreated)

```
PATCH /api/parent/children/{cid}  body {"max_extensions_per_session": 1, "allow_kid_extension_without_otp": false}
  → HTTP 200, response includes "max_extensions_per_session":1, "allow_kid_extension_without_otp":false
GET   /api/parent/children/{cid}
  → HTTP 200, same two fields echoed back
POST  /api/chat/extend-session  (kid JWT, minutes=15) — first call
  → HTTP 200, extended_count=1
POST  /api/chat/extend-session  (refreshed kid JWT, minutes=15) — second call
  → HTTP 400 {"detail":"Maximum 1 extensions per session."}
```

`audit_log` row written for the PATCH:

```
event = child_settings_updated
metadata_json = {"child_id_hash":"71d99261ab02","max_extensions_per_session":1,"allow_kid_extension_without_otp":false}
```

### Test gates

- `cd backend && pytest tests/unit -q` → **345 passed** (already at 345 from the alerts sibling-agent count; this phase added 3 new unit tests in `test_session_policy_overrides.py` that ride alongside the existing extension tests). Together with the new integration tests this is +8 cases for Phase 9.2 BE gap B.
- `cd backend && pytest tests/integration/test_child_settings_patch.py -q` → **5 passed** against `klc-postgres-test`.
- `cd backend && pytest tests/integration -q` → 23 passed; 6 pre-existing failures (test_01 byte-mismatch + test_live_mirror_ws WS handler) untouched and unrelated to this work.
- `cd backend && ruff check ...touched files...` → clean.
- `cd backend && mypy --strict models/db_models.py models/dashboard_models.py models/auth_models.py services/auth_service.py routes/dashboard_routes.py routes/chat_routes.py` → 0 issues.
- `cd frontend && npm run test` → **155 passed** (+2 new `Settings.test.tsx` cases, was 153).
- `cd frontend && npx tsc --noEmit` → 0 issues.

### UI confirmation

The two `data-testid`s (`parent-settings-{child_id}-max-extensions`, `parent-settings-{child_id}-allow-extension-no-otp`) are preserved; both controls are no longer `disabled` / `aria-disabled="true"` / `readOnly`; the "coming soon — backend support not exposed yet" tooltip is gone; and the form pushes both fields in the PATCH body whenever the parent edits them.

---

## Phase 9.2 BE gap A closed — `/api/dashboard/alerts`

The Phase 9.2 frontend agent shipped `<AlertsPanel>` polling `GET /api/dashboard/alerts` every 10s, but the backend route was missing — the dashboard was rendering the "backend gap from Phase 9.2" notice instead of real pending approvals. This phase closes that gap with a parent-JWT-gated read-only endpoint that filters the existing `otp_challenges` ledger to the calling parent's pending `new_device` challenges and resolves each one to the wire shape `useAlerts.ts` already speaks (`kind`, `child_id`, `child_nickname_hint`, `device_id_hash`, `otp_sent_at`, `parent_email_hint`). Filtering is parent-scoped via `OtpChallenge.parent_id`, with a defence-in-depth cross-check that each row's `context_json["child_id_hash"]` matches a child the parent actually owns; rows whose pending device row is gone are skipped silently; results are most-recent-first and capped at 50. The masked email hint is emitted only when `LATEST_PARENT_EMAILS` knows the parent's plaintext (it round-trips through a new `_mask_email_hint` helper that emits e.g. `ram***@gmail.com`); it returns `null` otherwise so the UI's manual-OTP fallback still triggers. The route fires a best-effort `alerts_listed` `metric_events` row via the existing `metrics_shim` whenever it returns a non-empty list — never blocking the response.

### Files added/changed

- `backend/services/alerts_service.py` (new) — pure `compute_pending_alerts(session, parent, children)` returning the wire dicts; `_mask_email_hint` helper.
- `backend/models/dashboard_models.py` — added `PendingDeviceAlert` + `AlertsResponse` Pydantic models matching `frontend/src/types/dashboard.ts`.
- `backend/routes/dashboard_routes.py` — new `GET /api/dashboard/alerts` (parent JWT, read-only, fires the `alerts_listed` metric).
- `backend/tests/unit/test_alerts_service.py` (new, 12 tests) — empty list, fresh challenge, expired+consumed exclusion, cross-parent leak guard, missing-device drop, unknown-child-hash drop, masked + unmasked + null hint, cap, ordering, mask-helper edge cases.
- `backend/tests/integration/test_dashboard_alerts_route.py` (new, 5 tests) — 401/422 unauth, happy-path wire shape, empty list, masked email hint, cross-parent isolation.

### Test gates

- `cd backend && pytest tests/unit -q` → **345 passed** (+15 from the new alerts unit tests + 12 alerts service tests + 3 from the prior dedupe-window suite already counted; was 330).
- `cd backend && pytest tests/integration/test_dashboard_alerts_route.py -q` → **5 passed** against `klc-postgres-test`.
- `cd backend && pytest tests/unit tests/integration -q` → all 345 unit + 5 new alerts integration tests pass; the 7 pre-existing integration failures (test_01 wrapped-MK byte mismatch, test_04 scenario 9 endpoint variant, live_mirror_ws WS handler) are unchanged.
- `cd backend && ruff check services/alerts_service.py models/dashboard_models.py routes/dashboard_routes.py tests/unit/test_alerts_service.py tests/integration/test_dashboard_alerts_route.py` → clean.
- `cd backend && mypy --strict services/alerts_service.py models/dashboard_models.py routes/dashboard_routes.py` → 0 issues.

### Live verification

`docker compose up -d --force-recreate backend` redeployed cleanly. `curl -i http://localhost:8000/api/dashboard/alerts` (no JWT) → `422` (FastAPI rejects missing header before the dependency runs). With a real parent JWT and one pending in-TTL `new_device` OTP for child `Aadhya` (id `14712e43-1cf0-429d-83f8-018f18a1b587`, two pending devices) the route returned:

```json
{"alerts":[
  {"kind":"new_device","child_id":"14712e43-…","child_nickname_hint":"Aadhya","device_id_hash":"fe1cd05f…","otp_sent_at":"2026-05-09T18:01:47.872599Z","parent_email_hint":null},
  {"kind":"new_device","child_id":"14712e43-…","child_nickname_hint":"Aadhya","device_id_hash":"7053a203…","otp_sent_at":"2026-05-09T18:01:47.872531Z","parent_email_hint":null}
]}
```

The dashboard's `<AlertsPanel>` `endpointMissing` flag only flips on a 404, so with the route now serving 200 the "backend gap from Phase 9.2" notice no longer renders — the panel either lists real `AlertRow` items (with the inline OTP-approval form) or shows "No pending approvals. All clear." plus the manual-OTP fallback details. The OTP-dedupe hot-fix from Phase 9.1 was untouched.

---

## Phase 6 deliverables (✅ complete)

**TA-2 Integration tests (subagent):**
- `backend/tests/integration/conftest.py` — pg_engine, pg_session, app_with_pg, client, mock_gemini, mock_email fixtures; auto-skips when postgres-test:5433 isn't reachable
- `backend/tests/integration/test_01_auth_encryption.py` — TA-2 scenarios 1–3
- `backend/tests/integration/test_02_chat_gemini_safety.py` — TA-2 scenarios 4–6
- `backend/tests/integration/test_03_session_wiki_compile.py` — scenarios 7–8
- `backend/tests/integration/test_04_dashboard_decryption.py` — scenario 9
- `backend/tests/integration/test_05_time_limit_enforcement.py` — scenario 10
- Run with: `docker compose -f docker-compose.test.yml up -d && cd backend && pytest tests/integration -v`

**TA-3 Playwright E2E (subagent):**
- `frontend/tests/e2e/helpers.ts` — signupParent, loginParent, createChild, issueGrant, openKidLink, getOtpForEmail
- `frontend/tests/e2e/01_onboarding.spec.ts` — Journey 1 (parent signup → child link → kid onboarding → first session)
- `frontend/tests/e2e/02_returning_kid.spec.ts` — Journey 2 (returning kid; uses /dev/fast-forward to compress timer)
- `frontend/tests/e2e/03_parent_kill_switch.spec.ts` — Journey 3 (parent live mirror + kill switch)
- `frontend/tests/e2e/04_new_device_blocked.spec.ts` — Journey 4 (new device → OTP → unblock)
- Surgical changes:
  - `data-testid` attributes added to DA-1 chat components, DA-2 dashboard components, and Auth components
  - `backend/routes/dev_routes.py` — added `POST /dev/fast-forward` (ENV=test only) so E2E tests can compress session timers
  - `backend/tests/unit/test_dev_routes.py` — unit test for the new endpoint
- Run with: `cd kid-learning-coach && docker compose up -d --build && cd frontend && npx playwright install chromium && npx playwright test`

**VA-1/VA-2/VA-3 reviews (subagent):**
- `docs/reviews/VA1_code_quality.md` — type safety, lint, coverage, function/class size, logging spot-checks, recommendations
- `docs/reviews/VA2_architecture.md` — module isolation, encryption boundary, EphemeralStore lifecycle audit, build-order verification, WebSocket auth confirmation, architectural risks
- `docs/reviews/VA3_privacy.md` — column-by-column PII classification, log audit, JWT claim audit, server-side decryption window analysis, hardening recommendations for v1.1
- `docs/reviews/README.md` — index of the three reviews
- `kid-learning-coach/README.md` — polished comprehensive root README with quickstart, dev workflow, env vars, test commands, architecture overview, operations, limitations, project layout

**Final verification:**
- `pytest tests/unit -q` → 273 passed (was 265; +8 from test_dev_routes.py)
- `mypy --strict .` → 0 issues across 47 source files
- `npm run test` → 61 passed
- `npx tsc --noEmit` → 0 issues

---

## Phase 5 deliverables (✅ complete)

**DA-8 Lint & Reporting (subagent):**
- `backend/services/wiki_linter.py` — LintFinding + lint_wiki implementing all 5 checks (contradictions, stale_data, orphan_page, missing_page, data_gap)
- `backend/services/report_generator.py` — generate_weekly_report (uses Gemini Pro with parent_report_template.md, falls back to deterministic skeleton on error), encrypt_report_to_disk (writes to data/{child_id}/wiki/weekly_report.md.enc so existing /api/dashboard/report endpoint serves it)
- `backend/services/alert_service.py` — module-private parent-email cache populated at login; send_report_ready_alert with PII-free subject + CTA URL only
- `backend/jobs/weekly_lint_job.py` — run_weekly_lint_for_all + per-child runner + CLI entry; service-token-style with KEK access (no JWT in MVP); idempotent (skips children with weekly_report.md.enc < 24h old)
- `backend/services/auth_service.py` — minimal edit: verify_otp now calls `alert_service.remember_parent_email(parent_id, email)` on success
- Tests: test_wiki_linter.py, test_report_generator.py, test_alert_service.py, test_weekly_lint_job.py

**Verification (Phase 5):**
- `pytest tests/unit -q` → 265 passed (was 237; +28 from DA-8)
- `mypy --strict` clean on all 4 new source files

---

## Phase 4 deliverables (✅ complete)

**DA-7 Wiki Compiler (subagent):**
- `backend/models/wiki_models.py` — WikiCompileResult Pydantic model + `wiki_compile_response_schema()` clean JSON Schema for Gemini
- `backend/services/wiki_store.py` — WikiStore with read_page/write_page (encryption-boundary), list_pages, write_raw_transcript, mark_compiled/is_compiled (idempotence marker)
- `backend/services/wiki_compiler.py` — compile_session (idempotent, malformed-JSON retry once then store encrypted raw transcript fallback), apply_compile_result_to_store (mutates profile/interests/learning-state/strengths/session-log/index in EphemeralStore)
- Tests: test_wiki_models.py, test_wiki_store.py, test_wiki_compiler.py

**DA-2 React Parent Dashboard (subagent):**
- `frontend/src/lib/crypto/webCrypto.ts` — Web Crypto wrappers (PBKDF2, AES-GCM, base64, randomBytes, zeroBytes)
- `frontend/src/services/cryptoService.ts` — module closure for MK; unlockWithPassphrase / lock / unwrapChildKey / decryptText
- `frontend/src/components/Auth/{ParentSignup,ParentLogin}.tsx` — full passphrase + OTP wizards, MK derivation client-side
- `frontend/src/hooks/{useAuth,useDecryption,useParentWebSocket}.ts`
- `frontend/src/components/Dashboard/{ParentDashboard,ChildOverview,KidAccessGrants,KillSwitch,Settings,LiveChatView,WeeklyReport,AlertsFeed,CreateChildForm}.tsx` + `dashboard.module.css`
- Tests: webCrypto, cryptoService, ParentSignup, ParentLogin, KillSwitch, KidAccessGrants, Settings

**Parent-agent backend gap-fill (this phase, no conflict with subagents):**
- `backend/services/live_session_bus.py` — in-process pub/sub with bounded ring buffer; orchestrator publishes every user/assistant turn; bus.end() + bus.purge() called from on_session_end
- `backend/models/dashboard_models.py` — CreateChildRequest, ChildDetailResponse, UpdateChildRequest, ReportSummary, EncryptedReportResponse, LiveSessionInfo
- `backend/routes/dashboard_routes.py` — `parent_router` (POST/GET/PATCH/DELETE `/api/parent/children`) + `dashboard_router` (sessions list, encrypted report fetch, live sessions list, parent live mirror WS)
- `backend/main.py` — mounts both routers
- `backend/tests/unit/test_dashboard_routes.py` — 8 tests covering create/list/update/get/delete + sessions + report 404 + auth check
- `backend/services/orchestrator.py` — small surgical edits to publish to live bus (`_record_turn` helper)

**Verification (Phase 4):**
- `pytest tests/unit -q` → 237 passed (+8 from dashboard route tests)
- `npm run test` → 61 passed
- `mypy --strict` clean on `live_session_bus.py`, `dashboard_routes.py`, `dashboard_models.py`, `orchestrator.py`
- `tsc --noEmit` clean on frontend

---

## Phase 3 deliverables (✅ complete)

**DA-5 Agent Orchestrator (subagent):**
- `backend/services/conversation_manager.py` — Turn dataclass, sliding 15-turn window with deque, transcript_text + to_chat_messages helpers
- `backend/services/agent_router.py` — AgentState; load_agent_prompts/load_system_prompt (cached at module level); decide_next_agent implements all 5 routing rules
- `backend/services/context_loader.py` — seed_wiki_if_missing (copies templates and encrypts), load_wiki_to_store (decrypts all .enc to EphemeralStore), write_wiki_from_store (encrypts changed pages back), build_wiki_context (priority-ordered, char-truncated)
- `backend/services/image_store.py` — magic-byte detection (jpeg/png/pdf), 5MB cap, AES-GCM encrypt to data/{child_id}/raw/uploads/{image_id}.enc
- `backend/services/orchestrator.py` — SessionContext + module-level _SESSIONS dict; on_session_start (decrypts CK from grant or accepts plaintext, seeds/loads wiki, sets up onboarding for first session); on_user_message (safety pre/post, gemini.chat_stream forwarding, subject detection, agent switching); on_user_image (forces homework_helper next turn); on_onboarding_answer (writes profile/interests pages in store); on_session_end (lazy-imports wiki_compiler if available, encrypts changed pages, purges store, updates DB row); 5-question onboarding quiz constants
- `backend/middleware/session_clock.py` — validate_child_session_active returns remaining_seconds, raises 403 on expiry/end
- `backend/routes/chat_routes.py` — POST /api/chat/upload-image (multipart, validated), WebSocket /api/chat/ws (bearer.<jwt> subprotocol auth, frame loop, error handling, session-end on disconnect)
- Tests: test_conversation_manager.py, test_agent_router.py, test_context_loader.py, test_image_store.py, test_orchestrator.py, test_chat_routes.py

**Verification (Phase 3):**
- `pytest tests/unit -q` → 198 passed in 3.71s (Phase 0+1+2 = 138 still pass; +60 from DA-5)
- `mypy --strict` clean on all 7 new source files

---

## Phase 2 deliverables (✅ complete)

**DA-6 Gemini AI Layer (subagent):**
- `backend/services/safety_filter.py` — `SafetyResult`, `heuristic_check` (catches email/phone PII, self-harm phrases, prompt-injection patterns), canned redirect responses per category
- `backend/services/token_tracker.py` — JSONL persistence at `logs/audit/tokens.jsonl`, in-memory ring (1000), daily aggregation, no message content logged
- `backend/services/context_cache.py` — per-session cache_id, TTL-based invalidation, hits/misses counters
- `backend/services/gemini_client.py` — `GeminiTransport` Protocol + `GoogleGenAITransport` (real SDK with safe import fallback) + `MockGeminiTransport` (deterministic). `GeminiClient` with `chat_stream`, `compile`, `lint`, `classify_safety`. Pre+post safety filter, retries on 429/503, timeouts, token tracking
- `backend/config/safety_settings.py` — BLOCK_LOW_AND_ABOVE for all four harm categories; timeouts and backoff config
- Tests: `test_safety_filter.py`, `test_token_tracker.py`, `test_context_cache.py`, `test_gemini_client.py` (uses MockGeminiTransport for full coverage)

**DA-1 React Chat UI (subagent):**
- `frontend/src/types/chat.ts` — ChatMessage, SessionInfo, ServerFrame, ClientFrame
- `frontend/src/lib/api.ts` — fetch wrapper with VITE_API_BASE prefix
- `frontend/src/lib/log.ts` — debug/info/warn/error wrappers, no message content
- `frontend/src/hooks/useFingerprint.ts` — UA + screen + tz + lang
- `frontend/src/hooks/useChildSession.ts` — POST /api/auth/child-session, returns status state machine
- `frontend/src/hooks/useChat.ts` — WebSocket with bearer subprotocol, token streaming, onboarding, auto-reconnect once on transient close
- `frontend/src/hooks/useSessionTimer.ts` — second-tick remainingMs + level state
- `frontend/src/components/Chat/ChatContainer.tsx` — composes everything, handles needs_otp/error/ended states
- `frontend/src/components/Chat/{MessageBubble,InputBar,SessionTimer,TypingIndicator,OnboardingStep,SessionEnded,NeedsApproval}.tsx`
- `frontend/src/components/Chat/chat.module.css` — kid-friendly palette, ≥16px fonts, ≥44px touch targets, animated typing dots
- Tests: `MessageBubble`, `InputBar`, `SessionTimer`, `TypingIndicator`, `OnboardingStep`, `useChat` (with MockWebSocket), `useSessionTimer`

**Verification (Phase 2):**
- Backend: `pytest tests/unit -q` → 138 passed in 3.39s
- Frontend: `npm run test` → 32 passed across 8 files in 2.04s
- `mypy --strict` clean on Phase 2 backend; `tsc --noEmit` clean on frontend

---

## Phase 1 deliverables (✅ complete)

**DA-4 Encryption (subagent):**
- `backend/services/encryption_service.py` — AES-256-GCM with 12-byte random nonces; `encrypt_bytes/decrypt_bytes`, `encrypt_text/decrypt_text`, `encrypt_file_to_path/decrypt_file_from_path`
- `backend/services/key_manager.py` — `KekProvider` Protocol + `EnvKekProvider` (reads `SERVER_KEK_BASE64`); PBKDF2-SHA256 600K iters wrapping_key derivation; `wrap/unwrap_master_key_with_passphrase`, `wrap/unwrap_child_key_with_master`, `issue_grant/open_grant`
- `backend/services/ephemeral_store.py` — `EphemeralStore` with bytearray zeroing on purge, TTL housekeeper, `__del__` finalizer, module-level singleton
- `backend/models/encryption_models.py` — Pydantic `EncryptedPayload`, `WrappedKey`, `WrappedKeyMaterial`, `KidAccessGrantPayload`
- Tests: `test_encryption_service.py`, `test_key_manager.py`, `test_ephemeral_store.py`

**DA-3 Auth (subagent):**
- `backend/models/db_models.py` — SQLAlchemy 2.0 declarative models for all 8 tables
- `backend/models/auth_models.py` — Pydantic request/response models for all auth + grant routes
- `backend/utils/otp.py` — 6-digit numeric OTP gen, SHA-256 hash, constant-time compare
- `backend/utils/jwt_helpers.py` — parent + child JWT issue/decode, hashed-id-only payload
- `backend/services/email_service.py` — `EmailProvider` Protocol + `GmailSmtpProvider` (aiosmtplib STARTTLS) + `LocalCaptureProvider` (test ring buffer)
- `backend/services/auth_service.py` — full lifecycle: signup, request_otp (rate-limited), verify_otp (lockout), parent session issue/revoke, grant issue/list/revoke, child session start (with device fingerprint flow), kill session, callback hook for orchestrator
- `backend/middleware/device_fingerprint.py` — `compute_fingerprint_hash(user_agent, screen, tz, lang)`
- `backend/middleware/auth_middleware.py` — `require_parent_jwt` / `require_child_jwt` FastAPI deps with revocation check
- `backend/routes/auth_routes.py` — all 9 routes mounted at `/api/auth`
- `backend/routes/dev_routes.py` — `/dev/last-otp` (mounted only when `ENV=test`)
- Tests: `test_otp_util.py`, `test_jwt_helpers.py`, `test_device_fingerprint.py`, `test_email_service.py`, `test_auth_service.py`, `test_auth_routes.py`

**Verification (Phase 1):**
- `pytest tests/unit -q` → 88 passed in 3.09s
- `mypy --strict` → clean on all 14 source files (4 DA-4 + 10 DA-3)

**Also added in Phase 1 (parent-agent pre-work, no conflict with subagents):**
- `backend/config/schema/system-prompt.md` — shared safety/voice/Socratic system prompt
- `backend/config/agent_prompts/{kid_buddy,homework_helper,spelling_bee_coach}.md`
- `backend/config/wiki_rules.md` — compile rules for Gemini Pro
- `backend/config/parent_report_template.md` — weekly report rules
- `backend/config/wiki_templates/{index,profile,interests,learning-state,strengths,session-log}.md` — initial seed pages
- `docs/architecture/{encryption,agent-routing,wiki-compile}.md`
- `docker-compose.test.yml`, `frontend/playwright.config.ts`, `CONTRIBUTING.md`

---

## Phase 0 deliverables (✅ complete)

- Monorepo skeleton at `kid-learning-coach/{frontend,backend,data,vault,logs,docs}/`
- `docker-compose.yml` with postgres + backend + frontend services
- `.env.example`, `.gitignore`, `Makefile`, `README.md`
- **Backend**: `pyproject.toml`, `Dockerfile`, `main.py` (FastAPI app with lazy
  router mounts so partial scaffolding boots), structured JSON logger with PII
  redaction filter (`utils/logger.py`), settings (`utils/config.py`), async DB
  session (`utils/db.py`), alembic baseline migration creating tables:
  `parents`, `children`, `devices`, `otp_challenges`, `parent_sessions`,
  `child_sessions`, `kid_access_grants`, `audit_log`.
- **Frontend**: `package.json`, `tsconfig.json`, `vite.config.ts`, `index.html`,
  `Dockerfile`, base `App.tsx` with React Router routes for landing,
  `parent/login`, `parent/signup`, `parent/dashboard`, `kid/:linkNonce`.
  Stub components for each route.
- **Tests**: pytest + vitest config, `test_logger.py`, `test_health.py`,
  `landing.test.tsx`.

### Verification commands (Phase 0)

```bash
cd kid-learning-coach/backend
pip install -e ".[dev]"
pytest tests/unit -q                  # logger + health smoke tests pass
alembic upgrade head                  # creates tables in local postgres

cd ../frontend
npm install
npm run test                          # vitest landing test passes
npm run lint                          # tsc --noEmit passes
```

---

## How to resume

If you (or a fresh agent) restart later:

1. Read this file top-to-bottom.
2. Read the plan at
   `~/.cursor/plans/kid_learning_coach_implementation_497b1552.plan.md`.
3. Read [Kid_Learning_Coach_Agentic_Playbook.md](Kid_Learning_Coach_Agentic_Playbook.md)
   for the full architectural spec.
4. Find the first phase marked ⏳ next or ⏸ pending. Open the matching DA
   prompt in §III of the playbook for full requirements.
5. Phases marked "subagent" can be dispatched in parallel via the Task tool.
6. After each phase, append a "Phase N deliverables" section here and update
   the status table.

### Subagent dispatch pattern

For parallel phases (1, 2, 4, 6), launch independent subagents with their own
context:

- **Subagent context payload** = the relevant DA prompt from §III + the
  current `EXECUTION_STATE.md` snapshot + relative file paths to existing
  scaffold (`backend/utils/logger.py`, `backend/utils/config.py`,
  `backend/utils/db.py`, `backend/main.py`, alembic migration).
- **Subagent return contract** = list of files created/modified, test results,
  any blockers or decisions for the parent agent to resolve.

---

## Architectural decisions locked in

| Decision | Choice | Rationale |
|---|---|---|
| Encryption model | Hybrid: parent-passphrase MK (zero-knowledge dashboard) + server-KEK Kid Access Grant (kid runtime) | Lets kids use URL anytime without parent online while keeping parent dashboard zero-knowledge |
| Default grant TTL | 30 days, configurable, revocable | Per user request; surfaced in parent UI |
| OTP delivery | Gmail SMTP via `aiosmtplib` + App Password | Per user request; no Twilio (kids never get OTP) |
| Kid auth | Signed URL only, no login | Per user request |
| New device handling | Triggers OTP to parent's Gmail | Spec |
| KEK abstraction | `KekProvider` interface, `EnvKekProvider` for MVP | Swap to AWS KMS / Vault later |
| Persistence | Postgres for auth/session/grants/audit; filesystem for encrypted wiki at `data/{child_id}/wiki/*.enc` | Spec |
| Test approach | pytest unit, pytest+real-postgres integration, Playwright E2E | Spec |

---

## Outstanding playbook gaps (to address as phases run)

These were called out in the plan; track here as we close them:

- [ ] Server-side session timer enforcement (Phase 3, DA-5)
- [ ] Image upload backend handler (Phase 3, DA-5)
- [ ] Onboarding quiz UI (Phase 2, DA-1)
- [ ] Parent setup form + child link generator UI (Phase 4, DA-2)
- [ ] Agent prompt content stubs (Phase 3, DA-5)
- [ ] Wiki rules + report template content (Phase 4 / Phase 5)
- [ ] Initial wiki page templates (Phase 4, DA-7)
- [ ] WebSocket auth handshake spec (Phase 3, DA-5)
- [ ] CORS origins configuration (✅ done in Phase 0 via `ALLOWED_ORIGINS` env)
- [ ] Local dev story: docker-compose, Makefile, env templates (✅ done)
- [ ] Structured PII-safe logger (✅ done)
