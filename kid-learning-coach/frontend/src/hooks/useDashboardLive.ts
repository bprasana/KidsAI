import { useCallback, useEffect, useRef, useState } from "react";
import type { ApiOptions } from "../lib/api";
import { apiFetch } from "../lib/api";
import { log } from "../lib/log";

/**
 * Generic auto-refresh polling hook for parent-dashboard data.
 *
 * Behaviour:
 *  - Calls the supplied `path` every `intervalMs` with the JWT.
 *  - Pauses while `document.visibilityState === "hidden"`; resumes on
 *    `visibilitychange`.
 *  - Cancels in-flight fetches on unmount (or when path/jwt changes) via
 *    `AbortController`.
 *  - Exposes `lastUpdatedAt` so callers can render "X seconds ago".
 *
 * Phase 8 lesson: keep the underlying `setState` updaters PURE. We never
 * mutate refs inside the updater. Branching/decision happens BEFORE the
 * call.
 */
export interface UseDashboardLiveOptions {
  path: string | null;
  jwt: string | null;
  intervalMs?: number;
  /**
   * Skip polling entirely (e.g. when the tab is irrelevant). The hook will
   * still expose a manual `refresh()` so the consumer can fire a one-off.
   */
  enabled?: boolean;
}

export interface UseDashboardLiveResult<T> {
  data: T | null;
  error: string | null;
  loading: boolean;
  lastUpdatedAt: number | null;
  /** Force an immediate refresh (cancels any in-flight). */
  refresh: () => Promise<void>;
}

const DEFAULT_INTERVAL_MS = 15_000;

export function useDashboardLive<T>({
  path,
  jwt,
  intervalMs = DEFAULT_INTERVAL_MS,
  enabled = true,
}: UseDashboardLiveOptions): UseDashboardLiveResult<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [lastUpdatedAt, setLastUpdatedAt] = useState<number | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const visibleRef = useRef(
    typeof document === "undefined"
      ? true
      : document.visibilityState !== "hidden",
  );

  const tick = useCallback(async (): Promise<void> => {
    if (!path || !jwt) return;
    if (!visibleRef.current) return;
    abortRef.current?.abort();
    const ac = new AbortController();
    abortRef.current = ac;
    setLoading(true);
    try {
      const opts: ApiOptions = { jwt, signal: ac.signal };
      const result = await apiFetch<T>(path, opts);
      if (ac.signal.aborted) return;
      setData(result);
      setError(null);
      setLastUpdatedAt(Date.now());
    } catch (err) {
      if (ac.signal.aborted) return;
      const name = err instanceof Error ? err.name : "unknown";
      if (name === "AbortError") return;
      const msg = err instanceof Error ? err.message : "polling failed";
      log.warn("dashboard.live.poll.fail", { error: name, path });
      setError(msg);
    } finally {
      if (!ac.signal.aborted) setLoading(false);
    }
  }, [path, jwt]);

  const refresh = useCallback(async () => {
    await tick();
  }, [tick]);

  useEffect(() => {
    if (!enabled || !path || !jwt) return;
    let disposed = false;

    const handleVisibility = () => {
      const visible = document.visibilityState !== "hidden";
      visibleRef.current = visible;
      if (visible && !disposed) {
        void tick();
      }
    };

    visibleRef.current =
      typeof document === "undefined"
        ? true
        : document.visibilityState !== "hidden";

    void tick();
    const id: ReturnType<typeof setInterval> = setInterval(() => {
      if (!disposed) void tick();
    }, intervalMs);

    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", handleVisibility);
    }

    return () => {
      disposed = true;
      clearInterval(id);
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", handleVisibility);
      }
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, [enabled, path, jwt, intervalMs, tick]);

  return { data, error, loading, lastUpdatedAt, refresh };
}

export default useDashboardLive;
