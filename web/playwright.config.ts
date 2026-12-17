import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { defineConfig, devices } from "@playwright/test";

// End-to-end tests run the real API server (`anydoc serve`) and the Vite dev
// server, which proxies `/api` to it. Ports can be changed if they are taken.
const apiPort = Number(process.env.ANYDOC_E2E_API_PORT ?? 8765);
const webPort = Number(process.env.ANYDOC_E2E_WEB_PORT ?? 5174);
const python = process.env.ANYDOC_PYTHON ?? "python";
const storage = mkdtempSync(join(tmpdir(), "anydoc-e2e-"));

export default defineConfig({
  testDir: "e2e",
  timeout: 30_000,
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: 0,
  reporter: [["list"]],
  use: {
    baseURL: `http://127.0.0.1:${webPort}`,
    trace: "off",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    {
      command: `${python} -c "from anydoc.cli import main; main()" serve --host 127.0.0.1 --port ${apiPort} --storage-dir ${storage}`,
      url: `http://127.0.0.1:${apiPort}/health`,
      reuseExistingServer: false,
      timeout: 60_000,
      env: { ANYDOC_API_KEYS: "", ANYDOC_RATE_LIMIT: "0" },
    },
    {
      command: `npx vite --host 127.0.0.1 --port ${webPort} --strictPort`,
      url: `http://127.0.0.1:${webPort}/`,
      reuseExistingServer: false,
      timeout: 60_000,
      env: { ANYDOC_API_URL: `http://127.0.0.1:${apiPort}` },
    },
  ],
});
