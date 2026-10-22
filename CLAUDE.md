# Orbit

A custom dashboard to monitor and control an office network. Planning finished on 2026-09-24. **Phase 1 (Monitoring) is built and live** (closed from the software side on 2026-09-28). **Phase 2 (Control), Phase 2b (easy install, consent, more PC data, reports) and Agent releases are built and live since 2026-10-01**; Phase 2 closes after the live check on real PCs and the Phase 2 demo. **A new session (and every helper) starts from `graphify-out/STATUS.md`** (see "Status first" below), then the rules at the top of `docs/project/COORDINATION.md` (`HANDOFF-PHASE2.md` is the Phase 1 → 2 handoff, kept for its rules and history). Code is written on this PC (`WIN-OBU4J742GQC`). For now the live system also runs on this PC, inside a headless VirtualBox VM (not Hyper-V). It moves to the Xeon server later if this PC gets slow.

The project was called **FlashControl** in the early planning chat. It is now **Orbit** everywhere. Use Orbit for the folder, code, VM and installer names.

## Working with the user
- The user may write in Hinglish, but **reply in simple English** (user asked on 2026-09-25). Use short lists and no long explanations.
- **Everything in the repo is English only**: UI text, error messages, docs, setup guides, READMEs, comments and commit messages.
- **Helpers (the user's rules, 5 Oct 2026):** the lead picks each helper's model and effort from the task (cheap model for simple work, mid for clear single-area changes, top for cross-cutting, security-sensitive or audit work) and stays token-efficient. A helper stopped by a safety filter is restarted on another model with a narrower, plain brief; one stopped by a usage limit is resumed after the reset. A continuous auditor checks finished work and keeps `docs/project/AUDIT.md`; weak work is redone with a stronger model or more effort. Every user request goes into `docs/project/REQUESTS.md`. Details: `docs/project/COORDINATION.md`.
- **Several working sessions and their helper agents may work at the same time.** Every session and every helper reads **`docs/project/COORDINATION.md`** first, takes its live lock before any live step, claims shared files there before editing, and adds a log line when done (rules at the top of that file).
- **Project documents live in `docs/project/`**: OVERVIEW, PHASES, PROGRESS, DECISIONS and REPO-MAP.
  - Start a new session with `graphify-out/STATUS.md`; open PROGRESS ("Right now", "Next steps") or the other big docs only for the section you need.
  - **After each batch of work** (not after every small edit; user, 6 Oct 2026), update them before committing:
    - PROGRESS: status, next steps, a dated log line
    - PHASES: if a phase's status changed
    - DECISIONS: if a real choice was made
    - REPO-MAP: if the layout changed
  - Then commit and push.
- Commit messages: plain human language, and never mention Claude, including a co-author line. Push to the private repo `white-venom/orbit` after every commit.
- **Commit identity:** every commit is made as `white-venom <kansalsujeetdps@gmail.com>`, the GitHub owner (set in the repo config, shared by all worktrees). Never use another account's email (user, 6 Oct 2026).
- **Queue, don't jump (user, 6 Oct 2026):** an ask that arrives while a task is running goes to the end of the numbered queue in `docs/project/REQUESTS.md` ("Queue"), with a one-line reply ("queued as #N"). The running task finishes first. Start a new ask at once only when the user says "now" or "urgent". Plain questions are answered straight away. After each task, take the top queue item.
- **Head panel (progress board):** `Desktop\Orbit-Progress.html` updates by itself every 2 minutes from the project docs, git and the live health check (task "Orbit head panel", user 14 Oct 2026). Sessions don't edit it; keeping the docs current is enough. **Before taking the next item, read `C:\Users\SUJEET\Documents\Orbit-Progress\panel.json`**: the user's notebook (issues, features, questions), their ticks and their queue order. Answers can go there (format in that folder's `README.md`).
- **Token use (user, 6 Oct 2026):** one job per session (start a fresh session for a new job); 1–2 sessions at a time; helper briefs name only the files the helper needs. **Model choice (user, 7 Oct 2026):** the best model for each task, not the cheapest by default and not more than the task needs (top model for cross-cutting, security-sensitive or audit work).
- **Status first (user, 14 Oct 2026: "save the tokens of reading everything again"):** read **`graphify-out/STATUS.md`** (also `C:\Users\SUJEET\Documents\Orbit-Progress\STATUS.md`; ~10 KB, rewritten every 2 minutes from the docs, git, the live health check and the user's panel.json): live version, live lock, branches not on main, the queue in the user's order with their ticks, the user's open notes, what waits on them, before-rollout and requirement counts, the latest log lines and commits. Open the big docs (PROGRESS, REQUESTS, COORDINATION, DECISIONS, about 300 KB together) only for the section you need, when STATUS.md lacks something, or when stuck. Never re-read a whole chat or whole docs to "catch up". Helper briefs say the same.
- **One open list (user, 22 Oct 2026: "where do we end up half baked?"):** every open item lives in **`docs/project/OPEN-ITEMS.md`**, with its effort, who does it, what blocks it, and its keys (BR-, REQ-, Q-, REQT-, LIVE-). Any to-do list for the user comes from there alone, never from one or two docs. A newly open item gets its row in the same commit. Run `infra\tools\Test-OrbitOpenItems.ps1` before giving a list or writing a handoff.
- **Code map first (user, 12 Oct 2026: "use graphify always to save tokens"):** before reading or searching code, ask the code map: `& "$env:APPDATA\Python\Python312\Scripts\graphify.exe" query "<question>"` (also `explain "<name>"`, `path "A" "B"`; map in `graphify-out/`, gitignored). Read only the files it points to. Git hooks refresh the map after each commit; after big edits without a commit, run `graphify update .` (local, no AI cost). Helpers get the same instruction.
- Relate every answer to the dashboard. Keep side topics (security etc.) to one line. The user dislikes tangents.
- Never answer "not possible". Say how it will be done, what the issue is, and the workaround.
- Don't start building until the user says "start".
- The user leaves technical "how" decisions to Claude ("tum dekho vo kya kaise karna hai"). Decide, then tell them briefly.

## Environment
- **Business: a share-market (stock broking) firm** (confirmed 2026-09-25).
  - Head office plus **4–5 branch offices**.
  - **Exchange leased lines:** NSE, BSE and MCX, **two lines each (Tata + Airtel) = 6 exchange lines**. The user has their IPs. These are exchange connectivity lines, not internet lines, so there's no "outside" check. What matters is latency, packet loss and uptime during market hours.
  - **Exchange line gateways (given 2026-09-28): 5 lines, not 6.**
    - 192.168.22.1: NSE ShareIndia, Airtel
    - 192.168.28.1: NSE ShareIndia, Tata
    - 192.168.10.1: BSE colo (single line, no pair)
    - 192.168.71.1: CNB Finwiz, Airtel
    - 192.168.75.1: CNB Finwiz, Tata (confirmed)
    - "Share India" and "CNB Finwiz Pvt Ltd" are trading-member brokers. CNB Finwiz is an NSE, BSE and MCX member (NSE 11893, BSE 178, MCX 57240). So these are **lines to the brokers' trading networks**, grouped by member, each with an Airtel + Tata pair (BSE colo is a single line).
    - None of them answers ping from the host (192.168.5.67 via 192.168.5.1). They must be checked by an agent on a PC or server that sits on the trading network. One of the user's test PCs is a **trader PC**, and it will be the line checker.
  - **Believed path (not confirmed):** exchange line → network switch → PCs and rack servers. Orbit should reveal the real topology from agent IPs/gateways and switch MAC tables.
  - **Head-office server room:** rack servers. Branch PCs and some individual PCs work on them over RDP.
  - **Device kinds:**
    - rack RDP servers
    - "shared PCs": Windows Server desktops used by several people, e.g. `WIN-OBU4J742GQC` with 3 users; not RDP servers
    - normal PCs
    - branch PCs that work on the rack servers
  - A trading LAN without internet is normal here (192.168.72.x has no gateway), so "LAN only" must not be flagged there.
  - A trading-app watch (is ODIN/NEST etc. running during market hours) goes in the **last phase**.
- A head office divided into rooms, plus branch offices.
- About 150 Windows PCs and 20 Windows RDP servers. The RDP servers are at the head office.
- Branch PCs use the head office RDP servers through Remote Desktop Connection (mstsc).
- 3 lease lines with 5 static IPs each (15 public IPs), plus broadband connections.
- 4 firewalls, a mix of FortiGate 40F and Sophos. The count of each and the Sophos model are still unknown.
  - If the Sophos is SG / UTM 9, it has been end of life since 2026-06-30 and should be replaced.
- Managed and unmanaged network switches.

## Hosting (decided 2026-09-24)
**Now: this PC.** The user chose to run Orbit here and move it only if it gets slow.
- `WIN-OBU4J742GQC`: Windows Server 2022 Standard, i5-14600K (14 cores / 20 threads, VT on), 32 GB RAM, C: 244 GB (182 free), E: 222 GB (141 free), WORKGROUP.
- It is **also an RDP server in use** (administrator, pankaj, sujeet were logged in). Keep VM RAM modest and do reboots/network changes after office hours.
- Tools: Python 3.12; portable Git, Node.js 24 and GitHub CLI in `C:\Users\SUJEET\tools` (prefix `$env:Path` in each shell call). No Docker on Windows (not needed).
- Board: Gigabyte B760M H, BIOS F7 (Dec 2023). 2 Realtek 1 GbE NICs, both up.

- NICs are on **two different LANs**, both with fixed IPs: `Ethernet` 192.168.5.67/24 (Private, has internet) and `Ethernet 2` 192.168.72.67/24 (Public profile, LAN only). Neither NIC is free.
- The user's account `sujeet` is a **standard user** (Users + Remote Desktop Users), not an admin. The admins are non-coders. An admin password can be had, but keep admin use to a minimum.
- Windows Firewall was on for all profiles in planning (2026-09-24), but the live QA on 2026-10-04 found it **off** on this host. Keep the Orbit inbound rules anyway, so nothing breaks if someone turns it back on. WSL isn't installed. There's no VMware, Docker, or system-wide PostgreSQL or Node (VirtualBox 7.2.20 was installed by the admin step on 2026-09-25; Node is the portable one under Tools).
- This is a powerful PC, so it's handed to heavy users. **Never do anything that risks a reboot, a boot failure or a network drop for them.**

**Networks (checked 2026-09-24):** the office has many subnets and IP ranges. Bringing them together in one view is the point of the dashboard. This PC is just one member on 2 of them; no PCs hang off it.
- `Ethernet` 192.168.5.67 uses gateway **192.168.5.1**, probably a firewall. All other subnets are reached through it, and it's the default route.
- `Ethernet 2` 192.168.72.67 has no gateway, so it only reaches 192.168.72.x directly. RDP users come in on both (e.g. 192.168.72.5 and 192.168.5.68).
- DNS is 8.8.8.8 / 4.2.2.2, so there's no internal DNS server (another hint there's no AD).
- **How every subnet reaches Orbit:**
  - Agents only connect *out* to this PC's IP.
  - Routing between subnets already happens at the firewalls. Add one allow rule per firewall: agent subnets → 192.168.5.67, TCP 8443 + 10051. This goes in the same firewall-prep step as the SNMP/API accounts.
  - 192.168.72.x agents use 192.168.72.67 directly.
  - The Orbit installer detects its subnet and writes the right address for `orbit` into the PC's hosts file.
  - Zabbix `ServerActive` can list both host IPs with `;` for failover.
- A subnet with no route at all: add a port-forward or VPN on its firewall, or run a Zabbix proxy / relay inside it.
- The full subnet list comes **automatically** from the firewall APIs (interfaces + routes). Orbit shows every network, even if nobody knows the list.
- The Windows Firewall rules must cover the **Public** profile too, because `Ethernet 2` is on Public.

**Constraints from the user (2026-09-24):** no boot-failure risk (no one can fix it at the console), **no BIOS changes**, and as little admin use as possible.

**Decision: no Hyper-V. Use VirtualBox (headless) on this PC.**
- Hyper-V was dropped. On Server 2022 with a P/E-core CPU, many reports say the host won't boot after the role is added, and recovery needs WinRE or BIOS at the console.
- VirtualBox uses VT-x only while a VM runs. It never starts a hypervisor at boot, so it has no boot-loader or reboot risk. It installs without a reboot.
- Install it **without the bridged and host-only network drivers**, so the NICs aren't rebound and RDP users see no drop.
  - The VM uses NAT with port forwarding. Host ports 8443, 10051 and 514/udp go to the VM (host 443 is taken by IIS: RD Web Access / RD Gateway, don't touch it), so agents reach Orbit at the host's IPs on both LANs.
- The VM gets fixed RAM (`orbit-test` 8 GB, `orbit-live` 10 GB later). Store it on `E:\Orbit-VM\`.
- VirtualBox base is GPLv3 and free. Don't install the Extension Pack (PUEL licence).
- The performance note on hybrid CPUs: turn off power throttling for `VBoxHeadless.exe`, or Windows schedules it on the E-cores.

**One-time admin step:** about 10 minutes, no reboot, and users aren't affected. Claude writes one script and an admin runs it once. It:
1. installs VirtualBox (app only, no network drivers)
2. adds Windows Firewall inbound rules for the forwarded ports
3. creates a local service account `orbitsvc` and an "at startup" scheduled task that starts the VM headless, so Orbit runs after a reboot without anyone logging in
4. turns off power throttling for VBoxHeadless

Everything after that (VM, Ubuntu, Docker, the code) runs as a normal user or inside the VM, with no admin.
- Zero-admin fallback was looked at and not chosen. The default `http://+:80/Temporary_Listen_Addresses/` http.sys reservation plus the IIS port 80 firewall rule would let a user process receive traffic. But it doesn't start after a reboot, it's HTTP only, and MeshCentral can't use it.
- If VirtualBox ever misbehaves, the fallback is a native Windows stack with no drivers: Orbit (FastAPI) + portable PostgreSQL + MeshCentral (Node) as services, with our own Orbit agent instead of Zabbix. It costs about 1–2 more weeks in phase 1.

**CPU risk (can't be fixed, since there's no BIOS change):** the i5-14600K is on Intel's Vmin-shift instability list. The running microcode is 0x11D, and the fix (0x12F+) ships only in the BIOS. Windows doesn't deliver it.
- Mitigation: Orbit watches this host for WHEA errors and crashes (early warning).
- The VM is backed up every night to another machine, so it can be restored elsewhere in about an hour.
- Intel's extended warranty (5 years) covers a degraded CPU.
- Tell the PC's owner once. Don't raise it again.

**Feature checks from research:**
- Screenshots: MeshCentral has no screenshot API (GitHub issue #6884, closed as a duplicate of #2289). The **Orbit session helper** (already planned for idle time) takes the screenshot and uploads it. This also gives one screenshot per RDP session. *As built (2026-09-30): one SYSTEM job through MeshCentral captures each signed-in session instead, so no agent update was needed (DECISIONS 2026-09-30).*
- RDP sessions with CLIENTNAME: proven with Zabbix Agent 2 and the WTS API (e.g. the `rrrmib/zabbix-rds-active` template for Zabbix 7.0).
- Use **Zabbix 7.0 LTS**: full support until 2027-06-30, security fixes until 2029-06-30. 8.0 LTS isn't out yet.

**Setup on this PC:**
- VM `orbit-test`: Ubuntu Server 24.04, 4 vCPU, 6 GB RAM (free RAM was ~10 GB), 100 GB disk. It currently runs as the live system (listed in `docs/project/BEFORE-ROLLOUT.md`).
- VM `orbit-live`: create it at the department rollout stage. 6 vCPU, 10 GB RAM, 150 GB disk.
  - Only one VM can own the forwarded ports at a time. Test uses other host ports, or runs only while live is off.
- Inside each VM: Docker Compose runs Zabbix, MeshCentral, PostgreSQL, the Orbit app, Caddy and later n8n.
- Why a VM and not WSL2 or Docker on Windows:
  - Docker Desktop isn't supported on Windows Server.
  - WSL2 needs the Windows hypervisor, which brings back the boot risk.
  - The Zabbix server runs only on Linux.
  - A VM can be moved to another machine in one piece.

**Later: move to the Xeon server** (its OS is Windows; edition unknown).
- Export the VM as an OVA, then import it on the Xeon (VirtualBox, Hyper-V or Proxmox all take it).
- Agents point to a **name** (`orbit` in each PC's hosts file, or in the firewall's DNS), not a raw IP.
- When moving, push the new address to all agents with one MeshCentral script. No reinstall.
- When to move: Zabbix monitors this PC too. If its CPU or RAM stays above ~80% or RDP users complain, move.

## Requirements (final list from the user, all confirmed 2026-09-24)
1. Number of systems up
2. Number of RDP servers up
3. Number of users/systems connected to each RDP server
4. Network usage of every PC
5. Hardware and software configuration of each PC and server
6. Device type: PC, server, or RDP-connected PC
7. One-click remote connect to any PC, server or RDP-connected PC
8. All IPs on each PC or server
9. Connections on each RDP server, live and history
10. Firewall stats
11. Real internet status. Being on the LAN does not mean having internet.
12. Open ports on each PC or server
13. Uptime and last-used time
14. Devices add themselves automatically when they join the network, plus manual add/remove
15. 2 super admins, who create staff accounts with a designation and admin-selected limited rights
16. Full remote access to a PC from the dashboard
17. Screenshot button to see what is on a PC's screen
18. Grouping by Branch → Room → PC
19. Which PC in which room of which branch is running which software on the head office RDP servers
20. Network switches and broadband connections included
21. Restart and shutdown
22. Hardware change alert (RAM or disk removed)
23. New software install alert (AnyDesk, TeamViewer, torrent, games)
24. Login history: who logged in on which PC and when
25. Windows Update and antivirus status
26. Monthly lease line uptime report
27. Block USB, downloads and copy-paste, "and other things". Ask which other blocks before phase 3.
28. Extras from the chat, also confirmed ("sab krne hain"): alerts by Telegram/email/WhatsApp, bulk software install and scripts, scheduled shutdown and wake-on-LAN, disk health warnings

## Architecture (agreed)
- **Host:** see Hosting above. VirtualBox VMs with Ubuntu Server 24.04, run with Docker Compose.
- **Zabbix:** server, Agent 2 on Windows machines, and auto-registration. Handles monitoring, ping, SNMP and alerts.
- **MeshCentral:** remote desktop, terminal, files, power actions, screenshots and scripts. Called through its API.
- **Orbit app:**
  - Python FastAPI backend, React frontend and PostgreSQL
  - Caddy for HTTPS
  - The app is the single user interface on top of Zabbix and MeshCentral
- **Outside line check (decided 2026-09-25):** no cloud server.
  - One **branch PC** (the branch has its own broadband) runs the Orbit agent with an extra "outside checker" collector.
  - The collector pings the 15 head-office static IPs and TCP-tests their open services, then reports through the normal agent connection.
  - It's not needed for the Phase 1 demo.
  - `infra/probe/` (a passive Zabbix proxy on a VPS) is kept only as an optional fallback.
- **Firewall connectors:** one per brand, with the same buttons in the UI (block IP, toggle rule, reboot, back up config).
  - FortiGate: FortiOS REST API with an API token
  - Sophos: SFOS XML API at `/webconsole/APIController`, using the official Python SDK `sophos/sophos-firewall-sdk`
  - Both brands also use SNMPv3 and syslog
- **Access:** only from the office LAN or VPN, with an audit log of every action. 2-step verification (TOTP) is **optional and for super admins only**; staff don't see it (decided 2026-09-25).

## Design decisions
- **Device identity:** `device_key`, never the IP address. It is the first real value of BIOS serial → system UUID → baseboard serial → first physical NIC MAC, and the agent's `orbit.inventory` sends it. Cheap boards (like this Gigabyte PC) report the BIOS serial as "Default string", which is why the BIOS serial alone isn't enough.
- **New devices:** a device with the agent lands in a **Pending** list. An admin approves it and assigns a group.
  - Devices without an agent are found by a network scan and appear as "Unknown device".
- **Hierarchy:** Branch → Room → Device. Devices get placed by a naming rule (e.g. `BR1-R2-PC05`), by IP range, or by CSV import.
- **RDP session view:** needs agents on the RDP servers only.
  - Each session gives the client PC name (CLIENTNAME) and IP, which are matched to a branch and room.
  - The view also lists the processes running in each session.
- **Internet status:** the agent checks and reports one of 3 states: Offline, LAN only, or Internet OK.
- **Remote access:**
  - PCs use MeshCentral, because RDP to a client PC logs off the person sitting at it.
  - Servers get an "Open RDP" button.
- **Last used:** a small helper runs in the user's session to read keyboard/mouse idle time. The service alone cannot read it.
- **Unmanaged switches:** if all PCs in one room go offline together, show a "Room switch down?" alert.
- **Agents:** they only connect outward, so no inbound ports are needed on PCs.
- **Rollout:** one Orbit installer that sets up both agents. It can be deployed through Group Policy, a remote push script, or a manual double-click.
- **Change detection (req 22–25):** Zabbix collects the data from phase 1 (hardware inventory, installed software list, logon events 4624/4634, Windows Update and Defender/antivirus state). The views come in phase 2. The alerts go out in phase 5.

## Ports
| From → To | Port |
|---|---|
| PCs/servers → Orbit VM | TCP 10051 (Zabbix), TCP 8443 (MeshCentral) |
| Orbit VM → firewalls | UDP 161 (SNMP), TCP 443 (API) |
| Firewalls → Orbit VM | UDP 514 (syslog) |
| Admin browser (LAN/VPN) → Orbit VM | TCP 8443 (`https://orbit:8443`) |

## Build phases
The user agreed to this plan on 2026-09-24 and is committing it to their head/boss. Each phase ends with a demo. Keep each phase to its scope and timeline, and finish one phase before starting the next.

| Phase | Scope | Rough time |
|---|---|---|
| 1 | Monitoring: VirtualBox + VM setup on this PC, Zabbix, agents, lines, firewalls, read-only dashboard (up/down counts, RDP sessions, line and firewall stats). The agents also start collecting data for req 22–25. | 3–4 weeks |
| 2 | Control: remote access, screenshots, restart/shutdown/wake-on-LAN, scheduled shutdown, bulk install/scripts, staff roles and permissions, audit log. Views for login history, Windows Update/antivirus status and disk health. | 3–4 weeks (may need +1 week for the added items) |
| 3 | Restrictions: USB, downloads, copy-paste (RDP clipboard reliable; in-PC copy-paste is weak) and the other blocks per group, with a compliance view | 2–3 weeks |
| 4 | Firewall control | 2 weeks |
| 5 | n8n automations: alerts to Telegram/WhatsApp/email with escalation to admin 2, hardware-change and new-software alerts, auto email to the ISP when a line is down, daily reports and the monthly lease line report, nightly firewall config backups, Google Sheets inventory sync | 1–2 weeks |

**Change (user, 2026-10-06):** Phase 4 (firewall control) moved up to run now, alongside Phase 3. Added to it: a read-only firewall panel (IPs, port-forwards, open ports), a "Publish a server" action, and PCs on other networks reaching Orbit through one port-forward per office firewall instead of a step per PC (`docs/project/PHASES.md` "Phase 4 moved up", `PHASE4-PLAN.md`).

n8n runs as one more container on the Orbit server. Orbit and Zabbix send it events by webhook. n8n handles automations **only**. Monitoring, control, screenshots and firewall actions stay in the Orbit backend, and Orbit must keep working if n8n is down.

Phases 1–4 take about 3 months, and about 3–3.5 months with phase 5. It depends on how much time the user can give and how quickly server and firewall access is available. Zabbix and MeshCentral work on their own as soon as the server is set up, so they are the fallback while the dashboard is being built.

Build steps:
- Test first on the test VM with 2–3 PCs.
- Then roll out to one department.
- Then roll out to everyone.

## Open questions
- **Needed before phase 1:**
  - An admin to run the one-time setup script once (10 min, no reboot) (done 2026-09-25)
  - Login access to the firewalls (at least 192.168.5.1) for the allow rule, SNMP and the API account. The subnet list gets read from there.
- Is there an Active Directory domain? This PC is in WORKGROUP, which hints there is none.
- Are staff local admins on their PCs? If so, admin rights must be removed so they can't uninstall agents.
- How many firewalls are FortiGate and how many Sophos? Which Sophos model?
- Which lease line goes to which firewall?
- Branch to head office connection:
  - Is it a VPN, or RDP exposed on a static IP?
  - Branch agents need to reach the head office server.
  - Raise this briefly at setup time.
- Do branches have their own firewall? Static IP or broadband?
- Before phase 3: which blocks besides USB, downloads and copy-paste?
- Only when moving: the Xeon's Windows edition (Server / Pro / Home).
