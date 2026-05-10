import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiError, apiFetch } from "../../lib/api";
import { log } from "../../lib/log";
import {
  EVENTS_PAGE_SIZE,
  EVENT_TYPE_OPTIONS,
  type EventTypeOption,
  type MetricEventOut,
  type MetricEventsPage,
} from "../../types/admin";
import styles from "./AdminDashboard.module.css";

// Phase 9.2 — paginated raw `metric_events` page. Independent state from the
// metrics polling hook because the operator filters / paginates here without
// forcing a metrics re-fetch.
//
// Pagination semantics — the backend route only supports a `since` lower bound
// (``ts >= since``) plus DESC ordering with `limit + 1` for `has_more`. There's
// no `until` cursor, so true backward pagination is impossible without a
// schema change. We approximate "load more" by:
//   * widening the lookback window each click (anchor = oldest visible ts
//     minus ``LOAD_MORE_WIDEN_DAYS``)
//   * bumping the limit to ``LOAD_MORE_LIMIT`` so the older slice has room
//   * deduping by `id` and re-sorting DESC client-side.
// This is intentionally a small operator surface, not a full event browser; if
// future operators need deeper history, add an `until` query param to
// ``GET /api/admin/events`` and switch the cursor here.

const LOAD_MORE_WIDEN_DAYS = 30;
const LOAD_MORE_LIMIT = 500;

export interface EventsTableProps {
  jwt: string;
}

interface FetchState {
  loading: boolean;
  error: string | null;
}

const dateFormatter = new Intl.DateTimeFormat(undefined, {
  month: "short",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});

function formatTs(iso: string): string {
  const d = new Date(iso);
  if (!Number.isFinite(d.getTime())) return iso;
  return dateFormatter.format(d);
}

function summariseValue(value: Record<string, unknown> | null): string {
  if (!value) return "";
  const keys = Object.keys(value);
  if (keys.length === 0) return "";
  const head = keys.slice(0, 2).map((k) => {
    const v = value[k];
    let text: string;
    if (v === null || v === undefined) text = "—";
    else if (typeof v === "string") text = v.length > 24 ? `${v.slice(0, 24)}…` : v;
    else if (typeof v === "number" || typeof v === "boolean") text = String(v);
    else text = JSON.stringify(v);
    return `${k}=${text}`;
  });
  return head.join(", ") + (keys.length > 2 ? ", …" : "");
}

function dedupeAndSort(events: MetricEventOut[]): MetricEventOut[] {
  const seen = new Set<string>();
  const out: MetricEventOut[] = [];
  for (const e of events) {
    if (seen.has(e.id)) continue;
    seen.add(e.id);
    out.push(e);
  }
  out.sort((a, b) => Date.parse(b.ts) - Date.parse(a.ts));
  return out;
}

export default function EventsTable({ jwt }: EventsTableProps) {
  const [filter, setFilter] = useState<EventTypeOption>("");
  const [events, setEvents] = useState<MetricEventOut[]>([]);
  const [hasMore, setHasMore] = useState<boolean>(false);
  const [state, setState] = useState<FetchState>({
    loading: false,
    error: null,
  });

  const fetchInitial = useCallback(
    async (eventType: EventTypeOption): Promise<void> => {
      const params = new URLSearchParams();
      params.set("limit", String(EVENTS_PAGE_SIZE));
      if (eventType) params.set("event_type", eventType);
      const path = `/api/admin/events?${params.toString()}`;
      try {
        setState({ loading: true, error: null });
        const page = await apiFetch<MetricEventsPage>(path, { jwt });
        setEvents(page.events);
        setHasMore(page.has_more);
        setState({ loading: false, error: null });
      } catch (err) {
        const msg =
          err instanceof ApiError
            ? `Request failed (${err.status})`
            : err instanceof Error
              ? err.message
              : "Unknown error";
        setState({ loading: false, error: msg });
        log.warn("admin.events.error", {
          status: err instanceof ApiError ? err.status : undefined,
        });
      }
    },
    [jwt],
  );

  const fetchOlder = useCallback(
    async (
      eventType: EventTypeOption,
      oldestTs: string,
      currentEvents: MetricEventOut[],
    ): Promise<void> => {
      const oldestMs = Date.parse(oldestTs);
      if (!Number.isFinite(oldestMs)) return;
      const sinceMs = oldestMs - LOAD_MORE_WIDEN_DAYS * 24 * 60 * 60 * 1000;
      const sinceIso = new Date(sinceMs).toISOString();
      const params = new URLSearchParams();
      params.set("limit", String(LOAD_MORE_LIMIT));
      params.set("since", sinceIso);
      if (eventType) params.set("event_type", eventType);
      const path = `/api/admin/events?${params.toString()}`;
      try {
        setState({ loading: true, error: null });
        const page = await apiFetch<MetricEventsPage>(path, { jwt });
        const merged = dedupeAndSort([...currentEvents, ...page.events]);
        setEvents(merged);
        setHasMore(page.has_more);
        setState({ loading: false, error: null });
      } catch (err) {
        const msg =
          err instanceof ApiError
            ? `Request failed (${err.status})`
            : err instanceof Error
              ? err.message
              : "Unknown error";
        setState({ loading: false, error: msg });
        log.warn("admin.events.error", {
          status: err instanceof ApiError ? err.status : undefined,
        });
      }
    },
    [jwt],
  );

  useEffect(() => {
    void fetchInitial(filter);
  }, [filter, fetchInitial]);

  const oldest = useMemo<string | null>(() => {
    if (events.length === 0) return null;
    return events[events.length - 1]?.ts ?? null;
  }, [events]);

  const onLoadMore = useCallback(() => {
    if (!oldest) return;
    void fetchOlder(filter, oldest, events);
  }, [oldest, filter, events, fetchOlder]);

  return (
    <section
      className={styles.eventsCard}
      aria-label="Recent metric events"
      data-testid="admin-events-table"
    >
      <header className={styles.eventsHeader}>
        <h3 className={styles.eventsTitle}>Recent events</h3>
        <label className={styles.eventsFilterLabel}>
          <span className={styles.eventsFilterLabelText}>Filter</span>
          <select
            className={styles.eventsFilter}
            data-testid="admin-events-filter"
            value={filter}
            onChange={(e) => setFilter(e.target.value as EventTypeOption)}
            aria-label="Filter by event type"
          >
            {EVENT_TYPE_OPTIONS.map((opt) => (
              <option key={opt || "any"} value={opt}>
                {opt === "" ? "All types" : opt}
              </option>
            ))}
          </select>
        </label>
      </header>

      {state.error && (
        <div role="alert" className={styles.errorBanner}>
          Couldn't load events: {state.error}
        </div>
      )}

      <div className={styles.tableScroll}>
        <table className={styles.eventsTableEl}>
          <thead>
            <tr>
              <th scope="col">Time</th>
              <th scope="col">Type</th>
              <th scope="col">Actor</th>
              <th scope="col">Details</th>
            </tr>
          </thead>
          <tbody>
            {events.length === 0 && !state.loading && (
              <tr>
                <td colSpan={4} className={styles.tableEmpty}>
                  No events in the last 7 days.
                </td>
              </tr>
            )}
            {events.map((e) => (
              <tr key={e.id} data-testid="admin-events-row">
                <td className={styles.tableMono}>{formatTs(e.ts)}</td>
                <td>{e.event_type}</td>
                <td>{e.actor_type}</td>
                <td className={styles.tableMono}>
                  {summariseValue(e.value_json)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <footer className={styles.eventsFooter}>
        <span className={styles.muted} aria-live="polite">
          {state.loading ? "Loading…" : `${events.length} event(s) loaded`}
        </span>
        <button
          type="button"
          className={styles.secondaryButton}
          onClick={onLoadMore}
          disabled={!hasMore || state.loading || !oldest}
          data-testid="admin-events-load-more"
        >
          Load more
        </button>
      </footer>
    </section>
  );
}
