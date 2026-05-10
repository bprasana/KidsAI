/**
 * TA-3 Journey 4: New Device Blocked → Parent Approves → Kid Resumes.
 *
 * Pre-conditions:
 *   - Parent + child + grant exist.
 *   - Kid has used the link from one device fingerprint already (so that
 *     fingerprint is auto-approved going forward).
 *
 * Steps verified:
 *   1. Opening the kid URL with a *different* fingerprint surfaces the
 *      `NeedsApproval` screen (no chat input).
 *   2. The backend enqueues an OTP with `purpose=new_device`; we capture
 *      it via `/dev/last-otp`.
 *   3. Verifying the OTP via `/api/auth/verify-otp` (purpose=new_device)
 *      flips the device to approved.
 *   4. The NeedsApproval polling hook (5s interval) detects approval and
 *      reloads → the chat shell renders.
 */

import { expect, test } from "@playwright/test";

import {
  completeOnboarding,
  createChild,
  getOtpForEmail,
  issueGrant,
  openKidLink,
  signupParent,
  uniqueTestEmail,
} from "./helpers";

const FIRST_DEVICE = {
  userAgent:
    "Mozilla/5.0 (TestKid; FirstDevice) AppleWebKit/537.36 KHTML/Playwright",
  viewport: { width: 412, height: 915 },
  locale: "en-US",
  timezoneId: "UTC",
} as const;

const SECOND_DEVICE = {
  userAgent:
    "Mozilla/5.0 (TestKid; SecondDevice; iPad-ish) AppleWebKit/537.36 KHTML/Playwright",
  viewport: { width: 1024, height: 768 },
  locale: "en-GB",
  timezoneId: "Europe/London",
} as const;

test("Journey 4: new device requires OTP approval before chat opens", async ({
  browser,
}) => {
  const parentCtx = await browser.newContext();
  const parentPage = await parentCtx.newPage();
  const email = uniqueTestEmail("j4");
  const parent = await signupParent(parentPage, {
    email,
    passphrase: "device approval passphrase example",
  });
  const child = await createChild(parentPage, parent, {
    nickname: "Roamer",
    sessionMinutes: 15,
  });
  await issueGrant(parentPage, parent, child, 30);

  // ---- 1) First device opens the link → auto-approved (no OTP required) ----
  const { context: firstCtx, page: firstPage } = await openKidLink(
    browser,
    child.linkUrl,
    FIRST_DEVICE,
  );
  try {
    await firstPage.waitForSelector(
      '[data-testid="onboarding-step"], [data-testid="chat-input"]',
      { timeout: 30_000 },
    );
    expect(
      await firstPage.locator('[data-testid="needs-approval"]').count(),
      "First device should not require OTP approval",
    ).toBe(0);
    // Complete onboarding so the device row is durable.
    await completeOnboarding(firstPage, { nickname: "Roamer" });
  } finally {
    await firstCtx.close();
  }

  // ---- 2) Second device with a different fingerprint → NeedsApproval ----
  const { context: secondCtx, page: secondPage } = await openKidLink(
    browser,
    child.linkUrl,
    SECOND_DEVICE,
  );
  try {
    await secondPage.waitForSelector('[data-testid="needs-approval"]', {
      timeout: 15_000,
    });

    // ---- 3) Capture the new_device OTP from /dev/last-otp ----
    const code = await getOtpForEmail(secondPage, email, {
      purpose: "new_device",
      timeoutMs: 10_000,
    });
    expect(code).toMatch(/^\d{4,8}$/);

    // ---- 4) Verify the OTP via the backend so the device flips to approved ----
    const verifyRes = await secondPage.request.post(
      `${process.env.E2E_BACKEND_URL || "http://localhost:8000"}/api/auth/verify-otp`,
      {
        data: { email, code, purpose: "new_device" },
      },
    );
    // The verify-otp route always returns a parent JWT envelope; the
    // backend's `verify_otp` flips the matching OtpChallenge to consumed
    // and (for purpose=new_device) the auth_service is responsible for
    // approving the pending device. If the latter wiring isn't complete
    // for purpose=new_device, the test surfaces it here.
    expect(verifyRes.status()).toBe(200);

    // The NeedsApproval component polls /api/auth/session-status every 5s;
    // it reloads on approval. We wait up to 15s for the chat shell.
    await secondPage.waitForSelector(
      '[data-testid="chat-input"], [data-testid="onboarding-step"]',
      { timeout: 15_000 },
    );
    expect(
      await secondPage.locator('[data-testid="needs-approval"]').count(),
    ).toBe(0);
  } finally {
    await secondCtx.close();
  }
});
