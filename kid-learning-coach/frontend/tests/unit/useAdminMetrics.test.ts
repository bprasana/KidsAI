import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, renderHook, waitFor } from "@testing-library/react";
import useAdminMetrics from "../../src/hooks/useAdminMetrics";
import type { AdminMetrics } from "../../src/types/admin";

// Mock the apiFetch helper so we can drive responses, abort handling and
// concurrency from the test. We re-export ApiError as the real class to keep
// the hook's `instanceof ApiError` branch working.
vi.mock("../../src/lib/api", async () => {
  const actual =
    await vi.importActual<typeof import("../../src/lib/api")>(
      "../../src/lib/api",
    );
  return {
    ...actual,
    apiFetch: vi.fn(),
  };
});

import { apiFetch, ApiError } from "../../src/lib/api";

const MOCK_METRICS: AdminMetrics = {
  window_days: 7,
  window_start: "2025-01-01T00:00:00Z",
  window_end: "2025-01-08T00:00:00Z",
  dau: 12,
  wau: 27,
  sessions_total: 99,
  sessions_per_day: [
    { date: "2025-01-01", count: 10 },
    { date: "2025-01-02", count: 12 },
    { date: "2025-01-03", count: 14 },
  ],
  avg_session_minutes: 8.4,
  gemini_tokens_in_total: 1000,
  gemini_tokens_out_total: 500,
  gemini_tokens_by_call_kind: [],
  gemini_estimated_cost_usd: 0.0028,
  otp_success_rate: 0.95,
  otp_send_count: 17,
  new_device_otp_count: 3,
  error_rate: 0.01,
  error_event_count: 2,
  audit_event_count: 200,
  feedback_sentiment_summary: {
    start_mood_counts: { happy: 4, tired: 1 },
    turn_reaction_counts: { thumbs_up: 6 },
    end_reflection_avg_rating: 4.3,
    end_reflection_count: 3,
    total_feedback_rows: 11,
  },
};

describe("useAdminMetrics", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("performs an initial fetch and stores the AdminMetrics payload", async () => {
    vi.mocked(apiFetch).mockResolvedValue(MOCK_METRICS);
    const { result } = renderHook(() =>
      useAdminMetrics({ windowDays: 7, jwt: "jwt-x", intervalMs: 60_000 }),
    );
    await waitFor(() => {
      expect(result.current.data).toEqual(MOCK_METRICS);
    });
    expect(apiFetch).toHaveBeenCalledTimes(1);
    const call = vi.mocked(apiFetch).mock.calls[0];
    expect(call[0]).toBe("/api/admin/metrics?window_days=7");
  });

  it("polls at the configured interval", async () => {
    vi.mocked(apiFetch).mockResolvedValue(MOCK_METRICS);
    vi.useFakeTimers();
    const { result, unmount } = renderHook(() =>
      useAdminMetrics({ windowDays: 7, jwt: "jwt-x", intervalMs: 1_000 }),
    );

    // Initial fetch should be queued. Drain microtasks before advancing timers.
    await vi.waitFor(() => expect(apiFetch).toHaveBeenCalledTimes(1));
    expect(result.current).toBeTruthy();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_000);
    });
    expect(apiFetch).toHaveBeenCalledTimes(2);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_000);
    });
    expect(apiFetch).toHaveBeenCalledTimes(3);

    unmount();
  });

  it("aborts the in-flight fetch on unmount", async () => {
    let captured: AbortSignal | undefined;
    vi.mocked(apiFetch).mockImplementation(((_path: string, opts?: unknown) => {
      const o = opts as { signal?: AbortSignal } | undefined;
      captured = o?.signal;
      // never resolve — simulate a slow request
      return new Promise(() => {});
    }) as unknown as typeof apiFetch);

    const { unmount } = renderHook(() =>
      useAdminMetrics({ windowDays: 7, jwt: "jwt-x", intervalMs: 60_000 }),
    );
    await vi.waitFor(() => expect(apiFetch).toHaveBeenCalledTimes(1));
    expect(captured).toBeDefined();
    expect(captured!.aborted).toBe(false);
    unmount();
    expect(captured!.aborted).toBe(true);
  });

  it("pauses scheduled polling while the document is hidden", async () => {
    vi.mocked(apiFetch).mockResolvedValue(MOCK_METRICS);
    const visibilityProp = Object.getOwnPropertyDescriptor(
      Document.prototype,
      "visibilityState",
    );
    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      get: () => "hidden",
    });
    vi.useFakeTimers();
    const { unmount } = renderHook(() =>
      useAdminMetrics({ windowDays: 7, jwt: "jwt-x", intervalMs: 1_000 }),
    );

    // Initial mount triggers an immediate fetch attempt; the hook short-circuits
    // when document is hidden, so apiFetch should never be called.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3_000);
    });
    expect(apiFetch).toHaveBeenCalledTimes(0);

    // Flip to visible and dispatch the change event — the hook should fire
    // an immediate fetch.
    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      get: () => "visible",
    });
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
      await vi.advanceTimersByTimeAsync(0);
    });
    await vi.waitFor(() => expect(apiFetch).toHaveBeenCalledTimes(1));

    unmount();

    // Restore the original descriptor so other tests aren't polluted.
    if (visibilityProp) {
      Object.defineProperty(Document.prototype, "visibilityState", visibilityProp);
    }
  });

  it("surfaces a 403 as `forbidden` and does not redirect", async () => {
    vi.mocked(apiFetch).mockRejectedValue(
      new ApiError("admin_only", 403, { detail: "admin_only" }),
    );
    const { result } = renderHook(() =>
      useAdminMetrics({ windowDays: 7, jwt: "jwt-x", intervalMs: 60_000 }),
    );
    await waitFor(() => {
      expect(result.current.forbidden).toBe(true);
    });
    expect(result.current.unauthorized).toBe(false);
  });

  it("surfaces a 401 as `unauthorized`", async () => {
    vi.mocked(apiFetch).mockRejectedValue(
      new ApiError("unauthorized", 401, null),
    );
    const { result } = renderHook(() =>
      useAdminMetrics({ windowDays: 7, jwt: "jwt-x", intervalMs: 60_000 }),
    );
    await waitFor(() => {
      expect(result.current.unauthorized).toBe(true);
    });
  });

  it("does not fetch when jwt is null", async () => {
    vi.mocked(apiFetch).mockResolvedValue(MOCK_METRICS);
    renderHook(() =>
      useAdminMetrics({ windowDays: 7, jwt: null, intervalMs: 60_000 }),
    );
    // small wait to be sure no microtask kicked off a fetch
    await new Promise((r) => setTimeout(r, 10));
    expect(apiFetch).toHaveBeenCalledTimes(0);
  });
});
