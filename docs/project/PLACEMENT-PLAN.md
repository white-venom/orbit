# Orbit — PC placement, alerts, USB and the user's 5 Oct asks (plan)

*Research and plan by session orbit-41, 5 Oct 2026. Batch 1 was built on 6 Oct on branch `feature/alerts-placement` (agent 0.3.1, migrations 0020 + 0021; as-built choices in DECISIONS 2026-10-06). Batch 2 is next.*

## 1. Why this matters
Orbit's core job: every PC stays in the room it was assigned to, and is used only for its role. Example: a PC registered in Room 1 shows up in Room 2. The dashboard must say *"This PC belongs to Room 1 but is now in Room 2. Move it back or change its room."* Another example: a server-room PC being used as a trading PC.

## 2. How other tools do it (research summary)
- **Netdisco, SolarWinds UDT, ManageEngine OpUtils, PacketFence (NAC)** read the managed switches' MAC tables over SNMP (BRIDGE-MIB / Q-BRIDGE-MIB) and LLDP. They keep a port history per device and alert on "MAC moved to another port".
- None of them has a "belongs to Room 1" workflow. They only show ports. Orbit adds **expected room vs seen room**, with actions.
- All of them need managed switches. For rooms on unmanaged switches that share one subnet, there is no single exact signal. Orbit combines several signals instead (below).

## 3. Signals Orbit uses (strongest first)
| Signal | Accuracy | Unmanaged switch OK? | Needs |
|---|---|---|---|
| Switch port (SNMP MAC table / LLDP) | Exact port | No | SNMP read on managed switches |
| **Room IP range** (new: IPs per room) | Exact when rooms use their own ranges (static IPs) | Yes | Admin enters ranges per room |
| Network (subnet) tied to a room or branch | Exact for subnet-per-room | Yes | Network → room in Networks |
| **Monitor serial (EDID) as a desk anchor** | High: monitors stay on desks | Yes | Nothing (already collected) |
| Gateway MAC changed | Medium: segment changed | Yes | Nothing (ARP table already collected) |
| Neighbour PCs' rooms | Weak in shared subnets | Yes | Nothing |

**Role misuse (wrong job):** a PC not marked "Trading PC", in a room that isn't a trading room, that:
- has an address on a trading network, or
- sees an exchange-line gateway (192.168.22.1, 28.1, 10.1, 71.1, 75.1), or
- runs a trading app (ODIN, NEST, NOW, Omnesys, TradeX; the list is editable)

→ **critical alert "Used as a trading PC"**.

**Noise guards:**
- An alert needs 2 checks in a row.
- No status change while a PC is offline.
- "Allow for a while" (snooze, with a reason and an end time).

## 4. Batch 1 (built 6 Oct, agent 0.3.1)
1. **Placement**
   - Room IP ranges and a room kind (office / trading / server / other).
   - A placement check every 5 min that scores each room from the signals above.
   - A **Placement** page: chips first, then a short list, and details on click.
   - A Placement chip on each PC.
   - Actions: *Move it back · Change its room · Allow for a while · Accept new position*.
   - A placement history per PC.
   - No agent change is needed: it uses data Orbit already collects.
2. **Alerts tab**
   - An in-dashboard inbox with severity, open/acknowledged/resolved, a repeat count, mute, a link to the PC and a nav badge.
   - Every alert that Telegram/WhatsApp/email will send later (Phase 5) shows here first.
   - Sources: USB, placement, wrong role, server/RDP server down, exchange line down, firewall down, "room switch down?", disk health, antivirus off, risky software, Phase 3 blocks.
3. **USB and peripherals (accurate)**
   - A new agent check every 1 min.
   - Covers every USB device class: pen drive, USB HDD/SSD, card reader, phone, keyboard, mouse, printer, webcam, audio and network.
   - Each event has the name, vendor, serial, size, drive letter and user.
   - Plug **and** unplug events.

## 5. "PC off → plug a pen drive → PC on": how it is caught
Three layers, so nothing is missed:
1. **Windows logs keep the original time.**
   - The storage log (Partition/Diagnostic 1006) and the Plug and Play logs are read from a saved bookmark.
   - So even if Orbit was stopped, it reads what happened later.
2. **Before/after list.**
   - Orbit saves the list of plugged devices every minute.
   - A device that is there at boot but wasn't in the last list before shutdown is reported as **"Storage was plugged in while the PC was off — seen at boot 09:02"**.
   - The time window is shown: last seen before shutdown → boot.
3. **Windows' own device timestamps** (last arrival / last removal).
   - These catch a pen drive plugged in **and removed** while Orbit wasn't watching: "plugged and removed while Orbit wasn't watching".

Orbit also switches on the extra Windows logs once a day by itself (no Active Directory needed).

Honest limits (also shown in the UI):
- The exact plug time while the PC was off is unknown. Orbit shows a time window instead.
- A pen drive plugged in and removed while the PC stays off leaves no trace.
- Charge-only phones are often invisible.
- A local admin can clear logs, so staff must not be local admins. A "log cleared" alert comes later.

## 6. Next (batch 2, after batch 1 is committed; same rules)
| Item | Plan |
|---|---|
| **Live data (instant updates)** | Server → browser: one live stream (SSE) that tells the open page "PC X changed", and the page refreshes only that part. PC → server: urgent events (USB, sign-in, placement) go out right away over HTTPS 8443 with a per-PC token. No new ports. Zabbix keeps the regular metrics. |
| **Helper self-update** | The session helper compares its version with the installed agent at start and every 15 min. If they differ, it starts the existing signed updater (`schtasks /run`), which verifies and swaps the files. Then helpers and trays restart in every session (built in 0.3.0). The Linux agent gets the same updater: a root systemd timer with the same signed release check. |
| **Copy-paste report** | The session helper listens to the clipboard. For each copy it records time, user, app, type, size and a fingerprint. A text preview (first 100 characters) is **off by default**, and a super admin can switch it on. Files copied to a USB drive are recorded with name, size, time and user. Report page plus Excel. Covered by the install consent; the policy wording is updated. |
| **Routers and switches** | The SNMP switch data already exists. One card per switch/router: status, model, firmware, ports up, uplink load, error ports. Clicking one shows its ports with the PC behind each port. Unmanaged switches are shown as "inferred". |
| **UI rule everywhere** | Summary first (chips, one-line rows), details on click (dialog or expandable row), no sideways scroll. New pages follow it now. Existing pages get one pass after Phase 3 merges, because many helpers edit them today. |

## 7. Last phase (with alerts)
**Biometric machines over IP:**
- ZKTeco and its Indian brands (eSSL, Realtime, Identix) push punches to Orbit over HTTP (ADMS/"iclock", outbound from the machine, works for branches). The 4370 protocol is used as a backfill.
- Matrix COSEC and Hikvision through their APIs.
- Rules:
  - "signed in on a PC but no punch"
  - "PC used after punch-out"
  - "punch but PC not used"
- The rules need an employee ↔ Windows user list.

## 8. What Orbit needs from the user
- Room IP ranges and the room kind (Locations → each room), **or** which subnet belongs to which room (Networks).
- SNMP read access on the managed switches: an IP plus a community or v3 user. This gives exact port tracking.
- For rooms on unmanaged switches that share a subnet: either use fixed IP ranges per room (simplest), or one small managed switch per room.
- Trading app names if there are others besides ODIN / NEST / NOW / Omnesys / TradeX.
- Real-PC checks of the USB layers on Windows 10, 11 and Server 2022 (ops lab, after the commit).
