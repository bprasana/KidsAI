import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import type { AdminMetrics, MetricEventsPage } from "../../src/types/admin";

// Mock the apiFetch helper. The real ApiError class is preserved so the
// hook's `instanceof ApiError` branches work as in production.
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
import AdminDashboard from "../../src/components/Admin/AdminDashboard";

const SESSION_KEY = "klc.parent.session";

const SESSION_FIXTURE = {
  jwt: "jwt-fixture",
  parentId: "parent-1",
  expiresAt: new Date(Date.now() + 60 * 60 * 1000).toISOString(),
  children: [],
};

function buildMetrics(windowDays: number): AdminMetrics {
  return {
    window_days: windowDays,
    window_start: "2025-01-01T00:00:00Z",
    window_end: "2025-01-08T00:00:00Z",
    dau: 12,
    wau: 27,
    sessions_total: 1234,
    sessions_per_day: [
      { date: "2025-01-01", count: 1 },
      { date: "2025-01-02", count: 4 },
      { date: "2025-01-03", count: 8 },
    ],
    avg_session_minutes: 8.4,
    gemini_tokens_in_total: 1000,
    gemini_tokens_out_total: 500,
    gemini_tokens_by_call_kind: [
      {
        call_kind: "chat_stream",
        input_tokens: 700,
        output_tokens: 400,
        cached_tokens: 0,
        calls: 12,
      },
    ],
    gemini_estimated_cost_usd: 0.0028,
    otp_success_rate: 0.95,
    otp_send_count: 17,
    new_device_otp_count: 3,
    error_rate: 0.0,
    error_event_count: 0,
    audit_event_count: 200,
    feedback_sentiment_summary: {
      start_mood_counts: { happy: 4, tired: 1 },
      turn_reaction_counts: { thumbs_up: 6, confused: 1 },
      end_reflection_avg_rating: 4.3,
      end_reflection_count: 3,
      total_feedback_rows: 11,
    },
  };
}

const EMPTY_EVENTS_PAGE: MetricEventsPage = {
  events: [],
  count: 0,
  has_more: false,
};

interface MockResponses {
  metrics?: (windowDays: number) => AdminMetrics | Promise<AdminMetrics>;
  metricsReject?: (windowDays: number) => Error;
  events?: MetricEventsPage;
}

function configureApiFetch(responses: MockResponses): void {
  vi.mocked(apiFetch).mockImplementation(
    (async (path: string, _opts?: unknown) => {
      void _opts;
      if (path.startsWith("/api/admin/metrics")) {
        const m = path.match(/window_days=(\d+)/);
        const wd = m ? Number(m[1]) : 7;
        if (responses.metricsReject) {
          throw responses.metricsReject(wd);
        }
        if (responses.metrics) {
          return responses.metrics(wd);
        }
        return buildMetrics(wd);
      }
      if (path.startsWith("/api/admin/events")) {
        return responses.events ?? EMPTY_EVENTS_PAGE;
      }
      throw new Error(`unexpected path: ${path}`);
    }) as unknown as typeof apiFetch,
  );
}

function renderAdmin() {
  return render(
    <MemoryRouter initialEntries={["/admin"]}>
      <Routes>
        <Route path="/admin" element={<AdminDashboard />} />
        <Route path="/parent/login" element={<div>Login Page</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("AdminDashboard", () => {
  beforeEach(() => {
    sessionStorage.clear();
    sessionStorage.setItem(SESSION_KEY, JSON.stringify(SESSION_FIXTURE));
    vi.clearAllMocks();
  });

  afterEach(() => {
    sessionStorage.clear();
  });

  it("renders the 7d view with formatted KPI numbers", async () => {
    configureApiFetch({});
    renderAdmin();

    // DAU/WAU card
    const dauCard = await screen.findByTestId("admin-card-dau");
    expect(within(dauCard).getByText("12")).toBeInTheDocument();
    expect(within(dauCard).getByText(/27/)).toBeInTheDocument();

    // Sessions card formats with comma separators.
    const sessionsCard = await screen.findByTestId("admin-card-sessions");
    expect(within(sessionsCard).getByText(/1,234/)).toBeInTheDocument();

    // Cost card formats with 4 decimals for sub-cent values.
    const costCard = await screen.findByTestId("admin-card-cost");
    expect(within(costCard).getByText(/\$0\.0028/)).toBeInTheDocument();

    // Window 7d toggle is selected by default.
    const w7 = screen.getByTestId("admin-window-7d");
    expect(w7).toHaveAttribute("aria-selected", "true");
  });

  it("switches from 7d to 30d and refetches with window_days=30", async () => {
    configureApiFetch({});
    const user = userEvent.setup();
    renderAdmin();
    await screen.findByTestId("admin-card-dau");

    await user.click(screen.getByTestId("admin-window-30d"));

    await waitFor(() => {
      const calls = vi.mocked(apiFetch).mock.calls.map((c) => c[0]);
      expect(
        calls.some(
          (p) => typeof p === "string" && p.includes("window_days=30"),
        ),
      ).toBe(true);
    });
    expect(screen.getByTestId("admin-window-30d")).toHaveAttribute(
      "aria-selected",
      "true",
    );
  });

  it("renders the 403 access-denied banner when the API returns forbidden", async () => {
    configureApiFetch({
      metricsReject: () => new ApiError("admin_only", 403, null),
    });
    renderAdmin();

    expect(
      await screen.findByText(/Access denied/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/ADMIN_PARENT_IDS/),
    ).toBeInTheDocument();
    // No KPI cards should render.
    expect(screen.queryByTestId("admin-card-dau")).not.toBeInTheDocument();
  });

  it("Refresh button triggers an additional fetch", async () => {
    configureApiFetch({});
    const user = userEvent.setup();
    renderAdmin();
    await screen.findByTestId("admin-card-dau");

    const beforeMetrics = vi
      .mocked(apiFetch)
      .mock.calls.filter(
        (c) => typeof c[0] === "string" && c[0].startsWith("/api/admin/metrics"),
      ).length;

    await user.click(screen.getByTestId("admin-refresh"));

    await waitFor(() => {
      const after = vi
        .mocked(apiFetch)
        .mock.calls.filter(
          (c) =>
            typeof c[0] === "string" && c[0].startsWith("/api/admin/metrics"),
        ).length;
      expect(after).toBeGreaterThan(beforeMetrics);
    });
  });

  it("redirects to /parent/login when there is no parent session", async () => {
    sessionStorage.clear();
    configureApiFetch({});
    renderAdmin();
    expect(await screen.findByText(/Login Page/i)).toBeInTheDocument();
  });
});
