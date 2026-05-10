import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { StrictMode } from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import LiveMirror from "../../src/components/Dashboard/LiveMirror";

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

describe("LiveMirror (StrictMode-safe)", () => {
  beforeEach(() => {
    sockets.length = 0;
    (
      globalThis as unknown as { WebSocket: typeof MockWebSocket }
    ).WebSocket = MockWebSocket;
  });
  afterEach(() => {
    delete (globalThis as unknown as { WebSocket?: typeof MockWebSocket })
      .WebSocket;
  });

  async function waitForOpen() {
    await waitFor(() => {
      const open = sockets.find((s) => s.readyState === 1);
      expect(open).toBeTruthy();
    });
  }

  it("appends a user_turn message", async () => {
    render(
      <StrictMode>
        <LiveMirror childSessionId="cs-1" jwt="jwt" hasOpenWs />
      </StrictMode>,
    );
    await waitForOpen();
    act(() => {
      // pick the most-recently-opened socket (last-mount-wins under Strict)
      const sock = sockets[sockets.length - 1];
      sock.emit({
        type: "user_turn",
        text: "Hi Buddy",
        timestamp: new Date().toISOString(),
        turn_id: "t1",
      });
    });
    expect(await screen.findByText(/Hi Buddy/i)).toBeInTheDocument();
  });

  it("streams assistant tokens into one bubble (PURE-updater under StrictMode)", async () => {
    render(
      <StrictMode>
        <LiveMirror childSessionId="cs-2" jwt="jwt" hasOpenWs />
      </StrictMode>,
    );
    await waitForOpen();
    const ts = new Date().toISOString();
    const sock = sockets[sockets.length - 1];
    act(() => {
      sock.emit({
        type: "token",
        text: "Hel",
        timestamp: ts,
        turn_id: "t2",
      });
    });
    act(() => {
      sock.emit({
        type: "token",
        text: "lo!",
        timestamp: ts,
        turn_id: "t2",
      });
    });
    const lines = await screen.findAllByTestId("live-transcript-line");
    expect(lines).toHaveLength(1);
    expect(lines[0].textContent).toContain("Hello!");
  });

  it("session_end finalizes pending messages and shows ended banner", async () => {
    render(
      <StrictMode>
        <LiveMirror childSessionId="cs-3" jwt="jwt" hasOpenWs />
      </StrictMode>,
    );
    await waitForOpen();
    const ts = new Date().toISOString();
    const sock = sockets[sockets.length - 1];
    act(() => {
      sock.emit({
        type: "token",
        text: "Bye",
        timestamp: ts,
        turn_id: "t3",
      });
    });
    act(() => {
      sock.emit({
        type: "session_end",
        text: "",
        timestamp: ts,
        turn_id: null,
      });
    });
    const banner = await screen.findByRole("status", { name: "" }).catch(
      () => null,
    );
    if (!banner) {
      // Fallback: just verify the banner text appears somewhere.
      const all = await screen.findAllByText(/Session ended/i);
      expect(all.length).toBeGreaterThan(0);
    }
    const lines = screen.getAllByTestId("live-transcript-line");
    // The pending token bubble was finalized — its data-pending attr is "false".
    expect(lines[0]).toHaveAttribute("data-pending", "false");
  });

  it("shows the kid-offline pill when hasOpenWs is false", async () => {
    render(
      <LiveMirror childSessionId="cs-off" jwt="jwt" hasOpenWs={false} />,
    );
    await waitForOpen();
    expect(await screen.findByText(/Kid offline/i)).toBeInTheDocument();
  });

  it("renders a time_warning banner from time_warning frame", async () => {
    render(
      <StrictMode>
        <LiveMirror childSessionId="cs-warn" jwt="jwt" hasOpenWs />
      </StrictMode>,
    );
    await waitForOpen();
    const ts = new Date().toISOString();
    const sock = sockets[sockets.length - 1];
    act(() => {
      sock.emit({
        type: "time_warning",
        text: "",
        timestamp: ts,
        turn_id: null,
        metadata: { minutes_remaining: 5 },
      });
    });
    expect(await screen.findByText(/5 min remaining/i)).toBeInTheDocument();
  });

  it("renders extension toast when session_extended frame arrives", async () => {
    render(
      <StrictMode>
        <LiveMirror childSessionId="cs-ext" jwt="jwt" hasOpenWs />
      </StrictMode>,
    );
    await waitForOpen();
    const ts = new Date().toISOString();
    const sock = sockets[sockets.length - 1];
    act(() => {
      sock.emit({
        type: "session_extended",
        text: "",
        timestamp: ts,
        turn_id: null,
        metadata: { minutes_added: 15, extended_count: 1 },
      });
    });
    expect(
      await screen.findByText(/Session extended 15 more minutes/i),
    ).toBeInTheDocument();
  });
});
