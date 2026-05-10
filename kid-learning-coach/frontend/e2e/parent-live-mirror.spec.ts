/**
 * Phase 9.3 — parent live mirror journey.
 *
 * Two contexts in one spec: the parent's dashboard mirrors the kid's
 * messages in real time via the ``/api/dashboard/live/{csid}`` WS, and
 * the parent's "End session now" CTA on the live mirror kills the
 * session within a few seconds.
 *
 * Tagged ``test.slow()`` because the WS round-trip + render time can
 * push the spec close to the 30s budget on slower machines.
 */
import { test, expect } from "./fixtures/auth";
import { approveKidDeviceViaApi } from "./fixtures/backend";
import { ParentDashboardPage } from "./pages/ParentDashboardPage";
import { KidChatPage } from "./pages/KidChatPage";

test.describe.configure({ retries: 1 });

const FINGERPRINT = {
  userAgent:
    "Mozilla/5.0 (TestKid; LiveMirror) AppleWebKit/537.36 KHTML/Playwright",
  viewport: { width: 412, height: 915 },
} as const;

test.describe("Parent live mirror", () => {
  test("kid messages stream to parent transcript; parent kill ends session", async ({
    browser,
    page,
    parent,
  }) => {
    test.slow();
    test.setTimeout(180_000);

    // -- Setup: parent + child + grant ---------------------------------
    const child = await parent.createChild({
      nickname: "Mirrored",
      sessionMinutes: 30,
    });
    await parent.issueGrant(child, 30);

    // -- Kid: open + approve device + onboarding ----------------------
    const kidCtx = await browser.newContext(FINGERPRINT);
    const kidPage = await kidCtx.newPage();
    const kid = new KidChatPage(kidPage);
    try {
      const t0 = Date.now() - 250;
      await kid.goto(child.linkUrl);
      await expect(kid.needsApprovalLocator()).toBeVisible({
        timeout: 15_000,
      });
      await approveKidDeviceViaApi(kidPage, parent.email, {
        notBeforeMs: t0,
      });
      await kid.waitForUnlock(30_000);
      await kid.completeOnboarding({ nickname: "Mirrored" });
      if (await kid.moodPickerLocator().count()) {
        await kid.skipMood();
      }

      // -- Parent: open the child's overview -------------------------
      await parent.applyJwtToPage(page);
      const dashboard = new ParentDashboardPage(page);
      await dashboard.openChild(child.childId);

      // Look up the active csid via the live-sessions API so we can
      // address the live-mirror element by its scoped data-testid.
      const csid = await waitForLiveCsid(parent, child.childId);
      const mirror = dashboard.liveMirrorLocator(csid);
      await expect(mirror).toBeVisible({ timeout: 15_000 });

      // -- Kid sends messages → parent sees them ---------------------
      await kid.sendMessage("hello parent");
      await kid.sendMessage("watch me chat");

      await expect
        .poll(async () => dashboard.liveTranscriptLines().count(), {
          timeout: 30_000,
        })
        .toBeGreaterThanOrEqual(2);

      // -- Parent kills via the live-mirror Kill switch CTA -----------
      await dashboard.killSessionFromLiveMirror(csid);
      // Within a few seconds the kid sees the end-of-session reflection
      // picker (which only renders after ``sessionEnded === true``). Skip
      // through it to reach the terminal SessionEnded screen and assert
      // ``data-end-reason="parent_kill"``.
      const reflection = kidPage.getByTestId("kid-end-reflection");
      await expect(reflection).toBeVisible({ timeout: 15_000 });
      // Skip the rating step, then skip the tag step.
      await kidPage.getByTestId("kid-end-reflection-skip").click();
      await expect(kid.sessionEndedLocator()).toBeVisible({
        timeout: 10_000,
      });
      const reason = await kid
        .sessionEndedLocator()
        .getAttribute("data-end-reason");
      expect(reason).toBe("parent_kill");
    } finally {
      await kidCtx.close();
    }
  });
});

async function waitForLiveCsid(
  parent: { authedFetch: <T>(p: string) => Promise<T> },
  childId: string,
  timeoutMs = 30_000,
): Promise<string> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const live = await parent.authedFetch<
        Array<{ child_session_id: string; child_id: string; is_active: boolean }>
      >("/api/dashboard/live/sessions");
      const match = live.find((s) => s.child_id === childId && s.is_active);
      if (match) return match.child_session_id;
    } catch {
      // ignore — retry until deadline
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error(`No live session for child ${childId} within ${timeoutMs}ms`);
}
