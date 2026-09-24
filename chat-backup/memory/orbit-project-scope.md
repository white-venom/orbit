---
name: orbit-project-scope
description: "Orbit office network dashboard: environment size, agreed stack, dev/deploy setup, open questions (as of 2026-09-24)"
metadata:
  node_type: memory
  type: project
  originSessionId: eed52b7a-2762-4230-afc1-f51d4ace8a90
  modified: 2026-09-24T12:18:24.577Z
---

Orbit (renamed from FlashControl on 2026-09-24; the project folder on the old dev PC is still named FlashControl) = custom dashboard to monitor and control the user's office network. Planning only as of 2026-09-24; user said NOT to start building until they say so.

Environment: ~150 Windows PCs, 20 Windows RDP servers, 3 lease lines x 5 static IPs (15 public IPs), 4 firewalls: Fortinet FortiGate 40F + Sophos (count of each and Sophos model not yet known; if Sophos is SG/UTM 9 it is end-of-life since 2026-06-30). Integration: FortiOS REST API + SNMP; Sophos Firewall (SFOS) XML API at /webconsole/APIController + SNMP (official Python SDK: sophos/sophos-firewall-sdk).

Control wanted: restart, shutdown, block copy-paste, block downloads, similar restrictions (USB etc.).

Topology (added 2026-09-24): head office has rooms; head office RDP servers are used by branch office PCs. Must show which branch -> room -> PC is in which RDP session and what software it runs. Branch-to-HO link type unknown (VPN vs RDP exposed on static IP - flag if exposed).

Final requirement list (2026-09-24): counts up (systems, RDP servers, sessions per RDP server), per-PC network usage, hardware/config inventory, type (PC/server/RDP-client PC), one-click remote connect, all IPs per device, RDP connections per server, firewall stats, true internet status (LAN-only vs internet), open ports, uptime + last used, auto-add + manual add/remove, 2 super admins who create staff with designation + selectable rights, full remote access, screenshot button, Branch -> Room -> PC grouping. Also wants network switches and broadband connections in the dashboard (managed switches via SNMP; unmanaged inferred from PCs behind them; broadband like lease lines, via firewall WAN or router ping). User's stance: "not possible" is not an option; frame issues with workarounds. User writes Hinglish and wants simple lists, not complicated explanations.

Agreed approach: custom build on free open-source tools. Zabbix (monitoring, ping, SNMP), MeshCentral (restart/shutdown/wake/remote screen/scripts), external cloud probe for the 15 static IPs, custom Orbit UI (Python FastAPI + React + PostgreSQL). Firewalls: SNMP/syslog first, vendor API once brand known. Phases: 1 monitoring, 2 control, 3 restrictions, 4 firewall control.

Commitment (2026-09-24): user agreed to phase-wise delivery with a demo after each phase and is committing it to their head/boss. Rough times: P1 3-4 wks, P2 3-4 wks, P3 2-3 wks, P4 2 wks, P5 (n8n automations: alerts, ISP emails, reports, backups; automation only, never core control) 1-2 wks, about 3-3.5 months total. Protect phase scope and timeline.

Dev/deploy: write code on the user's dev PC (i5-6500, 8 GB RAM, 128 GB SSD, Python 3.12 + Node + Git, no Docker). Too small to run the full stack. Deploy to a separate dedicated Xeon server PC (not one of the RDP servers). User says it is capable; exact specs/OS not given. Plan: TEST VM + LIVE VM on the server, 2-3 test PCs first.

**Why:** hosting on-prem, VPN-only access, because the dashboard can reboot machines and change firewall rules.

**How to apply:** open questions still unanswered: Active Directory domain or not, are staff local admins, server OS / Hyper-V availability, how many FortiGate vs Sophos, Sophos model, which lease line goes to which firewall.
