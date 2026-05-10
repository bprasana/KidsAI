/**
 * Runtime configuration shim.
 *
 * In dev, Vite injects ``VITE_API_BASE`` / ``VITE_WS_BASE`` at build time
 * via ``import.meta.env``. That works for `npm run dev` but bakes the values
 * into the bundle, which means the same production bundle cannot be reused
 * across staging + prod environments.
 *
 * The container's nginx entrypoint writes a tiny ``/runtime-config.js``
 * file at startup that sets ``window.__KLC_RUNTIME_CONFIG__`` from the
 * container's environment. The shim below reads that global first and
 * falls back to ``import.meta.env`` so dev (`npm run dev`, the existing
 * docker-compose.yml hot-reload stack, vitest under jsdom) keeps working
 * unchanged.
 *
 * Anywhere in the app that previously did:
 *
 *   const BASE = import.meta.env.VITE_API_BASE;
 *
 * should now do:
 *
 *   import { runtimeConfig } from "@/lib/runtimeConfig";
 *   const BASE = runtimeConfig.apiBase;
 *
 * to keep the dev path identical and pick up the prod overrides on the
 * server-rendered HTML page.
 */

interface KlcRuntimeConfig {
  apiBase?: string;
  wsBase?: string;
}

declare global {
  interface Window {
    __KLC_RUNTIME_CONFIG__?: KlcRuntimeConfig;
  }
}

function readWindowConfig(): KlcRuntimeConfig {
  if (typeof window === "undefined") return {};
  const raw = window.__KLC_RUNTIME_CONFIG__;
  if (!raw || typeof raw !== "object") return {};
  return raw;
}

function trimOrUndef(v: unknown): string | undefined {
  if (typeof v !== "string") return undefined;
  const t = v.trim();
  return t.length > 0 ? t : undefined;
}

/**
 * Resolve the backend HTTP base URL. Order of precedence:
 *   1. ``window.__KLC_RUNTIME_CONFIG__.apiBase`` (set by the prod
 *      nginx entrypoint via ``runtime-config.js``).
 *   2. ``import.meta.env.VITE_API_BASE`` (build-time fallback for dev,
 *      vitest, and any deploy that prefers a baked config).
 *   3. Empty string — same-origin fetches via ``/api/...``. This is the
 *      preferred prod default behind the bundled nginx, which proxies
 *      ``/api/`` to the backend service.
 */
export function getApiBase(): string {
  return (
    trimOrUndef(readWindowConfig().apiBase) ??
    trimOrUndef(import.meta.env.VITE_API_BASE) ??
    ""
  );
}

/**
 * Resolve the backend WebSocket base URL. Returns ``undefined`` when no
 * explicit value is configured; callers (``resolveWsUrl``) then fall back
 * to ``window.location.origin`` with the http→ws swap.
 */
export function getWsBase(): string | undefined {
  return (
    trimOrUndef(readWindowConfig().wsBase) ??
    trimOrUndef(import.meta.env.VITE_WS_BASE)
  );
}

export const runtimeConfig = {
  get apiBase(): string {
    return getApiBase();
  },
  get wsBase(): string | undefined {
    return getWsBase();
  },
};

export default runtimeConfig;
