# Orbit — the user's requests and their status

*A running list of everything the user asked to build or change since the Phase 3 start (4 Oct 2026), so nothing is lost between sessions. Updated 6 Oct 2026 (the ship). The original 28 requirements are tracked in `PROGRESS.md`; their open parts are repeated at the end.*

Status key: ✅ done and live · 🟢 done in code (tested; in the ship branch `ship/2026-10-06`, live with its deploy) · 🔨 being built now · ⏳ waiting on the user or the office · ⚪ not started

## Queue (work in this order; a new ask goes to the end unless the user says "now")
| # | Work | Who | State |
|---|---|---|---|
| 1 | Ship everything that was finished (build batch + outside-networks + scrollbars + updating page + /get page + lab tool) | orbit-d6 | ✅ live as 0.3.0 (6 Oct ~17:15; commit `eb6b833` after the relabel). Relabel done 7 Oct |
| 2 | Batch 1 · Alerts tab, PC placement (wrong room / wrong job), USB events, hardware change alert → server 0.3.1 | orbit-d6 merges + deploys | ⏸ paused: code ready on `release/0.3.1` (`c99babe`, worktree `..\Orbit-merge`), final tests interrupted; resume reruns them (scratchpad `verify-031.ps1`), then live |
| 3 | Batch 1 · Devices: PC categories (Trading PC kept consistent) + RDP-only ↔ agent merge by IP (request 69, the manik duplicate) | helper; `feature/devices-batch`, `..\Orbit-w1` | ⏸ paused mid-way (14 uncommitted files) |
| 4 | Batch 1 · Restrictions: website block/allow lists, USB-request badge + pruning, syslog/trap intake limits (C6) | helper; `feature/restrictions-batch`, `..\Orbit-w3` | ⏸ paused mid-way (17 uncommitted files) |
| 5 | Batch 1 · Live PC data: instant updates, helper self-update, copy-paste report, router/switch details | orbit-45; `feature/batch2-live` | ⏸ paused (WIP `758593e`: network devices page done; the rest mid-way) |
| 6 | Batch 2 · Agent 0.3.2 for PCs (Phase 3 engine, Linux agent, USB, website lists, Setup no-code): lab PCs → this PC → the rest; Zabbix templates; the policy-key volume in the nightly backup; public page | after batch 1; the user OKs each stage | ⚪ |
| 7 | Batch 2 · Lab tests: Phase 3 blocks, the USB checklist (`docs/usb-events.md`), the Linux PC; then the pilot and the Phase 3 demo | after 6 | ⚪ |
| 8 | Batch 2 · Token saving: slim CLAUDE.md, archive old COORDINATION log lines | helper | ⚪ |
| 9 | Next · UI tidy-up on every page (request 70): simple and light; nothing removed or renamed, only position and formatting; before/after screenshots + a per-page label/button inventory diff | after batch 1 | ⚪ plan: `PLACEMENT-PLAN.md` §9 (on `feature/batch2-live` until merged) |
| 10 | Next · Outside PCs through one safe door (request 71): a client certificate per PC issued at approval (mutual TLS), Revoke, attempt limits + auto-block, Alerts entries for refused attempts, Zabbix key-only, one port, a one-page safety sheet for the firewall team, an outside scan as proof | after batch 1; then the firewall team | ⚪ plan: `PLACEMENT-PLAN.md` §10 (on `feature/batch2-live`); part of Phase 4 "PCs on other networks" |
| 11 | Waiting · Firewalls on the dashboard + read-only firewall panel | the firewall team's details | ⚪ |
| 12 | Waiting · The user's steps: admin reinstall of this PC + the trader PC, `psk-only`, a new admin password + 2-step, the key change (incl. the VM password), the backup passphrase, the nightly backup task | user | ⚪ |
| 13 | Waiting · The user's answers: manik (retire it?), shared admin password, the 1-hour link, the port 8444 entrance, the 16 Phase 4 questions, room IP ranges + kinds, switch SNMP | user | ⚪ |
| 14 | Later · A desktop recovery script (check, start, restart services, go back one version) | when the user says | ⚪ |
| 15 | End · Clean up all test data | when testing ends | ⚪ |
| 16 | Last · Phase 5 automations, incl. requests 67–68 (file access with consent; RDP from outside = high alert) | last | ⚪ |

## Requests since 4 Oct 2026

| # | Asked | Status | Notes |
|---|---|---|---|
| 1 | Start Phase 3 (USB, downloads, copy-paste and other blocks) | 🟢 | Server side in the ship: Restrictions page + device card, compliance data, "Ask IT for USB access" (tray → Restrictions → USB requests → Approve opens USB for a set time), signed policies, the reliability fixes of review 6.1; the "silent after a drift" alert (a PC gone offline counts only after a drift). Every profile starts report-only, so the deploy blocks nothing. PC side (policy engine, agent 0.3.0): tested offline (199 checks), goes out with the next agent release (queue #2). |
| 2 | An Orbit agent for Linux PCs | 🟢 | PC side (Python, 161 unit tests incl. setup script and hardening) + dashboard side (Linux-aware buttons, rules, "Orbit Linux" template, Linux card on Agent updates, SSH logons). In the ship; never run on a real Linux PC yet: lab test on ORBIT-LAB-LNX with the agent release (queue #2). |
| 3 | Keep both sessions and many helpers working, update the coordination file and every doc | ✅ | The project docs got their batch update with the ship. |
| 4 | Give the second (ops) session work | ✅ | Phase 4 research, live QA, lab tests, Phase 5 research. |
| 5 | Keep `demo.txt` up to date | ✅ | Current for the 5 Oct demo; updated again with the next live batch. |
| 6 | Fix the bugs from the 0.2.6 live check (21 items) | 🟢 | Bug 1 (old session helpers after an update) + bugs 2–19, 21 in the ship; bug 20 is a live setting (ops / user). |
| 7 | Push the work to GitHub; is Phase 2 complete? | ✅ | Unfinished work is backed up on branch `wip/phase3-linux`. Phase 2: built and live; the demo was given on 5 Oct; left: the check on real office PCs. |
| 8 | Pause all testing for the demo, keep the list, resume after | ✅ | Paused, then resumed after the demo (5 Oct). |
| 9 | The link to install Orbit on a PC | ✅ | https://orbit-setup-taupe.vercel.app and https://192.168.5.67:8443/get |
| 10 | Run Orbit on localhost | ✅ | http://localhost:5173 on this PC (demo data, `admin` / `orbit-admin-123`), from the last tested commit. Stop it when not needed. |
| 11 | Explain the install-code picture and where codes are made | ✅ | Admin → Install codes → New code. |
| 12 | Landing page: remove "Questions", make it look like Orbit (planets, stars, stardust, high-quality SVG) | ✅ | Live since 5 Oct (`04afd97`, published by the ops session; checked at desktop and phone width, light and dark, download hash matches). |
| 13 | Remove the install code / the 1-hour link | ✅ reversed | The user then said: keep the install code as it is, just don't mention it on the landing page. Codes stay in Orbit Setup and on the server; the 1-hour link stays too (say if it should go). Later the admin asked for an ON/OFF switch instead (row 36). |
| 14 | Install the agent from the dashboard by IP, without touching the PC | 🟢 | "Install on PCs by IP…" (Install agent dialog) and "Install Orbit…" on unknown devices: a relay PC with Orbit copies and runs the installer; the PCs' admin user + password are typed each time and never stored. In the ship; lab check next. |
| 15 | PC details (name, user) empty on a PC's page | 🟢 | Explained (filled by Orbit Setup or "Edit details"); the card shows "Signed in now: …" when no user is set. In the ship. |
| 16 | Screenshot said "no signed-in session" | 🟢 | The dialog shows the PC's real reason (locked screen, disconnected session, nobody signed in), also under the pictures on RDP servers; the capture works for standard users. In the ship. |
| 17 | Pending: date and time of each request; search | 🟢 | "Requested" column (a PC back from retired shows when it came back), "First found" for unknown devices, a search box (ticked rows it hides are unticked). In the ship. |
| 18 | Pending asked again for the room typed in Orbit Setup | 🟢 | One-click "Approve" per PC to the room it asked for; an early approval keeps the Setup details (L9, live since 6 Oct). In the ship. |
| 19 | Login: "Remember me" and an eye to show the password (via ops) | 🟢 | Unticked: signed out when the browser closes; ticked: up to 7 days, or 3 days without use. Super admins can switch it off (Settings → Sign-in), which also signs out remembered sessions. In the ship. |
| 20 | An eye on every password field (via ops) | 🟢 | All 15 password / secret fields; saved secrets are never shown again ("Saved. Leave empty to keep it."). In the ship. |
| 21 | Remote → Files should look like a real file explorer | 🟢 | Orbit's own file explorer over MeshCentral (address bar, folders, icons, upload/download with progress, right-click, keyboard), every action audited; MeshCentral's page stays as a fallback link. In the ship; check on a lab PC against the real MeshCentral next. |
| 22 | Low-config PC using a Windows Server PC over RDP: how is it handled? | ✅ | Already covered (Users tab "From", RDP sessions, agentless RDP-connected PCs, per-user apps). |
| 23 | A PC behind another router didn't connect; all networks and routers in one place | ⏳ | Orbit already lists every network by itself; the PC can't reach 192.168.5.67 (ports 10051, 8443). **6 Oct:** the user's PC is 192.168.0.247 (gateway 192.168.0.1 → 192.168.2.1 → its ISP; public IP 103.163.63.199), a separate internet line: it needs one port-forward on the office firewall (115.241.72.138, if static, TCP 8443 + 10051 → 192.168.5.67), then Orbit Setup finds Orbit by itself once rows 50/51 are built. Waiting for the firewall admin. |
| 24 | Security check (the user's note: dashboard, network, connected PCs) | 🟢 | `docs/security-review.md` section 6 (C1–C21) + 6.1. In the ship: host secret folders locked (C1 code part), forged-OS guard (C10), Linux install command pinned to the Orbit CA (C11), Linux agent hardening (C12/C13/C20), 2-step code in "Confirm it's you" + password and code to turn 2-step off (C16), Remember-me idle limit (C17), signed policies (C8), the policy engine's reliability fixes (C21), 2-step secrets encrypted (S2). Left: syslog / trap intake limits (C6, queue #3). User steps ⏳: rotate keys, admin password + 2FA, psk-only, host firewall on, delete C:\Orbit-Agent (admin). |
| 31 | Remove "Office network only" from the landing page header | ✅ | Removed and published. |
| 33 | UI: an empty grey band under the app on long pages (Pending) | 🟢 | Fixed in the app frame, with a test that fails if it comes back. In the ship. |
| 34 | Second copy of the backups on GitHub (encrypted) | 🟢 tools · ⏳ steps | Scripts in the ship (`Push-OrbitBackupToGitHub.ps1`, `Get-OrbitBackupFromGitHub.ps1`, test 57/57): encrypted archives as release assets in a separate private repo, 14 daily + 12 monthly, checked after upload, restore guide. Left: ops creates the private repo and tests the round trip; the user sets the passphrase and registers the nightly task. |
| 35 | Key rotation (after the backup exposure) | ⏳ | The user: "later, I'll tell you when". |
| 36 | Install code as an on/off switch (admin's request) | 🟢 | Admin → Install codes: "Ask for an install code in Orbit Setup" (super admins, "Confirm it's you"; default on, so nothing changes until someone switches it). Off: Orbit Setup skips the code page, the PC waits on Pending for approval; the Linux setup script follows the switch too. In the ship; the new Orbit Setup EXE goes on `/get` and the public page with the next agent release (old Setups keep working: with the switch off they accept any code text). |
| 48 | Found by ops (key-rotation runbook): the separate encryption key isn't passed to the server (S1); 2-step login secrets stored in plain text (S2) | 🟢 S2 · 🔨 S1 | S2 in the ship (encrypted at rest, migration 0019). S1 is in the ops key-rotation branch. Both before 2-step login is turned on. |
| 46 | Lab bug L11: login history showed a sign-out that never happened | 🟢 | A logoff ends only the session with the same logon id (falls back to user + time when ids are missing). In the ship. |
| 47 | "Implement what you can, leave what needs me, do another task" (all sessions) | ✅ | Done by the sessions on 5 Oct; finished work ships with `ship/2026-10-06`. |
| 37 | Helper rules: pick model/effort per task, cheaper models for simple work, another model when a safety filter stops a task, a continuous auditor, put the rules in COORDINATION.md + CLAUDE.md | ✅ | Rules written; auditor running (writes `AUDIT.md`). |
| 38 | Orbit Setup install code: dashes typed by themselves, no more characters than the code | 🟢 | The code box adds the capitals and dashes by itself (K7P-4QX-M2) and takes no more than the code's 8 letters and digits. In the ship (Orbit Setup self-test); the EXE goes out with the next agent release. |
| 39 | PC category dropdown instead of the "Trading PC" pill (admin-managed list, seeded: Trading, Dealer desk, Back office, Accounts, KYC, Risk, IT, Server, Development, Management, Front desk; chosen in Orbit Setup, changeable by admins) | ⚪ set aside | The backend and Orbit Setup's dropdown are written, the dashboard part is not, so the ship left it out (its migration would change the Trading PC marks). Kept in the main folder / `wip/phase3-linux`; queue #3 for the build session. |
| 40 | Chart time labels were odd (10:16, 12:25 …) | 🟢 | Round times now (10:00, 12:00 … or midnights). In the ship. |
| 41 | Detect multiple monitors in the dashboard | 🟢 | "Monitors" column + "2 or more monitors" filter, the count on the device page, each session's screens (incl. Remote Desktop). In the ship; needs agent 0.3.0 for the per-session screens. |
| 42 | Install codes: see a code again after making it; see which PCs joined with each code | 🟢 | Codes kept encrypted from now on (migration 0018); "Show code" after "Confirm it's you" (audited); a per-code PC list. Codes made before the deploy can't be shown again. In the ship. |
| 43 | Can a device's location be found? | ✅ answered | Branch by IP range, room by Orbit Setup or switch ports; GPS only on laptops with consent (not advised). Auto-placement by IP range is in the research session's plan (`PLACEMENT-PLAN.md`). |
| 44 | Clean all test data when testing ends | 🟢 tools · ⏳ run | The lab cleanup script (`ops/lab-cleanup`, merged in the ship; preview + typed "CLEAN LAB") and "Delete for good…" for retired PCs (super admin, typed name; the audit log stays). Ops runs them when testing ends (queue row 19 on the board). |
| 45a | PC placement: room IP ranges, room kind, wrong-room and wrong-role alerts ("server-room PC used as a trading PC") with Move back / Change room / Allow for a while | 🔨 | Session orbit-41 (plan `PLACEMENT-PLAN.md`), migration 0021. |
| 45b | An Alerts tab in the dashboard (every alert that Telegram will send later shows here too) | 🔨 | orbit-41, migration 0020. |
| 45c | USB and all peripheral alerts, accurate, incl. "plugged in while the PC was off" | 🔨 | orbit-41: new item `orbit.usb` every minute (agent 0.3.0). |
| 45d | Live data: PC → dashboard instant updates | ⚪ | orbit-41 batch 2. |
| 45e | Session helper checks its version and updates itself (Windows + Linux) | ⚪ | orbit-41 batch 2 (Windows helpers already restart after an agent update). |
| 45f | Full copy-paste report (clipboard metadata, files copied to USB; text preview off by default) | ⚪ | orbit-41 batch 2. |
| 45g | Router and switch details per network (card per switch → ports → PCs) | ⚪ | orbit-41 batch 2. |
| 45h | UI rule everywhere: summary first, details on click, nothing overflowing | 🔨 new pages · ⚪ | One pass over the existing pages after the current batch is merged. |
| 45i | Biometric machine by IP (ZKTeco / eSSL) | ⚪ | Last phase. |
| 32 | Re-run tasks stopped by the safety filter on a lower model | ✅ | The stopped review part (C21, `docs/security-review.md` 6.1) and its fixes, the two policy-engine correctness fixes and the policy signing (C8): all in the ship. |
| 25 | Resume the other session's helpers too | ✅ | The ops session runs its lab list (E3 done; Phase 3 lab PC; remaining checks). |
| 26 | Alerts (Telegram / WhatsApp / email, n8n): move to the last phase, do the other work first | ✅ | Research stopped, nothing built; Phase 5 stays last (PHASES.md). |
| 27 | Landing page: better font; a short address IT staff can remember | ✅ | Fonts Inter + Space Grotesk (self-hosted); **https://orbitsetup.vercel.app** live (a project domain; the publish script now adds it that way). Dashboard link setting → ops asks the user. |
| 28 | Save the alerts research for the last phase | ✅ | `docs/project/PHASE5-RESEARCH.md` (partial; gaps marked). |
| 29 | "Remote" and "Open RDP": why only on some devices, keep both? | ✅ | Answered: Remote = the PC's own screen (all agent PCs); Open RDP = a separate login, only on servers and shared PCs (on a normal PC it would sign the person out). Keep both. |
| 30 | Linux installer on the landing page | 🟢 | Orbit Linux Setup (`agent/linux/orbit-linux-setup.py`: public, no secrets, asks for the code only when Orbit needs one) and a Linux section on the page; in the ship. Publishing the page and the script is an ops step with the Linux agent release. |
| — | Found by us: MCX trades until 23:55 from November to March | 🟢 | Power, Windows-update and Phase 3 rules now know it. In the ship. |
| — | Found by us: data clean-up, faster Excel, screenshot size | 🟢 | Nightly clean-up with Settings → Data kept; app-usage Excel 4.1 s → 0.8 s. |
| — | Found in the lab (L10): a copied PC image keeps the original PC's Orbit identity | 🟢 | Copies are detected and get their own identity (agent 0.3.0 + server + a guide section on copying PC images); the server never lets a copy take over the original's identity or remote link. In the ship. |
| — | Phase 4 (firewall control) plan | ✅ | `PHASE4-PLAN.md`, about 10 working days; 12 questions for the user in §8 (16 since 6 Oct). |
| 71 | (7 Oct, via orbit-45) Outside PCs through one safe door: no third-party apps; the firewall team opens a port only if it's proven safe | ⚪ planned (don't start) | Per-PC client certificates (mutual TLS) issued at approval, a Revoke button, attempt limits + auto-block, Alerts entries for refused attempts, Zabbix key-only, one port instead of two, a one-page safety sheet for the firewall team, an outside scan as proof. Plan `PLACEMENT-PLAN.md` §10 (branch `feature/batch2-live`). Queue #10. |
| 70 | (7 Oct, via orbit-45) UI tidy-up on every page: "simple and light, currently very cluttered; don't remove things or labels, just position and formatting" | ⚪ planned (don't start) | Nothing removed or renamed: lighter type, fewer boxes, clear order, secondary details behind a click; before/after screenshots + an automatic label/button inventory diff per page. After batch 1. Plan `PLACEMENT-PLAN.md` §9. Queue #9. |
| 69 | (7 Oct) The same PC shows twice: DESKTOP-3M2L8UG (agent) and "manik" (seen via RDP), both 192.168.5.246 | ⚪ remembered, don't build yet | RDP-only records merge with agent devices by name only. Fix: also merge on the same private IP within 24 h when no other device has that IP. Half-built in the paused devices work (`feature/devices-batch`, task B). Meanwhile the user can retire "manik" by hand. |
| 68 | (7 Oct) An RDP connection from outside the office networks (from the internet) must show as a high alert, with its client as an unknown device | ⚪ Phase 5 (plan only, don't build) | Session data already has the client IP; the rule: an IP outside every known office network → high alert + "Unknown device" client. |
| 67 | (7 Oct) File access with permission: the PC's user sees the name of who is trying to open their files and allows it once per session | ⚪ Phase 5 (plan only, don't build) | Read as: Remote → Files asks the PC's user first ("<staff name> wants to open your files"); the OK lasts for that remote session only; every request and answer is audited. |
| 66 | (6 Oct) Check the install-code admin ON/OFF switch | ✅ checked | Dashboard switch + server built and tested (default ON); Orbit Setup's "no code" mode was finished in the ship too (row 36). |
| 65 | (6 Oct) The outside PC isn't solved the way the user wanted (a request straight from the PC to the office's public IP → Pending) | ⚪ queued (after the current work) | Needs the firewall's port-forward to 192.168.5.67:8444, which the firewall team refused ("nothing on the internet"); revisit with the user after the ship. |
| 64 | (6 Oct) Resume the old sessions one by one instead of starting fresh ones | ✅ agreed | Order: ship first, then the build session alone (finishes its set-aside pieces), then the ops session alone; orbit-45 continues Alerts after the ship commit. |
| 63 | (6 Oct) Connect the user's outside PC ("do this, I allow") | ⚪ waiting on the office | Orbit's side is live. The PC (192.168.0.247, separate internet line) needs a local link: office Wi-Fi on the office LAN, a Windows Mobile hotspot from an office laptop that has a LAN cable (not the server PC), or the firewall team linking that network. Waiting for the user's pick. |
| 62 | (6 Oct) Won't stopping old sessions half-way mess up half-written work? | ✅ answered | Saved in the main folder and on GitHub (wip/phase3-linux 575ac44). The ship finished every mostly-done piece and set the rest aside (queue #3); nothing is deleted. |
| 61 | (6 Oct) A fix for the high token use | ✅ rules added | See DECISIONS 2026-10-06 (token rules); queue #5 slims CLAUDE.md and archives old COORDINATION log lines. |
| 60 | (6 Oct) Stop new asks jumping the queue; what happens to the jumped tasks | ✅ | Queue rule in CLAUDE.md; the jumped tasks are now the numbered Queue at the top of this file. |
| 59 | (6 Oct) Make everything that's done live, push it as the owner, relabel the author on the old commits, deploy L9 | ✅ | L9 live 14:20; the "being updated" page live ~15:40; everything finished live as 0.3.0 ~17:15 (main `f53df4e`, now `eb6b833`, pushed as white-venom). **Relabel done 7 Oct** by the user with the prepared script (the permission check had blocked Claude): 89 commits → white-venom, 12 branches pushed; map in `Documents\Orbit-Ops\commit-id-map.txt`. |
| 49 | (6 Oct) What were the sessions asked, and what were they doing? Can anything break the live project? | ✅ answered | No session running; all stopped 5 Oct evening on usage limits. Live healthy (0.2.6). Left running: lab VMs ORBIT-LAB-06 + ORBIT-LAB-LNX2 (their device 547 and network 10.77.10.0/24 are test data on live), the local demo copy on localhost:5173 / :8000. |
| 50 | (6 Oct) Many networks with many PCs in one place, without per-PC work for 200 PCs (foolproof). **The user: build this first** | 🟢 Orbit side built and live (outside entrance, `9467774`), lab test passed · ⏳ **the firewall team: "nothing should be on the internet"** → no port-forward, and **no VPN either** (the user, 6 Oct): a PC joins only when its network is linked to the office network locally (an office LAN port / Wi-Fi, or the firewall team links that network to the FortiGate as an internal network with an allow rule to 192.168.5.67 TCP 8443 + 10051); it then works like an office PC. Firewall details: the team shares them soon | One port-forward per office firewall instead of a step per PC; Orbit Setup and the installer try the office addresses, then the public address, by themselves; agent-only public listener, `psk-only`, codes + approval. Fallback without the firewall: a cloud relay. `PHASE4-PLAN.md` §3.7. Needs "start" + the firewall admin. |
| 51 | (6 Oct) Simple message for the firewall person | ✅ | **Corrected the same day:** 115.241.72.138:8443 → 192.168.5.67:**8444** (the agents-only entrance; 8443 → 8443 would publish the whole dashboard) and :10051 → :10051; and which firewall it is. Full settings: `docs/setup/outside-networks.md` (branch). |
| 52 | (6 Oct) "Add firewall" form: each field's job, required or optional, and how to get every value step by step | ✅ | `docs/setup/04-firewall-prep.md` → "field by field". |
| 53 | (6 Oct) After the user adds the firewalls: check which IPs and ports are on them | ⚪ planned | The dashboard shows stats, model and firmware today; IPs, port-forwards and open ports need the read-only firewall panel (`PHASE4-PLAN.md` §3.6, step 0b, 1.5 days). |
| 55 | (6 Oct) Website block list and allow list, per PC | ✅ added to the Phase 3 plan (`PHASE3-PLAN.md` §9a) · ⚪ not built | Two ways: (a) Phase 3 engine writes browser site lists (Chrome/Edge `URLBlocklist` / `URLAllowlist`, Firefox `WebsiteFilter`) per PC or per group (block list, or "only these sites"); browsers only, works outside the office too, ~1–1.5 days (PHASE3-PLAN rows 6 and 15); (b) Phase 4 on the firewall ("Block site" button, site lists / categories; every app; categories need a FortiGuard licence). Suggested: (a) in Phase 3 now, (b) later. Waiting for the user's "start" |
| 54 | (6 Oct) A panel in the dashboard to handle the firewalls; add it to Phase 4 and move it all from Phase 4 to the current phase | ✅ docs · ⚪ build | Moved up in `PHASES.md` / `PHASE4-PLAN.md` / `DECISIONS.md`; "Publish a server" added (§3.7, step 4b). Not built: waits for "start". |
| 56 | (6 Oct) A progress board: every feature of every phase and every ask of every session, done or not; it keeps updating as work moves on; as an HTML file on the desktop (no link), with bar graphs, in the dashboard's look | ✅ | `Desktop\Orbit-Progress.html`, built from `Documents\Orbit-Progress\` (`data.js` + template, `build.ps1`). Every session updates `data.js` and reruns `build.ps1` after each task, ask or change. Outside the repo. |
| 58 | (6 Oct) Commits must carry the GitHub owner's email kansalsujeetdps@gmail.com, not another account's; relabel the old ones "whenever safe" | ✅ new commits · ✅ old commits (7 Oct, run by the user) | Day 1 had set another account's email as the commit identity. Now `white-venom <kansalsujeetdps@gmail.com>` in the repo config, shared by every worktree. Relabelling the 89 old commits needs a history rewrite and a force-push of every branch; the permission check blocked it, so the lead retries it after the ship's merge. |
| 57 | (6 Oct) No generic grey scrollbars: thin scrollbars in the dashboard's colours | 🟢 | `ui/scrollbars` merged in the ship; live with its deploy. The progress board uses the same rule. |

## Waiting on the user or the office
- That PC's `ipconfig` + `Test-NetConnection 192.168.5.67 -Port 10051` / `-Port 8443` (request 23).
- Firewall logins (at least 192.168.5.1): the allow rule for other networks, firewall stats, Phase 4. **6 Oct:** 192.168.5.1 is a FortiGate; its HTTPS admin access must be allowed for 192.168.5.67. Also: is 115.241.72.138 one of the office static IPs? Then the user adds the firewalls on the Firewalls page.
- Whether to keep the 1-hour installer link (request 13).
- Do the office PCs share one admin account and password? (decides how far "Install by IP" reaches, request 14).
- The 12 Phase 4 questions (`PHASE4-PLAN.md` §8).
- The user's own live steps: `psk-only` for Zabbix, MeshCentral + dashboard 2-step login, delete the stale MeshCentral node, decide on "motorola edge 4", turn off automatic restarts for Windows Update on this PC (it restarted at 00:47 on 5 Oct).

## What we had missed (now on the list)
- The nightly VM backup to another machine was never scheduled (`Pull-OrbitBackup` has only been run by hand) → needs a scheduled task and a second machine to copy to (user / ops).
- The landing page was ready but not published → committed `04afd97`, live since 5 Oct.
- A no-code restore at 15:45 rewrote a few shared files from an older copy and undid the Releases-table fix (bug 11) → re-applied (Playwright 2/2); the other helpers were told to check their edits.
- The security note was not started → review running.
- "Install by IP" was only answered, not started → building.
- The dashboard's own `/get` page still has the old look (optional: match the new night-sky page).
- API contract lines for today's small changes (`requested_at`, the screenshot `skipped` notes) → with the batch commit.

## Next (the lead)
1. ~~Full tests, fixes, the batch docs~~ done in the ship (branch `ship/2026-10-06`).
2. Merge it to `main`, push, deploy at the user's OK (no migration risk, see PROGRESS "Next steps").
3. Send the ops session the lab list (agent 0.3.0 on the Phase 3 clone, the Linux agent on ORBIT-LAB-LNX, the file explorer and "Install by IP" on lab PCs).

## The original 28 requirements: open parts
| # | Open |
|---|---|
| 10 | Firewall stats: needs firewall access |
| 20 | Switch port stats |
| 22, 23, 26, 28 | Alerts and the monthly line report: Phase 5 |
| 27 | Blocks: Phase 3 (being built) |
| 7, 16, 17, 21, 24 | Checked on lab PCs; the check on real office PCs is left |
