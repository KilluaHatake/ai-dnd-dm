/**
 * Playwright config (task V4 gate, extended by V6b): the test run OWNS the
 * server lifecycle — `webServer` is an ARRAY:
 *
 *   1. a test-owned uvicorn (e2e/dev-stack.py) on a throwaway campaigns.db
 *      with the deterministic FakeLLMClient — no live LLM, no network. It
 *      backs the REAL-stack integration.spec.ts.
 *   2. `vite preview` serving dist/ on :4173, with BACKEND_ORIGIN pointing
 *      at (1) so the /api + /ws proxy forwards to the test backend — the
 *      browser stays same-origin (the backend ships no CORS by design).
 *
 * Unit/component tests live under src/ (Vitest); E2E specs live in e2e/.
 * The smoke spec stays hermetic (?mock=1) and does not depend on (1).
 */
import { defineConfig, devices } from "@playwright/test";

const PORT = 4173;
const BACKEND_PORT = Number(process.env.E2E_BACKEND_PORT ?? 8123);
const BACKEND_DB = process.env.E2E_DB_PATH ?? "/tmp/ai-dnd-dm-e2e/campaigns.db";
const BASE_URL = `http://localhost:${PORT}`;
const BACKEND_URL = `http://127.0.0.1:${BACKEND_PORT}`;

export default defineConfig({
  testDir: "./e2e",
  // V8: served.spec.ts runs against the single-origin SERVED stack under its
  // own config (playwright.served.config.ts) — excluded here so the default
  // dev-stack suite (uvicorn + vite preview) stays at 11 tests.
  testIgnore: "served.spec.ts",
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: [["list"]],
  timeout: 60_000,
  expect: { timeout: 15_000 },
  use: {
    baseURL: BASE_URL,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [
    { name: "chromium", use: { ...devices["Desktop Chrome"] } },
  ],
  webServer: [
    {
      // Test-owned real backend: REAL create_app + throwaway DB + FakeLLM.
      // Strict (no reuse): a stale server would mean a stale DB.
      command: `sh -c 'export E2E_PORT=${BACKEND_PORT} E2E_DB_PATH="${BACKEND_DB}"; exec ../backend/.venv/bin/python e2e/dev-stack.py'`,
      url: `${BACKEND_URL}/health`,
      reuseExistingServer: false,
      timeout: 60_000,
      stdout: "ignore",
      stderr: "pipe",
    },
    {
      // Build first so the smoke always tests current dist (build is ~1s).
      // BACKEND_ORIGIN wires the /api + /ws proxy to the test backend.
      command: `sh -c 'export BACKEND_ORIGIN=${BACKEND_URL}; npm run build && npx vite preview --port ${PORT} --strictPort'`,
      url: BASE_URL,
      reuseExistingServer: !process.env.CI,
      timeout: 120_000,
      stdout: "ignore",
      stderr: "pipe",
    },
  ],
});
