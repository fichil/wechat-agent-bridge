import { defineConfig, devices } from "@playwright/test";

const port = Number(process.env.BRIDGE_TEST_PORT || 15373);
export default defineConfig({
  testDir: "./e2e",
  testIgnore: "*-integration.spec.ts",
  fullyParallel: false,
  workers: 1,
  timeout: 30_000,
  use: {
    ...devices["Desktop Chrome"],
    channel: process.env.BRIDGE_TEST_BROWSER || "msedge",
    baseURL: "http://127.0.0.1:" + port,
    trace: "retain-on-failure",
  },
  webServer: {
    command: "npm run dev -- --port " + port,
    url: "http://127.0.0.1:" + port,
    reuseExistingServer: false,
    timeout: 30_000,
  },
});
