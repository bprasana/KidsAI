import type { ReactNode } from "react";
import type { ChatMessage } from "../../types/chat";
import styles from "./chat.module.css";

export interface MessageBubbleProps {
  message: ChatMessage;
  isKid: boolean;
  /**
   * Phase 9.2 — slot rendered immediately AFTER the bubble (and inside the
   * same row) so {@link TurnReactionRow} can sit under each completed
   * assistant message without expanding the bubble itself. The parent
   * component decides when to populate this (only for completed assistant
   * messages with a known ``turn_id`` — never on user messages or while a
   * message is still streaming).
   */
  footer?: ReactNode;
}

export default function MessageBubble({ message, isKid, footer }: MessageBubbleProps) {
  const rowClass = isKid ? styles.rowKid : styles.rowAssistant;
  const bubbleClass = isKid ? styles.bubbleKid : styles.bubbleAssistant;
  const speaker = isKid ? "You" : "Buddy";
  const ariaLabel = `${speaker} said: ${message.content || (message.imageThumb ? "shared a picture" : "")}`;

  const bubbleTestId = isKid ? "message-bubble-user" : "message-bubble-assistant";

  return (
    <div
      className={`${styles.row} ${rowClass}`}
      role="listitem"
      aria-label={ariaLabel}
      data-testid={bubbleTestId}
      style={footer ? { flexDirection: "column", alignItems: isKid ? "flex-end" : "flex-start" } : undefined}
    >
      <div style={{ display: "flex", gap: "0.5rem", alignItems: "flex-end", width: "100%", justifyContent: isKid ? "flex-end" : "flex-start" }}>
        {!isKid && (
          <span className={styles.bubbleAvatar} aria-hidden="true">
            🌟
          </span>
        )}
        <div className={`${styles.bubble} ${bubbleClass}`} data-testid="bubble">
          {message.content && <span>{message.content}</span>}
          {message.imageThumb && (
            <img
              className={styles.thumb}
              src={message.imageThumb}
              alt={isKid ? "Picture you shared" : "Picture from Buddy"}
            />
          )}
        </div>
      </div>
      {footer}
    </div>
  );
}
