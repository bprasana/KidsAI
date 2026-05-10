import { useCallback, useState } from "react";
import type { EndReflectionPayload, EndReflectionTag } from "../../types/chat";
import styles from "./chat.module.css";

export interface EndReflectionPickerProps {
  /** Fire-and-forget POST helper from {@link useKidFeedback}. */
  onSubmit: (payload: EndReflectionPayload) => void;
  /** Skip path — no payload sent. */
  onSkip: () => void;
}

interface TagOption {
  tag: EndReflectionTag;
  emoji: string;
  label: string;
}

const TAGS: ReadonlyArray<TagOption> = [
  { tag: "learning", emoji: "🧠", label: "learning" },
  { tag: "playing", emoji: "🎮", label: "playing" },
  { tag: "together", emoji: "🤝", label: "together" },
  { tag: "challenge", emoji: "💪", label: "challenge" },
  { tag: "creativity", emoji: "🎨", label: "creativity" },
];

type Step = "rating" | "tag";

/**
 * Phase 9.2 — end-of-session reflection.
 *
 * Two-step picker:
 *
 *   1. "How was Buddy today? ⭐" — 1-5 star picker. Required.
 *   2. Optional one-tap follow-up: "What was your favorite part?" with
 *      five tag chips. Skippable.
 *
 * On submit, POSTs ``{rating, note?}`` where ``note`` is the chosen tag
 * (or undefined if skipped). The picker is shown ONCE per session — the
 * parent transitions to the warm-goodbye state once it fires.
 */
export default function EndReflectionPicker({ onSubmit, onSkip }: EndReflectionPickerProps) {
  const [step, setStep] = useState<Step>("rating");
  const [rating, setRating] = useState<number>(0);
  const [tag, setTag] = useState<EndReflectionTag | null>(null);
  const [submitted, setSubmitted] = useState(false);

  const pickStar = useCallback((value: number) => {
    setRating(value);
  }, []);

  const goToTagStep = useCallback(() => {
    if (rating < 1 || rating > 5) return;
    setStep("tag");
  }, [rating]);

  const submit = useCallback(() => {
    if (submitted) return;
    if (rating < 1 || rating > 5) return;
    setSubmitted(true);
    const payload: EndReflectionPayload = { rating };
    if (tag) payload.note = tag;
    onSubmit(payload);
  }, [onSubmit, rating, submitted, tag]);

  const skip = useCallback(() => {
    if (submitted) return;
    setSubmitted(true);
    onSkip();
  }, [onSkip, submitted]);

  return (
    <section
      className={styles.reflectionCard}
      role="region"
      aria-labelledby="kid-end-reflection-heading"
      data-testid="kid-end-reflection"
    >
      {step === "rating" && (
        <>
          <h2 className={styles.modalHeading} id="kid-end-reflection-heading">
            How was Buddy today? ⭐
          </h2>
          <div
            className={styles.starRow}
            role="radiogroup"
            aria-label="Rating from 1 to 5 stars"
          >
            {[1, 2, 3, 4, 5].map((n) => {
              const isOn = rating >= n;
              return (
                <button
                  key={n}
                  type="button"
                  className={
                    isOn
                      ? `${styles.starButton} ${styles.starButtonOn}`
                      : styles.starButton
                  }
                  onClick={() => pickStar(n)}
                  aria-label={`${n} star${n === 1 ? "" : "s"}`}
                  aria-checked={rating === n}
                  role="radio"
                  data-testid={`kid-end-reflection-rating-${n}`}
                >
                  ★
                </button>
              );
            })}
          </div>
          <div className={styles.reflectionActions}>
            <button
              type="button"
              className={styles.modalPrimary}
              onClick={goToTagStep}
              disabled={rating < 1 || submitted}
              data-testid="kid-end-reflection-next"
            >
              Next
            </button>
            <button
              type="button"
              className={styles.modalSecondary}
              onClick={skip}
              disabled={submitted}
              data-testid="kid-end-reflection-skip"
            >
              Skip
            </button>
          </div>
        </>
      )}

      {step === "tag" && (
        <>
          <h2 className={styles.modalHeading} id="kid-end-reflection-heading">
            What was your favorite part?
          </h2>
          <div className={styles.tagGrid} role="radiogroup">
            {TAGS.map((t) => {
              const isOn = tag === t.tag;
              const cls = isOn
                ? `${styles.tagChip} ${styles.tagChipSelected}`
                : styles.tagChip;
              return (
                <button
                  key={t.tag}
                  type="button"
                  className={cls}
                  onClick={() => setTag(t.tag)}
                  aria-checked={isOn}
                  role="radio"
                  data-testid={`kid-end-reflection-tag-${t.tag}`}
                >
                  <span className={styles.tagChipEmoji} aria-hidden="true">
                    {t.emoji}
                  </span>
                  <span>{t.label}</span>
                </button>
              );
            })}
          </div>
          <div className={styles.reflectionActions}>
            <button
              type="button"
              className={styles.modalPrimary}
              onClick={submit}
              disabled={submitted}
              data-testid="kid-end-reflection-submit"
            >
              Done
            </button>
            <button
              type="button"
              className={styles.modalSecondary}
              onClick={submit}
              disabled={submitted}
              data-testid="kid-end-reflection-tag-skip"
            >
              Skip this part
            </button>
          </div>
        </>
      )}
    </section>
  );
}
