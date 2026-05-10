/**
 * Phase 9.3 — Playwright global teardown.
 *
 * Intentionally a no-op locally: the docker stack stays up between
 * runs so the next ``npm run e2e`` is fast (no rebuild, no migrations).
 * CI is expected to ``docker compose down`` at the end of the job.
 *
 * If you want the suite to bring the stack down at the end, set
 * ``E2E_COMPOSE_DOWN=1`` in the environment before running.
 */
import { spawnSync } from "node:child_process";
import { resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(HERE, "..", "..");

export default async function globalTeardown(): Promise<void> {
  if (process.env.E2E_COMPOSE_DOWN === "1") {
    // eslint-disable-next-line no-console
    console.log("[e2e] tearing down docker stack (E2E_COMPOSE_DOWN=1)...");
    spawnSync("docker", ["compose", "down"], {
      cwd: REPO_ROOT,
      stdio: "inherit",
    });
  }
}
