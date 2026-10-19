# Resume here (handoff, 19 Oct 2026, ~19:45; both sessions closed after this)

A new session starts with `graphify-out/STATUS.md`, then the rules at the top of `COORDINATION.md` (sections 1–3) and
the Queue in `REQUESTS.md`. **Code map first:** `& "$env:APPDATA\Python\Python312\Scripts\graphify.exe" query "<question>"`
(see CLAUDE.md). This file replaces the 14 Oct handoff; its old release steps are history in PROGRESS and the COORDINATION Log.

## The user's working rules (keep them)
- Reply in simple English (the user writes Hinglish). Short lists, no tangents.
- **Small and fast tasks unless the user says otherwise** (16 Oct); ask before anything long.
- **Full suites before every deploy** (19 Oct, "test fully then deploy"): backend `pytest -n 8 --dist loadfile -q -p no:cacheprovider`
  (~22 min, below-normal priority), `tsc`, `vitest`, then the full Playwright run (~22 min). A single test that fails
  under load and passes alone counts as green; note it and have it fixed.
- **Work split (19 Oct):** orbit-65 builds (one branch per item from `origin/main`, runs the specs of the pages it
  touches); the lead reviews, merges into `release/<version>` in `..\Orbit-062`, runs the full suites, deploys, checks
  live, merges to main, updates the docs. Security-sensitive changes get a lead review (e.g. #48 S1).
- **The server goes live before the PC Helper that needs it**; the user signs PC Helper releases (`New-OrbitRelease.ps1`).
- Live data changes, deploys of the user's own settings and PSK switches are the user's (give click lists).
- Commit as `white-venom <kansalsujeetdps@gmail.com>`, plain messages, never mention Claude; push after every commit.

## Live now
**Server 0.6.13** (`f227c13`; main has it plus docs). The UI tidy-up of every page is complete. **PC Helper 0.7.1** released 19 Oct, "used for new installs";
Orbit Setup 0.7.1 on `/get` and https://orbitsetup.vercel.app. Automatic updates are on (user's choice); the 0.7.0 run
was moved from the pilot to 25 % (next step 20 Oct ~17:13 IST); 0.7.1 starts its own run. **Recovery:**
`Desktop\Orbit-Recover.cmd` (`infra\host\Orbit-Recover.ps1`); `infra\host\last-good.txt` = the last verified deploy
(update it after each one; only refs at or after 0.6.10, see HANDOFF-OPS).

## How to deploy (the lead)
1. In `..\Orbit-062` or `..\Orbit-0613` (both have a real `frontend\node_modules`; a junction makes vite refuse files): `git checkout -b release/<v> origin/main`, merge the
   branches, raise `backend/app/__init__.py`, push.
2. Full suites: backend `.venv\Scripts\python.exe -m pytest -n 8 --dist loadfile -q -p no:cacheprovider` (below-normal
   priority, ~22 min; skip only when no backend file changed since the last full run), then `npx tsc -b --noEmit`,
   `npx vitest run`, `npx playwright test` (~25 min). **Two browser runs can go side by side** in two folders with
   `$env:ORBIT_E2E_API_PORT` / `$env:ORBIT_E2E_WEB_PORT` set to free ports (e.g. 8061 / 5191) in the second one.
3. Take the live lock (COORDINATION.md), then `& .\infra\host\Update-OrbitVM.ps1 -Ref <commit>` (never wrap it in
   `2>&1` or `*>`: vite's stderr stops the script).
4. Live checks: health on 192.168.5.67 and 192.168.72.67, the changed pages 200, `Test-OrbitMeshLink.ps1`,
   `Test-OrbitMeshTls.ps1`.
5. Merge to main (fast-forward, or a normal merge if main moved), `last-good.txt`, release the lock, Log line,
   PROGRESS / REQUESTS / demo files, commit, push.
- Read-only VM checks: copy a small bash script with scp, send the base64 sudo password on stdin
  (`ConvertTo-SecureString` of `E:\Orbit-VM\secrets\orbit-test-guest-password.dpapi`), never on a command line.

## In progress
- Nothing is being built (both sessions closed 19 Oct evening); no server branch waits for a deploy.
- The automatic PC Helper rollout (0.7.0 at 25 %, then 0.7.1).
- Phase 3 pilot in room UG-103 SISL (profile "Pilot blocks").

## Waiting on the user
- Automatic updates: set the **pilot list to 2 online non-trading PCs** (Admin → Agent updates → Automatic updates);
  the lab VMs in the pilot are off, so a run stalls there.
- **SERVER (WIN-4MAVCETH9KR):** its updater has been silent since 13 Oct (still PC Helper 0.2.6). After 15:30:
  device page → "Restart Orbit services", then "Update"; if it still doesn't move, a manual rollout of 0.7.1 to SERVER.
- **PRIYANSHU-IT:** its updater never checked in (no policy, no updates): run Orbit Setup 0.7.1 on it once.
- **DESKTOP-I0ICHHL:** 360 Total Security blocks the downloads policy: add Orbit to 360's trusted list or remove 360.
- Own live settings (optional): Zabbix `psk-only` (once every PC shows PSK), 2-step login for the dashboard's super
  admins, delete the stale MeshCentral entries (old WIN-OBU4J742GQC node, the second ORBIT-LAB-02).
- The Phase 2 demo, when the user wants it.

## Waiting on the firewall team
- Question 1 of `PHASE4-PLAN.md` §8 (how many FortiGate / Sophos, Sophos model, HA, who holds the login, which box is
  192.168.5.1) and 13–16 (the static IP and the port-forward for the outside door, who manages the firewall).
- FG-60F access (request 72) and an API login on 192.168.5.1: the "IPs and ports" panel shows data only then, and
  firewall control (#54) can be tested only then.
- The one port-forward for the outside door (request 23: a PC on another internet line, 192.168.0.247).

## Gotchas
- Playwright needs a real `frontend\node_modules` (vite refuses a junction: font 403s); build in `..\Orbit-062`.
- **Removing a worktree:** first delete its junctions (`backend\.venv`, `frontend\node_modules`) with
  `[IO.Directory]::Delete($path, $false)` (removes only the link), then `git worktree remove --force`.
- PowerShell 5.1: pass commit messages with `-F <file>` when they contain quotes; `Set-Content` defaults to ANSI.
- Don't run `prettier` on the frontend: the repo doesn't use it (it rewrites whole files).
- The demo provider's MeshCentral nodes follow `providers/demo._is_online` (else every offline demo PC shows online).
- A `.env` change recreates the Zabbix containers at deploy (~1 min monitoring gap).
