import styles from "./chat.module.css";

export interface TypingIndicatorProps {
  label?: string;
}

export default function TypingIndicator({
  label = "Buddy is thinking…",
}: TypingIndicatorProps) {
  return (
    <div
      className={styles.typing}
      role="status"
      aria-live="polite"
      aria-label={label}
      data-testid="typing-indicator"
    >
      <span className={styles.typingDots} aria-hidden="true">
        <span />
        <span />
        <span />
      </span>
      <span>{label}</span>
    </div>
  );
}
