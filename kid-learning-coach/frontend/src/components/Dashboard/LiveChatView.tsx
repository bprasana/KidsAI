import { useEffect, useRef } from "react";
import styles from "./dashboard.module.css";
import {
  useParentWebSocket,
  type LiveTranscriptLine,
} from "../../hooks/useParentWebSocket";

export interface LiveChatViewProps {
  jwt: string | null;
  childSessionId: string | null;
}

export default function LiveChatView({
  jwt,
  childSessionId,
}: LiveChatViewProps) {
  const { status, transcript, connected } = useParentWebSocket(
    jwt,
    childSessionId,
  );
  const scrollRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    el.scrollTop = el.scrollHeight;
  }, [transcript.length]);

  return (
    <section
      className={styles.card}
      aria-labelledby="live-chat-title"
      aria-live="polite"
      data-testid="live-chat-frame"
      data-live-active={status?.active ? "true" : "false"}
    >
      <header className={styles.cardHeader}>
        <h2 id="live-chat-title" className={styles.cardTitle}>
          Live chat
        </h2>
        <span
          className={`${styles.statusPill} ${
            status?.active ? styles.statusOn : styles.statusOff
          }`}
          aria-label={
            status?.active ? "Child session is active" : "No active session"
          }
          data-testid="live-status-pill"
        >
          {status?.active ? "Live" : "Idle"}
        </span>
      </header>

      <div role="status" className={styles.muted}>
        {connected
          ? "Connected — read-only view of your child's session."
          : "Reconnecting…"}
      </div>

      <div className={styles.noticeBanner} role="note">
        Live transcript streaming requires the parent live-chat endpoint
        (coming soon). For now, this view shows session activity.
      </div>

      <div
        ref={scrollRef}
        className={styles.transcript}
        aria-label="Recent transcript lines"
        data-testid="live-transcript"
      >
        {transcript.length === 0 ? (
          <p className={styles.muted}>No messages yet.</p>
        ) : (
          transcript.map((line: LiveTranscriptLine) => (
            <div
              key={line.id}
              className={
                line.role === "assistant"
                  ? styles.transcriptAssistant
                  : styles.transcriptUser
              }
              data-testid="live-transcript-line"
              data-line-role={line.role}
            >
              <strong>{line.role === "assistant" ? "Buddy" : "Kid"}:</strong>{" "}
              {line.text}
            </div>
          ))
        )}
      </div>
    </section>
  );
}
