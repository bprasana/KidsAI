import { act, renderHook, waitFor } from "@testing-library/react";
import { StrictMode, type ReactNode } from "react";
import { useChat } from "../../src/hooks/useChat";
import type { SessionInfo } from "../../src/types/chat";

interface SocketLike {
  readyState: number;
  url: string;
  protocols: string[] | string | undefined;
  onopen?: (ev: unknown) => void;
  onmessage?: (ev: { data: string }) => void;
  onclose?: (ev: unknown) => void;
  onerror?: (ev: unknown) => void;
  send: (data: string) => void;
  close: () => void;
  emit: (frame: unknown) => void;
}

const sockets: MockWebSocket[] = [];

class MockWebSocket implements SocketLike {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;
  readyState = 0;
  url: string;
  protocols: string[] | string | undefined;
  onopen?: (ev: unknown) => void;
  onmessage?: (ev: { data: string }) => void;
  onclose?: (ev: unknown) => void;
  onerror?: (ev: unknown) => void;
  send = vi.fn();
  close = vi.fn(() => {
    this.readyState = 3;
    this.onclose?.({});
  });

  constructor(url: string, protocols?: string[] | string) {
    this.url = url;
    this.protocols = protocols;
    sockets.push(this);
    setTimeout(() => {
      this.readyState = 1;
      this.onopen?.({});
    }, 0);
  }

  emit(frame: unknown) {
    this.onmessage?.({ data: JSON.stringify(frame) });
  }
}

const session: SessionInfo = {
  childSessionId: "cs_1",
  jwt: "jwt.value",
  wsUrl: "wss://test.example/ws",
  endsAt: Date.now() + 60_000,
};

function StrictWrapper({ children }: { children: ReactNode }) {
  return <StrictMode>{children}</StrictMode>;
}

describe("useChat", () => {
  beforeEach(() => {
    sockets.length = 0;
    (globalThis as unknown as { WebSocket: typeof MockWebSocket }).WebSocket = MockWebSocket;
  });

  async function waitForOpen() {
    await waitFor(() => {
      expect(sockets.length).toBeGreaterThan(0);
      // The latest socket must be open. Strict-Mode double-mounts can
      // create two; we always exercise the most recent one.
      expect(sockets[sockets.length - 1].readyState).toBe(1);
    });
  }

  function latestSocket(): MockWebSocket {
    return sockets[sockets.length - 1];
  }

  it("opens the websocket with the bearer subprotocol", async () => {
    renderHook(() => useChat(session), { wrapper: StrictWrapper });
    await waitForOpen();
    expect(latestSocket().url).toBe("wss://test.example/ws");
    expect(latestSocket().protocols).toEqual(["bearer.jwt.value"]);
  });

  it("appends user messages immediately and sends user_message frame", async () => {
    const { result } = renderHook(() => useChat(session), { wrapper: StrictWrapper });
    await waitForOpen();
    act(() => {
      result.current.sendText("hello");
    });
    expect(result.current.messages).toHaveLength(1);
    expect(result.current.messages[0]).toMatchObject({ role: "user", content: "hello" });
    expect(latestSocket().send).toHaveBeenCalledWith(
      JSON.stringify({ type: "user_message", content: "hello" }),
    );
  });

  it("streams assistant tokens into one bubble and finalizes on done", async () => {
    const { result } = renderHook(() => useChat(session), { wrapper: StrictWrapper });
    await waitForOpen();
    act(() => {
      result.current.sendText("hi");
    });
    act(() => {
      latestSocket().emit({ type: "token", text: "Hel", turn_id: "tid_1" });
    });
    act(() => {
      latestSocket().emit({ type: "token", text: "lo!", turn_id: "tid_1" });
    });
    expect(result.current.messages).toHaveLength(2);
    const assistant = result.current.messages[1];
    expect(assistant.role).toBe("assistant");
    expect(assistant.content).toBe("Hello!");
    expect(assistant.pending).toBe(true);
    expect(assistant.turnId).toBe("tid_1");
    expect(result.current.isStreaming).toBe(true);

    act(() => {
      latestSocket().emit({ type: "done", turn_id: "tid_1" });
    });
    expect(result.current.messages[1].pending).toBe(false);
    expect(result.current.messages[1].turnId).toBe("tid_1");
    expect(result.current.isStreaming).toBe(false);
  });

  it("captures turn_id from the done frame even when token frames omit it", async () => {
    const { result } = renderHook(() => useChat(session), { wrapper: StrictWrapper });
    await waitForOpen();
    act(() => {
      result.current.sendText("hi");
    });
    act(() => {
      latestSocket().emit({ type: "token", text: "Hello!" });
    });
    act(() => {
      latestSocket().emit({ type: "done", turn_id: "tid_42" });
    });
    expect(result.current.messages[1].turnId).toBe("tid_42");
    expect(result.current.messages[1].pending).toBe(false);
  });

  it("handles typing indicator frames", async () => {
    const { result } = renderHook(() => useChat(session), { wrapper: StrictWrapper });
    await waitForOpen();
    expect(result.current.isTyping).toBe(false);
    act(() => {
      latestSocket().emit({ type: "typing", value: true });
    });
    expect(result.current.isTyping).toBe(true);
    act(() => {
      latestSocket().emit({ type: "typing", value: false });
    });
    expect(result.current.isTyping).toBe(false);
  });

  it("ends the session on session_end frames", async () => {
    const { result } = renderHook(() => useChat(session), { wrapper: StrictWrapper });
    await waitForOpen();
    act(() => {
      latestSocket().emit({
        type: "session_end",
        reason: "time_up",
        message: "Time's up!",
      });
    });
    expect(result.current.sessionEnded).toBe(true);
    expect(result.current.endReason).toBe("time_up");
    expect(result.current.endMessage).toBe("Time's up!");
    expect(latestSocket().close).toHaveBeenCalled();
  });

  it("surfaces onboarding steps and clears on done", async () => {
    const { result } = renderHook(() => useChat(session), { wrapper: StrictWrapper });
    await waitForOpen();
    act(() => {
      latestSocket().emit({
        type: "onboarding_step",
        step: 1,
        total: 3,
        question: "What's your name?",
      });
    });
    expect(result.current.onboarding).toEqual({
      step: 1,
      total: 3,
      question: "What's your name?",
      options: undefined,
    });
    act(() => {
      result.current.answerOnboarding("Sparky");
    });
    expect(latestSocket().send).toHaveBeenLastCalledWith(
      JSON.stringify({ type: "onboarding_answer", step: 1, answer: "Sparky" }),
    );
    act(() => {
      latestSocket().emit({ type: "onboarding_done" });
    });
    expect(result.current.onboarding).toBeNull();
  });

  it("shows a friendly banner on error frames", async () => {
    const { result } = renderHook(() => useChat(session), { wrapper: StrictWrapper });
    await waitForOpen();
    act(() => {
      latestSocket().emit({ type: "error", message: "Hmm, try again" });
    });
    expect(result.current.errorBanner).toBe("Hmm, try again");
  });

  // -------------------------------------------------------------------
  // Phase 9.2 — new frames

  it("surfaces a one-shot timeWarning state on the time_warning frame", async () => {
    const { result } = renderHook(() => useChat(session), { wrapper: StrictWrapper });
    await waitForOpen();
    expect(result.current.timeWarning).toBeNull();
    act(() => {
      latestSocket().emit({
        type: "time_warning",
        minutes_remaining: 5,
        can_extend: true,
      });
    });
    expect(result.current.timeWarning).toEqual({
      minutesRemaining: 5,
      canExtend: true,
    });
  });

  it("ignores duplicate time_warning frames (one-shot per session)", async () => {
    const { result } = renderHook(() => useChat(session), { wrapper: StrictWrapper });
    await waitForOpen();
    act(() => {
      latestSocket().emit({
        type: "time_warning",
        minutes_remaining: 5,
        can_extend: true,
      });
    });
    expect(result.current.timeWarning?.minutesRemaining).toBe(5);
    // Dismiss → second frame should NOT re-open the warning.
    act(() => {
      result.current.dismissTimeWarning();
    });
    expect(result.current.timeWarning).toBeNull();
    act(() => {
      latestSocket().emit({
        type: "time_warning",
        minutes_remaining: 4,
        can_extend: true,
      });
    });
    expect(result.current.timeWarning).toBeNull();
  });

  it("clears timeWarning on a session_extended frame", async () => {
    const { result } = renderHook(() => useChat(session), { wrapper: StrictWrapper });
    await waitForOpen();
    act(() => {
      latestSocket().emit({
        type: "time_warning",
        minutes_remaining: 5,
        can_extend: true,
      });
    });
    expect(result.current.timeWarning).not.toBeNull();
    act(() => {
      latestSocket().emit({
        type: "session_extended",
        ends_at: new Date(Date.now() + 20 * 60 * 1000).toISOString(),
        minutes_added: 15,
        extended_count: 1,
      });
    });
    expect(result.current.timeWarning).toBeNull();
  });

  it("endSessionLocally closes the WS and surfaces session-end state", async () => {
    const { result } = renderHook(() => useChat(session), { wrapper: StrictWrapper });
    await waitForOpen();
    const sock = latestSocket();
    act(() => {
      result.current.endSessionLocally("client_close", "All done!");
    });
    expect(result.current.sessionEnded).toBe(true);
    expect(result.current.endReason).toBe("client_close");
    expect(result.current.endMessage).toBe("All done!");
    expect(sock.close).toHaveBeenCalled();
  });

  it("applyEndsAt re-arms the time_warning gate so a fresh one can fire", async () => {
    const { result } = renderHook(() => useChat(session), { wrapper: StrictWrapper });
    await waitForOpen();
    act(() => {
      latestSocket().emit({
        type: "time_warning",
        minutes_remaining: 5,
        can_extend: true,
      });
    });
    act(() => {
      result.current.dismissTimeWarning();
    });
    act(() => {
      result.current.applyEndsAt(Date.now() + 30 * 60 * 1000);
    });
    act(() => {
      latestSocket().emit({
        type: "time_warning",
        minutes_remaining: 5,
        can_extend: true,
      });
    });
    expect(result.current.timeWarning?.minutesRemaining).toBe(5);
  });
});
