import { useCallback, useEffect, useState } from "react";
import styles from "./dashboard.module.css";
import {
  bytesToBase64,
  zeroBytes,
} from "../../lib/crypto/webCrypto";
import {
  createWrappedChildKey,
  isUnlocked,
} from "../../services/cryptoService";
import { log } from "../../lib/log";
import type { AuthedFetch, ChildSummary } from "../../hooks/useAuth";

export interface CreateChildFormProps {
  authedFetch: AuthedFetch;
  onCreated?: (child: ChildSummary) => void;
  onToast?: (msg: string) => void;
}

const GRADE_BANDS = [
  "Pre-K",
  "Kindergarten",
  "Grade 1",
  "Grade 2",
  "Grade 3",
  "Grade 4",
  "Grade 5",
  "Grade 6+",
];

const SESSION_OPTIONS = [15, 30, 45, 60] as const;

interface CreateChildResponse extends ChildSummary {
  /* The backend may also return a ``link_url`` here. */
}

export default function CreateChildForm({
  authedFetch,
  onCreated,
  onToast,
}: CreateChildFormProps) {
  const [nickname, setNickname] = useState("");
  const [grade, setGrade] = useState(GRADE_BANDS[2]);
  const [sessionMinutes, setSessionMinutes] = useState(30);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [endpointMissing, setEndpointMissing] = useState(false);
  const unlocked = isUnlocked();

  useEffect(() => {
    return () => {
      setNickname("");
    };
  }, []);

  const handleSubmit = useCallback(
    async (e: React.FormEvent<HTMLFormElement>) => {
      e.preventDefault();
      setError(null);
      if (!nickname.trim()) {
        setError("Choose a nickname.");
        return;
      }
      if (!unlocked) {
        setError("Unlock your dashboard first to create a child.");
        return;
      }
      setBusy(true);
      let ck: Uint8Array | null = null;
      try {
        const made = await createWrappedChildKey();
        ck = made.ck;
        const wrapped = made.wrapped;
        const child = await authedFetch<CreateChildResponse>(
          "/api/parent/children",
          {
            method: "POST",
            body: {
              nickname_hint: nickname.trim(),
              session_minutes: sessionMinutes,
              wrapped_child_key_mk: bytesToBase64(wrapped.ct),
              wrapped_child_key_mk_nonce: bytesToBase64(wrapped.nonce),
            },
          },
        );
        onCreated?.(child);
        onToast?.(`Created ${nickname.trim()}.`);
        setNickname("");
      } catch (err) {
        const msg = err instanceof Error ? err.message : "Couldn't create.";
        log.warn("child.create.fail", {
          error: err instanceof Error ? err.name : "unknown",
        });
        if (/404|not found/i.test(msg)) {
          setEndpointMissing(true);
        } else {
          setError(msg);
        }
      } finally {
        if (ck) zeroBytes(ck);
        setBusy(false);
      }
    },
    [authedFetch, grade, nickname, onCreated, onToast, sessionMinutes, unlocked],
  );

  return (
    <section className={styles.card} aria-labelledby="create-child-title">
      <h2 id="create-child-title" className={styles.cardTitle}>
        Add a child
      </h2>

      {endpointMissing ? (
        <div role="status" className={styles.noticeBanner}>
          Child creation endpoint isn't live yet. Coming soon — your dashboard
          will let you add children once the backend route ships.
        </div>
      ) : (
        <form
          onSubmit={handleSubmit}
          className={styles.settingsForm}
          noValidate
          data-testid="create-child-form"
        >
          <label className={styles.field}>
            <span>Nickname</span>
            <input
              type="text"
              value={nickname}
              onChange={(e) => setNickname(e.target.value)}
              required
              aria-required="true"
              maxLength={40}
              data-testid="nickname-input"
            />
          </label>
          <label className={styles.field}>
            <span>Grade band</span>
            <select
              value={grade}
              onChange={(e) => setGrade(e.target.value)}
              data-testid="grade-band-select"
            >
              {GRADE_BANDS.map((g) => (
                <option key={g} value={g}>
                  {g}
                </option>
              ))}
            </select>
          </label>
          <label className={styles.field}>
            <span>Session length</span>
            <select
              value={sessionMinutes}
              onChange={(e) => setSessionMinutes(Number(e.target.value))}
              data-testid="session-minutes-select"
            >
              {SESSION_OPTIONS.map((m) => (
                <option key={m} value={m}>
                  {m} minutes
                </option>
              ))}
            </select>
          </label>
          {error && (
            <div role="alert" className={styles.errorBanner}>
              {error}
            </div>
          )}
          <button
            type="submit"
            disabled={busy || !unlocked}
            className={styles.primaryButton}
            data-testid="parent-create-child"
          >
            {busy ? "Creating…" : "Create child"}
          </button>
          {!unlocked && (
            <p className={styles.muted}>
              Unlock the dashboard with your passphrase to add a child.
            </p>
          )}
        </form>
      )}
    </section>
  );
}
