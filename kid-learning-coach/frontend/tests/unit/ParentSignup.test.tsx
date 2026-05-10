import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import ParentSignup from "../../src/components/Auth/ParentSignup";

function renderSignup() {
  return render(
    <MemoryRouter initialEntries={["/parent/signup"]}>
      <ParentSignup />
    </MemoryRouter>,
  );
}

describe("ParentSignup", () => {
  it("renders the 3-step wizard with step 1 active", () => {
    renderSignup();
    expect(screen.getByRole("heading", { name: /create your parent account/i })).toBeInTheDocument();
    const steps = screen.getByLabelText(/signup progress/i);
    expect(steps).toBeInTheDocument();
    const items = steps.querySelectorAll("li");
    expect(items.length).toBe(3);
    expect(items[0]).toHaveAttribute("data-active", "true");
    expect(items[1]).toHaveAttribute("data-active", "false");
    expect(items[2]).toHaveAttribute("data-active", "false");
  });

  it("requires the acknowledgement checkbox", async () => {
    const user = userEvent.setup();
    renderSignup();
    await user.type(screen.getByLabelText(/^email$/i), "parent@example.com");
    await user.type(screen.getByTestId("passphrase"), "supersecret-12chars");
    await user.type(
      screen.getByTestId("passphrase-confirm"),
      "supersecret-12chars",
    );
    await user.click(screen.getByRole("button", { name: /create account/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /acknowledge the recovery warning/i,
    );
  });

  it("shows an error when the passphrases don't match", async () => {
    const user = userEvent.setup();
    renderSignup();
    await user.type(screen.getByLabelText(/^email$/i), "parent@example.com");
    await user.type(screen.getByTestId("passphrase"), "supersecret-12chars");
    await user.type(
      screen.getByTestId("passphrase-confirm"),
      "different-12chars",
    );
    await user.click(screen.getByTestId("ack-checkbox"));
    await user.click(screen.getByRole("button", { name: /create account/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /passphrases don't match/i,
    );
  });

  it("rejects passphrases shorter than 12 characters", async () => {
    const user = userEvent.setup();
    renderSignup();
    await user.type(screen.getByLabelText(/^email$/i), "parent@example.com");
    await user.type(screen.getByTestId("passphrase"), "short");
    await user.type(screen.getByTestId("passphrase-confirm"), "short");
    await user.click(screen.getByTestId("ack-checkbox"));
    await user.click(screen.getByRole("button", { name: /create account/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /at least 12 characters/i,
    );
  });
});
