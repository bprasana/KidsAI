import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import OnboardingStep from "../../src/components/Chat/OnboardingStep";

describe("OnboardingStep", () => {
  it("renders question, progress, and options", () => {
    render(
      <OnboardingStep
        step={2}
        total={5}
        question="What grade are you in?"
        options={["1st", "2nd", "3rd"]}
        onAnswer={() => {}}
      />,
    );
    expect(screen.getByText(/Question 2 of 5/)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: /grade are you in/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "1st" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "2nd" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "3rd" })).toBeInTheDocument();
  });

  it("calls onAnswer when an option is clicked", async () => {
    const onAnswer = vi.fn();
    const user = userEvent.setup();
    render(
      <OnboardingStep
        step={1}
        total={3}
        question="Pick one"
        options={["Apple", "Banana"]}
        onAnswer={onAnswer}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Banana" }));
    expect(onAnswer).toHaveBeenCalledWith("Banana");
  });

  it("renders a free-text input when no options", async () => {
    const onAnswer = vi.fn();
    const user = userEvent.setup();
    render(
      <OnboardingStep
        step={3}
        total={5}
        question="What's your nickname?"
        onAnswer={onAnswer}
      />,
    );
    const input = screen.getByLabelText(/Your answer/i);
    await user.type(input, "Sparky");
    await user.click(screen.getByRole("button", { name: /next/i }));
    expect(onAnswer).toHaveBeenCalledWith("Sparky");
  });
});
