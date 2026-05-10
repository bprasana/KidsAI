import { useCallback, useState } from "react";
import type { StartMood } from "../../types/chat";
import styles from "./chat.module.css";

export interface StartMoodPickerProps {
  /** Fire-and-forget POST helper from {@link useKidFeedback}. */
  onSelect: (mood: StartMood) => void;
  /** Optional skip handler — no payload sent on skip. */
  onSkip: () => void;
}

interface MoodOption {
  mood: StartMood;
  emoji: string;
  label: string;
}

const MOODS: ReadonlyArray<MoodOption> = [
  { mood: "happy", emoji: "😀", label: "happy" },
  { mood: "tired", emoji: "😴", label: "tired" },
  { mood: "curious", emoji: "🤔", label: "curious" },
  { mood: "sad", emoji: "😢", label: "sad" },
  { mood: "frustrated", emoji: "😤", label: "frustrated" },
];

/**
 * Phase 9.2 — start-of-session mood emoji picker.
 *
 * Renders ONCE at session start, before the chat input is fully revealed.
 * Single-use: once the kid picks (or skips), the parent component drops
 * this overlay and never re-renders it for the same session.
 *
 * The actual single-use enforcement lives in the parent (ChatContainer)
 * which keeps a per-session "moodPickerHandled" flag so a remount under
 * Strict Mode doesn't accidentally re-show the picker.
 */
export default function StartMoodPicker({ onSelect, onSkip }: StartMoodPickerProps) {
  // Local "already-clicked" guard so a fast double-tap doesn't fire two
  // POSTs. Lives outside the setState updater to stay Strict-Mode-safe.
  const [done, setDone] = useState(false);

  const pick = useCallback(
    (mood: StartMood) => {
      if (done) return;
      setDone(true);
      onSelect(mood);
    },
    [done, onSelect],
  );

  const skip = useCallback(() => {
    if (done) return;
    setDone(true);
    onSkip();
  }, [done, onSkip]);

  return (
    <div
      className={styles.moodOverlay}
      role="dialog"
      aria-modal="true"
      aria-labelledby="kid-start-mood-heading"
      data-testid="kid-start-mood-picker"
    >
      <div className={styles.moodCard}>
        <h2 className={styles.moodHeading} id="kid-start-mood-heading">
          How are you feeling today?
        </h2>
        <p className={styles.moodSubhead}>Pick the one that fits — or tap "Maybe later".</p>
        <div className={styles.moodGrid} role="group" aria-labelledby="kid-start-mood-heading">
          {MOODS.map((m) => (
            <button
              key={m.mood}
              type="button"
              className={styles.moodChip}
              onClick={() => pick(m.mood)}
              disabled={done}
              data-testid={`kid-start-mood-${m.mood}`}
              aria-label={`I'm feeling ${m.label}`}
            >
              <span className={styles.moodChipEmoji} aria-hidden="true">
                {m.emoji}
              </span>
              <span>{m.label}</span>
            </button>
          ))}
        </div>
        <button
          type="button"
          className={styles.moodSkip}
          onClick={skip}
          disabled={done}
          data-testid="kid-start-mood-skip"
        >
          Maybe later
        </button>
      </div>
    </div>
  );
}
