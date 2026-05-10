import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  PARENT_MK_STORAGE_KEY,
  clearMK,
  hasPersistedMK,
  loadMK,
  saveMK,
} from "../../src/lib/parentVault";

function freshMk(): Uint8Array {
  // Deterministic 32 bytes — easier to assert byte-equality on round-trip.
  const out = new Uint8Array(32);
  for (let i = 0; i < 32; i++) out[i] = i;
  return out;
}

describe("parentVault (Footgun 2)", () => {
  beforeEach(() => {
    sessionStorage.clear();
  });

  afterEach(() => {
    sessionStorage.clear();
  });

  it("returns null when nothing is cached", () => {
    expect(loadMK()).toBeNull();
    expect(hasPersistedMK()).toBe(false);
  });

  it("round-trips a 32-byte MK through sessionStorage", () => {
    const mk = freshMk();
    saveMK(mk);
    expect(hasPersistedMK()).toBe(true);
    const loaded = loadMK();
    expect(loaded).not.toBeNull();
    expect(loaded!.length).toBe(32);
    expect(Array.from(loaded!)).toEqual(Array.from(mk));
  });

  it("uses the documented sessionStorage key (no collision with other features)", () => {
    saveMK(freshMk());
    expect(sessionStorage.getItem(PARENT_MK_STORAGE_KEY)).not.toBeNull();
    // The key MUST NOT be the same as the auth session key — they have
    // different lifecycles (signOut clears auth; lockVault clears MK).
    expect(PARENT_MK_STORAGE_KEY).not.toBe("klc.parent.session");
  });

  it("overwrites a previous MK on subsequent saves", () => {
    const first = freshMk();
    saveMK(first);
    const second = new Uint8Array(32).fill(0xab);
    saveMK(second);
    expect(Array.from(loadMK()!)).toEqual(Array.from(second));
  });

  it("clearMK removes the cached value and is idempotent", () => {
    saveMK(freshMk());
    expect(hasPersistedMK()).toBe(true);
    clearMK();
    expect(loadMK()).toBeNull();
    // Idempotent — second call must not throw.
    expect(() => clearMK()).not.toThrow();
  });

  it("rejects non-Uint8Array inputs", () => {
    // @ts-expect-error — exercising runtime type guard for callers that
    // bypass TypeScript (e.g. dynamic JS).
    expect(() => saveMK("not bytes")).toThrow(TypeError);
  });

  it("rejects MKs of the wrong length", () => {
    expect(() => saveMK(new Uint8Array(16))).toThrow(RangeError);
    expect(() => saveMK(new Uint8Array(64))).toThrow(RangeError);
  });

  it("treats a corrupted (non-base64) blob as absent and self-heals", () => {
    sessionStorage.setItem(PARENT_MK_STORAGE_KEY, "@@@not-base64@@@");
    // Implementation may either return null or null + clear; either way
    // the contract is "behave as if absent".
    expect(loadMK()).toBeNull();
  });

  it("treats a wrong-length cached blob as absent and clears it", () => {
    // 16 bytes encoded — wrong shape; loadMK MUST drop it.
    const sixteen = new Uint8Array(16).fill(7);
    let bin = "";
    for (let i = 0; i < sixteen.length; i++) bin += String.fromCharCode(sixteen[i]);
    sessionStorage.setItem(PARENT_MK_STORAGE_KEY, btoa(bin));
    expect(loadMK()).toBeNull();
    expect(hasPersistedMK()).toBe(false);
  });
});
