import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import KillSwitch from "../../src/components/Dashboard/KillSwitch";

describe("KillSwitch", () => {
  it("does not fire onKill until the parent confirms", async () => {
    const onKill = vi.fn().mockResolvedValue(undefined);
    const user = userEvent.setup();
    render(<KillSwitch childSessionId="cs-1" onKill={onKill} />);

    const trigger = screen.getByTestId("kill-switch-trigger");
    expect(trigger).toBeEnabled();
    await user.click(trigger);

    expect(screen.getByRole("alertdialog")).toBeInTheDocument();
    expect(onKill).not.toHaveBeenCalled();

    await user.click(screen.getByTestId("kill-switch-confirm"));
    await waitFor(() => {
      expect(onKill).toHaveBeenCalledWith("cs-1");
    });
  });

  it("returns to the trigger button when the parent cancels", async () => {
    const onKill = vi.fn();
    const user = userEvent.setup();
    render(<KillSwitch childSessionId="cs-1" onKill={onKill} />);

    await user.click(screen.getByTestId("kill-switch-trigger"));
    expect(screen.getByRole("alertdialog")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /cancel/i }));
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(onKill).not.toHaveBeenCalled();
  });

  it("disables the button when no session is active", () => {
    const onKill = vi.fn();
    render(<KillSwitch childSessionId={null} onKill={onKill} />);
    expect(screen.getByTestId("kill-switch-trigger")).toBeDisabled();
  });

  it("surfaces errors from onKill inline", async () => {
    const onKill = vi.fn().mockRejectedValue(new Error("server gone"));
    const user = userEvent.setup();
    render(<KillSwitch childSessionId="cs-2" onKill={onKill} />);
    await user.click(screen.getByTestId("kill-switch-trigger"));
    await user.click(screen.getByTestId("kill-switch-confirm"));
    expect(await screen.findByRole("alert")).toHaveTextContent(/server gone/i);
  });
});
