/**
 * Page object: parent signup wizard at ``/parent/signup``.
 *
 * Wraps the three steps of the signup wizard (credentials → code-sent →
 * verify). All inputs are addressed by ``data-testid`` so a CSS / copy
 * change in the underlying component cannot break the suite as long as
 * the testids stay stable.
 */
import { expect, type Page } from "@playwright/test";
import { latestOtpFor } from "../fixtures/backend";

export class ParentSignupPage {
  constructor(public readonly page: Page) {}

  async goto(): Promise<void> {
    await this.page.goto("/parent/signup");
  }

  async fillCredentials(args: {
    email: string;
    passphrase: string;
    acknowledge?: boolean;
  }): Promise<void> {
    const { email, passphrase, acknowledge = true } = args;
    await this.page.fill('[data-testid="signup-email"]', email);
    await this.page.fill('[data-testid="passphrase"]', passphrase);
    await this.page.fill('[data-testid="passphrase-confirm"]', passphrase);
    if (acknowledge) {
      await this.page.check('[data-testid="ack-checkbox"]');
    }
  }

  async submitCredentials(): Promise<void> {
    await this.page.click('[data-testid="signup-submit"]');
  }

  /** Click "I have the code" to advance from code-sent → verify step. */
  async advanceToVerify(): Promise<void> {
    await this.page.getByRole("button", { name: /i have the code/i }).click();
    await expect(
      this.page.locator('[data-testid="signup-verify-form"]'),
    ).toBeVisible();
  }

  async submitVerify(args: {
    email: string;
    passphrase: string;
  }): Promise<void> {
    const code = await latestOtpFor(this.page, args.email, {
      purpose: "login",
      timeoutMs: 10_000,
    });
    await this.page.fill('[data-testid="otp-input"]', code);
    await this.page.fill(
      '[data-testid="signup-verify-passphrase"]',
      args.passphrase,
    );
    await this.page.click('[data-testid="otp-submit"]');
    await this.page.waitForURL(/\/parent\/dashboard/, { timeout: 30_000 });
  }

  /** Drive the full signup wizard end-to-end. */
  async completeSignup(args: {
    email: string;
    passphrase: string;
  }): Promise<void> {
    await this.goto();
    await this.fillCredentials(args);
    await this.submitCredentials();
    await this.advanceToVerify();
    await this.submitVerify(args);
  }
}
