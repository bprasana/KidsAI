import { useCallback, useEffect, useRef, useState } from "react";
import { apiFetch, ApiError } from "../lib/api";
import { log } from "../lib/log";
import type {
  DashboardAlertsResponse,
  PendingDeviceAlert,
} from "../types/dashboard";

/**
 * Polls `/api/dashboard/alerts` for pending-device approvals and exposes an
 * action to approve them via `/api/auth/verify-otp` (purpose=`new_device`).
 *
 * Visibility-aware: pauses while the tab is hidden, resumes on focus.
 *
 * Backend gap: at the time of writing, `/api/dashboard/alerts` is NOT yet
 * implemented (Phase 9.2 finding — see final response). Until it ships,
 * this hook surfaces an `endpointMissing` flag instead of an error so the
 * UI can render a helpful empty state.
 */
export interface UseAlertsResult {
  alerts: PendingDeviceAlert[];
  loading: boolean;
  error: string | null;
  endpointMissing: boolean;
  lastUpdatedAt: number | null;
  approveAlert: (
    args: ApproveAlertArgs,
  ) => Promise<{ ok: true } | { ok: false; message: string }>;
  refresh: () => Promise<void>;
}

export interface ApproveAlertArgs {
  email: string;
  code: string;
}

const DEFAULT_INTERVAL_MS = 10_000;

export function useAlerts(
  jwt: string | null,
  intervalMs = DEFAULT_INTERVAL_MS,
): UseAlertsResult {
  const [alerts, setAlerts] = useState<PendingDeviceAlert[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [endpointMissing, setEndpointMissing] = useState(false);
  const [lastUpdatedAt, setLastUpdatedAt] = useState<number | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const visibleRef = useRef(
    typeof document === "undefined"
      ? true
      : document.visibilityState !== "hidden",
  );

  const tick = useCallback(async () => {
    if (!jwt) return;
    if (!visibleRef.current) return;
    abortRef.current?.abort();
    const ac = new AbortController();
    abortRef.current = ac;
    setLoading(true);
    try {
      const result = await apiFetch<DashboardAlertsResponse>(
        "/api/dashboard/alerts",
        { jwt, signal: ac.signal },
      );
      if (ac.signal.aborted) return;
      const list = Array.isArray(result?.alerts) ? result.alerts : [];
      setAlerts(list.filter((a) => a.kind === "new_device"));
      setError(null);
      setEndpointMissing(false);
      setLastUpdatedAt(Date.now());
    } catch (err) {
      if (ac.signal.aborted) return;
      if (err instanceof ApiError && err.status === 404) {
        setEndpointMissing(true);
        setError(null);
        setAlerts([]);
        setLastUpdatedAt(Date.now());
      } else {
        const name = err instanceof Error ? err.name : "unknown";
        if (name === "AbortError") return;
        log.warn("alerts.poll.fail", { error: name });
        setError(err instanceof Error ? err.message : "Couldn't load alerts.");
      }
    } finally {
      if (!ac.signal.aborted) setLoading(false);
    }
  }, [jwt]);

  const refresh = useCallback(async () => {
    await tick();
  }, [tick]);

  useEffect(() => {
    if (!jwt) {
      setAlerts([]);
      return;
    }
    let disposed = false;

    const handleVisibility = () => {
      const visible = document.visibilityState !== "hidden";
      visibleRef.current = visible;
      if (visible && !disposed) void tick();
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
  }, [jwt, intervalMs, tick]);

  const approveAlert = useCallback(
    async (
      args: ApproveAlertArgs,
    ): Promise<{ ok: true } | { ok: false; message: string }> => {
      try {
        await apiFetch("/api/auth/verify-otp", {
          method: "POST",
          body: {
            email: args.email,
            code: args.code,
            purpose: "new_device",
          },
        });
        log.info("alerts.approve.ok");
        await tick();
        return { ok: true };
      } catch (err) {
        const message =
          err instanceof Error ? err.message : "Couldn't approve device.";
        log.warn("alerts.approve.fail", {
          error: err instanceof Error ? err.name : "unknown",
        });
        return { ok: false, message };
      }
    },
    [tick],
  );

  return {
    alerts,
    loading,
    error,
    endpointMissing,
    lastUpdatedAt,
    approveAlert,
    refresh,
  };
}

export default useAlerts;
