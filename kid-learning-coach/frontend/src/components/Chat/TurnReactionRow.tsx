import { useCallback, useState } from "react";
import type { TurnReaction } from "../../types/chat";
import styles from "./chat.module.css";

export interface TurnReactionRowProps {
  /** ``turn_id`` from the orchestrator's ``done`` frame. */
  turnId: string;
  /** POST helper from {@link useKidFeedback}. */
  onReact: (turnId: string, reaction: TurnReaction) => void;
  /**
   * True if this is the FIRST reaction the kid has clicked in the whole
   * session — parent passes this through so the row can show the
   * "Thanks for telling Buddy!" micro-feedback once.
   */
  isFirstSessionReaction: boolean;
}

interface ReactionOption {
  reaction: TurnReaction;
  emoji: string;
  label: string;
}

const REACTIONS: ReadonlyArray<ReactionOption> = [
  { reaction: "thumbs_up", emoji: "👍", label: "Thumbs up" },
  { reaction: "confused", emoji: "🤔", label: "I'm confused" },
  { reaction: "loved_it", emoji: "🤩", label: "Loved it!" },
];

/**
 * Phase 9.2 — per-turn reaction row.
 *
 * Rendered UNDER each completed assistant message (the parent decides not
 * to render this on streaming messages or user messages). Each click POSTs
 * a ``turn_reaction`` feedback row; backend dedupes within 30s on the
 * ``(child_session_id, turn_id)`` tuple, so re-clicking the same chip is
 * safe and the kid can change their mind.
 *
 * State is intentionally local — the highlighted reaction is purely a
 * visual hint; the source of truth is the backend's last-write-wins row.
 */
export default function TurnReactionRow({
  turnId,
  onReact,
  isFirstSessionReaction,
}: TurnReactionRowProps) {
  const [selected, setSelected] = useState<TurnReaction | null>(null);

  const click = useCallback(
    (reaction: TurnReaction) => {
      // Pure: branch + state set BEFORE POST. The POST is fire-and-forget
      // so the UI doesn't wait on the network.
      setSelected(reaction);
      onReact(turnId, reaction);
    },
    [onReact, turnId],
  );

  // Show the micro-feedback only the first time the kid reacts in the
  // session AND only after they've actually clicked something here.
  const showThanks = isFirstSessionReaction && selected !== null;

  return (
    <div
      className={styles.reactionRow}
      role="group"
      aria-label="React to this answer"
      data-testid={`kid-turn-reaction-${turnId}`}
    >
      {REACTIONS.map((r) => {
        const isOn = selected === r.reaction;
        const cls = isOn
          ? `${styles.reactionChip} ${styles.reactionChipSelected}`
          : styles.reactionChip;
        return (
          <button
            key={r.reaction}
            type="button"
            className={cls}
            onClick={() => click(r.reaction)}
            aria-label={r.label}
            aria-pressed={isOn}
            data-testid={`kid-turn-reaction-${turnId}-${r.reaction}`}
          >
            <span aria-hidden="true">{r.emoji}</span>
          </button>
        );
      })}
      {showThanks && (
        <span className={styles.reactionThanks} role="status">
          Thanks for telling Buddy!
        </span>
      )}
    </div>
  );
}
