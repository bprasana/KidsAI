import { afterEach, describe, expect, it } from "vitest";
import {
  aesGcmWrap,
  bytesToBase64,
  deriveWrappingKey,
  randomBytes,
} from "../../src/lib/crypto/webCrypto";
import {
  cacheWrappedChildKey,
  isUnlocked,
  lock,
  unlockWithPassphrase,
  unwrapChildKey,
  _wrapWithMasterKeyForTest,
  decryptText,
  createWrappedChildKey,
} from "../../src/services/cryptoService";

const PASSPHRASE = "my long secret passphrase";
const ITERS = 1_000;

async function bootstrapMaterial() {
  const salt = randomBytes(16);
  const mk = randomBytes(32);
  const wrappingKey = await deriveWrappingKey(PASSPHRASE, salt, ITERS);
  const wrapped = await aesGcmWrap(wrappingKey, mk);
  return {
    salt,
    wrappedMk: wrapped.ciphertext,
    wrappedMkNonce: wrapped.nonce,
    iters: ITERS,
  };
}

describe("cryptoService", () => {
  afterEach(() => {
    lock();
  });

  it("starts locked", () => {
    expect(isUnlocked()).toBe(false);
  });

  it("unlocks with the right passphrase", async () => {
    const wrapped = await bootstrapMaterial();
    await unlockWithPassphrase(PASSPHRASE, wrapped);
    expect(isUnlocked()).toBe(true);
  });

  it("rejects the wrong passphrase", async () => {
    const wrapped = await bootstrapMaterial();
    await expect(
      unlockWithPassphrase("not the right passphrase here", wrapped),
    ).rejects.toBeDefined();
    expect(isUnlocked()).toBe(false);
  });

  it("lock() wipes the closure", async () => {
    const wrapped = await bootstrapMaterial();
    await unlockWithPassphrase(PASSPHRASE, wrapped);
    expect(isUnlocked()).toBe(true);
    lock();
    expect(isUnlocked()).toBe(false);
  });

  it("unwraps a cached child key under MK", async () => {
    const wrapped = await bootstrapMaterial();
    await unlockWithPassphrase(PASSPHRASE, wrapped);
    const ck = randomBytes(32);
    const wrappedCk = await _wrapWithMasterKeyForTest(ck);
    cacheWrappedChildKey("c-1", wrappedCk);
    const recovered = await unwrapChildKey("c-1");
    expect(Array.from(recovered)).toEqual(Array.from(ck));
  });

  it("decryptText round-trips a wiki blob through CK", async () => {
    const wrapped = await bootstrapMaterial();
    await unlockWithPassphrase(PASSPHRASE, wrapped);
    const made = await createWrappedChildKey();
    const ck = made.ck;
    const message = "hi from the wiki — encrypted";
    const blob = await aesGcmWrap(ck, new TextEncoder().encode(message));
    const decoded = await decryptText(blob.ciphertext, blob.nonce, ck);
    expect(decoded).toBe(message);
    // The wrapped CK must be valid base64 for the network payload helper.
    expect(typeof bytesToBase64(made.wrapped.ct)).toBe("string");
  });

  it("refuses to unwrap when locked", async () => {
    await expect(unwrapChildKey("c-1")).rejects.toThrow(/locked/i);
  });
});
