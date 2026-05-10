/**
 * Page object: parent dashboard at ``/parent/dashboard``.
 *
 * Centralises every parent CTA the suite uses so individual specs read
 * like a journey description, not a soup of testid strings. The shape of
 * each method is intentionally narrow — one CTA = one method.
 */
import { expect, type Page } from "@playwright/test";

export class ParentDashboardPage {
  constructor(public readonly page: Page) {}

  // -- Navigation -----------------------------------------------------------

  async goto(): Promise<void> {
    await this.page.goto("/parent/dashboard");
  }

  async openChild(childId: string): Promise<void> {
    // SPA-internal navigation. ``page.goto`` would force a full reload,
    // dropping the in-memory crypto unlock state — and the child overview
    // depends on the unwrapped child key for grant issuance + weekly
    // report decryption. The sidebar always renders a ``<Link>`` for each
    // child, so we click the SPA link instead.
    //
    // If we're not already on a /parent/dashboard route, we have to do a
    // hard navigation to bootstrap. ``loginToPage`` puts us there, but
    // ``applyJwtToPage`` users may not be.
    const url = this.page.url();
    const onDashboard = /\/parent\/dashboard(\/|$|\?)/.test(url);
    const sidebarSelector = `[data-testid="child-row"][data-child-id="${childId}"] a`;
    if (onDashboard) {
      const sidebarLink = this.page.locator(sidebarSelector);
      // Sidebar may need a beat to render after login. Wait briefly.
      try {
        await sidebarLink.waitFor({ state: "visible", timeout: 5_000 });
        await sidebarLink.click();
        await expect(this.page).toHaveURL(new RegExp(`child/${childId}`));
        return;
      } catch {
        // Sidebar didn't render in time; fall through to hard navigation.
      }
    }
    // Fall through: hard navigation. The calling spec is responsible for
    // re-running the crypto unlock if it needs the master key.
    await this.page.goto(`/parent/dashboard/child/${childId}`);
    await expect(this.page).toHaveURL(new RegExp(`child/${childId}`));
  }

  async clickHomeLink(): Promise<void> {
    await this.page.click('[data-testid="parent-home-link"]');
  }

  async signOut(): Promise<void> {
    await this.page.click('[data-testid="parent-sign-out"]');
    await this.page.waitForURL(/\/parent\/login/, { timeout: 10_000 });
  }

  // -- Create child --------------------------------------------------------

  async createChild(args: {
    nickname: string;
    sessionMinutes?: number;
  }): Promise<void> {
    await expect(
      this.page.locator('[data-testid="create-child-form"]'),
    ).toBeVisible();
    await this.page.fill('[data-testid="nickname-input"]', args.nickname);
    if (args.sessionMinutes !== undefined) {
      await this.page.selectOption(
        '[data-testid="session-minutes-select"]',
        String(args.sessionMinutes),
      );
    }
    await this.page.click('[data-testid="parent-create-child"]');
  }

  // -- Settings ------------------------------------------------------------

  async setSessionMinutes(childId: string, minutes: number): Promise<void> {
    await this.page.selectOption(
      `[data-testid="parent-settings-${childId}-session-minutes"]`,
      String(minutes),
    );
  }

  async setMaxExtensions(childId: string, value: number): Promise<void> {
    await this.page.fill(
      `[data-testid="parent-settings-${childId}-max-extensions"]`,
      String(value),
    );
  }

  async setAllowExtensionWithoutOtp(
    childId: string,
    enabled: boolean,
  ): Promise<void> {
    const sel = `[data-testid="parent-settings-${childId}-allow-extension-no-otp"]`;
    const checkbox = this.page.locator(sel);
    if (enabled) await checkbox.check();
    else await checkbox.uncheck();
  }

  async setActiveHours(
    childId: string,
    start: number,
    end: number,
  ): Promise<void> {
    await this.page.selectOption(
      `[data-testid="parent-settings-${childId}-active-hours-start"]`,
      String(start),
    );
    await this.page.selectOption(
      `[data-testid="parent-settings-${childId}-active-hours-end"]`,
      String(end),
    );
  }

  async saveSettings(childId: string): Promise<void> {
    await this.page.click(
      `[data-testid="parent-settings-${childId}-save"]`,
    );
  }

  // -- Grants --------------------------------------------------------------

  async openIssueGrantDialog(childId: string): Promise<void> {
    await this.page.click(`[data-testid="parent-issue-grant-${childId}"]`);
    await expect(
      this.page.locator('[data-testid="issue-grant-confirm"]'),
    ).toBeVisible();
  }

  async confirmIssueGrant(): Promise<void> {
    await this.page.click('[data-testid="issue-grant-confirm"]');
  }

  async revokeGrant(grantId: string): Promise<void> {
    await this.page.click(`[data-testid="parent-revoke-grant-${grantId}"]`);
  }

  // -- Sessions / weekly report -------------------------------------------

  async refreshRecentSessions(childId: string): Promise<void> {
    await this.page.click(
      `[data-testid="parent-recent-sessions-refresh-${childId}"]`,
    );
  }

  async refreshWeeklyReport(childId: string): Promise<void> {
    await this.page.click(
      `[data-testid="parent-weekly-report-refresh-${childId}"]`,
    );
  }

  async clickUnlockWeeklyReport(childId: string): Promise<void> {
    await this.page.click(
      `[data-testid="parent-weekly-report-unlock-${childId}"]`,
    );
  }

  // -- Live mirror ---------------------------------------------------------

  liveMirrorLocator(csid: string) {
    return this.page.locator(`[data-testid="parent-live-mirror-${csid}"]`);
  }

  liveTranscriptLines() {
    return this.page.locator('[data-testid="live-transcript-line"]');
  }

  async killSessionFromLiveMirror(csid: string): Promise<void> {
    const wrapper = this.page.locator(
      `[data-testid="parent-live-mirror-kill-${csid}"]`,
    );
    await wrapper.locator('[data-testid="kill-switch-trigger"]').click();
    await this.page.click('[data-testid="kill-switch-confirm"]');
  }

  // -- Alerts panel --------------------------------------------------------

  async approveDeviceAlert(
    deviceIdHash: string,
    otp: string,
    emailToType?: string,
  ): Promise<void> {
    const emailInput = this.page.locator(
      `[data-testid="parent-alert-email-input-${deviceIdHash}"]`,
    );
    if (emailToType && (await emailInput.count())) {
      await emailInput.fill(emailToType);
    }
    const otpInput = this.page.locator(
      `[data-testid="parent-alert-otp-input-${deviceIdHash}"]`,
    );
    await expect(otpInput).toBeVisible();
    await otpInput.fill(otp);
    await this.page.click(
      `[data-testid="parent-alert-approve-${deviceIdHash}"]`,
    );
  }

  async approveDeviceManually(args: {
    email: string;
    otp: string;
  }): Promise<void> {
    await this.page.fill(
      '[data-testid="parent-alerts-manual-email"]',
      args.email,
    );
    await this.page.fill('[data-testid="parent-alerts-manual-otp"]', args.otp);
    await this.page.click('[data-testid="parent-alerts-manual-submit"]');
  }

  // -- Admin link ---------------------------------------------------------

  adminLinkLocator() {
    return this.page.locator('[data-testid="admin-link-from-parent"]');
  }

  async clickAdminLink(): Promise<void> {
    await this.adminLinkLocator().click();
    await this.page.waitForURL(/\/admin/, { timeout: 10_000 });
  }
}
