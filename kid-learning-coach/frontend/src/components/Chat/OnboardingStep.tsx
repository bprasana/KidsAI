import { useState, type FormEvent } from "react";
import styles from "./chat.module.css";

export interface OnboardingStepProps {
  step: number;
  total: number;
  question: string;
  options?: string[];
  onAnswer: (answer: string) => void;
}

export default function OnboardingStep({
  step,
  total,
  question,
  options,
  onAnswer,
}: OnboardingStepProps) {
  const [draft, setDraft] = useState("");
  const hasOptions = Array.isArray(options) && options.length > 0;

  const submit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const value = draft.trim();
    if (!value) return;
    onAnswer(value);
    setDraft("");
  };

  return (
    <section
      className={styles.onboardingCard}
      aria-labelledby="onboarding-question"
      data-testid="onboarding-step"
    >
      <p className={styles.onboardingProgress}>
        Question {step} of {total}
      </p>
      <h2 className={styles.onboardingQuestion} id="onboarding-question">
        {question}
      </h2>
      {hasOptions ? (
        <div className={styles.onboardingOptions} role="group" aria-labelledby="onboarding-question">
          {options!.map((opt) => (
            <button
              key={opt}
              type="button"
              className={styles.optionButton}
              onClick={() => onAnswer(opt)}
              data-testid="onboarding-option"
              data-onboarding-option={opt}
            >
              {opt}
            </button>
          ))}
        </div>
      ) : (
        <form className={styles.onboardingFreeForm} onSubmit={submit}>
          <input
            className={styles.input}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            aria-label="Your answer"
            placeholder="Type your answer"
            autoComplete="off"
            data-testid="onboarding-input"
          />
          <button
            type="submit"
            className={styles.sendButton}
            disabled={draft.trim().length === 0}
            data-testid="onboarding-submit"
          >
            Next
          </button>
        </form>
      )}
    </section>
  );
}
