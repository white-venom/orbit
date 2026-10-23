# Orbit — every open item (the master list)

*Made 22 Oct 2026 (request 135) from every doc in `docs/project/`, the handoffs and the user's panel notes. Live: server 0.6.13, PC Helper 0.7.1.*

**Rules (request 135):**
- This is the **only** to-do list. Any list given to the user is built from this file; other docs may describe an item, but an item exists only once it has a row here.
- A new open item (request, before-rollout row, lab check, handoff to-do, question for the user or a team) gets a row here **in the same commit** that opens it. When it's done, move its row to "Checked and closed" with the date.
- `infra\tools\Test-OrbitOpenItems.ps1` checks that every open status row in REQUESTS (`REQ-`, `Q-`), BEFORE-ROLLOUT (`BR-`), PROGRESS requirements (`REQT-`) and the COORDINATION live-step queue (`LIVE-`) is named here. The pre-commit hook runs it as a warning; run it before giving the user a list or writing a handoff.
- Effort: **Easy** = minutes (clicks, decisions); **Medium** = hours (lab / real-PC checks, a small build); **Hard** = days, or waiting on another team. Priority order inside each group: unblockers and security first.

## Easy

| ID | Item | Who | Blocked by | Keys |
|---|---|---|---|---|
| O1 | **Skipped by the user (22 Oct): no reminders.** A strong passphrase on the agent update signing key (`Set-OrbitSigningPassphrase.ps1`; same key, no reinstall) | user | — | BR-41, BR-1 |
| O2 | **Skipped by the user (22 Oct): no reminders.** Back up the signing key and its passphrase offline (encrypted USB) | user | O1 | BR-2 |
| O3 | **Skipped by the user (22 Oct): no reminders.** Strong dashboard `admin` password + 2-step login for both super admins | user | — | BR-3, LIVE-8 |
| O4 | **Skipped by the user (22 Oct): no reminders.** 2-step login on every MeshCentral account; delete the stale MeshCentral entries (old WIN-OBU4J742GQC node, second ORBIT-LAB-02) | user | — | BR-11, LIVE-8 |
| O12 | Automatic updates pilot list. 22 Oct: the user picked DESKTOP-1SN61KF + the test VMs; the 0.7.1 run went on by hand to "All devices", so it no longer matters for 0.7.1. **For the 0.7.2 run, better: 2 online office PCs that are not trading PCs** (the lab VMs are off and DESKTOP-1SN61KF waits for the market close, so a pilot of those stalls; 0.6.15 warns about it) | user | — | BR-38 |
| O15 | SERVER (WIN-4MAVCETH9KR): after 15:30 "Restart Orbit services", then "Update"; if it doesn't move, a manual 0.7.1 rollout | user (lead can guide) | market close | BR-40 |
| O14 | PRIYANSHU-IT: run Orbit Setup 0.7.1 once (its updater never checked in) | user / IT | — | BR-35 |
| O13 | **Skipped by the user (22 Oct): no reminders.** DESKTOP-I0ICHHL: add Orbit to 360 Total Security's trusted list, or remove 360 (the pilot's downloads block) | user / IT | — | Q-P1.6 |
| O5 | Zabbix `psk-only`: confirm every PC shows PSK (reinstall the old ones), then `Set-OrbitZabbixPsk.ps1 -Mode psk-only` | user | every PC on PSK | BR-7, LIVE-6, LIVE-7 |
| O6 | Accept syslog (UDP 514) and SNMP traps (UDP 162) only from the firewall and switch management IPs | user (admin) | those IPs known | BR-10 |
| O7 | Remove the Orbit root CA from the test PCs installed before 28 Sep | user (admin) | — | BR-9 |
| O8 | Install the Orbit root CA on the admin PCs (browsers trust `https://orbit:8443`) | user (admin) | — | BR-6 |
| O9 | Decide: "Remember me" on or off (off if the dashboard is used on shared PCs / RDP servers) | user | — | BR-21 |
| O10 | Decide: install-code switch ON or OFF for the rollout | user | — | BR-25 |
| O11 | Decide again before the office-wide rollout: stay unsigned (SmartScreen "Run anyway") or buy a code-signing certificate | user | — | BR-15 |
| O16 | Create the view-only staff account `orbit-check` and its saved login, so live checks run without the user's login | user + lead | — | REQUESTS "Waiting on the user" |
| O17 | Phase 3 question: which other blocks besides USB, downloads and copy-paste, per room / group. **Answered 22 Oct: none of the new blocks are needed (request 141); the existing ones must work (O76).** The list orbit-dd offered, for the record: Everywhere: Bluetooth file transfer off; personal Wi-Fi / hotspot / USB tethering off; private (incognito) browsing off; personal cloud and file-sharing apps blocked (Drive, Dropbox, WeTransfer, WhatsApp Web upload); AnyDesk / TeamViewer blocked; screen lock after N idle minutes. Per room: CD/DVD writing off; cmd / PowerShell / regedit / network settings off for staff; printing blocked or logged | user | the user's choice | CLAUDE.md "Open questions" |
| O59 | Office questions: Active Directory? staff local admins (they could uninstall agents)? branch → head-office link (VPN or RDP over a static IP)? branch firewalls? | user / IT | — | PROGRESS "Waiting", CLAUDE.md |
| O60 | The software list for bulk install (still open). Wake-on-LAN: answered "on" by the user on 22 Oct: IT may turn it on on the office PCs | user / IT | — | PROGRESS "Waiting" |
| O61 | Host: turn Windows Firewall back on (found off 4 Oct; the Orbit rules stay, Public profile too) and delete `C:\Orbit-Agent`. Admin, after hours | IT / admin | after hours | HANDOFF-OPS §4 |
| O18 | Optional: stop automatic Windows Update restarts on this PC (it runs Orbit and has RDP users) | user / IT | — | REQUESTS "Waiting on the user" |
| O62 | Lab Windows licences: checked 22 Oct on LAB-05: 69 days left (~30 Dec), 1 rearm left. Decided: no rearm now; rearm (`slmgr /rearm` + restart) only if lab tests still run in mid-December; keep C: ≥ 30 GB free | lead | mid-December | HANDOFF-OPS, LIVE-13 |
| O58 | Delete the old plain-named Zabbix hosts once every PC is on PC Helper 0.7.x | lead (user OKs) | O21 | PROGRESS "Next steps" |
| O19 | Remove the merged worktrees (`..\Orbit-c/-d/-e/-f/-next/-ui`, then `-r6`; junctions first) and old branches (`release/0.6.12`, `release/0.6.13`, `feature/alerts-placement`, `wip/phase2`, `wip/phase3-linux`) | lead | user's OK | RESUME "Builder state" |
| O20 | Phase 2 close: the user's own real-PC check (the demos were given: Phase 1 on 12 Oct, Phase 2 on 5 Oct) | user | user's time | Q-P1.4, BR-13, REQT-21 |

## Medium

| ID | Item | Who | Blocked by | Keys |
|---|---|---|---|---|
| O21 | Watch the PC Helper 0.7.x rollout until every office PC has it (this carries #122 unique Zabbix names and #123 self-healing to every PC); trading PCs only after the close. **22 Oct check:** the automatic 0.7.1 run is stuck at its pilot stage since 19 Oct (its 5 pilot PCs are lab VMs, all off; LAB-05 took 0.7.1 when started on 22 Oct). Office PCs: 1 on 0.7.0 (this PC), 7 on 0.6.0, SERVER and PRIYANSHU-IT on 0.2.6; none on 0.7.1 | lead + user | O12, O14, O15 | REQ-122, REQ-123, Q-P1.2 |
| O68 | **Built in release/0.6.18 (23 Oct), testing.** Automatic updates: when no pilot PC is online the run waits forever without a word (seen 19–22 Oct); make it pause with the reason "no pilot PC online: set the pilot list" (an Orbit health alert) | lead | — | REQ-136 |
| O34 | SERVER after O15: the users check (Users tab keeps every user, ends inside 20 s) and remote view on its RDP sessions (notice, second viewer, Shadow) | lead + user | O15 | BR-40, BR-32 |
| O24 | Phase 3 pilot, room UG-103 SISL ("Pilot blocks"): re-check the 4 PCs once on and restarted, then widen room by room | lead + user | O13, PCs on | Q-P1.6, BR-19, REQT-27 |
| O33 | Sleep → Wake on PRIYANSHU-IT; "Fix wake settings" first on a lab PC | lead + user | O14, after hours | BR-35, REQT-21 |
| O22 | Lab check of #122's PC part: no "Two agents" alert, `zbx_unique` moves (LAB-05 with `--memory 1536 --cpuexecutioncap 50` + free-RAM watchdog) | lead | after hours | REQ-122 |
| O23 | Lab check of #123's PC part: break the remote agent / hang WMI on a lab PC, PC Helper heals it | lead | after hours | REQ-123, REQ-116 |
| O25 | Lab: the USB checklist (`docs/usb-events.md`) | lead | lab time | Q-P1.3, BR-26, LIVE-11 |
| O26 | Lab: L10 copied-PC re-test (LAB-04 + LAB-02), then delete LAB-04 to free C: | lead | lab time | Q-P1.3, LIVE-9, LIVE-11, LIVE-13 |
| O27 | Lab: Remote → Files (browse, upload, download, rename, delete) and folder zip up/down (locked file, > 1 GB, Replace all / Skip, Audit rows) | lead | lab time | Q-P1.3, BR-23, BR-31 |
| O28 | Lab: Install by IP from a relay PC to a fresh lab VM | lead | lab time | Q-P1.3, BR-23 |
| O29 | Lab: live updates (Orbit Live push, helper update check), the copy-paste report, a website list report → enforce | lead | lab time | Q-P1.3, BR-26 |
| O30 | Linux lab PC (ORBIT-LAB-LNX): MeshCentral agent + Remote, a bash script, uninstall, the Linux updater (`journalctl -u orbit-agent-update`) | lead | lab time | BR-22, BR-27, Q-P1.3 |
| O31 | Orbit names on one lab PC upgraded from 0.2.6 (Services, Task Manager, Zabbix data, rollback, watchdog) | lead | lab PC on 0.2.6 | BR-36 |
| O32 | "Repair remote control" on a lab PC with a broken link, after the close ("Replace anyway" asks step-up) | lead | after 15:30 | BR-37 |
| O36 | Real-PC checks of Phase 2: message to PCs, Windows Update install, Orbit Setup click-through + tray, one sign-out after old helpers (moot since 0.3.0 relaunch) | user (later) | user's time | BR-16, BR-17, BR-18 |
| O37 | Real antivirus screenshots for the setup guide (T11). 22 Oct: not possible on the lab VMs (Windows 11 IoT LTSC has no Windows Security app; Defender runs without its window). Needs a lab VM with normal Windows 11 (evaluation ISO, ~6 GB on C:), so it is done with request 139 (O73) | lead | a normal Windows 11 lab VM | BR-34 |
| O41 | A dedicated MeshCentral account for Orbit (rights on the "Orbit" group only), `ORBIT_MESH_USER`, redeploy | lead + user | O4 | BR-14 |
| O43 | Key rotation after the 30 Sep–5 Oct backup-folder exposure (MeshCentral key, secret + encryption keys, admin + MeshCentral passwords, Zabbix PSK, root CA); script not written; plan in `C:\Orbit-Lab\research\key-rotation-runbook.md` | lead + user | user says "rotate now" | REQ-35, REQ-48, LIVE-16, LIVE-20 |
| O53 | The 5 real trading lines: a checker PC on the trading network (trader PC DESKTOP-1SN61KF with a current PC Helper) | user + lead | trader PC reinstall | HANDOFF-PHASE2 §4 |
| O54 | Outside check of the 15 head-office static IPs from a branch PC | user + lead | a branch PC, the IP list | PHASES Phase 1 checklist |
| O73 | Request 139: name each PC's antivirus, say whether it blocks (or may block) PC Helper, and show per-product whitelist / fix steps with screenshots and short videos (dashboard parts recorded with Playwright, antivirus windows on a lab VM). Includes O37 | lead | O72 first (queue) | REQ-139, Q-P2.28 |
| O74 | Request 140, autofix for "monitoring agent missing" after an interrupted update: (1) ✅ server part live in hotfix 0.6.14 (22 Oct): "Restart Orbit services" by itself (2 tries an hour apart, never during an update, trading PCs after the close, audited); (2) ⚪ PC Helper 0.7.3: an interrupted install finishes its rollback and rebuilds a missing / disabled monitoring service. WIN-LPVG9A2P1IB went offline at 13:56 (the autofix acts once it is back online) | lead | 0.7.2 signed first | REQ-140 |
| O75 | Rollout audit (22 Oct) follow-ups, not in the hotfix: (#3) a PC renamed in Windows then upgraded bounces between two suffixed hosts: move only to the fresher host; (#4) the vouch should name the exact Zabbix host (the updater sends its conf Hostname); (#5b) the updater checks in right after a successful install (shorter gap); (#6 PC part = O74); (#7) a retired PC reinstalled with 0.7.x should come back to Pending; (#8) a changed device key makes a silent duplicate; (#9) mesh-node claims close when the device already uses that node; (#10) the automatic move overrides an admin's "Keep current". Live leftover: the pending duplicate device 707 "ORBIT-LAB-05" (from LAB-05's old host): retire / delete it | lead (+ user for 707) | after the hotfix | REQ-140 |
| O78 | **Built in release/0.6.18 (23 Oct), testing.** Right after a server restart (deploy), "Remote control unavailable: MeshCentral agent isn't connected" shows for a minute or two until the backend's MeshCentral list is fresh (seen on SERVER, 22 Oct 14:00; it cleared by itself): show "checking remote control…" while the list is not fresh yet | lead | — | REQ-140 |
| O79 | **Built in release/0.6.18 (23 Oct), testing.** USB alert noise: SERVER has 25+ open "USB device plugged in" alerts for internal hubs ("Generic USB Hub", "Intel Generic USB Hub", "USB Composite Device"), re-raised at every reboot: skip hubs / composite parents in the usb.peripheral rule, and close the open ones | lead | — | REQ-140 |
| O80 | Request 142, auto-heal everywhere. **23 Oct: the user signed 0.7.3, sent it to 18 PCs, and imported the Zabbix templates (Orbit Doctor items) ✅; left: watch the PCs update.** Audit done 22 Oct (28 ways the link breaks: 12 covered, 16 gaps). **PC Helper 0.7.3** (built 22 Oct on `feature/doctor` = host-guard + main, `9c1657c`; all 20 agent test files green, Doctor 79/79; never run on a real PC yet: lab check on LAB-05 after hours, then the release after 0.7.2): "Orbit Doctor" (SYSTEM task every 5 min; checks files vs the signed manifest, the hosts `orbit` line, Orbit's tasks, the monitoring service, Mesh, interrupted installs, the clock, WMI; repairs from a verified local cache of the last good package; back-off; reports through the watchdog queue + an `orbit.doctor` item), the monitoring-service re-enable, the hosts repair, updates that can't be stranded (`.new` / `.old` swap, the installer as its own task). **Server 0.6.16 (live 22 Oct ~19:20)**: "Repair PC Helper" through MeshCentral (one-time pinned download, `-Upgrade`), a "never checked in" alert, a heal ladder (restart → update task → repair, once a day after the close), PC-caused failures (interrupted, AV denied, disk full) don't pause a run, two heals without reconnect → Repair remote control, a signed server-address list for a VM move, old Mesh nodes cleaned after 7 days, "reconnecting" for 10 min after a server restart, **Upload only / Roll out to all PCs** (warning, "Confirm it's you"). Done in 0.6.15: the restart script never starts a second monitoring agent | lead | phases | REQ-142, BR-43, BR-44, BR-45 |
| O81 | Request 143: admin-picked lists instead of hardcoded ones: remote tools and cloud drives as per-profile checklists (default all, "Add a program"), tethering split into USB tethering / this PC's hotspot; in the signed policy; building into server 0.6.15 + PC Helper 0.7.2 (the user, 22 Oct: "in the current version") | lead | building | REQ-143, Q-P2.29 |
| O82 | Real-PC checks of the Phase 3 blocks the lab VM can't prove (request 141): screen lock after N minutes (when it takes effect: at once / next sign-in / restart), the RDP settings (clipboard, drives, devices) on one RDP server after hours, office-Wi-Fi-only on a laptop, a real CD/DVD drive, and the browser upload dialog | user (lead guides) | PC Helper 0.7.2 on those PCs | REQ-141 |
| O83 | Request 144, every PC on the current PC Helper (22 Oct 17:50: the 0.7.2 run is at "All devices"; DESKTOP-1SN61KF on 0.7.2). PRIYANSHU-IT: **retired by the user** ("add it later once the panel works properly"). WIN-4MAVCETH9KR (0.2.6, no working updater): 0.6.16's autofix runs Repair PC Helper on it after the close (or Admin > Install / update PC Helper). WIN-LPVG9A2P1IB: 0.7.2 has its fix. DESKTOP-I0ICHHL: 360 (skipped). Then the lead checks every version (read-only) | lead + user | 0.6.16 live | REQ-144 |
| O86 | The Orbit Signer runs only while the operator (sujeet) is signed in on this PC (at-logon task): signing needs that session; before the office-wide rollout decide whether that's fine or the signer runs at start-up | user + lead | before rollout | BR-42 |
| O87 | **✅ Live in 0.6.17 (23 Oct); left: the tray warning on the PC, in PC Helper 0.7.4 (O88).** Request 146 (server 0.6.17): "Update to latest" on the PC page (type `update`, runs now even on a trading PC, audited; the PC's users get a message first) + the 0.6.17 fixes: one PC's failure never pauses the rollout, the Repair script's schtasks bug, https://<IP> without a name warning | lead | building | REQ-146 |
| O88 | Request 147 (PC Helper 0.7.4): one "Orbit" uninstall entry (Zabbix + Mesh entries hidden; removes everything; admin only); the uninstaller reports "Orbit removed by <user>" (critical alert); removed by hand → "Orbit agent missing on a PC on the network"; a required reason; the setting "Allow PC Helper uninstall without approval" (off → a one-time uninstall code from the PC page); also the tray warning before "Update to latest" (#146) and the Orbit Setup tick box "This PC opens the Orbit dashboard" (#152) | lead | after 0.7.3 | REQ-147 |
| O89 | **Built in release/0.6.18 (23 Oct), testing.** Request 148 (server 0.6.18): an "Orbit server" card on the Overview: VM CPU / RAM / disk, database sizes, the host's C: / E: free space, RAM per part; amber / red levels and an Orbit health alert before disk or RAM runs out | lead | after 0.6.17 | REQ-148 |
| O97 | **Built in release/0.6.18 (23 Oct), testing.** Request 150 (server 0.6.18): the rollout count names the PCs still in Pending ("8 of 21 updated (4 waiting in Pending)") with a link | lead | after 0.6.17 | REQ-150 |
| O98 | Approve or remove the 4 new PCs in Pending (DESKTOP-17G7GBH, -6NE5KVG, -FK0LGJE, -LCBBNCH) | the user | none | REQ-150 |
| O99 | Request 151a: Orbit Doctor (self-repair) for the Linux agent | lead | the last part of Phase 5 (user, 23 Oct), after O48 / O50 | REQ-151 |
| O100 | Request 151b: Phase 3 restrictions on Linux (USB storage, phones, tethering, remote tools, cloud apps, downloads, copy-paste report) | lead | O99 | REQ-151 |
| O101 | Request 151c: work hours and app usage on Linux (orbit.activity) | lead | O99 | REQ-151 |
| O102 | Request 151d: events on Linux (USB plugged in, hardware change: orbit.events) | lead | O99 | REQ-151 |
| O103 | Request 151e: trading-line and outside-line checker on Linux (orbit.linecheck, orbit.outside) | lead | O99 | REQ-151 |
| O104 | Request 151f: uninstall protection on Linux (reason / one-time code, as request 147) | lead | O99 (last part of Phase 5) | REQ-151 |
| O90 | Request 149a: secret check before every commit (blocks passwords and keys). **✅ 23 Oct on main (e50221a): gitleaks hook, no real secret in the repo or its history** | lead | done; close after a week of use | REQ-149 |
| O91 | Request 149b: library security scan before every release (Python, dashboard, Docker images). **✅ 23 Oct on main: Test-OrbitDependencies.ps1; Python 0 and dashboard 0 findings; images: see O105** | lead | done | REQ-149 |
| O92 | Request 149c: remove old Docker images and build cache after each deploy (frees about 7 GB). **✅ 23 Oct on main: step 6 of Update-OrbitVM.ps1; first real run with the 0.6.18 deploy** | lead | 0.6.18 deploy | REQ-149 |
| O93 | **Built in release/0.6.18 (23 Oct), testing.** Request 149d: Admin > Server errors page: grouped errors with a count, kept always, search, admin delete (audit-logged) | lead | after 148 | REQ-149 |
| O94 | **Built in release/0.6.18 (23 Oct), testing.** Request 149e: Orbit health alert when server errors pile up; Telegram alert in Phase 5 | lead | O93; Phase 5 for Telegram | REQ-149 |
| O95 | Request 149f: tests and scans on GitHub for release branches and nightly | lead | after O90, O91 | REQ-149 |
| O105 | Request 149b found fixable HIGH / CRITICAL holes in the stack's images (23 Oct): MeshCentral 1.2.6 (3 critical: proxy-addr, handlebars), postgres:16-alpine (1 critical, Go), syslog-ng (2 critical, certifi), zabbix-web, zabbix-agent2, caddy (high). Fix: pin newer image versions, test, deploy; n8n not scanned (Docker Hub limit) | lead | after 0.6.18; MeshCentral upgrade after hours | REQ-149 |
| O106 | Request 152: staff PCs without PC Helper can't open orbit:8443 or the remote view (no hosts line, Orbit certificate not trusted). Now: run `agent\tools\Set-OrbitDashboardPC.ps1` as admin on 192.168.5.46. Permanent: 0.6.18 = "Set up this PC" download on the sign-in page (opened by IP) and in the Remote panel, the new-staff message with a setup link, and the "Dashboard PC" setting (an Admin tab, "Their PC(s)" in the staff dialog, a device-page switch; Orbit applies the names + Orbit certificate through remote control and retries while the PC is off; audited); PC Helper 0.7.4 = a tick box in Orbit Setup "This PC opens the Orbit dashboard" | lead + user (runs the script on the PC) | — | REQ-152 |
| O96 | Request 149g: security test from the office LAN (ZAP + port scan) with a report; an outside firm before rollout; scope and rules in SECURITY-TEST-PLAN.md | lead, then the user for the firm | after the final end-to-end test (request 121; user, 23 Oct) | REQ-149 |
| O44 | Idea: when one browser's policy key is refused, still apply the other browsers | lead | user wants it | RESUME "Open, not built" |
| O45 | Optional: the dashboard's own `/get` page in the new night-sky look | lead | user wants it | REQUESTS "What we had missed" |
| O42 | At the department rollout: VM `orbit-live` (6 vCPU, 10 GB, 150 GB) and move the data | lead + user | rollout decision | BR-4 |
| O40 | Zabbix sync time at the office's real size (raise `ORBIT_ZABBIX_SYNC_SECONDS` if a run > ~20 s) | lead | department rollout | BR-30 |

## Hard (days, or waiting on another team)

| ID | Item | Who | Blocked by | Keys |
|---|---|---|---|---|
| O49 | Firewall team: PHASE4-PLAN §8 q1 (FortiGate / Sophos count, Sophos model, HA, login holder, which box is 192.168.5.1), FG-60F access and an API login on 192.168.5.1 | firewall team | them | REQ-72, REQ-24, Q-P2.12 |
| O38 | After O49: `Test-OrbitFirewall.ps1`, Firewalls → Test connection, `orbit-fw-<id>` gets data in Zabbix (firewall stats, requirement 10) | lead | O49 | BR-29, REQ-72 |
| O39 | After O49: watch the "Log intake" line a few market days; raise the syslog / trap limits if needed | lead | O49 | BR-28 |
| O47 | Firewall control (#54, Phase 4): block / unblock IP, rule on/off, reboot, config backup, "Publish a server" | lead | O49 | REQ-54, Q-P2.12 |
| O63 | The Sophos panel (read-only "IPs and ports" for Sophos) | lead | O49 | PROGRESS "Next steps" |
| O71 | Request 137 (orbit-a4's plan): office networks by cable into the Orbit PC instead of the refused port-forward: "Orbit Host Guard" on this PC (one gateway, routing off, live IP list, small status page) + PC Helper finds the Orbit PC's addresses by itself; branches set aside | lead (merge) + user (admin runs `infra\host\hostguard\Install-OrbitHostGuard.ps1 -DesktopUser sujeet`, ~2 min, no restart) + firewall team (cables) | built on `feature/host-guard` (1236276); merge after 0.7.2 is signed, PC part in 0.7.3 | REQ-137, Q-P2.26 |
| O51 | Outside door (**22 Oct: port-forward refused by the firewall team; the office LANs go by cable instead, O71 / REQ-137; branches set aside**): the firewall team's port-forward (8443 → 192.168.5.67:8444), then the door-on steps (CA pin, guard secret), an outside scan, the 127.0.0.1:18444 question | firewall team + lead | them | BR-39, REQ-23, REQ-50, REQ-63, REQ-65, REQ-68 |
| O52 | Switch port stats (requirement 20): switch SNMP access, then the Network devices page with live data | network team + lead | them | REQT-20 |
| O48 | Phase 5 (n8n, last): Telegram / WhatsApp / email alerts with escalation (hardware change, new software, disk, RDP from outside #68), ISP auto-email, daily reports, nightly firewall config backups, Google Sheets sync | lead | last phase | REQT-22, REQT-23, REQT-28, REQ-68 |
| O50 | The monthly lease line uptime report (requirement 26; the data is collected) | lead | Phase 5 | REQT-26 |
| O55 | Biometric machine by IP (ZKTeco / eSSL) | lead | last phase | REQ-45i |
| O56 | Request 121: the full end-to-end test campaign (every button, feature, edge case; load and break-in attempts; **a fresh PC + a new staff account through every main page and Remote**, request 152) | user + lead | everything else (very last) | REQ-121, Q-LAST |
| O70 | Move Orbit to the Xeon server, only if this PC gets slow (CPU or RAM above ~80% for long, or RDP users complain): export the VM as OVA, import, push the new address to the agents | lead + user | this PC slow | CLAUDE.md "Hosting" |
| O57 | After O56: remove all test data and lab VMs (`Clear-OrbitLabData.ps1`, lab devices, networks, VMs, `orbit-lab-net`, LAB-07 / LNX2; profile "LAB-05 enforce test", script "Check browser policy keys"); ask about "Show free disk space" | lead | O56 | REQ-44, LIVE-19, HANDOFF-OPS |

## Unsure (to settle; not dropped)
- None (22 Oct: all 8 settled; see below).
## Checked and closed (doc rows that still look open; checked 22 Oct)
- REQ-70 UI tidy-up: every page live (0.6.13). REQ-116, REQ-118 (step A), REQ-119, REQ-120, REQ-99, REQ-100, REQ-117: live 0.6.4–0.6.9 (HANDOFF-TASKS lanes A–E all live).
- LIVE-12 alerts research: deferred into Phase 5 (O48). LIVE-14 next batch: shipped in 0.3.0+. LIVE-15 backups to GitHub: done 14 Oct (BR-24). LIVE-18 install-code page: live since 0.3.0. LIVE-9, LIVE-11, LIVE-13: carried as O26 / O25.
- HANDOFF-0.6.1 (0.6.1 live 15 Oct), HANDOFF-TASKS (all lanes live), AUDIT batch 3 (#13–#17, fixed) and batch 4 #26 / #27 / #30 (fixed 12 Oct).
- PHASES.md Phase 5 item (a) "file access with consent": live in 0.6.7 (#99).
- REQ-135 (this list and its check): done 22 Oct. REQ-136 (the 5 easy lead items + the USB / copy-paste test): done 22 Oct; its follow-ups are O65–O69.
- O35 PDF export in Chrome and Edge: done 22 Oct (BR-33).
- O84 / REQ-145 the simple Upload release dialog, drop-down sections, separate Windows / Linux lists: live in 0.6.16 (22 Oct ~19:20).
- O65 PC Helper 0.7.2: signed and published by the user from the Signing tab on 22 Oct (~17:10; all 6 steps done); rolling out to all PCs.
- O72 / REQ-138 the Signing tab: live in 0.6.15; the signer paired once on 22 Oct (the simpler dialog of request 145 comes with 0.6.16).
- O85 DESKTOP-1SN61KF's category: changed by the user to IT on 22 Oct; it took 0.7.2 at 17:28.
- O76 / REQ-141 the existing blocks: done in code by orbit-dd on 22 Oct (lab on LAB-05: all 17 settings), ships in PC Helper 0.7.2. Real-PC-only checks left for the user: screen-lock timing, RDP settings on an RDP server, Wi-Fi, a real CD/DVD, the upload dialog.
- O69 USB modes: answered 22 Oct: "Blocked" stops every USB disk; read-only / no-execute / company drives cover removable drives only (said on the dashboard and in the policy contract).
- O67 RDP copy-paste: the user decided on 22 Oct to leave it as it is (the RDP servers' profile stays "text in only" in report mode; nothing is blocked; the copy-paste report keeps logging).
- O77 the paused 0.7.1 run: resumed by the user on 22 Oct (~14:11 IST); stage "All devices".
- O66 DESKTOP-1K5D4EI (update failed 16 Oct, offline since): dropped by the user on 22 Oct ("leave it").
- The 8 "unsure" items, checked in the code 22 Oct: AUDIT batches 1, 2, 4, 5–6 "needs work" are all fixed (Pending date + visible-only bulk approve, screenshot skip notes, contract lines, false "silent" alerts, prune + labels, lab-cleanup filter, `/latest` bucket, IPv4/IPv6 sort, REPO-MAP, consent text, download before the first byte, shadow follow-ups); REQ-74 hardening built (T11); REQ-118 step B: the dashboard's "Next stage" is live, a server-kept plan is optional; demos given (Phase 1 12 Oct, Phase 2 5 Oct); room IP ranges / kinds are editable on Locations since 0.4.0 (no answer needed); "firewalls added" is part of O49; the Xeon move is O70.
- Q-P2.12 (UI tidy, relay, leftovers, recovery script, read-only panel: done; its open parts are O47, O49, O56, O48).
