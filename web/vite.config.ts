/// <reference types="vitest/config" />
import { defineConfig } from "vite";

// The front end talks to the API under `/api` (see `src/config.ts`). During
// development and `vite preview` that prefix is proxied to the AnyDocument API
// server, so the browser sees a single origin and no CORS setup is needed.
const apiTarget = process.env.ANYDOC_API_URL ?? "http://127.0.0.1:8000";

const proxy = {
  "/api": {
    target: apiTarget,
    changeOrigin: true,
    rewrite: (path: string) => path.replace(/^\/api/, ""),
  },
};

export default defineConfig({
  server: { proxy },
  preview: { proxy },
  build: { outDir: "dist", sourcemap: true },
  test: {
    environment: "jsdom",
    include: ["tests/**/*.test.ts"],
  },
});
