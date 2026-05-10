/**
 * Page object: parent login wizard at ``/parent/login``.
 */
import { type Page } from "@playwright/test";
import { latestOtpFor } from "../fixtures/backend";

export class ParentLoginPage {
  constructor(public readonly page: Page) {}

  async goto(): Promise<void> {
    await this.page.goto("/parent/login");
  }

  /** Drive the full email → OTP → passphrase flow. */
  async completeLogin(args: {
    email: string;
    passphrase: string;
  }): Promise<void> {
    await this.goto();
    await this.page.fill('[data-testid="login-email"]', args.email);
    await this.page.click('[data-testid="login-submit"]');
    await this.page.getByRole("button", { name: /i have the code/i }).click();
    const code = await latestOtpFor(this.page, args.email, {
      purpose: "login",
      timeoutMs: 10_000,
    });
    await this.page.fill('[data-testid="otp-input"]', code);
    await this.page.fill('[data-testid="login-passphrase"]', args.passphrase);
    await this.page.click('[data-testid="otp-submit"]');
    await this.page.waitForURL(/\/parent\/dashboard/, { timeout: 30_000 });
  }
}
