import { useCallback, useEffect, useState } from "react";
import { lock as cryptoLock, isUnlocked } from "../services/cryptoService";
import { apiFetch, type ApiOptions } from "../lib/api";
import { log } from "../lib/log";

export interface ChildSummary {
  id: string;
  nickname_hint: string | null;
  link_url: string;
  session_minutes: number;
  active_hours_start: number;
  active_hours_end: number;
  has_active_grant: boolean;
  grant_expires_at: string | null;
  // Base64-encoded wrapped CK (under MK). Sent by /verify-otp + /api/parent/children
  // so the dashboard can populate the wrappedCkByChild map without a second call.
  wrapped_child_key_mk: string;
  wrapped_child_key_mk_nonce: string;
  // Phase 9.2 BE gap B — per-child extension policy. ``null`` for the int
  // means "inherit the global MAX_EXTENSIONS_PER_SESSION cap"; the bool
  // is reserved for a future revision (see backend dashboard_models).
  // Both are optional on the wire so an older backend response (pre-9.2)
  // still type-checks during a rolling deploy.
  max_extensions_per_session?: number | null;
  allow_kid_extension_without_otp?: boolean;
}

export interface AuthSnapshot {
  jwt: string | null;
  parentId: string | null;
  expiresAt: string | null;
  children: ChildSummary[];
  unlocked: boolean;
}

const SS_KEY = "klc.parent.session";

interface SessionStorageShape {
  jwt: string;
  parentId: string;
  expiresAt: string;
  children: ChildSummary[];
}

function readSession(): SessionStorageShape | null {
  try {
    const raw = sessionStorage.getItem(SS_KEY);
    if (!raw) return null;
    return JSON.parse(raw) as SessionStorageShape;
  } catch {
    return null;
  }
}

function writeSession(snap: SessionStorageShape): void {
  try {
    sessionStorage.setItem(SS_KEY, JSON.stringify(snap));
  } catch {
    // ignore quota / disabled storage
  }
}

function clearSessionStorage(): void {
  try {
    sessionStorage.removeItem(SS_KEY);
  } catch {
    // ignore
  }
}

export type AuthedFetchOptions = Omit<ApiOptions, "jwt">;
export type AuthedFetch = <T = unknown>(
  path: string,
  options?: AuthedFetchOptions,
) => Promise<T>;

export interface UseAuthResult extends AuthSnapshot {
  setSession: (snap: SessionStorageShape) => void;
  setChildren: (children: ChildSummary[]) => void;
  markUnlocked: () => void;
  signOut: () => void;
  authedFetch: AuthedFetch;
}

export function useAuth(): UseAuthResult {
  const initial = readSession();
  const [jwt, setJwt] = useState<string | null>(initial?.jwt ?? null);
  const [parentId, setParentId] = useState<string | null>(
    initial?.parentId ?? null,
  );
  const [expiresAt, setExpiresAt] = useState<string | null>(
    initial?.expiresAt ?? null,
  );
  const [children, setChildrenState] = useState<ChildSummary[]>(
    initial?.children ?? [],
  );
  const [unlocked, setUnlocked] = useState<boolean>(isUnlocked());

  useEffect(() => {
    const sync = () => setUnlocked(isUnlocked());
    const id = setInterval(sync, 1000);
    return () => clearInterval(id);
  }, []);

  const setSession = useCallback((snap: SessionStorageShape) => {
    setJwt(snap.jwt);
    setParentId(snap.parentId);
    setExpiresAt(snap.expiresAt);
    setChildrenState(snap.children);
    writeSession(snap);
    log.info("auth.session.set", { hasJwt: Boolean(snap.jwt), childCount: snap.children.length });
  }, []);

  const setChildren = useCallback((next: ChildSummary[]) => {
    setChildrenState(next);
    const cur = readSession();
    if (cur) writeSession({ ...cur, children: next });
  }, []);

  const markUnlocked = useCallback(() => setUnlocked(true), []);

  const signOut = useCallback(() => {
    cryptoLock();
    clearSessionStorage();
    setJwt(null);
    setParentId(null);
    setExpiresAt(null);
    setChildrenState([]);
    setUnlocked(false);
    log.info("auth.signout");
  }, []);

  const authedFetch = useCallback(
    async <T = unknown,>(
      path: string,
      options: AuthedFetchOptions = {},
    ): Promise<T> => {
      if (!jwt) throw new Error("Not authenticated.");
      return apiFetch<T>(path, { ...options, jwt });
    },
    [jwt],
  );

  return {
    jwt,
    parentId,
    expiresAt,
    children,
    unlocked,
    setSession,
    setChildren,
    markUnlocked,
    signOut,
    authedFetch,
  };
}

export default useAuth;
