# Handoff: one task per session (15 Oct 2026)

The user runs several Claude Code sessions at once to save tokens: **each session takes ONE lane below, builds it,
tests it and hands it back**. The **lead session** (the one that wrote this file) merges, runs the full suites once,
deploys and keeps the request list current. Workers never deploy.

## Start of every worker session (read only this)
1. `graphify-out/STATUS.md` (live version, lock, queue), then the rules at the top of `docs/project/COORDINATION.md`
   (sections 1–3 only). Don't read the big docs whole; open only the section you need.
2. Your lane below: its request rows in `docs/project/REQUESTS.md` (search `| <number> |`) have the full user wording.
3. Code map first: `& "$env:APPDATA\Python\Python312\Scripts\graphify.exe" query "<question>"` before reading code.
   The file hints below are starting points, not the truth: confirm with the map.

## Rules for workers
- **Own worktree and branch:** `git worktree add ..\Orbit-<lane> -b lane/<lane> main`. Junction the heavy folders
  instead of installing: `backend\.venv` → main's venv, `frontend\node_modules` → `..\Orbit-r6\frontend\node_modules`
  (it has pdfjs; vitest files that load pdfmake/pdfjs may still fail through a junction, which is environment only).
- **Claim your files** in COORDINATION.md "File claims" before editing; remove the row when you hand back.
- **No live steps:** no deploy, no live lock, no live data edits. The lead does those.
- **Tests:** only the targeted ones (pytest for your files, vitest for your pages, `npx tsc -b`, eslint on changed
  files). The lead runs the full suites once per release.
- **Encoding:** edit source only with the Edit/Write tools, never PowerShell `Set-Content`/`Out-File`/`>`; before
  committing run `git grep -l -e "Â" -e "â€"` (must print nothing).
- **Helpers:** at most one at a time, Sonnet by default, Opus only for security-sensitive or cross-cutting design;
  briefs name only the files needed, ~40 tool calls.
- **Commits:** plain English, never mention Claude, identity white-venom (already in the repo config). Push your
  branch. Don't touch `docs/project/REQUESTS.md` rows other than your own; don't edit PROGRESS / PHASES (the lead does).
- **Hand back:** message the lead (SendMessage) or add a COORDINATION Log line: branch, last commit, what works, test
  counts, anything the user must do (e.g. sign a PC Helper release). Then stop.
- Reply to the user in simple English, short lists. Everything in the repo is English only.

## Lanes (run at most 4–5 at once; lanes are split so their files don't overlap)

### Lane A: self-healing + two buttons (#123 + #116), PC Helper + server
- **Server:** the update check answer (`backend/app/routers/agent_updates.py` `update_check`, the `zabbix_stale` /
  `mesh_repair` pattern) gets flags `restart_services` and `check_now`. It sets them when an admin presses a button,
  or when the PC is online but MeshCentral has been down for 15+ min, or its WMI-based items time out.
- **PC side:** the updater and Orbit Live act on the flags: stop `WmiPrvSE`, restart "Orbit Remote" (service key
  `Mesh Agent`) and OrbitMonitor, at most once an hour, logged. Every WMI/CIM call in the updater, Orbit Live and
  `agent/collectors/sessions.ps1` gets `-OperationTimeoutSec 15` and a fallback.
- **Instant push:** "Update PC Helper now" and "Restart Orbit services" buttons on the device page (replace #107's
  Update button in `components/helper-too-old.tsx`). They push "check now" through MeshCentral (`mesh.run_command`
  as SYSTEM: start the `\Orbit\Orbit Agent Update` task), so online PCs act within seconds; the update-check flag is
  the fallback. Also push "check now" to the online target PCs when a rollout starts. Audited, step-up as today.
- **Ships as:** a server release plus a **new PC Helper release (needs the user's signing passphrase)**. Opus for the
  first design pass of the PC-side restart logic (it touches services on trading PCs), Sonnet for the rest.

### Lane B: staged rollouts, then bulk install / update (#118 → #100)
- #118: the rollout dialog (`frontend/src/pages/agent-updates.tsx` `RolloutDialog`, backend rollouts in
  `backend/app/agent_updates.py`) suggests stages: 2 test PCs → one room → all, and waits for an admin OK between
  stages. Reuse the automatic-update stages (T1b, `agent_auto_runs`).
- #100: one "Install / update PC Helper" screen: all PCs, picked PCs or IPs, or "older than X". PCs with Orbit get a
  one-PC rollout; PCs without it go through Install by IP (`backend/app/routers/agent_push.py`).
- Coordinate with Lane A only on `agent-updates.tsx` (A adds the push call after a rollout starts; B owns the dialog).

### Lane C: "Orbit health" alerts (#117)
- Alerts tab + an Overview card: PC Helper updater silent > 1 h (`agent_update_status.last_check_at`), online but
  remote control down, update failed / rolled back (`agent_update_status.status`), and "Online, monitoring agent
  missing" when MeshCentral is connected but Zabbix is silent (DESKTOP-1K5D4EI showed Offline while it was on).
- Find the alert engine and Overview with the code map (Alerts tab = release 0.4.0). Server + dashboard only.

### Lane D: file access with permission (#99)
- Settings → Remote: file access allowed for nobody / only staff / everyone; ask or just notice; auto-deny after 60 s;
  servers notice only; a notice on file copy; audited; MeshCentral's own consent prompt. Start from the Files feature
  (`backend/app/routers/remote.py` files open, `frontend/src/pages/device-files.tsx`). Opus for the permission model
  (security-sensitive), Sonnet for the UI.

### Lane E: records and identity (#120 → #119 → #122)
- #120: Undo retire for 1 minute + a reason box on Retire (device retire endpoint in `backend/app/routers/devices.py`,
  the Retire dialog in `frontend/src/pages/device-detail.tsx`); the reason goes to the audit log and device history.
- #119: a Duplicates page: likely duplicates by name, MAC, IP, MeshCentral node; Merge keeps the PC Helper record and
  its history (reuse `backend/app/rdp_clients.py merge_into_agents`).
- #122: two PCs with the same Windows name: the installer sets a unique Zabbix host name (Windows name + a short piece
  of the hardware ID; `agent/zabbix/zabbix_agent2.conf.template` has `HostnameItem=system.hostname`), the dashboard
  still shows the plain name; the identity alert (`backend/app/device_identity.py`) gets "These are 2 different PCs".
  The installer part needs a PC Helper release (user signs).

## For the lead
- Order of merging: C and D (server/UI only) can ship as soon as they hand back; A, B, E together with the next PC
  Helper release. Merge each lane into `main` after a look at its diff, run the full suites once (backend SQLite + PG
  in 8 real shards with `Run-Shards.ps1`, which the lead keeps in its scratchpad, then vitest, Playwright, tsc), take
  the lock, deploy, check live, mark the rows in REQUESTS.md, rebuild the board.
- Live tools the lead has: `C:\Users\SUJEET\Documents\Orbit-Ops\Run-VmScript.ps1 -Script <bash file>` runs a script
  inside the VM (needs Claude Code in manual mode; auto mode refuses live writes).
