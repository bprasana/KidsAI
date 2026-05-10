/**
 * Phase 9.3 — auth fixtures.
 *
 * Provides:
 *
 * - ``test``    — extended Playwright ``test`` with the fixtures below.
 * - ``expect``  — re-exported for convenience so specs only need one
 *                 import line.
 * - ``parent``  — worker-scoped parent fixture. Mints a brand-new parent
 *                 account via the real signup wizard (capture OTP) and
 *                 caches the JWT + parentId in module state so a single
 *                 worker only pays the signup cost once.
 *
 * Why worker-scoped (not test-scoped)?
 * ------------------------------------
 * Signup drives the React signup wizard end-to-end + a 600k-iteration
 * PBKDF2 — that's ~3-5s per call. Most parent specs don't need a fresh
 * parent per test; they need a fresh CHILD per test (cheap: one POST).
 * One parent per worker keeps the suite fast while still giving us
 * isolation between workers (which we don't currently use, but the
 * fixture is correct under future parallelism).
 *
 * The ``parent`` fixture also exposes a ``createChild()`` helper that
 * mints a child via ``POST /api/parent/children`` and an
 * ``issueGrant()`` helper that wraps ``POST /api/auth/grants/issue``.
 * Both go through the real BE endpoints — they are not test-only
 * shortcuts — so the child + grant rows look identical to what the UI
 * would have produced.
 */
import {
  expect,
  request as playwrightRequest,
  test as base,
  type APIRequestContext,
  type Browser,
  type Page,
} from "@playwright/test";

import { BACKEND_URL, latestOtpFor, uniqueTestEmail } from "./backend";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

export interface ParentSession {
  jwt: string;
  parentId: string;
  email: string;
  passphrase: string;
  /**
   * Helper bound to the parent's JWT — call any backend API as the parent.
   * Internally uses an ``APIRequestContext`` so it works outside of any
   * specific page.
   */
  authedFetch: <T = unknown>(
    path: string,
    init?: { method?: string; data?: unknown },
  ) => Promise<T>;
}

export interface CreatedChild {
  childId: string;
  linkUrl: string;
  /** Plaintext CK we generated client-side; reused by issueGrant. */
  childKeyB64: string;
}

export interface GrantInfo {
  grantId: string;
  expiresAt: string;
}

export interface ParentFixture extends ParentSession {
  /** Mint a new child via the BE API (avoids re-running signup). */
  createChild(args?: {
    nickname?: string;
    sessionMinutes?: number;
    activeHoursStart?: number;
    activeHoursEnd?: number;
  }): Promise<CreatedChild>;
  /** Issue a kid-access grant for an existing child via the BE API. */
  issueGrant(child: CreatedChild, days?: number): Promise<GrantInfo>;
  /**
   * Drive the parent through the login UI on ``page`` and leave it on
   * ``/parent/dashboard`` with the in-memory crypto module fully
   * unlocked (so CTAs gated on ``isUnlocked()`` are clickable).
   *
   * This is the right helper for any spec that interacts with the
   * dashboard UI directly (CreateChildForm, Settings, WeeklyReport,
   * KidAccessGrants, etc.). API-only specs can skip this and use
   * ``authedFetch`` instead.
   */
  loginToPage(page: Page): Promise<void>;
  /**
   * Pre-stamp ``sessionStorage`` on ``page`` so the dashboard renders
   * as logged-in WITHOUT going through the login UI. The in-memory
   * crypto state (``isUnlocked()``) stays ``false`` since the master
   * key never enters JS state — UI CTAs that gate on unlock will be
   * disabled. Use this when you only need the JWT for API calls.
   */
  applyJwtToPage(page: Page): Promise<void>;
}

// ---------------------------------------------------------------------------
// UI-driven signup so we exercise the real crypto path
// ---------------------------------------------------------------------------

const KDF_KEY = "klc.parent.session"; // sessionStorage key shared with FE

async function signupParentViaUi(
  browser: Browser,
  email: string,
  passphrase: string,
): Promise<{
  jwt: string;
  parentId: string;
  expiresAt: string;
  storage: { jwt: string; parentId: string; expiresAt: string; children: unknown[] };
}> {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  try {
    await page.goto("/parent/signup");
    await page.fill('[data-testid="signup-email"]', email);
    await page.fill('[data-testid="passphrase"]', passphrase);
    await page.fill('[data-testid="passphrase-confirm"]', passphrase);
    await page.check('[data-testid="ack-checkbox"]');
    await page.click('[data-testid="signup-submit"]');
    // Move to the verify step.
    await page.getByRole("button", { name: /i have the code/i }).click();
    const code = await latestOtpFor(page, email, {
      purpose: "login",
      timeoutMs: 10_000,
    });
    await page.fill('[data-testid="otp-input"]', code);
    await page.fill('[data-testid="signup-verify-passphrase"]', passphrase);
    await page.click('[data-testid="otp-submit"]');
    await page.waitForURL(/\/parent\/dashboard/, { timeout: 30_000 });
    const raw = await page.evaluate(
      (key) => sessionStorage.getItem(key),
      KDF_KEY,
    );
    if (!raw) {
      throw new Error("sessionStorage[klc.parent.session] empty after signup.");
    }
    const parsed = JSON.parse(raw) as {
      jwt: string;
      parentId: string;
      expiresAt: string;
      children: unknown[];
    };
    return {
      jwt: parsed.jwt,
      parentId: parsed.parentId,
      expiresAt: parsed.expiresAt,
      storage: parsed,
    };
  } finally {
    await ctx.close();
  }
}

// ---------------------------------------------------------------------------
// Backend helpers used by the parent fixture
// ---------------------------------------------------------------------------

function randomBytes(n: number): Uint8Array {
  const out = new Uint8Array(n);
  globalThis.crypto.getRandomValues(out);
  return out;
}

function bytesToBase64(bytes: Uint8Array): string {
  let bin = "";
  for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
  return globalThis.btoa(bin);
}

function makeAuthedFetch(
  apiCtx: APIRequestContext,
  jwt: string,
): ParentSession["authedFetch"] {
  return async <T>(
    path: string,
    init: { method?: string; data?: unknown } = {},
  ): Promise<T> => {
    const method = (init.method ?? "GET").toUpperCase();
    const url = path.startsWith("http")
      ? path
      : `${BACKEND_URL}${path.startsWith("/") ? "" : "/"}${path}`;
    const opts: { headers: Record<string, string>; data?: unknown } = {
      headers: { Authorization: `Bearer ${jwt}` },
    };
    if (init.data !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.data = init.data;
    }
    let res;
    if (method === "GET") res = await apiCtx.get(url, opts);
    else if (method === "DELETE") res = await apiCtx.delete(url, opts);
    else if (method === "POST") res = await apiCtx.post(url, opts);
    else if (method === "PATCH") res = await apiCtx.patch(url, opts);
    else if (method === "PUT") res = await apiCtx.put(url, opts);
    else throw new Error(`unsupported method ${method}`);
    if (!res.ok() && res.status() !== 204) {
      throw new Error(
        `authedFetch ${method} ${url} failed ${res.status()}: ${await res.text()}`,
      );
    }
    if (res.status() === 204) {
      return undefined as unknown as T;
    }
    const text = await res.text();
    if (!text) return undefined as unknown as T;
    try {
      return JSON.parse(text) as T;
    } catch {
      return text as unknown as T;
    }
  };
}

async function createChildViaApi(
  parent: ParentSession,
  nickname: string,
  sessionMinutes: number,
  activeHoursStart: number,
  activeHoursEnd: number,
): Promise<CreatedChild> {
  // wrapped MK material is a pretend ciphertext (32B + 16B GCM tag) — the
  // BE persists it as opaque blobs and the kid runtime never reads it.
  const wrappedMk = bytesToBase64(randomBytes(48));
  const wrappedMkNonce = bytesToBase64(randomBytes(12));
  const ck = randomBytes(32);
  const childKeyB64 = bytesToBase64(ck);
  const body = await parent.authedFetch<{ id: string; link_url: string }>(
    "/api/parent/children",
    {
      method: "POST",
      data: {
        nickname_hint: nickname,
        wrapped_child_key_mk: wrappedMk,
        wrapped_child_key_mk_nonce: wrappedMkNonce,
        session_minutes: sessionMinutes,
        active_hours_start: activeHoursStart,
        active_hours_end: activeHoursEnd,
      },
    },
  );
  return { childId: body.id, linkUrl: body.link_url, childKeyB64 };
}

async function issueGrantViaApi(
  parent: ParentSession,
  child: CreatedChild,
  days: number,
): Promise<GrantInfo> {
  const body = await parent.authedFetch<{
    grant_id: string;
    expires_at: string;
  }>("/api/auth/grants/issue", {
    method: "POST",
    data: {
      child_id: child.childId,
      child_key_b64: child.childKeyB64,
      days,
    },
  });
  return { grantId: body.grant_id, expiresAt: body.expires_at };
}

// ---------------------------------------------------------------------------
// Worker-scoped parent fixture
// ---------------------------------------------------------------------------

let workerCachedParent:
  | {
      session: ParentSession;
      apiCtx: APIRequestContext;
      storage: {
        jwt: string;
        parentId: string;
        expiresAt: string;
        children: unknown[];
      };
    }
  | null = null;

interface Fixtures {
  parent: ParentFixture;
}

/**
 * The shared ``test`` import for every spec that wants a pre-minted
 * parent. Specs that drive the signup wizard themselves (i.e. the
 * ``parent-onboarding`` spec) should import the bare ``test`` from
 * ``@playwright/test`` instead.
 */
export const test = base.extend<Fixtures>({
  // eslint-disable-next-line no-empty-pattern
  parent: async ({ browser }, use) => {
    if (!workerCachedParent) {
      const email = uniqueTestEmail("worker-parent");
      const passphrase = "correct horse battery staple e2e";
      const signed = await signupParentViaUi(browser, email, passphrase);
      const apiCtx = await playwrightRequest.newContext({
        baseURL: BACKEND_URL,
      });
      const session: ParentSession = {
        jwt: signed.jwt,
        parentId: signed.parentId,
        email,
        passphrase,
        authedFetch: makeAuthedFetch(apiCtx, signed.jwt),
      };
      workerCachedParent = { session, apiCtx, storage: signed.storage };
    }

    const { session, storage } = workerCachedParent;

    const fixture: ParentFixture = {
      ...session,
      createChild: (args = {}) =>
        createChildViaApi(
          session,
          args.nickname ?? "TestChild",
          args.sessionMinutes ?? 30,
          args.activeHoursStart ?? 0,
          args.activeHoursEnd ?? 23,
        ),
      issueGrant: (child, days = 30) => issueGrantViaApi(session, child, days),
      applyJwtToPage: async (page) => {
        // Refresh the children list before stamping sessionStorage so the
        // dashboard sees children minted via createChild() during the spec.
        // Without this, /parent/dashboard/child/:newId redirects home
        // because auth.children is the stale list from signup.
        let children: unknown[] = storage.children;
        try {
          children = await session.authedFetch<unknown[]>(
            "/api/parent/children",
          );
        } catch {
          // Best effort — fall back to the cached list. Most specs that
          // hit this branch don't actually navigate to a per-child route.
        }
        const fresh = { ...storage, children };
        await page.addInitScript(
          ({ key, value }) => {
            try {
              sessionStorage.setItem(key, value);
            } catch {
              /* ignore */
            }
          },
          { key: KDF_KEY, value: JSON.stringify(fresh) },
        );
      },
      loginToPage: async (page) => {
        // Re-fetch /api/parent/children so the dashboard sees the latest
        // children list (including any minted via createChild() during
        // the spec). Then drive the real login UI so the in-memory
        // crypto state ends up unlocked.
        await page.goto("/parent/login");
        await page.fill('[data-testid="login-email"]', session.email);
        await page.click('[data-testid="login-submit"]');
        await page
          .getByRole("button", { name: /i have the code/i })
          .click();
        const code = await latestOtpFor(page, session.email, {
          purpose: "login",
          timeoutMs: 10_000,
        });
        await page.fill('[data-testid="otp-input"]', code);
        await page.fill(
          '[data-testid="login-passphrase"]',
          session.passphrase,
        );
        await page.click('[data-testid="otp-submit"]');
        await page.waitForURL(/\/parent\/dashboard/, { timeout: 30_000 });
      },
    };

    await use(fixture);
  },
});

export { expect };
