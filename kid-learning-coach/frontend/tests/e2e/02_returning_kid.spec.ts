/**
 * TA-3 Journey 2: Returning Kid Session.
 *
 * Pre-conditions:
 *   - Parent + child + grant exist.
 *   - Kid has completed one prior session (onboarding done, wiki seeded).
 *
 * Steps verified:
 *   1. Re-opening the kid URL with the SAME device fingerprint as the first
 *      session is recognised — no OTP, the chat shell loads directly.
 *   2. The assistant greets / responds without re-running onboarding.
 *   3. The kid sends 3 math questions in a row — each gets an assistant
 *      reply (we don't enforce "no direct answer" beyond a soft check that
 *      ALL three questions get assistant bubbles, since with the mock
 *      Gemini transport the response text is canned).
 *   4. /dev/fast-forward → 30s before the timer ends → SessionTimer's
 *      `data-level` attribute switches to "warn" or "danger" (depending on
 *      thresholds in useSessionTimer).
 *   5. /dev/fast-forward → past `ends_at` → next message triggers the
 *      orchestrator's time-up handler and the SessionEnded screen renders.
 */

import { expect, test } from "@playwright/test";

import {
  completeFirstSession,
  createChild,
  fastForwardSession,
  issueGrant,
  openKidLink,
  sendKidMessage,
  signupParent,
  uniqueTestEmail,
  waitForLiveSessionId,
} from "./helpers";

const STABLE_FINGERPRINT = {
  userAgent:
    "Mozilla/5.0 (TestKid; ReturningSession) AppleWebKit/537.36 KHTML/Playwright",
  viewport: { width: 412, height: 915 },
  locale: "en-US",
  timezoneId: "UTC",
} as const;

test("Journey 2: returning kid -> math chat -> timer warnings -> session end", async ({
  browser,
}) => {
  // ---- Pre-conditions: parent + child + grant + first session done ----
  const parentCtx = await browser.newContext();
  const parentPage = await parentCtx.newPage();
  const parent = await signupParent(parentPage, {
    email: uniqueTestEmail("j2"),
    passphrase: "another correct horse battery staple",
  });
  const child = await createChild(parentPage, parent, {
    nickname: "Returner",
    sessionMinutes: 10,
  });
  await issueGrant(parentPage, parent, child, 30);

  // First session: onboarding + 1 message + force-end.
  const { context: firstKidCtx, page: firstKidPage } = await openKidLink(
    browser,
    child.linkUrl,
    STABLE_FINGERPRINT,
  );
  try {
    await firstKidPage.waitForSelector('[data-testid="onboarding-step"]', {
      timeout: 30_000,
    });
    const firstSessionId = await waitForLiveSessionId(
      parentPage,
      parent,
      child.childId,
      30_000,
    );
    await completeFirstSession(firstKidPage, {
      childSessionId: firstSessionId,
      answers: { nickname: "Returner" },
    });
  } finally {
    await firstKidCtx.close();
  }

  // ---- Returning session ----
  const { context: kidCtx, page: kidPage } = await openKidLink(
    browser,
    child.linkUrl,
    STABLE_FINGERPRINT,
  );
  try {
    // Same fingerprint = no OTP, no onboarding (kid has had one prior session).
    await kidPage.waitForSelector(
      '[data-testid="chat-input"], [data-testid="needs-approval"], [data-testid="onboarding-step"]',
      { timeout: 30_000 },
    );
    expect(
      await kidPage.locator('[data-testid="needs-approval"]').count(),
      "Same device should be auto-approved",
    ).toBe(0);
    expect(
      await kidPage.locator('[data-testid="onboarding-step"]').count(),
      "Returning kid should skip onboarding",
    ).toBe(0);

    const sessionId = await waitForLiveSessionId(
      parentPage,
      parent,
      child.childId,
      30_000,
    );

    // 3 math messages — assert each gets an assistant reply.
    const before = await kidPage
      .locator('[data-testid="message-bubble-assistant"]')
      .count();
    await sendKidMessage(kidPage, "what's 5+3?");
    await sendKidMessage(kidPage, "and 12-4?");
    await sendKidMessage(kidPage, "now 7x6?");
    const after = await kidPage
      .locator('[data-testid="message-bubble-assistant"]')
      .count();
    expect(after).toBeGreaterThanOrEqual(before + 3);

    // Soft check: assistant bubbles SHOULD be guidance, not the bare answer.
    // Mock transport returns canned text so this is a regression sentinel,
    // not a strict invariant — log on miss but don't fail the journey.
    const lastThree = await kidPage
      .locator('[data-testid="message-bubble-assistant"]')
      .allInnerTexts()
      .then((arr) => arr.slice(-3).join(" "));
    if (/\b8\b|\b8\.0\b|\b42\b/.test(lastThree)) {
      // eslint-disable-next-line no-console
      console.warn(
        "[journey-2] assistant text contained a literal answer — review prompt:",
        lastThree.slice(0, 200),
      );
    }

    // ---- Timer warn/danger transitions ----
    // Move ends_at to 30 seconds out. The kid SessionTimer hook re-renders
    // every second; data-level should flip to "warn" or "danger".
    await fastForwardSession(kidPage, sessionId, 30);
    await expect
      .poll(
        async () =>
          await kidPage
            .locator('[data-testid="session-timer"]')
            .getAttribute("data-level"),
        { timeout: 10_000 },
      )
      .toMatch(/warn|danger/);

    // Move past ends_at and send one more message → server emits time_up.
    await fastForwardSession(kidPage, sessionId, -5);
    try {
      await kidPage.fill('[data-testid="chat-input"]', "are we done?");
      await kidPage.click('[data-testid="chat-send"]');
    } catch {
      // input may already be disabled if the timer just ended client-side.
    }
    await kidPage.waitForSelector('[data-testid="session-ended"]', {
      timeout: 15_000,
    });
    const reason = await kidPage
      .locator('[data-testid="session-ended"]')
      .getAttribute("data-end-reason");
    expect(reason).toBe("time_up");
  } finally {
    await kidCtx.close();
  }
});
