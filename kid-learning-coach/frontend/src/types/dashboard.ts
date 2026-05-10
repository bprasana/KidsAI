/**
 * Shared TypeScript types for the parent dashboard surface.
 *
 * These mirror the backend Pydantic shapes one-for-one. Keep this file
 * narrow: only types that are reused across hooks + components.
 */

/** Per-session summary card returned by `GET /api/dashboard/sessions/{child_id}`. */
export interface SessionSummary {
  child_session_id: string;
  started_at: string; // ISO-8601
  ended_at: string | null;
  ends_at?: string | null; // backend may not send this on report-summary; live list does
  end_reason: string | null;
  duration_minutes: number;
  has_compiled_report: boolean;
  extended_count?: number;
}

/** Per-active-session info from `GET /api/dashboard/live/sessions`. */
export interface LiveSessionInfo {
  child_session_id: string;
  child_id: string;
  started_at: string; // ISO-8601
  ends_at: string; // ISO-8601
  /**
   * The Phase 9.1 backend currently does not return last_activity_at;
   * we keep the field optional so the frontend can adopt it cleanly when
   * the sibling lifecycle agent ships it.
   */
  last_activity_at?: string | null;
  is_active: boolean;
  has_open_ws: boolean;
  extended_count: number;
}

/** Live-mirror WS frame shape (parent-side, read-only). */
export type LiveMirrorFrameType =
  | "user_turn"
  | "assistant_turn"
  | "token"
  | "time_warning"
  | "session_extended"
  | "session_end";

export interface LiveMirrorFrame {
  type: LiveMirrorFrameType;
  text: string;
  timestamp: string;
  turn_id: string | null;
  metadata?: Record<string, unknown>;
}

/** Aggregate feedback returned by `GET /api/dashboard/feedback`. */
export interface ParentFeedbackSummary {
  /** The backend currently returns `child_id`; some specs reference `child_id_hash`.
   *  Field is here as `child_id` to match what we actually receive. */
  child_id: string;
  window_days: number;
  window_start?: string;
  window_end?: string;
  total_feedback_rows: number;
  start_mood_counts: Record<string, number>;
  turn_reaction_counts: Record<string, number>;
  end_reflection_avg_rating: number | null;
  end_reflection_count: number;
}

/** Pending-device alert shape proposed for `GET /api/dashboard/alerts`.
 *
 * The backend endpoint is not yet implemented (Phase 9.2 finding). The
 * frontend coding to this shape so the component "just works" the moment
 * the operator-dashboard sibling adds the endpoint.
 */
export interface PendingDeviceAlert {
  kind: "new_device";
  child_id: string;
  child_nickname_hint: string | null;
  device_id_hash: string;
  parent_email_hint?: string | null;
  otp_sent_at: string; // ISO-8601
}

export interface DashboardAlertsResponse {
  alerts: PendingDeviceAlert[];
}

/** A live-mirror render line — abstract chat message form. */
export interface MirrorMessage {
  id: string;
  role: "user" | "assistant" | "system";
  text: string;
  pending: boolean;
  timestamp: string;
  turn_id: string | null;
}

/** Server response shape for `GET /api/auth/grants`. */
export interface KidAccessGrantInfo {
  id: string;
  child_id: string;
  issued_at: string;
  expires_at: string;
  revoked_at: string | null;
}
