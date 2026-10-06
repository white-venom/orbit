# PCs on other networks (outside the office LAN)

A PC on another router, a branch line or a broadband connection can't reach the Orbit server at 192.168.5.67: that is a
private address behind the office firewall (lab check, 6 Oct 2026: a PC on 192.168.0.247 behind 192.168.0.1 →
192.168.2.1 → its ISP, public IP 103.163.63.199; Orbit Setup timed out on both Orbit addresses). Orbit already lists every
network by itself; only the route is missing. It is fixed **once at the office**, not on each PC.

```
PC on another network ──internet──►  office firewall, public 115.241.72.138
                                          TCP 8443  ──►  192.168.5.67:8444   Orbit's outside entrance (agents only)
                                          TCP 10051 ──►  192.168.5.67:10051  Zabbix (encrypted, PSK only)
```

- **Outgoing traffic is allowed on every normal router**, so nothing changes on the other routers or the PCs' networks.
- **Orbit Setup finds it by itself.** It tries 192.168.5.67 and 192.168.72.67 first, then the built-in public address
  (`agent\installer\orbit-public-address.txt`). Nobody types an address. A PC in the office never uses it.
- **The installer** writes whichever address answered into the PC's hosts file (`orbit`, `mesh.orbit`), so Zabbix,
  MeshCentral, the updater, the tray, screenshots and software installs all go the same way. Agent updates keep it.

## The outside entrance (what is reachable from outside)
Caddy listens on a second port, **8444** (host 8444 → VM 8444; 9444 on the Alt port set). It passes on only what the
Orbit programs on a PC call (`infra/caddy/Caddyfile`, the `:8444` sites):

| Reachable from outside | Never reachable from outside |
|---|---|
| `/api/health`; Orbit Setup's `/api/setup/info`, `/package`, `/enroll` (an install code is needed, and approval on Pending) | The dashboard pages, sign-in and every other `/api/...` route |
| Everything under `/api/agent/` (update check and files, report, tray details, screenshot upload with a one-time token, software download with a one-time token, policies) | `/api/setup/download-info`, `/api/setup/Orbit-Setup.exe`, the installer's 1-hour link |
| MeshCentral: `/agent.ashx` (the agent's connection, with its certificate check) and `/meshrelay.ashx` (remote sessions) | MeshCentral's web UI and `/meshagents` (agent downloads carry the group id); the Zabbix web UI |

Everything else answers "Orbit: this address is only for the Orbit programs on office PCs." (403). The VM's NAT shows
every client with one address, so the separate port is what tells "outside" apart. Checks:
`infra\caddy\Test-OutsideEntrance.ps1` (real Caddy, stand-in services) and `backend/tests/test_outside_entrance.py`
(the path list against the backend's routes: nothing that needs a signed-in user gets through).

Outside requests are marked by Caddy (`X-Orbit-Entrance: outside`, removed on the office site) and the backend counts
them in their own rate-limit buckets (`backend/app/entrance.py`), so a flood from the internet can't block the office
PCs' update checks or Orbit Setup runs. A browser on `https://<public IP>:8443` sends the IP as its host name, which
matches no site: it gets an empty page, never the dashboard.

## Check the public address first (with the firewall admin)
- **115.241.72.138 must be a static IP that ends on the FortiGate itself** (not behind an ISP router's NAT, not a
  broadband line with a changing address).
- **Port 8443 must be free on that IP:** not the FortiGate's own admin page (`admin-sport`) or SSL-VPN port. Orbit
  Setup only connects on 8443, so if it is taken there, use another of the office's static IPs (and put that one in
  `agent\installer\orbit-public-address.txt`).
- If the WAN port is an **SD-WAN member**, the policy's incoming interface is the SD-WAN zone.

## Before the port-forward opens (security, must be done)
1. **Zabbix `psk-only`** (`infra\host\Set-OrbitZabbixPsk.ps1 -Mode psk-only`), after this PC and the trader PC run an
   agent with the Zabbix key. With mode "both", anyone on the internet could send unencrypted data for a known host.
2. **The test admin password replaced, and 2-step login on** for both super admins and in MeshCentral
   (`BEFORE-ROLLOUT.md`, security review C3). The dashboard isn't reachable from outside, but this is the last line.
3. **Install codes stay ON** (Admin → Install codes), so a stranger can't even put a PC on Pending.
4. Recommended: the key change after the backup-folder exposure (security review C1) first, so no old key works.

## Steps to go live (in order)
| # | Step | Who |
|---|---|---|
| 0 | `infra\caddy\Test-OutsideEntrance.ps1` passes on the commit (it validates the Caddyfile in both certificate modes and checks every allowed and refused path with a real Caddy) | Build |
| 1 | Deploy the commit with the outside entrance: `infra\host\Update-OrbitVM.ps1 -Ref <commit>`. The new port recreates the Caddy container, so office dashboard and MeshCentral connections drop for a few seconds: **after market hours**. Nothing else changes for office PCs | Ops, with the live lock and the user's OK |
| 2 | Give the running VM the new port, no restart: copy `infra\host\OrbitVM.Common.ps1` and `Orbit-VMControl.ps1` to `E:\Orbit-VM\bin`, then `infra\host\Invoke-OrbitVMControl.ps1 -Action addports -Name orbit-test -PortSet Main` → "added … outside". Check: `Test-NetConnection 192.168.5.67 -Port 8444` → True | Operator (no admin) |
| 3 | Windows Firewall rules for 8444 and 10051 from any address: `infra\host\Setup-OrbitHost.ps1 -FirewallOnly` (admin PowerShell, about a minute, no restart). The host firewall is off today, so this keeps it working if someone turns it on | An admin |
| 4 | The port-forward on the office firewall (below) | The firewall admin |
| 5 | Check from a PC outside: `Test-NetConnection 115.241.72.138 -Port 8443` and `-Port 10051` → True; then, with the Orbit name (the entrance answers only to it): `curl.exe -sk --resolve orbit:8443:115.241.72.138 https://orbit:8443/api/health` → `{"status":"ok",…}`, and `curl.exe -sk --resolve orbit:8443:115.241.72.138 https://orbit:8443/` → "Orbit: this address is only for the Orbit programs on office PCs." A browser on `https://115.241.72.138:8443` shows an empty page: that is normal | Ops / user |
| 6 | New Orbit Setup with the public address: `infra\tools\New-OrbitSetupExe.ps1 -Upload` (it reads `orbit-public-address.txt` and prints "Public address for PCs on other networks: …"), the installer zip and the release as usual (guide 07), then `Publish-OrbitSetupSite.ps1` | Ops |
| 7 | On the outside PC: Orbit Setup → "Found the Orbit server at 115.241.72.138:8443" → install code, details → Pending → approve. One PC per network by hand; later the rest with "Install by IP" (a separate feature, not live yet) | User / IT |

## The port-forward (for the firewall admin)
**FortiGate (GUI):**
1. *Policy & Objects → Virtual IPs → Create New → Virtual IP:* name `orbit-pub-https`, interface = the WAN port that
   carries 115.241.72.138, external IP `115.241.72.138`, mapped IP `192.168.5.67`, **Port Forwarding** on, TCP,
   external port **8443**, map to port **8444**.
2. The same again: `orbit-pub-zabbix`, external port **10051** → map to port **10051**.
3. *Policy & Objects → Firewall Policy → Create New:* incoming = that WAN port, outgoing = the port facing
   192.168.5.x, source = the public IPs of the other lines where they are fixed (all only when they change),
   destination = the two virtual IPs, service = TCP
   **8444** and TCP **10051** (FortiOS checks the service after the translation, so the mapped ports), action ACCEPT,
   NAT off, log all sessions.

**FortiGate (CLI):**
```
config firewall vip
    edit "orbit-pub-https"
        set extintf "<WAN port>"
        set extip 115.241.72.138
        set mappedip "192.168.5.67"
        set portforward enable
        set extport 8443
        set mappedport 8444
    next
    edit "orbit-pub-zabbix"
        set extintf "<WAN port>"
        set extip 115.241.72.138
        set mappedip "192.168.5.67"
        set portforward enable
        set extport 10051
        set mappedport 10051
    next
end
config firewall service custom
    edit "orbit-outside"
        set tcp-portrange 8444 10051
    next
end
config firewall policy
    edit 0
        set name "outside-pcs-to-orbit"
        set srcintf "<WAN port>"
        set dstintf "<port facing 192.168.5.x>"
        set srcaddr "all"
        set dstaddr "orbit-pub-https" "orbit-pub-zabbix"
        set service "orbit-outside"
        set schedule "always"
        set action accept
        set nat disable
        set logtraffic all
    next
end
```
- Never forward 8443 to 192.168.5.67:**8443** (that is the full dashboard), never RDP (3389), never "all ports".
- **Sophos:** a DNAT rule (Rules and policies → NAT rules) with the same two translations, plus a firewall rule that
  allows the WAN zone to reach 192.168.5.67 on TCP 8444 and 10051.
- Later the dashboard's firewall control can create and remove this itself ("Publish a server",
  `docs/project/PHASE4-PLAN.md` §3.7).

## What works for a PC on another network
Monitoring, RDP sessions, Remote (desktop, terminal, files), screenshots, restart/shutdown, scripts, software installs,
messages, Windows updates, agent updates and the tray work as in the office. Limits:
- **Wake-on-LAN** needs another Orbit PC on the same network (as in the office).
- **MeshCentral's own agent updates** download from `/meshagents`, which stays closed from outside: such a PC updates
  its MeshCentral agent with the next Orbit installer (or when it is in the office).
- A PC that joined from outside and later moves into the office keeps the public address until its next agent update
  (the update picks the office address again, its own subnet first). Meanwhile it works when the firewall allows
  traffic from inside to its own public IP ("hairpin"); otherwise run Orbit Setup again there. The other way round, a
  laptop installed in the office switches to the public address at its first agent update outside.
- **Agent update packages** (`/api/agent/files`) can be downloaded from outside. They hold no secrets (they are
  signed; the Zabbix key is only in the installer zip, which needs an install code), and `New-OrbitAgentPackage.ps1`
  refuses `-IncludeMeshAgent` while a public address is set (the MeshCentral agent carries the group id).
- Browsers on `https://<public IP>:8443` get the 403 sentence; Orbit's dashboard stays office-only (or over a VPN).

## Undo
- The firewall admin removes the port-forward: outside PCs go offline in Orbit, office PCs are untouched.
- The port 8444 rule in the VM is harmless without the forward. To remove it anyway (operator, no admin, no restart):
  `infra\host\Invoke-OrbitVMControl.ps1 -Action delport -Name orbit-test -Rule outside`.
- To build an Orbit Setup for the office only: `New-OrbitSetupExe.ps1 -PublicAddress none`, or leave only comments in
  `orbit-public-address.txt`.
