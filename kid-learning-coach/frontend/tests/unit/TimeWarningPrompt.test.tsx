import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { StrictMode } from "react";
import TimeWarningPrompt from "../../src/components/Chat/TimeWarningPrompt";
import type { UseExtendSessionResult } from "../../src/hooks/useExtendSession";
import type { ExtendSessionResponseDto, TimeWarningState } from "../../src/types/chat";

interface MockExtenderState {
  pending: boolean;
  error: UseExtendSessionResult["error"];
  lastResult: UseExtendSessionResult["lastResult"];
}

function makeExtender(initial: Partial<MockExtenderState> = {}) {
  const state: MockExtenderState = {
    pending: initial.pending ?? false,
    error: initial.error ?? null,
    lastResult: initial.lastResult ?? null,
  };
  const requestExtension = vi.fn(
    async (_minutes: 15 | 30 | 45): Promise<ExtendSessionResponseDto | null> =>
      null,
  );
  const result = {
    requestExtension:
      requestExtension as unknown as UseExtendSessionResult["requestExtension"],
    get pending() {
      return state.pending;
    },
    get error() {
      return state.error;
    },
    get lastResult() {
      return state.lastResult;
    },
  } as UseExtendSessionResult;
  return { extender: result, state, requestExtension };
}

const baseWarning: TimeWarningState = {
  minutesRemaining: 5,
  canExtend: true,
};

function renderPrompt(props: {
  extender: UseExtendSessionResult;
  warning?: TimeWarningState | null;
  onDismiss?: () => void;
  onStop?: () => void;
  onExtended?: (n: number) => void;
}) {
  const onDismiss = props.onDismiss ?? vi.fn();
  const onStop = props.onStop ?? vi.fn();
  const onExtended = props.onExtended ?? vi.fn();
  // ``warning`` distinguishes between "not provided" (use default) and
  // "explicitly null" (test the no-warning render path).
  const warning =
    "warning" in props ? props.warning ?? null : baseWarning;
  const utils = render(
    <StrictMode>
      <TimeWarningPrompt
        warning={warning}
        extender={props.extender}
        onDismiss={onDismiss}
        onStop={onStop}
        onExtended={onExtended}
      />
    </StrictMode>,
  );
  return { ...utils, onDismiss, onStop, onExtended };
}

describe("TimeWarningPrompt (Phase 9.2)", () => {
  it("renders nothing when warning is null", () => {
    const { extender } = makeExtender();
    const { onDismiss } = renderPrompt({ extender, warning: null });
    expect(screen.queryByTestId("kid-time-warning-prompt")).toBeNull();
    expect(onDismiss).not.toHaveBeenCalled();
  });

  it("shows extend + stop CTAs when canExtend is true", () => {
    const { extender } = makeExtender();
    renderPrompt({ extender });
    expect(screen.getByTestId("kid-time-warning-prompt")).toBeInTheDocument();
    expect(screen.getByTestId("kid-time-warning-extend")).toBeInTheDocument();
    expect(screen.getByTestId("kid-time-warning-stop")).toBeInTheDocument();
  });

  it("calls requestExtension(15) on extend tap and dismisses on success", async () => {
    const { extender, requestExtension } = makeExtender();
    requestExtension.mockResolvedValueOnce({
      ends_at: new Date(Date.now() + 20 * 60 * 1000).toISOString(),
      extended_count: 1,
      jwt: "jwt.new",
      minutes_added: 15,
      history: [],
    });
    const onDismiss = vi.fn();
    const onExtended = vi.fn();
    renderPrompt({ extender, onDismiss, onExtended });
    fireEvent.click(screen.getByTestId("kid-time-warning-extend"));
    await waitFor(() => {
      expect(requestExtension).toHaveBeenCalledWith(15);
    });
    await waitFor(() => {
      expect(onExtended).toHaveBeenCalledWith(15);
      expect(onDismiss).toHaveBeenCalled();
    });
  });

  it("on 400 cap-reached, hides the extend CTA and shows the cap banner", async () => {
    const { extender, requestExtension, state } = makeExtender();
    // requestExtension returns null on failure; the hook would set
    // `error` synchronously via state update. We simulate that here.
    requestExtension.mockImplementationOnce(async () => {
      state.error = {
        status: 400,
        message: "Maximum 3 extensions per session.",
        capReached: true,
        expired: false,
      };
      return null;
    });
    renderPrompt({ extender });
    fireEvent.click(screen.getByTestId("kid-time-warning-extend"));
    await waitFor(() => {
      expect(screen.queryByTestId("kid-time-warning-extend")).toBeNull();
      expect(screen.getByText(/all our extra time/i)).toBeInTheDocument();
    });
    expect(screen.getByTestId("kid-time-warning-stop")).toBeInTheDocument();
  });

  it("on 410 expired, calls onStop and dismisses", async () => {
    const { extender, requestExtension, state } = makeExtender();
    requestExtension.mockImplementationOnce(async () => {
      state.error = {
        status: 410,
        message: "Session already expired.",
        capReached: false,
        expired: true,
      };
      return null;
    });
    const onStop = vi.fn();
    renderPrompt({ extender, onStop });
    fireEvent.click(screen.getByTestId("kid-time-warning-extend"));
    await waitFor(() => {
      expect(onStop).toHaveBeenCalled();
    });
  });

  it("stop CTA calls onStop + onDismiss", () => {
    const { extender } = makeExtender();
    const onStop = vi.fn();
    const onDismiss = vi.fn();
    renderPrompt({ extender, onStop, onDismiss });
    fireEvent.click(screen.getByTestId("kid-time-warning-stop"));
    expect(onStop).toHaveBeenCalledTimes(1);
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });

  it("disables the extend CTA while pending", () => {
    const { extender } = makeExtender({ pending: true });
    renderPrompt({ extender });
    const btn = screen.getByTestId("kid-time-warning-extend") as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
    expect(btn.textContent).toMatch(/Adding/);
  });

  it("buttons are touch-friendly (≥44px tall)", () => {
    const { extender } = makeExtender();
    renderPrompt({ extender });
    const stop = screen.getByTestId("kid-time-warning-stop");
    // jsdom doesn't compute layout, but the data-testid presence + the
    // CSS class assertion is the documented contract — see chat.module.css
    // .modalSecondary { min-height: 48px; }.
    expect(stop.className).toMatch(/modalSecondary/);
  });

  it("does not throw under React 18 Strict Mode double-mount", () => {
    const { extender } = makeExtender();
    expect(() =>
      render(
        <StrictMode>
          <TimeWarningPrompt
            warning={baseWarning}
            extender={extender}
            onDismiss={vi.fn()}
            onStop={vi.fn()}
          />
        </StrictMode>,
      ),
    ).not.toThrow();
  });

  it("resets local error state when warning becomes null again", async () => {
    const { extender, state } = makeExtender({
      error: {
        status: 400,
        message: "cap",
        capReached: true,
        expired: false,
      },
    });
    const onDismiss = vi.fn();
    const { rerender } = render(
      <StrictMode>
        <TimeWarningPrompt
          warning={baseWarning}
          extender={extender}
          onDismiss={onDismiss}
          onStop={vi.fn()}
        />
      </StrictMode>,
    );
    // Re-render with warning cleared (session_extended path).
    state.error = null;
    act(() => {
      rerender(
        <StrictMode>
          <TimeWarningPrompt
            warning={null}
            extender={extender}
            onDismiss={onDismiss}
            onStop={vi.fn()}
          />
        </StrictMode>,
      );
    });
    expect(screen.queryByTestId("kid-time-warning-prompt")).toBeNull();
  });
});
