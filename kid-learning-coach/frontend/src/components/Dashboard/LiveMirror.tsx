import { useEffect, useRef, useState } from "react";
import styles from "./dashboard.module.css";
import { useLiveMirror } from "../../hooks/useLiveMirror";
import KillSwitch from "./KillSwitch";

export interface LiveMirrorProps {
  childSessionId: string | null;
  jwt: string | null;
  /** True iff a kid WS is currently open, derived from `/live/sessions`. */
  hasOpenWs?: boolean;
  /** Used by the kill-switch confirm modal. */
  onKillSession?: (childSessionId: string) => Promise<void>;
}

export default function LiveMirror({
  childSessionId,
  jwt,
  hasOpenWs,
  onKillSession,
}: LiveMirrorProps) {
  const { messages, status, ended, timeWarningMinutes, lastExtension } =
    useLiveMirror({ childSessionId, jwt });

  const scrollRef = useRef<HTMLDivElement | null>(null);
  const [extensionToast, setExtensionToast] = useState<string | null>(null);
  const lastExtensionRef = useRef<string | null>(null);

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    el.scrollTop = el.scrollHeight;
  }, [messages.length]);

  useEffect(() => {
    if (!lastExtension) return;
    if (lastExtension.ts === lastExtensionRef.current) return;
    lastExtensionRef.current = lastExtension.ts;
    const minsLabel =
      lastExtension.minutes_added != null
        ? ` ${lastExtension.minutes_added} more minutes`
        : "";
    setExtensionToast(`Session extended${minsLabel}.`);
    const t = setTimeout(() => setExtensionToast(null), 4000);
    return () => clearTimeout(t);
  }, [lastExtension]);

  const onlinePill = computeOnlinePill(status, hasOpenWs, ended);

  // We expose two data-testid handles:
  //  - `live-chat-frame` on the outer card for backwards-compat with the
  //    Phase 6 Playwright suite.
  //  - `parent-live-mirror-{csid}` on the inner content wrapper for the
  //    Phase 9.2 spec.
  return (
    <section
      className={styles.card}
      aria-labelledby="live-mirror-title"
      aria-live="polite"
      data-testid="live-chat-frame"
      data-live-active={
        status === "open" && !ended && hasOpenWs ? "true" : "false"
      }
    ><div
      data-testid={
        childSessionId
          ? `parent-live-mirror-${childSessionId}`
          : "parent-live-mirror-empty"
      }
      style={{ display: "contents" }}
    >
      <header className={styles.cardHeader}>
        <h2 id="live-mirror-title" className={styles.cardTitle}>
          Live chat
        </h2>
        <span
          className={`${styles.statusPill} ${onlinePill.className}`}
          aria-label={onlinePill.ariaLabel}
        >
          {onlinePill.label}
        </span>
      </header>

      {!childSessionId && (
        <p className={styles.muted}>
          No live session right now. The mirror activates when your kid is
          actively chatting.
        </p>
      )}

      {childSessionId && (
        <>
          {timeWarningMinutes != null && (
            <div role="status" className={styles.noticeBanner}>
              {timeWarningMinutes} min remaining in this session.
            </div>
          )}
          {extensionToast && (
            <div role="status" className={styles.noticeBanner}>
              {extensionToast}
            </div>
          )}
          {ended && (
            <div role="status" className={styles.noticeBanner}>
              Session ended.
            </div>
          )}

          <div
            ref={scrollRef}
            className={styles.transcript}
            aria-label="Live transcript"
            data-testid="live-transcript"
          >
            {messages.length === 0 ? (
              <p className={styles.muted}>Waiting for the first message…</p>
            ) : (
              messages.map((m) => (
                <div
                  key={m.id}
                  className={
                    m.role === "assistant"
                      ? styles.transcriptAssistant
                      : styles.transcriptUser
                  }
                  data-testid="live-transcript-line"
                  data-line-role={m.role}
                  data-pending={m.pending ? "true" : "false"}
                >
                  <strong>{m.role === "assistant" ? "Buddy" : "Kid"}:</strong>{" "}
                  {m.text}
                </div>
              ))
            )}
          </div>

          {onKillSession && (
            <div
              className={styles.heroActions}
              data-testid={`parent-live-mirror-kill-${childSessionId}`}
            >
              <KillSwitch
                childSessionId={childSessionId}
                onKill={onKillSession}
                label="End session now"
                disabled={ended}
              />
            </div>
          )}
        </>
      )}
      </div>
    </section>
  );
}

interface OnlinePill {
  label: string;
  ariaLabel: string;
  className: string;
}

function computeOnlinePill(
  status: "connecting" | "open" | "closed",
  hasOpenWs: boolean | undefined,
  ended: boolean,
): OnlinePill {
  if (ended) {
    return {
      label: "Session ended",
      ariaLabel: "Session has ended",
      className: styles.statusOff,
    };
  }
  if (hasOpenWs === false) {
    return {
      label: "Kid offline",
      ariaLabel: "Kid is currently offline",
      className: styles.statusOff,
    };
  }
  if (status === "open") {
    return {
      label: "Kid online",
      ariaLabel: "Kid is currently online",
      className: styles.statusOn,
    };
  }
  if (status === "connecting") {
    return {
      label: "Connecting…",
      ariaLabel: "Connecting to live mirror",
      className: styles.statusOff,
    };
  }
  return {
    label: "Disconnected",
    ariaLabel: "Disconnected from live mirror",
    className: styles.statusOff,
  };
}
