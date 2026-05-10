import { useCallback, useEffect, useState } from "react";
import { apiFetch, ApiError } from "../lib/api";
import { log } from "../lib/log";
import type { AdminMetrics, WindowDays } from "../types/admin";

// Phase 9.2 — operator dashboard polling hook.
//
// Strict-Mode discipline (Phase 8 lesson):
// - The `cancelled` flag is owned PER effect run and captured in this closure.
//   Latest run wins; any in-flight fetch from a torn-down run is aborted.
// - All setState calls are pure values or pure functional updaters; no ref
//   mutation or id minting is performed inside an updater.
//
// Polling discipline:
// - One immediate fetch on (re)mount; setInterval thereafter.
// - When `document.visibilityState === "hidden"`, scheduled ticks are no-ops;
//   on `visibilitychange` back to visible we re-fetch immediately.
// - On cleanup we abort any in-flight request via AbortController and clear
//   the interval + visibility listener.

const DEFAULT_INTERVAL_MS = 30_000;

export interface UseAdminMetricsOptions {
  windowDays: WindowDays;
  jwt: string | null;
  intervalMs?: number;
  enabled?: boolean;
}

export interface UseAdminMetricsResult {
  data: AdminMetrics | null;
  error: Error | null;
  forbidden: boolean;
  unauthorized: boolean;
  loading: boolean;
  lastRefreshedAt: number | null;
  refresh: () => void;
}

function isAbortError(err: unknown): boolean {
  return (
    err instanceof DOMException && err.name === "AbortError"
  );
}

export function useAdminMetrics(
  options: UseAdminMetricsOptions,
): UseAdminMetricsResult {
  const {
    windowDays,
    jwt,
    intervalMs = DEFAULT_INTERVAL_MS,
    enabled = true,
  } = options;

  const [data, setData] = useState<AdminMetrics | null>(null);
  const [error, setError] = useState<Error | null>(null);
  const [forbidden, setForbidden] = useState<boolean>(false);
  const [unauthorized, setUnauthorized] = useState<boolean>(false);
  const [loading, setLoading] = useState<boolean>(false);
  const [lastRefreshedAt, setLastRefreshedAt] = useState<number | null>(null);
  const [refreshTick, setRefreshTick] = useState<number>(0);

  // Pure functional updater — increments the trigger to force the polling
  // effect to re-run. No side effects inside the updater.
  const refresh = useCallback(() => {
    setRefreshTick((t) => t + 1);
  }, []);

  useEffect(() => {
    if (!enabled || !jwt) return;

    // Per-effect-run cancellation flag (Phase 8 pattern).
    let cancelled = false;
    let timer: ReturnType<typeof setInterval> | null = null;
    let activeAbort: AbortController | null = null;

    const fetchOnce = async (): Promise<void> => {
      if (cancelled) return;
      if (
        typeof document !== "undefined" &&
        document.visibilityState === "hidden"
      ) {
        return;
      }

      // If a prior fetch from this effect run is still in flight, abort it
      // before issuing the next one — keeps state from being clobbered by an
      // older response that races a fresher one.
      if (activeAbort) activeAbort.abort();
      const ac = new AbortController();
      activeAbort = ac;

      setLoading(true);
      try {
        const out = await apiFetch<AdminMetrics>(
          `/api/admin/metrics?window_days=${windowDays}`,
          { jwt, signal: ac.signal },
        );
        if (cancelled || ac.signal.aborted) return;
        setData(out);
        setError(null);
        setForbidden(false);
        setUnauthorized(false);
        setLastRefreshedAt(Date.now());
      } catch (err) {
        if (cancelled || ac.signal.aborted || isAbortError(err)) return;
        if (err instanceof ApiError) {
          if (err.status === 403) {
            setForbidden(true);
            setError(err);
          } else if (err.status === 401) {
            setUnauthorized(true);
            setError(err);
          } else {
            setError(err);
          }
          log.warn("admin.metrics.error", { status: err.status });
        } else if (err instanceof Error) {
          setError(err);
          log.warn("admin.metrics.error", { message: err.message });
        } else {
          setError(new Error(String(err)));
        }
      } finally {
        if (!cancelled && !ac.signal.aborted) {
          setLoading(false);
        }
      }
    };

    void fetchOnce();
    timer = setInterval(() => {
      void fetchOnce();
    }, intervalMs);

    const onVisibility = (): void => {
      if (cancelled) return;
      if (document.visibilityState === "visible") {
        void fetchOnce();
      }
    };
    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", onVisibility);
    }

    return () => {
      cancelled = true;
      if (timer) clearInterval(timer);
      if (activeAbort) activeAbort.abort();
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", onVisibility);
      }
    };
  }, [windowDays, jwt, intervalMs, enabled, refreshTick]);

  return {
    data,
    error,
    forbidden,
    unauthorized,
    loading,
    lastRefreshedAt,
    refresh,
  };
}

export default useAdminMetrics;
