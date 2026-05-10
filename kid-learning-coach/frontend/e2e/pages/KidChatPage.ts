/**
 * Page object: kid chat surface at ``/kid/:linkNonce``.
 *
 * Exposes the four UI surfaces a kid actually interacts with:
 *
 *   - onboarding quiz
 *   - mood picker
 *   - chat input + send
 *   - per-turn reaction row
 *   - end-of-session reflection
 *   - time-warning prompt + extend
 */
import { expect, type Page, type Locator } from "@playwright/test";

export interface OnboardingAnswers {
  nickname?: string;
  grade?: string;
  interest?: string;
  hardSubject?: string;
  ready?: string;
}

const DEFAULT_ANSWERS: Required<OnboardingAnswers> = {
  nickname: "Tester",
  grade: "3",
  interest: "space",
  hardSubject: "math",
  ready: "yes",
};

export class KidChatPage {
  constructor(public readonly page: Page) {}

  async goto(linkUrl: string): Promise<void> {
    // The BE returns an absolute URL like http://localhost:5173/kid/<nonce>;
    // ``page.goto`` accepts both absolute and pathname.
    await this.page.goto(linkUrl);
  }

  // -- Loading states ------------------------------------------------------

  /** Wait for the chat shell, onboarding, OR needs-approval surface. */
  async waitForReady(timeoutMs = 30_000): Promise<void> {
    await this.page.waitForSelector(
      '[data-testid="onboarding-step"], [data-testid="needs-approval"], [data-testid="chat-input"]',
      { timeout: timeoutMs },
    );
  }

  /**
   * Wait for the kid page to leave ``needs-approval`` and reach an
   * interactive state (``onboarding-step`` or ``chat-input``). The kid
   * runtime polls ``/api/auth/child-session`` every 5s, so the post-
   * approval transition can take up to ~6s on top of any backend round-
   * trip. Default 30s is generous.
   */
  async waitForUnlock(timeoutMs = 30_000): Promise<void> {
    await this.page.waitForSelector(
      '[data-testid="onboarding-step"], [data-testid="chat-input"]',
      { timeout: timeoutMs },
    );
  }

  needsApprovalLocator() {
    return this.page.locator('[data-testid="needs-approval"]');
  }

  // -- Onboarding ---------------------------------------------------------

  async completeOnboarding(
    answers: OnboardingAnswers = {},
  ): Promise<Required<OnboardingAnswers>> {
    const merged: Required<OnboardingAnswers> = { ...DEFAULT_ANSWERS, ...answers };
    const ordered = [
      merged.nickname,
      merged.grade,
      merged.interest,
      merged.hardSubject,
      merged.ready,
    ];
    // Returning sessions (same fingerprint, child already onboarded) skip
    // straight to the chat surface — short-circuit so callers don't need
    // to know which branch fired.
    if (
      !(await this.page.locator('[data-testid="onboarding-step"]').count())
    ) {
      return merged;
    }
    for (let step = 0; step < ordered.length; step++) {
      await this.page.waitForSelector('[data-testid="onboarding-step"]', {
        timeout: 15_000,
      });
      const optionLocator = this.page.locator(
        `[data-testid="onboarding-option"][data-onboarding-option=${JSON.stringify(ordered[step])}]`,
      );
      if (await optionLocator.count()) {
        await optionLocator.first().click();
      } else if (
        await this.page.locator('[data-testid="onboarding-option"]').count()
      ) {
        await this.page
          .locator('[data-testid="onboarding-option"]')
          .first()
          .click();
      } else {
        await this.page.fill(
          '[data-testid="onboarding-input"]',
          ordered[step],
        );
        await this.page.click('[data-testid="onboarding-submit"]');
      }
    }
    await expect(
      this.page.locator('[data-testid="onboarding-step"]'),
    ).toHaveCount(0, { timeout: 10_000 });
    return merged;
  }

  // -- Mood picker --------------------------------------------------------

  moodPickerLocator() {
    return this.page.locator('[data-testid="kid-start-mood-picker"]');
  }

  async pickMood(
    mood: "happy" | "tired" | "curious" | "sad" | "frustrated",
  ): Promise<void> {
    await this.page.click(`[data-testid="kid-start-mood-${mood}"]`);
    await expect(this.moodPickerLocator()).toHaveCount(0, { timeout: 5_000 });
  }

  async skipMood(): Promise<void> {
    await this.page.click('[data-testid="kid-start-mood-skip"]');
    await expect(this.moodPickerLocator()).toHaveCount(0, { timeout: 5_000 });
  }

  // -- Chat ---------------------------------------------------------------

  chatInput(): Locator {
    return this.page.locator('[data-testid="chat-input"]');
  }

  assistantBubbles(): Locator {
    return this.page.locator('[data-testid="message-bubble-assistant"]');
  }

  userBubbles(): Locator {
    return this.page.locator('[data-testid="message-bubble-user"]');
  }

  /** Send a single chat message and wait for an assistant bubble to appear. */
  async sendMessage(
    text: string,
    opts: { waitForAssistant?: boolean; timeoutMs?: number } = {},
  ): Promise<void> {
    const waitForAssistant = opts.waitForAssistant ?? true;
    const timeout = opts.timeoutMs ?? 20_000;
    const before = await this.assistantBubbles().count();
    await this.chatInput().fill(text);
    await this.page.click('[data-testid="chat-send"]');
    if (waitForAssistant) {
      await expect
        .poll(async () => await this.assistantBubbles().count(), { timeout })
        .toBeGreaterThan(before);
    }
  }

  // -- Per-turn reactions -------------------------------------------------

  /**
   * Click a reaction emoji on the LATEST completed assistant bubble.
   * The component renders one row per turn id; we discover the freshest
   * one via the row that is currently visible in the DOM.
   */
  async reactToLatestTurn(
    reaction: "thumbs_up" | "confused" | "loved_it",
  ): Promise<void> {
    // The row's data-testid is exactly ``kid-turn-reaction-{turnId}``;
    // each button is ``kid-turn-reaction-{turnId}-{reaction}``. A simple
    // ``[data-testid^="kid-turn-reaction-"]`` matches BOTH, so we'd
    // accidentally pick the last button and end up with a malformed
    // ``kid-turn-reaction-{turnId}-loved_it-{reaction}`` selector.
    // Filter the rows by an exact ``-{turnId}`` shape: the row is the
    // ancestor that hosts a child button — use the row's `id` extracted
    // from the LAST visible button.
    const buttons = this.page.locator(
      '[data-testid^="kid-turn-reaction-"][data-testid*="-thumbs_up"]',
    );
    const lastBtn = buttons.last();
    await expect(lastBtn).toBeVisible({ timeout: 10_000 });
    const lastBtnTid = (await lastBtn.getAttribute("data-testid"))!;
    // ``kid-turn-reaction-{turnId}-thumbs_up`` → strip prefix + suffix.
    const turnId = lastBtnTid
      .replace("kid-turn-reaction-", "")
      .replace(/-thumbs_up$/, "");
    await this.page.click(
      `[data-testid="kid-turn-reaction-${turnId}-${reaction}"]`,
    );
  }

  // -- End reflection -----------------------------------------------------

  endReflectionLocator() {
    return this.page.locator('[data-testid="kid-end-reflection"]');
  }

  async pickEndRating(n: 1 | 2 | 3 | 4 | 5): Promise<void> {
    await this.page.click(`[data-testid="kid-end-reflection-rating-${n}"]`);
  }

  async clickEndReflectionNext(): Promise<void> {
    await this.page.click('[data-testid="kid-end-reflection-next"]');
  }

  async pickEndTag(
    tag: "learning" | "playing" | "together" | "challenge" | "creativity",
  ): Promise<void> {
    await this.page.click(`[data-testid="kid-end-reflection-tag-${tag}"]`);
  }

  async submitEndReflection(): Promise<void> {
    await this.page.click('[data-testid="kid-end-reflection-submit"]');
  }

  async skipEndReflection(): Promise<void> {
    await this.page.click('[data-testid="kid-end-reflection-skip"]');
  }

  // -- Time-warning prompt -------------------------------------------------

  timeWarningPromptLocator() {
    return this.page.locator('[data-testid="kid-time-warning-prompt"]');
  }

  async clickExtend(): Promise<void> {
    await this.page.click('[data-testid="kid-time-warning-extend"]');
  }

  async clickStop(): Promise<void> {
    await this.page.click('[data-testid="kid-time-warning-stop"]');
  }

  // -- Session ended ------------------------------------------------------

  sessionEndedLocator() {
    return this.page.locator('[data-testid="session-ended"]');
  }
}
