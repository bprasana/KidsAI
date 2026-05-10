import { act, renderHook, waitFor } from "@testing-library/react";
import { useExtendSession } from "../../src/hooks/useExtendSession";
import type { SessionInfo } from "../../src/types/chat";

const baseSession: SessionInfo = {
  childSessionId: "cs_1",
  jwt: "jwt.original",
  wsUrl: "wss://test.example/ws",
  endsAt: Date.now() + 60_000,
};

function mockFetchSequence(
  responses: ReadonlyArray<{ status: number; body: unknown }>,
) {
  let i = 0;
  const calls: Array<{ url: string; init?: RequestInit }> = [];
  const fetchMock = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ url: String(url), init });
    const r = responses[Math.min(i, responses.length - 1)];
    i += 1;
    return new Response(JSON.stringify(r.body), {
      status: r.status,
      headers: { "content-type": "application/json" },
    }) as unknown as Response;
  });
  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, calls };
}

describe("useExtendSession (Phase 9.2)", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("happy path: POSTs minutes, fires onUpdate with new jwt + endsAt + extendedCount", async () => {
    const newEndsIso = new Date(Date.now() + 20 * 60 * 1000).toISOString();
    mockFetchSequence([
      {
        status: 200,
        body: {
          ends_at: newEndsIso,
          extended_count: 1,
          jwt: "jwt.NEW",
          minutes_added: 15,
          history: [
            {
              at: new Date().toISOString(),
              minutes: 15,
              requester: "child",
            },
          ],
        },
      },
    ]);
    const onUpdate = vi.fn();
    const { result } = renderHook(() =>
      useExtendSession({ session: baseSession, onUpdate }),
    );
    await act(async () => {
      const resp = await result.current.requestExtension(15);
      expect(resp).not.toBeNull();
      expect(resp?.minutes_added).toBe(15);
    });
    expect(onUpdate).toHaveBeenCalledTimes(1);
    const arg = onUpdate.mock.calls[0][0] as {
      jwt: string;
      endsAt: number;
      extendedCount: number;
    };
    expect(arg.jwt).toBe("jwt.NEW");
    expect(arg.extendedCount).toBe(1);
    expect(arg.endsAt).toBe(Date.parse(newEndsIso));
    expect(result.current.error).toBeNull();
    expect(result.current.lastResult?.minutes_added).toBe(15);
    expect(result.current.pending).toBe(false);
  });

  it("400 cap reached → error.capReached=true and onUpdate not called", async () => {
    mockFetchSequence([
      {
        status: 400,
        body: { detail: "Maximum 3 extensions per session." },
      },
    ]);
    const onUpdate = vi.fn();
    const { result } = renderHook(() =>
      useExtendSession({ session: baseSession, onUpdate }),
    );
    await act(async () => {
      const resp = await result.current.requestExtension(15);
      expect(resp).toBeNull();
    });
    expect(onUpdate).not.toHaveBeenCalled();
    await waitFor(() => {
      expect(result.current.error?.capReached).toBe(true);
      expect(result.current.error?.status).toBe(400);
    });
  });

  it("410 expired → error.expired=true and onUpdate not called", async () => {
    mockFetchSequence([
      {
        status: 410,
        body: { detail: "Session already ended." },
      },
    ]);
    const onUpdate = vi.fn();
    const { result } = renderHook(() =>
      useExtendSession({ session: baseSession, onUpdate }),
    );
    await act(async () => {
      const resp = await result.current.requestExtension(15);
      expect(resp).toBeNull();
    });
    expect(onUpdate).not.toHaveBeenCalled();
    await waitFor(() => {
      expect(result.current.error?.expired).toBe(true);
      expect(result.current.error?.status).toBe(410);
    });
  });

  it("does nothing when session is undefined", async () => {
    mockFetchSequence([{ status: 200, body: {} }]);
    const onUpdate = vi.fn();
    const { result } = renderHook(() =>
      useExtendSession({ session: undefined, onUpdate }),
    );
    await act(async () => {
      const resp = await result.current.requestExtension(15);
      expect(resp).toBeNull();
    });
    expect(onUpdate).not.toHaveBeenCalled();
  });

  it("dedupes back-to-back calls via inflight ref", async () => {
    let resolveFirst!: (resp: Response) => void;
    const firstP = new Promise<Response>((resolve) => {
      resolveFirst = resolve;
    });
    let calls = 0;
    const fetchMock = vi.fn(async () => {
      calls += 1;
      return firstP;
    });
    vi.stubGlobal("fetch", fetchMock);
    const onUpdate = vi.fn();
    const { result } = renderHook(() =>
      useExtendSession({ session: baseSession, onUpdate }),
    );
    let firstPromise!: Promise<unknown>;
    let secondPromise!: Promise<unknown>;
    act(() => {
      firstPromise = result.current.requestExtension(15);
      secondPromise = result.current.requestExtension(15);
    });
    // Second call must short-circuit (returns null) BEFORE the first
    // resolves — the inflight gate protects against the Strict-Mode-like
    // double effect run.
    await expect(secondPromise).resolves.toBeNull();
    resolveFirst(
      new Response(
        JSON.stringify({
          ends_at: new Date(Date.now() + 20 * 60 * 1000).toISOString(),
          extended_count: 1,
          jwt: "jwt.NEW",
          minutes_added: 15,
          history: [],
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      ),
    );
    await act(async () => {
      await firstPromise;
    });
    expect(calls).toBe(1);
    expect(onUpdate).toHaveBeenCalledTimes(1);
  });

  it("supports numeric ends_at (epoch seconds) in the response", async () => {
    const futureSec = Math.floor((Date.now() + 20 * 60 * 1000) / 1000);
    mockFetchSequence([
      {
        status: 200,
        body: {
          ends_at: futureSec,
          extended_count: 2,
          jwt: "jwt.NEW2",
          minutes_added: 30,
          history: [],
        },
      },
    ]);
    const onUpdate = vi.fn();
    const { result } = renderHook(() =>
      useExtendSession({ session: baseSession, onUpdate }),
    );
    await act(async () => {
      await result.current.requestExtension(30);
    });
    const arg = onUpdate.mock.calls[0][0] as { endsAt: number };
    expect(arg.endsAt).toBe(futureSec * 1000);
  });
});
