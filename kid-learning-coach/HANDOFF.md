# Kid Learning Coach — Handoff Notes

A running ledger of cross-team gotchas, hot-fixes, and "you'll need this later"
context. Owned by whoever just shipped a phase; consumed by the next agent who
inherits the codebase.

## Phase 9 follow-up — Re-auth footguns closed (2026-05-09)

Both recurring re-authentication footguns are durably fixed. After this
deploy, the parent only needs to sign in once per real session change
— backend restarts no longer empty their inbox, and tab reloads no
longer prompt for the passphrase.

### Footgun 1 — `_LATEST_PARENT_EMAILS` cache loss (closed)

Plaintext parent email is now persisted under the server KEK in
`parents.alerts_email_encrypted` (`BYTEA NULL`, alembic revision
`phase9_parents_alerts_email`). Format: `nonce(12) || ciphertext_with_tag`
under AES-256-GCM, the same envelope the wiki + wrapped MK use.

- Read path: `services.alert_service.get_parent_email(parent_id, db)` —
  cache hit → fast path; cache miss → decrypt the column, warm the
  cache, return; both empty → `None` (true brand-new parent only).
- Write path: `services.auth_service.signup` (initial population) and
  `services.auth_service.verify_otp` (idempotent overwrite — handles
  email rotation). Both go through `alert_service.encrypt_email_for_storage`
  so the encoding stays in one place.
- The new-device OTP dispatch (`_request_new_device_otp`) and the
  report-ready alert (`send_report_ready_alert`, optional `db` arg)
  both use the durable helper. The legacy cache-only
  `get_parent_email_if_known` is kept as a thin wrapper for any
  existing call-site that doesn't have a session in scope.
- A tampered ciphertext is logged as `parent_email_decrypt_failed`
  and treated as "unknown" so a single corrupt row cannot DoS the
  dispatch path for every parent. The primitive
  `utils.crypto.decrypt_with_server_kek` itself raises
  `EnvelopeDecryptError` on auth-tag failure — never silently allow
  tampered ciphertext through.

#### Backfill plan for existing parents

Rows that pre-date the migration carry `NULL alerts_email_encrypted`.
We do NOT have plaintext for those parents anywhere on the server, so
an offline backfill is impossible AND unnecessary: the next successful
`verify_otp(purpose="login")` overwrites the column with the
freshly-supplied plaintext. The user explicitly asked the team NOT to
ship a backfill script — one login per parent post-deploy fixes it
transparently.

#### Operational note

`docker compose exec backend alembic upgrade head` (or the
`docker-entrypoint.sh` boot path which runs migrations on container
start) applies the new column. The column is `nullable=true` so the
deploy is non-blocking for live traffic.

### Footgun 2 — Parent MK lost on tab reload / HMR (closed)

The Master Key (MK) the dashboard derives from passphrase + salt is
now persisted to `sessionStorage` under `klc.parent.mk.v1` (raw 32-byte
key, base64-encoded). Scope is tab-only — closing the tab still
requires re-unlock; refreshing or HMR-reloading does not.

- New module: `frontend/src/lib/parentVault.ts` — `saveMK`,
  `loadMK`, `clearMK`, `hasPersistedMK`, `PARENT_MK_STORAGE_KEY`.
- `services/cryptoService.unlockWithPassphrase` persists the raw bytes
  before zeroing the buffer; `services/cryptoService.lock` clears
  both the in-module `_masterKey` AND the persisted blob.
- New `services/cryptoService.restoreMKFromSession()` is called from
  `components/Dashboard/ParentDashboard.tsx` on mount; on success it
  flips `auth.markUnlocked()` so the badge says "Unlocked"
  immediately.
- New CTA: `data-testid="parent-lock-vault"` button in the dashboard
  sidebar — explicit "Lock vault" that wipes the cache and forces a
  re-prompt on the next privileged action.
- Existing `parent-sign-out` already routes through
  `cryptoService.lock()`, so signing out wipes the persisted MK
  too — no separate hookup needed.

#### sessionStorage keyspace

The dashboard already owns `klc.parent.session` (JWT + parent metadata
in `useAuth.ts`). The runtime-config shim only writes
`window.__KLC_RUNTIME_CONFIG__`, never sessionStorage. The new
`klc.parent.mk.v1` key is unique — verified by grepping the entire
`frontend/src` tree.

#### Security note (please read before bumping the threat model)

`sessionStorage` is readable by any first-party script in the same
origin. This is acceptable for the MVP because the SPA bans
third-party scripts (no analytics, no ads, no tag managers); the only
code that runs on the same origin is the bundled application itself.

The Phase-10 follow-up should move to IndexedDB-backed
non-extractable `CryptoKey` objects (web-crypto `wrapKey` / `unwrapKey`
under a per-tab session key) once the threat model demands it. The
current shape is intentionally a small, well-scoped surface so the
swap is mechanical: only `parentVault.ts` and `restoreMKFromSession`
need to change.

### How to verify in 60 seconds

1. **Backend** — `docker compose exec backend alembic upgrade head`
   then `docker compose up -d --force-recreate backend`. Sign up a
   fresh parent via curl, restart the backend, trigger a kid-side
   `/api/auth/child-session` from a brand-new fingerprint. The
   backend log line `new_device_otp_dispatch` MUST have
   `delivered: true`. With `RUN_LIVE_SMTP=1`, the email lands in the
   parent's inbox; in test mode you get the captured OTP from
   `GET /dev/last-otp?email=...`.
2. **Frontend** — Load `/parent/dashboard`, unlock with passphrase,
   `Cmd-R`. The vault badge stays "Unlocked"; no passphrase modal.
   Click "Lock vault"; the badge flips to "Locked" and `Cmd-R` again
   would route through the unlock flow.

## Phase 9.3 — Comprehensive Playwright E2E suite (2026-05-09)

A full kid + parent + admin Playwright suite landed under `frontend/e2e/`. It
exercises every major CTA the product ships and lives behind a single
`make e2e` / `npm --prefix frontend run e2e` entrypoint.

### How to run it

```bash
make e2e-stack-up   # boots docker compose with ENV=test + mock providers
make e2e            # `npm --prefix frontend run e2e` — Chromium, line reporter
```

The first run installs the Playwright Chromium browser if it's missing
(`make e2e` runs `npx playwright install chromium` defensively). The second
and subsequent runs reuse the running stack — `frontend/e2e/global-setup.ts`
detects a healthy stack with `ENV=test` and skips the bootstrap.

To produce the on-disk HTML report:

```bash
PLAYWRIGHT_HTML_OPEN=never npx --prefix frontend playwright test --reporter=html
npm --prefix frontend run e2e:report   # opens playwright-report/index.html
```

Cross-browser sweeps (opt-in):

```bash
npm --prefix frontend run e2e:firefox
npm --prefix frontend run e2e:webkit
npm --prefix frontend run e2e:all-browsers
```

### Suite shape

- 8 spec files under `frontend/e2e/`, 10 test cases total (the
  `parent-alerts` and `parent-child-management` specs each own 2 cases).
- One `playwright.config.ts`; one shared `e2e/fixtures/auth.ts` (worker-scoped
  `parent` fixture); one shared `e2e/fixtures/backend.ts` for dev-route
  helpers; page object models under `e2e/pages/`.
- Default reporter: `line` (terminal-friendly). HTML report is generated to
  `frontend/playwright-report/` whenever `--reporter=html` is passed.

### How to add a new spec

1. Drop a new `*.spec.ts` under `frontend/e2e/`. Name it after the journey
   it covers (`parent-X.spec.ts` / `kid-X.spec.ts` / `admin-X.spec.ts`).
2. Import `test`, `expect` from `./fixtures/auth` so you get the
   worker-scoped `parent` fixture for free; if your spec also drives the
   signup wizard end-to-end, import `test` from `@playwright/test` instead
   (see `parent-onboarding.spec.ts`).
3. Use existing page objects in `e2e/pages/` for CTAs. If you need a new
   `data-testid`, add it surgically to the component and update this file.
4. Backend test-only routes live in `backend/routes/dev_routes.py` and are
   mounted only when `settings.is_test`. Add new helpers there; expose them
   to specs via `e2e/fixtures/backend.ts`.
5. Tag any spec that depends on the WebSocket tick (`live mirror`,
   `extensions`) with `test.slow()` and a 60s `test.setTimeout`.

### New `data-testid`s introduced in 9.3

- `data-testid="get-started"` — `frontend/src/App.tsx` landing CTA.
- `data-testid="parent-home-link"` — sidebar Home link in
  `frontend/src/components/Dashboard/ParentDashboard.tsx`.
- `data-testid="parent-sign-out"` — sidebar Sign-out button in the same file.
- `data-testid="parent-alert-email-input-{device_id_hash}"` — surfaced in
  `frontend/src/components/Dashboard/AlertsPanel.tsx` to let the parent
  type the real email when the BE sent a masked hint.

(All other testids the suite consumes already shipped in Phase 9.2.)

### New backend test-only routes

All gated by `settings.is_test`; mounted only when `ENV=test`.

| Method | Path                | Purpose                                                      |
| ------ | ------------------- | ------------------------------------------------------------ |
| GET    | `/dev/last-otp`     | Latest captured OTP for an email; now returns `captured_at_ms`. |
| POST   | `/dev/fast-forward` | Move a `child_sessions.ends_at`; mirrors onto the orchestrator ctx and inline-emits a `time_warning` frame when applicable. |
| POST   | `/dev/seed-admin`   | Append a parent_id to `settings.admin_parent_ids` so the admin journey can promote the dynamically-minted test parent without restarting the container. |

### Hot-fixes that landed alongside the suite

- `frontend/src/hooks/useChildSession.ts` — module-scoped in-flight cache
  on `/api/auth/child-session` so React 18 StrictMode's double-mount can't
  create duplicate `devices` rows for the same browser.
- `frontend/src/components/Chat/TimeWarningPrompt.tsx` — projects the
  `useExtendSession` hook's error state onto `capReached` / `expired`
  via `useEffect` instead of reading a stale closure value.
- `frontend/src/components/Dashboard/AlertsPanel.tsx` — surfaces the email
  input field instead of seeding it with a redacted hint (which would 401
  the verify-otp call).
- `backend/services/auth_service.py::kill_child_session` — pushes a
  `session_end` frame to the kid WS and runs orchestrator cleanup so the
  parent kill-switch reflects on the kid tab in real time.
- `backend/services/auth_service.py::request_otp` — bumps the per-purpose
  rate-limit ceiling for `new_device` and `passphrase_reset` when
  `ENV=test`, so a worker-scoped parent can absorb 8+ kid devices in a
  single suite run without tripping the production hourly cap.
- `backend/routes/chat_routes.py::extend_session` — fans the
  `session_extended` frame back to the kid WS so the one-shot
  `time_warning` dedupe gate clears between consecutive warn windows.

### Known design choices

- One worker, sequential. The fixtures share an `OTP capture buffer` and
  a worker-scoped parent; running parallel workers needs per-worker email
  namespacing (out of scope for 9.3).
- `parent-weekly-report.spec.ts` accepts `needs-unlock` as a green
  outcome on the first half of the test. The fixture mints children via
  the BE API with random bytes for `wrapped_child_key_mk`, which the
  parent-side MK→CK unwrap path can't decode — the second half of the
  test exercises the locked-dashboard UX explicitly, which is the actual
  CTA we care about. If a future agent drives child creation through the
  full UI signup flow, this can be tightened.
