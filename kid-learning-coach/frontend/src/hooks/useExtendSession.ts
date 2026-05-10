import { useCallback, useRef, useState } from "react";
import { apiFetch, ApiError } from "../lib/api";
import { log } from "../lib/log";
import type { ExtendSessionResponseDto, SessionInfo } from "../types/chat";

/**
 * Phase 9.2 — kid-driven session extension hook.
 *
 * POSTs to ``/api/chat/extend-session`` with the current child JWT. On
 * success, the backend re-issues a child JWT bound to the SAME ``jti`` as
 * the previous one — the in-flight kid WebSocket therefore keeps working,
 * and we deliberately do NOT close + reconnect it (Phase 8 lesson: a WS
 * disconnect is no longer a session-end signal, but a needless
 * close/reopen still costs latency and produces extra log noise).
 *
 * Updates the in-memory ``SessionInfo`` (``jwt`` + ``endsAt`` + the optional
 * ``extendedCount``) via the supplied {@link UseExtendSessionOptions.onUpdate}
 * callback so the SessionTimer's "minutes remaining" reflection stays
 * accurate without a re-fetch.
 *
 * Strict-Mode-safe: every mutation lives inside ``useCallback`` and the
 * setState updaters are pure (no ref mutation inside them; the in-flight
 * guard uses a separate ref check before the call).
 */
export type ExtendSessionMinutes = 15 | 30 | 45;

export interface UseExtendSessionOptions {
  session: SessionInfo | undefined;
  onUpdate: (next: {
    jwt: string;
    endsAt: number;
    extendedCount: number;
  }) => void;
}

export interface ExtendSessionError {
  /** HTTP status from the backend (or ``undefined`` for network errors). */
  status?: number;
  message: string;
  /** Convenience flag — true on a 400 cap-reached / invalid-minutes error. */
  capReached: boolean;
  /** True on a 410 expired/ended session. */
  expired: boolean;
}

export interface UseExtendSessionResult {
  requestExtension: (
    minutes: ExtendSessionMinutes,
  ) => Promise<ExtendSessionResponseDto | null>;
  pending: boolean;
  error: ExtendSessionError | null;
  lastResult: ExtendSessionResponseDto | null;
}

function parseEndsAt(value: string | number): number {
  if (typeof value === "number") {
    return value < 1e12 ? value * 1000 : value;
  }
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : Date.now();
}

export function useExtendSession({
  session,
  onUpdate,
}: UseExtendSessionOptions): UseExtendSessionResult {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<ExtendSessionError | null>(null);
  const [lastResult, setLastResult] = useState<ExtendSessionResponseDto | null>(
    null,
  );

  // Latest session/onUpdate kept in refs so callers (TimeWarningPrompt) can
  // bind once at mount without us regenerating the callback identity on
  // every parent re-render.
  const sessionRef = useRef<SessionInfo | undefined>(session);
  sessionRef.current = session;
  const onUpdateRef = useRef(onUpdate);
  onUpdateRef.current = onUpdate;

  // Guard against double-firing under React 18 Strict Mode (effects + state
  // updates run twice in dev). A boolean ref is the standard pattern; it
  // lives outside the setState updater.
  const inflightRef = useRef(false);

  const requestExtension = useCallback(
    async (
      minutes: ExtendSessionMinutes,
    ): Promise<ExtendSessionResponseDto | null> => {
      const current = sessionRef.current;
      if (!current) {
        log.warn("extend_session.skip.no_session");
        return null;
      }
      if (inflightRef.current) {
        log.debug("extend_session.skip.inflight");
        return null;
      }
      inflightRef.current = true;
      setPending(true);
      setError(null);
      try {
        const resp = await apiFetch<ExtendSessionResponseDto>(
          "/api/chat/extend-session",
          {
            method: "POST",
            jwt: current.jwt,
            body: { minutes },
          },
        );
        const newEndsAt = parseEndsAt(resp.ends_at);
        // Pure update — caller patches its own SessionInfo state.
        onUpdateRef.current({
          jwt: resp.jwt,
          endsAt: newEndsAt,
          extendedCount: resp.extended_count,
        });
        setLastResult(resp);
        return resp;
      } catch (err) {
        const status = err instanceof ApiError ? err.status : undefined;
        const message =
          err instanceof Error ? err.message : "Could not extend session.";
        const next: ExtendSessionError = {
          status,
          message,
          capReached: status === 400,
          expired: status === 410,
        };
        setError(next);
        log.warn("extend_session.fail", { status });
        return null;
      } finally {
        inflightRef.current = false;
        setPending(false);
      }
    },
    [],
  );

  return { requestExtension, pending, error, lastResult };
}

export default useExtendSession;
