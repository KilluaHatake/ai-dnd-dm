/**
 * V8 (M8-lite) served-stack config — the SERVE-AND-PLAY gate.
 *
 * ONE origin: FastAPI serving the BUILT frontend (StaticFiles + SPA
 * fallback) + REST + WS, bound 0.0.0.0, throwaway DB + FakeLLM
 * (e2e/served-stack.py). No vite preview, no proxy — exactly what
 * scripts/serve_game.sh does for phones on the LAN.
 *
 * Kept SEPARATE from playwright.config.ts so the dev-stack suite (11 tests)
 * stays untouched; run with:
 *
 *   npx playwright test --config playwright.served.config.ts
 */
import { defineConfig, devices } from "@playwright/test";

const PORT = Number(process.env.SERVED_PORT ?? 8124);
const DB = process.env.SERVED_DB_PATH ?? "/tmp/ai-dnd-dm-served/campaigns.db";
const BASE_URL = `http://127.0.0.1:${PORT}`;

export default defineConfig({
  testDir: "./e2e",
  testMatch: "served.spec.ts",
  fullyParallel: false,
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
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    {
      // Build first — the served stack MUST serve the BUILT app — then boot
      // the single-origin server. Strict (no reuse): a stale server would
      // mean a stale dist/DB.
      command: `sh -c 'export SERVED_PORT=${PORT} SERVED_DB_PATH="${DB}"; npm run build && exec ../backend/.venv/bin/python e2e/served-stack.py'`,
      url: `${BASE_URL}/health`,
      reuseExistingServer: false,
      timeout: 120_000,
      stdout: "ignore",
      stderr: "pipe",
    },
  ],
});