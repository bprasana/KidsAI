/**
 * Phase 9.3 — kid session extensions journey.
 *
 * Verifies the time-warning prompt + Extend +15 CTA + the cap-reached
 * branch:
 *
 *   1. Parent has a child with ``max_extensions_per_session = 1``.
 *   2. Kid opens a session, gets approved (every fresh device requires
 *      a ``new_device`` OTP), completes onboarding, sends a message.
 *   3. Force the session to <5min remaining via ``/dev/fast-forward``.
 *   4. Time-warning prompt renders. Click ``kid-time-warning-extend``.
 *   5. Assert success: prompt closes, the extension toast surfaces,
 *      session continues.
 *   6. Force <5min remaining again. Time-warning re-renders.
 *   7. Click extend a SECOND time — the BE returns 400 (cap reached);
 *      the prompt stays open with the cap-reached banner and only the
 *      Stop CTA remains.
 *
 * Tagged ``test.slow()`` because the WS-driven time_warning frame can
 * take a moment to arrive after we move ``ends_at``.
 */
import { test, expect } from "./fixtures/auth";
import { approveKidDeviceViaApi, expireSessionSoon } from "./fixtures/backend";
import { KidChatPage } from "./pages/KidChatPage";

test.describe.configure({ retries: 1 });

const FINGERPRINT = {
  userAgent:
    "Mozilla/5.0 (TestKid; Extensions) AppleWebKit/537.36 KHTML/Playwright",
  viewport: { width: 412, height: 915 },
  locale: "en-US",
  timezoneId: "UTC",
} as const;

test.describe("Kid extensions", () => {
  test("extend +15 succeeds, then second extend hits cap", async ({
    browser,
    parent,
  }) => {
    test.slow();
    test.setTimeout(180_000);

    // -- Setup: parent + child + grant + max_ext=1 ---------------------
    const child = await parent.createChild({
      nickname: "Extender",
      sessionMinutes: 10,
    });
    await parent.issueGrant(child, 30);

    await parent.authedFetch(`/api/parent/children/${child.childId}`, {
      method: "PATCH",
      data: {
        session_minutes: 10,
        active_hours_start: 0,
        active_hours_end: 23,
        max_extensions_per_session: 1,
        allow_kid_extension_without_otp: true,
      },
    });

    const ctx = await browser.newContext(FINGERPRINT);
    const kidPage = await ctx.newPage();
    const kid = new KidChatPage(kidPage);
    try {
      const t0 = Date.now() - 250;
      await kid.goto(child.linkUrl);
      await expect(kid.needsApprovalLocator()).toBeVisible({
        timeout: 15_000,
      });
      // Approve the kid's device via the API path — the AlertsPanel UI
      // approval is exercised in the happy-path + alerts specs.
      await approveKidDeviceViaApi(kidPage, parent.email, {
        notBeforeMs: t0,
      });
      await kid.waitForUnlock(30_000);
      await kid.completeOnboarding({ nickname: "Extender" });
      if (await kid.moodPickerLocator().count()) {
        await kid.skipMood();
      }
      await kid.sendMessage("hi buddy", { timeoutMs: 20_000 });

      // -- Look up the live csid via the dashboard live API --------
      const live = await parent.authedFetch<
        Array<{ child_session_id: string; child_id: string }>
      >("/api/dashboard/live/sessions");
      const my = live.find((s) => s.child_id === child.childId);
      expect(my, "kid should have a live session").toBeTruthy();
      const csid = my!.child_session_id;

      // -- Force <5min remaining → time_warning fires --------------
      // 4m30s = 270s. The BE warning fires when remaining <= 5min.
      await expireSessionSoon(kidPage, csid, 270);
      await expect(kid.timeWarningPromptLocator()).toBeVisible({
        timeout: 30_000,
      });

      // -- Extend +15 ------------------------------------------------
      await kid.clickExtend();
      await expect(kid.timeWarningPromptLocator()).toHaveCount(0, {
        timeout: 15_000,
      });
      await expect(
        kidPage.locator('[data-testid="kid-extension-toast"]'),
      ).toBeVisible({ timeout: 10_000 });

      // Session continues — chat input still active.
      await expect(kid.chatInput()).toBeEnabled({ timeout: 10_000 });

      // -- Force <5min remaining AGAIN to trigger second warning ----
      await expireSessionSoon(kidPage, csid, 270);
      await expect(kid.timeWarningPromptLocator()).toBeVisible({
        timeout: 30_000,
      });

      // -- Second extend → cap reached ------------------------------
      const extendBtn = kidPage.locator(
        '[data-testid="kid-time-warning-extend"]',
      );
      if (await extendBtn.count()) {
        await extendBtn.click();
      }
      await expect(
        kid.timeWarningPromptLocator().getByText(/all our extra time/i),
      ).toBeVisible({ timeout: 10_000 });
      // Extend CTA gone, only Stop remains.
      await expect(
        kidPage.locator('[data-testid="kid-time-warning-extend"]'),
      ).toHaveCount(0);
      await expect(
        kidPage.locator('[data-testid="kid-time-warning-stop"]'),
      ).toBeVisible();
    } finally {
      await ctx.close();
    }
  });
});
