import { useEffect, useState } from "react";
import styles from "./dashboard.module.css";
import type { AuthedFetch, ChildSummary } from "../../hooks/useAuth";
import { log } from "../../lib/log";

export interface SettingsProps {
  child: ChildSummary;
  authedFetch: AuthedFetch;
  /** Called with the SERVER-confirmed updated child after PATCH + re-read.
   *  This is what pushes the change back into auth.children. */
  onSaved?: (updated: ChildSummary) => void;
  onToast?: (msg: string) => void;
}

const SESSION_OPTIONS = [15, 30, 45, 60] as const;
const HOURS = Array.from({ length: 24 }, (_, i) => i);
// Phase 9.2 BE gap B: backend enforces 0..6 (Pydantic Field(ge=0, le=6)).
const MAX_EXTENSIONS_MIN = 0;
const MAX_EXTENSIONS_MAX = 6;
// Matches the backend default (config.session_policy.MAX_EXTENSIONS_PER_SESSION).
// Used as the placeholder/initial value when the child has the global default
// (max_extensions_per_session === null on the wire).
const GLOBAL_MAX_EXTENSIONS_DEFAULT = 3;

interface ListChildrenResponse {
  id: string;
  nickname_hint: string | null;
  link_url: string;
  session_minutes: number;
  active_hours_start: number;
  active_hours_end: number;
  has_active_grant: boolean;
  grant_expires_at: string | null;
  wrapped_child_key_mk: string;
  wrapped_child_key_mk_nonce: string;
  max_extensions_per_session: number | null;
  allow_kid_extension_without_otp: boolean;
}

export default function Settings({
  child,
  authedFetch,
  onSaved,
  onToast,
}: SettingsProps) {
  const [sessionMinutes, setSessionMinutes] = useState<number>(
    child.session_minutes,
  );
  const [startHour, setStartHour] = useState<number>(child.active_hours_start);
  const [endHour, setEndHour] = useState<number>(child.active_hours_end);
  // Phase 9.2 BE gap B controls — now wired to the PATCH path.
  const [maxExtensions, setMaxExtensions] = useState<number>(
    child.max_extensions_per_session ?? GLOBAL_MAX_EXTENSIONS_DEFAULT,
  );
  const [allowExtensionWithoutOtp, setAllowExtensionWithoutOtp] =
    useState<boolean>(child.allow_kid_extension_without_otp ?? true);
  const [killSwitchOn, setKillSwitchOn] = useState<boolean>(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [endpointMissing, setEndpointMissing] = useState(false);
  const [persistenceWarning, setPersistenceWarning] = useState<string | null>(
    null,
  );

  useEffect(() => {
    setSessionMinutes(child.session_minutes);
    setStartHour(child.active_hours_start);
    setEndHour(child.active_hours_end);
    setMaxExtensions(
      child.max_extensions_per_session ?? GLOBAL_MAX_EXTENSIONS_DEFAULT,
    );
    setAllowExtensionWithoutOtp(child.allow_kid_extension_without_otp ?? true);
  }, [child]);

  const handleSubmit = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    setError(null);
    setPersistenceWarning(null);
    if (endHour <= startHour) {
      setError("Active hours end must be later than start.");
      return;
    }
    if (
      !Number.isInteger(maxExtensions) ||
      maxExtensions < MAX_EXTENSIONS_MIN ||
      maxExtensions > MAX_EXTENSIONS_MAX
    ) {
      setError(
        `Max extensions per session must be between ${MAX_EXTENSIONS_MIN} and ${MAX_EXTENSIONS_MAX}.`,
      );
      return;
    }
    setBusy(true);
    try {
      await authedFetch(`/api/parent/children/${child.id}`, {
        method: "PATCH",
        body: {
          session_minutes: sessionMinutes,
          active_hours_start: startHour,
          active_hours_end: endHour,
          max_extensions_per_session: maxExtensions,
          allow_kid_extension_without_otp: allowExtensionWithoutOtp,
        },
      });

      // Re-read /api/parent/children to verify the change actually
      // persisted (Phase 9.2 audit lesson — many CTAs in the old UI
      // claimed to save but didn't).
      const verified = await authedFetch<ListChildrenResponse[]>(
        "/api/parent/children",
      );
      const reread = Array.isArray(verified)
        ? verified.find((c) => c.id === child.id)
        : undefined;
      if (
        !reread ||
        reread.session_minutes !== sessionMinutes ||
        reread.active_hours_start !== startHour ||
        reread.active_hours_end !== endHour ||
        reread.max_extensions_per_session !== maxExtensions ||
        reread.allow_kid_extension_without_otp !== allowExtensionWithoutOtp
      ) {
        setPersistenceWarning(
          "We saved your changes but the server didn't echo them back. Refresh and try again.",
        );
      }
      const updated: ChildSummary = reread
        ? {
            id: reread.id,
            nickname_hint: reread.nickname_hint,
            link_url: reread.link_url,
            session_minutes: reread.session_minutes,
            active_hours_start: reread.active_hours_start,
            active_hours_end: reread.active_hours_end,
            has_active_grant: reread.has_active_grant,
            grant_expires_at: reread.grant_expires_at,
            wrapped_child_key_mk: reread.wrapped_child_key_mk,
            wrapped_child_key_mk_nonce: reread.wrapped_child_key_mk_nonce,
            max_extensions_per_session: reread.max_extensions_per_session,
            allow_kid_extension_without_otp:
              reread.allow_kid_extension_without_otp,
          }
        : {
            ...child,
            session_minutes: sessionMinutes,
            active_hours_start: startHour,
            active_hours_end: endHour,
            max_extensions_per_session: maxExtensions,
            allow_kid_extension_without_otp: allowExtensionWithoutOtp,
          };
      onSaved?.(updated);
      onToast?.("Settings saved.");
      log.info("settings.save.ok", {
        rereadOk: Boolean(reread),
      });
    } catch (err) {
      log.warn("settings.save.fail", {
        error: err instanceof Error ? err.name : "unknown",
      });
      const msg = err instanceof Error ? err.message : "Couldn't save.";
      if (/404|not found/i.test(msg)) {
        setEndpointMissing(true);
      } else {
        setError(msg);
      }
    } finally {
      setBusy(false);
    }
  };

  const handleKillToggle = async (next: boolean) => {
    setKillSwitchOn(next);
    if (!next) return;
    // Kill switch: end any active session for this child. The DB-backed
    // /api/auth/kill-session endpoint accepts a child_session_id; we do a
    // lookup-then-kill via the sessions API on the live row. As a fallback
    // (no live row) we surface a non-error notice — there's nothing to
    // kill until a session opens.
    try {
      const live = await authedFetch<
        Array<{ child_session_id: string; child_id: string }>
      >("/api/dashboard/live/sessions");
      const target = Array.isArray(live)
        ? live.find((s) => s.child_id === child.id)
        : undefined;
      if (!target) {
        onToast?.("No active session to end.");
        setKillSwitchOn(false);
        return;
      }
      await authedFetch("/api/auth/kill-session", {
        method: "POST",
        body: { child_session_id: target.child_session_id },
      });
      onToast?.("Session ended.");
    } catch (err) {
      log.warn("settings.kill.fail", {
        error: err instanceof Error ? err.name : "unknown",
      });
      setError(
        err instanceof Error ? err.message : "Couldn't end the session.",
      );
      setKillSwitchOn(false);
    }
  };

  return (
    <section className={styles.card} aria-labelledby={`settings-${child.id}`}>
      <h2 id={`settings-${child.id}`} className={styles.cardTitle}>
        Settings
      </h2>

      {endpointMissing && (
        <div role="status" className={styles.noticeBanner}>
          Settings will save once the backend child-update endpoint ships.
          Your changes are kept locally for now.
        </div>
      )}
      {persistenceWarning && (
        <div role="status" className={styles.noticeBanner}>
          {persistenceWarning}
        </div>
      )}

      <form onSubmit={handleSubmit} className={styles.settingsForm} noValidate>
        <label className={styles.field}>
          <span>Session length</span>
          <select
            value={sessionMinutes}
            onChange={(e) => setSessionMinutes(Number(e.target.value))}
            data-testid={`parent-settings-${child.id}-session-minutes`}
          >
            {SESSION_OPTIONS.map((m) => (
              <option key={m} value={m}>
                {m} minutes
              </option>
            ))}
          </select>
        </label>

        <fieldset className={styles.fieldset}>
          <legend>Active hours</legend>
          <div className={styles.fieldRow}>
            <label className={styles.field}>
              <span>Start</span>
              <select
                value={startHour}
                onChange={(e) => setStartHour(Number(e.target.value))}
                aria-label="Active hours start"
                data-testid={`parent-settings-${child.id}-active-hours-start`}
              >
                {HOURS.map((h) => (
                  <option key={h} value={h}>
                    {formatHour(h)}
                  </option>
                ))}
              </select>
            </label>
            <label className={styles.field}>
              <span>End</span>
              <select
                value={endHour}
                onChange={(e) => setEndHour(Number(e.target.value))}
                aria-label="Active hours end"
                data-testid={`parent-settings-${child.id}-active-hours-end`}
              >
                {HOURS.map((h) => (
                  <option key={h} value={h}>
                    {formatHour(h)}
                  </option>
                ))}
              </select>
            </label>
          </div>
        </fieldset>

        <fieldset className={styles.fieldset}>
          <legend>Extensions</legend>
          <label className={styles.field}>
            <span>Max extensions per session</span>
            <input
              type="number"
              min={MAX_EXTENSIONS_MIN}
              max={MAX_EXTENSIONS_MAX}
              value={maxExtensions}
              onChange={(e) => setMaxExtensions(Number(e.target.value))}
              data-testid={`parent-settings-${child.id}-max-extensions`}
            />
          </label>
          <label className={styles.checkboxRow}>
            <input
              type="checkbox"
              checked={allowExtensionWithoutOtp}
              onChange={(e) => setAllowExtensionWithoutOtp(e.target.checked)}
              data-testid={`parent-settings-${child.id}-allow-extension-no-otp`}
            />
            <span>
              Allow kid to request extra time without OTP{" "}
              <span className={styles.muted}>
                (today the kid extends with their session JWT — this knob is
                stored for a future "require parent re-auth before extending"
                toggle)
              </span>
            </span>
          </label>
        </fieldset>

        <fieldset className={styles.fieldset}>
          <legend>Kill switch</legend>
          <label className={styles.checkboxRow}>
            <input
              type="checkbox"
              checked={killSwitchOn}
              onChange={(e) => void handleKillToggle(e.target.checked)}
              data-testid={`parent-settings-${child.id}-kill-switch`}
            />
            <span>
              End any active session for this child immediately. The kid
              will see a wrap-up message and the chat will close.
            </span>
          </label>
        </fieldset>

        {error && (
          <div role="alert" className={styles.errorBanner}>
            {error}
          </div>
        )}

        <button
          type="submit"
          className={styles.primaryButton}
          disabled={busy}
          data-testid={`parent-settings-${child.id}-save`}
        >
          {busy ? "Saving…" : "Save changes"}
        </button>
      </form>
    </section>
  );
}

function formatHour(h: number): string {
  if (h === 0) return "12:00 AM";
  if (h === 12) return "12:00 PM";
  return h < 12 ? `${h}:00 AM` : `${h - 12}:00 PM`;
}
