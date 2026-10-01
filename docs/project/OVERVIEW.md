# Orbit — overview

*Last updated: 2026-10-01*

## The idea
Orbit is one web dashboard to **see and control the whole office network** from a single screen:
- which PCs and servers are up
- who is working on which RDP server, from which branch and room
- trading lines, internet lines and firewalls
- security issues across the office
- remote help, screenshots, restarts, scripts and software installs on the PCs

**Status (2026-10-01):** Phase 1 (monitoring) and Phase 2 (control, with the Phase 2b additions) are built and live on the test VM. Restrictions (USB, downloads, copy-paste), firewall control and automations come in Phases 3–5 (`PHASES.md`).

It is built on proven free tools. **Zabbix** does the monitoring and **MeshCentral** does the remote control. Orbit's own app sits on top as the single screen, with its own logins, rights and audit log.

## The office
| Item | Details |
|---|---|
| Business | A share-market (stock broking) firm |
| Sites | Head office split into rooms, plus 4–5 branch offices |
| Machines | About 150 Windows PCs and 20 Windows RDP servers at head office, plus "shared PCs" (Windows Server desktops used by several people) |
| How branches work | Branch PCs use the head-office RDP servers through Remote Desktop (mstsc) |
| Trading lines | 5 lines to the trading members' networks (Share India and CNB Finwiz, each over Airtel + Tata, plus a single BSE colo line). Only a PC on the trading network can reach them, so such a PC checks them. |
| Internet | 3 lease lines with 5 static IPs each, plus broadband lines |
| Firewalls | 4 in total, a mix of FortiGate 40F and Sophos (how many of each, and the Sophos model, aren't known yet) |
| Network | Many subnets and IP ranges; a trading LAN without internet on purpose; managed and unmanaged switches |

## Who uses it
- **2 super admins** have every right and create staff accounts.
- **Staff** get a designation plus rights the admin picks (view only, remote, screenshot, restart…), limited to chosen branches or rooms.
- Every action is logged. Login uses a password; 2-step verification is optional, for super admins only. Control actions ask "Confirm it's you" first (own password, or a 2FA code for super admins).
- The person at a PC agrees once, when Orbit is installed, to remote help, screenshots, restarts and the data Orbit collects.

## How it fits together
```
 Admin browser (office LAN / VPN)  ──►  https://orbit:8443
                                           │
                    ┌──────────────────────▼──────────────────────┐
  Host PC           │  Orbit VM (Ubuntu, VirtualBox, headless)    │
  WIN-OBU4J742GQC   │   Caddy ─► Orbit dashboard + API (FastAPI)  │
  (Windows Server)  │   Zabbix 7.0 LTS · MeshCentral · PostgreSQL │
                    └──────▲──────────────▲───────────────▲───────┘
                           │ TCP 10051    │ TCP 8443      │ SNMP / API / syslog
          ┌────────────────┴──────────────┴──┐     ┌──────┴────────┐
          │ 150 PCs + 20 RDP servers          │     │ 4 firewalls,  │
          │ Orbit agent = Zabbix agent +      │     │ switches,     │
          │ MeshCentral agent + session helper│     │ lines         │
          │ + tray icon (Orbit Setup.exe)     │     │               │
          └───────────────────────────────────┘     └───────────────┘
   + one PC on the trading network pings the 5 trading-line gateways
   + one branch PC (own broadband) checks the 15 static IPs "from outside" (later)
```
- Agents only connect **out** to Orbit, so no ports are opened on the PCs.
- Devices are identified by `device_key` (BIOS serial → UUID → board serial → MAC), not by IP.
- A PC gets Orbit through **Orbit Setup** (an installer window: install code, PC details, consent), the installer zip, or a push script. New agent devices land in **Pending** until an admin approves them and assigns a room.
- Agents update themselves from the dashboard with packages signed on the host PC (Admin → Agent updates).

## Where it runs
- **Now:** on `WIN-OBU4J742GQC` (i5-14600K, 32 GB, Windows Server 2022). This PC is also a busy RDP server.
- **Later:** moves to the dedicated Xeon server if this PC gets slow. The VM is exported and imported, and the agents are re-pointed with one script.

## Tech stack
| Part | Technology |
|---|---|
| Dashboard | React + TypeScript + Vite + Tailwind, following the Orbit design system |
| API | Python FastAPI, SQLAlchemy, Alembic, PostgreSQL (SQLite in development) |
| Monitoring | Zabbix 7.0 LTS with Agent 2 and custom `orbit.*` PowerShell collectors |
| Remote control | MeshCentral, driven by the Orbit backend (Phase 2) |
| PC installer | Orbit Setup.exe + the tray app (C# for .NET Framework 4, built with Windows' own compiler); a public download page on Vercel |
| Hosting | VirtualBox VM running Ubuntu 24.04 with Docker Compose; Caddy for HTTPS |
| Automations | n8n (phase 5) |
