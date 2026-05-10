/**
 * Phase 9.3 — parent alerts journey.
 *
 * Triggers a fresh new-device OTP for a known child by opening the kid
 * URL on a NEW fingerprint, then exercises both AlertsPanel approval
 * surfaces:
 *
 *   1. Inline approve via ``parent-alert-otp-input-{hash}`` +
 *      ``parent-alert-approve-{hash}``.
 *   2. Manual approve via ``parent-alerts-manual-form`` (always
 *      rendered as a collapsed ``<details>``).
 *
 * Each child gets a fresh ``Device`` row, which on the BE starts as
 * ``approved_at=NULL`` — so the kid's first contact with that
 * fingerprint always triggers a ``new_device`` OTP that the parent
 * must approve. We use that to simulate an alert appearing in the
 * dashboard.
 */
import { test, expect } from "./fixtures/auth";
import { latestOtpFor } from "./fixtures/backend";
import { ParentDashboardPage } from "./pages/ParentDashboardPage";
import { KidChatPage } from "./pages/KidChatPage";

const PRIMARY_FINGERPRINT = {
  userAgent:
    "Mozilla/5.0 (TestKid; Alerts; Inline) AppleWebKit/537.36 KHTML/Playwright",
  viewport: { width: 412, height: 915 },
} as const;

const MANUAL_FINGERPRINT = {
  userAgent:
    "Mozilla/5.0 (TestKid; Alerts; Manual) AppleWebKit/537.36 KHTML/Playwright",
  viewport: { width: 1024, height: 768 },
  locale: "en-GB",
  timezoneId: "Europe/London",
} as const;

test.describe("Parent alerts panel", () => {
  test("inline alert row → OTP input + approve unlocks kid", async ({
    browser,
    page,
    parent,
  }) => {
    test.setTimeout(120_000);

    const child = await parent.createChild({
      nickname: "AlertTarget",
      sessionMinutes: 30,
    });
    await parent.issueGrant(child, 30);

    // -- Kid: open URL → triggers new-device OTP ---------------------
    const kidCtx = await browser.newContext(PRIMARY_FINGERPRINT);
    const kid = new KidChatPage(await kidCtx.newPage());
    try {
      const t0 = Date.now() - 250;
      await kid.goto(child.linkUrl);
      await expect(kid.needsApprovalLocator()).toBeVisible({
        timeout: 15_000,
      });

      const code = await latestOtpFor(kid.page, parent.email, {
        purpose: "new_device",
        timeoutMs: 15_000,
        notBeforeMs: t0,
      });

      // -- Parent dashboard: alert + inline approve ------------------
      await parent.applyJwtToPage(page);
      const dashboard = new ParentDashboardPage(page);
      await dashboard.goto();

      const alertList = page.locator('[data-testid="parent-alerts-list"]');
      await expect(alertList).toBeVisible({ timeout: 10_000 });

      // Pick the alert row whose child_id matches THIS spec's child.
      // The shared worker-parent's panel may also list alerts left
      // pending by previous specs; targeting the first row would race.
      const deviceIdHash = await waitForAlertDeviceHash(
        parent,
        child.childId,
      );
      const alertRow = page.locator(
        `[data-testid="parent-alert-${deviceIdHash}"]`,
      );
      await expect(alertRow).toBeVisible({ timeout: 10_000 });
      await dashboard.approveDeviceAlert(deviceIdHash, code, parent.email);

      // The alert row either flips to a success message
      // ("Approved. The kid can refresh their tab now.") OR unmounts
      // entirely on the next ``/api/dashboard/alerts`` poll because the
      // BE no longer lists the now-approved device. Both are valid
      // success signals; we accept whichever wins the race.
      await expect
        .poll(
          async () => {
            const stillThere = await alertRow.count();
            if (stillThere === 0) return true;
            return await alertRow.getByText(/Approved/i).count();
          },
          { timeout: 15_000 },
        )
        .toBeTruthy();

      // The kid tab unlocks and the chat shell loads.
      await kid.waitForUnlock(30_000);
      expect(await kid.needsApprovalLocator().count()).toBe(0);
    } finally {
      await kidCtx.close();
    }
  });

  test("manual OTP form approves a device", async ({
    browser,
    page,
    parent,
  }) => {
    test.setTimeout(120_000);

    const child = await parent.createChild({
      nickname: "ManualAlert",
      sessionMinutes: 30,
    });
    await parent.issueGrant(child, 30);

    // -- Kid: open URL → triggers new-device OTP ---------------------
    const kidCtx = await browser.newContext(MANUAL_FINGERPRINT);
    const kid = new KidChatPage(await kidCtx.newPage());
    try {
      const t0 = Date.now() - 250;
      await kid.goto(child.linkUrl);
      await expect(kid.needsApprovalLocator()).toBeVisible({
        timeout: 15_000,
      });
      const code = await latestOtpFor(kid.page, parent.email, {
        purpose: "new_device",
        timeoutMs: 15_000,
        notBeforeMs: t0,
      });

      await parent.applyJwtToPage(page);
      const dashboard = new ParentDashboardPage(page);
      await dashboard.goto();

      // The manual form is wrapped in a <details>; click the summary
      // to expand it. The summary's exact label is below.
      const summary = page.getByText(/Got an OTP for a new device/i);
      await expect(summary).toBeVisible({ timeout: 10_000 });
      // ``click`` toggles the details — we want it open. Idempotent
      // catch in case the panel is already expanded for some reason.
      await summary.click().catch(() => {
        /* details may already be open */
      });

      const manualForm = page.locator(
        '[data-testid="parent-alerts-manual-form"]',
      );
      await expect(manualForm).toBeVisible({ timeout: 5_000 });

      await dashboard.approveDeviceManually({
        email: parent.email,
        otp: code,
      });

      // The manual form swaps to its success copy. The inline alert
      // row may stay in its "enter OTP" state because nobody clicked
      // its approve button — the BE-side device row is still flipped
      // to ``approved_at != NULL`` so the kid tab unlocks anyway.
      await expect(
        page.getByText(/Approved\. The kid can refresh/i),
      ).toBeVisible({ timeout: 15_000 });

      // Kid tab eventually unlocks via the 5s child-session re-poll.
      await kid.waitForUnlock(30_000);
      expect(await kid.needsApprovalLocator().count()).toBe(0);
    } finally {
      await kidCtx.close();
    }
  });
});

/**
 * Wait for a ``new_device`` alert for ``childId`` to surface in
 * ``GET /api/dashboard/alerts``. Returns the alert's ``device_id_hash``
 * so the caller can address the AlertsPanel row by its scoped
 * ``data-testid``.
 */
async function waitForAlertDeviceHash(
  parent: { authedFetch: <T>(p: string) => Promise<T> },
  childId: string,
  timeoutMs = 30_000,
): Promise<string> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const resp = await parent.authedFetch<{
        alerts: Array<{ child_id: string; device_id_hash: string }>;
      }>("/api/dashboard/alerts");
      const match = resp.alerts.find((a) => a.child_id === childId);
      if (match) return match.device_id_hash;
    } catch {
      // ignore — retry until deadline
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error(
    `No new_device alert for child ${childId} within ${timeoutMs}ms`,
  );
}
