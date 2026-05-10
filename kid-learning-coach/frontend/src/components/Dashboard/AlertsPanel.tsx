import { useCallback, useState } from "react";
import styles from "./dashboard.module.css";
import { useAlerts } from "../../hooks/useAlerts";
import type { PendingDeviceAlert } from "../../types/dashboard";

export interface AlertsPanelProps {
  jwt: string | null;
  /**
   * The parent's email — required by `/api/auth/verify-otp`. The parent
   * may not have entered their email since signup if they're using a
   * still-valid sessionStorage JWT, so the panel asks for it inline if
   * unknown.
   */
  parentEmail?: string | null;
  pollIntervalMs?: number;
  onApproved?: (alert: PendingDeviceAlert) => void;
  onToast?: (msg: string) => void;
}

export default function AlertsPanel({
  jwt,
  parentEmail,
  pollIntervalMs = 10_000,
  onApproved,
  onToast,
}: AlertsPanelProps) {
  const {
    alerts,
    error,
    endpointMissing,
    lastUpdatedAt,
    approveAlert,
    refresh,
  } = useAlerts(jwt, pollIntervalMs);

  return (
    <section
      className={styles.card}
      aria-labelledby="parent-alerts-title"
      data-testid="parent-alerts-list"
    >
      <header className={styles.cardHeader}>
        <h2 id="parent-alerts-title" className={styles.cardTitle}>
          Pending approvals
        </h2>
        <button
          type="button"
          className={styles.secondaryButton}
          onClick={() => void refresh()}
          aria-label="Refresh alerts"
        >
          Refresh
        </button>
      </header>

      <PollFooter lastUpdatedAt={lastUpdatedAt} error={error} />

      {endpointMissing && (
        <div role="status" className={styles.noticeBanner}>
          Pending-device approvals will appear here once the
          <code> /api/dashboard/alerts</code> endpoint ships. (Backend gap
          flagged from Phase 9.2.) For now, approve a new device by
          entering the OTP from your inbox below.
        </div>
      )}

      {!endpointMissing && alerts.length === 0 && (
        <p className={styles.muted}>No pending approvals. All clear.</p>
      )}

      <ul className={styles.alertList} aria-label="Pending device approvals">
        {alerts.map((a) => (
          <AlertRow
            key={a.device_id_hash}
            alert={a}
            parentEmailHint={parentEmail ?? a.parent_email_hint ?? ""}
            onApprove={async (email, code) => {
              const result = await approveAlert({ email, code });
              if (result.ok) {
                onApproved?.(a);
                onToast?.("Device approved.");
              }
              return result;
            }}
          />
        ))}
      </ul>

      {/* Always render the manual form. When alerts are present the
          inline approve button is the primary path; the manual form is
          the email-fallback path for parents who can't see the alert
          yet (poll lag / alerts panel collapsed / etc.). */}
      <ManualOtpForm
        parentEmail={parentEmail ?? null}
        startOpen={endpointMissing}
        approveAlert={async (email, code) => {
          const r = await approveAlert({ email, code });
          if (r.ok) onToast?.("Device approved.");
          return r;
        }}
      />
    </section>
  );
}

interface AlertRowProps {
  alert: PendingDeviceAlert;
  parentEmailHint: string;
  onApprove: (
    email: string,
    code: string,
  ) => Promise<{ ok: true } | { ok: false; message: string }>;
}

function AlertRow({ alert, parentEmailHint, onApprove }: AlertRowProps) {
  const [code, setCode] = useState("");
  // ``parentEmailHint`` is the BE's MASKED version of the parent's email
  // (e.g. ``ram***@gmail.com``) intended for display only — verify-otp will
  // reject it as a non-match. Don't seed ``email`` with the masked value;
  // surface the input field unconditionally so the parent (or an E2E test)
  // can type the real address. The hint is still rendered as a placeholder
  // so a parent who sees it knows which inbox to copy from.
  const hintLooksMasked =
    parentEmailHint != null && parentEmailHint.includes("***");
  const [email, setEmail] = useState(
    hintLooksMasked ? "" : parentEmailHint,
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState(false);

  const handleSubmit = useCallback(
    async (e: React.FormEvent<HTMLFormElement>) => {
      e.preventDefault();
      setError(null);
      const cleaned = code.replace(/\D/g, "");
      if (cleaned.length !== 6) {
        setError("Enter the 6-digit code from your email.");
        return;
      }
      if (!email) {
        setError("Enter your account email.");
        return;
      }
      setBusy(true);
      const result = await onApprove(email, cleaned);
      setBusy(false);
      if (!result.ok) {
        setError(result.message);
        return;
      }
      setSuccess(true);
      setCode("");
    },
    [code, email, onApprove],
  );

  const childLabel = alert.child_nickname_hint ?? "your child";
  return (
    <li
      className={styles.alertRow}
      data-testid={`parent-alert-${alert.device_id_hash}`}
    >
      <div className={styles.alertBody}>
        <span className={`${styles.statusPill} ${styles.statusWatch}`}>
          New device
        </span>
        <p className={styles.alertText}>
          A new device is asking to log in for <strong>{childLabel}</strong>.
          Approve it below by entering the code from your email.
        </p>
        <time className={styles.muted} dateTime={alert.otp_sent_at}>
          Code sent {formatTimestamp(alert.otp_sent_at)}
        </time>
        {success ? (
          <p className={styles.muted}>
            Approved. The kid can refresh their tab now.
          </p>
        ) : (
          <form
            className={styles.settingsForm}
            onSubmit={handleSubmit}
            noValidate
          >
            {(hintLooksMasked || !parentEmailHint) && (
              <label className={styles.field}>
                <span>Account email</span>
                <input
                  type="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder={parentEmailHint ?? undefined}
                  autoComplete="email"
                  required
                  data-testid={`parent-alert-email-input-${alert.device_id_hash}`}
                />
              </label>
            )}
            <label className={styles.field}>
              <span>OTP from email</span>
              <input
                type="text"
                inputMode="numeric"
                autoComplete="one-time-code"
                value={code}
                maxLength={8}
                onChange={(e) => setCode(e.target.value)}
                data-testid={`parent-alert-otp-input-${alert.device_id_hash}`}
              />
            </label>
            {error && (
              <div role="alert" className={styles.errorBanner}>
                {error}
              </div>
            )}
            <button
              type="submit"
              disabled={busy}
              className={styles.primaryButton}
              data-testid={`parent-alert-approve-${alert.device_id_hash}`}
            >
              {busy ? "Approving…" : "Approve"}
            </button>
          </form>
        )}
      </div>
    </li>
  );
}

interface ManualOtpFormProps {
  parentEmail: string | null;
  startOpen?: boolean;
  approveAlert: (
    email: string,
    code: string,
  ) => Promise<{ ok: true } | { ok: false; message: string }>;
}

function ManualOtpForm({
  parentEmail,
  startOpen = false,
  approveAlert,
}: ManualOtpFormProps) {
  const [email, setEmail] = useState(parentEmail ?? "");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState(false);

  const handleSubmit = useCallback(
    async (e: React.FormEvent<HTMLFormElement>) => {
      e.preventDefault();
      setError(null);
      const cleaned = code.replace(/\D/g, "");
      if (cleaned.length !== 6) {
        setError("Enter the 6-digit code from your email.");
        return;
      }
      if (!email) {
        setError("Enter your account email.");
        return;
      }
      setBusy(true);
      const result = await approveAlert(email, cleaned);
      setBusy(false);
      if (!result.ok) {
        setError(result.message);
        return;
      }
      setSuccess(true);
      setCode("");
    },
    [code, email, approveAlert],
  );

  if (success) {
    return (
      <p className={styles.muted}>Approved. The kid can refresh their tab.</p>
    );
  }

  return (
    <details open={startOpen}>
      <summary className={styles.muted} style={{ cursor: "pointer" }}>
        Got an OTP for a new device by email? Approve manually.
      </summary>
      <form
        className={styles.settingsForm}
        onSubmit={handleSubmit}
        noValidate
        data-testid="parent-alerts-manual-form"
      >
        <label className={styles.field}>
          <span>Account email</span>
          <input
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            autoComplete="email"
            required
            data-testid="parent-alerts-manual-email"
          />
        </label>
        <label className={styles.field}>
          <span>OTP from email</span>
          <input
            type="text"
            inputMode="numeric"
            autoComplete="one-time-code"
            value={code}
            maxLength={8}
            onChange={(e) => setCode(e.target.value)}
            data-testid="parent-alerts-manual-otp"
          />
        </label>
        {error && (
          <div role="alert" className={styles.errorBanner}>
            {error}
          </div>
        )}
        <button
          type="submit"
          disabled={busy}
          className={styles.primaryButton}
          data-testid="parent-alerts-manual-submit"
        >
          {busy ? "Approving…" : "Approve device"}
        </button>
      </form>
    </details>
  );
}

interface PollFooterProps {
  lastUpdatedAt: number | null;
  error: string | null;
}

function PollFooter({ lastUpdatedAt, error }: PollFooterProps) {
  const message =
    error != null
      ? `Couldn't refresh: ${error}`
      : lastUpdatedAt != null
      ? `Last updated ${formatRelative(lastUpdatedAt)}`
      : "Loading…";
  return (
    <p className={styles.muted} aria-live="polite">
      {message}
    </p>
  );
}

function formatRelative(ts: number): string {
  const ms = Date.now() - ts;
  if (ms < 0) return "just now";
  const sec = Math.floor(ms / 1000);
  if (sec < 5) return "just now";
  if (sec < 60) return `${sec}s ago`;
  const m = Math.floor(sec / 60);
  if (m < 60) return `${m}m ago`;
  const h = Math.floor(m / 60);
  return `${h}h ago`;
}

function formatTimestamp(iso: string): string {
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString();
  } catch {
    return iso;
  }
}
