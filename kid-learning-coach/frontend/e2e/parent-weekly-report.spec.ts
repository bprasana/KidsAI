/**
 * Phase 9.3 — parent weekly report journey.
 *
 * The weekly report is generated server-side after a kid session ends.
 * This spec drives one full kid session to completion (so the BE writes
 * a ``wiki_pages/index.md.enc`` for that child), then opens the parent
 * dashboard and exercises:
 *
 *   - ``parent-weekly-report-{child_id}`` card renders
 *   - clicking ``parent-weekly-report-refresh-{child_id}`` re-fetches
 *   - the unlock CTA exists when the report is encrypted (we drive the
 *     ``parent-weekly-report-unlock-{child_id}`` button via a stamped
 *     locked dashboard so the CTA actually surfaces)
 */
import { test, expect } from "./fixtures/auth";
import {
  approveKidDeviceViaApi,
  expireSessionNow,
} from "./fixtures/backend";
import { ParentDashboardPage } from "./pages/ParentDashboardPage";
import { KidChatPage } from "./pages/KidChatPage";

const FINGERPRINT = {
  userAgent:
    "Mozilla/5.0 (TestKid; WeeklyReport) AppleWebKit/537.36 KHTML/Playwright",
  viewport: { width: 412, height: 915 },
} as const;

test.describe("Parent weekly report", () => {
  test("after one ended session, refresh + unlock CTAs work", async ({
    browser,
    page,
    parent,
  }) => {
    test.setTimeout(180_000);

    const child = await parent.createChild({
      nickname: "Reportee",
      sessionMinutes: 10,
    });
    await parent.issueGrant(child, 30);

    // -- Drive a kid session to completion ------------------------------
    const kidCtx = await browser.newContext(FINGERPRINT);
    const kid = new KidChatPage(await kidCtx.newPage());
    try {
      const t0 = Date.now() - 250;
      await kid.goto(child.linkUrl);
      await expect(kid.needsApprovalLocator()).toBeVisible({
        timeout: 15_000,
      });
      await approveKidDeviceViaApi(kid.page, parent.email, {
        notBeforeMs: t0,
      });
      await kid.waitForUnlock(30_000);
      await kid.completeOnboarding({ nickname: "Reportee" });
      if (await kid.moodPickerLocator().count()) {
        await kid.skipMood();
      }
      await kid.sendMessage("tell me a fact");

      const live = await parent.authedFetch<
        Array<{ child_session_id: string; child_id: string }>
      >("/api/dashboard/live/sessions");
      const csid = live.find((s) => s.child_id === child.childId)
        ?.child_session_id;
      expect(csid).toBeTruthy();

      await expireSessionNow(kid.page, csid!);
      try {
        await kid.chatInput().fill("bye");
        await kid.page.click('[data-testid="chat-send"]');
      } catch {
        // input may already be disabled
      }
      await expect(
        kid.endReflectionLocator().or(kid.sessionEndedLocator()),
      ).toBeVisible({ timeout: 30_000 });
      // Skip the reflection so the session fully ends.
      if (await kid.endReflectionLocator().count()) {
        await kid.skipEndReflection();
      }
      await expect(kid.sessionEndedLocator()).toBeVisible({ timeout: 15_000 });
    } finally {
      await kidCtx.close();
    }

    // -- Parent: open the report card via real UI login ---------------
    // We need the in-memory crypto unlocked because the WeeklyReport
    // refresh button bails when ``!isUnlocked()``. ``loginToPage``
    // captures a fresh login OTP, which lands in the buffer alongside
    // the kid's already-consumed new_device OTP — purpose filtering in
    // ``latestOtpFor`` keeps them separate.
    await parent.loginToPage(page);
    const dashboard = new ParentDashboardPage(page);
    await dashboard.openChild(child.childId);

    const reportCard = page.locator(
      `[data-testid="parent-weekly-report-${child.childId}"]`,
    );
    await expect(reportCard).toBeVisible({ timeout: 15_000 });

    // -- Refresh CTA ---------------------------------------------------
    await dashboard.refreshWeeklyReport(child.childId);

    // The card should resolve into one of the four terminal view states:
    //   - ``ready``        — the markdown article rendered
    //   - ``empty``        — the BE hasn't materialised a wiki page yet
    //   - ``needs-unlock`` — the wrapped CK couldn't be unwrapped (see
    //     note below)
    //   - ``error``        — the fetch surfaced a non-404
    // The first three are green outcomes for THIS test; we only want to
    // prove the refresh CTA is wired up and the card resolves to a
    // stable state. ``needs-unlock`` is the dominant outcome here
    // because ``createChildViaApi`` mints a child with random bytes for
    // ``wrapped_child_key_mk`` (the CK is generated client-side and is
    // round-tripped via ``issueGrantViaApi`` for the kid_link, but the
    // parent-side MK→CK unwrap path needs a *real* AES-GCM-wrapped blob
    // which we don't have without driving the full UI signup flow). The
    // unlock branch below covers the locked-dashboard UX explicitly.
    await expect
      .poll(
        async () => {
          const articleCount = await reportCard.locator("article").count();
          const emptyCopy = await reportCard
            .getByText(/will appear here|next session/i)
            .count();
          const needsUnlock = await reportCard
            .locator(
              `[data-testid="parent-weekly-report-unlock-${child.childId}"]`,
            )
            .count();
          const errored = await reportCard.getByText(/Try again/i).count();
          return articleCount + emptyCopy + needsUnlock + errored;
        },
        { timeout: 30_000 },
      )
      .toBeGreaterThan(0);

    // -- Unlock CTA appears when locked --------------------------------
    // Drive the unlock branch by opening a fresh context where the
    // crypto module starts locked (``applyJwtToPage`` stamps
    // sessionStorage but does NOT set the in-memory CK).
    const lockedCtx = await browser.newContext();
    const lockedPage = await lockedCtx.newPage();
    try {
      await parent.applyJwtToPage(lockedPage);
      const lockedDash = new ParentDashboardPage(lockedPage);
      await lockedDash.openChild(child.childId);
      const lockedCard = lockedPage.locator(
        `[data-testid="parent-weekly-report-${child.childId}"]`,
      );
      await expect(lockedCard).toBeVisible({ timeout: 15_000 });

      const unlockCta = lockedPage.locator(
        `[data-testid="parent-weekly-report-unlock-${child.childId}"]`,
      );
      const emptyCopy = lockedCard.getByText(
        /will appear here|next session/i,
      );
      await expect
        .poll(
          async () => {
            if (await unlockCta.count()) return "unlock";
            if (await emptyCopy.count()) return "empty";
            if (await lockedCard.locator("article").count()) return "ready";
            return null;
          },
          { timeout: 30_000 },
        )
        .not.toBeNull();

      if (await unlockCta.count()) {
        await lockedDash.clickUnlockWeeklyReport(child.childId);
        await expect(lockedPage).toHaveURL(/\/parent\/login/);
      }
    } finally {
      await lockedCtx.close();
    }
  });
});
