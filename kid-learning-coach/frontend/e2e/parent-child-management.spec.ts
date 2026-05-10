/**
 * Phase 9.3 — parent child-management journey.
 *
 * Verifies the parent dashboard CTAs that mutate child state:
 *
 *   1. Create a child via the UI ``parent-create-child`` button.
 *   2. Edit Settings (session-minutes, max-extensions=1, allow-extension-no-otp toggle)
 *      and assert the changes round-trip through the BE on a re-fetch.
 *   3. Issue a Kid Access Grant via the dashboard CTA, assert the kid URL is
 *      shown (via ``data-testid="kid-url"``), then revoke the grant and
 *      assert the URL is no longer marked as having an active grant.
 *
 * Uses the worker-cached parent fixture so we don't re-run signup; each
 * test mints a brand-new child to keep state hermetic.
 */
import { test, expect } from "./fixtures/auth";
import { ParentDashboardPage } from "./pages/ParentDashboardPage";

test.describe("Parent child-management", () => {
  test("create child → edit settings → save → values round-trip", async ({
    page,
    parent,
  }) => {
    await parent.loginToPage(page);
    const dashboard = new ParentDashboardPage(page);

    // -- Create the child via the UI -----------------------------------
    const nickname = `Tester-${Date.now().toString(36)}`;
    await dashboard.createChild({ nickname, sessionMinutes: 30 });

    // After creation the dashboard navigates to the child overview.
    await expect(page).toHaveURL(/\/parent\/dashboard\/child\//, {
      timeout: 15_000,
    });
    const childId = (page.url().match(/child\/([0-9a-f-]{36})/) ?? [])[1];
    expect(childId, "child id should be in the URL").toBeTruthy();

    // -- Edit Settings --------------------------------------------------
    await dashboard.setSessionMinutes(childId, 45);
    await dashboard.setActiveHours(childId, 6, 21);
    await dashboard.setMaxExtensions(childId, 1);
    await dashboard.setAllowExtensionWithoutOtp(childId, false);
    await dashboard.saveSettings(childId);

    // Toast / success notice — wait for it briefly.
    await expect(page.getByRole("status").first()).toBeVisible({
      timeout: 5_000,
    });

    // -- Round-trip check via the BE -----------------------------------
    const reread = await parent.authedFetch<
      Array<{
        id: string;
        session_minutes: number;
        active_hours_start: number;
        active_hours_end: number;
        max_extensions_per_session: number | null;
        allow_kid_extension_without_otp: boolean;
      }>
    >("/api/parent/children");
    const me = reread.find((c) => c.id === childId);
    expect(me, "child should be in /api/parent/children").toBeTruthy();
    expect(me!.session_minutes).toBe(45);
    expect(me!.active_hours_start).toBe(6);
    expect(me!.active_hours_end).toBe(21);
    expect(me!.max_extensions_per_session).toBe(1);
    expect(me!.allow_kid_extension_without_otp).toBe(false);
  });

  test("issue grant → kid URL shown → revoke grant → URL no longer 'active'", async ({
    page,
    parent,
  }) => {
    // Drive child creation through the UI so the wrapped CK material is
    // sealed with the in-page master key — the issue-grant CTA unwraps
    // that CK to mint the kid_link, and a fake wrappedCk (random bytes
    // from createChildViaApi) would fail GCM auth on the unwrap.
    await parent.loginToPage(page);
    const dashboard = new ParentDashboardPage(page);
    const nickname = `GrantTarget-${Date.now().toString(36)}`;
    await dashboard.createChild({ nickname, sessionMinutes: 30 });
    await expect(page).toHaveURL(/\/parent\/dashboard\/child\//, {
      timeout: 15_000,
    });
    const childId = (page.url().match(/child\/([0-9a-f-]{36})/) ?? [])[1];
    expect(childId, "child id should be in the URL").toBeTruthy();

    // The kid URL is rendered immediately on the child overview.
    const kidUrlEl = page.locator('[data-testid="kid-url"]');
    await expect(kidUrlEl).toBeVisible();
    expect(await kidUrlEl.innerText()).toContain("/kid/");

    // -- Issue grant ----------------------------------------------------
    await dashboard.openIssueGrantDialog(childId);
    await dashboard.confirmIssueGrant();

    // The KidAccessGrants component refreshes its OWN list after a
    // successful issue (see ``KidAccessGrants.tsx:90``), so the active
    // pill in the grant row is the most reliable UI signal. The hero
    // card's "Grant active" pill is driven by ``child.has_active_grant``
    // which is only refreshed when ``auth.children`` is re-fetched —
    // we don't drive that re-fetch in this spec.
    await expect(
      page.getByRole("list", { name: /Active grants/i }),
    ).toBeVisible({ timeout: 10_000 });

    // -- Read the active grant_id and revoke ----------------------------
    const grants = await parent.authedFetch<
      Array<{ grant_id: string; child_id: string; revoked_at: string | null }>
    >("/api/auth/grants");
    const active = grants.find(
      (g) => g.child_id === childId && g.revoked_at === null,
    );
    expect(active, "should find an active grant").toBeTruthy();
    await expect(
      page.locator(`[data-testid="parent-revoke-grant-${active!.grant_id}"]`),
    ).toBeVisible({ timeout: 10_000 });

    await dashboard.revokeGrant(active!.grant_id);

    // Wait for the dashboard list to redraw — the revoked grant's revoke
    // button should disappear since the row only renders for "Active" rows.
    await expect(
      page.locator(`[data-testid="parent-revoke-grant-${active!.grant_id}"]`),
    ).toHaveCount(0, { timeout: 10_000 });

    // BE round-trip: the grant should be revoked.
    const grantsAfter = await parent.authedFetch<
      Array<{ grant_id: string; revoked_at: string | null }>
    >("/api/auth/grants");
    const afterRow = grantsAfter.find(
      (g) => g.grant_id === active!.grant_id,
    );
    expect(afterRow!.revoked_at).not.toBeNull();
  });

  // Footgun 2 (closed) — page reload MUST keep the vault unlocked, no
  // passphrase prompt. Drives the durable MK cache in
  // ``frontend/src/lib/parentVault.ts`` end-to-end against the real
  // dashboard. Also verifies the explicit "Lock vault" CTA flips the
  // pill back to "Locked" and clears the persisted MK.
  test("vault stays unlocked after Cmd-R reload; Lock vault locks again", async ({
    page,
    parent,
  }) => {
    await parent.loginToPage(page);

    // Sanity: after the login flow the pill says "Unlocked".
    await expect(page.getByLabel("Dashboard unlocked")).toBeVisible({
      timeout: 5_000,
    });
    // And the MK is in sessionStorage under the documented key.
    const beforeReload = await page.evaluate(() =>
      sessionStorage.getItem("klc.parent.mk.v1"),
    );
    expect(beforeReload, "MK should be cached after unlock").toBeTruthy();

    // Force a hard reload — the React tree unmounts and remounts; the
    // pre-fix bug surfaced here as the passphrase modal reappearing.
    await page.reload();

    // No passphrase prompt should appear; the dashboard renders
    // unlocked because cryptoService.restoreMKFromSession() repopulates
    // the in-module MK from sessionStorage on mount.
    await expect(page).toHaveURL(/\/parent\/dashboard/);
    await expect(page.locator('[data-testid="login-passphrase"]')).toHaveCount(
      0,
    );
    await expect(page.getByLabel("Dashboard unlocked")).toBeVisible({
      timeout: 10_000,
    });

    // Now lock the vault explicitly. The pill flips to "Locked" and the
    // sessionStorage entry disappears so a subsequent reload would
    // require re-unlocking.
    await page.locator('[data-testid="parent-lock-vault"]').click();
    await expect(page.getByLabel("Dashboard locked")).toBeVisible({
      timeout: 5_000,
    });
    const afterLock = await page.evaluate(() =>
      sessionStorage.getItem("klc.parent.mk.v1"),
    );
    expect(afterLock, "MK should be cleared after Lock vault").toBeNull();
  });
});
