import { useCallback, useEffect, useRef, useState } from "react";
import { resolveWsUrl } from "../lib/wsUrl";
import { log } from "../lib/log";
import type {
  LiveMirrorFrame,
  LiveMirrorFrameType,
  MirrorMessage,
} from "../types/dashboard";

/**
 * Read-only WebSocket subscription to `/api/dashboard/live/{csid}`.
 *
 * Wire shape (frozen by Phase 9.1 backend):
 *   {type, text, timestamp, turn_id, metadata?}
 *
 * Phase 8 lessons applied:
 *  - Each effect run owns its own `cancelled` flag; latest run wins.
 *  - All `setState` updaters are PURE: any branching/decision/UUID
 *    generation happens BEFORE the updater is called. The updater itself
 *    is a pure function of `prev`.
 *  - WebSocket URL goes through `resolveWsUrl` so the browser doesn't try
 *    to resolve a relative path against the Vite dev server.
 */
export interface UseLiveMirrorResult {
  messages: MirrorMessage[];
  status: "connecting" | "open" | "closed";
  ended: boolean;
  endedAt: string | null;
  /** Most-recent time_warning frame minutes_remaining (one-shot). */
  timeWarningMinutes: number | null;
  /** Most-recent session_extended event metadata. */
  lastExtension: {
    minutes_added: number | null;
    extended_count: number | null;
    ts: string;
  } | null;
}

interface UseLiveMirrorArgs {
  childSessionId: string | null;
  jwt: string | null;
  /** WS path relative to the API (default `/api/dashboard/live/{csid}`). */
  pathPrefix?: string;
}

function newId(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) {
    return crypto.randomUUID();
  }
  return `mm_${Math.random().toString(36).slice(2)}_${Date.now()}`;
}

function isFrameType(s: unknown): s is LiveMirrorFrameType {
  return (
    s === "user_turn" ||
    s === "assistant_turn" ||
    s === "token" ||
    s === "time_warning" ||
    s === "session_extended" ||
    s === "session_end"
  );
}

function parseFrame(raw: unknown): LiveMirrorFrame | null {
  if (typeof raw !== "string") return null;
  try {
    const obj = JSON.parse(raw) as unknown;
    if (
      !obj ||
      typeof obj !== "object" ||
      !("type" in obj) ||
      !isFrameType((obj as { type: unknown }).type)
    ) {
      return null;
    }
    const o = obj as {
      type: LiveMirrorFrameType;
      text?: unknown;
      timestamp?: unknown;
      turn_id?: unknown;
      metadata?: unknown;
    };
    return {
      type: o.type,
      text: typeof o.text === "string" ? o.text : "",
      timestamp:
        typeof o.timestamp === "string"
          ? o.timestamp
          : new Date().toISOString(),
      turn_id: typeof o.turn_id === "string" ? o.turn_id : null,
      metadata:
        o.metadata && typeof o.metadata === "object"
          ? (o.metadata as Record<string, unknown>)
          : undefined,
    };
  } catch {
    return null;
  }
}

export function useLiveMirror({
  childSessionId,
  jwt,
  pathPrefix = "/api/dashboard/live",
}: UseLiveMirrorArgs): UseLiveMirrorResult {
  const [messages, setMessages] = useState<MirrorMessage[]>([]);
  const [status, setStatus] = useState<"connecting" | "open" | "closed">(
    "closed",
  );
  const [ended, setEnded] = useState(false);
  const [endedAt, setEndedAt] = useState<string | null>(null);
  const [timeWarningMinutes, setTimeWarningMinutes] = useState<number | null>(
    null,
  );
  const [lastExtension, setLastExtension] = useState<
    UseLiveMirrorResult["lastExtension"]
  >(null);

  // turn_id → message-id mapping for token streaming.
  const turnToMsgIdRef = useRef<Map<string, string>>(new Map());
  // Fallback streaming-id when turn_id is absent.
  const streamingMsgIdRef = useRef<string | null>(null);

  const handleFrame = useCallback((frame: LiveMirrorFrame) => {
    if (frame.type === "session_end") {
      setEnded(true);
      setEndedAt(frame.timestamp);
      streamingMsgIdRef.current = null;
      // Mark all pending messages as no-longer-pending.
      setMessages((prev) =>
        prev.map((m) => (m.pending ? { ...m, pending: false } : m)),
      );
      return;
    }
    if (frame.type === "time_warning") {
      const minutes =
        frame.metadata && typeof frame.metadata.minutes_remaining === "number"
          ? frame.metadata.minutes_remaining
          : null;
      setTimeWarningMinutes(minutes ?? 5);
      return;
    }
    if (frame.type === "session_extended") {
      const meta = frame.metadata ?? {};
      const minsAdded =
        typeof meta.minutes_added === "number"
          ? (meta.minutes_added as number)
          : null;
      const exCount =
        typeof meta.extended_count === "number"
          ? (meta.extended_count as number)
          : null;
      setLastExtension({
        minutes_added: minsAdded,
        extended_count: exCount,
        ts: frame.timestamp,
      });
      return;
    }
    if (frame.type === "user_turn") {
      const id = newId();
      const ts = frame.timestamp;
      const text = frame.text;
      setMessages((prev) => [
        ...prev,
        {
          id,
          role: "user",
          text,
          pending: false,
          timestamp: ts,
          turn_id: frame.turn_id,
        },
      ]);
      return;
    }
    if (frame.type === "assistant_turn") {
      // Completed assistant turn — finalize streaming message if it
      // matches the turn_id, else append a fresh row.
      const turnId = frame.turn_id;
      const existing = turnId
        ? turnToMsgIdRef.current.get(turnId) ?? null
        : streamingMsgIdRef.current;
      const text = frame.text;
      const ts = frame.timestamp;
      if (turnId) turnToMsgIdRef.current.delete(turnId);
      streamingMsgIdRef.current = null;
      if (existing) {
        setMessages((prev) =>
          prev.map((m) =>
            m.id === existing
              ? { ...m, text, pending: false, timestamp: ts }
              : m,
          ),
        );
        return;
      }
      const id = newId();
      setMessages((prev) => [
        ...prev,
        {
          id,
          role: "assistant",
          text,
          pending: false,
          timestamp: ts,
          turn_id: turnId,
        },
      ]);
      return;
    }
    if (frame.type === "token") {
      // Phase 8 PURE-updater pattern: ALL branching + id generation
      // happens BEFORE the setMessages call. The updater itself only
      // closes over deterministic values from this scope.
      const turnId = frame.turn_id;
      const lookupKey = turnId ?? null;
      let existingId: string | null;
      if (lookupKey) {
        existingId = turnToMsgIdRef.current.get(lookupKey) ?? null;
      } else {
        existingId = streamingMsgIdRef.current;
      }
      let isNewMessage = false;
      if (!existingId) {
        existingId = newId();
        isNewMessage = true;
        if (lookupKey) {
          turnToMsgIdRef.current.set(lookupKey, existingId);
        } else {
          streamingMsgIdRef.current = existingId;
        }
      }
      const targetId = existingId;
      const text = frame.text;
      const ts = frame.timestamp;
      const turnIdConst: string | null = turnId;
      setMessages((prev) => {
        if (!isNewMessage) {
          return prev.map((m) =>
            m.id === targetId ? { ...m, text: m.text + text } : m,
          );
        }
        if (prev.some((m) => m.id === targetId)) {
          return prev.map((m) =>
            m.id === targetId ? { ...m, text: m.text + text } : m,
          );
        }
        return [
          ...prev,
          {
            id: targetId,
            role: "assistant",
            text,
            pending: true,
            timestamp: ts,
            turn_id: turnIdConst,
          },
        ];
      });
      return;
    }
  }, []);

  useEffect(() => {
    if (!childSessionId || !jwt) {
      setStatus("closed");
      return;
    }
    let cancelled = false;
    setStatus("connecting");
    setEnded(false);
    setEndedAt(null);
    setMessages([]);
    setTimeWarningMinutes(null);
    setLastExtension(null);
    turnToMsgIdRef.current = new Map();
    streamingMsgIdRef.current = null;

    const url = resolveWsUrl(`${pathPrefix}/${childSessionId}`);
    const WSCtor = (
      globalThis as unknown as { WebSocket: typeof WebSocket }
    ).WebSocket;
    if (!WSCtor) {
      log.error("livemirror.ws.unavailable");
      setStatus("closed");
      return;
    }
    let sock: WebSocket;
    try {
      sock = new WSCtor(url, [`bearer.${jwt}`]);
    } catch (err) {
      log.warn("livemirror.ws.ctor.fail", {
        error: err instanceof Error ? err.name : "unknown",
      });
      setStatus("closed");
      return;
    }

    sock.onopen = () => {
      if (cancelled) return;
      setStatus("open");
    };

    sock.onmessage = (ev: MessageEvent) => {
      if (cancelled) return;
      const data = typeof ev.data === "string" ? ev.data : "";
      if (!data) return;
      const frame = parseFrame(data);
      if (!frame) return;
      handleFrame(frame);
    };

    sock.onerror = () => {
      log.warn("livemirror.ws.error");
    };

    sock.onclose = () => {
      if (cancelled) return;
      setStatus("closed");
    };

    return () => {
      cancelled = true;
      try {
        sock.close();
      } catch {
        // ignore
      }
    };
  }, [childSessionId, jwt, pathPrefix, handleFrame]);

  return {
    messages,
    status,
    ended,
    endedAt,
    timeWarningMinutes,
    lastExtension,
  };
}

export default useLiveMirror;
