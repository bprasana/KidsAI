import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import Settings from "../../src/components/Dashboard/Settings";
import type { AuthedFetch, ChildSummary } from "../../src/hooks/useAuth";

const CHILD: ChildSummary = {
  id: "child-1",
  nickname_hint: "Sparky",
  link_url: "https://example.com/kid/abc",
  session_minutes: 30,
  active_hours_start: 8,
  active_hours_end: 19,
  has_active_grant: true,
  grant_expires_at: null,
  wrapped_child_key_mk: "AAAA",
  wrapped_child_key_mk_nonce: "AAAAAAAAAAAAAAAA",
  max_extensions_per_session: null,
  allow_kid_extension_without_otp: true,
};

describe("Settings", () => {
  it("changes the session length dropdown value", async () => {
    const user = userEvent.setup();
    const authedFetch = vi.fn(async () => undefined) as unknown as AuthedFetch;
    render(<Settings child={CHILD} authedFetch={authedFetch} />);
    const select = screen.getByTestId(
      "parent-settings-child-1-session-minutes",
    ) as HTMLSelectElement;
    expect(select.value).toBe("30");
    await user.selectOptions(select, "45");
    expect(select.value).toBe("45");
  });

  it("rejects invalid active hours", async () => {
    const user = userEvent.setup();
    const authedFetch = vi.fn(async () => undefined) as unknown as AuthedFetch;
    render(<Settings child={CHILD} authedFetch={authedFetch} />);
    await user.selectOptions(
      screen.getByTestId("parent-settings-child-1-active-hours-end"),
      "5",
    );
    await user.click(
      screen.getByTestId("parent-settings-child-1-save"),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /must be later than start/i,
    );
  });

  it("calls authedFetch on submit and surfaces an endpoint-missing notice on 404", async () => {
    const user = userEvent.setup();
    const authedFetch = vi.fn(async () => {
      throw new Error("Request failed (404)");
    }) as unknown as AuthedFetch;
    const onSaved = vi.fn();
    render(
      <Settings child={CHILD} authedFetch={authedFetch} onSaved={onSaved} />,
    );
    await user.click(screen.getByTestId("parent-settings-child-1-save"));
    expect(await screen.findByRole("status")).toHaveTextContent(/endpoint/i);
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("re-reads /api/parent/children after PATCH and reports server-confirmed values", async () => {
    const user = userEvent.setup();
    const calls: { path: string; method?: string; body?: unknown }[] = [];
    const authedFetch = vi.fn(
      async (path: string, opts?: { method?: string; body?: unknown }) => {
        calls.push({ path, method: opts?.method, body: opts?.body });
        if (
          path === "/api/parent/children/child-1" &&
          opts?.method === "PATCH"
        ) {
          return undefined;
        }
        if (
          path === "/api/parent/children" &&
          (!opts || opts.method === undefined)
        ) {
          return [
            {
              ...CHILD,
              session_minutes: 45,
              active_hours_start: 8,
              active_hours_end: 19,
              max_extensions_per_session: 3,
              allow_kid_extension_without_otp: true,
            },
          ];
        }
        throw new Error(`unexpected: ${path}`);
      },
    ) as unknown as AuthedFetch;

    const onSaved = vi.fn();
    const onToast = vi.fn();
    render(
      <Settings
        child={CHILD}
        authedFetch={authedFetch}
        onSaved={onSaved}
        onToast={onToast}
      />,
    );
    await user.selectOptions(
      screen.getByTestId("parent-settings-child-1-session-minutes"),
      "45",
    );
    await user.click(screen.getByTestId("parent-settings-child-1-save"));
    await waitFor(() => {
      expect(onSaved).toHaveBeenCalledTimes(1);
    });
    const updated = onSaved.mock.calls[0][0] as ChildSummary;
    expect(updated.session_minutes).toBe(45);
    // PATCH then GET — verifies the audit fix.
    expect(
      calls.some(
        (c) =>
          c.path === "/api/parent/children/child-1" && c.method === "PATCH",
      ),
    ).toBe(true);
    expect(
      calls.some(
        (c) => c.path === "/api/parent/children" && c.method === undefined,
      ),
    ).toBe(true);
    expect(onToast).toHaveBeenCalledWith("Settings saved.");
  });

  it("shows a persistence-warning banner if the server didn't echo the change", async () => {
    const user = userEvent.setup();
    const authedFetch = vi.fn(
      async (path: string, opts?: { method?: string }) => {
        if (
          path === "/api/parent/children/child-1" &&
          opts?.method === "PATCH"
        ) {
          return undefined;
        }
        if (
          path === "/api/parent/children" &&
          (!opts || opts.method === undefined)
        ) {
          // Backend silently dropped our change — reflect the OLD value.
          return [{ ...CHILD }];
        }
        throw new Error(`unexpected: ${path}`);
      },
    ) as unknown as AuthedFetch;
    render(<Settings child={CHILD} authedFetch={authedFetch} />);
    await user.selectOptions(
      screen.getByTestId("parent-settings-child-1-session-minutes"),
      "45",
    );
    await user.click(screen.getByTestId("parent-settings-child-1-save"));
    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent(
        /didn't echo them back/i,
      );
    });
  });

  it("Phase 9.2 — the max-extensions and allow-extension controls are enabled and editable", () => {
    const authedFetch = vi.fn(async () => undefined) as unknown as AuthedFetch;
    render(<Settings child={CHILD} authedFetch={authedFetch} />);
    const maxInput = screen.getByTestId(
      "parent-settings-child-1-max-extensions",
    ) as HTMLInputElement;
    const allowCheckbox = screen.getByTestId(
      "parent-settings-child-1-allow-extension-no-otp",
    ) as HTMLInputElement;
    // Phase 9.2 BE gap B closed — both controls must be live now.
    expect(maxInput).not.toBeDisabled();
    expect(allowCheckbox).not.toBeDisabled();
    // ``null`` on the wire (== inherit global) seeds the input with the
    // global default of 3 so the parent can see what the kid is using.
    expect(maxInput.value).toBe("3");
    expect(allowCheckbox.checked).toBe(true);
  });

  it("PATCH body includes max_extensions_per_session and allow_kid_extension_without_otp when changed", async () => {
    const user = userEvent.setup();
    const calls: { path: string; method?: string; body?: unknown }[] = [];
    const authedFetch = vi.fn(
      async (path: string, opts?: { method?: string; body?: unknown }) => {
        calls.push({ path, method: opts?.method, body: opts?.body });
        if (
          path === "/api/parent/children/child-1" &&
          opts?.method === "PATCH"
        ) {
          return undefined;
        }
        if (
          path === "/api/parent/children" &&
          (!opts || opts.method === undefined)
        ) {
          return [
            {
              ...CHILD,
              max_extensions_per_session: 1,
              allow_kid_extension_without_otp: false,
            },
          ];
        }
        throw new Error(`unexpected: ${path}`);
      },
    ) as unknown as AuthedFetch;

    const onSaved = vi.fn();
    render(
      <Settings child={CHILD} authedFetch={authedFetch} onSaved={onSaved} />,
    );
    const maxInput = screen.getByTestId(
      "parent-settings-child-1-max-extensions",
    );
    await user.clear(maxInput);
    await user.type(maxInput, "1");
    await user.click(
      screen.getByTestId("parent-settings-child-1-allow-extension-no-otp"),
    );
    await user.click(screen.getByTestId("parent-settings-child-1-save"));
    await waitFor(() => {
      expect(onSaved).toHaveBeenCalledTimes(1);
    });

    const patchCall = calls.find(
      (c) =>
        c.path === "/api/parent/children/child-1" && c.method === "PATCH",
    );
    expect(patchCall).toBeDefined();
    const body = patchCall!.body as Record<string, unknown>;
    expect(body.max_extensions_per_session).toBe(1);
    expect(body.allow_kid_extension_without_otp).toBe(false);

    // Re-read populated the SaveCallback with the server-echoed values.
    const updated = onSaved.mock.calls[0][0] as ChildSummary;
    expect(updated.max_extensions_per_session).toBe(1);
    expect(updated.allow_kid_extension_without_otp).toBe(false);
  });

  it("rejects an out-of-range max_extensions value before sending PATCH", async () => {
    const user = userEvent.setup();
    const authedFetch = vi.fn(async () => undefined) as unknown as AuthedFetch;
    render(<Settings child={CHILD} authedFetch={authedFetch} />);
    const maxInput = screen.getByTestId(
      "parent-settings-child-1-max-extensions",
    );
    await user.clear(maxInput);
    await user.type(maxInput, "9");
    await user.click(screen.getByTestId("parent-settings-child-1-save"));
    expect(await screen.findByRole("alert")).toHaveTextContent(/0 and 6/i);
    expect(authedFetch).not.toHaveBeenCalled();
  });
});
