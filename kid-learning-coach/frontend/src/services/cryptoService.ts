/**
 * Module-private closure that holds the parent's Master Key (MK) and the
 * per-child wrapped Child Key (CK) blobs.
 *
 * Critical invariants enforced by this file:
 *  - Passphrase is never stored. It enters this module only as an argument
 *    to `unlockWithPassphrase` and is dropped on return.
 *  - MK lives in `_masterKey` (a non-extractable `CryptoKey`) inside this
 *    closure for the lifetime of the JS module.
 *  - Plaintext CKs are returned to callers as `Uint8Array`; callers MUST
 *    `zeroBytes` them after use.
 *  - Wrapped CK blobs are kept in module memory only as a convenience — they
 *    are never sent unwrapped, and `lock()` clears them.
 *
 * Footgun 2 (closed) — durable tab-scoped MK cache
 * ------------------------------------------------
 * The raw 32-byte MK is also persisted via `lib/parentVault` to
 * `sessionStorage` under `klc.parent.mk.v1`. This survives page reload
 * and HMR within the same tab, but tab close still requires re-unlock.
 * The MK lives in sessionStorage as raw bytes (base64-encoded); this is
 * acceptable because the SPA bans third-party scripts. A Phase-10
 * follow-up should move to IndexedDB-backed non-extractable CryptoKey
 * once the threat model demands it. See `HANDOFF.md` for the deferred
 * work item.
 *
 * Nothing in this module ever logs key material, ciphertext, or passphrases.
 */

import {
  aesGcmUnwrap,
  aesGcmWrap,
  deriveWrappingKey,
  importRawAesKey,
  randomBytes,
  zeroBytes,
} from "../lib/crypto/webCrypto";
import { clearMK, loadMK, saveMK } from "../lib/parentVault";

export interface WrappedMasterKeyMaterial {
  wrappedMk: Uint8Array;
  wrappedMkNonce: Uint8Array;
  salt: Uint8Array;
  iters: number;
}

export interface WrappedChildKeyMaterial {
  ct: Uint8Array;
  nonce: Uint8Array;
}

let _masterKey: CryptoKey | null = null;
const _wrappedKekCk: Map<string, WrappedChildKeyMaterial> = new Map();

/**
 * Restore the in-module MK from the tab-scoped sessionStorage cache, if
 * one is present. Returns `true` on a successful restore, `false`
 * otherwise. Safe to call repeatedly — a no-op once `_masterKey` is set.
 *
 * Called on dashboard mount so a `Cmd-R` reload keeps the parent
 * unlocked without a passphrase prompt.
 */
export async function restoreMKFromSession(): Promise<boolean> {
  if (_masterKey !== null) return true;
  const bytes = loadMK();
  if (!bytes) return false;
  try {
    _masterKey = await importRawAesKey(bytes);
    return true;
  } catch {
    // The persisted bytes failed to import as an AES key. Clear so the
    // next save starts clean, and force the parent through the
    // passphrase prompt rather than silently degrading.
    clearMK();
    _masterKey = null;
    return false;
  } finally {
    zeroBytes(bytes);
  }
}

/**
 * Unlock the dashboard for this browser tab.
 *
 * Derives the wrapping key from the passphrase + parent salt, then unwraps
 * MK using the server-supplied wrapped material. MK is held as a
 * non-extractable CryptoKey in module memory.
 *
 * Throws on bad passphrase (Web Crypto raises on AES-GCM auth failure).
 */
export async function unlockWithPassphrase(
  passphrase: string,
  wrapped: WrappedMasterKeyMaterial,
): Promise<void> {
  const wrappingKey = await deriveWrappingKey(
    passphrase,
    wrapped.salt,
    wrapped.iters,
  );
  let mkBytes: Uint8Array | null = null;
  try {
    mkBytes = await aesGcmUnwrap(
      wrappingKey,
      wrapped.wrappedMk,
      wrapped.wrappedMkNonce,
    );
    _masterKey = await importRawAesKey(mkBytes);
    // Footgun 2 (closed) — persist raw MK bytes to sessionStorage so a
    // page reload / HMR keeps the parent unlocked without a re-prompt.
    // Tab close still drops sessionStorage and forces re-unlock.
    saveMK(mkBytes);
  } catch (err) {
    _masterKey = null;
    throw err instanceof Error ? err : new Error("Unable to unlock dashboard.");
  } finally {
    if (mkBytes) zeroBytes(mkBytes);
  }
}

export function isUnlocked(): boolean {
  return _masterKey !== null;
}

/**
 * Wipe all secrets from module memory AND the persisted sessionStorage
 * cache. Safe to call multiple times. Drives both:
 *   - the explicit "Lock vault" button (`parent-lock-vault` testid),
 *   - the parent sign-out path,
 *   - the test cleanup `afterEach` hook.
 */
export function lock(): void {
  _masterKey = null;
  for (const [, blob] of _wrappedKekCk) {
    zeroBytes(blob.ct);
    zeroBytes(blob.nonce);
  }
  _wrappedKekCk.clear();
  clearMK();
}

function requireMk(): CryptoKey {
  if (!_masterKey) {
    throw new Error("Dashboard is locked. Enter your passphrase to unlock.");
  }
  return _masterKey;
}

/**
 * Cache a wrapped child key in module memory so callers can re-unwrap on
 * demand without round-tripping through React state. Stored as a copy.
 */
export function cacheWrappedChildKey(
  childId: string,
  wrapped: WrappedChildKeyMaterial,
): void {
  _wrappedKekCk.set(childId, {
    ct: new Uint8Array(wrapped.ct),
    nonce: new Uint8Array(wrapped.nonce),
  });
}

export function hasWrappedChildKey(childId: string): boolean {
  return _wrappedKekCk.has(childId);
}

export function dropWrappedChildKey(childId: string): void {
  const blob = _wrappedKekCk.get(childId);
  if (blob) {
    zeroBytes(blob.ct);
    zeroBytes(blob.nonce);
  }
  _wrappedKekCk.delete(childId);
}

/**
 * Unwrap a child key (CK) using MK. Caller MUST `zeroBytes(ck)` after use.
 *
 * If `wrapped` is not provided, falls back to the cached blob for `childId`.
 */
export async function unwrapChildKey(
  childId: string,
  wrapped?: WrappedChildKeyMaterial,
): Promise<Uint8Array> {
  const mk = requireMk();
  const blob = wrapped ?? _wrappedKekCk.get(childId);
  if (!blob) {
    throw new Error(
      `No wrapped child key available for child ${childId}. Have the parent re-issue access.`,
    );
  }
  return aesGcmUnwrap(mk, blob.ct, blob.nonce);
}

/**
 * Generate a fresh CK and wrap it with MK for storage. Returns both the
 * wrapped material (to send to the server) AND the plaintext CK (so the
 * caller can immediately use it for grant issuance, then `zeroBytes` it).
 */
export async function createWrappedChildKey(): Promise<{
  ck: Uint8Array;
  wrapped: WrappedChildKeyMaterial;
}> {
  const mk = requireMk();
  const ck = randomBytes(32);
  const { ciphertext, nonce } = await aesGcmWrap(mk, ck);
  return { ck, wrapped: { ct: ciphertext, nonce } };
}

/**
 * Decrypt a wiki / report blob using a previously-unwrapped CK. Returns
 * UTF-8 text. Caller is responsible for clearing the resulting string from
 * component state via useEffect cleanup.
 */
export async function decryptText(
  ciphertext: Uint8Array,
  nonce: Uint8Array,
  ck: Uint8Array,
): Promise<string> {
  const aesKey = await importRawAesKey(ck);
  const pt = await aesGcmUnwrap(aesKey, ciphertext, nonce);
  try {
    return new TextDecoder().decode(pt);
  } finally {
    zeroBytes(pt);
  }
}

/**
 * Test-only helper that wraps an arbitrary plaintext with MK. Used by tests
 * to set up wrapped CK material. Production code uses `createWrappedChildKey`.
 */
export async function _wrapWithMasterKeyForTest(
  plaintext: Uint8Array,
): Promise<WrappedChildKeyMaterial> {
  const mk = requireMk();
  const { ciphertext, nonce } = await aesGcmWrap(mk, plaintext);
  return { ct: ciphertext, nonce };
}
