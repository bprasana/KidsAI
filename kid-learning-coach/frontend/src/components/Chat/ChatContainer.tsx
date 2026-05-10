import { useCallback, useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import { useChat } from "../../hooks/useChat";
import {
  useChildSession,
  type ChildSessionPatch,
} from "../../hooks/useChildSession";
import { useExtendSession } from "../../hooks/useExtendSession";
import { useKidFeedback } from "../../hooks/useKidFeedback";
import type {
  ChatMessage,
  EndReflectionPayload,
  SessionInfo,
  StartMood,
  TurnReaction,
} from "../../types/chat";
import EndReflectionPicker from "./EndReflectionPicker";
import InputBar from "./InputBar";
import MessageBubble from "./MessageBubble";
import NeedsApproval from "./NeedsApproval";
import OnboardingStep from "./OnboardingStep";
import SessionEnded from "./SessionEnded";
import SessionTimer from "./SessionTimer";
import StartMoodPicker from "./StartMoodPicker";
import TimeWarningPrompt from "./TimeWarningPrompt";
import TurnReactionRow from "./TurnReactionRow";
import TypingIndicator from "./TypingIndicator";
import styles from "./chat.module.css";

const TOAST_DURATION_MS = 3500;

export default function ChatContainer() {
  const params = useParams<{ linkNonce: string }>();
  const linkNonce = params.linkNonce;
  const sessionState = useChildSession(linkNonce);

  if (sessionState.status === "loading") {
    return (
      <main className={styles.statusScreen} role="status" aria-live="polite">
        <span className={styles.statusIcon} aria-hidden="true">
          ✨
        </span>
        <h1 className={styles.statusHeading}>Getting things ready…</h1>
        <p className={styles.statusText}>Loading your learning buddy.</p>
      </main>
    );
  }

  if (sessionState.status === "needs_otp") {
    return <NeedsApproval message={sessionState.message} linkNonce={linkNonce} />;
  }

  if (sessionState.status === "error" || !sessionState.session) {
    return (
      <main className={styles.statusScreen} role="alert">
        <span className={styles.statusIcon} aria-hidden="true">
          💛
        </span>
        <h1 className={styles.statusHeading}>Something's not right</h1>
        <p className={styles.statusText}>
          {sessionState.message ?? "Ask your parent to send a fresh link."}
        </p>
      </main>
    );
  }

  return (
    <ActiveChat
      session={sessionState.session}
      updateSession={sessionState.updateSession}
    />
  );
}

interface ActiveChatProps {
  session: SessionInfo;
  updateSession: (patch: ChildSessionPatch) => void;
}

function ActiveChat({ session, updateSession }: ActiveChatProps) {
  const {
    messages,
    sendText,
    sendImage,
    isTyping,
    isStreaming,
    sessionEnded,
    endReason,
    endMessage,
    onboarding,
    errorBanner,
    dismissErrorBanner,
    answerOnboarding,
    timeWarning,
    dismissTimeWarning,
    endSessionLocally,
    applyEndsAt,
  } = useChat(session);

  const feedback = useKidFeedback({ jwt: session.jwt });
  const extender = useExtendSession({
    session,
    onUpdate: useCallback(
      (next) => {
        updateSession({
          jwt: next.jwt,
          endsAt: next.endsAt,
          extendedCount: next.extendedCount,
        });
        applyEndsAt(next.endsAt);
      },
      [updateSession, applyEndsAt],
    ),
  });

  // Phase 9.2 — single-use guards. Refs (not state) so a Strict-Mode
  // remount in dev doesn't accidentally re-show a one-time UI.
  const moodPickerHandledRef = useRef(false);
  const [moodPickerHidden, setMoodPickerHidden] = useState(false);
  const reflectionHandledRef = useRef(false);
  const [reflectionHidden, setReflectionHidden] = useState(false);
  const reactionEverClickedRef = useRef(false);
  const [hasReactedOnce, setHasReactedOnce] = useState(false);
  const [toast, setToast] = useState<string | null>(null);

  const messagesRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const lastAssistantPendingRef = useRef<boolean>(false);

  useEffect(() => {
    const el = messagesRef.current;
    if (!el) return;
    el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
  }, [messages, isTyping, onboarding]);

  useEffect(() => {
    const last = messages[messages.length - 1];
    const pendingNow = Boolean(last && last.role === "assistant" && last.pending);
    if (lastAssistantPendingRef.current && !pendingNow && !sessionEnded) {
      inputRef.current?.focus();
    }
    lastAssistantPendingRef.current = pendingNow;
  }, [messages, sessionEnded]);

  // Auto-clear the toast after a few seconds. Pure: no ref mutation in setter.
  useEffect(() => {
    if (!toast) return;
    const id = setTimeout(() => setToast(null), TOAST_DURATION_MS);
    return () => clearTimeout(id);
  }, [toast]);

  const onMoodSelect = useCallback(
    (mood: StartMood) => {
      if (moodPickerHandledRef.current) return;
      moodPickerHandledRef.current = true;
      setMoodPickerHidden(true);
      void feedback.postStartMood({ mood });
    },
    [feedback],
  );

  const onMoodSkip = useCallback(() => {
    if (moodPickerHandledRef.current) return;
    moodPickerHandledRef.current = true;
    setMoodPickerHidden(true);
  }, []);

  const onReaction = useCallback(
    (turnId: string, reaction: TurnReaction) => {
      const wasFirst = !reactionEverClickedRef.current;
      reactionEverClickedRef.current = true;
      if (wasFirst) setHasReactedOnce(true);
      void feedback.postTurnReaction({ turn_id: turnId, reaction });
    },
    [feedback],
  );

  const onReflectionSubmit = useCallback(
    (payload: EndReflectionPayload) => {
      if (reflectionHandledRef.current) return;
      reflectionHandledRef.current = true;
      setReflectionHidden(true);
      void feedback.postEndReflection(payload);
    },
    [feedback],
  );

  const onReflectionSkip = useCallback(() => {
    if (reflectionHandledRef.current) return;
    reflectionHandledRef.current = true;
    setReflectionHidden(true);
  }, []);

  const onTimeWarningExtended = useCallback((minutesAdded: number) => {
    setToast(`${minutesAdded} more minutes added!`);
  }, []);

  const onTimeWarningStop = useCallback(() => {
    endSessionLocally("client_close", "All done — see you next time!");
  }, [endSessionLocally]);

  // First session ⇒ chat hasn't started yet. Show the mood picker before
  // the kid sees the chat surface (or as a friendly overlay on the first
  // turn). Onboarding takes priority over the mood picker so the kid isn't
  // double-prompted.
  const showMoodPicker =
    !moodPickerHandledRef.current && !moodPickerHidden && !onboarding && !sessionEnded;

  if (sessionEnded) {
    if (!reflectionHandledRef.current && !reflectionHidden) {
      return (
        <main className={styles.statusScreen} role="status" aria-live="polite">
          <span className={styles.statusIcon} aria-hidden="true">👋</span>
          <h1 className={styles.statusHeading}>Great session!</h1>
          <p className={styles.statusText}>One last thing — how was today?</p>
          <EndReflectionPicker
            onSubmit={onReflectionSubmit}
            onSkip={onReflectionSkip}
          />
        </main>
      );
    }
    return <SessionEnded reason={endReason} message={endMessage} />;
  }

  const inputDisabled = isStreaming || Boolean(onboarding) || showMoodPicker;

  return (
    <div className={styles.shell}>
      <header className={styles.header}>
        <span className={styles.headerTitle}>
          <span className={styles.avatar} aria-hidden="true">
            🌟
          </span>
          <span>Buddy</span>
        </span>
        <SessionTimer endsAt={session.endsAt} />
      </header>
      {errorBanner && (
        <div className={styles.errorBanner} role="alert">
          <span>{errorBanner}</span>
          <button
            type="button"
            className={styles.errorBannerClose}
            onClick={dismissErrorBanner}
            aria-label="Dismiss notice"
          >
            ✕
          </button>
        </div>
      )}
      <div
        className={styles.messages}
        role="list"
        aria-label="Conversation"
        ref={messagesRef}
      >
        {messages.map((m) => {
          const showReaction = shouldShowReactionRow(m, isStreaming);
          return (
            <MessageBubble
              key={m.id}
              message={m}
              isKid={m.role === "user"}
              footer={
                showReaction && m.turnId ? (
                  <TurnReactionRow
                    turnId={m.turnId}
                    onReact={onReaction}
                    isFirstSessionReaction={!hasReactedOnce}
                  />
                ) : undefined
              }
            />
          );
        })}
        {isTyping && (
          <div className={`${styles.row} ${styles.rowAssistant}`} role="listitem">
            <span className={styles.bubbleAvatar} aria-hidden="true">
              🌟
            </span>
            <TypingIndicator />
          </div>
        )}
        {onboarding && (
          <OnboardingStep
            step={onboarding.step}
            total={onboarding.total}
            question={onboarding.question}
            options={onboarding.options}
            onAnswer={answerOnboarding}
          />
        )}
      </div>
      <InputBar
        ref={inputRef}
        onSend={sendText}
        onImage={sendImage}
        disabled={inputDisabled}
      />
      {showMoodPicker && (
        <StartMoodPicker onSelect={onMoodSelect} onSkip={onMoodSkip} />
      )}
      <TimeWarningPrompt
        warning={timeWarning}
        extender={extender}
        onDismiss={dismissTimeWarning}
        onStop={onTimeWarningStop}
        onExtended={onTimeWarningExtended}
      />
      {toast && (
        <div className={styles.toast} role="status" aria-live="polite" data-testid="kid-extension-toast">
          ✨ {toast}
        </div>
      )}
    </div>
  );
}

/**
 * Phase 9.2 — gate for showing {@link TurnReactionRow}.
 *
 *   - Never on user messages.
 *   - Never while the assistant is still streaming (``message.pending`` or
 *     the global ``isStreaming`` flag for the freshly-arrived message).
 *   - Never if the message has no ``turn_id`` (defensive — backend always
 *     emits one in the ``done`` frame).
 */
function shouldShowReactionRow(
  message: ChatMessage,
  isStreaming: boolean,
): boolean {
  if (message.role !== "assistant") return false;
  if (message.pending) return false;
  if (isStreaming && message.pending !== false) return false;
  if (!message.turnId) return false;
  return true;
}
