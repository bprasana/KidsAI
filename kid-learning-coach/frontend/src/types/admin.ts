// Phase 9.2 — TS contracts mirroring backend `services.metrics_service` and
// `routes.admin_routes`. Keep in sync with:
//   backend/services/metrics_service.py :: AdminMetrics, FeedbackSentimentSummary,
//     SessionsPerDayBucket, TokenSpendByCallKind
//   backend/routes/admin_routes.py     :: MetricEventOut, MetricEventsPage

export interface SessionsPerDayBucket {
  date: string; // YYYY-MM-DD
  count: number;
}

export interface TokenSpendByCallKind {
  call_kind: string;
  input_tokens: number;
  output_tokens: number;
  cached_tokens: number;
  calls: number;
}

export interface FeedbackSentimentSummary {
  start_mood_counts: Record<string, number>;
  turn_reaction_counts: Record<string, number>;
  end_reflection_avg_rating: number | null;
  end_reflection_count: number;
  total_feedback_rows: number;
}

export interface AdminMetrics {
  window_days: number;
  window_start: string; // ISO
  window_end: string; // ISO

  dau: number;
  wau: number;

  sessions_total: number;
  sessions_per_day: SessionsPerDayBucket[];
  avg_session_minutes: number | null;

  gemini_tokens_in_total: number;
  gemini_tokens_out_total: number;
  gemini_tokens_by_call_kind: TokenSpendByCallKind[];
  gemini_estimated_cost_usd: number;

  otp_success_rate: number | null;
  otp_send_count: number;
  new_device_otp_count: number;

  error_rate: number | null;
  error_event_count: number;
  audit_event_count: number;

  feedback_sentiment_summary: FeedbackSentimentSummary;
}

export interface MetricEventOut {
  id: string;
  ts: string; // ISO
  event_type: string;
  actor_type: string;
  parent_id_hash: string | null;
  child_id_hash: string | null;
  child_session_id_hash: string | null;
  value_json: Record<string, unknown> | null;
}

export interface MetricEventsPage {
  events: MetricEventOut[];
  count: number;
  has_more: boolean;
}

// Window options the dashboard exposes to the operator.
export const WINDOW_DAYS = [7, 30] as const;
export type WindowDays = (typeof WINDOW_DAYS)[number];

// Filter options for the /api/admin/events drop-down. Keep this list in sync
// with the event_type strings the backend writers actually emit (see
// backend/services/metrics_service.py :: MetricEventType + ad-hoc emits).
export const EVENT_TYPE_OPTIONS = [
  "",
  "otp_sent",
  "otp_verify_success",
  "otp_verify_fail",
  "session_extended",
  "device_reused",
  "kid_feedback_recorded",
] as const;
export type EventTypeOption = (typeof EVENT_TYPE_OPTIONS)[number];

// Default events page size for the dashboard.
export const EVENTS_PAGE_SIZE = 50;

// Mood + reaction emoji legends for the sentiment card. Falls back to the raw
// key if a code shows up that isn't in the map (so the table still renders).
export const MOOD_EMOJI: Readonly<Record<string, string>> = {
  happy: "😊",
  excited: "🤩",
  curious: "🤔",
  tired: "😴",
  sad: "😢",
  frustrated: "😣",
  bored: "🥱",
  unsure: "🙃",
};

export const REACTION_EMOJI: Readonly<Record<string, string>> = {
  thumbs_up: "👍",
  thumbs_down: "👎",
  loved_it: "❤️",
  confused: "😕",
  cool: "😎",
};
