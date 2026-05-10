/**
 * Phase 9.3 — backend test helpers.
 *
 * Thin wrappers around the ENV=test-only ``/dev/*`` routes. Each helper
 * accepts a Playwright ``request``-like context (a ``Page`` works because
 * ``page.request`` exposes the same ``APIRequestContext`` interface).
 *
 * The functions here are intentionally pure HTTP — no internal state,
 * no SDK plumbing. That keeps the fixtures composable and makes them
 * trivial to call from any spec.
 */
import type { APIRequestContext, Page } from "@playwright/test";

export const BACKEND_URL = (
  process.env.E2E_BACKEND_URL || "http://localhost:8000"
).replace(/\/$/, "");

type RequestLike = APIRequestContext | Page;

function ctxOf(target: RequestLike): APIRequestContext {
  // ``page.request`` is the per-page ``APIRequestContext`` instance and
  // shares cookies + storage state with the page. Plain ``APIRequestContext``
  // (e.g. from ``playwrightRequest.newContext()``) is used directly.
  return "request" in target ? target.request : target;
}

/**
 * Poll ``/dev/last-otp?email=...`` until an OTP for ``email`` is captured.
 * Returns the 6-digit code.
 *
 * @param target Playwright ``Page`` or raw ``APIRequestContext``.
 * @param email  The address the OTP was sent to.
 * @param opts.purpose  Optional filter on ``purpose`` (e.g. ``"login"``,
 *                      ``"new_device"``). When set, the helper retries until
 *                      the captured purpose matches.
 * @param opts.notBeforeMs  Optional lower bound on the OTP's
 *                          ``captured_at`` (epoch ms). Specs use this to
 *                          discard stale OTPs left in the
 *                          ``LocalCaptureProvider`` buffer by a previous
 *                          spec on the same worker-cached parent. Capture
 *                          ``Date.now() - 250`` (small clock-skew
 *                          buffer) right before the action that should
 *                          mint a fresh OTP, then pass it here.
 * @param opts.timeoutMs Max wait. Default 8s — generous because the login
 *                       request → email capture round-trip can take ~1s on
 *                       a cold backend.
 */
export async function latestOtpFor(
  target: RequestLike,
  email: string,
  opts: {
    purpose?: string;
    timeoutMs?: number;
    pollMs?: number;
    notBeforeMs?: number;
  } = {},
): Promise<string> {
  const { purpose, timeoutMs = 8_000, pollMs = 200, notBeforeMs } = opts;
  const ctx = ctxOf(target);
  const url = `${BACKEND_URL}/dev/last-otp?email=${encodeURIComponent(email)}`;
  const deadline = Date.now() + timeoutMs;
  let lastStatus = 0;
  let lastBody: string | null = null;
  while (Date.now() < deadline) {
    const res = await ctx.get(url);
    lastStatus = res.status();
    if (res.ok()) {
      const body = (await res.json()) as {
        code: string;
        purpose: string;
        captured_at_ms?: number;
      };
      lastBody = JSON.stringify(body);
      const purposeOk = !purpose || body.purpose === purpose;
      const ageOk =
        notBeforeMs === undefined ||
        (body.captured_at_ms !== undefined &&
          body.captured_at_ms >= notBeforeMs);
      if (purposeOk && ageOk) {
        return body.code;
      }
    }
    await new Promise((r) => setTimeout(r, pollMs));
  }
  throw new Error(
    `latestOtpFor(${email}, purpose=${purpose ?? "any"}, notBeforeMs=${notBeforeMs ?? "n/a"}) ` +
      `timed out after ${timeoutMs}ms. Last status=${lastStatus}, last body=${lastBody ?? "n/a"}.`,
  );
}

/**
 * Move a child session's ``ends_at`` so it ends in ``seconds`` from now.
 * Negative values move the end into the past (forces ``time_up``).
 *
 * Wraps ``POST /dev/fast-forward``.
 */
export async function expireSessionSoon(
  target: RequestLike,
  childSessionId: string,
  seconds = 4,
): Promise<void> {
  const ctx = ctxOf(target);
  const res = await ctx.post(`${BACKEND_URL}/dev/fast-forward`, {
    data: {
      child_session_id: childSessionId,
      seconds_until_end: seconds,
    },
  });
  if (!res.ok()) {
    throw new Error(
      `expireSessionSoon(${childSessionId}) failed ${res.status()}: ${await res.text()}`,
    );
  }
}

/**
 * Convenience alias kept for spec-readability — sometimes you want to
 * push the session into the past explicitly (e.g. force ``time_up``).
 */
export async function expireSessionNow(
  target: RequestLike,
  childSessionId: string,
): Promise<void> {
  await expireSessionSoon(target, childSessionId, -5);
}

/**
 * Approve a kid's pending device by capturing the freshest ``new_device``
 * OTP for ``parentEmail`` and POSTing it to the public
 * ``/api/auth/verify-otp`` endpoint with ``purpose="new_device"``. The
 * BE flips the matching ``Device`` row's ``approved_at`` so the kid
 * page's idempotent ``/api/auth/child-session`` poll succeeds on its
 * next tick.
 *
 * This is the API-only fast path — most specs use it because the
 * AlertsPanel UI approval flow is exercised in dedicated specs
 * (``parent-alerts.spec.ts`` and ``kid-session-happy-path.spec.ts``).
 *
 * Returns the captured OTP code so callers can assert on it if they
 * need to (most don't).
 */
export async function approveKidDeviceViaApi(
  target: RequestLike,
  parentEmail: string,
  opts: { timeoutMs?: number; notBeforeMs?: number } = {},
): Promise<string> {
  const ctx = ctxOf(target);
  const code = await latestOtpFor(ctx, parentEmail, {
    purpose: "new_device",
    timeoutMs: opts.timeoutMs ?? 15_000,
    notBeforeMs: opts.notBeforeMs,
  });
  const res = await ctx.post(`${BACKEND_URL}/api/auth/verify-otp`, {
    data: { email: parentEmail, code, purpose: "new_device" },
  });
  if (!res.ok()) {
    throw new Error(
      `approveKidDeviceViaApi(${parentEmail}) failed ${res.status()}: ${await res.text()}`,
    );
  }
  return code;
}

/**
 * Append a parent_id to the in-memory ``ADMIN_PARENT_IDS`` allow-list so
 * the parent can call ``/api/admin/*``. Idempotent on the backend.
 *
 * Wraps ``POST /dev/seed-admin``.
 */
export async function seedAdmin(
  target: RequestLike,
  parentId: string,
): Promise<{ adminParentIds: string[] }> {
  const ctx = ctxOf(target);
  const res = await ctx.post(`${BACKEND_URL}/dev/seed-admin`, {
    data: { parent_id: parentId },
  });
  if (!res.ok()) {
    throw new Error(
      `seedAdmin(${parentId}) failed ${res.status()}: ${await res.text()}`,
    );
  }
  const body = (await res.json()) as {
    parent_id: string;
    admin_parent_ids: string[];
  };
  return { adminParentIds: body.admin_parent_ids };
}

/**
 * Probe the backend health endpoint. Useful as a quick sanity check at
 * the top of a spec when you suspect the stack might have died between
 * specs (e.g. backend container restarted).
 */
export async function backendIsHealthy(
  target: RequestLike,
): Promise<boolean> {
  const ctx = ctxOf(target);
  try {
    const res = await ctx.get(`${BACKEND_URL}/api/health`);
    if (!res.ok()) return false;
    const body = (await res.json()) as { env?: string };
    return body.env === "test";
  } catch {
    return false;
  }
}

/**
 * Generate a unique sub-addressed test email so concurrent specs and
 * repeated runs never collide in the OTP capture buffer.
 */
export function uniqueTestEmail(prefix: string): string {
  const stamp = Date.now().toString(36);
  const rnd = Math.random().toString(36).slice(2, 6);
  return `${prefix}+${stamp}${rnd}@example.com`;
}
