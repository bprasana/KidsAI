/**
 * Phase 9.3 — Playwright global setup.
 *
 * Brings up the full Docker stack (postgres + backend + frontend) with
 * ``ENV=test`` so the dev-only routes (``/dev/last-otp``, ``/dev/fast-forward``,
 * ``/dev/seed-admin``) are mounted and the LocalCaptureProvider +
 * MockGeminiTransport replace real Gmail / real Gemini.
 *
 * Behavior
 * --------
 * 1. Idempotently rewrites the repo's ``.env`` so ``ENV=test`` and the
 *    SMTP / Gemini credentials are blank (mirrors ``make e2e-stack-up``).
 *    This is the same logic as the Makefile target — duplicated here so
 *    a developer can call ``npm run e2e`` without first running make.
 * 2. Runs ``docker compose up -d`` from the repo root and waits up to 90s
 *    for ``http://localhost:5173`` and ``http://localhost:8000/api/health``
 *    to return 200.
 * 3. If the stack is already healthy (developer left it running), the
 *    setup is a fast no-op (~2-3s). The compose command is idempotent —
 *    docker compose will leave running containers untouched.
 *
 * Teardown
 * --------
 * The matching ``global-teardown.ts`` is a no-op so we leave the stack
 * up between local runs (faster iteration). CI is expected to tear the
 * stack down at the end of the job (e.g. ``docker compose down``).
 */
import { execSync, spawnSync } from "node:child_process";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { request as playwrightRequest } from "@playwright/test";

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(HERE, "..", "..");
const ENV_FILE = resolve(REPO_ROOT, ".env");
const ENV_EXAMPLE = resolve(REPO_ROOT, ".env.example");

const FRONTEND_URL = process.env.E2E_BASE_URL || "http://localhost:5173";
const BACKEND_URL = process.env.E2E_BACKEND_URL || "http://localhost:8000";

// Knobs that the suite needs the backend to honor.
// - ENV=test mounts the /dev/* routes and forces the in-process
//   LocalCaptureProvider + MockGeminiTransport regardless of credentials.
// - GEMINI_API_KEY blank ⇒ MockGeminiTransport even outside test env.
// - SMTP_USERNAME/PASSWORD blank ⇒ LocalCaptureProvider even outside test.
// We force all three so a misconfigured ``.env`` can't accidentally
// burn real Gemini credits or send real OTPs during a CI run.
const REQUIRED_ENV: Record<string, string> = {
  ENV: "test",
  GEMINI_API_KEY: "",
  SMTP_USERNAME: "",
  SMTP_PASSWORD: "",
  RUN_LIVE_GEMINI: "0",
  RUN_LIVE_SMTP: "0",
};

function ensureEnvFile(): void {
  if (!existsSync(ENV_FILE)) {
    if (!existsSync(ENV_EXAMPLE)) {
      throw new Error(
        `Cannot find .env or .env.example at ${REPO_ROOT}. ` +
          "Make sure you ran ``cp .env.example .env`` first.",
      );
    }
    writeFileSync(ENV_FILE, readFileSync(ENV_EXAMPLE, "utf8"), "utf8");
  }
  let content = readFileSync(ENV_FILE, "utf8");
  for (const [key, value] of Object.entries(REQUIRED_ENV)) {
    const re = new RegExp(`^${key}=.*$`, "m");
    if (re.test(content)) {
      content = content.replace(re, `${key}=${value}`);
    } else {
      content = content.trimEnd() + `\n${key}=${value}\n`;
    }
  }
  writeFileSync(ENV_FILE, content, "utf8");
}

function dockerComposeUp(): void {
  const result = spawnSync(
    "docker",
    ["compose", "up", "-d", "--remove-orphans"],
    {
      cwd: REPO_ROOT,
      stdio: "inherit",
      shell: false,
    },
  );
  if (result.status !== 0) {
    throw new Error(
      `docker compose up failed (exit=${result.status}). ` +
        "Make sure Docker Desktop is running.",
    );
  }
}

async function pollUntilOk(url: string, timeoutMs: number): Promise<void> {
  const ctx = await playwrightRequest.newContext();
  const deadline = Date.now() + timeoutMs;
  let lastStatus = 0;
  let lastErr: string | null = null;
  try {
    while (Date.now() < deadline) {
      try {
        const res = await ctx.get(url, { timeout: 5_000 });
        lastStatus = res.status();
        if (res.ok()) return;
      } catch (e) {
        lastErr = e instanceof Error ? e.message : String(e);
      }
      await sleep(500);
    }
  } finally {
    await ctx.dispose();
  }
  throw new Error(
    `Timed out waiting for ${url} to return 200 within ${timeoutMs}ms. ` +
      `Last status=${lastStatus}, last error=${lastErr ?? "none"}.`,
  );
}

function sleep(ms: number): Promise<void> {
  return new Promise((r) => setTimeout(r, ms));
}

async function ensureBackendIsTestEnv(): Promise<void> {
  // The backend may have been started without ENV=test (e.g. someone ran
  // ``docker-up`` earlier). Restart the backend container so it re-reads
  // ``.env`` after our ensureEnvFile() rewrite. Idempotent — restarting an
  // already-test-env container is fine and is faster than a full ``up``.
  spawnSync("docker", ["compose", "restart", "backend"], {
    cwd: REPO_ROOT,
    stdio: "inherit",
  });
  // Give uvicorn ~5s to come back. The pollUntilOk below covers the
  // upper bound but waiting a beat avoids a noisy first failure.
  await sleep(2_000);
}

function dockerAvailable(): boolean {
  try {
    execSync("docker info", { stdio: "ignore" });
    return true;
  } catch {
    return false;
  }
}

async function probeHealth(): Promise<boolean> {
  // Quick best-effort probe: if the stack is already up + healthy AND the
  // backend reports {env: "test"}, skip the rewrite + restart entirely.
  const ctx = await playwrightRequest.newContext();
  try {
    const res = await ctx.get(`${BACKEND_URL}/api/health`, { timeout: 2_000 });
    if (!res.ok()) return false;
    const body = (await res.json()) as { env?: string };
    if (body.env !== "test") return false;
    const fe = await ctx.get(FRONTEND_URL, { timeout: 2_000 });
    return fe.ok();
  } catch {
    return false;
  } finally {
    await ctx.dispose();
  }
}

export default async function globalSetup(): Promise<void> {
  if (!dockerAvailable()) {
    throw new Error(
      "Docker is not running. Start Docker Desktop and re-run ``npm run e2e``.",
    );
  }

  if (await probeHealth()) {
    // Stack already up with ENV=test — fastest path.
    // eslint-disable-next-line no-console
    console.log("[e2e] stack already healthy with ENV=test, skipping bootstrap.");
    return;
  }

  // eslint-disable-next-line no-console
  console.log("[e2e] booting docker stack with ENV=test ...");
  ensureEnvFile();
  dockerComposeUp();
  await ensureBackendIsTestEnv();

  await pollUntilOk(`${BACKEND_URL}/api/health`, 90_000);
  await pollUntilOk(FRONTEND_URL, 90_000);

  // Sanity probe — confirm /api/health really reports ENV=test now.
  const ctx = await playwrightRequest.newContext();
  try {
    const res = await ctx.get(`${BACKEND_URL}/api/health`);
    const body = (await res.json()) as { env?: string };
    if (body.env !== "test") {
      throw new Error(
        `Backend reported env=${body.env ?? "unknown"} after restart. ` +
          "Check the .env file and docker logs.",
      );
    }
  } finally {
    await ctx.dispose();
  }

  // eslint-disable-next-line no-console
  console.log("[e2e] stack ready. backend env=test confirmed.");
}
