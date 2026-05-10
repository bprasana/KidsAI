import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import KidAccessGrants, {
  type GrantRow,
} from "../../src/components/Dashboard/KidAccessGrants";

const MOCK_GRANTS: GrantRow[] = [
  {
    grant_id: "g-1",
    child_id: "child-a",
    issued_at: "2026-01-01T00:00:00Z",
    expires_at: "2099-01-01T00:00:00Z",
    revoked_at: null,
  },
  {
    grant_id: "g-other",
    child_id: "child-b",
    issued_at: "2026-01-01T00:00:00Z",
    expires_at: "2099-01-01T00:00:00Z",
    revoked_at: null,
  },
];

import type { AuthedFetch, AuthedFetchOptions } from "../../src/hooks/useAuth";

describe("KidAccessGrants", () => {
  it("renders only grants for the requested child and revokes via API", async () => {
    const user = userEvent.setup();
    const calls: { path: string; options?: AuthedFetchOptions }[] = [];
    const authedFetch = vi.fn(
      async (path: string, options?: AuthedFetchOptions) => {
        calls.push({ path, options });
        if (
          path === "/api/auth/grants" &&
          (!options || options.method === undefined)
        ) {
          return MOCK_GRANTS;
        }
        if (
          path.startsWith("/api/auth/grants/") &&
          options?.method === "DELETE"
        ) {
          return undefined;
        }
        throw new Error(`unexpected call: ${path}`);
      },
    ) as unknown as AuthedFetch;

    render(
      <KidAccessGrants
        childId="child-a"
        wrappedCk={null}
        authedFetch={authedFetch}
      />,
    );

    await waitFor(() => {
      expect(screen.getByTestId("parent-revoke-grant-g-1")).toBeInTheDocument();
    });
    expect(
      screen.queryByTestId("parent-revoke-grant-g-other"),
    ).not.toBeInTheDocument();

    await user.click(screen.getByTestId("parent-revoke-grant-g-1"));
    await waitFor(() => {
      expect(
        calls.some(
          (c) =>
            c.path === "/api/auth/grants/g-1" &&
            c.options?.method === "DELETE",
        ),
      ).toBe(true);
    });
  });

  it("opens the issue-grant modal", async () => {
    const user = userEvent.setup();
    const authedFetch = vi.fn(async () => []) as unknown as AuthedFetch;
    render(
      <KidAccessGrants
        childId="child-a"
        wrappedCk={null}
        authedFetch={authedFetch}
      />,
    );
    await waitFor(() => {
      expect(
        screen.getByTestId("parent-issue-grant-child-a"),
      ).toBeInTheDocument();
    });
    await user.click(screen.getByTestId("parent-issue-grant-child-a"));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByLabelText(/grant duration in days/i)).toBeInTheDocument();
  });
});
