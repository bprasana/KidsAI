/**
 * Phase 9.3 — kid happy-path session.
 *
 * Drives every kid CTA end-to-end:
 *
 *   1. Setup: parent + child + grant.
 *   2. Open the kid URL on a fresh browser context → ``needs-approval``
 *      screen (every brand-new ``Device`` row starts with
 *      ``approved_at = NULL`` per ``backend/services/auth_service.py``).
 *   3. Capture the ``new_device`` OTP via the ``LocalCaptureProvider``
 *      (``/dev/last-otp?email=...&purpose=new_device``).
 *   4. Approve via the parent dashboard's AlertsPanel UI
 *      (``parent-alert-otp-input-{hash}`` + ``parent-alert-approve-{hash}``)
 *      — this is the brief's hard requirement: exercise the AlertsPanel
 *      CTA on the happy path so we know the UI wiring is intact.
 *   5. Kid tab unlocks → onboarding → mood picker, pick a mood.
 *   6. Send 3 chat messages, assert each gets a mock-Gemini reply.
 *   7. Per-turn reaction emoji clicks (one per assistant bubble).
 *   8. Force the timer to fire ``time_up`` → end-of-session reflection
 *      picker → submit rating + tag.
 *
 * Tagged ``test.slow()`` because the WS round-trip + full kid + parent
 * choreography pushes the spec close to the default 30s budget.
 */
import { test, expect } from "./fixtures/auth";
import { latestOtpFor, expireSessionNow } from "./fixtures/backend";
import { ParentDashboardPage } from "./pages/ParentDashboardPage";
import { KidChatPage } from "./pages/KidChatPage";

const KID_FINGERPRINT = {
  userAgent:
    "Mozilla/5.0 (TestKid; HappyPath) AppleWebKit/537.36 KHTML/Playwright",
  viewport: { width: 412, height: 915 },
  locale: "en-US",
  timezoneId: "UTC",
} as const;

test.describe("Kid happy-path session", () => {
  test("new-device OTP → AlertsPanel approve → mood → 3 chats with reactions → end reflection", async ({
    browser,
    page,
    parent,
  }) => {
    test.slow();
    test.setTimeout(180_000);

    // -- Setup: parent + child + grant --------------------------------
    const child = await parent.createChild({
      nickname: "Buddy",
      sessionMinutes: 30,
    });
    await parent.issueGrant(child, 30);

    // -- Kid: open the URL on a fresh device → needs-approval ---------
    const kidCtx = await browser.newContext(KID_FINGERPRINT);
    const kidPage = await kidCtx.newPage();
    const kid = new KidChatPage(kidPage);
    try {
      const t0 = Date.now() - 250;
      await kid.goto(child.linkUrl);
      await expect(kid.needsApprovalLocator()).toBeVisible({
        timeout: 15_000,
      });

      // -- Capture THIS kid's new_device OTP ------------------------
      // ``notBeforeMs`` filters out OTPs left in the capture buffer by
      // earlier specs that share the worker-cached parent.
      const code = await latestOtpFor(kidPage, parent.email, {
        purpose: "new_device",
        timeoutMs: 15_000,
        notBeforeMs: t0,
      });
      expect(code).toMatch(/^\d{4,8}$/);

      // -- Parent: approve via AlertsPanel UI -----------------------
      // The AlertsPanel renders even when the in-memory crypto state
      // is locked — it doesn't decrypt anything. ``applyJwtToPage``
      // is sufficient (and avoids a second login OTP that would land
      // in the capture buffer alongside the kid's new_device OTP).
      await parent.applyJwtToPage(page);
      const dashboard = new ParentDashboardPage(page);
      await dashboard.goto();

      const alertList = page.locator('[data-testid="parent-alerts-list"]');
      await expect(alertList).toBeVisible({ timeout: 10_000 });

      // Pick the alert row whose child_id matches THIS spec's child.
      // Cross-spec pollution leaves alerts for other children in the
      // panel; selecting the first row would race with whatever spec
      // ran before us.
      const deviceIdHash = await waitForAlertDeviceHash(
        parent,
        child.childId,
      );
      await expect(
        page.locator(`[data-testid="parent-alert-${deviceIdHash}"]`),
      ).toBeVisible({ timeout: 10_000 });
      await dashboard.approveDeviceAlert(deviceIdHash, code, parent.email);

      // -- Kid tab unlocks → onboarding → mood ----------------------
      await kid.waitForUnlock(30_000);
      expect(await kid.needsApprovalLocator().count()).toBe(0);
      await kid.completeOnboarding({ nickname: "Buddy" });
      // Mood picker may render after onboarding; if so, exercise it.
      if (await kid.moodPickerLocator().count()) {
        await kid.pickMood("happy");
      }

      // -- 3 chat messages with per-turn reactions ------------------
      await kid.sendMessage("what's 5 plus 3?");
      await kid.reactToLatestTurn("thumbs_up");

      await kid.sendMessage("can you tell me about space?");
      await kid.reactToLatestTurn("loved_it");

      await kid.sendMessage("what comes after 99?");
      await kid.reactToLatestTurn("confused");

      expect(await kid.assistantBubbles().count()).toBeGreaterThanOrEqual(3);
      expect(await kid.userBubbles().count()).toBeGreaterThanOrEqual(3);

      // -- Force end-of-session via /dev/fast-forward ----------------
      const live = await parent.authedFetch<
        Array<{ child_session_id: string; child_id: string }>
      >("/api/dashboard/live/sessions");
      const my = live.find((s) => s.child_id === child.childId);
      expect(my, "kid should have a live session").toBeTruthy();
      await expireSessionNow(kidPage, my!.child_session_id);

      try {
        await kid.chatInput().fill("are we done?");
        await kidPage.click('[data-testid="chat-send"]');
      } catch {
        // input may already be disabled
      }

      await expect(kid.endReflectionLocator()).toBeVisible({
        timeout: 30_000,
      });
      await kid.pickEndRating(5);
      await kid.clickEndReflectionNext();
      await kid.pickEndTag("learning");
      await kid.submitEndReflection();
      await expect(kid.sessionEndedLocator()).toBeVisible({
        timeout: 10_000,
      });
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
