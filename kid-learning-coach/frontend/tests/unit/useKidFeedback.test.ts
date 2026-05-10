import { act, renderHook } from "@testing-library/react";
import { useKidFeedback } from "../../src/hooks/useKidFeedback";

function mockFetch(responses: ReadonlyArray<{ status: number; body: unknown }>) {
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

describe("useKidFeedback (Phase 9.2)", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("postStartMood POSTs to /api/chat/feedback with the kid JWT", async () => {
    const { calls } = mockFetch([
      {
        status: 200,
        body: { accepted: true, deduplicated: false, feedback_id: "f1" },
      },
    ]);
    const { result } = renderHook(() => useKidFeedback({ jwt: "jwt.kid" }));
    let resp: unknown;
    await act(async () => {
      resp = await result.current.postStartMood({ mood: "happy" });
    });
    expect(resp).toEqual({ accepted: true, deduplicated: false, feedback_id: "f1" });
    expect(calls.length).toBe(1);
    expect(calls[0].url).toMatch(/\/api\/chat\/feedback$/);
    const headers = (calls[0].init?.headers ?? {}) as Record<string, string>;
    expect(headers.Authorization).toBe("Bearer jwt.kid");
    const body = JSON.parse(String(calls[0].init?.body));
    expect(body).toEqual({ kind: "start_mood", payload: { mood: "happy" } });
  });

  it("postTurnReaction surfaces deduplicated=true from the backend", async () => {
    mockFetch([
      {
        status: 200,
        body: { accepted: true, deduplicated: true, feedback_id: "f1" },
      },
    ]);
    const { result } = renderHook(() => useKidFeedback({ jwt: "jwt.kid" }));
    let resp: unknown;
    await act(async () => {
      resp = await result.current.postTurnReaction({
        turn_id: "t1",
        reaction: "thumbs_up",
      });
    });
    expect(resp).toEqual({
      accepted: true,
      deduplicated: true,
      feedback_id: "f1",
    });
  });

  it("postEndReflection sends rating + optional note", async () => {
    const { calls } = mockFetch([
      { status: 200, body: { accepted: true, feedback_id: "f1" } },
    ]);
    const { result } = renderHook(() => useKidFeedback({ jwt: "jwt.kid" }));
    await act(async () => {
      await result.current.postEndReflection({ rating: 5, note: "learning" });
    });
    expect(calls.length).toBe(1);
    expect(JSON.parse(String(calls[0].init?.body))).toEqual({
      kind: "end_reflection",
      payload: { rating: 5, note: "learning" },
    });
  });

  it("returns null on backend failure (fire-and-forget contract)", async () => {
    mockFetch([{ status: 500, body: { detail: "boom" } }]);
    const { result } = renderHook(() => useKidFeedback({ jwt: "jwt.kid" }));
    let resp: unknown;
    await act(async () => {
      resp = await result.current.postStartMood({ mood: "tired" });
    });
    expect(resp).toBeNull();
  });

  it("no-ops with no JWT", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const { result } = renderHook(() => useKidFeedback({ jwt: undefined }));
    let resp: unknown;
    await act(async () => {
      resp = await result.current.postStartMood({ mood: "curious" });
    });
    expect(resp).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("visibility-aware: drops the request when document is hidden", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const original = Object.getOwnPropertyDescriptor(
      Document.prototype,
      "visibilityState",
    );
    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      get: () => "hidden",
    });
    try {
      const { result } = renderHook(() => useKidFeedback({ jwt: "jwt.kid" }));
      let resp: unknown;
      await act(async () => {
        resp = await result.current.postEndReflection({ rating: 4 });
      });
      expect(resp).toBeNull();
      expect(fetchMock).not.toHaveBeenCalled();
    } finally {
      if (original) {
        Object.defineProperty(document, "visibilityState", original);
      } else {
        Object.defineProperty(document, "visibilityState", {
          configurable: true,
          value: "visible",
        });
      }
    }
  });

  it("uses the latest JWT (ref-based) after a session-extension rotation", async () => {
    const { calls } = mockFetch([
      { status: 200, body: { accepted: true } },
      { status: 200, body: { accepted: true } },
    ]);
    const { result, rerender } = renderHook(
      ({ jwt }) => useKidFeedback({ jwt }),
      { initialProps: { jwt: "jwt.old" } },
    );
    await act(async () => {
      await result.current.postStartMood({ mood: "happy" });
    });
    rerender({ jwt: "jwt.NEW" });
    await act(async () => {
      await result.current.postTurnReaction({
        turn_id: "t1",
        reaction: "loved_it",
      });
    });
    expect(calls).toHaveLength(2);
    expect(
      (calls[0].init?.headers as Record<string, string>).Authorization,
    ).toBe("Bearer jwt.old");
    expect(
      (calls[1].init?.headers as Record<string, string>).Authorization,
    ).toBe("Bearer jwt.NEW");
  });
});
