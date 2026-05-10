import { useEffect, useRef, useState } from "react";
import { log } from "../lib/log";

/**
 * Live-chat hook for the parent dashboard.
 *
 * The backend does NOT (yet) expose a parent live-chat WebSocket. Until that
 * lands, this hook polls `GET /api/auth/session-status` every 3s with the
 * parent JWT so the UI can show whether the child has an active session.
 *
 * Once a parent WS endpoint exists, swap the polling block for a `WebSocket`
 * connection that delivers framed transcript chunks. The result shape below
 * is intentionally stable so the LiveChatView component does not have to
 * change.
 */

export interface LiveTranscriptLine {
  id: string;
  role: "user" | "assistant";
  text: string;
  ts: number;
}

export interface LiveStatus {
  active: boolean;
  endsAt: string | null;
  lastChecked: number;
}

export interface UseParentWebSocketResult {
  status: LiveStatus | null;
  transcript: LiveTranscriptLine[];
  /** True when the underlying transport is "live" (or polling cleanly). */
  connected: boolean;
  error: string | null;
}

export function useParentWebSocket(
  jwt: string | null,
  childSessionId: string | null,
): UseParentWebSocketResult {
  const [status, setStatus] = useState<LiveStatus | null>(null);
  const [transcript] = useState<LiveTranscriptLine[]>([]);
  const [connected, setConnected] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const cancelledRef = useRef(false);

  useEffect(() => {
    cancelledRef.current = false;
    if (!jwt) {
      setConnected(false);
      return;
    }

    const tick = async () => {
      try {
        const res = await fetch("/api/auth/session-status", {
          headers: { Authorization: `Bearer ${jwt}` },
        });
        if (!res.ok) {
          setConnected(false);
          setError(`status ${res.status}`);
          return;
        }
        const body = (await res.json()) as {
          active: boolean;
          expires_at: string;
        };
        if (cancelledRef.current) return;
        setStatus({
          active: body.active,
          endsAt: body.expires_at,
          lastChecked: Date.now(),
        });
        setConnected(true);
        setError(null);
      } catch (err) {
        log.warn("parentws.poll.fail", {
          error: err instanceof Error ? err.name : "unknown",
        });
        setConnected(false);
      }
    };

    void tick();
    const id = setInterval(() => {
      void tick();
    }, 3000);

    return () => {
      cancelledRef.current = true;
      clearInterval(id);
    };
  }, [jwt, childSessionId]);

  return { status, transcript, connected, error };
}

export default useParentWebSocket;
