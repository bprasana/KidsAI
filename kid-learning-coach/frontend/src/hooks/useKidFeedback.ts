import { useCallback, useRef } from "react";
import { apiFetch, ApiError } from "../lib/api";
import { log } from "../lib/log";
import type {
  EndReflectionPayload,
  FeedbackResponse,
  StartMoodPayload,
  TurnReactionPayload,
} from "../types/chat";

/**
 * Phase 9.2 — kid feedback POST helper.
 *
 * Backend contract: ``POST /api/chat/feedback`` with a child JWT, body
 * ``{kind, payload}``. The endpoint dedupes ``turn_reaction`` rows on the
 * ``(child_session_id, turn_id)`` tuple inside a 30s window, so re-clicking
 * the same reaction is safe and the UI can be optimistic.
 *
 * This hook is intentionally fire-and-forget for the kid: failures only log
 * and never throw to the UI (a missing feedback row should not break the
 * chat). The single exception is when the calling component wants the
 * resolved {@link FeedbackResponse} (e.g. to show a toast); the returned
 * promise still resolves — to ``null`` on failure — so callers can ``await``
 * without a try/catch.
 *
 * Visibility-aware: when ``document.visibilityState === "hidden"`` we drop
 * the request on the floor. Mood / reflection POSTs that fire on tab-close
 * would otherwise hit a torn-down child session and produce noise without
 * benefitting the parent dashboard.
 */
export interface UseKidFeedbackResult {
  postStartMood: (payload: StartMoodPayload) => Promise<FeedbackResponse | null>;
  postTurnReaction: (
    payload: TurnReactionPayload,
  ) => Promise<FeedbackResponse | null>;
  postEndReflection: (
    payload: EndReflectionPayload,
  ) => Promise<FeedbackResponse | null>;
}

interface UseKidFeedbackOptions {
  jwt: string | undefined;
}

function isHidden(): boolean {
  if (typeof document === "undefined") return false;
  return document.visibilityState === "hidden";
}

export function useKidFeedback({ jwt }: UseKidFeedbackOptions): UseKidFeedbackResult {
  // Keep the latest JWT in a ref so a long-lived component (TurnReactionRow,
  // EndReflectionPicker) always POSTs with the freshest token even after a
  // session-extend call rotated it. Avoids stale-closure 401s.
  const jwtRef = useRef<string | undefined>(jwt);
  jwtRef.current = jwt;

  const post = useCallback(
    async <Kind extends "start_mood" | "turn_reaction" | "end_reflection">(
      kind: Kind,
      payload: Record<string, unknown>,
    ): Promise<FeedbackResponse | null> => {
      const token = jwtRef.current;
      if (!token) {
        log.debug("kid_feedback.skip.no_jwt", { kind });
        return null;
      }
      if (isHidden()) {
        log.debug("kid_feedback.skip.hidden", { kind });
        return null;
      }
      try {
        const resp = await apiFetch<FeedbackResponse>("/api/chat/feedback", {
          method: "POST",
          jwt: token,
          body: { kind, payload },
        });
        return resp;
      } catch (err) {
        log.warn("kid_feedback.post_fail", {
          kind,
          status: err instanceof ApiError ? err.status : undefined,
          error: err instanceof Error ? err.name : "unknown",
        });
        return null;
      }
    },
    [],
  );

  const postStartMood = useCallback(
    (payload: StartMoodPayload) =>
      post("start_mood", payload as unknown as Record<string, unknown>),
    [post],
  );
  const postTurnReaction = useCallback(
    (payload: TurnReactionPayload) =>
      post("turn_reaction", payload as unknown as Record<string, unknown>),
    [post],
  );
  const postEndReflection = useCallback(
    (payload: EndReflectionPayload) =>
      post("end_reflection", payload as unknown as Record<string, unknown>),
    [post],
  );

  return { postStartMood, postTurnReaction, postEndReflection };
}

export default useKidFeedback;
