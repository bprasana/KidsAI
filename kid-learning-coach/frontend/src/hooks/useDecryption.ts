import { useCallback, useMemo } from "react";
import { base64ToBytes, zeroBytes } from "../lib/crypto/webCrypto";
import {
  cacheWrappedChildKey,
  decryptText,
  unwrapChildKey,
  type WrappedChildKeyMaterial,
} from "../services/cryptoService";

export interface UseDecryptionResult {
  /** Decrypt a base64-encoded ciphertext + nonce pair, return UTF-8 text. */
  decryptString: (ciphertextB64: string, nonceB64: string) => Promise<string>;
  /** Unwrap CK once and return the bytes; caller must zero them. */
  unwrapChildKeyOnce: () => Promise<Uint8Array>;
}

/**
 * Convenience wrapper that hides the unwrap-CK / decrypt / zeroize dance
 * from components. Always re-unwraps CK on demand so the plaintext key is
 * present for the smallest possible window.
 */
export function useDecryption(
  childId: string,
  wrappedCk: WrappedChildKeyMaterial | null,
): UseDecryptionResult {
  const cached = useMemo(() => {
    if (wrappedCk) cacheWrappedChildKey(childId, wrappedCk);
    return wrappedCk;
  }, [childId, wrappedCk]);

  const unwrapChildKeyOnce = useCallback(async (): Promise<Uint8Array> => {
    return unwrapChildKey(childId, cached ?? undefined);
  }, [childId, cached]);

  const decryptString = useCallback(
    async (ciphertextB64: string, nonceB64: string): Promise<string> => {
      const ck = await unwrapChildKeyOnce();
      try {
        const ct = base64ToBytes(ciphertextB64);
        const nonce = base64ToBytes(nonceB64);
        return await decryptText(ct, nonce, ck);
      } finally {
        zeroBytes(ck);
      }
    },
    [unwrapChildKeyOnce],
  );

  return { decryptString, unwrapChildKeyOnce };
}

export default useDecryption;
