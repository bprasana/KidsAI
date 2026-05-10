import { useCallback, useEffect, useState } from "react";
import { apiFetch, ApiError } from "../lib/api";
import { log } from "../lib/log";
import type { DeviceFingerprint, SessionInfo } from "../types/chat";
import { useFingerprint } from "./useFingerprint";

export type ChildSessionStatus = "loading" | "needs_otp" | "ready" | "error";

export interface ChildSessionState {
  status: ChildSessionStatus;
  session?: SessionInfo;
  message?: string;
}

export interface ChildSessionPatch {
  jwt?: string;
  endsAt?: number;
  extendedCount?: number;
}

export interface UseChildSessionResult extends ChildSessionState {
  /**
   * Phase 9.2 — let downstream hooks (``useExtendSession``) patch the
   * in-memory ``SessionInfo`` after a successful extension. The orchestrator
   * re-uses the same ``jti`` so the existing kid WebSocket keeps working,
   * but the JWT itself rotated (new ``exp``) and the ``endsAt`` advanced —
   * the rest of the kid UI must see those updates.
   */
  updateSession: (patch: ChildSessionPatch) => void;
}

interface NeedsOtpResponse {
  requires_otp: true;
  message?: string;
}

interface ReadyResponse {
  requires_otp?: false;
  child_session_id: string;
  jwt: string;
  ws_url: string;
  ends_at: number | string;
  extended_count?: number;
}

type ChildSessionResponse = NeedsOtpResponse | ReadyResponse;

function toMillis(value: number | string): number {
  if (typeof value === "number") {
    return value < 1e12 ? value * 1000 : value;
  }
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : Date.now();
}

const APPROVAL_POLL_MS = 5000;

// Module-scoped dedupe: in React 18 StrictMode (dev) the kid mount runs the
// useEffect twice in immediate succession, which used to fire two
// ``/api/auth/child-session`` POSTs before the BE could even set the
// ``klc_device`` stability cookie. Both POSTs would land with no cookie →
// the server minted two random ``stable_id``s → two ``devices`` rows for
// the same child + same browser, and only ONE of them got a ``new_device``
// OTP (the other was suppressed by the resend-window dedupe). The kid tab
// would never unlock because its current cookie pointed at the WITHOUT-OTP
// device. The single-flight cache below collapses rapid-fire calls keyed
// by ``link_nonce`` so the second StrictMode effect re-uses the first
// effect's in-flight POST. Production builds don't hit this code path
// because StrictMode only double-fires in development, but Phase 9.3 E2E
// runs against the dev server, so this is the smallest fix.
const _inFlight: Map<string, Promise<ChildSessionResponse>> = new Map();

export function useChildSession(linkNonce: string | undefined): UseChildSessionResult {
  const fingerprint = useFingerprint();
  const [state, setState] = useState<ChildSessionState>({ status: "loading" });

  useEffect(() => {
    if (!linkNonce) {
      setState({
        status: "error",
        message: "This link looks broken. Ask your parent for a new one.",
      });
      return;
    }

    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const fp: DeviceFingerprint = fingerprint;

    const attempt = async (): Promise<void> => {
      try {
        // Single-flight dedupe — see ``_inFlight`` comment above. The
        // BE call is idempotent on the device row when the cookie is
        // already set, so we only need to dedupe the first burst of
        // calls per linkNonce.
        let pending = _inFlight.get(linkNonce);
        if (!pending) {
          pending = apiFetch<ChildSessionResponse>("/api/auth/child-session", {
            method: "POST",
            body: { link_nonce: linkNonce, fingerprint: fp },
          });
          _inFlight.set(linkNonce, pending);
          pending.finally(() => {
            // Drop ourselves if no one replaced the slot (the next poll
            // tick will create a fresh promise + register it again).
            if (_inFlight.get(linkNonce) === pending) {
              _inFlight.delete(linkNonce);
            }
          });
        }
        const resp = await pending;
        if (cancelled) return;
        if ("requires_otp" in resp && resp.requires_otp) {
          setState({
            status: "needs_otp",
            message: resp.message ?? "Ask your parent to approve this device.",
          });
          // Re-poll the idempotent start endpoint until the parent approves.
          timer = setTimeout(() => {
            if (!cancelled) void attempt();
          }, APPROVAL_POLL_MS);
          return;
        }
        const ready = resp as ReadyResponse;
        const session: SessionInfo = {
          childSessionId: ready.child_session_id,
          jwt: ready.jwt,
          wsUrl: ready.ws_url,
          endsAt: toMillis(ready.ends_at),
          extendedCount: ready.extended_count ?? 0,
        };
        setState({ status: "ready", session });
      } catch (err) {
        if (cancelled) return;
        const friendly =
          err instanceof ApiError && err.status === 404
            ? "We couldn't find this learning link. Ask your parent for a new one."
            : "We can't start your session right now. Try again in a moment.";
        log.warn("child-session.error", {
          status: err instanceof ApiError ? err.status : undefined,
        });
        setState({ status: "error", message: friendly });
      }
    };

    void attempt();

    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [linkNonce, fingerprint]);

  // Pure updater — Phase 8 lesson. The branching decision happens BEFORE the
  // updater call; the updater itself is a pure pluck-and-merge.
  const updateSession = useCallback((patch: ChildSessionPatch) => {
    if (!patch || (patch.jwt === undefined && patch.endsAt === undefined && patch.extendedCount === undefined)) {
      return;
    }
    setState((prev) => {
      if (prev.status !== "ready" || !prev.session) return prev;
      const nextSession: SessionInfo = { ...prev.session };
      if (patch.jwt !== undefined) nextSession.jwt = patch.jwt;
      if (patch.endsAt !== undefined) nextSession.endsAt = patch.endsAt;
      if (patch.extendedCount !== undefined)
        nextSession.extendedCount = patch.extendedCount;
      return { ...prev, session: nextSession };
    });
  }, []);

  return { ...state, updateSession };
}

export default useChildSession;
