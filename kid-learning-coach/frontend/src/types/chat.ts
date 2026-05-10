export interface ChatMessage {
  id: string;
  role: "user" | "assistant" | "system";
  content: string;
  imageThumb?: string;
  pending?: boolean;
  timestamp: number;
  /**
   * Phase 9.2: server-assigned per-turn id so the kid UI can tag a
   * ``turn_reaction`` feedback row to the exact assistant message. Filled in
   * from the streaming ``token`` frames and finalized by the ``done`` frame.
   * Always undefined for user messages.
   */
  turnId?: string;
}

export interface SessionInfo {
  childSessionId: string;
  jwt: string;
  wsUrl: string;
  endsAt: number;
  /** Number of times this session has already been extended. */
  extendedCount?: number;
}

export interface DeviceFingerprint {
  user_agent: string;
  screen: string;
  tz: string;
  lang: string;
}

export interface OnboardingState {
  step: number;
  total: number;
  question: string;
  options?: string[];
}

/**
 * Phase 9.2: payload the backend pushes when the kid is ~5 minutes from
 * session end. The kid UI surfaces this as a friendly modal with extend +
 * stop CTAs. One-shot per session.
 */
export interface TimeWarningState {
  minutesRemaining: number;
  canExtend: boolean;
}

export type ServerFrame =
  | { type: "token"; text: string; turn_id?: string }
  | { type: "done"; turn_id?: string }
  | { type: "typing"; value: boolean }
  | { type: "session_end"; reason: string; message: string }
  | {
      type: "onboarding_step";
      step: number;
      total: number;
      question: string;
      options?: string[];
    }
  | { type: "onboarding_done" }
  | { type: "error"; message: string }
  | { type: "time_warning"; minutes_remaining: number; can_extend: boolean }
  | {
      type: "session_extended";
      ends_at: string | number;
      minutes_added?: number;
      extended_count?: number;
    };

export type ClientFrame =
  | { type: "user_message"; content: string }
  | { type: "user_image"; image_id: string; caption?: string }
  | { type: "onboarding_answer"; step: number; answer: string };

// ---------------------------------------------------------------------------
// Phase 9.2 — kid feedback contract for POST /api/chat/feedback.

export type StartMood = "happy" | "tired" | "curious" | "sad" | "frustrated";
export type TurnReaction = "thumbs_up" | "confused" | "loved_it";
export type EndReflectionTag =
  | "learning"
  | "playing"
  | "together"
  | "challenge"
  | "creativity";

export type FeedbackKind = "start_mood" | "turn_reaction" | "end_reflection";

export interface StartMoodPayload {
  mood: StartMood;
}

export interface TurnReactionPayload {
  turn_id: string;
  reaction: TurnReaction;
}

export interface EndReflectionPayload {
  rating: number;
  note?: string;
}

export type FeedbackPayload =
  | { kind: "start_mood"; payload: StartMoodPayload }
  | { kind: "turn_reaction"; payload: TurnReactionPayload }
  | { kind: "end_reflection"; payload: EndReflectionPayload };

export interface FeedbackResponse {
  accepted: boolean;
  deduplicated?: boolean;
  feedback_id?: string | null;
}

// ---------------------------------------------------------------------------
// Phase 9.2 — POST /api/chat/extend-session contract.

export interface ExtensionHistoryEntry {
  at: string;
  minutes: number;
  requester: "child" | "parent" | "system";
}

export interface ExtendSessionResponseDto {
  ends_at: string;
  extended_count: number;
  jwt: string;
  minutes_added: number;
  history: ExtensionHistoryEntry[];
}
