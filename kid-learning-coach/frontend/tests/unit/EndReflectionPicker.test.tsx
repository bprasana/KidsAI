import { fireEvent, render, screen } from "@testing-library/react";
import { StrictMode } from "react";
import EndReflectionPicker from "../../src/components/Chat/EndReflectionPicker";

describe("EndReflectionPicker (Phase 9.2)", () => {
  it("renders the rating step initially with 5 star buttons", () => {
    render(
      <StrictMode>
        <EndReflectionPicker onSubmit={vi.fn()} onSkip={vi.fn()} />
      </StrictMode>,
    );
    expect(screen.getByTestId("kid-end-reflection")).toBeInTheDocument();
    for (const n of [1, 2, 3, 4, 5]) {
      expect(
        screen.getByTestId(`kid-end-reflection-rating-${n}`),
      ).toBeInTheDocument();
    }
  });

  it("disables Next until a rating is chosen", () => {
    render(
      <StrictMode>
        <EndReflectionPicker onSubmit={vi.fn()} onSkip={vi.fn()} />
      </StrictMode>,
    );
    const next = screen.getByTestId("kid-end-reflection-next") as HTMLButtonElement;
    expect(next.disabled).toBe(true);
    fireEvent.click(screen.getByTestId("kid-end-reflection-rating-4"));
    expect(next.disabled).toBe(false);
  });

  it("submits {rating, note} after picking a tag", () => {
    const onSubmit = vi.fn();
    render(
      <StrictMode>
        <EndReflectionPicker onSubmit={onSubmit} onSkip={vi.fn()} />
      </StrictMode>,
    );
    fireEvent.click(screen.getByTestId("kid-end-reflection-rating-5"));
    fireEvent.click(screen.getByTestId("kid-end-reflection-next"));
    fireEvent.click(screen.getByTestId("kid-end-reflection-tag-learning"));
    fireEvent.click(screen.getByTestId("kid-end-reflection-submit"));
    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(onSubmit).toHaveBeenCalledWith({ rating: 5, note: "learning" });
  });

  it("submits {rating} only when the tag is skipped", () => {
    const onSubmit = vi.fn();
    render(
      <StrictMode>
        <EndReflectionPicker onSubmit={onSubmit} onSkip={vi.fn()} />
      </StrictMode>,
    );
    fireEvent.click(screen.getByTestId("kid-end-reflection-rating-3"));
    fireEvent.click(screen.getByTestId("kid-end-reflection-next"));
    fireEvent.click(screen.getByTestId("kid-end-reflection-tag-skip"));
    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(onSubmit).toHaveBeenCalledWith({ rating: 3 });
  });

  it("calls onSkip on the rating-step skip button without invoking onSubmit", () => {
    const onSubmit = vi.fn();
    const onSkip = vi.fn();
    render(
      <StrictMode>
        <EndReflectionPicker onSubmit={onSubmit} onSkip={onSkip} />
      </StrictMode>,
    );
    fireEvent.click(screen.getByTestId("kid-end-reflection-skip"));
    expect(onSkip).toHaveBeenCalledTimes(1);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("does not double-submit on rapid double-click", () => {
    const onSubmit = vi.fn();
    render(
      <StrictMode>
        <EndReflectionPicker onSubmit={onSubmit} onSkip={vi.fn()} />
      </StrictMode>,
    );
    fireEvent.click(screen.getByTestId("kid-end-reflection-rating-2"));
    fireEvent.click(screen.getByTestId("kid-end-reflection-next"));
    const submit = screen.getByTestId("kid-end-reflection-submit");
    fireEvent.click(submit);
    fireEvent.click(submit);
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });

  it("does not throw under React 18 Strict Mode double-mount", () => {
    expect(() =>
      render(
        <StrictMode>
          <EndReflectionPicker onSubmit={vi.fn()} onSkip={vi.fn()} />
        </StrictMode>,
      ),
    ).not.toThrow();
  });
});
