import { act, renderHook } from "@testing-library/react";
import { useSessionTimer } from "../../src/hooks/useSessionTimer";

describe("useSessionTimer", () => {
  let start: number;

  beforeEach(() => {
    vi.useFakeTimers();
    start = new Date("2026-01-01T00:00:00Z").getTime();
    vi.setSystemTime(start);
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  function advance(ms: number) {
    act(() => {
      vi.advanceTimersByTime(ms);
    });
  }

  it("starts at ok level when far from end", () => {
    const { result } = renderHook(() => useSessionTimer(start + 10 * 60 * 1000));
    expect(result.current.level).toBe("ok");
    expect(result.current.remainingMs).toBe(10 * 60 * 1000);
  });

  it("transitions to warn at ≤ 5 minutes", () => {
    const { result } = renderHook(() => useSessionTimer(start + 6 * 60 * 1000));
    expect(result.current.level).toBe("ok");
    advance(2 * 60 * 1000);
    expect(result.current.level).toBe("warn");
  });

  it("transitions to danger at ≤ 1 minute", () => {
    const { result } = renderHook(() => useSessionTimer(start + 90 * 1000));
    expect(result.current.level).toBe("warn");
    advance(45 * 1000);
    expect(result.current.level).toBe("danger");
  });

  it("transitions to ended at 0", () => {
    const { result } = renderHook(() => useSessionTimer(start + 2000));
    expect(result.current.level).toBe("danger");
    advance(3000);
    expect(result.current.level).toBe("ended");
    expect(result.current.remainingMs).toBe(0);
  });
});
