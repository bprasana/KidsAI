/**
 * Footgun 2 (closed) — durable Master Key (MK) cache for the parent
 * dashboard tab.
 *
 * Today the MK lives only in the ``cryptoService`` module closure: any
 * page reload, HMR refresh, or new tab drops it and forces the parent
 * to re-enter their passphrase. This file persists the raw MK bytes in
 * ``sessionStorage`` so a same-tab reload survives without prompting,
 * while still requiring re-unlock when the parent closes the tab.
 *
 * Storage key
 * -----------
 * ``klc.parent.mk.v1``
 *
 * The trailing ``v1`` is a schema version: if a future revision changes
 * the encoding (e.g. moves to envelope-wrapped storage) we can bump to
 * ``v2`` and ignore stale ``v1`` blobs without colliding with anything
 * else in sessionStorage. The other keys we own:
 *
 *   - ``klc.parent.session`` — JWT + parentId + children list (see
 *     ``hooks/useAuth.ts`` and ``components/Auth/ParentLogin.tsx``).
 *
 * No third-party code (analytics, ads) is allowed in the SPA bundle, so
 * the same-origin sessionStorage threat model is "any first-party
 * script we ship". That is acceptable for the MVP — a Phase-10 follow-up
 * should move to IndexedDB-backed non-extractable ``CryptoKey``s once
 * the threat model demands it.
 *
 * Security guardrails encoded here
 * --------------------------------
 *  - We base64-encode the raw bytes; the helper does NOT add any
 *    obfuscation that would imply confidentiality (it does not).
 *  - Reads are best-effort: a corrupted blob is treated as "absent",
 *    never thrown to the caller, so a single bad localStorage flush
 *    cannot break the unlock flow.
 *  - ``clearMK`` is the explicit "Lock vault" + sign-out path. It is
 *    safe to call on every sign-out without first checking presence.
 */

import { base64ToBytes, bytesToBase64 } from "./crypto/webCrypto";

export const PARENT_MK_STORAGE_KEY = "klc.parent.mk.v1";

function getStorage(): Storage | null {
  try {
    if (typeof window === "undefined") return null;
    return window.sessionStorage;
  } catch {
    // Storage access can throw in privacy-mode iframes / quota errors.
    return null;
  }
}

/**
 * Persist the parent's plaintext Master Key bytes for the lifetime of
 * this tab. Overwrites any previous value. Silently no-ops if the
 * environment forbids sessionStorage (e.g. SSR / disabled cookies).
 *
 * Callers MUST pass the raw 32-byte MK as a ``Uint8Array`` — the shape
 * Web Crypto returns from ``aesGcmUnwrap``. Anything else is a bug at
 * the call-site.
 */
export function saveMK(mkBytes: Uint8Array): void {
  if (!(mkBytes instanceof Uint8Array)) {
    throw new TypeError("saveMK expects a Uint8Array");
  }
  if (mkBytes.length !== 32) {
    // Refuse to persist the wrong key length so a future bug can't quietly
    // poison the cache with a 16-byte / 24-byte key.
    throw new RangeError(`saveMK expects 32 bytes; got ${mkBytes.length}`);
  }
  const storage = getStorage();
  if (!storage) return;
  try {
    storage.setItem(PARENT_MK_STORAGE_KEY, bytesToBase64(mkBytes));
  } catch {
    // QuotaExceeded / disabled storage — fall back to the existing
    // "prompt on next reload" UX. No leak: the caller's MK lives only
    // in its own closure if we can't persist.
  }
}

/**
 * Read the previously-persisted MK bytes for this tab, or ``null`` when
 * there is nothing cached / the cache is unreadable. Never throws — a
 * corrupted blob is treated as absent so a single bad write cannot
 * brick the unlock UX.
 */
export function loadMK(): Uint8Array | null {
  const storage = getStorage();
  if (!storage) return null;
  let raw: string | null;
  try {
    raw = storage.getItem(PARENT_MK_STORAGE_KEY);
  } catch {
    return null;
  }
  if (!raw) return null;
  try {
    const bytes = base64ToBytes(raw);
    if (bytes.length !== 32) {
      // Stale schema or corruption — drop it so the next saveMK starts clean.
      try {
        storage.removeItem(PARENT_MK_STORAGE_KEY);
      } catch {
        /* ignore */
      }
      return null;
    }
    return bytes;
  } catch {
    return null;
  }
}

/**
 * Wipe the persisted MK. Called from "Lock vault" and from the parent
 * sign-out path. Idempotent: safe to call when nothing is cached.
 */
export function clearMK(): void {
  const storage = getStorage();
  if (!storage) return;
  try {
    storage.removeItem(PARENT_MK_STORAGE_KEY);
  } catch {
    // Defensive: never throw from a teardown helper.
  }
}

/**
 * Convenience predicate so UI code can render a "Locked / Unlocked"
 * badge from a single source of truth without having to call
 * ``loadMK()`` and remember to ``zeroBytes`` the resulting array.
 */
export function hasPersistedMK(): boolean {
  const storage = getStorage();
  if (!storage) return false;
  try {
    return storage.getItem(PARENT_MK_STORAGE_KEY) !== null;
  } catch {
    return false;
  }
}
