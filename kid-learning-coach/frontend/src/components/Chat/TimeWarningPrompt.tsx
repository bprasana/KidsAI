import { useEffect, useState } from "react";
import type {
  ExtendSessionMinutes,
  UseExtendSessionResult,
} from "../../hooks/useExtendSession";
import type { TimeWarningState } from "../../types/chat";
import styles from "./chat.module.css";

export interface TimeWarningPromptProps {
  warning: TimeWarningState | null;
  extender: UseExtendSessionResult;
  onDismiss: () => void;
  /** Called when the kid taps the "All done" CTA. Should close the WS. */
  onStop: () => void;
  /** Called after a successful extension to surface the toast + clear UI. */
  onExtended?: (minutesAdded: number) => void;
  /**
   * Default extension increment offered to the kid. Phase 9.2 brief: "in
   * the increments of 15 mins". 30/45 are kept available behind the scenes
   * for future tweaks but the first-tap CTA always offers 15.
   */
  defaultMinutes?: ExtendSessionMinutes;
}

/**
 * Phase 9.2 — friendly modal that fires on the WS ``time_warning`` frame.
 *
 * Two CTAs:
 *
 *   1. "Add 15 more minutes ✨" → POST extend-session(15). On 200, dismiss
 *      and emit a toast. On 400 (cap reached), the modal stays open with
 *      a friendly "we've used all our extra time" banner and only the Stop
 *      CTA remains. On 410 (expired/ended), the modal closes and the chat
 *      transitions to the session-end UI via the parent's ``onStop``.
 *   2. "All done — see you next time! 👋" → closes the WS gracefully and
 *      transitions to the session-end UI.
 *
 * Touch-friendly (≥44px buttons), kid-friendly copy + emoji.
 */
export default function TimeWarningPrompt({
  warning,
  extender,
  onDismiss,
  onStop,
  onExtended,
  defaultMinutes = 15,
}: TimeWarningPromptProps) {
  const [capReached, setCapReached] = useState(false);
  const [expired, setExpired] = useState(false);

  // If the warning vanishes (e.g. session_extended frame cleared it), reset
  // the local error states so a future warning starts fresh.
  useEffect(() => {
    if (warning === null) {
      setCapReached(false);
      setExpired(false);
    }
  }, [warning]);

  // Watch the hook's error state so we project the BE status onto the
  // ``capReached`` / ``expired`` UI flags. Reading ``extender.error``
  // synchronously from the click handler captures a STALE value (the
  // setState in ``useExtendSession`` only lands on the next render); a
  // ``useEffect`` keyed on the latest ``extender.error`` is the React-
  // idiomatic way to react to it.
  useEffect(() => {
    const err = extender.error;
    if (!err) return;
    if (err.status === 410 || err.expired) {
      setExpired(true);
      onStop();
      return;
    }
    if (err.status === 400 || err.capReached) {
      setCapReached(true);
    }
  }, [extender.error, onStop]);

  if (!warning) return null;

  const handleExtend = async () => {
    const result = await extender.requestExtension(defaultMinutes);
    if (result) {
      onExtended?.(result.minutes_added);
      onDismiss();
      return;
    }
    // Failure path — the ``useEffect`` above projects the BE status
    // onto ``capReached`` / ``expired`` once the hook commits its error
    // state. We deliberately do NOT read ``extender.error`` here: the
    // closure captured at render time is stale.
  };

  const handleStop = () => {
    onStop();
    onDismiss();
  };

  const canExtend = warning.canExtend && !capReached && !expired;
  const minutesLeft = Math.max(1, Math.round(warning.minutesRemaining));

  return (
    <div
      className={styles.modalBackdrop}
      role="dialog"
      aria-modal="true"
      aria-labelledby="kid-time-warning-heading"
      data-testid="kid-time-warning-prompt"
    >
      <div className={styles.modalCard}>
        <div className={styles.modalIcon} aria-hidden="true">⏰</div>
        <h2 className={styles.modalHeading} id="kid-time-warning-heading">
          About {minutesLeft} {minutesLeft === 1 ? "minute" : "minutes"} left!
        </h2>
        <p className={styles.modalBody}>
          Want to keep going for a bit longer, or wrap up for today?
        </p>
        {capReached && (
          <div className={styles.modalCapBanner} role="status">
            We've used all our extra time today. Time to wrap up!
          </div>
        )}
        {expired && (
          <div className={styles.modalCapBanner} role="status">
            Time's up — see you next time!
          </div>
        )}
        {extender.error && !capReached && !expired && (
          <div className={styles.modalCapBanner} role="alert">
            Hmm, that didn't work. Try once more?
          </div>
        )}
        <div className={styles.modalActions}>
          {canExtend && (
            <button
              type="button"
              className={styles.modalPrimary}
              onClick={() => void handleExtend()}
              disabled={extender.pending}
              data-testid="kid-time-warning-extend"
            >
              {extender.pending ? "Adding…" : "Add 15 more minutes ✨"}
            </button>
          )}
          <button
            type="button"
            className={styles.modalSecondary}
            onClick={handleStop}
            data-testid="kid-time-warning-stop"
          >
            All done — see you next time! 👋
          </button>
        </div>
      </div>
    </div>
  );
}
