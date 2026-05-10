import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import ParentLogin from "../../src/components/Auth/ParentLogin";

function renderLogin() {
  return render(
    <MemoryRouter initialEntries={["/parent/login"]}>
      <ParentLogin />
    </MemoryRouter>,
  );
}

describe("ParentLogin", () => {
  beforeEach(() => {
    sessionStorage.clear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("starts on the email step", () => {
    renderLogin();
    expect(
      screen.getByRole("heading", { name: /parent sign in/i }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText(/^email$/i)).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /send me a sign-in code/i }),
    ).toBeInTheDocument();
  });

  it("walks through to verify step and requires passphrase", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/auth/request-otp")) {
        return new Response(
          JSON.stringify({ sent: true, expires_in_seconds: 300 }),
          {
            status: 200,
            headers: { "content-type": "application/json" },
          },
        );
      }
      return new Response("not implemented", { status: 500 });
    });
    vi.stubGlobal("fetch", fetchMock);

    renderLogin();
    await user.type(screen.getByLabelText(/^email$/i), "parent@example.com");
    await user.click(
      screen.getByRole("button", { name: /send me a sign-in code/i }),
    );
    await waitFor(() => {
      expect(
        screen.getByRole("button", { name: /i have the code/i }),
      ).toBeInTheDocument();
    });
    await user.click(screen.getByRole("button", { name: /i have the code/i }));
    expect(screen.getByLabelText(/email code/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/^passphrase$/i)).toBeInTheDocument();

    // Submit without passphrase → friendly error.
    await user.type(screen.getByLabelText(/email code/i), "123456");
    await user.click(
      screen.getByRole("button", { name: /unlock dashboard/i }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /passphrase to unlock/i,
    );
  });
});
