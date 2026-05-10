import { useState } from "react";
import styles from "./dashboard.module.css";

export interface KillSwitchProps {
  /** When non-null, identifies the active child session that can be ended. */
  childSessionId: string | null;
  /** Async kill handler. If it throws, the error is shown inline. */
  onKill: (childSessionId: string) => Promise<void>;
  /** Display label override; defaults to "End child session now". */
  label?: string;
  /** Disable when there's no live session to end. */
  disabled?: boolean;
}

export default function KillSwitch({
  childSessionId,
  onKill,
  label,
  disabled,
}: KillSwitchProps) {
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const isDisabled = disabled || !childSessionId;

  const handleConfirm = async () => {
    if (!childSessionId) return;
    setBusy(true);
    setError(null);
    try {
      await onKill(childSessionId);
      setConfirming(false);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "We couldn't end the session. Try again.",
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className={styles.killSwitch}>
      {!confirming ? (
        <button
          type="button"
          className={styles.killButton}
          onClick={() => setConfirming(true)}
          disabled={isDisabled}
          aria-label={label ?? "End child session now"}
          data-testid="kill-switch-trigger"
        >
          {label ?? "End child session now"}
        </button>
      ) : (
        <div role="alertdialog" aria-modal="true" className={styles.confirmCard}>
          <p className={styles.confirmText}>
            Are you sure you want to end this session? Your child will see a
            wrap-up message and the chat will close.
          </p>
          {error && (
            <div role="alert" className={styles.errorBanner}>
              {error}
            </div>
          )}
          <div className={styles.confirmActions}>
            <button
              type="button"
              className={styles.secondaryButton}
              onClick={() => {
                setConfirming(false);
                setError(null);
              }}
              disabled={busy}
            >
              Cancel
            </button>
            <button
              type="button"
              className={styles.killButton}
              onClick={handleConfirm}
              disabled={busy}
              data-testid="kill-switch-confirm"
              autoFocus
            >
              {busy ? "Ending…" : "Yes, end session"}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
