import { useCallback, useEffect, useState } from "react";
import { bytesToBase64, zeroBytes } from "../../lib/crypto/webCrypto";
import {
  hasWrappedChildKey,
  unwrapChildKey,
  type WrappedChildKeyMaterial,
} from "../../services/cryptoService";
import { log } from "../../lib/log";
import styles from "./dashboard.module.css";
import type { AuthedFetch } from "../../hooks/useAuth";

export interface GrantRow {
  grant_id: string;
  child_id: string;
  issued_at: string;
  expires_at: string;
  revoked_at: string | null;
}

export interface KidAccessGrantsProps {
  childId: string;
  /** Wrapped CK for this child, or null if not yet provisioned. */
  wrappedCk: WrappedChildKeyMaterial | null;
  authedFetch: AuthedFetch;
  onChange?: () => void;
  onToast?: (msg: string) => void;
}

const DAY_OPTIONS = [7, 30, 60, 90] as const;

export default function KidAccessGrants({
  childId,
  wrappedCk,
  authedFetch,
  onChange,
  onToast,
}: KidAccessGrantsProps) {
  const [grants, setGrants] = useState<GrantRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [showIssue, setShowIssue] = useState(false);
  const [days, setDays] = useState<number>(30);
  const [issuing, setIssuing] = useState(false);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const all = await authedFetch<GrantRow[]>("/api/auth/grants");
      const mine = all.filter((g) => g.child_id === childId);
      setGrants(mine);
    } catch (err) {
      log.warn("grants.list.fail", {
        error: err instanceof Error ? err.name : "unknown",
      });
      setError(
        err instanceof Error ? err.message : "Couldn't load grants.",
      );
    } finally {
      setLoading(false);
    }
  }, [authedFetch, childId]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const handleIssue = useCallback(async () => {
    if (!wrappedCk && !hasWrappedChildKey(childId)) {
      setError(
        "We don't have a child key on file yet. Create the child first.",
      );
      return;
    }
    setIssuing(true);
    setError(null);
    let ck: Uint8Array | null = null;
    try {
      ck = await unwrapChildKey(childId, wrappedCk ?? undefined);
      await authedFetch("/api/auth/grants/issue", {
        method: "POST",
        body: {
          child_id: childId,
          child_key_b64: bytesToBase64(ck),
          days,
        },
      });
      onToast?.(`Kid sessions enabled for ${days} days.`);
      setShowIssue(false);
      await refresh();
      onChange?.();
    } catch (err) {
      log.warn("grants.issue.fail", {
        error: err instanceof Error ? err.name : "unknown",
      });
      setError(
        err instanceof Error ? err.message : "Couldn't issue grant.",
      );
    } finally {
      if (ck) zeroBytes(ck);
      setIssuing(false);
    }
  }, [authedFetch, childId, days, onChange, onToast, refresh, wrappedCk]);

  const handleRevoke = useCallback(
    async (grantId: string) => {
      try {
        await authedFetch(`/api/auth/grants/${grantId}`, { method: "DELETE" });
        onToast?.("Grant revoked.");
        await refresh();
        onChange?.();
      } catch (err) {
        log.warn("grants.revoke.fail", {
          error: err instanceof Error ? err.name : "unknown",
        });
        setError(
          err instanceof Error ? err.message : "Couldn't revoke grant.",
        );
      }
    },
    [authedFetch, onChange, onToast, refresh],
  );

  return (
    <section
      className={styles.card}
      aria-labelledby={`grants-${childId}-title`}
    >
      <header className={styles.cardHeader}>
        <h2 id={`grants-${childId}-title`} className={styles.cardTitle}>
          Kid access grants
        </h2>
        <button
          type="button"
          className={styles.primaryButton}
          onClick={() => setShowIssue(true)}
          aria-label="Issue a new kid access grant"
          data-testid={`parent-issue-grant-${childId}`}
        >
          Enable kid sessions
        </button>
      </header>

      {loading ? (
        <p className={styles.muted}>Loading grants…</p>
      ) : grants.length === 0 ? (
        <p className={styles.muted}>
          No active grants. Issue one to let your child use their link.
        </p>
      ) : (
        <ul className={styles.grantList} aria-label="Active grants">
          {grants.map((g) => {
            const revoked = Boolean(g.revoked_at);
            const expired = new Date(g.expires_at) < new Date();
            return (
              <li key={g.grant_id} className={styles.grantRow}>
                <div className={styles.grantMeta}>
                  <span
                    className={`${styles.statusPill} ${
                      revoked || expired
                        ? styles.statusOff
                        : styles.statusOn
                    }`}
                  >
                    {revoked ? "Revoked" : expired ? "Expired" : "Active"}
                  </span>
                  <span className={styles.grantDate}>
                    Expires {formatDate(g.expires_at)}
                  </span>
                </div>
                {!revoked && !expired && (
                  <button
                    type="button"
                    className={styles.dangerButton}
                    onClick={() => handleRevoke(g.grant_id)}
                    aria-label={`Revoke grant expiring ${formatDate(g.expires_at)}`}
                    data-testid={`parent-revoke-grant-${g.grant_id}`}
                  >
                    Revoke
                  </button>
                )}
              </li>
            );
          })}
        </ul>
      )}

      {error && (
        <div role="alert" className={styles.errorBanner}>
          {error}
        </div>
      )}

      {showIssue && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby={`issue-${childId}-title`}
          className={styles.modal}
        >
          <div className={styles.modalCard}>
            <h3 id={`issue-${childId}-title`} className={styles.cardTitle}>
              Issue a new grant
            </h3>
            <p className={styles.muted}>
              Choose how long your child can use their link without re-asking.
            </p>
            <label className={styles.field}>
              <span>Duration</span>
              <select
                value={days}
                onChange={(e) => setDays(Number(e.target.value))}
                aria-label="Grant duration in days"
              >
                {DAY_OPTIONS.map((d) => (
                  <option key={d} value={d}>
                    {d} days
                  </option>
                ))}
              </select>
            </label>
            <div className={styles.confirmActions}>
              <button
                type="button"
                className={styles.secondaryButton}
                onClick={() => setShowIssue(false)}
                disabled={issuing}
              >
                Cancel
              </button>
              <button
                type="button"
                className={styles.primaryButton}
                onClick={handleIssue}
                disabled={issuing}
                data-testid="issue-grant-confirm"
              >
                {issuing ? "Issuing…" : "Issue grant"}
              </button>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}

function formatDate(iso: string): string {
  try {
    return new Date(iso).toLocaleDateString();
  } catch {
    return iso;
  }
}
