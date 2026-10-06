# Orbit — the user's requests and their status

*A running list of everything the user asked to build or change since the Phase 3 start (4 Oct 2026), so nothing is lost between sessions. Updated 6 Oct 2026. The original 28 requirements are tracked in `PROGRESS.md`; their open parts are repeated at the end.*

Status key: ✅ done and live · 🟢 done in code (tested in parts, not live yet) · 🔨 being built now · ⏳ waiting on the user or the office · ⚪ not started

## Queue (work in this order; a new ask goes to the end unless the user says "now")
| # | Work | Who | State |
|---|---|---|---|
| 1 | Ship everything that's done: the build session's batch + `outside-networks` + `ui/scrollbars`, tested, on `main`, pushed, deployed; old commits relabelled if the permission check allows | orbit-d6 | 🟡 in progress (L9 already live, 6 Oct 14:20) |
| 2 | Agent release with the Phase 3 engine (and the Linux agent): lab PCs first, then this PC, then the rest; the user OKs each stage | after 1 | ⚪ |
| 3 | Finish the half-written items the ship sets aside (its report lists them: L10, Files explorer, install code switch/dashes, PC category, Linux installer on the page, security fixes, backup copy…) | after 1 | ⚪ |
| 4 | Alerts tab, PC placement (wrong room / wrong job), USB events | orbit-45 | 🟡 unfinished, held until 1 is committed |
| 5 | Token saving: slim CLAUDE.md, archive old COORDINATION log lines | after 1 | ⚪ |
| 6 | Firewalls on the dashboard + read-only firewall panel | firewall team's details | ⚪ waiting |
| 7 | Outside PC (192.168.0.247): a local link (office Wi-Fi, a Windows hotspot from an office laptop, or the firewall team's link) | user / office | ⚪ waiting |
| 8 | Website block and allow lists | user's "start" | ⚪ |
| 9 | Phase 3: lab test, pilot, go live, demo | after 2 | ⚪ |
| 10 | Planned: USB/peripheral alerts incl. plug-in while off, instant PC → dashboard updates, helper self-update, copy-paste report, router/switch details | after 4 | ⚪ |
| 11 | Phase 5 automations (last phase) | last | ⚪ |

## Requests since 4 Oct 2026

| # | Asked | Status | Notes |
|---|---|---|---|
| 1 | Start Phase 3 (USB, downloads, copy-paste and other blocks) | 🔨 | Agent policy engine (agent 0.3.0) 🟢 138 tests; Restrictions page + backend 🟢; "agent silent after a block" critical alert 🟢, restriction data on the Compliance page 🟢, Linux PCs out of the Windows compliance rules 🟢; "Ask IT for USB access" in the tray 🟢 (tray button → Restrictions → USB requests → Approve opens USB for a set time). All profiles start report-only. Paused and resumed by the user on 5 Oct. |
| 2 | An Orbit agent for Linux PCs | 🟢 | PC side (Python, 78 unit tests) + dashboard side (Linux-aware buttons, rules, template). Never run on a real Linux PC yet: lab test on ORBIT-LAB-LNX after the commit. Leftovers 🟢: disk-health texts, SSH logons ("Remote (SSH)", never RDP clients), a "Linux devices" card on Agent updates, the old-session-helper note on the Users tab. |
| 3 | Keep both sessions and many helpers working, update the coordination file and every doc | 🔨 | Ongoing. The project docs get their batch update with the next tested commit. |
| 4 | Give the second (ops) session work | ✅ | Phase 4 research, live QA, lab tests, Phase 5 research. |
| 5 | Keep `demo.txt` up to date | ✅ | Current for the 5 Oct demo; updated again with the next live batch. |
| 6 | Fix the bugs from the 0.2.6 live check (21 items) | 🟢 | Bug 1 (old session helpers after an update) + bugs 2–19, 21 done in code; bug 20 is a live setting (ops / user). |
| 7 | Push the work to GitHub; is Phase 2 complete? | ✅ | Unfinished work is backed up on branch `wip/phase3-linux`. Phase 2: built and live; the demo was given on 5 Oct; left: the check on real office PCs. |
| 8 | Pause all testing for the demo, keep the list, resume after | ✅ | Paused, then resumed after the demo (5 Oct). |
| 9 | The link to install Orbit on a PC | ✅ | https://orbit-setup-taupe.vercel.app and https://192.168.5.67:8443/get |
| 10 | Run Orbit on localhost | ✅ | http://localhost:5173 on this PC (demo data, `admin` / `orbit-admin-123`), from the last tested commit. Stop it when not needed. |
| 11 | Explain the install-code picture and where codes are made | ✅ | Admin → Install codes → New code. |
| 12 | Landing page: remove "Questions", make it look like Orbit (planets, stars, stardust, high-quality SVG) | ✅ | Live since 5 Oct (`04afd97`, published by the ops session; checked at desktop and phone width, light and dark, download hash matches). |
| 13 | Remove the install code / the 1-hour link | ✅ reversed | The user then said: keep the install code as it is, just don't mention it on the landing page. Install codes restored in Orbit Setup ✅ and on the server 🔨. The 1-hour link is restored with it: say if it should still go. |
| 14 | Install the agent from the dashboard by IP, without touching the PC | 🟢 | "Install on PCs by IP…" (Install agent dialog) and "Install Orbit…" on unknown devices: a relay PC with Orbit copies and runs the installer; the PCs' admin user + password are typed each time and never stored. Lab check next. |
| 15 | PC details (name, user) empty on a PC's page | 🟢 | Explained (filled by Orbit Setup or "Edit details"); the card now shows "Signed in now: …" when no user is set. |
| 16 | Screenshot said "no signed-in session" | 🟢 | The dialog now shows the PC's real reason (locked screen, disconnected session…). |
| 17 | Pending: date and time of each request; search | 🟢 | "Requested" column, "First found" for unknown devices, a search box. |
| 18 | Pending asked again for the room typed in Orbit Setup | 🟢 | One-click "Approve" per PC to the room it asked for. |
| 19 | Login: "Remember me" and an eye to show the password (via ops) | 🟢 | Unticked: signed out when the browser closes; ticked: 7 days. Super admins can switch it off (Settings → Sign-in), which also signs out remembered sessions. |
| 20 | An eye on every password field (via ops) | 🟢 | All 15 password / secret fields; saved secrets are never shown again ("Saved. Leave empty to keep it."). |
| 21 | Remote → Files should look like a real file explorer | 🔨 | Orbit's own file explorer over MeshCentral (address bar, folders, icons, upload/download, right-click), every action logged. |
| 22 | Low-config PC using a Windows Server PC over RDP: how is it handled? | ✅ | Already covered (Users tab "From", RDP sessions, agentless RDP-connected PCs, per-user apps). |
| 23 | A PC behind another router didn't connect; all networks and routers in one place | ⏳ | Orbit already lists every network by itself; the PC can't reach 192.168.5.67 (ports 10051, 8443). **6 Oct:** the user's PC is 192.168.0.247 (gateway 192.168.0.1 → 192.168.2.1 → its ISP; public IP 103.163.63.199), a separate internet line: it needs one port-forward on the office firewall (115.241.72.138, if static, TCP 8443 + 10051 → 192.168.5.67), then Orbit Setup finds Orbit by itself once rows 50/51 are built. Waiting for the firewall admin. |
| 24 | Security check (the user's note: dashboard, network, connected PCs) | 🔨 | Done: `docs/security-review.md` section 6 (C1–C21). C1 (backups readable by every user of this PC) fixed on the host ✅. Code fixes 🔨 (backup ACLs, syslog limits, forged-OS guard, Linux install hardening, 2FA on step-up, Remember-me idle limit, policy signing, policy-engine safety). User steps ⏳: rotate keys, admin password + 2FA, psk-only, host firewall on, delete C:\Orbit-Agent (admin). The last part of the review (C21) re-runs on another model after a safety filter stopped it. |
| 31 | Remove "Office network only" from the landing page header | 🟢 | Removed; published with the Linux section. |
| 33 | UI: an empty grey band under the app on long pages (Pending) | 🟢 | The whole window scrolled ~800 px; fixed in the app frame, with a test that fails if it comes back. |
| 34 | Second copy of the backups on GitHub (encrypted) | 🔨 | Encrypted archives as release assets in a separate private repo, kept 14 days + 12 months, checked after upload, a daily task after the backup pull, a restore guide. The ops session tests the round trip; the user sets the passphrase and the task. |
| 35 | Key rotation (after the backup exposure) | ⏳ | The user: "later, I'll tell you when". |
| 36 | Install code as an on/off switch (admin's request) | 🔨 | On: Orbit Setup asks for the code (today). Off: no code; the PC waits on Pending for approval. Super admins switch it in Admin → Install codes. Needs the new Orbit Setup for the "off" mode. |
| 48 | Found by ops (key-rotation runbook): the separate encryption key isn't passed to the server (S1); 2-step login secrets stored in plain text (S2) | 🔨 | S1 in the ops key-rotation branch; S2 being fixed (encrypted at rest). Both before 2-step login is turned on. |
| 46 | Lab bug L11: login history showed a sign-out that never happened | 🟢 | A logoff now ends only the session with the same logon id (falls back to user + time when ids are missing). |
| 47 | "Implement what you can, leave what needs me, do another task" (all sessions) | 🔨 | Build: signed restriction policies (C8) started; ops: key-rotation script, lab-data cleanup script, `/get` page restyle (branches, merged by build); research session: placement / alerts tab / USB events code. |
| 37 | Helper rules: pick model/effort per task, cheaper models for simple work, another model when a safety filter stops a task, a continuous auditor, put the rules in COORDINATION.md + CLAUDE.md | ✅ | Rules written; auditor running (writes `AUDIT.md`). |
| 38 | Orbit Setup install code: dashes typed by themselves, no more characters than the code | 🔨 | With the install-code switch. |
| 39 | PC category dropdown instead of the "Trading PC" pill (admin-managed list, seeded: Trading, Dealer desk, Back office, Accounts, KYC, Risk, IT, Server, Development, Management, Front desk; chosen in Orbit Setup, changeable by admins) | 🔨 | "Trading"/"Dealer desk" keep the market-hours protection. |
| 40 | Chart time labels were odd (10:16, 12:25 …) | 🟢 | Round times now (10:00, 12:00 … or midnights). |
| 41 | Detect multiple monitors in the dashboard | 🟢 | Monitors were listed on the Hardware card (agent 0.2.4+); adding a count column/filter, the count on the device page, and each session's screens (incl. Remote Desktop multi-monitor). |
| 42 | Install codes: see a code again after making it; see which PCs joined with each code | 🔨 | Codes stored encrypted from now on, "Show code" with "Confirm it's you" (audited); per-code PC list. |
| 43 | Can a device's location be found? | ✅ answered | Branch by IP range, room by Orbit Setup or switch ports; GPS only on laptops with consent (not advised). Auto-placement by IP range is in the research session's plan (`PLACEMENT-PLAN.md`). |
| 44 | Clean all test data when testing ends | 🟢 tools · ⏳ run | Lab cleanup script (ops branch, preview + typed "CLEAN LAB") and "Delete for good…" for retired PCs (super admin, typed name; removes the PC and all its rows, the audit log stays). Ops runs it when testing ends (queue row 19). |
| 45a | PC placement: room IP ranges, room kind, wrong-room and wrong-role alerts ("server-room PC used as a trading PC") with Move back / Change room / Allow for a while | 🔨 | Session orbit-41 (plan `PLACEMENT-PLAN.md`), migration 0021. |
| 45b | An Alerts tab in the dashboard (every alert that Telegram will send later shows here too) | 🔨 | orbit-41, migration 0020. |
| 45c | USB and all peripheral alerts, accurate, incl. "plugged in while the PC was off" | 🔨 | orbit-41: new item `orbit.usb` every minute (agent 0.3.0). |
| 45d | Live data: PC → dashboard instant updates | ⚪ | orbit-41 batch 2. |
| 45e | Session helper checks its version and updates itself (Windows + Linux) | ⚪ | orbit-41 batch 2 (Windows helpers already restart after an agent update). |
| 45f | Full copy-paste report (clipboard metadata, files copied to USB; text preview off by default) | ⚪ | orbit-41 batch 2. |
| 45g | Router and switch details per network (card per switch → ports → PCs) | ⚪ | orbit-41 batch 2. |
| 45h | UI rule everywhere: summary first, details on click, nothing overflowing | 🔨 new pages · ⚪ | One pass over the existing pages after the current batch is merged. |
| 45i | Biometric machine by IP (ZKTeco / eSSL) | ⚪ | Last phase. |
| 32 | Re-run tasks stopped by the safety filter on a lower model | 🔨 | On a smaller model: the stopped review part (C21) ✅ (`docs/security-review.md` 6.1: no rights gap for PC users; 17 reliability/robustness items, being fixed 🔨), and two policy-engine correctness fixes 🟢 (never remove a PC's own earlier setting; never cut a Wi-Fi-only PC off; Test-Policy 161/161). Still to restart in a narrower form: policy signing (C8) and the dashboard/server follow-ups of the second review. |
| 25 | Resume the other session's helpers too | ✅ | The ops session runs its lab list (E3 done; Phase 3 lab PC; remaining checks). |
| 26 | Alerts (Telegram / WhatsApp / email, n8n): move to the last phase, do the other work first | ✅ | Research stopped, nothing built; Phase 5 stays last (PHASES.md). |
| 27 | Landing page: better font; a short address IT staff can remember | ✅ | Fonts Inter + Space Grotesk (self-hosted); **https://orbitsetup.vercel.app** live (a project domain; the publish script now adds it that way). Dashboard link setting → ops asks the user. |
| 28 | Save the alerts research for the last phase | ✅ | `docs/project/PHASE5-RESEARCH.md` (partial; gaps marked). |
| 29 | "Remote" and "Open RDP": why only on some devices, keep both? | ✅ | Answered: Remote = the PC's own screen (all agent PCs); Open RDP = a separate login, only on servers and shared PCs (on a normal PC it would sign the person out). Keep both. |
| 30 | Linux installer on the landing page | 🔨 | A public Linux setup script (no secrets, install code + office network, like Orbit Setup) and a Linux section on the page. |
| — | Found by us: MCX trades until 23:55 from November to March | 🟢 | Power, Windows-update and Phase 3 rules now know it. |
| — | Found by us: data clean-up, faster Excel, screenshot size | 🟢 | Nightly clean-up with Settings → Data kept; app-usage Excel 4.1 s → 0.8 s. |
| — | Found in the lab (L10): a copied PC image keeps the original PC's Orbit identity | 🔨 | Copies detected and given their own identity (agent + server + imaging guide). |
| — | Phase 4 (firewall control) plan | ✅ | `PHASE4-PLAN.md`, about 10 working days; 12 questions for the user in §8 (16 since 6 Oct). |
| 49 | (6 Oct) What were the sessions asked, and what were they doing? Can anything break the live project? | ✅ answered | No session running; all stopped 5 Oct evening on usage limits. Live healthy (0.2.6). Left running: lab VMs ORBIT-LAB-06 + ORBIT-LAB-LNX2 (their device 547 and network 10.77.10.0/24 are test data on live), the local demo copy on localhost:5173 / :8000. |
| 50 | (6 Oct) Many networks with many PCs in one place, without per-PC work for 200 PCs (foolproof). **The user: build this first** | 🟢 Orbit side built and live (outside entrance, `9467774`), lab test passed · ⏳ **the firewall team: "nothing should be on the internet"** → no port-forward, and **no VPN either** (the user, 6 Oct): a PC joins only when its network is linked to the office network locally (an office LAN port / Wi-Fi, or the firewall team links that network to the FortiGate as an internal network with an allow rule to 192.168.5.67 TCP 8443 + 10051); it then works like an office PC. Firewall details: the team shares them soon | One port-forward per office firewall instead of a step per PC; Orbit Setup and the installer try the office addresses, then the public address, by themselves; agent-only public listener, `psk-only`, codes + approval. Fallback without the firewall: a cloud relay. `PHASE4-PLAN.md` §3.7. Needs "start" + the firewall admin. |
| 51 | (6 Oct) Simple message for the firewall person | ✅ | **Corrected the same day:** 115.241.72.138:8443 → 192.168.5.67:**8444** (the agents-only entrance; 8443 → 8443 would publish the whole dashboard) and :10051 → :10051; and which firewall it is. Full settings: `docs/setup/outside-networks.md` (branch). |
| 52 | (6 Oct) "Add firewall" form: each field's job, required or optional, and how to get every value step by step | ✅ | `docs/setup/04-firewall-prep.md` → "field by field". |
| 53 | (6 Oct) After the user adds the firewalls: check which IPs and ports are on them | ⚪ planned | The dashboard shows stats, model and firmware today; IPs, port-forwards and open ports need the read-only firewall panel (`PHASE4-PLAN.md` §3.6, step 0b, 1.5 days). |
| 55 | (6 Oct) Website block list and allow list, per PC | ✅ added to the Phase 3 plan (`PHASE3-PLAN.md` §9a) · ⚪ not built | Two ways: (a) Phase 3 engine writes browser site lists (Chrome/Edge `URLBlocklist` / `URLAllowlist`, Firefox `WebsiteFilter`) per PC or per group (block list, or "only these sites"); browsers only, works outside the office too, ~1–1.5 days (PHASE3-PLAN rows 6 and 15); (b) Phase 4 on the firewall ("Block site" button, site lists / categories; every app; categories need a FortiGuard licence). Suggested: (a) in Phase 3 now, (b) later. Waiting for the user's "start" |
| 54 | (6 Oct) A panel in the dashboard to handle the firewalls; add it to Phase 4 and move it all from Phase 4 to the current phase | ✅ docs · ⚪ build | Moved up in `PHASES.md` / `PHASE4-PLAN.md` / `DECISIONS.md`; "Publish a server" added (§3.7, step 4b). Not built: waits for "start". |
| 56 | (6 Oct) A progress board: every feature of every phase and every ask of every session, done or not; it keeps updating as work moves on; as an HTML file on the desktop (no link), with bar graphs, in the dashboard's look | ✅ | `Desktop\Orbit-Progress.html`, built from `Documents\Orbit-Progress\` (`data.js` + template, `build.ps1`). Every session updates `data.js` and reruns `build.ps1` after each task, ask or change. Outside the repo. |
| 58 | (6 Oct) Commits must carry the GitHub owner's email kansalsujeetdps@gmail.com, not another account's; relabel the old ones "whenever safe" | ✅ new commits · ⛔ old commits | Day 1 set the Claude login email (shivam.shivammogha@gmail.com) as the commit identity. Now `white-venom <kansalsujeetdps@gmail.com>` in the repo config, shared by every worktree. Relabelling the 89 old commits needs a history rewrite and a force-push of every branch; the permission check blocked it, so it waits for the user's decision. |
| 57 | (6 Oct) No generic grey scrollbars: thin scrollbars in the dashboard's colours | ✅ built · ⚪ live with the next deploy | Dashboard: global rule in `frontend/src/styles/index.css`, branch `ui/scrollbars` `f93db7b` (the build session merges it). The progress board uses the same rule. |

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
1. When the helpers finish: the full tests once (backend on SQLite + PostgreSQL, frontend, Playwright, agent tests), fixes, one commit to `main`, push.
2. The batch docs: PROGRESS, PHASES, DECISIONS, REPO-MAP, BEFORE-ROLLOUT, `demo.txt` / DEMO-GUIDE.
3. Send the ops session the commit + the lab list (agent 0.3.0 on the Phase 3 clone, the Linux agent on ORBIT-LAB-LNX, the file explorer and "Install by IP" on lab PCs), then the deploy at the user's OK.

## The original 28 requirements: open parts
| # | Open |
|---|---|
| 10 | Firewall stats: needs firewall access |
| 20 | Switch port stats |
| 22, 23, 26, 28 | Alerts and the monthly line report: Phase 5 |
| 27 | Blocks: Phase 3 (being built) |
| 7, 16, 17, 21, 24 | Checked on lab PCs; the check on real office PCs is left |
