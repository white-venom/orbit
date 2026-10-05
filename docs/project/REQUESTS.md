# Orbit — the user's requests and their status

*A running list of everything the user asked to build or change since the Phase 3 start (4 Oct 2026), so nothing is lost between sessions. Updated 5 Oct 2026. The original 28 requirements are tracked in `PROGRESS.md`; their open parts are repeated at the end.*

Status key: ✅ done and live · 🟢 done in code (tested in parts, not live yet) · 🔨 being built now · ⏳ waiting on the user or the office · ⚪ not started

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
| 14 | Install the agent from the dashboard by IP, without touching the PC | 🔨 | "Install Orbit by IP" (needs the PCs' admin user + password, typed each time, never stored). |
| 15 | PC details (name, user) empty on a PC's page | 🟢 | Explained (filled by Orbit Setup or "Edit details"); the card now shows "Signed in now: …" when no user is set. |
| 16 | Screenshot said "no signed-in session" | 🟢 | The dialog now shows the PC's real reason (locked screen, disconnected session…). |
| 17 | Pending: date and time of each request; search | 🟢 | "Requested" column, "First found" for unknown devices, a search box. |
| 18 | Pending asked again for the room typed in Orbit Setup | 🟢 | One-click "Approve" per PC to the room it asked for. |
| 19 | Login: "Remember me" and an eye to show the password (via ops) | 🟢 | Unticked: signed out when the browser closes; ticked: 7 days. Super admins can switch it off (Settings → Sign-in), which also signs out remembered sessions. |
| 20 | An eye on every password field (via ops) | 🟢 | All 15 password / secret fields; saved secrets are never shown again ("Saved. Leave empty to keep it."). |
| 21 | Remote → Files should look like a real file explorer | 🔨 | Orbit's own file explorer over MeshCentral (address bar, folders, icons, upload/download, right-click), every action logged. |
| 22 | Low-config PC using a Windows Server PC over RDP: how is it handled? | ✅ | Already covered (Users tab "From", RDP sessions, agentless RDP-connected PCs, per-user apps). |
| 23 | A PC behind another router didn't connect; all networks and routers in one place | ⏳ | Orbit already lists every network by itself; the PC can't reach 192.168.5.67 (ports 10051, 8443). Needs a firewall allow rule, a VPN or a port-forward. Waiting for that PC's `ipconfig` and `Test-NetConnection` results, and the firewall logins. |
| 24 | Security check (the user's note: dashboard, network, connected PCs) | 🔨 | A full review is running; findings go to `docs/security-review.md` section 6. |
| 25 | Resume the other session's helpers too | ✅ | The ops session runs its lab list (E3 done; Phase 3 lab PC; remaining checks). |
| 26 | Alerts (Telegram / WhatsApp / email, n8n): move to the last phase, do the other work first | ✅ | Research stopped, nothing built; Phase 5 stays last (PHASES.md). |
| 27 | Landing page: better font; a short address IT staff can remember | ✅ | Fonts Inter + Space Grotesk (self-hosted); **https://orbitsetup.vercel.app** live (a project domain; the publish script now adds it that way). Dashboard link setting → ops asks the user. |
| 28 | Save the alerts research for the last phase | ✅ | `docs/project/PHASE5-RESEARCH.md` (partial; gaps marked). |
| 29 | "Remote" and "Open RDP": why only on some devices, keep both? | ✅ | Answered: Remote = the PC's own screen (all agent PCs); Open RDP = a separate login, only on servers and shared PCs (on a normal PC it would sign the person out). Keep both. |
| 30 | Linux installer on the landing page | 🔨 | A public Linux setup script (no secrets, install code + office network, like Orbit Setup) and a Linux section on the page. |
| — | Found by us: MCX trades until 23:55 from November to March | 🟢 | Power, Windows-update and Phase 3 rules now know it. |
| — | Found by us: data clean-up, faster Excel, screenshot size | 🟢 | Nightly clean-up with Settings → Data kept; app-usage Excel 4.1 s → 0.8 s. |
| — | Found in the lab (L10): a copied PC image keeps the original PC's Orbit identity | 🔨 | Copies detected and given their own identity (agent + server + imaging guide). |
| — | Phase 4 (firewall control) plan | ✅ | `PHASE4-PLAN.md`, about 10 working days; 12 questions for the user in §8. |

## Waiting on the user or the office
- That PC's `ipconfig` + `Test-NetConnection 192.168.5.67 -Port 10051` / `-Port 8443` (request 23).
- Firewall logins (at least 192.168.5.1): the allow rule for other networks, firewall stats, Phase 4.
- Whether to keep the 1-hour installer link (request 13).
- Do the office PCs share one admin account and password? (decides how far "Install by IP" reaches, request 14).
- The 12 Phase 4 questions (`PHASE4-PLAN.md` §8).
- The user's own live steps: `psk-only` for Zabbix, MeshCentral + dashboard 2-step login, delete the stale MeshCentral node, decide on "motorola edge 4", turn off automatic restarts for Windows Update on this PC (it restarted at 00:47 on 5 Oct).

## What we had missed (now on the list)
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
