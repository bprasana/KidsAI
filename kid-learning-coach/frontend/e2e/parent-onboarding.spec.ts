/**
 * Phase 9.3 — parent onboarding journey.
 *
 * Drives the very first parent experience: visit ``/`` → click "Get
 * started" → complete the signup wizard with the capture-OTP path →
 * land on the dashboard. Then sign out and log back in via ``/parent/login``
 * to prove the round-trip works.
 *
 * Uses the bare ``@playwright/test`` test (NOT the worker-cached parent
 * fixture) because this spec is the one that has to drive the signup
 * wizard end-to-end on its own freshly-minted email.
 */
import { expect, test } from "@playwright/test";

import { uniqueTestEmail } from "./fixtures/backend";
import { LandingPage } from "./pages/LandingPage";
import { ParentSignupPage } from "./pages/ParentSignupPage";
import { ParentLoginPage } from "./pages/ParentLoginPage";
import { ParentDashboardPage } from "./pages/ParentDashboardPage";

const PASSPHRASE = "onboarding correct horse battery staple";

test.describe("Parent onboarding", () => {
  test("Get started → signup → dashboard, then sign out + log back in", async ({
    page,
  }) => {
    const email = uniqueTestEmail("parent-onboarding");

    // -- Landing → signup wizard ----------------------------------------
    const landing = new LandingPage(page);
    await landing.goto();
    await landing.clickGetStarted();
    await expect(page).toHaveURL(/\/parent\/signup/);

    // -- Signup wizard ---------------------------------------------------
    const signup = new ParentSignupPage(page);
    await signup.fillCredentials({ email, passphrase: PASSPHRASE });
    await signup.submitCredentials();
    await signup.advanceToVerify();
    await signup.submitVerify({ email, passphrase: PASSPHRASE });

    // -- Dashboard reached ----------------------------------------------
    await expect(page).toHaveURL(/\/parent\/dashboard/);
    await expect(
      page.locator('[data-testid="parent-create-child"]'),
    ).toBeVisible({ timeout: 10_000 });

    // -- Sign out --------------------------------------------------------
    const dashboard = new ParentDashboardPage(page);
    await dashboard.signOut();
    await expect(page).toHaveURL(/\/parent\/login/);

    // -- Log back in -----------------------------------------------------
    const login = new ParentLoginPage(page);
    await login.completeLogin({ email, passphrase: PASSPHRASE });
    await expect(page).toHaveURL(/\/parent\/dashboard/);
    await expect(
      page.locator('[data-testid="parent-create-child"]'),
    ).toBeVisible();
  });
});
