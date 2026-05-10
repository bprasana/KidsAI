import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { apiFetch, ApiError } from "../../lib/api";
import {
  aesGcmWrap,
  base64ToBytes,
  bytesToBase64,
  deriveWrappingKey,
  randomBytes,
  zeroBytes,
} from "../../lib/crypto/webCrypto";
import { unlockWithPassphrase } from "../../services/cryptoService";
import { log } from "../../lib/log";
import type { ChildSummary } from "../../hooks/useAuth";
import styles from "../Dashboard/dashboard.module.css";

type Step = "credentials" | "code-sent" | "verify";

interface SignupResponse {
  parent_id: string;
}

interface VerifyOtpResponse {
  jwt: string;
  expires_at: string;
  wrapped_master_key: string;
  wrapped_master_key_nonce: string;
  salt: string;
  kdf_iterations: number;
  parent_id: string;
  children: ChildSummary[];
}

const KDF_ITERATIONS = 600_000;
const SALT_BYTES = 16;
const MK_BYTES = 32;

const SS_KEY = "klc.parent.session";

export default function ParentSignup() {
  const navigate = useNavigate();
  const [step, setStep] = useState<Step>("credentials");
  const [email, setEmail] = useState("");
  const [acknowledged, setAcknowledged] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // Passphrase fields are intentionally UNCONTROLLED; we read their values
  // only at submit time so the strings never live in React state.
  const pass1Ref = useRef<HTMLInputElement | null>(null);
  const pass2Ref = useRef<HTMLInputElement | null>(null);
  const codeRef = useRef<HTMLInputElement | null>(null);
  const verifyPassRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    return () => {
      // Defensive wipe on unmount.
      if (pass1Ref.current) pass1Ref.current.value = "";
      if (pass2Ref.current) pass2Ref.current.value = "";
      if (verifyPassRef.current) verifyPassRef.current.value = "";
      if (codeRef.current) codeRef.current.value = "";
    };
  }, []);

  const handleCreate = useCallback(
    async (e: React.FormEvent<HTMLFormElement>) => {
      e.preventDefault();
      setError(null);
      const pass1 = pass1Ref.current?.value ?? "";
      const pass2 = pass2Ref.current?.value ?? "";
      if (pass1.length < 12) {
        setError("Choose a passphrase that's at least 12 characters.");
        return;
      }
      if (pass1 !== pass2) {
        setError("Passphrases don't match. Try again.");
        return;
      }
      if (!acknowledged) {
        setError("Please acknowledge the recovery warning to continue.");
        return;
      }
      if (!email) {
        setError("Please enter your email address.");
        return;
      }
      setBusy(true);
      const salt = randomBytes(SALT_BYTES);
      const mk = randomBytes(MK_BYTES);
      try {
        const wrappingKey = await deriveWrappingKey(
          pass1,
          salt,
          KDF_ITERATIONS,
        );
        const wrapped = await aesGcmWrap(wrappingKey, mk);
        await apiFetch<SignupResponse>("/api/auth/signup", {
          method: "POST",
          body: {
            email,
            wrapped_master_key: bytesToBase64(wrapped.ciphertext),
            wrapped_master_key_nonce: bytesToBase64(wrapped.nonce),
            salt: bytesToBase64(salt),
            kdf_iterations: KDF_ITERATIONS,
          },
        });
        await apiFetch("/api/auth/request-otp", {
          method: "POST",
          body: { email, purpose: "login" },
        });
        log.info("signup.otp.requested");
        setStep("code-sent");
      } catch (err) {
        log.warn("signup.fail", {
          error: err instanceof Error ? err.name : "unknown",
        });
        if (err instanceof ApiError && err.status === 409) {
          setError("That email is already registered. Try logging in.");
        } else {
          setError(
            err instanceof Error
              ? err.message
              : "We couldn't create your account. Try again.",
          );
        }
      } finally {
        zeroBytes(mk);
        setBusy(false);
        // Force-clear the passphrase fields once they've been used.
        if (pass1Ref.current) pass1Ref.current.value = "";
        if (pass2Ref.current) pass2Ref.current.value = "";
      }
    },
    [acknowledged, email],
  );

  const handleVerify = useCallback(
    async (e: React.FormEvent<HTMLFormElement>) => {
      e.preventDefault();
      setError(null);
      const code = codeRef.current?.value.replace(/\D/g, "") ?? "";
      const passphrase = verifyPassRef.current?.value ?? "";
      if (!code || code.length < 4) {
        setError("Enter the 6-digit code from your email.");
        return;
      }
      if (!passphrase) {
        setError(
          "We need your passphrase one more time to unlock the dashboard.",
        );
        return;
      }
      setBusy(true);
      try {
        const verify = await apiFetch<VerifyOtpResponse>(
          "/api/auth/verify-otp",
          {
            method: "POST",
            body: { email, code, purpose: "login" },
          },
        );
        await unlockWithPassphrase(passphrase, {
          wrappedMk: base64ToBytes(verify.wrapped_master_key),
          wrappedMkNonce: base64ToBytes(verify.wrapped_master_key_nonce),
          salt: base64ToBytes(verify.salt),
          iters: verify.kdf_iterations,
        });
        sessionStorage.setItem(
          SS_KEY,
          JSON.stringify({
            jwt: verify.jwt,
            parentId: verify.parent_id,
            expiresAt: verify.expires_at,
            children: verify.children,
          }),
        );
        log.info("signup.complete", { hasJwt: true });
        navigate("/parent/dashboard", { replace: true });
      } catch (err) {
        log.warn("signup.verify.fail", {
          error: err instanceof Error ? err.name : "unknown",
        });
        setError(
          err instanceof Error
            ? err.message
            : "That code didn't match. Try again.",
        );
      } finally {
        if (verifyPassRef.current) verifyPassRef.current.value = "";
        if (codeRef.current) codeRef.current.value = "";
        setBusy(false);
      }
    },
    [email, navigate],
  );

  return (
    <main className={styles.authShell} aria-labelledby="signup-title">
      <section className={styles.authCard}>
        <h1 id="signup-title" className={styles.authTitle}>
          Create your parent account
        </h1>
        <ol className={styles.stepList} aria-label="Signup progress">
          <li
            data-active={step === "credentials"}
            className={
              step === "credentials" ? styles.stepActive : styles.stepDone
            }
          >
            1. Account
          </li>
          <li
            data-active={step === "code-sent"}
            className={
              step === "code-sent"
                ? styles.stepActive
                : step === "verify"
                  ? styles.stepDone
                  : styles.step
            }
          >
            2. Email code
          </li>
          <li
            data-active={step === "verify"}
            className={step === "verify" ? styles.stepActive : styles.step}
          >
            3. Verify
          </li>
        </ol>

        {step === "credentials" && (
          <form
            onSubmit={handleCreate}
            className={styles.authForm}
            noValidate
            data-testid="signup-form"
          >
            <label className={styles.field}>
              <span>Email</span>
              <input
                type="email"
                autoComplete="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                required
                aria-required="true"
                data-testid="signup-email"
              />
            </label>
            <label className={styles.field}>
              <span>Passphrase (12+ characters)</span>
              <input
                ref={pass1Ref}
                type="password"
                autoComplete="new-password"
                defaultValue=""
                required
                aria-required="true"
                minLength={12}
                data-testid="passphrase"
              />
            </label>
            <label className={styles.field}>
              <span>Confirm passphrase</span>
              <input
                ref={pass2Ref}
                type="password"
                autoComplete="new-password"
                defaultValue=""
                required
                aria-required="true"
                minLength={12}
                data-testid="passphrase-confirm"
              />
            </label>
            <label className={styles.checkboxRow}>
              <input
                type="checkbox"
                checked={acknowledged}
                onChange={(e) => setAcknowledged(e.target.checked)}
                aria-required="true"
                data-testid="ack-checkbox"
              />
              <span>
                I understand that losing my passphrase means my dashboard view
                is unrecoverable.
              </span>
            </label>
            {error && (
              <div role="alert" className={styles.errorBanner}>
                {error}
              </div>
            )}
            <button
              type="submit"
              disabled={busy}
              className={styles.primaryButton}
              data-testid="signup-submit"
            >
              {busy ? "Creating account…" : "Create account"}
            </button>
          </form>
        )}

        {step === "code-sent" && (
          <div className={styles.authForm}>
            <p>
              We sent a 6-digit code to <strong>{email}</strong>. Open your
              inbox, then continue.
            </p>
            <button
              type="button"
              onClick={() => setStep("verify")}
              className={styles.primaryButton}
            >
              I have the code
            </button>
          </div>
        )}

        {step === "verify" && (
          <form
            onSubmit={handleVerify}
            className={styles.authForm}
            noValidate
            data-testid="signup-verify-form"
          >
            <label className={styles.field}>
              <span>Email code</span>
              <input
                ref={codeRef}
                type="text"
                inputMode="numeric"
                autoComplete="one-time-code"
                defaultValue=""
                required
                aria-required="true"
                maxLength={8}
                data-testid="otp-input"
              />
            </label>
            <label className={styles.field}>
              <span>Re-enter passphrase to unlock</span>
              <input
                ref={verifyPassRef}
                type="password"
                autoComplete="current-password"
                defaultValue=""
                required
                aria-required="true"
                data-testid="signup-verify-passphrase"
              />
            </label>
            {error && (
              <div role="alert" className={styles.errorBanner}>
                {error}
              </div>
            )}
            <button
              type="submit"
              disabled={busy}
              className={styles.primaryButton}
              data-testid="otp-submit"
            >
              {busy ? "Verifying…" : "Unlock dashboard"}
            </button>
          </form>
        )}
      </section>
    </main>
  );
}
