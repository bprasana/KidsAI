import { useCallback, useEffect, useRef, useState } from "react";
import { apiFetch } from "../lib/api";
import { log } from "../lib/log";
import { resolveWsUrl } from "../lib/wsUrl";
import type {
  ChatMessage,
  ClientFrame,
  OnboardingState,
  ServerFrame,
  SessionInfo,
  TimeWarningState,
} from "../types/chat";

export interface UseChatResult {
  messages: ChatMessage[];
  sendText: (text: string) => void;
  sendImage: (file: File, caption?: string) => Promise<void>;
  isTyping: boolean;
  isStreaming: boolean;
  sessionEnded: boolean;
  endReason?: string;
  endMessage?: string;
  onboarding: OnboardingState | null;
  errorBanner?: string;
  dismissErrorBanner: () => void;
  answerOnboarding: (answer: string) => void;
  /** Phase 9.2: server-pushed 5-min warning state, or null when not active. */
  timeWarning: TimeWarningState | null;
  dismissTimeWarning: () => void;
  /** Locally end the session (used by the kid's "All done" CTA). */
  endSessionLocally: (
    reason?: string,
    message?: string,
  ) => void;
  /** Phase 9.2: extension success bumps endsAt without dropping the WS. */
  applyEndsAt: (newEndsAt: number) => void;
}

interface UploadImageResponse {
  image_id: string;
}

function newId(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) {
    return crypto.randomUUID();
  }
  return `m_${Math.random().toString(36).slice(2)}_${Date.now()}`;
}

export function useChat(session: SessionInfo | undefined): UseChatResult {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [isTyping, setIsTyping] = useState(false);
  const [isStreaming, setIsStreaming] = useState(false);
  const [sessionEnded, setSessionEnded] = useState(false);
  const [endReason, setEndReason] = useState<string | undefined>(undefined);
  const [endMessage, setEndMessage] = useState<string | undefined>(undefined);
  const [onboarding, setOnboarding] = useState<OnboardingState | null>(null);
  const [errorBanner, setErrorBanner] = useState<string | undefined>(undefined);
  const [timeWarning, setTimeWarning] = useState<TimeWarningState | null>(null);

  const socketRef = useRef<WebSocket | null>(null);
  const retryUsedRef = useRef(false);
  const sessionEndedRef = useRef(false);
  const streamingMsgIdRef = useRef<string | null>(null);
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // Phase 9.2: dedupe the one-shot time_warning. Backend's WS self-tick AND
  // the janitor can both fire it under racy timing; we ignore the second.
  const timeWarningSeenRef = useRef(false);

  const safeSend = useCallback((frame: ClientFrame) => {
    const sock = socketRef.current;
    if (!sock || sock.readyState !== 1) {
      log.warn("ws.send.noopen");
      setErrorBanner("We lost the connection. Please wait a moment.");
      return false;
    }
    try {
      sock.send(JSON.stringify(frame));
      return true;
    } catch (err) {
      log.warn("ws.send.error", { error: err instanceof Error ? err.name : "unknown" });
      setErrorBanner("Hmm, that didn't go through. Try again.");
      return false;
    }
  }, []);

  const handleFrame = useCallback((frame: ServerFrame) => {
    switch (frame.type) {
      case "token": {
        setIsStreaming(true);
        // IMPORTANT: keep the setMessages updater pure so it stays correct
        // under React 18 Strict Mode (which invokes the updater twice in dev
        // and commits the second invocation). Mutating refs or generating new
        // ids INSIDE the updater would otherwise drop every chunk after the
        // first, because the second invocation sees the freshly-mutated ref
        // but the original `prev` snapshot.
        let id = streamingMsgIdRef.current;
        let isNewMessage = false;
        if (!id) {
          id = newId();
          streamingMsgIdRef.current = id;
          isNewMessage = true;
        }
        const targetId = id;
        const text = frame.text;
        // Phase 9.2: capture the orchestrator's per-turn id from the FIRST
        // streaming chunk so we can tag the assistant message immediately
        // (TurnReactionRow needs it to POST feedback). The `done` frame
        // re-confirms it but `token` arrives first, so the row appears as
        // soon as streaming finishes without an extra render churn.
        const turnIdFromFrame = frame.turn_id;
        setMessages((prev) => {
          if (!isNewMessage) {
            return prev.map((m) => {
              if (m.id !== targetId) return m;
              const next: ChatMessage = { ...m, content: m.content + text };
              if (turnIdFromFrame && !m.turnId) next.turnId = turnIdFromFrame;
              return next;
            });
          }
          if (prev.some((m) => m.id === targetId)) {
            return prev.map((m) => {
              if (m.id !== targetId) return m;
              const next: ChatMessage = { ...m, content: m.content + text };
              if (turnIdFromFrame && !m.turnId) next.turnId = turnIdFromFrame;
              return next;
            });
          }
          return [
            ...prev,
            {
              id: targetId,
              role: "assistant",
              content: text,
              pending: true,
              timestamp: Date.now(),
              turnId: turnIdFromFrame,
            },
          ];
        });
        return;
      }
      case "done": {
        const id = streamingMsgIdRef.current;
        streamingMsgIdRef.current = null;
        setIsStreaming(false);
        setIsTyping(false);
        // Phase 9.2: capture the authoritative turn_id from the done frame
        // and stamp it on the assistant message. Computed BEFORE the
        // setMessages call so the updater stays pure.
        const finalTurnId = frame.turn_id;
        if (id) {
          setMessages((prev) =>
            prev.map((m) => {
              if (m.id !== id) return m;
              const next: ChatMessage = { ...m, pending: false };
              if (finalTurnId) next.turnId = finalTurnId;
              return next;
            }),
          );
        }
        return;
      }
      case "typing": {
        setIsTyping(frame.value);
        return;
      }
      case "session_end": {
        sessionEndedRef.current = true;
        setSessionEnded(true);
        setEndReason(frame.reason);
        setEndMessage(frame.message);
        setIsStreaming(false);
        setIsTyping(false);
        setTimeWarning(null);
        const sock = socketRef.current;
        if (sock && sock.readyState <= 1) {
          try {
            sock.close();
          } catch {
            // ignore
          }
        }
        return;
      }
      case "onboarding_step": {
        setOnboarding({
          step: frame.step,
          total: frame.total,
          question: frame.question,
          options: frame.options,
        });
        return;
      }
      case "onboarding_done": {
        setOnboarding(null);
        return;
      }
      case "error": {
        setErrorBanner(frame.message || "Something went wrong. Try again.");
        setIsStreaming(false);
        setIsTyping(false);
        return;
      }
      case "time_warning": {
        // Phase 9.2: one-shot per session. Both the WS self-tick and the
        // janitor may fire this; ignore everything after the first. The
        // dedupe gate lives OUTSIDE the setState updater (Phase 8 lesson).
        if (timeWarningSeenRef.current) return;
        timeWarningSeenRef.current = true;
        setTimeWarning({
          minutesRemaining: frame.minutes_remaining,
          canExtend: frame.can_extend,
        });
        return;
      }
      case "session_extended": {
        // Phase 9.2: parent live mirror gets the same frame; we adopt it
        // defensively in case the backend later pushes it to the kid WS too.
        // The HTTP extend-session response is the canonical update path —
        // ChatContainer wires its onUpdate callback there. Here we just
        // clear any active warning so the modal doesn't linger.
        setTimeWarning(null);
        timeWarningSeenRef.current = false;
        return;
      }
      default: {
        const _exhaustive: never = frame;
        return _exhaustive;
      }
    }
  }, []);

  useEffect(() => {
    if (!session) return;
    let disposed = false;

    const connect = () => {
      const WSCtor = (globalThis as unknown as { WebSocket: typeof WebSocket }).WebSocket;
      if (!WSCtor) {
        log.error("ws.unavailable");
        setErrorBanner("Your browser can't open a chat connection.");
        return;
      }
      let sock: WebSocket;
      try {
        sock = new WSCtor(resolveWsUrl(session.wsUrl), [`bearer.${session.jwt}`]);
      } catch (err) {
        log.error("ws.ctor", { error: err instanceof Error ? err.name : "unknown" });
        setErrorBanner("We can't connect right now. Try again in a moment.");
        return;
      }
      socketRef.current = sock;

      sock.onopen = () => {
        if (disposed) return;
        log.info("ws.open");
        setErrorBanner(undefined);
      };

      sock.onmessage = (ev: MessageEvent) => {
        if (disposed) return;
        try {
          const data = typeof ev.data === "string" ? ev.data : "";
          if (!data) return;
          const frame = JSON.parse(data) as ServerFrame;
          handleFrame(frame);
        } catch (err) {
          log.warn("ws.parse", { error: err instanceof Error ? err.name : "unknown" });
        }
      };

      sock.onerror = () => {
        log.warn("ws.error");
      };

      sock.onclose = () => {
        if (disposed) return;
        log.info("ws.close");
        socketRef.current = null;
        if (sessionEndedRef.current) return;
        if (retryUsedRef.current) {
          setErrorBanner("The connection dropped. Ask your parent to refresh.");
          return;
        }
        retryUsedRef.current = true;
        reconnectTimerRef.current = setTimeout(() => {
          if (!disposed && !sessionEndedRef.current) connect();
        }, 1000);
      };
    };

    connect();

    return () => {
      disposed = true;
      if (reconnectTimerRef.current) clearTimeout(reconnectTimerRef.current);
      const sock = socketRef.current;
      socketRef.current = null;
      if (sock) {
        try {
          sock.close();
        } catch {
          // ignore
        }
      }
    };
    // We intentionally key the WS lifecycle on (childSessionId, wsUrl) —
    // NOT the JWT. Phase 9.2 extend-session rotates the JWT but the backend
    // re-uses the same `jti`, so the in-flight WebSocket keeps working and
    // we MUST NOT close + reconnect on every extension (would lose the
    // assistant's mid-turn streaming buffer).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session?.childSessionId, session?.wsUrl, handleFrame]);

  const sendText = useCallback(
    (text: string) => {
      const trimmed = text.trim();
      if (!trimmed) return;
      if (sessionEndedRef.current) return;
      const msg: ChatMessage = {
        id: newId(),
        role: "user",
        content: trimmed,
        timestamp: Date.now(),
      };
      setMessages((prev) => [...prev, msg]);
      streamingMsgIdRef.current = null;
      setIsStreaming(true);
      safeSend({ type: "user_message", content: trimmed });
    },
    [safeSend],
  );

  const sendImage = useCallback(
    async (file: File, caption?: string) => {
      if (!session) return;
      if (sessionEndedRef.current) return;
      const thumb = await fileToDataUrl(file).catch(() => undefined);
      const localId = newId();
      const userMsg: ChatMessage = {
        id: localId,
        role: "user",
        content: caption ?? "",
        imageThumb: thumb,
        pending: true,
        timestamp: Date.now(),
      };
      setMessages((prev) => [...prev, userMsg]);
      try {
        const form = new FormData();
        form.append("file", file);
        if (caption) form.append("caption", caption);
        const resp = await apiFetch<UploadImageResponse>("/api/chat/upload-image", {
          method: "POST",
          body: form,
          jwt: session.jwt,
        });
        setMessages((prev) =>
          prev.map((m) => (m.id === localId ? { ...m, pending: false } : m)),
        );
        streamingMsgIdRef.current = null;
        setIsStreaming(true);
        safeSend({ type: "user_image", image_id: resp.image_id, caption });
      } catch (err) {
        log.warn("upload.image.fail", {
          error: err instanceof Error ? err.name : "unknown",
        });
        setMessages((prev) => prev.filter((m) => m.id !== localId));
        setErrorBanner("Your picture didn't upload. Try a smaller one.");
      }
    },
    [safeSend, session],
  );

  const answerOnboarding = useCallback(
    (answer: string) => {
      const ob = onboarding;
      if (!ob) return;
      const display = answer.trim();
      if (display) {
        setMessages((prev) => [
          ...prev,
          {
            id: newId(),
            role: "user",
            content: display,
            timestamp: Date.now(),
          },
        ]);
      }
      safeSend({ type: "onboarding_answer", step: ob.step, answer });
    },
    [onboarding, safeSend],
  );

  const dismissErrorBanner = useCallback(() => setErrorBanner(undefined), []);
  const dismissTimeWarning = useCallback(() => setTimeWarning(null), []);

  const endSessionLocally = useCallback(
    (reason?: string, message?: string) => {
      sessionEndedRef.current = true;
      setSessionEnded(true);
      setEndReason(reason ?? "client_close");
      setEndMessage(message);
      setIsStreaming(false);
      setIsTyping(false);
      setTimeWarning(null);
      const sock = socketRef.current;
      socketRef.current = null;
      if (sock) {
        try {
          sock.close();
        } catch {
          // ignore
        }
      }
    },
    [],
  );

  const applyEndsAt = useCallback((_newEndsAt: number) => {
    // Re-arm the warning gate so a future extension's new 5-min mark can
    // trigger another time_warning frame. The actual endsAt lives in
    // SessionInfo (managed by useChildSession) — this hook only owns the
    // dedupe gate. Pure: no setState.
    timeWarningSeenRef.current = false;
    setTimeWarning(null);
  }, []);

  return {
    messages,
    sendText,
    sendImage,
    isTyping,
    isStreaming,
    sessionEnded,
    endReason,
    endMessage,
    onboarding,
    errorBanner,
    dismissErrorBanner,
    answerOnboarding,
    timeWarning,
    dismissTimeWarning,
    endSessionLocally,
    applyEndsAt,
  };
}

async function fileToDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(reader.error ?? new Error("read fail"));
    reader.onload = () => resolve(typeof reader.result === "string" ? reader.result : "");
    reader.readAsDataURL(file);
  });
}

export default useChat;
