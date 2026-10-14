# PCs on other networks (outside the office LAN)

A PC on another router, a branch line or a broadband connection can't reach the Orbit server at 192.168.5.67: that is a
private address behind the office firewall (lab check, 6 Oct 2026: a PC on 192.168.0.247 behind 192.168.0.1 →
192.168.2.1 → its ISP, public IP 103.163.63.199; Orbit Setup timed out on both Orbit addresses). Orbit already lists every
network by itself; only the route is missing. It is fixed **once at the office**, with **one** forwarded port: the
**outside door** (request 71, built in-house on this server; the sheet for the firewall team is
`docs/setup/outside-door-safety.md`).

```
PC outside ──internet──► office firewall, public 115.241.72.138
                          TCP 8443 ──► 192.168.5.67:8444  the door guard (Orbit-DoorGuard.ps1, on the host)
                                         └─► 127.0.0.1:18444 ─(VM NAT)─► Caddy :8444, the door (per-PC certificates)
                                                └─► the backend's tunnel ─► Caddy :8445 (agent paths) / Zabbix :10051
```

- **One port.** Zabbix from outside goes through the same door (in the PC's tunnel), so 10051 is not forwarded.
- **Outgoing traffic is allowed on every normal router**, so nothing changes on the other routers or the PCs' networks.
- **Orbit Setup finds it by itself.** It tries 192.168.5.67 and 192.168.72.67 first, then the built-in public address
  (`agent\installer\orbit-public-address.txt`). Nobody types an address. A PC in the office never uses it.

## How a PC outside connects
1. **Orbit Setup** (or the installer) reaches the door without a certificate: only the health check, Orbit Setup's
   calls (an install code is needed) and the door certificate request answer there. The installer writes the address
   that answered into the hosts file and keeps the public address in `installed.json` (`public_ip`).
2. **The door client** (`agent\updater\OrbitDoor.ps1`, task "Orbit Door", SYSTEM, every 5 minutes when not running): in
   the office it ends at once. Outside it makes a key in the machine store (not exportable), sends a certificate request
   with the PC's update identity, and Orbit signs it when:
   - the PC is approved (everything goes through), or waits on Pending, or
   - it enrolled with an install code in the last 14 days (Orbit doesn't list it yet): then **only its monitoring data**
     passes (Zabbix), which is how it shows up on Pending. After approval: everything.
3. **The relay**: the door client listens on 127.0.0.1:8443 and 127.0.0.1:10051 and points the Orbit names (`orbit`,
   `mesh.orbit`, ...) at 127.0.0.1. Every connection an Orbit program opens (updater, Orbit Live, tray, screenshots,
   software downloads, the MeshCentral agent, the Zabbix agent) goes in its own tunnel: TLS to the public address with
   the PC's certificate, then a WebSocket to `/api/door/tunnel?to=web|zabbix`. The programs' own TLS (pinned as in the
   office) and Zabbix's own encryption run inside, unchanged. Nothing else on the PC changes.
4. **Back in the office**, the door client sees an office address answer as Orbit and points the names there again.
   A laptop installed in the office does the opposite when it leaves (it asks for its certificate then).

The certificate lasts 90 days; the PC renews it 30 days before the end. When Orbit refuses it (revoked, unknown after a
restore) the PC drops it and asks again; while revoked, Orbit says no until a super admin clicks "Allow again".

## What the door answers (Caddyfile, port 8444)
| Without a certificate | With the PC's certificate | Never |
|---|---|---|
| `/api/health`; Orbit Setup's `/api/setup/info`, `/package`, `/enroll`; `/api/door/certificate` | `/api/door/tunnel` (the backend checks the certificate again: Orbit's, not revoked, PC not retired) | the dashboard and its API, `/api/agent/` directly, MeshCentral's and Zabbix's web UI, any other name than `orbit` |

The guard's block-list question (`/api/door/guard`) passes only from this host. Behind the tunnel, Caddy's inside-only
port 8445 passes the same agent paths as the office (`/api/agent/*`, Setup's calls, MeshCentral's `/agent.ashx` and
`/meshrelay.ashx`), never the dashboard. Checks: `infra\caddy\Test-OutsideEntrance.ps1` (real Caddy, stand-ins),
`backend/tests/test_outside_entrance.py` (the lists against the backend's routes), `backend/tests/test_door.py`,
`infra\host\tests\Test-OrbitDoorGuard.ps1`, `agent\tests\Test-Door.ps1` and `infra\tests\Test-OutsideDoorEndToEnd.ps1`
(the whole chain on this PC).

**Limits and blocks**: the guard caps connections per address (200 open, 600 new a minute) and in total (2,000).
20 refused attempts in 10 minutes block an address: 15 minutes, then 1 hour, 6 hours, 1 day, 7 days on repeats
(Firewalls page → Outside door: counts, blocked addresses, Unblock, the never-block list). Alerts: a daily summary of
refused attempts (info), each block (warning), a revoked PC trying again (critical).

## Check the public address first (with the firewall admin)
- **115.241.72.138 must be a static IP that ends on the FortiGate itself** (not behind an ISP router's NAT, not a
  broadband line with a changing address).
- **Port 8443 must be free on that IP:** not the FortiGate's own admin page (`admin-sport`) or SSL-VPN port. Orbit
  Setup only connects on 8443, so if it is taken there, use another of the office's static IPs (and put that one in
  `agent\installer\orbit-public-address.txt`).
- If the WAN port is an **SD-WAN member**, the policy's incoming interface is the SD-WAN zone.

## Before the port-forward opens (security, must be done)
1. **The test admin password replaced, and 2-step login on** for both super admins and in MeshCentral
   (`BEFORE-ROLLOUT.md`, security review C3). The dashboard isn't reachable from outside, but this is the last line.
2. **Install codes stay ON** (Admin → Install codes): without a code nobody outside gets even a monitoring-only
   certificate.
3. Recommended: Zabbix `psk-only` (`infra\host\Set-OrbitZabbixPsk.ps1 -Mode psk-only`) and the key change after the
   backup-folder exposure (security review C1).

## Steps to go live (in order)
| # | Step | Who |
|---|---|---|
| 0 | The suites pass on the commit (above) | Build |
| 1 | Deploy: `infra\host\Update-OrbitVM.ps1 -Ref <commit>`. The `door-ca` job makes the door CA (volume `orbit-door-ca`, in the nightly backup); Caddy is re-created (office dashboard and MeshCentral connections drop for a few seconds): **after market hours** | Ops, with the live lock and the user's OK |
| 2 | Copy `infra\host\Orbit-VMControl.ps1`, `OrbitVM.Common.ps1` and `Orbit-DoorGuard.ps1` to `E:\Orbit-VM\bin`, and the Orbit root CA (`/opt/orbit/orbit-root-ca.crt`, also `agent\installer\bin\orbit-root-ca.crt`) to `E:\Orbit-VM\control\orbit-root-ca.crt` (the guard checks Orbit's certificate with it) | Operator (no admin) |
| 3 | `infra\host\Invoke-OrbitVMControl.ps1 -Action door-on -Name orbit-test -PortSet Main`: the VM's rule "outside" moves to 127.0.0.1:18444 (no VM restart) and the door guard opens 8444. Check: `infra\host\Test-OrbitDoor.ps1` → all PASS | Operator (no admin) |
| 4 | Restart-proof: the watchdog task ("\Orbit\Orbit VM autostart") keeps the guard running and starts it after a host restart, from its next start with the new `Orbit-VMControl.ps1` (the next host restart, or an admin ends and runs that task once: the VM keeps running). Until then the guard started in step 3 runs on its own | Admin (optional) |
| 5 | Windows Firewall rules: `infra\host\Setup-OrbitHost.ps1 -FirewallOnly` (admin; removes the old "Zabbix agents on other networks" rule; the host firewall is off today, so this only keeps it working if someone turns it on) | An admin |
| 6 | Agent release with `updater\OrbitDoor.ps1` (and the installer's "Orbit Door" task), then Orbit Setup with the public address: `infra\tools\New-OrbitSetupExe.ps1 -Upload`, the installer zip and the release as usual (guide 07), `Publish-OrbitSetupSite.ps1` | Ops |
| 7 | The port-forward (`docs/setup/outside-door-safety.md`): **public 8443 → 192.168.5.67:8444, TCP, nothing else** | The firewall admin |
| 8 | From a PC outside: `infra\tools\Test-OrbitDoorFromOutside.ps1 -PublicAddress 115.241.72.138` → all PASS | Ops / user |
| 9 | On the outside PC: Orbit Setup → "Found the Orbit server at 115.241.72.138:8443" → install code, details → Pending (within a few minutes, through the door) → approve | User / IT |

## What works for a PC on another network
Monitoring, RDP sessions, Remote (desktop, terminal, files), screenshots, restart/shutdown, scripts, software installs,
messages, Windows updates, agent updates and the tray work as in the office. Limits:
- **Wake-on-LAN** needs another Orbit PC on the same network (as in the office).
- **MeshCentral's own agent updates** download from `/meshagents`, which is not passed: such a PC updates its
  MeshCentral agent with the next Orbit installer (or when it is in the office).
- Windows only for now: the Linux agent has no door client yet (a Linux PC outside needs a VPN).

## Undo
- The firewall admin removes the port-forward: outside PCs go offline in Orbit, office PCs are untouched.
- On the server: `infra\host\Invoke-OrbitVMControl.ps1 -Action door-off` stops the guard and closes 8444 (it stays
  closed after restarts until `door-on`). Check: `-Action door-status`.
- A single PC: Revoke on its page (Overview → Outside door).
- To build an Orbit Setup for the office only: `New-OrbitSetupExe.ps1 -PublicAddress none`, or leave only comments in
  `orbit-public-address.txt`.
