# Execution State

A linear ledger of what's currently shipped, what's mid-flight, and what's
queued. Updated at the end of each phase.

## Phase 9 follow-up — Re-auth footguns closed — SHIPPED (2026-05-09)

Two recurring "rookie error" footguns that forced the parent to re-enter
their passphrase on every backend restart and every page reload are
now durably fixed.

### Footgun 1 closed — `_LATEST_PARENT_EMAILS` cache loss
- New column `parents.alerts_email_encrypted BYTEA NULL` (alembic
  revision `phase9_parents_alerts_email`, chained off
  `phase9_child_extension_policy`).
- New helper `services.alert_service.get_parent_email(parent_id, db)`
  with cache-first / encrypted-column fallback, warming the cache on
  successful decrypt. The legacy cache-only
  `get_parent_email_if_known` is preserved as a thin wrapper.
- `services/auth_service.signup` and `services/auth_service.verify_otp`
  now write the encrypted column at signup AND on every successful
  login (idempotent overwrite — handles email rotation cleanly).
- `_request_new_device_otp` and `send_report_ready_alert` use the
  durable helper, so the dispatch log emits `delivered: true` after a
  backend restart without waiting for the parent to re-login.
- Tests:
  - `backend/tests/unit/test_alerts_email_persistence.py` (envelope
    round-trip, cold-start fallback, warm-cache hit, brand-new parent,
    AES-GCM tag tamper safety).
  - `backend/tests/integration/test_new_device_otp_after_restart.py`
    (signup persists column → simulated restart → kid OTP path logs
    `delivered: true` AND captures the email).

### Footgun 2 closed — Parent MK lost on tab reload / HMR
- New `frontend/src/lib/parentVault.ts` with `saveMK` / `loadMK` /
  `clearMK` / `hasPersistedMK` against `sessionStorage` key
  `klc.parent.mk.v1` (raw 32-byte MK, base64-encoded; tab-scoped).
- `cryptoService.unlockWithPassphrase` persists; `cryptoService.lock`
  clears; new `restoreMKFromSession` rehydrates the in-module
  `_masterKey` on dashboard mount.
- `ParentDashboard` calls `restoreMKFromSession()` on mount and adds a
  `data-testid="parent-lock-vault"` "Lock vault" CTA next to "Sign
  out" so the parent has explicit control.
- Tests:
  - `frontend/tests/unit/parentVault.test.ts` (round-trip, key
    isolation, idempotent clear, type/length guards, corruption
    self-heal).
  - `frontend/e2e/parent-child-management.spec.ts` extended with a
    `vault stays unlocked after Cmd-R reload` case that asserts the
    passphrase modal does NOT reappear and the Lock vault button
    flips the pill back to "Locked" + clears `sessionStorage`.

### Backfill plan for existing parents
Existing rows have `NULL alerts_email_encrypted`. The next successful
`verify_otp(purpose="login")` overwrites the column with the parent's
plaintext email under the server KEK. There is no offline backfill
script — we don't have plaintext for existing parents, and one login
per parent post-deploy clears the gap transparently.

## Phase 9.3 — Comprehensive Playwright E2E suite — SHIPPED (2026-05-09)

### Acceptance

- `npm --prefix frontend run e2e` and `make e2e` both succeed on a freshly
  recreated docker stack. Latest run: 10/10 passing in **43.4s** on
  Chromium (Apple Silicon, M-series; numbers will vary on CI).
- `frontend/playwright-report/index.html` opens with every spec green.
- `frontend/e2e/README.md` documents the contract and how to extend the
  suite.

### Deliverables

- 8 spec files under `frontend/e2e/` covering every mandatory journey:
  - `parent-onboarding.spec.ts`
  - `parent-child-management.spec.ts` (2 tests: settings round-trip + grant)
  - `kid-session-happy-path.spec.ts`
  - `kid-session-extensions.spec.ts`
  - `parent-live-mirror.spec.ts`
  - `parent-weekly-report.spec.ts`
  - `parent-alerts.spec.ts` (2 tests: inline alert + manual form)
  - `admin-metrics.spec.ts`
- Page object models under `frontend/e2e/pages/`:
  `LandingPage`, `ParentLoginPage`, `ParentSignupPage`,
  `ParentDashboardPage`, `KidChatPage`, `AdminPage`.
- Worker-scoped `parent` fixture in `frontend/e2e/fixtures/auth.ts`.
- Backend dev-route helpers in `frontend/e2e/fixtures/backend.ts`:
  `latestOtpFor`, `expireSessionSoon`, `expireSessionNow`, `seedAdmin`,
  `approveKidDeviceViaApi`, `uniqueTestEmail`.
- `Makefile` targets: `make e2e`, `make e2e-stack-up`, `make e2e-stack-down`.
- `frontend/package.json` scripts: `e2e`, `e2e:all-browsers`, `e2e:firefox`,
  `e2e:webkit`, `e2e:report`.

### How to run

```bash
make e2e-stack-up   # boots docker compose with ENV=test
make e2e            # runs the suite, line reporter, Chromium only
```

For details (HTML report, cross-browser, adding new specs, etc.) see
`HANDOFF.md` and `frontend/e2e/README.md`.

### Tested CTAs (non-exhaustive)

Kid: open kid URL, new-device approval polling, mood pick + skip,
chat send + reply, per-turn reactions, end reflection rating + tags +
skip, time-warning prompt + extend +15 + cap-reached banner.

Parent: get-started + signup wizard, login + sign out, create child,
edit settings (session-minutes, max-extensions, allow-extension-no-otp,
active-hours, kill-switch), issue + revoke grant, recent sessions
refresh, live mirror transcript + kill switch, weekly report refresh
+ unlock CTA, alerts panel inline approve + manual approve form.

Admin: metrics cards (DAU, sessions/day, token spend, OTP success, etc.),
window 7d↔30d toggle, events table + filter.

## Prior phases (high-level)

- Phase 9.2 — Admin metrics surface + extension policy migration.
- Phase 9.1 — OTP-spam hot-fix (rate limits + dedupe windows).
- Phase 8 — WebSocket session lifecycle + parent live mirror.
- Phase 7 — Weekly report compile + parent-side decryption.
