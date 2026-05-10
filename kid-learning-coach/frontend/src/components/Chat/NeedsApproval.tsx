import styles from "./chat.module.css";

export interface NeedsApprovalProps {
  message?: string;
  /**
   * Kept for compatibility / tests. The hook ``useChildSession`` is now the
   * source of truth for re-polling the idempotent ``/api/auth/child-session``
   * endpoint, so this component is purely presentational.
   */
  linkNonce?: string;
  pollIntervalMs?: number;
}

export default function NeedsApproval({ message }: NeedsApprovalProps) {
  return (
    <main
      className={styles.statusScreen}
      role="status"
      aria-live="polite"
      data-testid="needs-approval"
    >
      <span className={styles.statusIcon} aria-hidden="true">
        🔒
      </span>
      <h1 className={styles.statusHeading}>Just a sec!</h1>
      <p className={styles.statusText}>
        {message ?? "Ask your parent to approve this device, then this page will open."}
      </p>
      <p className={styles.statusText}>Checking automatically…</p>
    </main>
  );
}
