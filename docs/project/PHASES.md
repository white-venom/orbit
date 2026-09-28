# Orbit — phase plan

*Last updated: 2026-09-25*

This plan was agreed on 2026-09-24 and committed to management. Each phase ends with a **demo**. Finish one phase before starting the next.

| Phase | Scope | Estimate | Status |
|---|---|---|---|
| **1. Monitoring** | Server setup, Zabbix, agents, lines, firewalls; read-only dashboard (up/down counts, RDP sessions, line and firewall stats) | 3–4 weeks | 🟡 **In progress.** Software is built and running on demo data. Waiting on server setup to go live. |
| **2. Control** | Remote access, screenshots, restart/shutdown/wake-on-LAN, scheduled shutdown, bulk install/scripts, staff roles, audit log, login history, update/antivirus views | 3–4 weeks | 🟡 Partly done early: staff roles, audit log, update/antivirus views, login history |
| **3. Restrictions** | Block USB, downloads, copy-paste and other items per group, with a compliance view | 2–3 weeks | ⚪ Not started. The list of "other blocks" is still to be confirmed. |
| **4. Firewall control** | Block IP, toggle rules, reboot, back up config (FortiGate + Sophos) | 2 weeks | ⚪ Not started |
| **5. Automations (n8n)** | Alerts to Telegram/WhatsApp/email with escalation, ISP auto-email, daily/monthly reports, firewall config backups, Google Sheets sync, hardware and software change alerts | 1–2 weeks | ⚪ Not started. Data for the change alerts is already collected. |

**Total:** about 3–3.5 months. It depends on how much time goes in, and how fast server and firewall access is available.

## Phase 1 checklist
| Item | Status |
|---|---|
| Design system | ✅ |
| Dashboard screens (overview, devices, device detail, pending, RDP, lines, firewalls, networks) | ✅ demo data |
| Backend API with a demo data source and the Zabbix connector | ✅ |
| Windows agent: collectors, installer, push script | ✅ tested on the host PC |
| Server setup scripts (host, VM, Docker stack, backups) | ✅ run on the host |
| Security view: risky ports, antivirus, updates, disk | ✅ |
| Network scan for agentless devices | ✅ built; switched on inside the VM |
| RDP server serves a branch: branch staff see its servers read-only, new RDP clients placed in that branch (added 2026-09-25) | ✅ demo data |
| Admin one-time host script (+ COM permission step) | ✅ done 2026-09-25 |
| Create the VM, then install Zabbix + Orbit | ✅ `orbit-test` running under `orbitsvc`, live Zabbix data |
| Agent on 2–3 test PCs → one department → everyone | ⏳ |
| Firewall prep (SNMP, API accounts, allow rule) | ⏳ needs firewall access |
| Outside check of the 15 static IPs (from a branch PC, no cloud) | ⏳ after the Phase 1 demo |
| Shared PC type (Windows Server desktops used by several people) + Pending type guess from OS, chassis and users; network purpose so "LAN only" on the trading LAN is not a warning (added 2026-09-25) | ✅ demo data; agent `chassis` tested on the host PC (installer zip must be rebuilt) |
| Per-user resources on every PC/server: logged-in users, CPU, RAM, disk, GPU, apps; network is only per PC (added 2026-09-25) | ✅ demo data; agent item `orbit.users` tested on the host PC (per-user network shown as open connections only) |
| Signed agent auto-update from the dashboard: staged rollouts, pause, signed rollback (added 2026-09-28, before the agent rollout) | ✅ built and tested end to end in a temp folder · ⏳ operator creates the signing key, then 0.2.0 goes on the test PCs |
| Trading lines (Share India, CNB Finwiz, BSE colo … over Airtel/Tata): per-member cards, segments, market-hours severity and uptime, checked from a PC on the trading network (added 2026-09-28) | ✅ demo data · ⏳ enter the 5 real lines + checker PC after deploy |
| **Phase 1 demo** | ⏳ |

## Build steps for every rollout
1. Test VM with 2–3 PCs
2. One department
3. Everyone
