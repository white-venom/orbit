# Orbit – Zabbix 7.0 LTS notes

## Files
- `orbit-windows-template.yaml`: import it in Zabbix (*Data collection → Templates → Import*, or `infra\host\Import-OrbitZabbixTemplates.ps1`). It contains four templates in the group `Templates/Orbit`:
  - **Orbit Windows** (every PC and server): agent.ping, system.uptime, system.cpu.util, `vm.memory.size[pused]` (Windows agents have no vm.memory.util), network interface discovery (bits in/out) and the Orbit JSON keys ("5m / 1h" = asked every 5 minutes, stored only on change and at least every hour, *Discard unchanged with heartbeat*):

    | Key | Interval | Timeout | What |
    |---|---|---|---|
    | `orbit.inventory` | 5m / 1h | 15s | hardware + OS, BIOS serial, `device_key` (0.2.4: monitors, keyboards / mice, printers, cable or Wi-Fi) |
    | `orbit.ips` | 2m / 10m | 5s | all IPs, MACs, gateways |
    | `orbit.software` | 5m / 6h | 15s | installed programs |
    | `orbit.ports` | 5m / 10m | 10s | listening ports + process |
    | `orbit.internet` | 60s | 5s | plain text `internet_ok`, `lan_only` or `offline` (Character, not JSON) |
    | `orbit.idle` | 60s | 5s | last keyboard/mouse input (session helper) |
    | `orbit.users` | 60s | 10s | logged-in users with per-user CPU, RAM, I/O, GPU, TCP connections, top apps (+ dependent `orbit.users.count`) |
    | `orbit.security` | 5m / 1h | 15s | antivirus + Windows Update (0.2.4: BitLocker, local admins, screen lock, Windows Firewall) |
    | `orbit.logons` | 5m | 10s | new logon/logoff/failed/lock/unlock events |
    | `orbit.activity` | 5m | 10s | agent 0.2.4: today's work hours and app usage per user (session helper) |
    | `orbit.events` | 5m | 10s | agent 0.2.4: new USB drives, blue screens, app crashes / hangs |
    | `orbit.neighbors` | 15m | 10s | agent 0.2.4: the PC's ARP table, for network discovery |

    Import the template again (`infra\host\Import-OrbitZabbixTemplates.ps1`) after the PCs run an agent with new keys; on an older agent a new item turns "Not supported" until its retry (`docs/setup/07-agent-updates.md`).

    Triggers: *host unavailable* (no `agent.ping` data for `{$ORBIT.NODATA}` = 3m), *LAN only for 5 minutes*.
  - **Orbit RDP Server**: `orbit.sessions` (60s, timeout 10s, a JSON array) plus the dependent item `orbit.sessions.count` (`$.length()`). It is the same user list as `orbit.users`; the agent reuses the last `orbit.users` result, and the backend uses the item to recognise RDP servers.
  - **Orbit Outside Checker** (the one branch PC that checks the static IPs from outside): `orbit.outside` (2m, timeout 15s, a JSON object, 7d history) and the trigger *outside checker sent no data for `{$ORBIT.OUTSIDE.NODATA}`* (10m).
  - **Orbit Line Checker** (the PC on the trading network that pings the trading gateways; linked by the Orbit backend): `orbit.linecheck["{$ORBIT.LINE.TARGETS}"]` (30s) + per-IP discovery. See "Trading lines" below.
- `orbit-linux-template.yaml`: template **Orbit Linux** for Linux PCs and servers with the Orbit Linux agent (`agent/linux`): the same `orbit.*` keys, intervals and timeouts as "Orbit Windows" (without `orbit.activity` and `orbit.events`), `vm.memory.size[pused]`, and interface discovery by name (`net.if.in/out["{#IFNAME}"]`, e.g. `enp3s0`). Linked by auto-registration action 6 below. Shapes of the Linux-only security fields: `docs/api-contract.md` → "Linux devices".
- `orbit-sophos-sfos-snmp.yaml`: template **Orbit Sophos SFOS by SNMP** for the Sophos firewalls (Zabbix 7.0 has none). FortiGates use Zabbix's own **FortiGate by SNMP**. See "Firewalls" below.
- `orbit-switch-snmp.yaml`: template **Orbit Switch SNMP** for managed switches. See "Managed switches" below.
- Scripts: `zabbix-api-setup.py` (the first setup: templates, groups, auto-registration actions, the `orbit-api` user and token), `import-templates.py` (re-import + API rights; run by `infra\host\Import-OrbitZabbixTemplates.ps1`), `zabbix-psk-setup.py` (agent encryption; run by `infra\host\Set-OrbitZabbixPsk.ps1`).
- The `orbit.*` values except `orbit.internet` are JSON stored as Zabbix **text**. The Orbit backend reads them through the Zabbix API and parses them. The shapes are in `docs/zabbix-items.md`; keep the item descriptions in sync with the installer's UserParameters.
- The item timeouts matter: in Zabbix 7.0 the server sends each active item's timeout to the agent, and the global default is only 3s.

## Agent settings written by the Orbit installer (`zabbix_agent2.conf`)
Source: `agent/zabbix/zabbix_agent2.conf.template`, filled in by `agent/installer/Install-Orbit.ps1`.
```
Server=                                   # empty: no passive checks, the agent listens on no port at all
ServerActive=orbit:10051                  # "orbit" = hosts entry; test VM on the Alt port set: orbit:20051
HostnameItem=system.hostname              # = the computer name
HostMetadata=orbit;<role>;key=<device_key>        # role = pc | server | rdp_server
                                                  # outside checker: orbit;<role>;outside_checker;key=<device_key>
HostInterface=<the PC's IPv4 towards Orbit>       # REQUIRED, see "NAT" below
Timeout=10
DenyKey=system.run[*]  AllowKey=orbit.* ... DenyKey=*   # allow-list: only the keys the Orbit templates use
TLSConnect=psk / TLSAccept=psk / TLSPSKIdentity / TLSPSKFile # only when the installer zip has bin\orbit-zabbix.psk
```
- A new built-in key in a template (e.g. `vfs.fs.size`) must also get an `AllowKey=` line in the template file; `agent\tests\Test-AgentHardening.ps1` fails until it has one. Security review 2026-09-28: `docs/security-review.md`.
- The installer writes one hosts line per PC: `<IP> orbit mesh.orbit zabbix.orbit n8n.orbit  # orbit-agent`. The IP is 192.168.5.67 or 192.168.72.67: candidates on the PC's own subnet are tried first, and the first that answers on the Zabbix port wins.
- `ServerActive` has one entry only. Both host IPs lead to the same VM, and using the `orbit` name means a move to the Xeon needs only a hosts-file change. If the hosts file can't be written, the installer falls back to `<IP>:<port>`.
- `device_key` is `orbit.inventory.device_key` (BIOS serial → SMBIOS UUID → baseboard serial → NIC MAC), limited to `A-Z a-z 0-9 . _ : -`. It's there so an admin can match a Zabbix host to an Orbit device. The backend itself reads `device_key` from `orbit.inventory`.

### NAT: why `HostInterface` is required
VirtualBox NAT port forwarding rewrites the source address. Zabbix sees every agent, syslog packet and trap as coming from the NAT gateway (`10.254.2.2`, from `New-OrbitVM.ps1 -NatNetwork 10.254.2.0/24`). Without `HostInterface`, auto-registration would give every host that gateway IP. The installer writes the PC's own IPv4 that routes to the chosen Orbit IP (the address Windows would use as the source), falling back to the IP on the NIC with a default gateway. The Orbit backend also takes the IP list from `orbit.ips`, so a changed DHCP address is still shown correctly.

## Auto-registration actions (create them once, *Alerts → Actions → Autoregistration actions*)
They can't be exported inside a template, so create them by hand (or later through the API from the backend):

| # | Name | Condition (Host metadata) | Operations |
|---|---|---|---|
| 1 | Orbit – RDP servers | contains `orbit;rdp_server` | Add host · Add to host group `Orbit/Pending` · Link templates `Orbit Windows` + `Orbit RDP Server` · Set host inventory mode *Automatic* |
| 2 | Orbit – servers | contains `orbit;server` | Add host · group `Orbit/Pending` · link `Orbit Windows` · inventory *Automatic* |
| 3 | Orbit – PCs | contains `orbit;pc` | Add host · group `Orbit/Pending` · link `Orbit Windows` · inventory *Automatic* |
| 4 | Orbit – VM itself | contains `orbit;orbit_vm` | Add host · group `Orbit/Infrastructure` · link `Linux by Zabbix agent active` |
| 5 | Orbit – outside checker | contains `;outside_checker` | Add host · Link template `Orbit Outside Checker` |
| 6 | Orbit - Linux | contains `orbit;linux` | Add host · group `Orbit/Pending` · link `Orbit Linux` · inventory *Automatic* |

- Action 6 and the extra condition "does not contain `orbit;linux`" on actions 1-3 are made by `zabbix-api-setup.py` and by `import-templates.py` (`orbit_autoreg.py`), so a running system gets them with the next template import. Linux metadata is `orbit;linux;<pc|server>;key=<device_key>`; it never contains `orbit;pc` or `orbit;server`, and the extra condition keeps it that way if the order ever changes.

- Condition type: *Host metadata* → *contains*. The order doesn't matter, because none of the role strings is part of another (`orbit;server` is not inside `orbit;rdp_server`), and the `key=` part can't contain `;`.
- Zabbix runs **every** matching action, so the outside-checker PC gets action 3 (or 1/2) **and** action 5: "Orbit Windows" plus "Orbit Outside Checker".
- The agent metadata looks like `orbit;pc;key=03FF0210-04E0-0506-9E06-850700080009`, or `orbit;pc;outside_checker;key=...` on the outside checker.
- A metadata change (e.g. a re-run with `-OutsideChecker` on an already registered PC) makes the agent register again, so action 5 also runs for existing hosts. Removing the role (`-RemoveOutsideChecker`) does not unlink the template: unlink it by hand.
- `Orbit/Pending` matches the dashboard's **Pending** list. When an admin approves a device in Orbit, the backend moves it to `Orbit/<Branch>/<Room>` through the API.
- Security: PSK encryption for autoregistration and the agents is set with `infra\host\Set-OrbitZabbixPsk.ps1` (`zabbix-psk-setup.py`): `-Mode both` first, reinstall the agents with `bin\orbit-zabbix.psk`, then `-Mode psk-only`. Steps: `docs/security-review.md` → "Zabbix encryption".

## Orbit backend access
1. *Users → Users*: create `orbit-api` (role: *Admin role* with read and write on the Orbit host groups; super admin isn't needed).
2. *Users → API tokens*: create a token for `orbit-api` and put it in `/opt/orbit/.env` as `ORBIT_ZABBIX_TOKEN=`. Then set `ORBIT_DATA_SOURCE=zabbix` and run `orbit-compose up -d orbit-backend`.
3. The backend reaches the API inside Docker at `http://zabbix-web:8080/api_jsonrpc.php`.

## Firewall syslog → Zabbix
- The `syslog` container writes the raw messages to `/var/log/orbit-syslog/fw-YYYY-MM-DD.log`, plus a copy per firewall in `/var/log/orbit-syslog/by-firewall/fortigate-<devname>/` and `.../sophos-<serial>/` (`infra/syslog/syslog-ng.conf`). The backend counts "threats blocked 24h" from the daily files (see "Firewalls").
- Traffic and web filter logs (FortiGate `type="traffic"` / `subtype="webfilter"`, Sophos `log_type="Firewall"` / `"Content Filtering"` + `HTTP`) go only to `/var/log/orbit-syslog/usage/usage-YYYY-MM-DD.log` (not to the daily or per-firewall files). The backend reads them every 5 minutes for "data used per site" (`backend/app/site_usage.py`); they are deleted after `ORBIT_SYSLOG_USAGE_KEEP_DAYS` (3) days.
- After changing `syslog-ng.conf`, check it inside the VM: `orbit-compose exec syslog syslog-ng --syntax-only`.
- The in-VM agent (host `orbit-vm`) can read them with a log item, for example:
  - key: `logrt["/var/log/orbit-syslog/fw-.*\.log","devname=\"FGT-HO\".*(level=\"(alert|critical|error)\")",,,skip]`
  - type: *Zabbix agent (active)*, value type *Log*
- Add one item per firewall. The source IP is lost through NAT, so match on `devname` (FortiGate) or `device_name` (Sophos).

## SNMP (firewalls, managed switches)
- The Zabbix server polls SNMPv3 **outward** from the VM, so no host port is needed. The firewall sees the source as **192.168.5.67** (the host). Allow that IP in the firewall's SNMP settings.
- Traps (UDP 162) need the `snmptraps` profile: `orbit-compose --profile snmptraps up -d zabbix-snmptraps`.

## Firewalls (req 10, Phase 1 read-only)
Firewall prep (SNMPv3 user, API admin, syslog) is in `docs/setup/04-firewall-prep.md`.

**Templates to link** (one per firewall host):

| Brand | Template | Source |
|---|---|---|
| FortiGate 40F (FortiOS 7.x) | **FortiGate by SNMP** (ships with Zabbix 7.0, `templates/net/fortinet/fortigate_snmp/template_net_fortigate_snmp.yaml`) | [zabbix/zabbix release/7.0](https://github.com/zabbix/zabbix/tree/release/7.0/templates/net/fortinet/fortigate_snmp) — tested by Zabbix on FortiGate v7.2.5. Do **not** use "FortiGate by HTTP" as well: it needs the API token inside Zabbix. |
| Sophos XG/XGS (SFOS 18–21) | **Orbit Sophos SFOS by SNMP** (import `orbit-sophos-sfos-snmp.yaml`) | Zabbix 7.0 has no Sophos template. OIDs from SFOS-FIREWALL-MIB and HOST-RESOURCES-MIB; sources are listed at the top of the file. |

**The host is created by Orbit** (since 12 Oct 2026): saving a firewall's SNMPv3 settings in Orbit (*Firewalls → Add/Edit*), or *Test connection* when no host exists yet, creates `orbit-fw-<id>` (visible name "Firewall <name>", group `Orbit/Firewalls` = `ORBIT_ZABBIX_FIREWALL_GROUP`, tags `orbit=firewall`, `brand`, `firewall_id`) with the brand template, one SNMPv3 interface on `mgmt_ip`:161 (bulk on) and the macros below as secret text. A changed IP or SNMP setting updates it; deleted settings or a deleted firewall remove it. Protocol names map to Zabbix codes: SHA-256 → authprotocol 3; AES-128 ("AES") → privprotocol 1, AES-256 → 3, AES-256 Cisco → 5. Orbit never changes or deletes a host made by hand.

**By hand (older setups; Orbit keeps using such a host as it is)**, once per firewall:
1. Host name: the firewall's hostname (FortiGate: `get system status` → Hostname; this is also the `devname` in its syslog). Host group `Orbit/Firewalls`.
2. Interface: **SNMP**, IP = the firewall's LAN management IP (the same `mgmt_ip` you type in Orbit), port 161, SNMP version **SNMPv3**, "Use combined requests" on.
   - Context name: empty. Security name: `{$ORBIT.SNMPV3.USER}`. Security level: **authPriv**.
   - Authentication protocol **SHA256** (Sophos: SHA-256 or SHA-1, whichever the firewall offers), passphrase `{$ORBIT.SNMPV3.AUTH}`.
   - Privacy protocol **AES256** (FortiGate) / **AES128** (Sophos "AES"), passphrase `{$ORBIT.SNMPV3.PRIV}`.
   - Host macros: `{$ORBIT.SNMPV3.USER}` = `orbit` (text), `{$ORBIT.SNMPV3.AUTH}` and `{$ORBIT.SNMPV3.PRIV}` as **Secret text**. (The same macro names as the switches.) `{$SNMP_COMMUNITY}` is **not** used: the firewalls only get SNMPv3.
3. Templates: see the table. Click *Test* on the interface: CPU/uptime should come back.
4. Optional per-host macros: `{$IFCONTROL:"<ifName>"}=0` for unused ports (no link-down alarms), `{$VPN.STATE.CONTROL:"<tunnel>"}=0` for tunnels that are allowed to be down.

**Link to Orbit:** nothing to type. The backend uses Orbit's own host `orbit-fw-<id>`, else the Zabbix host whose SNMP interface IP = Orbit's `mgmt_ip` (else host name = Orbit name). *Firewalls → Test* and the card turn the SNMP interface's error into one line with what to ask the firewall team for (timeout, unknown user, wrong digest, decryption error, …).

**What Orbit reads** (mapping in `backend/app/providers/zabbix_firewall.py`):

| Orbit field | FortiGate by SNMP key | Orbit Sophos SFOS key |
|---|---|---|
| `online` / `snmp_connected` | SNMP interface availability (fallback `zabbix[host,snmp,available]`) | same |
| `cpu_pct` | `system.cpu.util[fgSysCpuUsage.0]` | `system.cpu.util[hrProcessorLoad]` (average of cores) |
| `mem_pct` | `vm.memory.util[memoryUsedPercentage.0]` | `vm.memory.util[sfosMemoryPercentUsage.0]` |
| `sessions` | `net.ipv4.sessions[fgSysSesCount.0]` | — (SFOS has no session-count OID) → `null` |
| `uptime_seconds` | `system.uptime[fgSysUpTime.0]` | `system.uptime[sfosUpTime.0]` |
| `firmware` | `system.hw.firmware` | `system.hw.firmware` (sfosDeviceFWVersion) |
| `vpn_tunnels[]` | `vpn.tunnel.status[fgVpnTunEntStatus.N]` (2 = up), name from tag `tunnel` | `vpn.tunnel.status[sfosIPSecVpnConnStatus.N]` (1/2 = up); tunnels with `vpn.tunnel.activated[...]`=0 are left out |
| `wan[]` rx/tx/state | `net.if.in[ifHCInOctets.N]`, `net.if.out[ifHCOutOctets.N]`, `net.if.status[ifOperStatus.N]` of the interface whose tag `interface` = the line's `firewall_port` | same keys and tag |
| `threats_24h` | syslog count; else `ips.blocked[fgIpsIntrusionsBlocked.0]` (per second) integrated over 24 h | syslog count only; else `null` |
| syslog matching | `system.name` (= devname), `system.hw.serialnumber` (= devid) | `system.name`, `system.hw.serialnumber` (sfosDeviceAppKey) |

**WAN interfaces → lines:** in Orbit, each line's **Firewall port** (`Line.firewall_port`) is the interface name as the firewall's SNMP `ifName` reports it (FortiGate: `wan1`, `wan2`, `a`…; Sophos: `Port2`, `PortB`…; see *Latest data* → tag `interface`). The interface alias (`ifAlias`) is also accepted. The line then gets its rx/tx from that interface, and a down interface makes the line "down" (or "degraded" when pings still answer).

**Health rules** (same for both brands):
- *unknown*: no Zabbix host found, or SNMP availability not known yet.
- *critical*: SNMP unavailable; CPU or memory above 90 % in every sample of the last 5 minutes (at least 3 samples); or an active Zabbix problem of severity High/Disaster on the host (e.g. "Unavailable by ICMP ping").
- *warning*: CPU or memory above 75 % now; a WAN interface mapped to a line is down; or an enabled VPN tunnel is down.
- *ok*: otherwise.

## Managed switches (req 20)
Orbit shows each managed switch's ports (status, speed, traffic, errors), the MACs learned on each port and which PC sits there. Unmanaged switches have no SNMP; Orbit infers them ("Room switch down?" when a whole room goes offline, and a port with many MACs shows as an uplink).

**Templates to link per switch** (both are needed: a base template + `Orbit Switch SNMP`):

| Brand | Base template (ships with Zabbix 7.0) | Notes |
|---|---|---|
| Any / unknown | `Network Generic Device by SNMP` | Default. ICMP ping, uptime, interface discovery (traffic, errors, status, speed). |
| Cisco (IOS / IOS-XE, Catalyst, CBS) | `Cisco IOS by SNMP` | CBS/SG small-business models work with the generic one too. Older IOS keeps BRIDGE-MIB per VLAN: MACs then need community indexing (`community@vlan`) — use the Q-BRIDGE result if the model supports it, else accept MACs from VLAN 1 only. |
| HP / Aruba (ProCurve, Aruba-OS switch) | `HP Enterprise Switch by SNMP` | Aruba CX: generic. |
| HPE Comware (1920/1950/5130) | `HPE Comware by SNMP` | |
| TP-Link (JetStream / Omada) | `Network Generic Device by SNMP` | No official template; the generic one is correct. |
| D-Link (DGS/DES) | `D-Link DES_DGS Switch by SNMP` | Generic also works. |

The vendor template adds CPU/memory/temperature/fans; the port data Orbit shows comes from the standard MIBs and is the same for all brands.

**Import** `orbit-switch-snmp.yaml` once (*Data collection → Templates → Import*). It adds the template **Orbit Switch SNMP** with four SNMP `walk[]` items, each turned into JSON by a JavaScript preprocessing step:

| Key | Every | MIB objects (OIDs) | JSON |
|---|---|---|---|
| `orbit.switch.ports` | 5m | IF-MIB `ifName` 1.3.6.1.2.1.31.1.1.1.1, `ifAlias` .18, `ifHighSpeed` .15, `ifDescr` 1.3.6.1.2.1.2.2.1.2, `ifType` .3, `ifAdminStatus` .7, `ifOperStatus` .8 | `[{index, name, descr, alias, type, admin, oper, speed_mbps}]` |
| `orbit.switch.fdb` | 5m | BRIDGE-MIB `dot1dBasePortIfIndex` 1.3.6.1.2.1.17.1.4.1.2, `dot1dTpFdbPort`/`Status` 1.3.6.1.2.1.17.4.3.1.2/.3; Q-BRIDGE-MIB `dot1qTpFdbPort`/`Status` 1.3.6.1.2.1.17.7.1.2.2.1.2/.3 | `{base_ports: {bridgePort: ifIndex}, fdb: [{mac, port, vlan}]}` |
| `orbit.switch.lldp` | 15m | LLDP-MIB `lldpLocPortId`/`Desc` 1.0.8802.1.1.2.1.3.7.1.3/.4, `lldpRemChassisId` 1.0.8802.1.1.2.1.4.1.1.5, `lldpRemPortId` .7, `lldpRemPortDesc` .8, `lldpRemSysName` .9, `lldpRemSysCapEnabled` .12 | `{local_ports: {num: {id, desc}}, neighbors: [{local_port, sys_name, port_id, port_desc, chassis_id, caps}]}` |
| `orbit.switch.model` | 1h | ENTITY-MIB `entPhysicalModelName` 1.3.6.1.2.1.47.1.1.1.1.13 | plain text |

The backend joins these with the base template's `net.if.in[ifHCInOctets.<ifIndex>]`, `net.if.out[...]`, `net.if.in.errors[ifInErrors.<ifIndex>]`, `net.if.out.errors[...]` and `net.if.status[...]` items on ifIndex. Port MACs are matched to the MACs in each PC's `orbit.ips`. A port with more than 3 MACs, or whose LLDP neighbour is a bridge (not a phone), is an uplink and gets no single "connected PC". Errors are per second (the template's "change per second" step). If `orbit.switch.ports` is older than 30 minutes, every port is shown as down.

**Add a switch — from Orbit (preferred):** *Devices → Add device*, type **Switch**, name, IP, room, and SNMP settings. With `ORBIT_DATA_SOURCE=zabbix` the backend calls `host.create` (or links an existing host with the same name):
- one SNMP interface (UDP 161 by default, bulk on), host group `Orbit/Switches` (created if missing; `ORBIT_ZABBIX_SWITCH_GROUP`),
- templates from `ORBIT_ZABBIX_SWITCH_TEMPLATES` (default `Network Generic Device by SNMP,Orbit Switch SNMP`); a vendor template name typed in the form replaces the generic one,
- SNMPv2c: interface community `{$SNMP_COMMUNITY}`; a typed community is saved as a **secret** host macro `{$SNMP_COMMUNITY}`. Left empty, the template/global macro value is used.
- SNMPv3: security name `{$ORBIT.SNMPV3.USER}` (text macro), auth/priv passphrases in secret macros `{$ORBIT.SNMPV3.AUTH}` / `{$ORBIT.SNMPV3.PRIV}`; level authPriv when both are given, authNoPriv with auth only. Protocols: SHA1/SHA224/SHA256/SHA384/SHA512/MD5 and AES128/AES192/AES256/DES.
- Secrets go only to Zabbix: they are not stored in Orbit's database and not written to the audit log. If Zabbix refuses (e.g. template not imported), the add fails with `502 zabbix_error` and nothing is created.
- The `orbit-api` user needs write access to the `Orbit/Switches` group and read access to the templates. `import-templates.py` (run by `infra\host\Import-OrbitZabbixTemplates.ps1`) sets both.

**Add a switch — in Zabbix by hand:** create the host with an SNMP interface (macros as above), link the two templates, then add the switch in Orbit with the same name: the backend links it by host name.

**On the switch:** enable SNMPv2c read-only (or better SNMPv3 authPriv) for the Zabbix source address (192.168.5.67, see "SNMP" below), and enable LLDP if you want neighbour detection.

## Trading lines (exchange connectivity, req 26 / Phase 1)
Leased circuits from the office to a trading member's or an exchange's network (Share India, CNB Finwiz, a BSE colo line…). Orbit pings their gateway IPs every 30 s and shows state, latency, loss and uptime counted only inside the market hours of the segments they carry (API: `docs/api-contract.md` → "Trading lines").

**Which method to use:** check from the Orbit host first: `Test-Connection <gateway IP>` on 192.168.5.67.
- **Agent (default, the one to use here):** on 2026-09-28 all five trading gateways (192.168.22.1, 192.168.28.1, 192.168.10.1, 192.168.71.1, 192.168.75.1) timed out from the Orbit host: they are only routed on the trading network (or ICMP is blocked towards it). A PC or server **on the trading network** pings them instead. In Orbit, edit the line → *Checked from: A PC on the trading network* → *Checker PC*. The device must run the Orbit agent and be approved.
- **Server:** only when the Orbit VM itself can ping the IPs. Zabbix simple checks run in the `zabbix-server` container (fping needs raw sockets; the official image has them). VirtualBox NAT forwards ICMP through the host's ICMP API, so the route is the host's.

**Agent method, how it works** (no reinstall, no file on the PC):
1. Import `orbit-windows-template.yaml` again (it now has the template **Orbit Line Checker**).
2. When a line is saved, the backend links "Orbit Line Checker" to the checker device's Zabbix host (`host.massadd`) and sets the host macro `{$ORBIT.LINE.TARGETS}` = `ip1,ip2,…` (all probe IPs of every agent-method line assigned to that device; `usermacro.create/update`). Deleting a line or moving it to another checker shortens the list.
3. The template's item `orbit.linecheck["{$ORBIT.LINE.TARGETS}"]` (active, 30 s, timeout 12 s, text) runs `collectors\linecheck.ps1 -Targets "<ips>"` (UserParameter `orbit.linecheck[*]` in `orbit.conf`, already on every PC): 5 ICMP echoes per IP, 200 ms apart, 1 s timeout, all IPs in parallel, bounded to ~8 s. The macro change reaches the agent with the next active-check refresh (seconds).
4. The discovery rule *Exchange IPs discovery* (dependent, `$.targets`, `{#IP}`) creates numeric items per IP: `orbit.linecheck.ok[<ip>]` (1/0), `orbit.linecheck.ms[<ip>]` / `.max[<ip>]` (ms), `orbit.linecheck.loss[<ip>]` (%), history 31 d, trends 400 d. The backend reads them by key (preferring the line's own checker host) and ignores values older than 3 minutes. Trigger: *line checker sent no data for `{$ORBIT.LINECHECK.NODATA}`* (3 m).
- Manual fallback without the Zabbix API: leave the macro empty and put `["192.168.22.1", …]` into `C:\ProgramData\Orbit\line-targets.json` on the PC, then link the template by hand.
- The `orbit-api` user needs write access to the checker hosts' group (template link + macro). `import-templates.py` gives it read-write on every Orbit host group and read on the templates.

**Server method:** the backend creates host `orbit-line-<id>` (group `Orbit/Lines`, `ORBIT_ZABBIX_LINE_GROUP`, tags `orbit=line`, `member`, `segments`; one agent-type interface only so the checks have an interface) with, per probe IP, simple checks `icmpping[<ip>,5,200,,1000]`, `icmppingsec[<ip>,5,200,,1000,avg]`, `…,max]` and `icmppingloss[<ip>,5,200,,1000]` every 30 s. Removed IPs lose their items; the host is deleted with the line (only a host Orbit created).

**Market-hours uptime:** today = share of 30 s slots since today's open in which any probe IP answered (Zabbix history); 30 days = hourly trends of the "ok" items (best IP per hour), weighted by the part of each hour inside market hours. Holidays are not known yet.

## External probe (lease-line checks from outside)
The plan is a branch PC running the outside-checker collector; no cloud server is needed.
- Install on that PC: `Install-Orbit.ps1 -OutsideChecker -OutsideTargets <the 15 static IPs> [-OutsidePorts 443,3389]`. It writes `C:\ProgramData\Orbit\outside-targets.json` and the `;outside_checker` metadata (action 5 above).
- The backend finds the checker by its `orbit.outside` item (any host), maps each static IP onto its line, and treats data older than 10 minutes as unknown. Nothing to configure in Orbit.

The optional cloud fallback is in `../probe/README.md`. In Zabbix: *Administration → Proxies → Create proxy* `orbit-probe`, mode **Passive**, address `<VPS IP>`, port 10051, encryption PSK. Then create hosts `line-<public IP>`, monitored by proxy `orbit-probe`, using the template `ICMP Ping`, plus `net.tcp.service` checks for open services.
