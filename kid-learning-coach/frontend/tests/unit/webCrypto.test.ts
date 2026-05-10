import { describe, expect, it } from "vitest";
import {
  aesGcmUnwrap,
  aesGcmWrap,
  base64ToBytes,
  bytesToBase64,
  deriveWrappingKey,
  importRawAesKey,
  randomBytes,
  zeroBytes,
} from "../../src/lib/crypto/webCrypto";

describe("webCrypto helpers", () => {
  it("roundtrips bytes through base64", () => {
    const original = new Uint8Array(257);
    for (let i = 0; i < original.length; i += 1) original[i] = i & 0xff;
    const b64 = bytesToBase64(original);
    expect(typeof b64).toBe("string");
    expect(b64).not.toContain(" ");
    const restored = base64ToBytes(b64);
    expect(restored).toEqual(original);
  });

  it("emits independent random bytes", () => {
    const a = randomBytes(32);
    const b = randomBytes(32);
    expect(a.length).toBe(32);
    expect(b.length).toBe(32);
    expect(a).not.toEqual(b);
  });

  it("zeroBytes overwrites in place", () => {
    const buf = new Uint8Array([1, 2, 3, 4, 5]);
    zeroBytes(buf);
    expect(Array.from(buf)).toEqual([0, 0, 0, 0, 0]);
  });

  it("derives a deterministic wrapping key for the same passphrase + salt", async () => {
    const salt = new Uint8Array(16).fill(7);
    const k1 = await deriveWrappingKey("correct horse battery staple", salt, 1000);
    const k2 = await deriveWrappingKey("correct horse battery staple", salt, 1000);
    const plaintext = new TextEncoder().encode("hello");
    const wrapped = await aesGcmWrap(k1, plaintext);
    const recovered = await aesGcmUnwrap(k2, wrapped.ciphertext, wrapped.nonce);
    expect(new TextDecoder().decode(recovered)).toBe("hello");
  });

  it("fails to unwrap with the wrong passphrase", async () => {
    const salt = randomBytes(16);
    const k1 = await deriveWrappingKey("right-passphrase-please", salt, 1000);
    const k2 = await deriveWrappingKey("wrong-passphrase-please", salt, 1000);
    const plaintext = new TextEncoder().encode("secret");
    const wrapped = await aesGcmWrap(k1, plaintext);
    await expect(
      aesGcmUnwrap(k2, wrapped.ciphertext, wrapped.nonce),
    ).rejects.toBeDefined();
  });

  it("aesGcmWrap roundtrip with raw key bytes", async () => {
    const raw = randomBytes(32);
    const plaintext = new Uint8Array([10, 20, 30, 40]);
    const wrapped = await aesGcmWrap(raw, plaintext);
    expect(wrapped.nonce.length).toBe(12);
    const out = await aesGcmUnwrap(raw, wrapped.ciphertext, wrapped.nonce);
    expect(Array.from(out)).toEqual([10, 20, 30, 40]);
  });

  it("importRawAesKey rejects bogus key sizes", async () => {
    await expect(importRawAesKey(new Uint8Array(7))).rejects.toBeDefined();
  });
});
