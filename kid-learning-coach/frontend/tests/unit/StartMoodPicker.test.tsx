import { fireEvent, render, screen } from "@testing-library/react";
import { StrictMode } from "react";
import StartMoodPicker from "../../src/components/Chat/StartMoodPicker";

describe("StartMoodPicker (Phase 9.2)", () => {
  it("renders the 5 mood chips + a skip link", () => {
    render(
      <StrictMode>
        <StartMoodPicker onSelect={vi.fn()} onSkip={vi.fn()} />
      </StrictMode>,
    );
    expect(screen.getByTestId("kid-start-mood-picker")).toBeInTheDocument();
    expect(screen.getByTestId("kid-start-mood-happy")).toBeInTheDocument();
    expect(screen.getByTestId("kid-start-mood-tired")).toBeInTheDocument();
    expect(screen.getByTestId("kid-start-mood-curious")).toBeInTheDocument();
    expect(screen.getByTestId("kid-start-mood-sad")).toBeInTheDocument();
    expect(screen.getByTestId("kid-start-mood-frustrated")).toBeInTheDocument();
    expect(screen.getByTestId("kid-start-mood-skip")).toBeInTheDocument();
  });

  it("calls onSelect with the chosen mood", () => {
    const onSelect = vi.fn();
    render(
      <StrictMode>
        <StartMoodPicker onSelect={onSelect} onSkip={vi.fn()} />
      </StrictMode>,
    );
    fireEvent.click(screen.getByTestId("kid-start-mood-curious"));
    expect(onSelect).toHaveBeenCalledTimes(1);
    expect(onSelect).toHaveBeenCalledWith("curious");
  });

  it("only fires onSelect once even on rapid double-tap (single-use)", () => {
    const onSelect = vi.fn();
    render(
      <StrictMode>
        <StartMoodPicker onSelect={onSelect} onSkip={vi.fn()} />
      </StrictMode>,
    );
    const btn = screen.getByTestId("kid-start-mood-happy");
    fireEvent.click(btn);
    fireEvent.click(btn);
    fireEvent.click(screen.getByTestId("kid-start-mood-tired"));
    expect(onSelect).toHaveBeenCalledTimes(1);
    expect(onSelect).toHaveBeenCalledWith("happy");
  });

  it("calls onSkip and does not call onSelect on the skip path", () => {
    const onSelect = vi.fn();
    const onSkip = vi.fn();
    render(
      <StrictMode>
        <StartMoodPicker onSelect={onSelect} onSkip={onSkip} />
      </StrictMode>,
    );
    fireEvent.click(screen.getByTestId("kid-start-mood-skip"));
    expect(onSkip).toHaveBeenCalledTimes(1);
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("ignores follow-up clicks after skip", () => {
    const onSelect = vi.fn();
    const onSkip = vi.fn();
    render(
      <StrictMode>
        <StartMoodPicker onSelect={onSelect} onSkip={onSkip} />
      </StrictMode>,
    );
    fireEvent.click(screen.getByTestId("kid-start-mood-skip"));
    fireEvent.click(screen.getByTestId("kid-start-mood-happy"));
    expect(onSelect).not.toHaveBeenCalled();
    expect(onSkip).toHaveBeenCalledTimes(1);
  });

  it("does not throw under React 18 Strict Mode", () => {
    expect(() =>
      render(
        <StrictMode>
          <StartMoodPicker onSelect={vi.fn()} onSkip={vi.fn()} />
        </StrictMode>,
      ),
    ).not.toThrow();
  });
});
