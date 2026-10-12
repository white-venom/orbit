# Resume here (handoff, 12 Oct 2026)

A new session starts with this file instead of the long chat history. Read it, then the rules at the top of
`COORDINATION.md` (sections 1–3) and the Queue in `REQUESTS.md`. **Use the code map before reading code:**
`& "$env:APPDATA\Python\Python312\Scripts\graphify.exe" query "<question>"` (see CLAUDE.md).

## Where things stand
- **Live:** version 0.3.0 (commit `eb6b833`, was `f53df4e` before the 7 Oct relabel), healthy. The "Orbit is being
  updated" page shows during every deploy.
- **All work was paused by the user on 7 Oct**; on 12 Oct they asked to resume it in a new session.
- **Firewall FG-60F** is added but can't connect: 192.168.5.67 can't reach 192.168.22.200 (no ping, no TCP 443).
  It waits for the firewall team (request 72). Nothing to build.
- **orbit-29** (was orbit-45) may be running. It's fixing request 73 on `fix/network-public-ip` and owns
  `feature/batch2-live`. Message it, don't edit its branches.

## Paused work, in merge order
| # | Work | Where | State |
|---|---|---|---|
| 1 | Alerts tab, PC placement, USB events, hardware change alert → server 0.3.1 | worktree `..\Orbit-merge`, branch `release/0.3.1` (`c99babe` = orbit-45's `d8930bf` + version bump) | code done; final verification interrupted |
| 2 | Devices: PC categories (dashboard part, Trading PC kept consistent) + RDP-only ↔ agent merge by IP (request 69, the "manik" duplicate) | `..\Orbit-w1`, `feature/devices-batch` | 14 uncommitted files, mid-edit |
| 3 | Restrictions: website block/allow lists (`PHASE3-PLAN.md` §9a), USB-request badge + pruning, C6 syslog/trap limits | `..\Orbit-w3`, `feature/restrictions-batch` | 17 uncommitted files; website lists mid-way |
| 4 | Live PC data: instant updates, helper self-update, copy-paste report (network devices page done) | orbit-29, `feature/batch2-live` (WIP `758593e`) | mid-way |

**Migrations:** 0021 is the head of #1. Then 0022 (#2), 0023–0025 (#4), 0026 (#3). Each branch points its first
migration at 0021; re-chain `down_revision` at merge.

## How to finish #1 (then the others the same way)
1. Rebase `release/0.3.1` onto `origin/main` (only docs commits are new on main).
2. Verify:
   - backend pytest on PostgreSQL: portable server `C:\Users\SUJEET\tools\pgsql16`, data `..\pgdata-orbit-test`, start/stop with `pg_ctl`, password file `orbit-password.txt` there, `ORBIT_TEST_DATABASE_URL=postgresql+psycopg://orbit:<pw>@127.0.0.1:55432/orbit_test`
   - frontend vitest + `tsc -b --noEmit`
   - the full Playwright suite with a **real copy** of `frontend\node_modules` (vite refuses files through a junction; ports 8050/5180)
3. Fast-forward main and push.
4. Take the live lock in COORDINATION.
5. Deploy from the worktree with `infra\host\Update-OrbitVM.ps1 -Ref <commit>`. The UI build needs a `frontend\node_modules` junction; remove it with `cmd /c rmdir` afterwards.
6. Check: health shows 0.3.1, `Test-OrbitMeshLink.ps1` and `Test-OrbitMeshTls.ps1` OK, and the outside entrance gives 403 for `/` with `curl --resolve orbit:8444:192.168.5.67`.
7. Release the lock and log it.

Re-import the Zabbix templates only with the agent release (batch 2).

## Rules for workers
- Briefs name only the needed files and tell the worker to use the code map.
- Best model per task (top model for security or cross-cutting work).
- Workers don't bump versions; the lead sets server 0.3.x and agent 0.3.2 at merge.
- Workers don't edit `docs/project/*`; the lead updates docs once per batch.
- `(Get-Process -Id $PID).PriorityClass = 'BelowNormal'` before tests, one suite at a time (this PC serves RDP users).
- Playwright ports per worker: 8061/5191, 8062/5192, 8063/5193.
- Commits as `white-venom <kansalsujeetdps@gmail.com>`. Update `Desktop\Orbit-Progress.html`: edit `Documents\Orbit-Progress\data.js`, run `build.ps1`.

**Ops** (lab, live checks, lab tests, lab cleanup, key-rotation prep): resume from `docs/project/HANDOFF-OPS.md`.

## Old build session (orbit-4b → orbit-f7), closed 12 Oct
- **Nothing of its own is open.** Everything it built 4–5 Oct shipped in 0.3.0 (`43b88c1`, merged and deployed by
  orbit-d6 on 6 Oct): Phase 3 engine + Restrictions page, signed policies, USB requests, Linux agent + Linux setup
  script, QA-0.2.6 fixes, session-helper relaunch, file explorer, Install by IP, copied-PC fix (L10), L11, purge,
  retention, Remember me + eye fields, TOTP encryption, multi-monitor, chart ticks, Pending date/search/approve,
  screenshot reasons, public page design. Its claim rows are removed from the board.
- **Its one unfinished piece:** PC categories (dashboard part) → batch 1 #2 above (`..\Orbit-w1`).
- **Don't resume its old helper agents** (ids from 5 Oct): their work either shipped or moved into the batch-1
  worktrees; resuming them would edit the main folder.
- **Sessions on 12 Oct:** orbit-53 (was orbit-d6) handed over and owns nothing; orbit-1c = ops (live checks, lab,
  lab cleanup, key-rotation prep); orbit-29 = `fix/network-public-ip` + `feature/batch2-live`. Batch-1 #1–#3 are
  unowned: the next build session claims them on the board first, starting with #1 (verify + deploy 0.3.1).

## Next (batch 2, after batch 1)
- The agent 0.3.2 release goes to lab PCs, then this PC, then the rest; the user OKs each stage.
- Also part of the release: the policy-key volume in the nightly backup, the templates, the public page.
- Then the lab tests (Phase 3, USB checklist, Linux) and slimming CLAUDE.md / COORDINATION.
