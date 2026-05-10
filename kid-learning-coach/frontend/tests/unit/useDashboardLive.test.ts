import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { renderHook, act } from "@testing-library/react";
import { useDashboardLive } from "../../src/hooks/useDashboardLive";

interface FetchCall {
  url: string;
  signalAborted: () => boolean;
}

function makeFetchMock(handler: (url: string) => unknown) {
  const calls: FetchCall[] = [];
  const fn = vi.fn((url: string, init?: RequestInit) => {
    return new Promise<Response>((resolve, reject) => {
      const signal = init?.signal;
      const call: FetchCall = {
        url,
        signalAborted: () => Boolean(signal?.aborted),
      };
      calls.push(call);
      const result = handler(url);
      const finish = () => {
        if (signal?.aborted) {
          const err = new Error("AbortError");
          err.name = "AbortError";
          reject(err);
          return;
        }
        if (result instanceof Error) {
          reject(result);
          return;
        }
        resolve(
          new Response(JSON.stringify(result), {
            status: 200,
            headers: { "content-type": "application/json" },
          }),
        );
      };
      // Resolve on the next microtask so an immediate abort cancels.
      setTimeout(finish, 0);
      if (signal) {
        signal.addEventListener("abort", () => {
          const err = new Error("AbortError");
          err.name = "AbortError";
          reject(err);
        });
      }
    });
  });
  (globalThis as { fetch?: typeof fetch }).fetch = fn as unknown as typeof fetch;
  return { fn, calls };
}

describe("useDashboardLive", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
    delete (globalThis as { fetch?: typeof fetch }).fetch;
  });

  it("polls at the configured cadence and updates lastUpdatedAt", async () => {
    const { calls } = makeFetchMock(() => [{ id: "row" }]);
    const { result } = renderHook(() =>
      useDashboardLive<unknown[]>({
        path: "/api/dashboard/sessions/foo",
        jwt: "jwt",
        intervalMs: 1000,
      }),
    );
    // Allow initial fetch to resolve. waitFor uses real timers; we
    // alternate advance/idle to cooperate with the fake-timer harness.
    for (let i = 0; i < 10; i += 1) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(20);
      });
      if (result.current.lastUpdatedAt !== null) break;
    }
    expect(result.current.lastUpdatedAt).not.toBeNull();
    const initialCount = calls.length;
    expect(initialCount).toBeGreaterThanOrEqual(1);

    // Advance one interval; expect another fetch.
    for (let i = 0; i < 10; i += 1) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(200);
      });
      if (calls.length > initialCount) break;
    }
    expect(calls.length).toBeGreaterThan(initialCount);
  });

  it("aborts the in-flight request on unmount", async () => {
    let pending = 0;
    let aborted = 0;
    const fn = vi.fn((_url: string, init?: RequestInit) => {
      pending += 1;
      return new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => {
          aborted += 1;
          const err = new Error("AbortError");
          err.name = "AbortError";
          reject(err);
        });
      });
    });
    (globalThis as { fetch?: typeof fetch }).fetch =
      fn as unknown as typeof fetch;

    const { unmount } = renderHook(() =>
      useDashboardLive<unknown[]>({
        path: "/api/dashboard/sessions/foo",
        jwt: "jwt",
        intervalMs: 5000,
      }),
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(pending).toBeGreaterThanOrEqual(1);
    unmount();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(aborted).toBeGreaterThanOrEqual(1);
  });

  it("pauses while document.visibilityState === 'hidden' and resumes on visibility change", async () => {
    const { calls } = makeFetchMock(() => [{ id: "row" }]);
    const original = Object.getOwnPropertyDescriptor(
      Document.prototype,
      "visibilityState",
    );
    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      get: () => "visible",
    });

    const { rerender } = renderHook<
      ReturnType<typeof useDashboardLive<unknown[]>>,
      { jwt: string | null }
    >(
      ({ jwt }) =>
        useDashboardLive<unknown[]>({
          path: "/api/dashboard/sessions/foo",
          jwt,
          intervalMs: 1000,
        }),
      { initialProps: { jwt: "jwt" } },
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    const visibleCalls = calls.length;

    // Hide the tab.
    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      get: () => "hidden",
    });
    document.dispatchEvent(new Event("visibilitychange"));

    // Advance several intervals — no new fetches because hidden.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3500);
    });
    expect(calls.length).toBe(visibleCalls);

    // Show again — fetch resumes.
    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      get: () => "visible",
    });
    document.dispatchEvent(new Event("visibilitychange"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1100);
    });
    expect(calls.length).toBeGreaterThan(visibleCalls);

    // Restore.
    if (original) {
      Object.defineProperty(Document.prototype, "visibilityState", original);
    }
    rerender({ jwt: null });
  });
});
