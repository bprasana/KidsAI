/**
 * Page object: marketing landing page (``/``).
 */
import type { Page } from "@playwright/test";

export class LandingPage {
  constructor(public readonly page: Page) {}

  async goto(): Promise<void> {
    await this.page.goto("/");
  }

  /** Click the primary "Get started" CTA → routes to /parent/signup. */
  async clickGetStarted(): Promise<void> {
    await this.page.click('[data-testid="get-started"]');
  }

  /** Click the "Parent login" link → routes to /parent/login. */
  async clickParentLogin(): Promise<void> {
    await this.page.click('[data-testid="landing-parent-login"]');
  }
}
