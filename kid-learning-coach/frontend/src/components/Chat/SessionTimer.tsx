import { useEffect, useState } from "react";
import styles from "./chat.module.css";

export interface SessionTimerProps {
  endsAt: number;
}

/**
 * Phase 9.2 — calm session timer.
 *
 * The user's brief was clear: "I dont want the per second timer on kids
 * chat. Only when we have 5 mins remaining we should prompt the kid to
 * either stop the session or request for extra time in the increments of
 * 15 mins."
 *
 * So this component:
 *
 *   - Has NO per-second tick. The previous ``setInterval(1000)`` is gone.
 *   - Stays invisible (renders ``null`` plus a hidden marker for tests)
 *     by default — i.e. when more than ``QUIET_THRESHOLD_MS`` remains.
 *   - Below the threshold, shows a tiny non-pulsing "about N min left"
 *     hourglass refreshed once per ``COARSE_REFRESH_MS`` (60s). No live
 *     ticking, no animation, no anxiety.
 *   - The actual 5-minute warning lives in {@link TimeWarningPrompt} and
 *     is server-pushed via the WS ``time_warning`` frame, NOT triggered
 *     by this component.
 */
export const QUIET_THRESHOLD_MS = 10 * 60 * 1000;
export const COARSE_REFRESH_MS = 60 * 1000;

function minutesLeft(endsAt: number, now: number): number {
  const ms = Math.max(0, endsAt - now);
  return Math.max(0, Math.round(ms / 60_000));
}

export default function SessionTimer({ endsAt }: SessionTimerProps) {
  const [now, setNow] = useState<number>(() => Date.now());

  useEffect(() => {
    setNow(Date.now());
    // 60s coarse refresh — never per second. We keep the interval running
    // even while the timer is in its quiet (invisible) state because the
    // single tick to flip from "hidden" to "about 10 min left" still has to
    // happen at some point, and the cost of one setInterval is trivial.
    const id = setInterval(() => {
      setNow(Date.now());
    }, COARSE_REFRESH_MS);
    return () => clearInterval(id);
  }, [endsAt]);

  const remainingMs = Math.max(0, endsAt - now);
  const visible = remainingMs <= QUIET_THRESHOLD_MS;
  const ended = remainingMs <= 0;

  if (!visible) {
    // Render a hidden marker so tests can assert "no live timer is shown"
    // without the test having to know the exact threshold value. The
    // marker has zero visual weight — display:none + aria-hidden.
    return (
      <span
        data-testid="session-timer"
        data-state="quiet"
        aria-hidden="true"
        style={{ display: "none" }}
      />
    );
  }

  if (ended) {
    return (
      <span
        className={styles.timerQuiet}
        data-testid="session-timer"
        data-state="ended"
        role="status"
        aria-live="polite"
      >
        <span aria-hidden="true">⏳</span>
        <span>Time's up — see you next time!</span>
      </span>
    );
  }

  const minutes = minutesLeft(endsAt, now);
  const label = minutes === 1 ? "about 1 min left" : `about ${minutes} min left`;
  return (
    <span
      className={styles.timerQuiet}
      data-testid="session-timer"
      data-state="hint"
      data-minutes-remaining={minutes}
      role="status"
      aria-live="polite"
    >
      <span aria-hidden="true">⏳</span>
      <span>{label}</span>
    </span>
  );
}
