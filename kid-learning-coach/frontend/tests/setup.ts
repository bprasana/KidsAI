import "@testing-library/jest-dom";

// jsdom 25 does not ship a full Web Crypto implementation (no PBKDF2 / AES-GCM
// in subtle). Patch in node's spec-compliant `webcrypto` so the dashboard's
// crypto helpers work in unit tests. Real browsers already expose `subtle`.
import { webcrypto as nodeWebcrypto } from "node:crypto";

const existing = (globalThis as { crypto?: Crypto }).crypto;
const needsPolyfill = !existing || !existing.subtle;
if (needsPolyfill) {
  Object.defineProperty(globalThis, "crypto", {
    value: nodeWebcrypto,
    configurable: true,
    writable: true,
  });
}
