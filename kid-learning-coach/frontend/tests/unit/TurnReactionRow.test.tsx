import { fireEvent, render, screen } from "@testing-library/react";
import { StrictMode } from "react";
import TurnReactionRow from "../../src/components/Chat/TurnReactionRow";

describe("TurnReactionRow (Phase 9.2)", () => {
  it("renders three reaction chips and the dedicated turn data-testid", () => {
    render(
      <StrictMode>
        <TurnReactionRow
          turnId="t1"
          onReact={vi.fn()}
          isFirstSessionReaction={false}
        />
      </StrictMode>,
    );
    expect(screen.getByTestId("kid-turn-reaction-t1")).toBeInTheDocument();
    expect(screen.getByTestId("kid-turn-reaction-t1-thumbs_up")).toBeInTheDocument();
    expect(screen.getByTestId("kid-turn-reaction-t1-confused")).toBeInTheDocument();
    expect(screen.getByTestId("kid-turn-reaction-t1-loved_it")).toBeInTheDocument();
  });

  it("calls onReact with the turn id and chosen reaction", () => {
    const onReact = vi.fn();
    render(
      <StrictMode>
        <TurnReactionRow
          turnId="abc"
          onReact={onReact}
          isFirstSessionReaction={false}
        />
      </StrictMode>,
    );
    fireEvent.click(screen.getByTestId("kid-turn-reaction-abc-thumbs_up"));
    expect(onReact).toHaveBeenCalledWith("abc", "thumbs_up");
  });

  it("subsequent clicks change the selection AND POST again (backend dedupes)", () => {
    const onReact = vi.fn();
    render(
      <StrictMode>
        <TurnReactionRow
          turnId="t1"
          onReact={onReact}
          isFirstSessionReaction={false}
        />
      </StrictMode>,
    );
    fireEvent.click(screen.getByTestId("kid-turn-reaction-t1-thumbs_up"));
    fireEvent.click(screen.getByTestId("kid-turn-reaction-t1-loved_it"));
    fireEvent.click(screen.getByTestId("kid-turn-reaction-t1-loved_it"));
    expect(onReact).toHaveBeenCalledTimes(3);
    expect(onReact.mock.calls[0]).toEqual(["t1", "thumbs_up"]);
    expect(onReact.mock.calls[1]).toEqual(["t1", "loved_it"]);
    expect(onReact.mock.calls[2]).toEqual(["t1", "loved_it"]);
    // The chosen reaction is highlighted (aria-pressed="true").
    const loved = screen.getByTestId("kid-turn-reaction-t1-loved_it");
    expect(loved.getAttribute("aria-pressed")).toBe("true");
    const thumbs = screen.getByTestId("kid-turn-reaction-t1-thumbs_up");
    expect(thumbs.getAttribute("aria-pressed")).toBe("false");
  });

  it("shows 'Thanks for telling Buddy!' only after the first session-wide click", () => {
    const onReact = vi.fn();
    const { rerender } = render(
      <StrictMode>
        <TurnReactionRow
          turnId="t1"
          onReact={onReact}
          isFirstSessionReaction={true}
        />
      </StrictMode>,
    );
    expect(screen.queryByText(/Thanks for telling Buddy/)).toBeNull();
    fireEvent.click(screen.getByTestId("kid-turn-reaction-t1-thumbs_up"));
    expect(screen.getByText(/Thanks for telling Buddy/)).toBeInTheDocument();
    // Subsequent rows in the same session should NOT show the micro-thanks
    // (parent passes isFirstSessionReaction=false after the first reaction).
    rerender(
      <StrictMode>
        <TurnReactionRow
          turnId="t2"
          onReact={onReact}
          isFirstSessionReaction={false}
        />
      </StrictMode>,
    );
    fireEvent.click(screen.getByTestId("kid-turn-reaction-t2-loved_it"));
    expect(screen.queryByText(/Thanks for telling Buddy/)).toBeNull();
  });

  it("does not throw under React 18 Strict Mode double-mount", () => {
    expect(() =>
      render(
        <StrictMode>
          <TurnReactionRow
            turnId="t1"
            onReact={vi.fn()}
            isFirstSessionReaction={false}
          />
        </StrictMode>,
      ),
    ).not.toThrow();
  });

  it("buttons are touch-friendly (≥44px) — uses .reactionChip class", () => {
    render(
      <StrictMode>
        <TurnReactionRow
          turnId="t1"
          onReact={vi.fn()}
          isFirstSessionReaction={false}
        />
      </StrictMode>,
    );
    const btn = screen.getByTestId("kid-turn-reaction-t1-thumbs_up");
    expect(btn.className).toMatch(/reactionChip/);
  });
});
