import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

// Unit/component tests (Vitest + React Testing Library). E2E lives in e2e/
// and runs under Playwright (`npm run test:e2e`), not here.
export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.{ts,tsx}"],
    restoreMocks: true,
    // globals: true so @testing-library/react auto-registers cleanup between tests
    globals: true,
  },
});