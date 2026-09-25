# Orbit Zabbix items (Windows agent side)

All items are **Zabbix agent (active)** items served by Zabbix Agent 2 through the UserParameters in
`agent/zabbix/zabbix_agent2.d/orbit.conf`. Each one runs a collector in `C:\Program Files\Orbit\collectors\`.
Every key takes no parameters. The **type of information** is *Text*, except `orbit.internet`, which is *Character*.
The backend parses the JSON and maps it onto the API contract (`docs/api-contract.md`).

Keep the history of the big items short (e.g. 7 days). Only the latest value is needed for the live view.
Change detection (req 22–25) compares the latest value with the previous one.

| Key | Interval | Item timeout (7.0) | Templates | Output | Feeds (contract) |
|---|---|---|---|---|---|
| `orbit.inventory` | 1h | 15s | all Windows | JSON object | `DeviceDetail.hardware`, `.os`, `DeviceSummary.hostname / serial / os_name / logged_in_user / uptime_seconds`, `agent_version`, req 5, 13, 22 |
| `orbit.ips` | 10m | 5s | all Windows | JSON array | `DeviceDetail.ips`, `DeviceSummary.primary_ip` (item 0), `Network` source=agent, req 8 |
| `orbit.software` | 6h | 15s | all Windows | JSON array | `DeviceDetail.software`, req 5, 23 (new-software alert) |
| `orbit.ports` | 10m | 10s | all Windows | JSON array | `DeviceDetail.open_ports`, req 12 |
| `orbit.internet` | 60s | 5s | all Windows | `internet_ok` \| `lan_only` \| `offline` | `DeviceSummary.internet`, `overview.internet`, req 11 |
| `orbit.sessions` | 60s | 10s | **RDP servers only** | JSON array | `RdpSession` (live + history via backend diff), `DeviceSummary.sessions_count`, `/rdp/servers` counts, req 3, 9, 19 |
| `orbit.idle` | 60s | 5s | all Windows | JSON array | `DeviceSummary.last_input_at` (newest entry), req 13 |
| `orbit.security` | 1h | 15s | all Windows | JSON object | `DeviceDetail.security`, req 25 |
| `orbit.logons` | 5m | 10s | all Windows | JSON array | `LogonEvent` rows (`GET /logons`, `DeviceDetail.last_logons`), req 24 |
| `orbit.outside` | 2m | 15s | **outside-checker PC only** | JSON object | `Line.static_ip_checks[].outside_ok / latency_ms`, `Line.outside_ok`, req 11, 26 |
| `orbit.internet.detail` | – (on demand / test) | 5s | – | JSON object | troubleshooting only |

The agent-wide `Timeout=10` in `zabbix_agent2.conf` covers the items that don't set their own timeout.
The typical runtime on the dev PC is below 1.5 s per item, including about 0.2 s for powershell.exe to start (see "Measured").

The item timeouts above are set on the items in `infra/zabbix/orbit-windows-template.yaml`. In Zabbix 7.0 the server sends them to the agent; without them the global default of 3s applies.

Auto-registration: `HostMetadata=orbit;<role>;key=<device_key>`, where role is `pc`, `server` or `rdp_server` and `device_key` is the same value as in `orbit.inventory`. `HostInterface` is the PC's own IPv4 towards Orbit (required behind the VM's NAT). The actions (`infra/zabbix/README.md`) are:
- metadata contains `orbit;pc` or `orbit;server` → add the host to `Orbit/Pending` and link the "Orbit Windows" template
- metadata contains `orbit;rdp_server` → link "Orbit Windows" and "Orbit RDP Server" (this one holds `orbit.sessions`)
- metadata contains `;outside_checker` (e.g. `orbit;pc;outside_checker;key=...`) → also link "Orbit Outside Checker" (holds `orbit.outside`)

Standard Zabbix Windows items stay in use for CPU, RAM, network traffic per NIC (`net.if.in/out` → `rx_bps/tx_bps`), uptime (`system.uptime`) and ping. Logon events come from `orbit.logons` (not a Zabbix `eventlog[]` item, which would send every raw event). The Orbit items only add what Zabbix doesn't have out of the box.

---

## orbit.inventory (1h)
```json
{"hostname":"WIN-OBU4J742GQC","fqdn":"WIN-OBU4J742GQC","domain":null,"workgroup":"WORKGROUP","part_of_domain":false,
 "logged_in_user":null,"manufacturer":"Gigabyte Technology Co., Ltd.","model":"B760M H",
 "bios_serial":"Default string","bios_serial_is_placeholder":true,"system_uuid":"03FF0210-04E0-0506-9E06-850700080009",
 "baseboard_serial":"Default string","device_key":"03FF0210-04E0-0506-9E06-850700080009","device_key_source":"system_uuid",
 "bios_version":"F7","cpu":"Intel(R) Core(TM) i5-14600K","cpu_cores":14,"cpu_threads":20,"ram_gb":32,
 "memory_modules":[{"slot":"DDR5-A1","size_gb":16,"speed_mhz":4800,"manufacturer":"Corsair","serial":"00000000"}],
 "disks":[{"name":"C:","size_gb":243.7,"free_gb":177.6,"media":"ssd"}],
 "physical_disks":[{"model":"...","serial":"...","size_gb":238.5,"media":"nvme"}],
 "os":{"name":"Microsoft Windows Server 2022 Standard","version":"10.0.20348","display_version":"21H2","build":"20348.xxxx",
       "architecture":"64-bit","product_type":"server","install_date":"2024-..Z","last_boot_at":"2026-09-22T..Z"},
 "uptime_seconds":201234,"agent_version":"0.1.0","collected_at":"2026-09-25T04:53:49Z"}
```
- Contract fields: `manufacturer, model, cpu, cpu_cores, ram_gb, disks[{name,size_gb,free_gb,media}], bios_serial` → `hardware`, and `os{name,version,build,install_date,last_boot_at}` → `os`.
- `media` values: `ssd | hdd | nvme | usb | scm | virtual | unknown`. The media type needs SYSTEM or admin rights. As a normal user it is `unknown`.
- `memory_modules` and `physical_disks` feed the hardware-change alert (req 22), e.g. a RAM stick or disk removed.
- **Identity:** use `device_key` as the device identity instead of `bios_serial` directly. Many desktop boards report a placeholder serial. This dev PC's Gigabyte board returns `"Default string"`, which is not unique. `device_key` takes the first real value of: BIOS serial, then SMBIOS UUID, then baseboard serial, then the MAC of the first physical NIC. `device_key_source` says which one was used.
- `logged_in_user` is the console user (`DOMAIN\user`). It is null on an RDP server with no one at the console. RDP users come from `orbit.sessions`.

## orbit.ips (10m)
```json
[{"interface":"Ethernet","description":"Realtek PCIe GbE Family Controller #2","family":"ipv4","ip":"192.168.5.67","prefix":24,
  "mac":"10:FF:E0:06:9E:85","gateway":"192.168.5.1","dhcp":false,"apipa":false,"speed_mbps":1000}]
```
- Covers interfaces that are up, excluding loopback and tunnel adapters. It lists all IPv4 and non-link-local IPv6 addresses.
- The list is sorted so that IPv4 entries with a gateway come first. Item 0 is `primary_ip`.
- The extra fields (`description, family, apipa, speed_mbps`) are optional for the backend.

## orbit.software (6h)
```json
[{"name":"Google Chrome","version":"154.0.8037.57","publisher":"Google LLC","installed_on":"2026-09-23","scope":"machine"}]
```
- Reads the 64-bit and 32-bit HKLM Uninstall keys (`scope:"machine"`), plus `HKEY_USERS\<SID>` of users who are **logged on at that moment** (`scope:"user"`, e.g. per-user Zoom, AnyDesk or VS Code).
- HKCU of users who are logged off is not loaded, so the service can't see it. Per-user installs of those users show up at the next run after they log on.
- Skips system components, child entries (`ParentKeyName`), updates, hotfixes and KBs. De-duplicates by name + version.
- New-software alert (req 23): diff the list against the previous value and match names such as `AnyDesk|TeamViewer|uTorrent|BitTorrent|qBittorrent|Steam|Epic Games`.

## orbit.ports (10m)
```json
[{"proto":"tcp","port":3389,"address":"0.0.0.0","process":"svchost","pid":1234},{"proto":"udp","port":123,"address":"0.0.0.0","process":"svchost","pid":1500}]
```
- TCP ports in LISTEN state, plus UDP endpoints **below 49152**. UDP ports in the dynamic range are short-lived client sockets, not services.
- Needs SYSTEM to see every owning process. It works as a normal user too.

## orbit.internet (60s)
Output: `internet_ok`, `lan_only` or `offline`. The value maps straight onto `internet_state`. The backend uses `unknown` when there's no fresh value.

These checks run in parallel, the script has a hard limit of about 1.7 s, and it never hangs:
1. TCP 443 to 1.1.1.1
2. TCP 443 to 8.8.8.8
3. HTTP GET `http://www.msftconnecttest.com/connecttest.txt`, where the body must equal `Microsoft Connect Test`
4. One ping to the default gateway and one ARP request to it. ARP counts too, because FortiGate or Sophos interfaces may drop ping.

Result:
- At least 2 of checks 1–3 pass → `internet_ok`.
- Otherwise, the gateway answers or 1 outside check passes → `lan_only`.
- Otherwise, or when the PC has no usable IPv4 → `offline`.

Checks go **direct, without a proxy**. A PC that can reach the internet only through a web proxy reports `lan_only`.

Because the agent sends this value only when it can reach the Orbit server, an `offline` value usually arrives late: the agent buffers it on disk (`EnablePersistentBuffer`) and sends it later. The dashboard's live "offline" comes from the agent being unavailable / no data.

`orbit.internet.detail` (the same script with `-Detail`) prints this breakdown:
```json
{"ip":"192.168.5.67","gateway":"192.168.5.1","checks":{"tcp_1_1_1_1":true,"tcp_8_8_8_8":true,"http_msft":true,"gateway_ping":true,"gateway_arp":true},"state":"internet_ok"}
```

## orbit.sessions (60s, RDP servers)
```json
[{"session_id":3,"username":"Pankaj","domain":"WIN-OBU4J742GQC","state":"active","winstation":"RDP-Tcp#12",
  "client_name":"DESKTOP-EGCKPSS","client_ip":"192.168.5.101",
  "logon_at":"2026-09-24T03:10:02Z","connect_at":"2026-09-24T03:10:01Z","disconnect_at":null,
  "last_input_at":"2026-09-25T04:53:21Z","idle_seconds":28,
  "foreground":{"pid":17992,"name":"Code","title":"..."},
  "processes":[{"name":"chrome","title":"Gmail - Google Chrome","cpu_pct":1.2,"mem_mb":1859.3,"count":16}]}]
```
- Data comes from the WTS API (`WTSEnumerateSessions` + `WTSQuerySessionInformation`: UserName, DomainName, ClientName = CLIENTNAME, ClientAddress, SessionInfo). The C# code is compiled once and cached as a DLL in `C:\ProgramData\Orbit\cache`.
- Session 0, listener sessions and sessions with no user are excluded.
- `state`:
  - `disconnected` when WTS says disconnected
  - `idle` when the session is active but has had no input for more than 15 min (`-IdleThresholdSeconds`)
  - otherwise `active`
- `idle_seconds` uses the newer of WTS LastInputTime and the session helper's `last_input_at`. For disconnected sessions it is counted from the disconnect time.
- `processes` are grouped by name for each session, sorted by memory, and `count` is the number of processes. Noise is skipped: conhost, dwm, csrss, svchost, RuntimeBroker, ctfmon, sihost, taskhostw, explorer, fontdrvhost, winlogon, rdpclip, ShellExperienceHost, SearchApp, StartMenuExperienceHost, TextInputHost, plus a few similar shell/system processes and the Orbit helper itself.
- `cpu_pct`: average share of the **whole machine** since the previous run (about 60 s), based on process CPU times saved in `cache\sessions-cpu.json`. It is `null` on the first run.
- `title`: taken from the session helper's window list, because a service in session 0 can't read window titles of other sessions. It is `null` if the helper isn't running in that session.
- Contract mapping → `RdpSession{session_id, username, state, client_name, client_ip, logon_at, idle_seconds, processes[{name,title,cpu_pct,mem_mb}]}`.
  - The backend adds `id, server_id, server_name, client_device_id` and branch/room by matching `client_name` / `client_ip`.
  - It sets `ended_at` when a session disappears from the list (history, req 9).
- **Size guard:** above about 60 KB of output (Zabbix text limit 64 KB), titles are dropped first, then each session's list is cut to its 8 biggest apps.
- Client IP behind an RD Gateway is the gateway's address. IPv6 client addresses are decoded on a best-effort basis.

## orbit.idle (60s)
```json
[{"user":"WIN-OBU4J742GQC\\SUJEET","session_id":5,"last_input_at":"2026-09-25T04:51:12Z","idle_seconds":157}]
```
- Reads `C:\ProgramData\Orbit\idle\*.json`, which the session helper writes every 30 s. Files older than 3 min are ignored, and files older than 24 h are deleted.
- A file is trusted only if its NTFS owner is the user named in it (or Administrators/SYSTEM).
- Backend: `DeviceSummary.last_input_at` = the newest `last_input_at` across the entries.

## orbit.security (1h)
```json
{"antivirus":{"name":"Microsoft Defender Antivirus","enabled":true,"up_to_date":true,"signature_age_days":0,"mode":"Normal"},
 "windows_update":{"pending_count":3,"last_installed_at":"2026-09-24T09:58:23Z","reboot_required":false,"scanned_at":"2026-09-25T01:12:00Z"},
 "collected_at":"2026-09-25T04:53:49Z"}
```
- **Antivirus:**
  - Workstations: `root/SecurityCenter2 AntiVirusProduct`. `productState` is decoded into enabled and up_to_date, and `all` lists every product.
  - Server SKUs have no SecurityCenter2, so the collector falls back to `Get-MpComputerStatus`. Defender counts as up to date when signatures are 3 days old or less.
  - `antivirus` is `null` if neither source is available.
- **Windows Update:**
  - `pending_count` comes from the cache file `cache\wu.json`, written by the scheduled task **Orbit\Orbit WU Scan** (SYSTEM, every 6 h, and 15 min after boot) running `security.ps1 -WuScan`. That run does the real WUA search, capped at 15 min. The search is never run inside the Zabbix item, because it can take minutes.
  - `pending_count` is `null` until the first scan has run.
  - `last_installed_at` is read locally, trying these in order: WUA AutoUpdate results, then WUA history, then Win32_QuickFixEngineering.
- Contract mapping → `security{antivirus{name,enabled,up_to_date}|null, windows_update{pending_count,last_installed_at}|null}`. The extra fields are optional.

---

## orbit.logons (5m)
```json
[{"at":"2026-09-25T03:41:07Z","event":"logon","user":"pankaj","domain":"WIN-OBU4J742GQC","logon_type":10,
  "source_ip":"10.10.1.100","source_host":"BR1-R1-PC01","logon_id":"0x3e1a2f"},
 {"at":"2026-09-25T07:32:10Z","event":"lock","user":"pankaj","domain":"WIN-OBU4J742GQC","logon_type":null,
  "source_ip":null,"source_host":null,"logon_id":"0x3e1a2f"}]
```
- Reads the **Security** log for events newer than the previous run, oldest first:

  | Event ID | `event` | Kept when |
  |---|---|---|
  | 4624 | `logon` | LogonType 2 (Console), 7 (Unlock), 10 (Remote Desktop), 11 (Cached) |
  | 4625 | `failed` | LogonType 2 or 10 |
  | 4647 | `logoff` | always (user-initiated logoff) |
  | 4634 | `logoff` | LogonType 2, 10 or 11, and no 4647 for the same logon id in the same run |
  | 4800 / 4801 | `lock` / `unlock` | always (needs the "Other Logon/Logoff Events" audit policy; off by default) |

- Skipped users: machine accounts (`...$`), SYSTEM, LOCAL SERVICE, NETWORK SERVICE, ANONYMOUS LOGON, `DWM-*`, `UMFD-*`. For an admin's linked logon pair (two 4624s, filtered + elevated token) only the first is kept.
- `source_ip` / `source_host` come from 4624/4625 `IpAddress` / `WorkstationName`. `-`, loopback and empty values become `null`. `logon_type` is `null` for 4647, 4800 and 4801. `logon_id` is the hex `TargetLogonId` (`null` for 4625).
- **Cursor:** `cache\logons-cursor.json` holds the time and record id of the last event read. The first run looks back 24 h; a cursor older than 7 days is ignored. At most 200 events are printed per run (the rest come next run), and reading stops after 3 s, so the item never hangs.
- The query is a structured XPath query (`EventLogReader`), which filters the logon type inside the event log service. `Get-WinEvent -FilterHashtable` can't filter on `LogonType` in PowerShell 5.1 and has no read timeout.
- **Rights:** the Security log needs LocalSystem (the agent) or admin. As a normal user the output is `[]` and a note goes to stderr.
- Backend: pulls the item's text history (not only the last value, because each value holds only the new events) every 2 min and stores `LogonEvent` rows, de-duplicated on `(device, at, event, username, logon_id)`. After a backend restart it re-reads the last 24 h.

## orbit.outside (2m, outside-checker PC only)
```json
{"checked_at":"2026-09-25T07:14:35Z","source_public_ip":"198.51.100.7",
 "targets":[{"ip":"203.0.113.10","ping_ok":true,"ping_ms":14,"ports":[{"port":443,"open":true},{"port":3389,"open":false}]},
            {"ip":"203.0.113.11","ping_ok":false,"ping_ms":null,"ports":[{"port":443,"open":true},{"port":3389,"open":false}]}]}
```
- One branch PC on its **own broadband** checks the head office's static IPs from outside (decision 2026-09-25: no cloud server). It reports through its normal agent connection.
- Targets: `C:\ProgramData\Orbit\outside-targets.json`, written by `Install-Orbit.ps1 -OutsideChecker -OutsideTargets <IPs> [-OutsidePorts 443,3389]`: `[{"ip":"203.0.113.10","ports":[443,3389]}]`. The list can change without touching the script (re-run the installer or edit the file). At most 32 IPs and 8 ports per IP; invalid entries are skipped.
- Per IP, all in parallel: ICMP echo (2 tries, 800 ms each) and a TCP connect to each port (1 s). Hard total limit about 7 s (`-TotalMs`), so the item never hangs. No admin rights needed.
- `source_public_ip`: best effort, one HTTPS GET to `https://api.ipify.org` (2 s), `null` when it fails. It shows which line the checker used (it must **not** be one of the head-office lines).
- No targets file → `{"checked_at":..,"source_public_ip":null,"targets":[],"error":"no targets file"}`, with no network traffic.
- Backend: finds the `orbit.outside` item by key on any host (no setting). An IP counts as answering when the ping works **or** any listed port is open (firewalls often drop ping on the WAN). `latency_ms` is the ping time. `Line.outside_ok` is true when at least one of the line's static IPs answers, false when none does, and `null` when there's no value from the last 10 minutes. IPs not in the checker's list fall back to the optional cloud probe (`icmpping[<ip>]` on host `orbit-probe`), else `null`.
- Trigger: *outside checker sent no data for 10m* (`{$ORBIT.OUTSIDE.NODATA}`).

## Measured on the dev PC (Server 2022, i5-14600K, run as a **normal user**, 2026-09-25)
| Key | Result | Cold ms | Warm ms | Output bytes |
|---|---|---|---|---|
| orbit.inventory | ok | 1447 | 1414 | 1336 |
| orbit.ips | ok | 185 | 179 | 436 |
| orbit.software | ok | 168 | 166 | 1387 |
| orbit.ports | ok | 631 | 598 | 7195 |
| orbit.internet | ok | 247 | 233 | 11 |
| orbit.sessions | ok | 1031 | 1042 | 3661 |
| orbit.idle | ok | 174 | 175 | 109 |
| orbit.security | ok | 547 | 502 | 288 |
| orbit.logons | ok (empty: not admin) | 162 | 136 | 2 |
| orbit.outside | ok (no targets file) | 140 | 129 | 100 |
| orbit.outside (test targets 192.0.2.1 + 127.0.0.1) | ok | 1211 | 1202 | 264 |

The times include powershell.exe start-up. As SYSTEM, inventory also reads the physical-disk media type, sessions reads the CPU of every user's processes, and the QFE fallback returns data.
