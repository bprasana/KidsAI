# Playwright E2E suite (Phase 9.3)

This is the comprehensive end-to-end suite for the Kid Learning Coach.
It exercises every CTA across the kid, parent, and admin flows by
driving the real frontend bundle against the real backend in Docker.

## How to run

From the repo root:

```bash
make e2e
```

Or, equivalently:

```bash
npm --prefix frontend run e2e
```

That single command:

1. Idempotently rewrites `.env` so `ENV=test` (mock Gemini, capture
   provider for OTPs).
2. Runs `docker compose up -d` and waits for `localhost:5173` and
   `localhost:8000/api/health` to return 200.
3. Runs every spec under `frontend/e2e/*.spec.ts` against Chromium.
4. Writes the HTML report to `frontend/playwright-report/`.

To open the HTML report after a run:

```bash
npm --prefix frontend run e2e:report
```

## Cross-browser sweeps

Chromium is the default; Firefox + WebKit are opt-in:

```bash
npm --prefix frontend run e2e:firefox
npm --prefix frontend run e2e:webkit
npm --prefix frontend run e2e:all-browsers   # all three
```

All projects share the same specs and fixtures — there are no
browser-specific tests.

## Stack lifecycle

`global-setup.ts` brings the stack up; `global-teardown.ts` is a no-op
locally so you can re-run the suite quickly. CI is expected to run
`docker compose down` at the end of the job. If you want the suite
itself to tear down the stack, set `E2E_COMPOSE_DOWN=1`:

```bash
E2E_COMPOSE_DOWN=1 npm --prefix frontend run e2e
```

## Layout

```
frontend/e2e/
├── README.md              ← this file
├── global-setup.ts        ← brings the docker stack up with ENV=test
├── global-teardown.ts     ← no-op (or compose-down when E2E_COMPOSE_DOWN=1)
├── fixtures/
│   ├── auth.ts            ← worker-scoped parent fixture (mints once)
│   └── backend.ts         ← /dev/* helpers (latestOtpFor, expireSessionSoon, seedAdmin)
├── pages/
│   ├── LandingPage.ts
│   ├── ParentSignupPage.ts
│   ├── ParentLoginPage.ts
│   ├── ParentDashboardPage.ts
│   ├── KidChatPage.ts
│   └── AdminPage.ts
├── parent-onboarding.spec.ts
├── parent-child-management.spec.ts
├── kid-session-happy-path.spec.ts
├── kid-session-extensions.spec.ts
├── parent-live-mirror.spec.ts
├── parent-weekly-report.spec.ts
├── parent-alerts.spec.ts
└── admin-metrics.spec.ts
```

## Adding a new spec

1. Create `frontend/e2e/<topic>.spec.ts`.
2. Import the worker-scoped `test` from `./fixtures/auth.ts` if you
   need a pre-minted parent (recommended for everything except the
   onboarding spec, which has to drive the signup wizard itself).
3. Use the helpers in `./fixtures/backend.ts` for `/dev/last-otp`,
   `/dev/fast-forward`, and `/dev/seed-admin`.
4. Use the page-object models under `./pages/` for the major flows.
5. Stick to existing `data-testid`s. If you must add a new one, edit
   the component in `frontend/src/components/...` and document the
   testid in your final report.

## Notes for CI

- The suite is single-worker by default (`workers: 1`) because the
  parent + child fixtures share the OTP capture buffer + admin
  allow-list. If you want to parallelise, mint a per-spec parent and
  do not call `seedAdmin` from a worker that other workers depend on.
- The flaky-prone specs (live mirror, extensions) are tagged
  `test.slow()` so Playwright multiplies their per-test budget. If
  they flake intermittently, retry with `test.describe.configure({
  retries: 1 })` and add a comment explaining the cause — do NOT
  weaken the assertion.
- The suite uses Playwright 1.x; install the matching browsers via
  `npx playwright install chromium` once per machine.
