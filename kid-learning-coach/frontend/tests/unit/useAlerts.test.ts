import { afterEach, describe, expect, it, vi } from "vitest";
import { renderHook, act } from "@testing-library/react";
import { useAlerts } from "../../src/hooks/useAlerts";

function makeFetchMock(
  handler: (url: string, init?: RequestInit) => Response | Promise<Response>,
) {
  const calls: { url: string; method?: string; body?: unknown }[] = [];
  const fn = vi.fn(async (url: string, init?: RequestInit) => {
    let parsedBody: unknown = undefined;
    if (init?.body && typeof init.body === "string") {
      try {
        parsedBody = JSON.parse(init.body);
      } catch {
        parsedBody = init.body;
      }
    }
    calls.push({ url, method: init?.method, body: parsedBody });
    return await handler(url, init);
  });
  (globalThis as { fetch?: typeof fetch }).fetch = fn as unknown as typeof fetch;
  return { fn, calls };
}

const ALERT = {
  kind: "new_device" as const,
  child_id: "c-1",
  child_nickname_hint: null,
  device_id_hash: "dev-1",
  otp_sent_at: new Date().toISOString(),
};

async function flushMicrotasks(times = 4): Promise<void> {
  for (let i = 0; i < times; i += 1) {
    await act(async () => {
      await Promise.resolve();
    });
  }
}

describe("useAlerts", () => {
  afterEach(() => {
    delete (globalThis as { fetch?: typeof fetch }).fetch;
  });

  it("polls /api/dashboard/alerts and exposes alerts", async () => {
    const { calls } = makeFetchMock(() => {
      return new Response(JSON.stringify({ alerts: [ALERT] }), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    });
    const { result } = renderHook(() => useAlerts("jwt", 50));
    await flushMicrotasks(8);
    expect(result.current.alerts.length).toBe(1);
    const before = calls.length;
    await new Promise((r) => setTimeout(r, 120));
    await flushMicrotasks(4);
    expect(calls.length).toBeGreaterThan(before);
  });

  it("approveAlert POSTs to /api/auth/verify-otp with new_device purpose", async () => {
    const { calls } = makeFetchMock((url) => {
      if (url.endsWith("/api/dashboard/alerts")) {
        return new Response(JSON.stringify({ alerts: [ALERT] }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      if (url.endsWith("/api/auth/verify-otp")) {
        return new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      return new Response(null, { status: 404 });
    });
    const { result } = renderHook(() => useAlerts("jwt", 5_000));
    await flushMicrotasks(8);
    let approval: { ok: true } | { ok: false; message: string } | null = null;
    await act(async () => {
      approval = await result.current.approveAlert({
        email: "p@example.com",
        code: "123456",
      });
    });
    expect(approval).toEqual({ ok: true });
    const post = calls.find((c) => c.url.endsWith("/api/auth/verify-otp"));
    expect(post).toBeDefined();
    expect(post?.method).toBe("POST");
    expect(post?.body).toEqual({
      email: "p@example.com",
      code: "123456",
      purpose: "new_device",
    });
  });

  it("flags endpointMissing on 404 instead of surfacing as an error", async () => {
    makeFetchMock(() => new Response(null, { status: 404 }));
    const { result } = renderHook(() => useAlerts("jwt", 5_000));
    await flushMicrotasks(8);
    expect(result.current.endpointMissing).toBe(true);
    expect(result.current.error).toBeNull();
    expect(result.current.alerts).toEqual([]);
  });
});
