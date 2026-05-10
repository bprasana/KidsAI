import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import RecentSessions from "../../src/components/Dashboard/RecentSessions";
import type {
  LiveSessionInfo,
  SessionSummary,
} from "../../src/types/dashboard";

interface FetchCall {
  url: string;
  init?: RequestInit;
}

function mockFetch(handler: (url: string) => unknown) {
  const calls: FetchCall[] = [];
  const fetchFn = vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, init });
    const result = handler(url);
    if (result instanceof Error) throw result;
    return new Response(JSON.stringify(result), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  });
  (globalThis as { fetch?: typeof fetch }).fetch =
    fetchFn as unknown as typeof fetch;
  return { fetchFn, calls };
}

const NOW = new Date("2026-05-09T12:00:00Z").getTime();

const ACTIVE_SESSION: SessionSummary = {
  child_session_id: "cs-active",
  started_at: new Date(NOW - 5 * 60_000).toISOString(),
  ended_at: null,
  ends_at: new Date(NOW + 25 * 60_000).toISOString(),
  end_reason: null,
  duration_minutes: 5,
  has_compiled_report: false,
  extended_count: 1,
};

const EXPIRED_NO_END: SessionSummary = {
  child_session_id: "cs-expired",
  started_at: new Date(NOW - 90 * 60_000).toISOString(),
  ended_at: null, // janitor hasn't run yet but ends_at < now
  ends_at: new Date(NOW - 30 * 60_000).toISOString(),
  end_reason: null,
  duration_minutes: 60,
  has_compiled_report: true,
};

const ENDED: SessionSummary = {
  child_session_id: "cs-ended",
  started_at: new Date(NOW - 24 * 60 * 60_000).toISOString(),
  ended_at: new Date(NOW - 24 * 60 * 60_000 + 30 * 60_000).toISOString(),
  end_reason: "time_up",
  duration_minutes: 30,
  has_compiled_report: true,
};

const LIVE_SESSION: LiveSessionInfo = {
  child_session_id: "cs-active",
  child_id: "child-x",
  started_at: ACTIVE_SESSION.started_at,
  ends_at: ACTIVE_SESSION.ends_at!,
  is_active: true,
  has_open_ws: true,
  extended_count: 1,
};

describe("RecentSessions", () => {
  let dateNowSpy: ReturnType<typeof vi.spyOn> | null = null;
  beforeEach(() => {
    dateNowSpy = vi.spyOn(Date, "now").mockReturnValue(NOW);
  });
  afterEach(() => {
    dateNowSpy?.mockRestore();
    delete (globalThis as { fetch?: typeof fetch }).fetch;
  });

  it("marks only sessions with has_open_ws + ends_at>now + ended_at===null as live", async () => {
    mockFetch(() => [ACTIVE_SESSION, EXPIRED_NO_END, ENDED]);
    render(
      <RecentSessions
        childId="child-x"
        jwt="jwt.value"
        liveSessions={[LIVE_SESSION]}
      />,
    );

    await waitFor(() => {
      expect(
        screen.getByTestId("parent-recent-sessions-child-x"),
      ).toBeInTheDocument();
    });
    await waitFor(() => {
      expect(
        screen.getByTestId("parent-session-row-cs-active"),
      ).toBeInTheDocument();
    });

    // ACTIVE — should be live.
    expect(
      screen.getByTestId("parent-session-row-cs-active"),
    ).toHaveAttribute("data-session-live", "true");
    expect(
      screen.getByTestId("parent-session-live-badge-cs-active"),
    ).toBeInTheDocument();

    // EXPIRED — backend says no live row exists (we did not include it in
    // liveSessions), so even though ended_at is null the client must NOT
    // mark it as live.
    expect(
      screen.getByTestId("parent-session-row-cs-expired"),
    ).toHaveAttribute("data-session-live", "false");
    expect(
      screen.queryByTestId("parent-session-live-badge-cs-expired"),
    ).toBeNull();

    // ENDED — has ended_at — must NOT be live.
    expect(screen.getByTestId("parent-session-row-cs-ended")).toHaveAttribute(
      "data-session-live",
      "false",
    );
  });

  it("treats has_open_ws=false as offline even when /sessions row says active", async () => {
    mockFetch(() => [ACTIVE_SESSION]);
    const liveOffline: LiveSessionInfo = { ...LIVE_SESSION, has_open_ws: false };
    render(
      <RecentSessions
        childId="child-x"
        jwt="jwt.value"
        liveSessions={[liveOffline]}
      />,
    );
    await waitFor(() => {
      expect(
        screen.getByTestId("parent-session-row-cs-active"),
      ).toBeInTheDocument();
    });
    expect(screen.getByTestId("parent-session-row-cs-active")).toHaveAttribute(
      "data-session-live",
      "false",
    );
  });

  it("renders an empty state when there are no sessions", async () => {
    mockFetch(() => []);
    render(
      <RecentSessions
        childId="child-y"
        jwt="jwt.value"
        liveSessions={[]}
      />,
    );
    await waitFor(() => {
      expect(screen.getByText(/No sessions yet/i)).toBeInTheDocument();
    });
  });
});
