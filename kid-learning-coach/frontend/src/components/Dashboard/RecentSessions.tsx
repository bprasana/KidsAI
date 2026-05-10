import { useMemo } from "react";
import styles from "./dashboard.module.css";
import { useDashboardLive } from "../../hooks/useDashboardLive";
import type {
  LiveSessionInfo,
  SessionSummary,
} from "../../types/dashboard";

export interface RecentSessionsProps {
  childId: string;
  jwt: string | null;
  /**
   * Live-sessions list (from `useDashboardLive` polling) so we can mark
   * a row as truly-live (has-open-WS && ends_at > now). Optional — the
   * component will still render correctly without it.
   */
  liveSessions?: LiveSessionInfo[] | null;
  pollIntervalMs?: number;
}

const MAX_ROWS = 5;

export default function RecentSessions({
  childId,
  jwt,
  liveSessions,
  pollIntervalMs = 15_000,
}: RecentSessionsProps) {
  const { data, error, lastUpdatedAt, refresh } = useDashboardLive<
    SessionSummary[]
  >({
    path: `/api/dashboard/sessions/${childId}`,
    jwt,
    intervalMs: pollIntervalMs,
  });

  const liveByCsid = useMemo(() => {
    const out = new Map<string, LiveSessionInfo>();
    for (const ls of liveSessions ?? []) {
      out.set(ls.child_session_id, ls);
    }
    return out;
  }, [liveSessions]);

  const sessions: SessionSummary[] = useMemo(() => {
    if (!data) return [];
    const sorted = [...data]
      .filter((s) => s && s.child_session_id)
      .sort((a, b) => {
        const ad = new Date(a.started_at).getTime();
        const bd = new Date(b.started_at).getTime();
        return bd - ad;
      });
    return sorted.slice(0, MAX_ROWS);
  }, [data]);

  const now = Date.now();

  return (
    <section
      className={styles.card}
      data-testid={`parent-recent-sessions-${childId}`}
      aria-labelledby={`recent-${childId}`}
    >
      <header className={styles.cardHeader}>
        <h2 id={`recent-${childId}`} className={styles.cardTitle}>
          Recent sessions
        </h2>
        <button
          type="button"
          className={styles.secondaryButton}
          onClick={() => void refresh()}
          aria-label="Refresh recent sessions"
          data-testid={`parent-recent-sessions-refresh-${childId}`}
        >
          Refresh
        </button>
      </header>

      <PollFooter lastUpdatedAt={lastUpdatedAt} error={error} />

      {sessions.length === 0 ? (
        <p className={styles.muted}>
          No sessions yet. They'll show up here as soon as your kid logs in.
        </p>
      ) : (
        <ul className={styles.alertList} aria-label="Recent sessions">
          {sessions.map((s) => {
            const live = liveByCsid.get(s.child_session_id) ?? null;
            const isLive = computeIsLive(s, live, now);
            return (
              <li
                key={s.child_session_id}
                className={styles.alertRow}
                data-testid={`parent-session-row-${s.child_session_id}`}
                data-session-live={isLive ? "true" : "false"}
              >
                <div className={styles.alertBody}>
                  <span
                    className={`${styles.statusPill} ${
                      isLive ? styles.statusOn : styles.statusOff
                    }`}
                    aria-label={isLive ? "Live now" : "Ended"}
                    data-testid={
                      isLive
                        ? `parent-session-live-badge-${s.child_session_id}`
                        : undefined
                    }
                  >
                    {isLive ? <LiveDot /> : null}
                    {isLive ? "Live now" : statusLabel(s)}
                  </span>
                  <p className={styles.alertText}>
                    Started {formatTimestamp(s.started_at)}
                  </p>
                  <SessionMeta s={s} live={live} />
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

interface SessionMetaProps {
  s: SessionSummary;
  live: LiveSessionInfo | null;
}

function SessionMeta({ s, live }: SessionMetaProps) {
  const ended =
    s.ended_at != null
      ? `Ended ${formatTimestamp(s.ended_at)}`
      : live
      ? `Ends by ${formatTimestamp(live.ends_at)}`
      : null;
  const reason = s.end_reason ? ` · ${humanReason(s.end_reason)}` : "";
  const extension =
    typeof s.extended_count === "number" && s.extended_count > 0
      ? ` · extended ×${s.extended_count}`
      : "";
  const duration =
    s.duration_minutes >= 0 ? `${s.duration_minutes} min` : "";
  return (
    <span className={styles.muted}>
      {duration}
      {ended ? ` · ${ended}` : ""}
      {reason}
      {extension}
    </span>
  );
}

function computeIsLive(
  s: SessionSummary,
  live: LiveSessionInfo | null,
  now: number,
): boolean {
  // Phase 7 lesson: dashboard claimed sessions were "active" when expired.
  // Defense-in-depth: server filters expired rows out of /live/sessions,
  // but the client also re-checks all three conditions:
  //   1. backend says session has an open WS,
  //   2. report-side row has no ended_at, and
  //   3. ends_at > now.
  if (live === null) return false;
  if (s.ended_at != null) return false;
  if (!live.has_open_ws) return false;
  const endsAtMs = new Date(live.ends_at).getTime();
  if (!Number.isFinite(endsAtMs)) return false;
  return endsAtMs > now;
}

function statusLabel(s: SessionSummary): string {
  if (s.ended_at) return "Ended";
  return "Inactive";
}

function humanReason(reason: string): string {
  switch (reason) {
    case "time_up":
      return "time up";
    case "kill":
    case "kill_switch":
      return "ended by parent";
    case "client_close":
      return "kid closed";
    default:
      return reason.replace(/_/g, " ");
  }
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

function LiveDot() {
  return (
    <span
      aria-hidden="true"
      style={{
        display: "inline-block",
        width: 8,
        height: 8,
        marginRight: 6,
        borderRadius: "50%",
        background: "#22c55e",
        boxShadow: "0 0 0 0 rgba(34,197,94, 0.7)",
        animation: "klc-pulse 1.4s ease-in-out infinite",
      }}
    />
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
