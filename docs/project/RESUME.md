# Resume here (handoff, 19 Oct 2026, ~19:45; both sessions closed after this)

> **22 Oct ~19:00, handoff for the morning (the user shuts this PC down tonight; Orbit's VM starts by itself at boot):**
> - Live: **0.6.15** (`f7d9489`). PC Helper **0.7.2** signed and rolling out (stage all).
> - **0.6.16 is live** (`95dc019`, ~19:20, merged to main `0b2828e`; last-good = `95dc019`): all suites green (the 6 browser failures fixed / flaky and rerun 31/31).
> - **PC Helper 0.7.3** (`feature/doctor`, worktree `..\Orbit-f`): all agent tests green; lab check on LAB-05 done (monitor re-enabled, tasks re-created, hosts line restored; the file check needs the 0.7.3 cache); **merge feature/doctor into main, then the user signs it** with the new Upload release dialog (the signer starts at the user's logon).
> - **0.7.3 is on main** (`bf690f1`, all 20 agent test files green): the user signs it with Upload release → "Build and sign". After it rolls out: import the Zabbix templates (the new "Orbit Doctor" template carries `orbit.doctor`: `infra\host\Import-OrbitZabbixTemplates.ps1`), and the admin runs `infra\host\hostguard\Install-OrbitHostGuard.ps1 -DesktopUser sujeet` once (request 137).
> - Then: every PC's version check, and tell the user "yayyy done" (their wording) when 0.6.15, 0.7.2, 0.6.16 and 0.7.3 are all done.
>
> **22 Oct: every open item is now on `OPEN-ITEMS.md`** (the only to-do list; request 135). The lists below are the 19 Oct state; where they differ, OPEN-ITEMS.md wins.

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
**Server 0.6.30** (`d0b5880`, 29 Oct; main has it plus docs). **PC Helper 0.7.9** signed 29 Oct from the dashboard (Upload release → Build and sign; the Orbit Signer runs at the operator's logon), on 13 of 14 PCs that are on. **Recovery:** `Desktop\Orbit-Recover.cmd` (`infra\host\Orbit-Recover.ps1`); `infra\host\last-good.txt` = `d0b5880`. **Every open item: `OPEN-ITEMS.md`** (the only to-do list; `infra\tools\Test-OrbitOpenItems.ps1` checks it).

## How to deploy (the lead)
1. A worktree under `Downloads\ORBIT_MAIN\work\` (`git worktree add ... -b release/<v> origin/main`; link
   `frontend\node_modules` and `backend\.venv` to the main folder's with junctions and set `$env:ORBIT_FS_LOOSE=1`
   for vitest / Playwright), merge the branches, raise `backend/app/__init__.py`, push. Afterwards remove the
   junctions (`cmd /c rmdir`) before `git worktree remove`.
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
- Nothing building. Restrictions rebuild (O120) paused until the user says start; then Phase 5, Linux parity, the
  final campaign (#166). `feature/149-ci` (GitHub checks) still to merge (O95).

## Waiting on the user
*(Updated 29 Oct. The full list is `OPEN-ITEMS.md`; these are the user's main steps, with their O-numbers.)*
- **Add the 5 trading lines** on the Lines page (O53; live has none): 192.168.22.1 and 192.168.71.1 with Check
  "From the Orbit server" (both answer); 28.1, 75.1, 10.1 need a PC on those networks or their cables.
- **Move the code into ORBIT_MAIN** (O130): close VS Code and Claude, double-click `ORBIT_MAIN\Move-Orbit-code-here.cmd`.
- **Real-PC checks of the blocks** the lab VM can't prove (O82): screen lock, RDP settings on an RDP server, office
  Wi-Fi only, a real CD/DVD, the upload dialog.
- Automatic updates pilot list for the next release (O12): 2 online office PCs that are not trading PCs.
- IT: the memory of the big background program (likely the NSE feed) on this PC (O146; the user told IT 29 Oct).
- Own live settings (optional): Zabbix `psk-only` (once every PC shows PSK), 2-step login for the dashboard's super
  admins, delete the stale MeshCentral entries (old WIN-OBU4J742GQC node, the second ORBIT-LAB-02).

## Waiting on the firewall team
- Question 1 of `PHASE4-PLAN.md` §8 (how many FortiGate / Sophos, Sophos model, HA, who holds the login, which box is
  192.168.5.1) and who manages the firewall (O49).
- FG-60F access (request 72) and a read-only API login on 192.168.5.1, used from 192.168.5.67 inside only: the "IPs
  and ports" panel shows data only then, and firewall control (#54) can be tested only then (O49).
- **The remaining office networks by cable into the Orbit PC** (O71): 28.x, 75.x, 10.x (22.x, 71.x, 25.x are in,
  Host Guard installed 23 Oct, all 5 host IPs checked 29 Oct). Branches set aside, not dropped (O51).

## Gotchas
- Playwright needs a real `frontend\node_modules` (vite refuses a junction: font 403s); build in `..\Orbit-062`.
- **Removing a worktree:** first delete its junctions (`backend\.venv`, `frontend\node_modules`) with
  `[IO.Directory]::Delete($path, $false)` (removes only the link), then `git worktree remove --force`.
- PowerShell 5.1: pass commit messages with `-F <file>` when they contain quotes; `Set-Content` defaults to ANSI.
- Don't run `prettier` on the frontend: the repo doesn't use it (it rewrites whole files).
- The demo provider's MeshCentral nodes follow `providers/demo._is_online` (else every offline demo PC shows online).
- A `.env` change recreates the Zabbix containers at deploy (~1 min monitoring gap).

## Builder state (orbit-65, 19 Oct 2026 evening; the session was closed by the user)
orbit-65 was the build session (one branch per item from `origin/main`; the lead tested and deployed). It owns nothing now.

**Branches**
- The UI tidy-up branches (`lane/ui-tidy-base`, `-3` … `-12`) and the older lanes `lane/c`, `lane/d`, `lane/e` are merged (rebased by the lead) and **deleted** (19 Oct, content checked against main). Every other lane of orbit-65's is an ancestor of main.
- Left for the lead / the user (not orbit-65's): `release/0.6.12`, `release/0.6.13` (the lead's release branches), `feature/alerts-placement`, `wip/phase2`, and `wip/phase3-linux` (6 Oct backup of the old main folder, 4 commits): keep until the user says they can go.

**Worktrees** (all merged; remove when nobody works in them)
- `..\Orbit-c`, `..\Orbit-d`, `..\Orbit-f` (detached at main) and `..\Orbit-e` (`release/agent-0.7.0`, merged): lane worktrees (junctions `backend\.venv` → main's venv, `frontend\node_modules` → `..\Orbit-r6\frontend\node_modules`).
- `..\Orbit-next`, `..\Orbit-ui`: old (14 Oct), merged.
- `..\Orbit-r6` (detached): its `frontend\node_modules` is the real folder the junctions above point to. Remove the other worktrees first (delete the junctions with `[IO.Directory]::Delete($p, $false)`), then this one.
- `..\Orbit-062`: the lead's release worktree (real `node_modules`); keep.

**Open, not built** (the user's / IT's steps are in "Waiting on the user")
- Phase 3 pilot (room UG-103 SISL, profile "Pilot blocks" id 7): re-check the 4 PCs once they are on and DESKTOP-I0ICHHL has restarted; downloads there wait for 360 Total Security to go (or trust Orbit). Then widen to more rooms.
- Lab check of PC Helper 0.7.x after hours: unique Zabbix names (#122: no "Two agents" alert, `zbx_unique` moves) and self-heal (#123) on the lab VMs; LAB-05 runs best with `--memory 1536 --cpuexecutioncap 50` and a free-RAM watchdog (this host has RDP users).
- Linux lab PC (ORBIT-LAB-LNX): MeshCentral agent + remote test.
- Idea, not built: when one browser's policy key is refused, still apply the other browsers (needs the before / restore logic changed; 0.7.1 only names the refused key).
- Live data left on purpose: lab network 10.0.2.0/24 purpose "office" (lab VMs only); restriction profile "LAB-05 enforce test" (id 6) on device 545; script "Check browser policy keys (read-only)" in the Scripts library (job 37).

**Gotchas for the next builder**
- Playwright in a junction worktree: the page's console check fails only on font 403s. For a run, add `fs: { allow: ['..', 'C:/Users/SUJEET/Downloads/Orbit-r6/frontend/node_modules'] },` under `server:` in `frontend/vite.config.ts`, then `git checkout -- vite.config.ts` (never commit it). Use spare ports `ORBIT_E2E_API_PORT` / `ORBIT_E2E_WEB_PORT` (8061–8064 / 5191–5194).
- **Always pass `--output test-results/_pw`** to Playwright: without it Playwright wipes `test-results`, including the UI tidy proofs (`test-results/ui-tidy`).
- UI tidy proof: `UI_TIDY_PHASE=before|after`, `UI_TIDY_ONLY=<names>` for `e2e/ui-tidy-proof.spec.ts`, then `node e2e/ui-tidy-diff.mjs` (a "lost" line is either fixed or demo data that changes between runs).
- Live checks with the user's login: a headed Chromium (Playwright) opens the login page and the user signs in; "Confirm it's you" is an on-page form that posts the password straight to `/api/auth/step-up` (the script never reads it). Run such scripts from `..\Orbit-r6\frontend` (it resolves `@playwright/test`).
- `C:\Orbit-Lab\Invoke-OrbitLab.ps1`: call it in-process (`& $lab -Vm … -Command …`), not through `powershell -File` (argument splitting); copy a script in with `-CopyFrom/-CopyTo` for anything with quotes.
- Agent tests: run every `agent\tests\Test-*.ps1` before a PC Helper release (19 files, ~6 min). PC Helper releases: the server parts live first; the user signs (`New-OrbitRelease.ps1`); then Upload release → Use for new installs → `New-OrbitSetupExe.ps1 -UploadOnly` → `Publish-OrbitSetupSite.ps1`.
