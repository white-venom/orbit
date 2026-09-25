import { defineConfig, devices } from '@playwright/test'

// End-to-end tests run against their own stack so they never touch the live preview:
//   backend  http://127.0.0.1:8050  (fresh SQLite in the OS temp folder, demo data)
//   frontend http://127.0.0.1:5180  (vite dev, /api proxied to the backend above)
const API_PORT = process.env.ORBIT_E2E_API_PORT ?? '8050'
const WEB_PORT = process.env.ORBIT_E2E_WEB_PORT ?? '5180'

export default defineConfig({
  testDir: './e2e',
  outputDir: './test-results',
  // The tests share one database and one admin account (logout ends every session), so run them one at a time.
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 90_000,
  expect: { timeout: 10_000 },
  reporter: [['list'], ['html', { outputFolder: 'playwright-report', open: 'never' }]],
  use: {
    baseURL: `http://127.0.0.1:${WEB_PORT}`,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    timezoneId: 'Asia/Kolkata',
    locale: 'en-IN',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 900 } } }],
  webServer: [
    {
      command: 'node e2e/serve-backend.mjs',
      url: `http://127.0.0.1:${API_PORT}/api/health`,
      env: { ORBIT_E2E_API_PORT: API_PORT },
      reuseExistingServer: false,
      timeout: 120_000,
      stdout: 'ignore',
      stderr: 'pipe',
    },
    {
      command: `npx vite --host 127.0.0.1 --port ${WEB_PORT} --strictPort`,
      url: `http://127.0.0.1:${WEB_PORT}`,
      env: { ORBIT_API: `http://127.0.0.1:${API_PORT}` },
      reuseExistingServer: false,
      timeout: 120_000,
      stdout: 'ignore',
      stderr: 'pipe',
    },
  ],
})
