import { useMemo } from "react";
import styles from "./dashboard.module.css";
import { useDashboardLive } from "../../hooks/useDashboardLive";
import type { ParentFeedbackSummary } from "../../types/dashboard";

export interface FeedbackSummaryProps {
  childId: string;
  jwt: string | null;
  windowDays?: number;
  pollIntervalMs?: number;
}

const MOOD_EMOJI: Record<string, string> = {
  happy: "😊",
  excited: "🎉",
  curious: "🤔",
  calm: "😌",
  tired: "😴",
  sad: "😢",
  frustrated: "😣",
  angry: "😠",
  bored: "😐",
};

const REACTION_EMOJI: Record<string, string> = {
  thumbs_up: "👍",
  thumbs_down: "👎",
  confused: "😵",
  loved: "❤️",
};

export default function FeedbackSummary({
  childId,
  jwt,
  windowDays = 7,
  pollIntervalMs = 30_000,
}: FeedbackSummaryProps) {
  const path = `/api/dashboard/feedback?child_id=${encodeURIComponent(
    childId,
  )}&window_days=${windowDays}`;
  const { data, error, lastUpdatedAt, refresh } =
    useDashboardLive<ParentFeedbackSummary>({
      path,
      jwt,
      intervalMs: pollIntervalMs,
    });

  const total = data?.total_feedback_rows ?? 0;
  const moods = useMemo(() => normalizeBuckets(data?.start_mood_counts), [data]);
  const reactions = useMemo(
    () => normalizeBuckets(data?.turn_reaction_counts),
    [data],
  );
  const avgRating = data?.end_reflection_avg_rating ?? null;

  return (
    <section
      className={styles.card}
      data-testid={`parent-feedback-summary-${childId}`}
      aria-labelledby={`feedback-${childId}`}
    >
      <header className={styles.cardHeader}>
        <h2 id={`feedback-${childId}`} className={styles.cardTitle}>
          Kid feedback (last {windowDays} days)
        </h2>
        <button
          type="button"
          className={styles.secondaryButton}
          onClick={() => void refresh()}
        >
          Refresh
        </button>
      </header>

      <PollFooter lastUpdatedAt={lastUpdatedAt} error={error} />

      {total === 0 ? (
        <p className={styles.muted}>
          No feedback yet — your kid will be prompted gently after each
          session.
        </p>
      ) : (
        <div className={styles.reportBody}>
          <div>
            <h3 className={styles.subTitle}>Mood at session start</h3>
            <BucketBars
              buckets={moods}
              emojiFor={(k) => MOOD_EMOJI[k] ?? "•"}
              label="mood"
            />
          </div>
          <div>
            <h3 className={styles.subTitle}>Turn reactions</h3>
            <BucketBars
              buckets={reactions}
              emojiFor={(k) => REACTION_EMOJI[k] ?? "•"}
              label="reaction"
            />
          </div>
          <div>
            <h3 className={styles.subTitle}>End-of-session rating</h3>
            <p>
              {avgRating != null ? (
                <>
                  <strong>{renderStars(avgRating)}</strong>{" "}
                  <span className={styles.muted}>
                    average ({avgRating.toFixed(2)} / 5 over{" "}
                    {data?.end_reflection_count ?? 0} reflection
                    {(data?.end_reflection_count ?? 0) === 1 ? "" : "s"})
                  </span>
                </>
              ) : (
                <span className={styles.muted}>
                  No end-of-session reflections yet.
                </span>
              )}
            </p>
          </div>
          <p className={styles.muted}>{total} total feedback rows.</p>
        </div>
      )}
    </section>
  );
}

interface BucketBarsProps {
  buckets: Array<{ key: string; count: number }>;
  emojiFor: (k: string) => string;
  label: string;
}

function BucketBars({ buckets, emojiFor, label }: BucketBarsProps) {
  if (buckets.length === 0) {
    return <p className={styles.muted}>No {label} entries yet.</p>;
  }
  const max = buckets.reduce((acc, b) => Math.max(acc, b.count), 0) || 1;
  return (
    <ul style={{ listStyle: "none", margin: 0, padding: 0 }}>
      {buckets.map((b) => {
        const pct = Math.max(2, Math.round((b.count / max) * 100));
        return (
          <li
            key={b.key}
            style={{
              display: "grid",
              gridTemplateColumns: "32px 1fr 48px",
              alignItems: "center",
              gap: 8,
              padding: "4px 0",
              fontSize: 16,
            }}
          >
            <span aria-hidden="true">{emojiFor(b.key)}</span>
            <span
              aria-label={`${b.key} count ${b.count}`}
              style={{
                background: "#e0ebff",
                height: 14,
                borderRadius: 999,
                position: "relative",
                overflow: "hidden",
              }}
            >
              <span
                style={{
                  display: "block",
                  width: `${pct}%`,
                  height: "100%",
                  background: "#5b8def",
                }}
              />
            </span>
            <span style={{ textAlign: "right", fontWeight: 600 }}>
              {b.count}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

function normalizeBuckets(
  raw: Record<string, number> | undefined,
): Array<{ key: string; count: number }> {
  if (!raw) return [];
  return Object.entries(raw)
    .filter(([, count]) => Number.isFinite(count) && count > 0)
    .map(([key, count]) => ({ key, count }))
    .sort((a, b) => b.count - a.count);
}

function renderStars(rating: number): string {
  const filled = Math.round(rating);
  const out: string[] = [];
  for (let i = 0; i < 5; i += 1) out.push(i < filled ? "★" : "☆");
  return out.join("");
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
