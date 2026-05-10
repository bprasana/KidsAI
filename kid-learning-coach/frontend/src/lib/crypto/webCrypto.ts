/**
 * Thin wrappers around `window.crypto.subtle` for the parent-dashboard
 * zero-knowledge path.
 *
 * Rules of the road:
 *  - Inputs / outputs are `Uint8Array`. No base64 here unless explicitly named.
 *  - All randomness comes from `crypto.getRandomValues`.
 *  - PBKDF2 + AES-GCM only. No third-party crypto libraries.
 *  - Functions throw on tampered ciphertext (Web Crypto raises on auth failure).
 */

function getCrypto(): Crypto {
  const c = (globalThis as { crypto?: Crypto }).crypto;
  if (!c || !c.subtle) {
    throw new Error(
      "Web Crypto API is not available in this environment.",
    );
  }
  return c;
}

export function randomBytes(length: number): Uint8Array {
  if (length < 0 || !Number.isInteger(length)) {
    throw new RangeError("length must be a non-negative integer");
  }
  const out = new Uint8Array(length);
  getCrypto().getRandomValues(out);
  return out;
}

export function bytesToBase64(bytes: Uint8Array): string {
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    const slice = bytes.subarray(i, i + chunk);
    binary += String.fromCharCode(...Array.from(slice));
  }
  if (typeof btoa === "function") return btoa(binary);
  // Node fallback (mostly for tests outside browser-like envs).
  const buf = (globalThis as { Buffer?: { from: (s: string, e: string) => { toString: (e: string) => string } } }).Buffer;
  if (buf) return buf.from(binary, "binary").toString("base64");
  throw new Error("No base64 encoder available");
}

export function base64ToBytes(b64: string): Uint8Array {
  const cleaned = b64.replace(/\s+/g, "");
  if (typeof atob === "function") {
    const binary = atob(cleaned);
    const out = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i += 1) out[i] = binary.charCodeAt(i);
    return out;
  }
  const buf = (globalThis as { Buffer?: { from: (s: string, e: string) => Uint8Array } }).Buffer;
  if (buf) {
    const nodeBuf = buf.from(cleaned, "base64");
    return new Uint8Array(nodeBuf);
  }
  throw new Error("No base64 decoder available");
}

export async function deriveWrappingKey(
  passphrase: string,
  salt: Uint8Array,
  iters: number,
): Promise<CryptoKey> {
  if (!passphrase) throw new Error("Passphrase must not be empty.");
  if (salt.length < 8) throw new Error("Salt must be at least 8 bytes.");
  if (!Number.isInteger(iters) || iters < 1) {
    throw new Error("iters must be a positive integer.");
  }
  const subtle = getCrypto().subtle;
  const enc = new TextEncoder();
  const baseKey = await subtle.importKey(
    "raw",
    enc.encode(passphrase),
    "PBKDF2",
    false,
    ["deriveKey"],
  );
  return subtle.deriveKey(
    {
      name: "PBKDF2",
      salt: toArrayBuffer(salt),
      iterations: iters,
      hash: "SHA-256",
    },
    baseKey,
    { name: "AES-GCM", length: 256 },
    false,
    ["encrypt", "decrypt"],
  );
}

export async function importRawAesKey(raw: Uint8Array): Promise<CryptoKey> {
  if (raw.length !== 16 && raw.length !== 24 && raw.length !== 32) {
    throw new Error("AES key must be 16, 24, or 32 bytes.");
  }
  return getCrypto().subtle.importKey(
    "raw",
    toArrayBuffer(raw),
    { name: "AES-GCM" },
    false,
    ["encrypt", "decrypt"],
  );
}

async function asAesKey(key: CryptoKey | Uint8Array): Promise<CryptoKey> {
  if (key instanceof Uint8Array) return importRawAesKey(key);
  return key;
}

export async function aesGcmWrap(
  key: CryptoKey | Uint8Array,
  plaintext: Uint8Array,
): Promise<{ ciphertext: Uint8Array; nonce: Uint8Array }> {
  const aesKey = await asAesKey(key);
  const nonce = randomBytes(12);
  const ctBuf = await getCrypto().subtle.encrypt(
    { name: "AES-GCM", iv: toArrayBuffer(nonce) },
    aesKey,
    toArrayBuffer(plaintext),
  );
  return { ciphertext: new Uint8Array(ctBuf), nonce };
}

export async function aesGcmUnwrap(
  key: CryptoKey | Uint8Array,
  ciphertext: Uint8Array,
  nonce: Uint8Array,
): Promise<Uint8Array> {
  if (nonce.length !== 12) throw new Error("AES-GCM nonce must be 12 bytes.");
  const aesKey = await asAesKey(key);
  const ptBuf = await getCrypto().subtle.decrypt(
    { name: "AES-GCM", iv: toArrayBuffer(nonce) },
    aesKey,
    toArrayBuffer(ciphertext),
  );
  return new Uint8Array(ptBuf);
}

/**
 * Best-effort in-place wipe of secret bytes. JS / V8 do not guarantee that
 * the original buffer is the only place these bytes live, but overwriting
 * the storage we control narrows the window for incidental disclosure.
 */
export function zeroBytes(arr: Uint8Array): void {
  arr.fill(0);
}

function toArrayBuffer(bytes: Uint8Array): ArrayBuffer {
  if (
    bytes.byteOffset === 0 &&
    bytes.byteLength === bytes.buffer.byteLength &&
    bytes.buffer instanceof ArrayBuffer
  ) {
    return bytes.buffer;
  }
  const copy = new ArrayBuffer(bytes.byteLength);
  new Uint8Array(copy).set(bytes);
  return copy;
}
