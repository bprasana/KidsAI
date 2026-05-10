import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { apiFetch } from "../../lib/api";
import { base64ToBytes } from "../../lib/crypto/webCrypto";
import { unlockWithPassphrase } from "../../services/cryptoService";
import { log } from "../../lib/log";
import type { ChildSummary } from "../../hooks/useAuth";
import styles from "../Dashboard/dashboard.module.css";

type Step = "email" | "code-sent" | "verify";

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

const SS_KEY = "klc.parent.session";

export default function ParentLogin() {
  const navigate = useNavigate();
  const [step, setStep] = useState<Step>("email");
  const [email, setEmail] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const codeRef = useRef<HTMLInputElement | null>(null);
  const passRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    return () => {
      if (passRef.current) passRef.current.value = "";
      if (codeRef.current) codeRef.current.value = "";
    };
  }, []);

  const handleEmail = useCallback(
    async (e: React.FormEvent<HTMLFormElement>) => {
      e.preventDefault();
      setError(null);
      if (!email) {
        setError("Please enter your email address.");
        return;
      }
      setBusy(true);
      try {
        await apiFetch("/api/auth/request-otp", {
          method: "POST",
          body: { email, purpose: "login" },
        });
        log.info("login.otp.requested");
        setStep("code-sent");
      } catch (err) {
        log.warn("login.otp.fail", {
          error: err instanceof Error ? err.name : "unknown",
        });
        setError(
          err instanceof Error
            ? err.message
            : "We couldn't send a code. Try again.",
        );
      } finally {
        setBusy(false);
      }
    },
    [email],
  );

  const handleVerify = useCallback(
    async (e: React.FormEvent<HTMLFormElement>) => {
      e.preventDefault();
      setError(null);
      const code = codeRef.current?.value.replace(/\D/g, "") ?? "";
      const passphrase = passRef.current?.value ?? "";
      if (!code || code.length < 4) {
        setError("Enter the 6-digit code from your email.");
        return;
      }
      if (!passphrase) {
        setError("Enter your passphrase to unlock the dashboard.");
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
        try {
          await unlockWithPassphrase(passphrase, {
            wrappedMk: base64ToBytes(verify.wrapped_master_key),
            wrappedMkNonce: base64ToBytes(verify.wrapped_master_key_nonce),
            salt: base64ToBytes(verify.salt),
            iters: verify.kdf_iterations,
          });
        } catch {
          setError(
            "That passphrase doesn't match. Try again — we never store it for you.",
          );
          return;
        }
        sessionStorage.setItem(
          SS_KEY,
          JSON.stringify({
            jwt: verify.jwt,
            parentId: verify.parent_id,
            expiresAt: verify.expires_at,
            children: verify.children,
          }),
        );
        log.info("login.complete", { hasJwt: true });
        navigate("/parent/dashboard", { replace: true });
      } catch (err) {
        log.warn("login.verify.fail", {
          error: err instanceof Error ? err.name : "unknown",
        });
        setError(
          err instanceof Error
            ? err.message
            : "That code didn't match. Try again.",
        );
      } finally {
        if (passRef.current) passRef.current.value = "";
        if (codeRef.current) codeRef.current.value = "";
        setBusy(false);
      }
    },
    [email, navigate],
  );

  return (
    <main className={styles.authShell} aria-labelledby="login-title">
      <section className={styles.authCard}>
        <h1 id="login-title" className={styles.authTitle}>
          Parent sign in
        </h1>

        {step === "email" && (
          <form
            onSubmit={handleEmail}
            className={styles.authForm}
            noValidate
            data-testid="login-form"
          >
            <label className={styles.field}>
              <span>Email</span>
              <input
                type="email"
                autoComplete="email"
                value={email}
                onChange={(ev) => setEmail(ev.target.value)}
                required
                aria-required="true"
                data-testid="login-email"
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
              data-testid="login-submit"
            >
              {busy ? "Sending code…" : "Send me a sign-in code"}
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
            data-testid="login-verify-form"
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
              <span>Passphrase</span>
              <input
                ref={passRef}
                type="password"
                autoComplete="current-password"
                defaultValue=""
                required
                aria-required="true"
                data-testid="login-passphrase"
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
              {busy ? "Unlocking…" : "Unlock dashboard"}
            </button>
          </form>
        )}
      </section>
    </main>
  );
}
