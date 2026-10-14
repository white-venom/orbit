# Handoff: the 0.6.1 dashboard update (paused 14 Oct 2026, ~15:55)

Paused by the user to save tokens while another session deploys 0.6.0 and rolls out PC Helper 0.6.0.
Everything below is on branch `feature/next` in `C:\Users\SUJEET\Downloads\Orbit-next` (made from `release/0.6.0`).
The request list with every ask is `..\Orbit-r6\docs\project\REQUESTS.md` (release/0.6.0, rows 96–107).

**0.6.1 = dashboard and server only, no PC Helper change.** It goes live with one dashboard update (1–2 min), no PC updates.

## The user's rules for this work
- One helper at a time; pick the model per task (Sonnet for these UI/backend fixes); small briefs, ~40–45 tool calls;
  helpers run only targeted tests; the lead runs the full suites once before the deploy.
- Code map first (`graphify query`), reply in simple English, queue new asks in REQUESTS.md ("queued as #N").
- Don't touch live while another session holds the live lock (COORDINATION.md).

## Done and committed on feature/next
| Commit | What | Tests |
|---|---|---|
| `55d6ce9` | **#98** "Confirm it's you" lasts 5/15/30/60 min (super admin, Settings → Sign-in, default 30) | pytest 49, vitest 11, tsc, eslint |
| `17b1536` | **#103 part 1** user name under the PC name: Devices, Pending, Locations, shared PC picker; search by user name (`backend/app/pc_user.py`, `frontend/src/components/pc-name.tsx`) | pytest 80, vitest 18, tsc |
| `bec327d` | Users check on big RDP servers: template users/sessions 60 s, idle 30 s; agent `Timeout=30` (agent part ships with the next PC Helper, not 0.6.1) | — |
| `727047e` | **#103 part 2** user names on Windows updates, Compliance, Security, Agent updates, Auto updates, Power schedules, Restrictions (+ requests), Clipboard, Logins, Work hours, job targets | pytest 104, vitest 620/621 (see note), tsc |
| (this commit) | **#104 PARTIAL, not checked** (see below) + this file | not run |

Note: in Orbit-next 3 vitest files that load pdfmake/pdfjs fail with "Denied ID …Orbit-r6/frontend/node_modules…" because
`frontend\node_modules` is a junction to Orbit-r6. Environment only. Run them from a folder with a real node_modules.

## In progress: #104 RDP page fixes (helper stopped mid-way; its edits are committed as WIP)
Touched: `backend/app/live.py`, `backend/app/rdp_clients.py`, `backend/tests/test_rdp_clients.py`,
`frontend/src/pages/device-detail.tsx`, `frontend/src/pages/device-pending.tsx`, new `device-pending.test.tsx`.
Review the diff of the WIP commit, finish, run targeted tests:
- (a) `live.py session_hosts`: a non-host-type PC keeps a session only if it has a client name now, or it is known AND
  disconnected. Active/idle with no client name = someone at the console. Fixes PRIYANSHU-IT staying under RDP hosts.
- (b) `device-detail.tsx SessionsTable`: a row click opens the client PC (`client_device_id`) when known, else the server.
- (c) The user clicked the blue client-PC name on the live sessions list (host WIN-4MAVCETH9KR) and got the server page.
  Guard: a session's `client_device_id` must never be its `server_id`; an RDP-only record must never merge (by IP,
  `rdp_clients.py merge_into_agents/_ip_target`) into the server its sessions are on. Add a test, find the real cause.
- (d) `device-pending.tsx PendingNotice`: for RDP-only PCs (e.g. DESKTOP-9IUK8HF) say "Seen only through Remote Desktop
  … no details … Install PC Helper … approving only places it in a room", with `InstallAgentButton`; old text otherwise.
- The user decided: the Users tab and the RDP sessions list stay separate (no fallback from sessions to users).

## Next, in this order (the user's order, 14 Oct)
1. **#106** RDP host cards (`frontend/src/pages/rdp.tsx`): wider cards; alias (e.g. SERVER) bold + full hostname;
   Branch → Room and IP; load border green/amber/red; numbers on the CPU/RAM bars; sessions on one line; top user in
   full; sort by sessions; group by branch when "all branches".
2. **#105** pagination + a Cards / Table switch on every list: one shared list toolbar (page size, pages, view switch
   remembered per page); server-side paging where the API pages (Devices), client-side elsewhere. Builds on
   `components/ui/data-table.tsx` (it already has a pager).
3. **#107** Agent updates: "Outdated first" sort, version sort, "only outdated" filter; on device pages "Needs PC Helper
   X.Y or newer — this PC runs 0.2.x" + Update button instead of "Not reported yet"; Devices list status cells name their
   subject ("Antivirus outdated", "Activation: can't check").
4. **#103 part 3** remaining tables: RDP client cells (`rdp.tsx`), `internet-usage.tsx`, `components/data-usage.tsx`,
   `components/disk-health-card.tsx`, `placement.tsx`, `install-codes.tsx`, `device-retired.tsx`, `line-dialog.tsx`,
   `locations-dialogs.tsx`, Alerts (needs a user field on the alert out-schema), Overview lists, export specs.
5. Then the rest of the queue in REQUESTS.md: #99 file access permission, #101 + #102 room IP ranges, #100 bulk
   install/update, UI tidy (`feature/ui-tidy` in `..\Orbit-ui`).

## Ship 0.6.1
After 0.6.0 is live and merged to main: merge `main` into `feature/next`, bump `backend/app/__init__.py` to 0.6.1,
run the full suites (backend SQLite + PG via `shard.ps1`, vitest from a real node_modules, Playwright, tsc/eslint/build),
take the live lock, `Update-OrbitVM.ps1 -Ref <commit>`, live checks as in RESUME.md Step 1, mark the rows ✅ in REQUESTS.md.

## Also open from this session
- Request 96: users are back on SERVER since ~15:35 (template 60 s, imported by the user). Hardware, "Last used",
  clipboard and USB on SERVER come with PC Helper 0.6.0 (its helper is old: "Unknown metric" for clipboard/usb/policy).
- Read-only check of a host's Zabbix items: `infra\host\Get-OrbitZabbixItems.ps1 -HostName <host> -OnlyProblems`.
- The progress board reads the request list with the most lines (`Documents\Orbit-Progress\build.ps1`); rerun it after
  each REQUESTS.md change.
- Uncommitted leftovers in the main folder: `devices.py`, `orbit_live.py` (both empty, safe to delete).
