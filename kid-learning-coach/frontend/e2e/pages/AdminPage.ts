/**
 * Page object: admin operator dashboard at ``/admin``.
 */
import { expect, type Page } from "@playwright/test";

export type WindowDays = 7 | 30;

export class AdminPage {
  constructor(public readonly page: Page) {}

  async goto(): Promise<void> {
    await this.page.goto("/admin");
  }

  // -- Window toggle ------------------------------------------------------

  async setWindow(days: WindowDays): Promise<void> {
    await this.page.click(`[data-testid="admin-window-${days}d"]`);
    // Wait for the refresh timestamp to update.
    await expect(
      this.page.locator('[data-testid="admin-last-refreshed"]'),
    ).not.toHaveText("Loading…", { timeout: 15_000 });
  }

  async clickRefresh(): Promise<void> {
    await this.page.click('[data-testid="admin-refresh"]');
  }

  // -- Metric cards -------------------------------------------------------

  cardLocator(testId: string) {
    return this.page.locator(`[data-testid="${testId}"]`);
  }

  async expectMetricCardsRendered(): Promise<void> {
    const cardIds = [
      "admin-card-dau",
      "admin-card-sessions",
      "admin-card-cost",
      "admin-card-tokens",
      "admin-card-otp",
      "admin-card-errors",
      "admin-card-sentiment",
    ];
    for (const id of cardIds) {
      await expect(this.cardLocator(id)).toBeVisible({ timeout: 15_000 });
    }
  }

  // -- Events table -------------------------------------------------------

  eventsTable() {
    return this.page.locator('[data-testid="admin-events-table"]');
  }

  eventRows() {
    return this.page.locator('[data-testid="admin-events-row"]');
  }

  async filterEventsByType(value: string): Promise<void> {
    await this.page.selectOption('[data-testid="admin-events-filter"]', value);
  }

  async clickLoadMore(): Promise<void> {
    await this.page.click('[data-testid="admin-events-load-more"]');
  }
}
