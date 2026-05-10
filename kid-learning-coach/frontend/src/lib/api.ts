import { runtimeConfig } from "./runtimeConfig";

function joinUrl(path: string): string {
  if (/^https?:\/\//i.test(path)) return path;
  // Resolve at call time, not module load — so the prod runtime-config.js
  // shim that hydrates ``window.__KLC_RUNTIME_CONFIG__`` BEFORE the bundled
  // JS runs is reflected here. In dev (vite, vitest), this falls back to
  // ``import.meta.env.VITE_API_BASE`` which keeps existing behaviour.
  const base = runtimeConfig.apiBase;
  if (!base) return path;
  if (base.endsWith("/") && path.startsWith("/")) return base + path.slice(1);
  if (!base.endsWith("/") && !path.startsWith("/")) return `${base}/${path}`;
  return base + path;
}

export interface ApiOptions extends Omit<RequestInit, "body"> {
  body?: unknown;
  jwt?: string;
}

export async function apiFetch<T = unknown>(
  path: string,
  options: ApiOptions = {},
): Promise<T> {
  const { body, jwt, headers, ...rest } = options;
  const finalHeaders: Record<string, string> = {
    Accept: "application/json",
    ...(headers as Record<string, string> | undefined),
  };
  let finalBody: BodyInit | undefined;
  if (body instanceof FormData) {
    finalBody = body;
  } else if (body !== undefined) {
    finalHeaders["Content-Type"] = "application/json";
    finalBody = JSON.stringify(body);
  }
  if (jwt) finalHeaders.Authorization = `Bearer ${jwt}`;

  // Phase 9.1 hot-fix: the kid-tab POST to /api/auth/child-session relies on
  // a long-lived ``klc_device`` HttpOnly cookie to dedupe a same-browser
  // revisit onto a single ``devices`` row. The browser will only ROUND-TRIP
  // that cookie for a cross-origin (5173 -> 8000) fetch when we explicitly
  // opt in with ``credentials: "include"``. Default ``omit`` made the
  // cookie invisible on every poll, which created a fresh device row +
  // fresh new_device OTP every ~7s and spammed the parent's inbox. Set the
  // option globally so every backend request keeps the cookie in scope —
  // none of our endpoints rely on credentialled requests being silently
  // stripped, and any future cookie-backed endpoint just works.
  const res = await fetch(joinUrl(path), {
    ...rest,
    credentials: "include",
    headers: finalHeaders,
    body: finalBody,
  });

  const contentType = res.headers.get("content-type") ?? "";
  const isJson = contentType.includes("application/json");
  const payload: unknown = isJson ? await res.json().catch(() => null) : await res.text();

  if (!res.ok) {
    const message =
      isJson && payload && typeof payload === "object" && "message" in (payload as Record<string, unknown>)
        ? String((payload as Record<string, unknown>).message)
        : `Request failed (${res.status})`;
    const err = new ApiError(message, res.status, payload);
    throw err;
  }

  return payload as T;
}

export class ApiError extends Error {
  status: number;
  payload: unknown;
  constructor(message: string, status: number, payload: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.payload = payload;
  }
}

/**
 * Convenience getter for the resolved API base. Computed lazily so the prod
 * runtime-config shim can hydrate it before the bundled JS evaluates.
 */
export function getApiBase(): string {
  return runtimeConfig.apiBase;
}
