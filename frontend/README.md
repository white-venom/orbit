# Orbit frontend

React + Vite dashboard for Orbit. The API it talks to is in [`../backend`](../backend), the contract in [`../docs/api-contract.md`](../docs/api-contract.md) and the design rules in [`../design-system/orbit/MASTER.md`](../design-system/orbit/MASTER.md).

## Run in dev

```powershell
npm install
$env:ORBIT_API = "http://127.0.0.1:8000"   # where the backend runs (default)
npm run dev                                 # http://localhost:5173, /api is proxied to ORBIT_API
```

## Checks

```powershell
npx tsc -b --noEmit   # types (app, vite config, e2e tests)
npx eslint .          # lint
npx vitest run        # unit tests (src/**/*.test.ts[x])
npx vite build        # production build into dist/
```

## End-to-end tests (Playwright)

Browser tests in `e2e/` drive the real app in Chromium against their own throw-away stack, so they never touch a running dev server or database:

- backend on `127.0.0.1:8050`: a fresh SQLite file in the OS temp folder (`%TEMP%\orbit-e2e\`), demo data, login `admin` / `orbit-admin-123` (started by `e2e/serve-backend.mjs`, which needs `backend/.venv`)
- frontend on `127.0.0.1:5180`: `vite` dev server with `ORBIT_API` pointing at the backend above

Playwright starts and stops both servers itself.

First time only (no admin rights needed; the browser goes into your user profile):

```powershell
npm install
npx playwright install chromium
```

Run:

```powershell
npm run test:e2e                        # all tests (about 3 minutes)
npm run test:e2e -- e2e/staff.spec.ts   # one file
npm run test:e2e -- -g "pending"        # tests whose name matches
npx playwright show-report              # HTML report of the last run
```

Change the ports with `ORBIT_E2E_API_PORT` / `ORBIT_E2E_WEB_PORT` if 8050 or 5180 are taken.

What the tests cover:

| File | What |
|---|---|
| `auth.spec.ts` | wrong password message, sign in, log out, back to sign-in when the session is gone |
| `features.spec.ts` | device tree/search/filters and every device tab, pending approve by name and to a room, RDP live + history, Security filters and risky-port rows, login history, lines, firewalls, networks, Settings theme + change password, phone menu |
| `staff.spec.ts` | create a staff user with limited rights and one room, sign in as them (set-password screen, hidden menu items, "no access" pages, room-limited device list), admin password reset (needs the admin's own password), audit log entries |
| `pages.spec.ts` | every screen: no console errors or failed requests, no sideways overflow at 1440 and 375 px, axe with zero serious/critical issues in light and dark, English-only text, screenshots |

Tests run one at a time (`workers: 1`) because they share one database and logging out ends every session of that user.

Output (all git-ignored):

- `e2e/screenshots/`: every screen at 1440 px light and dark, and 375 px light
- `test-results/`: traces and screenshots of failed tests
- `playwright-report/`: HTML report

Firefox is not installed yet: Playwright's Firefox needs the Microsoft VC++ runtime (`msvcp140_1.dll`), which arrives with the admin host setup. After that, run `npx playwright install firefox`.

## Cross-check with Selenium (Chrome)

`e2e-selenium/` has a quick Selenium + pytest smoke test: every screen loads with no console errors and no sideways scroll, a device detail opens, and the theme toggle works. It runs against an Orbit that is **already running** (the local preview by default) and uses the installed Google Chrome. Selenium Manager downloads the matching chromedriver automatically.

First time only:

```powershell
python -m venv e2e-selenium\.venv
e2e-selenium\.venv\Scripts\python.exe -m pip install -r e2e-selenium\requirements.txt
```

Run:

```powershell
cd e2e-selenium
.\.venv\Scripts\python.exe -m pytest -q                      # headless, against http://127.0.0.1:5173
$env:ORBIT_E2E_HEADLESS = "0"; .\.venv\Scripts\python.exe -m pytest -q   # watch the browser
$env:ORBIT_E2E_URL = "https://orbit:8443"                    # point at another Orbit
```

Other settings: `ORBIT_E2E_USER` and `ORBIT_E2E_PASSWORD` (the defaults are the demo login).
