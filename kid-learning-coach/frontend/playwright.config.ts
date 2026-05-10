/**
 * Phase 9.3 — comprehensive Playwright E2E project for the Kid Learning
 * Coach.
 *
 * One config, one ``npm run e2e`` entrypoint, one shared fixtures file
 * (see ``e2e/fixtures/``). Specs live under ``e2e/`` (one file per
 * journey for review-ability).
 *
 * Stack policy
 * ------------
 * The full Docker stack (postgres + backend + frontend with ENV=test)
 * is brought up by ``e2e/global-setup.ts`` before any spec runs. We do
 * NOT use Playwright's ``webServer`` block because the stack involves
 * three services and a healthcheck-coordinated startup; running it from
 * a single command via ``docker compose`` is much more robust than
 * trying to model it as a single ``webServer`` entry. The teardown is
 * a no-op locally (the stack stays up between runs); CI tears it down
 * at the end of the job. See ``e2e/README.md``.
 *
 * Browser projects
 * ----------------
 * - ``chromium`` is the default and is what ``npm run e2e`` exercises.
 * - ``firefox`` and ``webkit`` are opt-in via ``--project=firefox`` /
 *   ``--project=webkit`` so cross-browser sweeps are possible without
 *   being part of the default CI run (which only needs Chromium green
 *   for sign-off).
 *
 * Reporters
 * ---------
 * - ``line`` is the default for terminal-friendly local + CI output.
 * - ``html`` writes the on-disk report to ``playwright-report/`` for
 *   post-mortem inspection.
 */
import { defineConfig, devices } from "@playwright/test";

const BASE_URL = process.env.E2E_BASE_URL || "http://localhost:5173";

export default defineConfig({
  testDir: "./e2e",
  testMatch: ["**/*.spec.ts"],

  // Each individual test gets up to 60s — the live-mirror + extension
  // specs are intentionally tagged ``test.slow()`` so Playwright will
  // grant them an additional multiplier on top of this.
  timeout: 60_000,
  expect: { timeout: 10_000 },

  // We run sequentially within a single worker by default. Several
  // journeys mint their own parent + child + grant via the BE API and
  // share global resources like the admin allow-list and the OTP
  // capture buffer; one worker keeps each journey hermetic without
  // baking elaborate per-test isolation into the fixtures.
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,

  reporter: [
    ["line"],
    ["html", { outputFolder: "playwright-report", open: "never" }],
  ],

  globalSetup: "./e2e/global-setup.ts",
  globalTeardown: "./e2e/global-teardown.ts",

  use: {
    baseURL: BASE_URL,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: "retain-on-failure",
    // Extra defaults — keep the tests deterministic across machines.
    locale: "en-US",
    timezoneId: "UTC",
  },

  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
    },
    {
      name: "firefox",
      use: { ...devices["Desktop Firefox"] },
    },
    {
      name: "webkit",
      use: { ...devices["Desktop Safari"] },
    },
  ],
});
