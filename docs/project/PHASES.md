# Orbit — phase plan

*Last updated: 2026-10-01 (Phase 2, Phase 2b and Agent releases live; Phase 2 closes after the live check on real PCs and the demo)*

This plan was agreed on 2026-09-24 and committed to management. Each phase ends with a **demo**. Finish one phase before starting the next.

| Phase | Scope | Estimate | Status |
|---|---|---|---|
| **1. Monitoring** | Server setup, Zabbix, agents, lines, firewalls; read-only dashboard (up/down counts, RDP sessions, line and firewall stats) | 3–4 weeks | ✅ **Closed from the software side (2026-09-28).** Built, tested and live on `orbit-test` with real PCs; audited twice on live data. Still open (waiting on the office/user, run alongside Phase 2): firewalls (logins), the 5 trading lines (a checker PC on the trading network), a 3rd test PC, the Phase 1 demo. The network scan is on since 2026-10-01 (from the agents' ARP tables). See `PROGRESS.md` → "Phase 1 closing items". |
| **2. Control** | Remote access, screenshots, restart/shutdown/wake-on-LAN, scheduled shutdown, bulk install/scripts, staff roles, audit log, login history, update/antivirus views | 3–4 weeks | 🔨 **Built and live, not closed yet.** Steps 0–6 live 2026-09-30 (767a4c9). **Phase 2b** (easy install, consent, more PC data, reports) and **Agent releases** live 2026-10-01 (deployed `7ceeac1`; agent 0.2.5 is the first signed release). Left: the live check on real PCs (`BEFORE-ROLLOUT.md` rows 13, 16, 17; the ops session tests on 2 lab VMs meanwhile) and the Phase 2 demo. Done early: staff roles, audit log, update/antivirus views, login history, "Open RDP" for servers and shared PCs |
| **3. Restrictions** | Block USB, downloads, copy-paste and other items per group, with a compliance view | 2–3 weeks | ⚪ Not started. The list of "other blocks" is still to be confirmed; plan draft for the user's choice: `PHASE3-PLAN.md` (2026-10-01). |
| **4. Firewall control** | Block IP, toggle rules, reboot, back up config (FortiGate + Sophos) | 2 weeks | ⚪ Not started |
| **5. Automations (n8n)** | Alerts to Telegram/WhatsApp/email with escalation, ISP auto-email, daily/monthly reports, firewall config backups, Google Sheets sync, hardware and software change alerts | 1–2 weeks | ⚪ Not started. Data for the change alerts is already collected. The user kept alerts for the last phase (5 Oct 2026: "do the other work first"); the early research was stopped, nothing built. |

**Total:** about 3–3.5 months. It depends on how much time goes in, and how fast server and firewall access is available.

## Phase 1 checklist
| Item | Status |
|---|---|
| Design system | ✅ |
| Dashboard screens (overview, devices, device detail, pending, RDP, lines, firewalls, networks, locations, security, logins, staff, audit, agent updates) | ✅ live (deployed 2026-09-28) |
| Backend API with a demo data source and the Zabbix connector | ✅ |
| Windows agent: collectors, installer, push script | ✅ tested on the host PC |
| Server setup scripts (host, VM, Docker stack, backups) | ✅ run on the host |
| Security view: risky ports, antivirus, updates, disk | ✅ |
| Network scan for agentless devices | ✅ on since 2026-10-01, built from the agents' ARP tables (`orbit.neighbors`); the VM's own scan stays off (its NAT answers every address) |
| RDP server serves a branch: branch staff see its servers read-only, new RDP clients placed in that branch (added 2026-09-25) | ✅ demo data |
| Admin one-time host script (+ COM permission step) | ✅ done 2026-09-25 |
| Create the VM, then install Zabbix + Orbit | ✅ `orbit-test` running under `orbitsvc`, live Zabbix data |
| Agent on 2–3 test PCs → one department → everyone | ⏳ |
| Firewall prep (SNMP, API accounts, allow rule) | ⏳ needs firewall access |
| Outside check of the 15 static IPs (from a branch PC, no cloud) | ⏳ after the Phase 1 demo |
| Shared PC type (Windows Server desktops used by several people) + Pending type guess from OS, chassis and users; network purpose so "LAN only" on the trading LAN is not a warning (added 2026-09-25) | ✅ live: WIN-OBU4J742GQC typed Shared PC; networks 192.168.5.x Office, 192.168.72.x Trading (2026-09-30) |
| Per-user resources on every PC/server: logged-in users, CPU, RAM, disk, GPU, apps; network is only per PC (added 2026-09-25) | ✅ live on WIN-OBU4J742GQC (per-user network shown as open connections only) |
| Signed agent auto-update from the dashboard: staged rollouts, pause, signed rollback (added 2026-09-28, before the agent rollout) | ✅ live: signing key made 2026-09-28; 0.2.1–0.2.4 published over SSH, 0.2.5 the first signed release (2026-10-01), running on WIN-OBU4J742GQC |
| Trading lines (Share India, CNB Finwiz, BSE colo … over Airtel/Tata): per-member cards, segments, market-hours severity and uptime, checked from a PC on the trading network (added 2026-09-28) | ✅ built and deployed · ⏳ enter the 5 real lines + checker PC once the trader PC reaches the gateways and runs a current agent |
| Networks listed from agent IPs; add/edit/remove networks; unknown devices approve-as / ignore; Security "not reported" lists (added 2026-09-28) | ✅ live: 192.168.5.0/24 and 192.168.72.0/24 already listed |
| Full checks before going live (2026-09-28): backend 337, frontend unit 103, Playwright 76, agent tests, Selenium 16 on the live dashboard | ✅ |
| **Phase 1 demo** | ⏳ |

## Phase 2 plan (proposed 2026-09-28; building starts on the user's "start")
Working days include the live check on the test PCs. Steps 2, 3 and 6 can run side by side once step 1 is done.

| # | Step | What | Days | Status |
|---|---|---|---|---|
| 0 | Security prerequisites | MeshCentral certificate check + 2FA, fake-agent protection, "Confirm it's you" (step-up), control rights, control guard rails, Zabbix PSK plan | 1 | ✅ built 2026-09-28, live 2026-09-30 (MeshCentral check OK) · ⏳ the user's steps (MeshCentral + dashboard 2FA, PSK reinstall + `psk-only`) |
| 1 | MeshCentral link | Service account with a login token, device ↔ MeshCentral node by `mesh_node_id`, node online state, the command channel | 2 | ✅ built and live 2026-09-30 (`Test-OrbitMeshLink.ps1` OK) · ⏳ the two real PCs link after the admin reinstall with the 0.2.5 installer (`COORDINATION.md` queue step 6) |
| 2 | Remote access (req 7, 16) | "Remote" button: desktop / terminal / files through a time-limited MeshCentral share for that one PC (staff get no MeshCentral account), view-only for `remote.view`, consent as the user decides | 2 | ✅ built 2026-09-30 · ⏳ live check |
| 3 | Screenshots (req 17) | Short spike, then build: one picture per user session (RDP servers too), taken by the Orbit session helper on MeshCentral's signal, shown in Orbit, audited | 2–3 | ✅ built 2026-09-30 (a SYSTEM job captures each session; no agent update needed) · ⏳ live check on the shared PC |
| 4 | Power (req 21, 28) | Restart / shut down / sleep with a warning to the logged-in user; guard rules (RDP servers with users, trading PCs in market hours); wake-on-LAN through another PC on the same network; scheduled shutdown per group with exceptions | 3 | ✅ built 2026-09-30 · ⏳ live check |
| 5 | Scripts and software (req 28) | Script library + software packages (super admins keep the library), run on PCs / groups as SYSTEM through MeshCentral, progress and result per PC, PCs that are off run when they come back | 4 | ✅ built 2026-09-30 · ⏳ live check with a small MSI |
| 6 | Disk health + agent watchdog (req 28) | Disk health view (health, predictive failure); agent 0.2.3 restarts a Zabbix agent that stopped sending (the 34-hour gap of 27–28 Sep) | 1–2 | ✅ built 2026-09-30; agent 0.2.3 published and rolled out (the host runs 0.2.5 since 2026-10-01) |
| 7 | Test on 2–3 PCs, fixes, Phase 2 demo | | 2 | ▶️ next: the live check on real PCs (2 lab VMs meanwhile), then the demo |

**Total:** about 17–19 working days (≈ 3.5 weeks), inside the agreed 3–4 weeks.

## Phase 2b plan: easy install, consent and more PC data (agreed and built 2026-09-30, live 2026-10-01)
Added by the user on 2026-09-30, after the Phase 2 build. It comes before the department rollout, because the new installer is the rollout tool. Days are working days with parallel helpers.

| # | Step | What | Days | Status |
|---|---|---|---|---|
| A | **Orbit Setup.exe** (installer with a window) | Finds the Orbit server on the LAN → install code (made on the dashboard, valid for a time / number of PCs; the file holds no secrets) → PC details: alias, branch, room required; user's name, department, asset tag, notes optional → permissions page → progress bar. The PC lands on **Pending** with the details filled in. Needs the Windows admin password once. | 2 | ✅ built (C#, .NET Framework 4, Windows' own compiler; build test 31/31) · ⏳ click-through on a test PC |
| B | **Sharing** | Download page on the Orbit server (short link + QR code), a pendrive folder, and a public link on **Vercel** (e.g. `orbit-….vercel.app`; the file is a small setup program that downloads the rest from the Orbit server, so it only works on the office network). | 0.5 | ✅ built and live: `/get` page on the Orbit server (QR code), pendrive folder, public page https://orbit-setup-taupe.vercel.app (Orbit Setup 0.2.5, the same file as on the server) |
| C | **Tray icon + edit details later** | "Orbit" icon near the clock: connected or not, "PC details" (edit needs Windows admin); the same fields editable on the device page. | 1 | ✅ built (tray `Orbit.exe`, device page "PC details" card; alias in the device header) · ⏳ live check |
| D | **Consent once** | The PC's user agrees at install to remote help, screenshots, restarts, installs and the data below; Orbit keeps who agreed and when; remote sessions on such a PC show a notice, no Allow prompt. | 0.5 | ✅ built (consent version 2026-09-30 kept per device: who, when) · ⏳ live check |
| E | **App usage, printers, USB history** | Time per app per user per day; printers; USB devices plugged in. Device tabs + an "App usage" page. | 2 | ✅ built (agent 0.2.4 `orbit.activity` / `orbit.events`, device Activity + Events tabs, App usage page + Excel) |
| F | **Compliance report** | One click: asset list, patches, antivirus, disk encryption, admin accounts, logins, as PDF / Excel for the yearly SEBI cyber audit. | 1.5 | ✅ built as an Excel workbook (Summary, Assets, Patches, Antivirus, Encryption, Local admins, …); PDF = print from Excel |
| G | **Security status** | Disk encryption (BitLocker), local admin accounts (event when one is added), screen lock (on/off, minutes), Windows Firewall per profile: device page + Security page tiles. | 1 | ✅ built (device page + Security page tiles; event when a local admin is added) |
| H | **Message to PCs** | A pop-up on PCs of a branch, room or everyone (through the tray icon), audited. | 0.5 | ✅ built (a job: `msg.exe` box on every session, closes after a set time) · ⏳ live check |
| I | **Work hours per user** | First login, last logout, active vs idle hours per day; daily and monthly sheet (Excel). | 1 | ✅ built (page + Excel: Daily, Summary) |
| J | **Crash history** | Blue screens and app crashes per PC (Windows event log). | 0.5 | ✅ built (Events tab) |
| K | **Monitors and peripherals** | Monitor model and serial, keyboards, mice: in the hardware card and the asset list. | 0.5 | ✅ built (hardware card) |
| L | **Windows Update install** | Install pending updates on a group, outside market hours, as a job with a result per PC (restart follows the power rules). | 1.5 | ✅ built (job, market-hours guard, restart through the power rules) · ⏳ live check |
| M | **Wi-Fi vs cable** | Which PCs / laptops use Wi-Fi, SSID and signal strength. | 0.5 | ✅ built (hardware card: SSID, signal) |
| N | Tests, live check on the test PCs, agent 0.2.4 | | 1.5 | ✅ tests done (2026-09-30); 0.2.4 published and 0.2.5 (with the tray app) released 2026-10-01 · ⏳ live check on the test PCs |
| O | Tables sort by IP (added by the user) | IP columns sort in number order (192.168.5.9 before 192.168.5.10): Devices, Locations, Unknown devices, Networks, Audit | 0.1 | ✅ built |
| P | Staff rights for every new feature (added by the user) | Own toggle each: install codes (`devices.install`), power schedules (`power.schedule`), messages, Windows updates, work hours, app usage, compliance report; existing staff keep what they had | 0.2 | ✅ built (migration `0015`) |
| Q | Network scan fix (found live) | VirtualBox NAT answers every address, so a scan from the VM "found" 484 devices: agents now report the PCs they see (ARP), a sanity check stops such runs, and a purge tool removes the bad run | 0.5 | ✅ built; live 2026-10-01: the bad run purged (457 rows, after a database backup), scan back on in agent mode |
| S | Live-QA fixes (found by the ops session's read-only check of live Phase 2) | Screenshot + Disks for RDP-connected agent PCs, "Trading PC" flag + market hours for every segment, power actions blocked without a link, staff dialog notes, wording, power schedules on phones | 0.5 | ✅ built |
| R | Agent releases (added by the user) | Upload a release built and signed on the host in Admin → Agent updates; release history with an installer zip per version; "Use for new installs"; Orbit Setup checks the installer's signature | 1 | ✅ built and live 2026-10-01: release 0.2.5 uploaded and used for new installs |

**Total:** about 8–10 working days (≈ 2 weeks). Not done, on purpose: keylogging, reading chats or email, recording the screen all day.

## Build steps for every rollout
1. Test VM with 2–3 PCs
2. One department
3. Everyone
