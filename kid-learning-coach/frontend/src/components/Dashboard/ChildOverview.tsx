import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import styles from "./dashboard.module.css";
import KillSwitch from "./KillSwitch";
import KidAccessGrants from "./KidAccessGrants";
import type { AuthedFetch, ChildSummary } from "../../hooks/useAuth";
import type { WrappedChildKeyMaterial } from "../../services/cryptoService";

export interface ChildOverviewProps {
  child: ChildSummary;
  jwt: string | null;
  authedFetch: AuthedFetch;
  /** Wrapped CK for this child if available client-side. */
  wrappedCk: WrappedChildKeyMaterial | null;
  /** Optional active child session id (for KillSwitch). */
  childSessionId: string | null;
  onKillSession: (childSessionId: string) => Promise<void>;
  onGrantsChanged?: () => void;
  onToast?: (msg: string) => void;
}

export default function ChildOverview({
  child,
  jwt: _jwt,
  authedFetch,
  wrappedCk,
  childSessionId,
  onKillSession,
  onGrantsChanged,
  onToast,
}: ChildOverviewProps) {
  const [lastSessionAt, setLastSessionAt] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const status = await authedFetch<{
          active: boolean;
          expires_at: string;
        }>("/api/auth/session-status");
        if (cancelled) return;
        setLastSessionAt(status.expires_at);
      } catch {
        // ignore — session-status only succeeds when a session is alive
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [authedFetch, child.id]);

  return (
    <div className={styles.overviewGrid}>
      <section className={styles.heroCard} aria-labelledby="hero-title">
        <header className={styles.heroHeader}>
          <h2 id="hero-title" className={styles.heroTitle}>
            {child.nickname_hint || "Your child"}
          </h2>
          <span
            className={`${styles.statusPill} ${
              child.has_active_grant ? styles.statusOn : styles.statusOff
            }`}
            aria-label={
              child.has_active_grant
                ? "Active grant"
                : "No active grant"
            }
          >
            {child.has_active_grant ? "Grant active" : "Grant off"}
          </span>
        </header>

        <dl className={styles.metaList}>
          <div>
            <dt>Session length</dt>
            <dd>{child.session_minutes} min</dd>
          </div>
          <div>
            <dt>Active hours</dt>
            <dd>
              {child.active_hours_start}:00 – {child.active_hours_end}:00
            </dd>
          </div>
          <div>
            <dt>Last activity</dt>
            <dd>{lastSessionAt ? formatRel(lastSessionAt) : "—"}</dd>
          </div>
          <div>
            <dt>Kid link</dt>
            <dd>
              <code className={styles.kidLink} data-testid="kid-url">
                {child.link_url}
              </code>
            </dd>
          </div>
        </dl>

        <div className={styles.heroActions}>
          <KillSwitch
            childSessionId={childSessionId}
            onKill={onKillSession}
            disabled={!childSessionId}
          />
          <Link
            to={`/parent/dashboard/child/${child.id}/report`}
            className={styles.secondaryButton}
          >
            View weekly report
          </Link>
        </div>
      </section>

      <KidAccessGrants
        childId={child.id}
        wrappedCk={wrappedCk}
        authedFetch={authedFetch}
        onChange={onGrantsChanged}
        onToast={onToast}
      />
    </div>
  );
}

function formatRel(iso: string): string {
  try {
    const d = new Date(iso);
    const ms = Date.now() - d.getTime();
    if (ms < 0) return d.toLocaleString();
    const mins = Math.floor(ms / 60_000);
    if (mins < 1) return "just now";
    if (mins < 60) return `${mins} min ago`;
    const hrs = Math.floor(mins / 60);
    if (hrs < 24) return `${hrs} h ago`;
    return d.toLocaleDateString();
  } catch {
    return iso;
  }
}
