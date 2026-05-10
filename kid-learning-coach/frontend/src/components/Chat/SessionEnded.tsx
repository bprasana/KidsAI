import styles from "./chat.module.css";

export interface SessionEndedProps {
  reason?: string;
  message?: string;
  onOpenParent?: () => void;
}

const HEADINGS: Record<string, string> = {
  time_up: "Great job today!",
  parent_kill: "Time to take a break!",
  client_close: "See you next time!",
  error: "Let's try again later",
};

const ICONS: Record<string, string> = {
  time_up: "🎉",
  parent_kill: "👋",
  client_close: "👋",
  error: "💛",
};

export default function SessionEnded({ reason, message, onOpenParent }: SessionEndedProps) {
  const heading = (reason && HEADINGS[reason]) || "See you next time!";
  const icon = (reason && ICONS[reason]) || "👋";
  const body = message ?? "Your learning time is done. Come back soon!";

  return (
    <main
      className={styles.statusScreen}
      role="status"
      aria-live="polite"
      data-testid="session-ended"
      data-end-reason={reason ?? "unknown"}
    >
      <span className={styles.statusIcon} aria-hidden="true">
        {icon}
      </span>
      <h1 className={styles.statusHeading}>{heading}</h1>
      <p className={styles.statusText}>{body}</p>
      {onOpenParent && (
        <button type="button" className={styles.sendButton} onClick={onOpenParent}>
          Open parent page
        </button>
      )}
    </main>
  );
}
