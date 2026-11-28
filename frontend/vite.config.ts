import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// The backend runs on :8000; the browser only ever talks to /api on its own origin,
// so there is no CORS setup and the same paths work behind nginx in production.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: { "/api": "http://localhost:8000" },
  },
  test: {
    environment: "node",
  },
});
