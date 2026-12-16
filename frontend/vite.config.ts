import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// In dev, Vite serves the UI on :5173 and proxies API + WebSocket calls to
// the FastAPI container on :8000, so the browser sees one origin, the same
// as in production where FastAPI serves the built files itself.
const API = process.env.HOOSEAT_API ?? "http://localhost:8000";
const apiPaths = ["/auth", "/libraries", "/floors", "/holds", "/bookings", "/admin", "/health"];

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    proxy: {
      ...Object.fromEntries(apiPaths.map((p) => [p, { target: API, changeOrigin: true }])),
      "/ws": { target: API.replace(/^http/, "ws"), ws: true },
    },
  },
  build: { sourcemap: true },
});
