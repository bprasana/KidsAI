/**
 * Resolve a WebSocket URL given a raw value the backend handed us.
 *
 * Phase 8 lesson (HANDOFF.md): the backend's ``ws_url`` is often a path
 * (``/api/chat/ws?token=…``); if we hand that straight to ``new WebSocket(...)``
 * the browser resolves it against the Vite dev origin (``localhost:5173``)
 * instead of the FastAPI origin (``localhost:8000``) and the connection dies
 * instantly. The fix is a small helper that:
 *
 *   1. Returns absolute ``ws://`` / ``wss://`` URLs as-is.
 *   2. Otherwise prepends ``import.meta.env.VITE_WS_BASE`` (set in the dev
 *      docker stack to ``ws://localhost:8000``).
 *   3. Falls back to ``window.location.origin`` with ``http→ws`` swap if no
 *      env var is set (matches a same-origin reverse-proxied prod deploy).
 *
 * Kept in :mod:`lib/wsUrl` so both kid (``useChat``) and parent
 * (``useLiveMirror``) WebSocket hooks share one source of truth.
 */
import { runtimeConfig } from "./runtimeConfig";

export function resolveWsUrl(raw: string): string {
  if (/^wss?:\/\//i.test(raw)) return raw;
  // Resolve at call time so the prod runtime-config.js shim
  // (window.__KLC_RUNTIME_CONFIG__.wsBase) is reflected. Falls back to
  // ``import.meta.env.VITE_WS_BASE`` for dev / vitest.
  const explicitBase = runtimeConfig.wsBase;
  if (explicitBase) {
    const base = explicitBase.replace(/\/+$/, "");
    return raw.startsWith("/") ? `${base}${raw}` : `${base}/${raw}`;
  }
  if (typeof window !== "undefined" && window.location?.origin) {
    const origin = window.location.origin.replace(/^http/i, "ws");
    return raw.startsWith("/") ? `${origin}${raw}` : `${origin}/${raw}`;
  }
  return raw;
}

export default resolveWsUrl;
