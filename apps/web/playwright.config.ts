import { defineConfig, devices } from "@playwright/test";

// `just e2e` exports THREADHAVEN_DATA_DIR (a fresh temp dir, migrated), THREADHAVEN_MODEL_PROVIDER
// and THREADHAVEN_FAKE_SCRIPT; both servers below inherit them. 127.0.0.1 because uvicorn
// listens on IPv4 and localhost can resolve to ::1.
const API_URL = "http://127.0.0.1:8000";
const WEB_URL = "http://127.0.0.1:5173";
const SERVER_START_TIMEOUT_MS = 60_000;

export default defineConfig({
  testDir: "./e2e",
  testMatch: "**/*.spec.ts",
  fullyParallel: false,
  workers: 1,
  forbidOnly: Boolean(process.env.CI),
  reporter: "list",
  use: { baseURL: WEB_URL, trace: "retain-on-failure" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    {
      command: "uv run uvicorn threadhaven_api.main:app --host 127.0.0.1 --port 8000",
      cwd: "../..",
      url: `${API_URL}/api/v1/health`,
      reuseExistingServer: false,
      timeout: SERVER_START_TIMEOUT_MS,
    },
    {
      command: "pnpm exec vite",
      url: WEB_URL,
      reuseExistingServer: false,
      timeout: SERVER_START_TIMEOUT_MS,
    },
  ],
});
