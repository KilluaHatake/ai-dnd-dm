import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// V6b: the backend origin the dev/preview servers proxy to. The integration
// E2E (playwright.config.ts) points this at its test-owned uvicorn; the
// default is the canonical dev backend (plan §3 — single-process LAN server
// on :8000). Same-origin /api + /ws means the browser never needs CORS
// (the backend ships no CORS middleware by design — R3 surface stays minimal).
const backendOrigin = process.env.BACKEND_ORIGIN ?? "http://localhost:8000";

const proxy = {
  "/api": { target: backendOrigin, changeOrigin: true },
  // Frozen D3: /ws/{room_code} is a path-param-only WS route (no query
  // secrets). ws:true upgrades connections through the proxy.
  "/ws": { target: backendOrigin, changeOrigin: true, ws: true },
};

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: { proxy },
  preview: { proxy },
});
