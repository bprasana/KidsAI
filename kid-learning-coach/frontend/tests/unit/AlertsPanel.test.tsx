import { describe, expect, it, vi, afterEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import AlertsPanel from "../../src/components/Dashboard/AlertsPanel";

interface MockCall {
  url: string;
  method?: string;
  body?: unknown;
}

function makeFetchMock(handler: (call: MockCall) => Response) {
  const calls: MockCall[] = [];
  const fn = vi.fn(async (url: string, init?: RequestInit) => {
    let parsedBody: unknown = undefined;
    if (init?.body && typeof init.body === "string") {
      try {
        parsedBody = JSON.parse(init.body);
      } catch {
        parsedBody = init.body;
      }
    }
    const call: MockCall = {
      url,
      method: init?.method,
      body: parsedBody,
    };
    calls.push(call);
    return handler(call);
  });
  (globalThis as { fetch?: typeof fetch }).fetch = fn as unknown as typeof fetch;
  return { fn, calls };
}

const ALERT = {
  kind: "new_device",
  child_id: "child-1",
  child_nickname_hint: "Sparky",
  device_id_hash: "dev-abcd",
  otp_sent_at: new Date().toISOString(),
};

describe("AlertsPanel", () => {
  afterEach(() => {
    delete (globalThis as { fetch?: typeof fetch }).fetch;
  });

  it("approves a pending device by POSTing /api/auth/verify-otp with new_device purpose", async () => {
    const user = userEvent.setup();
    const { calls } = makeFetchMock((call) => {
      if (call.url.endsWith("/api/dashboard/alerts")) {
        return new Response(JSON.stringify({ alerts: [ALERT] }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      if (call.url.endsWith("/api/auth/verify-otp")) {
        return new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      return new Response(null, { status: 404 });
    });

    render(
      <AlertsPanel jwt="jwt.value" parentEmail="parent@example.com" />,
    );

    await waitFor(() => {
      expect(
        screen.getByTestId("parent-alert-dev-abcd"),
      ).toBeInTheDocument();
    });

    const input = screen.getByTestId(
      "parent-alert-otp-input-dev-abcd",
    ) as HTMLInputElement;
    await user.type(input, "123456");
    await user.click(screen.getByTestId("parent-alert-approve-dev-abcd"));

    await waitFor(() => {
      const verifyCall = calls.find((c) =>
        c.url.endsWith("/api/auth/verify-otp"),
      );
      expect(verifyCall).toBeTruthy();
      expect(verifyCall?.method).toBe("POST");
      expect(verifyCall?.body).toEqual({
        email: "parent@example.com",
        code: "123456",
        purpose: "new_device",
      });
    });
  });

  it("surfaces the backend error message on failed approval", async () => {
    const user = userEvent.setup();
    makeFetchMock((call) => {
      if (call.url.endsWith("/api/dashboard/alerts")) {
        return new Response(JSON.stringify({ alerts: [ALERT] }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      if (call.url.endsWith("/api/auth/verify-otp")) {
        return new Response(
          JSON.stringify({ message: "OTP code didn't match." }),
          {
            status: 400,
            headers: { "content-type": "application/json" },
          },
        );
      }
      return new Response(null, { status: 404 });
    });

    render(
      <AlertsPanel jwt="jwt.value" parentEmail="parent@example.com" />,
    );
    await waitFor(() =>
      expect(screen.getByTestId("parent-alert-dev-abcd")).toBeInTheDocument(),
    );
    await user.type(
      screen.getByTestId("parent-alert-otp-input-dev-abcd"),
      "000000",
    );
    await user.click(screen.getByTestId("parent-alert-approve-dev-abcd"));
    expect(
      await screen.findByText(/OTP code didn't match/i),
    ).toBeInTheDocument();
  });

  it("renders the empty state with a manual OTP fallback when /alerts 404s", async () => {
    makeFetchMock((call) => {
      if (call.url.endsWith("/api/dashboard/alerts")) {
        return new Response(null, { status: 404 });
      }
      return new Response(null, { status: 404 });
    });
    render(<AlertsPanel jwt="jwt.value" parentEmail="parent@example.com" />);
    await waitFor(() => {
      expect(
        screen.getByText(/dashboard\/alerts/i),
      ).toBeInTheDocument();
    });
    // When the endpoint is missing the "No pending approvals" empty state
    // is hidden; instead the user gets the backend-gap notice + can fall
    // back to the manual OTP form.
    expect(
      screen.queryByText(/No pending approvals/i),
    ).not.toBeInTheDocument();
  });
});
