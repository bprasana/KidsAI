import { useCallback, useEffect, useState } from "react";
import styles from "./dashboard.module.css";
import { log } from "../../lib/log";
import type { AuthedFetch } from "../../hooks/useAuth";

export type AlertUrgency = "info" | "watch" | "urgent";

export interface ParentAlert {
  id: string;
  child_id: string;
  child_name?: string | null;
  message: string;
  urgency: AlertUrgency;
  created_at: string;
  dismissed: boolean;
}

export interface AlertsFeedProps {
  authedFetch: AuthedFetch;
  /** Optional filter: only show alerts for this child. */
  childId?: string;
}

export default function AlertsFeed({ authedFetch, childId }: AlertsFeedProps) {
  const [alerts, setAlerts] = useState<ParentAlert[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [endpointMissing, setEndpointMissing] = useState(false);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError(null);
    setEndpointMissing(false);
    try {
      const path = childId
        ? `/api/dashboard/alerts?child_id=${encodeURIComponent(childId)}`
        : "/api/dashboard/alerts";
      const list = await authedFetch<ParentAlert[]>(path);
      setAlerts(list.filter((a) => !a.dismissed));
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Couldn't load alerts.";
      log.warn("alerts.fetch.fail", {
        error: err instanceof Error ? err.name : "unknown",
      });
      if (/404|not found/i.test(msg)) {
        setEndpointMissing(true);
      } else {
        setError(msg);
      }
    } finally {
      setLoading(false);
    }
  }, [authedFetch, childId]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const handleDismiss = useCallback(
    async (alertId: string) => {
      try {
        await authedFetch(`/api/dashboard/alerts/${alertId}/dismiss`, {
          method: "POST",
        });
        setAlerts((prev) => prev.filter((a) => a.id !== alertId));
      } catch (err) {
        log.warn("alerts.dismiss.fail", {
          error: err instanceof Error ? err.name : "unknown",
        });
      }
    },
    [authedFetch],
  );

  return (
    <section className={styles.card} aria-labelledby="alerts-title">
      <h2 id="alerts-title" className={styles.cardTitle}>
        Alerts
      </h2>

      {endpointMissing && (
        <div role="status" className={styles.noticeBanner}>
          Alerts will appear here once the alerts endpoint ships.
        </div>
      )}

      {loading && <p className={styles.muted}>Loading alerts…</p>}

      {error && (
        <div role="alert" className={styles.errorBanner}>
          {error}
        </div>
      )}

      {!loading && alerts.length === 0 && !endpointMissing && !error && (
        <p className={styles.muted}>No new alerts. All clear.</p>
      )}

      <ul className={styles.alertList} aria-label="Recent alerts">
        {alerts.map((a) => (
          <li
            key={a.id}
            className={`${styles.alertRow} ${urgencyClass(a.urgency)}`}
          >
            <div className={styles.alertBody}>
              <span
                className={`${styles.statusPill} ${urgencyPill(a.urgency)}`}
                aria-label={`Urgency: ${a.urgency}`}
              >
                {a.urgency}
              </span>
              <p className={styles.alertText}>{a.message}</p>
              <time className={styles.muted} dateTime={a.created_at}>
                {new Date(a.created_at).toLocaleString()}
              </time>
            </div>
            <button
              type="button"
              className={styles.secondaryButton}
              onClick={() => handleDismiss(a.id)}
              aria-label="Dismiss alert"
            >
              Dismiss
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

function urgencyClass(u: AlertUrgency): string {
  switch (u) {
    case "urgent":
      return styles.alertUrgent;
    case "watch":
      return styles.alertWatch;
    default:
      return styles.alertInfo;
  }
}

function urgencyPill(u: AlertUrgency): string {
  switch (u) {
    case "urgent":
      return styles.statusUrgent;
    case "watch":
      return styles.statusWatch;
    default:
      return styles.statusOn;
  }
}
