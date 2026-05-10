import { useEffect, useMemo, useState } from "react";
import { Link, Navigate } from "react-router-dom";
import useAuth from "../../hooks/useAuth";
import useAdminMetrics from "../../hooks/useAdminMetrics";
import {
  MOOD_EMOJI,
  REACTION_EMOJI,
  WINDOW_DAYS,
  type AdminMetrics,
  type WindowDays,
} from "../../types/admin";
import EventsTable from "./EventsTable";
import MetricCard from "./MetricCard";
import Sparkline from "./Sparkline";
import styles from "./AdminDashboard.module.css";

// Phase 9.2 — main operator dashboard.
//
// Auth check sequence (route + first metric probe):
//  1. Read parent JWT from useAuth().
//  2. If missing, <Navigate to="/parent/login"/>.
//  3. useAdminMetrics fetches /api/admin/metrics?window_days=N. The hook
//     surfaces 401 (unauthorized → redirect) and 403 (forbidden → friendly
//     access-denied banner) separately so the UI doesn't conflate them.
//  4. Once a probe succeeds, the AdminLink in ParentDashboard learns the
//     parent is admin via sessionStorage (set inside this component).
//
// Layout: two halves — a CSS-grid of MetricCards with auto-fit columns at
// minmax(220px, 1fr) for mobile, and an EventsTable below.

const SS_ADMIN_FLAG = "klc.parent.isAdmin";

const integerFormatter = new Intl.NumberFormat(undefined, {
  maximumFractionDigits: 0,
});
const percentFormatter = new Intl.NumberFormat(undefined, {
  style: "percent",
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
});
const minutesFormatter = new Intl.NumberFormat(undefined, {
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
});
const ratingFormatter = new Intl.NumberFormat(undefined, {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

const refreshTimeFormatter = new Intl.DateTimeFormat(undefined, {
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});

function formatCostUsd(value: number): string {
  // Costs may be sub-cent; Intl currency rounds to two decimals which would
  // collapse $0.0028 → $0.00. Pick the formatter dynamically.
  if (value === 0) return "$0.00";
  if (value < 0.01) {
    return new Intl.NumberFormat(undefined, {
      style: "currency",
      currency: "USD",
      minimumFractionDigits: 4,
      maximumFractionDigits: 4,
    }).format(value);
  }
  return new Intl.NumberFormat(undefined, {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(value);
}

function formatPercentOrDash(value: number | null): string {
  if (value === null || !Number.isFinite(value)) return "—";
  return percentFormatter.format(value);
}

function errorTone(rate: number | null): "ok" | "warn" | "alert" {
  if (rate === null) return "ok";
  if (rate <= 0) return "ok";
  if (rate < 0.05) return "warn";
  return "alert";
}

export default function AdminDashboard() {
  const auth = useAuth();
  const [windowDays, setWindowDays] = useState<WindowDays>(7);
  const result = useAdminMetrics({
    windowDays,
    jwt: auth.jwt,
    enabled: Boolean(auth.jwt),
  });

  // Persist the admin flag once we've successfully fetched metrics so the
  // sibling parent-polish AdminLink can render without re-probing.
  useEffect(() => {
    if (result.data) {
      try {
        sessionStorage.setItem(SS_ADMIN_FLAG, "yes");
      } catch {
        /* ignore */
      }
    }
  }, [result.data]);

  // Persist a "no" if we get a 403 — saves the AdminLink an extra probe.
  useEffect(() => {
    if (result.forbidden) {
      try {
        sessionStorage.setItem(SS_ADMIN_FLAG, "no");
      } catch {
        /* ignore */
      }
    }
  }, [result.forbidden]);

  if (!auth.jwt) return <Navigate to="/parent/login" replace />;
  if (result.unauthorized) return <Navigate to="/parent/login" replace />;

  return (
    <div className={styles.shell}>
      <header className={styles.topbar}>
        <div className={styles.topbarLeft}>
          <Link to="/parent/dashboard" className={styles.backLink}>
            ← Parent dashboard
          </Link>
          <div>
            <div className={styles.brand}>Kid Learning Coach</div>
            <h1 className={styles.title}>Operator Dashboard</h1>
          </div>
        </div>
        <div className={styles.topbarRight}>
          <div
            className={styles.windowToggle}
            role="tablist"
            aria-label="Window size"
          >
            {WINDOW_DAYS.map((days) => (
              <button
                key={days}
                type="button"
                role="tab"
                aria-selected={windowDays === days}
                className={
                  windowDays === days
                    ? styles.windowToggleActive
                    : styles.windowToggleButton
                }
                data-testid={`admin-window-${days}d`}
                onClick={() => setWindowDays(days)}
              >
                {days}d
              </button>
            ))}
          </div>
          <span
            className={styles.muted}
            data-testid="admin-last-refreshed"
            aria-live="polite"
          >
            {result.lastRefreshedAt
              ? `Refreshed ${refreshTimeFormatter.format(new Date(result.lastRefreshedAt))}`
              : "Loading…"}
          </span>
          <button
            type="button"
            className={styles.primaryButton}
            data-testid="admin-refresh"
            onClick={result.refresh}
            disabled={result.loading}
          >
            {result.loading ? "Refreshing…" : "Refresh"}
          </button>
        </div>
      </header>

      {result.forbidden && (
        <div role="alert" className={styles.errorBanner}>
          Access denied. Your parent ID isn't in <code>ADMIN_PARENT_IDS</code>.
          Ask the operator to add you to the allow-list and reload.
        </div>
      )}

      {!result.forbidden && result.error && !result.data && (
        <div role="alert" className={styles.errorBanner}>
          Couldn't load metrics: {result.error.message}
        </div>
      )}

      {result.data ? (
        <DashboardBody data={result.data} />
      ) : (
        !result.forbidden &&
        !result.error && (
          <div role="status" className={styles.muted}>
            Loading metrics…
          </div>
        )
      )}

      {result.data && auth.jwt && <EventsTable jwt={auth.jwt} />}
    </div>
  );
}

interface DashboardBodyProps {
  data: AdminMetrics;
}

function DashboardBody({ data }: DashboardBodyProps) {
  const sparklinePoints = useMemo(
    () => data.sessions_per_day.map((b) => b.count),
    [data.sessions_per_day],
  );

  const tone = errorTone(data.error_rate);
  const otpSuccessLabel = formatPercentOrDash(data.otp_success_rate);
  const errorRateLabel = formatPercentOrDash(data.error_rate);

  return (
    <div className={styles.grid}>
      <MetricCard
        label="Active users (DAU / WAU)"
        value={
          <span>
            <span className={styles.bigNumber}>
              {integerFormatter.format(data.dau)}
            </span>
            <span className={styles.dimNumber}>
              {" "}/ {integerFormatter.format(data.wau)}
            </span>
          </span>
        }
        subline={`Window ${data.window_days} day(s)`}
        testId="admin-card-dau"
      >
        <Sparkline
          points={sparklinePoints}
          width={200}
          height={48}
          ariaLabel="Sessions per day sparkline"
          testId="admin-card-dau-sparkline"
        />
      </MetricCard>

      <MetricCard
        label="Sessions"
        value={integerFormatter.format(data.sessions_total)}
        subline={
          data.avg_session_minutes !== null && data.avg_session_minutes > 0
            ? `${minutesFormatter.format(data.avg_session_minutes)} min average`
            : "No completed sessions yet"
        }
        testId="admin-card-sessions"
      />

      <MetricCard
        label="Gemini cost"
        value={formatCostUsd(data.gemini_estimated_cost_usd)}
        subline={
          <>
            <span>
              {integerFormatter.format(data.gemini_tokens_in_total)} in
            </span>
            {" · "}
            <span>
              {integerFormatter.format(data.gemini_tokens_out_total)} out
            </span>
          </>
        }
        testId="admin-card-cost"
      />

      <MetricCard
        label="Token breakdown"
        value={
          <span className={styles.smallValue}>
            {data.gemini_tokens_by_call_kind.length} call kind(s)
          </span>
        }
        testId="admin-card-tokens"
      >
        <TokenBreakdownTable rows={data.gemini_tokens_by_call_kind} />
      </MetricCard>

      <MetricCard
        label="OTP health"
        value={otpSuccessLabel}
        subline={
          <>
            {integerFormatter.format(data.otp_send_count)} sent
            {" · "}
            {integerFormatter.format(data.new_device_otp_count)} new-device
          </>
        }
        tone={
          data.otp_success_rate === null
            ? "neutral"
            : data.otp_success_rate >= 0.95
              ? "ok"
              : data.otp_success_rate >= 0.7
                ? "warn"
                : "alert"
        }
        testId="admin-card-otp"
      />

      <MetricCard
        label="Error rate"
        value={errorRateLabel}
        subline={
          <>
            {integerFormatter.format(data.error_event_count)} errors
            {" / "}
            {integerFormatter.format(data.audit_event_count)} events
          </>
        }
        tone={tone}
        testId="admin-card-errors"
      />

      <MetricCard
        label="Kid sentiment"
        value={
          <span className={styles.smallValue}>
            {integerFormatter.format(
              data.feedback_sentiment_summary.total_feedback_rows,
            )}{" "}
            rows
          </span>
        }
        testId="admin-card-sentiment"
      >
        <SentimentBlock data={data.feedback_sentiment_summary} />
      </MetricCard>
    </div>
  );
}

interface TokenBreakdownTableProps {
  rows: AdminMetrics["gemini_tokens_by_call_kind"];
}

function TokenBreakdownTable({ rows }: TokenBreakdownTableProps) {
  if (rows.length === 0) {
    return <div className={styles.muted}>No Gemini calls yet.</div>;
  }
  return (
    <div className={styles.tableScroll}>
      <table className={styles.tokenTable}>
        <thead>
          <tr>
            <th scope="col">Kind</th>
            <th scope="col">Calls</th>
            <th scope="col">In</th>
            <th scope="col">Out</th>
            <th scope="col">Cached</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.call_kind}>
              <td>{r.call_kind}</td>
              <td>{integerFormatter.format(r.calls)}</td>
              <td>{integerFormatter.format(r.input_tokens)}</td>
              <td>{integerFormatter.format(r.output_tokens)}</td>
              <td>{integerFormatter.format(r.cached_tokens)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

interface SentimentBlockProps {
  data: AdminMetrics["feedback_sentiment_summary"];
}

function SentimentBlock({ data }: SentimentBlockProps) {
  const rating = data.end_reflection_avg_rating;
  return (
    <div className={styles.sentimentBlock}>
      <div className={styles.sentimentRow}>
        <div className={styles.sentimentLabel}>Start mood</div>
        <SentimentBar
          counts={data.start_mood_counts}
          emojiMap={MOOD_EMOJI}
          emptyLabel="No mood reactions yet"
        />
      </div>
      <div className={styles.sentimentRow}>
        <div className={styles.sentimentLabel}>Turn reactions</div>
        <SentimentBar
          counts={data.turn_reaction_counts}
          emojiMap={REACTION_EMOJI}
          emptyLabel="No turn reactions yet"
        />
      </div>
      <div className={styles.sentimentRow}>
        <div className={styles.sentimentLabel}>End reflection</div>
        <div className={styles.sentimentRating}>
          {rating === null ? (
            <span className={styles.muted}>No reflections yet</span>
          ) : (
            <>
              <span>
                <strong>{ratingFormatter.format(rating)}</strong>
                {" / 5 ⭐"}
              </span>
              <span className={styles.muted}>
                {integerFormatter.format(data.end_reflection_count)} response(s)
              </span>
            </>
          )}
        </div>
      </div>
    </div>
  );
}

interface SentimentBarProps {
  counts: Record<string, number>;
  emojiMap: Readonly<Record<string, string>>;
  emptyLabel: string;
}

function SentimentBar({ counts, emojiMap, emptyLabel }: SentimentBarProps) {
  const entries = Object.entries(counts).filter(([, n]) => n > 0);
  if (entries.length === 0) {
    return <span className={styles.muted}>{emptyLabel}</span>;
  }
  entries.sort((a, b) => b[1] - a[1]);
  return (
    <ul className={styles.sentimentList}>
      {entries.map(([key, count]) => (
        <li key={key} className={styles.sentimentItem}>
          <span aria-hidden="true">{emojiMap[key] ?? "•"}</span>
          <span>{key.replace(/_/g, " ")}</span>
          <span className={styles.sentimentCount}>
            {integerFormatter.format(count)}
          </span>
        </li>
      ))}
    </ul>
  );
}
