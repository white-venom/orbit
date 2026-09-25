# Orbit – Zabbix 7.0 LTS notes

## Files
- `orbit-windows-template.yaml`: import it in Zabbix (*Data collection → Templates → Import*). It contains two templates in the group `Templates/Orbit`:
  - **Orbit Windows** (every PC and server): agent.ping, system.uptime, system.cpu.util, vm.memory.util, network interface discovery (bits in/out) and the Orbit JSON keys:

    | Key | Interval | What |
    |---|---|---|
    | `orbit.inventory` | 1h | hardware + OS, BIOS serial |
    | `orbit.ips` | 10m | all IPs, MACs, gateways |
    | `orbit.software` | 6h | installed programs |
    | `orbit.ports` | 10m | listening ports + process |
    | `orbit.internet` | 60s | `{"state":"internet_ok|lan_only|offline"}` |
    | `orbit.idle` | 60s | last keyboard/mouse input (session helper) |
    | `orbit.security` | 1h | antivirus + Windows Update |

    Triggers: *host unavailable* (no `agent.ping` data for `{$ORBIT.NODATA}` = 3m), *LAN only for 5 minutes*.
  - **Orbit RDP Server**: `orbit.sessions` (60s) plus the dependent item `orbit.sessions.count`.
- All `orbit.*` values are JSON stored as Zabbix **text**. The Orbit backend reads them through the Zabbix API and parses them. Keep the JSON shapes in the item descriptions in sync with the installer's UserParameters.

## Agent settings written by the Orbit installer (`zabbix_agent2.conf`)
```
Server=                                   # passive checks off (agents only connect out)
ServerActive=orbit:10051                  # "orbit" comes from the hosts file; test VM on alt ports: orbit:20051
Hostname=<COMPUTERNAME>
HostMetadata=orbit;pc;serial=<BIOS serial>        # role = pc | server | rdp_server
HostInterface=<primary IPv4 of the PC>            # REQUIRED, see "NAT" below
Timeout=10
```
Also possible: `ServerActive=192.168.5.67:10051;192.168.72.67:10051`. The `;` separates entries that get the **same** data (both lead to the same VM). Use the `orbit` name so a move to the Xeon needs only a hosts-file change.

### NAT: why `HostInterface` is required
VirtualBox NAT port forwarding rewrites the source address. Zabbix sees every agent, syslog packet and trap as coming from the NAT gateway (`10.254.2.2` with the default NAT network). Without `HostInterface`, auto-registration would give every host that gateway IP. The installer writes the PC's real primary IP (the one with the default gateway) into `HostInterface`. The Orbit backend also takes the IP list from `orbit.ips`, so a changed DHCP address is still shown correctly.

## Auto-registration actions (create them once, *Alerts → Actions → Autoregistration actions*)
They can't be exported inside a template, so create them by hand (or later through the API from the backend):

| # | Name | Condition (Host metadata) | Operations |
|---|---|---|---|
| 1 | Orbit – RDP servers | contains `orbit;rdp_server` | Add host · Add to host group `Orbit/Pending` · Link templates `Orbit Windows` + `Orbit RDP Server` · Set host inventory mode *Automatic* |
| 2 | Orbit – servers | contains `orbit;server` | Add host · group `Orbit/Pending` · link `Orbit Windows` · inventory *Automatic* |
| 3 | Orbit – PCs | contains `orbit;pc` | Add host · group `Orbit/Pending` · link `Orbit Windows` · inventory *Automatic* |
| 4 | Orbit – VM itself | contains `orbit;orbit_vm` | Add host · group `Orbit/Infrastructure` · link `Linux by Zabbix agent active` |

- Condition type: *Host metadata* → *contains*. The order doesn't matter, because none of the role strings is part of another.
- `Orbit/Pending` matches the dashboard's **Pending** list. When an admin approves a device in Orbit, the backend moves it to `Orbit/<Branch>/<Room>` through the API.
- Security: in *Administration → General → Autoregistration*, turn on PSK encryption later (phase 2). The installer then writes `TLSConnect=psk` and `TLSAccept=psk`, with a PSK identity and file.

## Orbit backend access
1. *Users → Users*: create `orbit-api` (role: *Admin role* with read and write on the Orbit host groups; super admin isn't needed).
2. *Users → API tokens*: create a token for `orbit-api` and put it in `/opt/orbit/.env` as `ORBIT_ZABBIX_TOKEN=`. Then set `ORBIT_DATA_SOURCE=zabbix` and run `orbit-compose up -d orbit-backend`.
3. The backend reaches the API inside Docker at `http://zabbix-web:8080/api_jsonrpc.php`.

## Firewall syslog → Zabbix
- The `syslog` container writes the raw messages to `/var/log/orbit-syslog/fw-YYYY-MM-DD.log`.
- The in-VM agent (host `orbit-vm`) can read them with a log item, for example:
  - key: `logrt["/var/log/orbit-syslog/fw-.*\.log","devname=\"FGT-HO\".*(level=\"(alert|critical|error)\")",,,skip]`
  - type: *Zabbix agent (active)*, value type *Log*
- Add one item per firewall. The source IP is lost through NAT, so match on `devname` (FortiGate) or `device_name` (Sophos).

## SNMP (firewalls, managed switches)
- The Zabbix server polls SNMPv3 **outward** from the VM, so no host port is needed. The firewall sees the source as **192.168.5.67** (the host). Allow that IP in the firewall's SNMP settings.
- Traps (UDP 162) need the `snmptraps` profile: `orbit-compose --profile snmptraps up -d zabbix-snmptraps`.

## External probe (lease-line checks from outside)
See `../probe/README.md`. In Zabbix: *Administration → Proxies → Create proxy* `orbit-probe`, mode **Passive**, address `<VPS IP>`, port 10051, encryption PSK. Then create hosts `line-<public IP>`, monitored by proxy `orbit-probe`, using the template `ICMP Ping`, plus `net.tcp.service` checks for open services.
