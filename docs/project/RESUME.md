# Resume here (handoff, 14 Oct 2026, ~15:00)

> **15 Oct: the steps below are done (0.6.0, 0.6.1 and 0.6.2 are live; PC Helper 0.6.0 and Linux 0.1.1 are out; backups run nightly).** Start from `graphify-out/STATUS.md` and PROGRESS "Right now". What follows is kept for its rules and gotchas.

A new session starts with this file instead of the long chat history. Read it, then the rules at the top of
`COORDINATION.md` (sections 1–3) and the Queue in `REQUESTS.md` **on branch `release/0.6.0`** (the newest copy, in
`..\Orbit-r6\docs\project\REQUESTS.md`; main gets it with the merge below). **Code map first:**
`& "$env:APPDATA\Python\Python312\Scripts\graphify.exe" query "<question>"` (see CLAUDE.md).

## The user's working rules (12–14 Oct; keep them)
- A numbered queue; Build → Test locally → Deploy → Test live → Done; ask when blocked; never skip silently.
- **Tokens first (14 Oct): one helper at a time**; choose the model per task (Haiku lookups, Sonnet clear fixes / UI /
  docs / re-checks, Opus only for first security audits or cross-cutting design); small briefs with a step budget
  (~40 tool calls); helpers run only targeted tests; the lead runs full suites once per release; no long-running helpers.
- The outgoing lead's "move forward" counted as the user's "start" (12 Oct). Reply in simple English (user writes Hinglish).
- Progress board: `Documents\Orbit-Progress\build.ps1` now reads the newest `REQUESTS.md` by itself (every ask + the queue);
  keep REQUESTS.md current and rerun build.ps1 after each item.

## Live now
**0.6.0** (`2a406ce` = `main`, includes 0.5.0), deployed 14 Oct ~16:00; all checks OK (COORDINATION Log). Step 1 and
Step 2b are done; next is Step 2 (the user uploads PC Helper 0.6.0). Note for later deploys: since 0.6.0 port 8444 needs
the door guard's PROXY line, so the old "8444 = 403 / health 200" check fails while the door is off; use
`infra\host\Test-OrbitDoor.ps1` (door off = only the 4 "door on" checks fail). Never redirect the deploy's output
(`*>` or `2>&1`): vite's stderr then stops the script at the UI build.

## Step 1 (DONE 14 Oct): deploy 0.6.0 (it contains 0.5.0), after 15:30 (MeshCentral restarts once)
Branch `release/0.6.0` in `C:\Users\SUJEET\Downloads\Orbit-r6` (pushed). Full suites on 14 Oct: backend SQLite + PostgreSQL
(the only failures were 3 exact-match asserts in test_live_leftovers.py, fixed; 2 PG tests that passed alone),
vitest 627, Playwright 233/235 (both reruns pass), all agent / infra / Linux suites green. Migrations chain:
0026 → 0027 → 0028 → 0031 → 0034 → 0035 (one head).
1. In `..\Orbit-r6`: `git merge main` (main has only docs), then in the main folder `git merge --ff-only release/0.6.0`
   (or a normal merge if main moved), push.
2. Take the live lock in COORDINATION.md.
3. From `..\Orbit-r6` (it has a real `frontend\node_modules`): `& .\infra\host\Update-OrbitVM.ps1 -Ref <commit>`. Don't wrap it
   in `2>&1`. The bootstrap pins MeshCentral to 1.2.6 in the VM's .env when it says `:latest` (logs one line).
4. Live checks: `curl.exe -sk https://192.168.5.67:8443/api/health` shows 0.6.0 (also on 192.168.72.67);
   `infra\host\Test-OrbitMeshLink.ps1` and `Test-OrbitMeshTls.ps1` OK; outside entrance:
   `curl.exe -sk -o NUL -w "%{http_code}" --resolve orbit:8444:192.168.5.67 https://orbit:8444/` = 403 and `/api/health` = 200;
   pages 200 (/, /devices, /pending, /alerts, /firewalls, /reports/copy-paste); from the backend container
   `/scripts/custom.js` contains `orbit-session-picker` and `/orbit-version` says `MeshCentral v1.2.6`.
5. Release the lock, add a Log line, update PROGRESS "Live now", commit, push, rebuild the board.
- The outside door stays **off** (no `door-on`) until the firewall team forwards one port (`docs/setup/outside-door-safety.md`).
- Read-only live DB checks over SSH worked with the pattern in `infra\host\Test-OrbitMeshLink.ps1` (VM guest password
  from `E:\Orbit-VM\secrets\orbit-test-guest-password.dpapi`); a second, broader read was once refused by the permission check.

- **Request 96 relief (14 Oct ~15:25):** the users/sessions item timeout 60 s is on main (`a018788`) and release/0.6.0 (`290da6b`);
  the user re-imports the template from the main folder by hand (`Import-OrbitZabbixTemplates.ps1`; the permission check refused it for me).
  Agent `Timeout=30` is on feature/next only (the signed 0.6.0 helper has 10; item timeouts from the server win on Zabbix 7.0).

## Step 2: PC Helper 0.6.0 (signed 14 Oct 14:29)
`C:\Users\SUJEET\Orbit-releases\Orbit-Release-0.6.0.zip` (built from a clean `git archive 286b6e4` in
`C:\Users\SUJEET\Orbit-build-060`; Setup: `C:\Users\SUJEET\Downloads\Orbit-Setup-0.6.0.exe`).
1. The **user** uploads it: Admin → Agent updates → Releases → Upload release ("Confirm it's you"). Not "Use for new installs" yet.
2. Roll out: lab PCs first (`docs/project/HANDOFF-OPS.md`; LAB-05 `before-policy`, LAB-02; start one VM at a time, keep
   ≥ 3 GB free RAM), then this PC, then WIN-4MAVCETH9KR (its users list is empty since the users check timed out on
   14 Oct ~08:49; 0.6.0 fixes it), then the rest, the user OKs each stage.
3. Then `infra\host\Import-OrbitZabbixTemplates.ps1` (new items orbit.power, orbit.antivirus, longer users timeouts),
   then "Use for new installs" + `New-OrbitSetupExe.ps1 -UploadOnly` and `Publish-OrbitSetupSite.ps1` with Setup 0.6.0.
- Watch on the first PCs: the OrbitMonitor service rename (never run on a real PC yet; it rolls back by itself), the
  MeshCentral agent re-download after the agentFileInfo change (after market close), the users check on WIN-4MAVCETH9KR.
- **Signing passphrase:** still the weak test one from 28 Sep (BEFORE-ROLLOUT row 41). The user changes it with
  `infra\tools\Set-OrbitSigningPassphrase.ps1` (same key; no PC reinstall). Never put it in files or chats.

## Step 2b: stale marks in REQUESTS.md: DONE 14 Oct (38 rows on release/0.6.0); after the deploy only mark the 0.6.0 items
Many rows still say 🟢 "in the ship" or "release 0.4.0" although they are live (0.3.0 on 6 Oct, 0.4.0 on 13 Oct): mark them ✅ (e.g. #6, #14–#21, #24 code part, #33, #39, #40, #42, #44 tools, #46, MCX, data clean-up, #45a/b/g/j, #57, #69, #72 Orbit side, #73, #75, #76, #77). After the 0.6.0 deploy also mark T1a, T2–T6, T7 server, T9, T10/T11 server parts ✅. Rows whose PC part waits for PC Helper 0.6.0 say so. The progress board reads these marks.

## Step 3: the queue (one helper at a time, REQUESTS.md "Queue")
- **P2.13 request 98** ("Confirm it's you" lasts 5/15/30/60 min, default 30): BUILT and committed 14 Oct (`55d6ce9` on
  `feature/next` in `..\Orbit-next`, from release/0.6.0; pytest 49, vitest 11, tsc, eslint clean). Ships in 0.6.1 with the next items.
- **P2.14 request 99** file access with permission, switchable (Settings → Remote: nobody / only staff / everyone;
  ask or notice; auto-deny after 60 s; servers notice only; a notice on file copy; audited; MeshCentral's own consent prompt).
- **P2.15 requests 101 + 102** room IP ranges on/off switch; "keep in this room" PCs outside the range.
- **P2.16 request 100** install / update PC Helper on many PCs (all / picked / older than X).
- **P2.17 UI tidy-up**, remaining pages, batches of 3 (done on `feature/ui-tidy` in `..\Orbit-ui`: Overview, Devices, device
  page, Pending, Alerts; proof screenshots in `frontend\test-results\ui-tidy\`; the user hasn't reviewed them yet).
- Then: firewall panel (waits for the firewall team), recovery script (when the user says), test-data cleanup, Phase 5.

## Waiting on the user
- Upload the 0.6.0 release after the deploy; change the signing passphrase.
- Backups: `infra\host\Push-OrbitBackupToGitHub.ps1 -PullFirst` was running on 14 Oct ~14:55 (the passphrase is saved;
  repo `white-venom/orbit-backups` private, README added); then `-RegisterTask` (Windows password). Check with
  `gh release list -R white-venom/orbit-backups`.
- Real-PC check: 2–3 office PCs and a time outside market hours. The trader PC DESKTOP-1SN61KF needs one admin install.
- The `orbit-check` view-only staff account + `E:\Orbit-VM\secrets\orbit-check.dpapi` for Playwright checks on live.
- The firewall team: FG-60F access (request 72) and the one port-forward for the outside door.

## Gotchas
- Run backend shards with `shard.ps1` directly (a scratch copy of the outgoing lead's script; the Start-Job wrapper
  hangs from a background shell). Playwright needs a real `frontend\node_modules` (vite refuses a junction).
- **Removing a worktree:** first delete its junctions (`backend\.venv` → main's venv, `frontend\node_modules`) with
  `[IO.Directory]::Delete($path, $false)` (removes only the link), then `git worktree remove --force`.
  `..\Orbit-next\frontend\node_modules` is a junction to `..\Orbit-r6\frontend\node_modules`: copy it before removing Orbit-r6.
- PowerShell 5.1: pass commit messages with `-F <file>` when they contain quotes.
- The demo provider no longer swaps its clock (a race made the RDP session check fail under load).
