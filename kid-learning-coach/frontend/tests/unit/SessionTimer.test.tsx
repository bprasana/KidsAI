import { act, render, screen } from "@testing-library/react";
import { StrictMode } from "react";
import SessionTimer, {
  COARSE_REFRESH_MS,
  QUIET_THRESHOLD_MS,
} from "../../src/components/Chat/SessionTimer";

/**
 * Phase 9.2 contract for {@link SessionTimer}:
 *
 *   - NO per-second tick. The previous setInterval(1000) is removed.
 *   - Hidden by default (renders a hidden marker only) when more than
 *     {@link QUIET_THRESHOLD_MS} remains.
 *   - Coarse refresh every {@link COARSE_REFRESH_MS} (60s) — never per
 *     second.
 *   - The 5-minute warning lives in {@link TimeWarningPrompt} (server-pushed
 *     via WS), NOT in this component.
 */
describe("SessionTimer (Phase 9.2 — quiet)", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-01-01T12:00:00Z"));
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  function renderInStrictMode(endsAt: number) {
    return render(
      <StrictMode>
        <SessionTimer endsAt={endsAt} />
      </StrictMode>,
    );
  }

  it("is invisible when far from session end (>10 min remaining)", () => {
    const endsAt = Date.now() + 25 * 60 * 1000;
    renderInStrictMode(endsAt);
    const timer = screen.getByTestId("session-timer");
    expect(timer).toHaveAttribute("data-state", "quiet");
    expect(timer).toHaveAttribute("aria-hidden", "true");
    expect(timer.textContent ?? "").toBe("");
  });

  it("does NOT update once per second when near the end", () => {
    const endsAt = Date.now() + 8 * 60 * 1000;
    renderInStrictMode(endsAt);
    const timer = screen.getByTestId("session-timer");
    expect(timer).toHaveAttribute("data-state", "hint");
    expect(timer).toHaveTextContent(/about 8 min left/);
    // Advance just over a second — content must not change because we
    // refresh on a coarse 60s cadence, not a 1s tick.
    act(() => {
      vi.advanceTimersByTime(1500);
    });
    expect(timer).toHaveTextContent(/about 8 min left/);
  });

  it("refreshes on the 60s coarse cadence", () => {
    const endsAt = Date.now() + 8 * 60 * 1000;
    renderInStrictMode(endsAt);
    const timer = screen.getByTestId("session-timer");
    expect(timer).toHaveTextContent(/about 8 min left/);
    act(() => {
      vi.advanceTimersByTime(COARSE_REFRESH_MS + 100);
    });
    expect(timer).toHaveTextContent(/about 7 min left/);
  });

  it("shows hint state once we cross under the 10-min threshold", () => {
    const endsAt = Date.now() + QUIET_THRESHOLD_MS - 1000;
    renderInStrictMode(endsAt);
    const timer = screen.getByTestId("session-timer");
    expect(timer).toHaveAttribute("data-state", "hint");
    expect(timer).toHaveAttribute("data-minutes-remaining", "10");
  });

  it("renders ended state after time runs out", () => {
    const endsAt = Date.now() + 30_000;
    renderInStrictMode(endsAt);
    act(() => {
      vi.advanceTimersByTime(60_000);
    });
    const timer = screen.getByTestId("session-timer");
    expect(timer).toHaveAttribute("data-state", "ended");
    expect(timer).toHaveTextContent(/Time's up/i);
  });

  it("never shows MM:SS or seconds-resolution text", () => {
    const endsAt = Date.now() + 9 * 60 * 1000;
    renderInStrictMode(endsAt);
    const timer = screen.getByTestId("session-timer");
    expect(timer.textContent ?? "").not.toMatch(/\d\d:\d\d/);
  });

  it("does not throw under React 18 Strict Mode double-mount", () => {
    const endsAt = Date.now() + 9 * 60 * 1000;
    expect(() => renderInStrictMode(endsAt)).not.toThrow();
  });
});
