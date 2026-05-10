import { render, screen } from "@testing-library/react";
import TypingIndicator from "../../src/components/Chat/TypingIndicator";

describe("TypingIndicator", () => {
  it("renders three animated dots", () => {
    const { container } = render(<TypingIndicator />);
    const dots = container.querySelectorAll("[aria-hidden='true'] > span");
    expect(dots.length).toBe(3);
  });

  it("has aria-live for assistive tech", () => {
    render(<TypingIndicator />);
    const indicator = screen.getByTestId("typing-indicator");
    expect(indicator).toHaveAttribute("aria-live", "polite");
    expect(indicator).toHaveAttribute("role", "status");
    expect(indicator).toHaveTextContent(/thinking/i);
  });

  it("supports custom label", () => {
    render(<TypingIndicator label="Buddy is reading…" />);
    expect(screen.getByText("Buddy is reading…")).toBeInTheDocument();
  });
});
