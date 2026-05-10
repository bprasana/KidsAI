/**
 * Shared helpers for the TA-3 Playwright journeys.
 *
 * Design notes:
 * - These helpers drive **real** UI flows where the user-facing path matters
 *   (signup, login, kid onboarding, kill-switch, etc.) so the tests cover
 *   the production code paths.
 * - For child creation and grant issuance we call the backend HTTP API
 *   directly because the dashboard's create-child UI currently posts to
 *   `/api/auth/children` (legacy path, returns 404) instead of the live
 *   `/api/parent/children` endpoint. Driving the API directly keeps the
 *   journey tests focused on the kid-side flow without having to monkey
 *   with the dashboard JS bundle.
 * - The helpers never log secrets (passphrase, OTP, JWT) — only metadata.
 *
 * Backend assumptions (the `make e2e` target will boot all of these):
 * - Backend at http://localhost:8000 with `ENV=test` (so /dev/* mounts).
 * - Frontend at http://localhost:5173 served by Vite dev (or a built bundle).
 * - Postgres reachable from backend.
 * - Email + Gemini in mock mode (empty env vars trigger LocalCaptureProvider
 *   and MockGeminiTransport).
 */

import { expect, type APIRequestContext, type Browser, type BrowserContext, type Page } from "@playwright/test";

const DEFAULT_BACKEND =
  process.env.E2E_BACKEND_URL || "http://localhost:8000";

/** Pull the backend URL out of env, with a sensible local-dev default. */
export function backendBaseUrl(): string {
  return DEFAULT_BACKEND.replace(/\/$/, "");
}

/** Synthesize a unique sub-addressed email so test runs never collide. */
export function uniqueTestEmail(prefix: string): string {
  // Use `+sub` so any real Gmail-style provider would still route to the
  // same inbox; LocalCaptureProvider treats it as a distinct address.
  const stamp = Date.now().toString(36);
  const rnd = Math.random().toString(36).slice(2, 6);
  return `${prefix}+${stamp}${rnd}@example.com`;
}

// ---------------------------------------------------------------------------
// /dev/last-otp polling
// ---------------------------------------------------------------------------

/**
 * Poll /dev/last-otp until a code is captured for `email`. Returns the
 * 6-digit code. Fails the test with a descriptive error if the OTP is not
 * captured within `timeoutMs` (default 5s).
 */
export async function getOtpForEmail(
  page: Page,
  email: string,
  opts: { purpose?: string; timeoutMs?: number; pollIntervalMs?: number } = {},
): Promise<string> {
  const { timeoutMs = 5000, pollIntervalMs = 200, purpose } = opts;
  const url = `${backendBaseUrl()}/dev/last-otp?email=${encodeURIComponent(email)}`;
  const deadline = Date.now() + timeoutMs;
  let lastStatus = 0;
  while (Date.now() < deadline) {
    const res = await page.request.get(url);
    lastStatus = res.status();
    if (res.ok()) {
      const body = (await res.json()) as { code: string; purpose: string };
      if (!purpose || body.purpose === purpose) return body.code;
    }
    await page.waitForTimeout(pollIntervalMs);
  }
  throw new Error(
    `Timed out (${timeoutMs}ms) waiting for OTP for ${email}; last status=${lastStatus}.`,
  );
}

// ---------------------------------------------------------------------------
// Parent signup + login (UI-driven so we exercise the real crypto path)
// ---------------------------------------------------------------------------

export interface ParentSession {
  jwt: string;
  parentId: string;
  email: string;
  passphrase: string;
}

/**
 * Drive the full signup wizard: credentials → email-code → verify. Leaves
 * the page on /parent/dashboard with sessionStorage populated. Returns the
 * JWT + parentId so subsequent helpers can call backend APIs.
 */
export async function signupParent(
  page: Page,
  args: { email: string; passphrase: string },
): Promise<ParentSession> {
  const { email, passphrase } = args;
  await page.goto("/parent/signup");
  await page.fill('[data-testid="signup-email"]', email);
  await page.fill('[data-testid="passphrase"]', passphrase);
  await page.fill('[data-testid="passphrase-confirm"]', passphrase);
  await page.check('[data-testid="ack-checkbox"]');
  await page.click('[data-testid="signup-submit"]');
  // Move from the "code-sent" interstitial to the verify form.
  await page.getByRole("button", { name: /i have the code/i }).click();
  const code = await getOtpForEmail(page, email, { purpose: "login" });
  await page.fill('[data-testid="otp-input"]', code);
  await page.fill('[data-testid="signup-verify-passphrase"]', passphrase);
  await page.click('[data-testid="otp-submit"]');
  await page.waitForURL(/\/parent\/dashboard/);
  return await readParentSession(page, email, passphrase);
}

/**
 * Drive the login wizard for an existing parent. Returns the JWT + parentId.
 */
export async function loginParent(
  page: Page,
  args: { email: string; passphrase: string },
): Promise<ParentSession> {
  const { email, passphrase } = args;
  await page.goto("/parent/login");
  await page.fill('[data-testid="login-email"]', email);
  await page.click('[data-testid="login-submit"]');
  await page.getByRole("button", { name: /i have the code/i }).click();
  const code = await getOtpForEmail(page, email, { purpose: "login" });
  await page.fill('[data-testid="otp-input"]', code);
  await page.fill('[data-testid="login-passphrase"]', passphrase);
  await page.click('[data-testid="otp-submit"]');
  await page.waitForURL(/\/parent\/dashboard/);
  return await readParentSession(page, email, passphrase);
}

async function readParentSession(
  page: Page,
  email: string,
  passphrase: string,
): Promise<ParentSession> {
  const raw = await page.evaluate(
    () => sessionStorage.getItem("klc.parent.session"),
  );
  if (!raw) throw new Error("Parent sessionStorage was not populated.");
  const parsed = JSON.parse(raw) as { jwt: string; parentId: string };
  return { jwt: parsed.jwt, parentId: parsed.parentId, email, passphrase };
}

// ---------------------------------------------------------------------------
// Child + grant management (talk to the backend directly)
// ---------------------------------------------------------------------------

export interface CreatedChild {
  childId: string;
  linkUrl: string;
  /** Plaintext CK we generated client-side; reused by issueGrant. */
  childKeyB64: string;
}

/**
 * Create a child for the authenticated parent. Returns the child id and
 * the kid link URL to navigate to.
 *
 * The wrapped MK material is generated as random bytes here — the backend
 * persists it as opaque blobs and the kid runtime never reads it (the
 * ServerKEK-wrapped grant key is what the kid runtime uses).
 *
 * If `useUi` is true, the helper also navigates to the dashboard and
 * re-renders so the new child appears in the sidebar — but the actual
 * create call is the API.
 */
export async function createChild(
  page: Page,
  parent: ParentSession,
  args: { nickname: string; sessionMinutes?: number; useUi?: boolean } = {
    nickname: "Tester",
  },
): Promise<CreatedChild> {
  const sessionMinutes = args.sessionMinutes ?? 30;
  // Random bytes for wrapped MK material + a fresh CK.
  const wrappedMk = randomBase64(48); // pretend ciphertext (32B + 16B GCM tag)
  const wrappedMkNonce = randomBase64(12);
  const ck = randomBytes(32);
  const childKeyB64 = bytesToBase64(ck);

  const res = await page.request.post(
    `${backendBaseUrl()}/api/parent/children`,
    {
      headers: { Authorization: `Bearer ${parent.jwt}` },
      data: {
        nickname_hint: args.nickname,
        wrapped_child_key_mk: wrappedMk,
        wrapped_child_key_mk_nonce: wrappedMkNonce,
        session_minutes: sessionMinutes,
        active_hours_start: 0,
        active_hours_end: 23,
      },
    },
  );
  if (!res.ok()) {
    throw new Error(
      `createChild failed ${res.status()}: ${await res.text()}`,
    );
  }
  const body = (await res.json()) as { id: string; link_url: string };
  if (args.useUi) {
    await page.goto("/parent/dashboard");
  }
  return { childId: body.id, linkUrl: body.link_url, childKeyB64 };
}

/**
 * Issue a Kid Access Grant for a child. The grant wraps the plaintext
 * child key under the server KEK so the orchestrator can warm up sessions
 * without a live parent.
 */
export async function issueGrant(
  page: Page,
  parent: ParentSession,
  child: CreatedChild,
  days = 30,
): Promise<{ grantId: string; expiresAt: string }> {
  const res = await page.request.post(
    `${backendBaseUrl()}/api/auth/grants/issue`,
    {
      headers: { Authorization: `Bearer ${parent.jwt}` },
      data: {
        child_id: child.childId,
        child_key_b64: child.childKeyB64,
        days,
      },
    },
  );
  if (!res.ok()) {
    throw new Error(
      `issueGrant failed ${res.status()}: ${await res.text()}`,
    );
  }
  const body = (await res.json()) as { grant_id: string; expires_at: string };
  return { grantId: body.grant_id, expiresAt: body.expires_at };
}

// ---------------------------------------------------------------------------
// Kid runtime helpers
// ---------------------------------------------------------------------------

export interface KidContextOptions {
  /** Stable user-agent so the device fingerprint is deterministic. */
  userAgent?: string;
  /** Viewport size; included in the fingerprint via `screen.*`. */
  viewport?: { width: number; height: number };
  /** Locale; included in the fingerprint. */
  locale?: string;
  /** Timezone; included in the fingerprint. */
  timezoneId?: string;
}

const DEFAULT_KID_CONTEXT: Required<KidContextOptions> = {
  userAgent:
    "Mozilla/5.0 (TestKid; Macintosh) AppleWebKit/537.36 KHTML/Playwright",
  viewport: { width: 412, height: 915 },
  locale: "en-US",
  timezoneId: "UTC",
};

/**
 * Open a fresh browser context for a kid session. The context's userAgent +
 * viewport + locale + timezone form the device fingerprint that the backend
 * stores per child — use a different combination to test the new-device flow.
 */
export async function openKidContext(
  browser: Browser,
  fingerprint: KidContextOptions = {},
): Promise<BrowserContext> {
  const merged = { ...DEFAULT_KID_CONTEXT, ...fingerprint };
  return await browser.newContext({
    userAgent: merged.userAgent,
    viewport: merged.viewport,
    locale: merged.locale,
    timezoneId: merged.timezoneId,
  });
}

/**
 * Open a kid context, load the kid URL, and return the page. Convenience
 * wrapper around {@link openKidContext} + `page.goto`.
 */
export async function openKidLink(
  browser: Browser,
  kidUrl: string,
  fingerprint: KidContextOptions = {},
): Promise<{ context: BrowserContext; page: Page }> {
  const context = await openKidContext(browser, fingerprint);
  const page = await context.newPage();
  // The kid URL from the backend is absolute (e.g. http://localhost:5173/kid/...).
  await page.goto(kidUrl);
  return { context, page };
}

// ---------------------------------------------------------------------------
// Onboarding + first-session helpers
// ---------------------------------------------------------------------------

/**
 * Default canned answers for the 5-step onboarding quiz. The orchestrator
 * (DA-5) defines step 1 = nickname (free-form), step 2 = grade (option),
 * step 3 = interest (free-form), step 4 = subject (option), step 5 = ready.
 */
export interface OnboardingAnswers {
  nickname?: string;
  grade?: string;
  interest?: string;
  hardSubject?: string;
  ready?: string;
}

const DEFAULT_ANSWERS: Required<OnboardingAnswers> = {
  nickname: "TestKid",
  grade: "3",
  interest: "space",
  hardSubject: "math",
  ready: "yes",
};

/**
 * Walk through the 5-step onboarding quiz on the kid page. Picks the
 * deterministic option when one is offered, otherwise types the free-form
 * answer. Resolves once the onboarding card disappears.
 */
export async function completeOnboarding(
  page: Page,
  answers: OnboardingAnswers = {},
): Promise<Required<OnboardingAnswers>> {
  const merged: Required<OnboardingAnswers> = { ...DEFAULT_ANSWERS, ...answers };
  const ordered = [
    merged.nickname,
    merged.grade,
    merged.interest,
    merged.hardSubject,
    merged.ready,
  ];
  for (let step = 0; step < ordered.length; step++) {
    // Wait for the step card; some steps have option buttons, others have
    // a free-form input. Both render under [data-testid="onboarding-step"].
    await page.waitForSelector('[data-testid="onboarding-step"]', {
      timeout: 15_000,
    });
    const optionLocator = page.locator(
      `[data-testid="onboarding-option"][data-onboarding-option=${JSON.stringify(ordered[step])}]`,
    );
    if (await optionLocator.count()) {
      await optionLocator.first().click();
    } else if (await page.locator('[data-testid="onboarding-option"]').count()) {
      // No option matched our default; click the first one available.
      await page.locator('[data-testid="onboarding-option"]').first().click();
    } else {
      await page.fill('[data-testid="onboarding-input"]', ordered[step]);
      await page.click('[data-testid="onboarding-submit"]');
    }
  }
  // The onboarding card is removed on `onboarding_done`; wait for the input
  // to be enabled (chat ready).
  await expect(page.locator('[data-testid="onboarding-step"]')).toHaveCount(0, {
    timeout: 10_000,
  });
  return merged;
}

/**
 * Send a single chat message on the kid page and wait for an assistant
 * bubble to appear. Resolves when an assistant message is visible.
 */
export async function sendKidMessage(
  page: Page,
  text: string,
  opts: { waitForAssistant?: boolean; timeoutMs?: number } = {},
): Promise<void> {
  const waitForAssistant = opts.waitForAssistant ?? true;
  const timeout = opts.timeoutMs ?? 15_000;
  const before = await page
    .locator('[data-testid="message-bubble-assistant"]')
    .count();
  await page.fill('[data-testid="chat-input"]', text);
  await page.click('[data-testid="chat-send"]');
  if (waitForAssistant) {
    await expect
      .poll(
        async () =>
          await page
            .locator('[data-testid="message-bubble-assistant"]')
            .count(),
        { timeout },
      )
      .toBeGreaterThan(before);
  }
}

/**
 * Drive a "first session" end-to-end: complete onboarding, send a message,
 * and end the session via the dev /fast-forward + idle timer pathway.
 *
 * Used by Journey 2's setup so the test starts from "kid has had one
 * complete session before".
 */
export async function completeFirstSession(
  page: Page,
  args: {
    childSessionId: string;
    answers?: OnboardingAnswers;
    closingMessage?: string;
  },
): Promise<Required<OnboardingAnswers>> {
  const answers = await completeOnboarding(page, args.answers);
  await sendKidMessage(page, args.closingMessage ?? "Hi Buddy!");
  await fastForwardSession(page, args.childSessionId, -5);
  // Send one more message to trigger the time-up handler in the orchestrator.
  // (The frontend doesn't auto-poll the server clock; the next message
  // forces the session to be ended server-side.)
  try {
    await page.fill('[data-testid="chat-input"]', "bye");
    await page.click('[data-testid="chat-send"]');
  } catch {
    // Input may already be disabled if the session ended via another path.
  }
  await page.waitForSelector('[data-testid="session-ended"]', {
    timeout: 15_000,
  });
  return answers;
}

// ---------------------------------------------------------------------------
// Server-side test helpers (fast-forward, last-otp, etc.)
// ---------------------------------------------------------------------------

export async function fastForwardSession(
  page: Page,
  childSessionId: string,
  secondsUntilEnd: number,
): Promise<void> {
  const res = await page.request.post(
    `${backendBaseUrl()}/dev/fast-forward`,
    {
      data: {
        child_session_id: childSessionId,
        seconds_until_end: secondsUntilEnd,
      },
    },
  );
  if (!res.ok()) {
    throw new Error(
      `fast-forward failed ${res.status()}: ${await res.text()}`,
    );
  }
}

/**
 * List live sessions for this parent via the dashboard API. Useful for
 * reading a child_session_id when the kid page hasn't surfaced it.
 */
export async function listLiveSessions(
  request: APIRequestContext | Page,
  parent: ParentSession,
): Promise<
  Array<{
    child_session_id: string;
    child_id: string;
    started_at: string;
    ends_at: string;
    is_active: boolean;
  }>
> {
  const ctx = "request" in request ? request.request : request;
  const res = await ctx.get(`${backendBaseUrl()}/api/dashboard/live/sessions`, {
    headers: { Authorization: `Bearer ${parent.jwt}` },
  });
  if (!res.ok()) {
    throw new Error(`live/sessions ${res.status()}: ${await res.text()}`);
  }
  return await res.json();
}

/**
 * Wait until /api/dashboard/live/sessions reports a live session for the
 * given child. Returns the child_session_id. Polls every 250ms up to
 * `timeoutMs`.
 */
export async function waitForLiveSessionId(
  page: Page,
  parent: ParentSession,
  childId: string,
  timeoutMs = 15_000,
): Promise<string> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const sessions = await listLiveSessions(page, parent);
    const match = sessions.find((s) => s.child_id === childId && s.is_active);
    if (match) return match.child_session_id;
    await page.waitForTimeout(250);
  }
  throw new Error(`No live session for child ${childId} within ${timeoutMs}ms`);
}

// ---------------------------------------------------------------------------
// Tiny crypto utils (kept inline to avoid pulling extra deps into Playwright)
// ---------------------------------------------------------------------------

function randomBytes(n: number): Uint8Array {
  const out = new Uint8Array(n);
  // crypto.getRandomValues is available in Node >= 19 globally.
  globalThis.crypto.getRandomValues(out);
  return out;
}

function randomBase64(n: number): string {
  return bytesToBase64(randomBytes(n));
}

export function bytesToBase64(bytes: Uint8Array): string {
  let bin = "";
  for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
  // btoa is available in modern Node.
  return globalThis.btoa(bin);
}
