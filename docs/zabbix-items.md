# Orbit Zabbix items (Windows agent side)

All items are **Zabbix agent (active)** items served by Zabbix Agent 2 through the UserParameters in
`agent/zabbix/zabbix_agent2.d/orbit.conf`. Each one runs a collector in `C:\Program Files\Orbit\collectors\`.
Every key takes no parameters, except `orbit.linecheck[<ips>]`. The **type of information** is *Text*, except `orbit.internet`, which is *Character*.
The backend parses the JSON and maps it onto the API contract (`docs/api-contract.md`).

Keep the history of the big items short (e.g. 7 days). Only the latest value is needed for the live view.
Change detection (req 22–25) compares the latest value with the previous one.

Item timeouts (2026-10-01, after a lab test on a 2-CPU / 2 GB PC): about ten collectors start PowerShell at the same moment when the agent starts and at each 5-minute mark, so on a slow PC each takes far longer than alone (alone 2–5 s, mostly PowerShell start-up). The template gives them 20 s (light items) or 30 s; with 5–10 s a new PC showed up empty for about 10 minutes (items "not supported" until Zabbix retried them). Zabbix 7.0 applies the item timeout to active checks.

The backend's regular 30-second read asks Zabbix only for the items it maps (`ORBIT_ITEM_PREFIXES` in `backend/app/providers/zabbix.py`). `orbit.neighbors`, `orbit.activity`, `orbit.events`, `orbit.policy`, `orbit.usb` and `orbit.clipboard` are left out of it: their own loops read them (`app/discovery.py`, `app/pc_data.py`, `app/restrictions.py`, `app/clipboard.py`), and their large values would otherwise ride along on every refresh (changed 2026-10-01). A test fails when a new `orbit.*` key is neither in that list nor read elsewhere.

**Intervals:** the template polls some items more often than the data changes, and its *Discard unchanged with heartbeat* step keeps a value only when it changed or when the heartbeat time has passed. "5m / 1h" below = asked every 5 minutes, stored on change and at least every hour.

| Key | Interval | Item timeout (7.0) | Templates | Output | Feeds (contract) |
|---|---|---|---|---|---|
| `orbit.inventory` | 5m / 1h | 30s | all Windows | JSON object | `DeviceDetail.hardware` (0.2.4: monitors, keyboards / mice, printers, cable or Wi-Fi), `.os`, `.windows_activation`, `DeviceSummary.hostname / serial / os_name / logged_in_user / uptime_seconds` and the list's brand / model / CPU / RAM / storage columns, `agent_version`, req 5, 13, 22, 25 |
| `orbit.ips` | 2m / 10m | 20s | all Windows | JSON array | `DeviceDetail.ips`, `DeviceSummary.primary_ip` (item 0), `Network` source=agent, req 8 |
| `orbit.software` | 5m / 6h | 30s | all Windows | JSON array | `DeviceDetail.software`, req 5, 23 (new-software alert) |
| `orbit.ports` | 5m / 10m | 30s | all Windows | JSON array | `DeviceDetail.open_ports`, req 12 |
| `orbit.internet` | 60s | 20s | all Windows | `internet_ok` \| `lan_only` \| `offline` | `DeviceSummary.internet`, `overview.internet`, req 11 |
| `orbit.users` | 60s | 30s | all Windows | JSON object | `DeviceDetail.users`, `.users_totals`, `DeviceSummary.users_count`, `/rdp/servers` per-user bars; on RDP servers also `RdpSession` (live + history), req 3, 9, 19 |
| `orbit.users.count` | dependent | – | all Windows | number | Zabbix graphs/triggers only (`$.users.length()`) |
| `orbit.sessions` | 60s | 30s | **RDP servers only** | JSON array | fallback for `RdpSession` when `orbit.users` has no fresh value; marks the host as an RDP server |
| `orbit.idle` | 60s | 20s | all Windows | JSON array | `DeviceSummary.last_input_at` (newest entry), req 13 |
| `orbit.security` | 5m / 1h | 30s | all Windows | JSON object | `DeviceDetail.security` (0.2.4: BitLocker, local admins, screen lock, Windows Firewall), req 25 |
| `orbit.logons` | 5m | 30s | all Windows | JSON array | `LogonEvent` rows (`GET /logons`, `DeviceDetail.last_logons`), req 24 |
| `orbit.activity` | 5m | 30s | all Windows (agent 0.2.4) | JSON object | `user_activity_days`, `app_usage_days` (device Activity tab, Work hours and App usage reports) |
| `orbit.events` | 5m | 30s | all Windows (agent 0.2.4) | JSON object | `device_events` (device Events tab): blue screens, app crashes / hangs (USB events moved to `orbit.usb`) |
| `orbit.usb` | 1m | 30s | all Windows and Linux (agent 0.3.1) | JSON object | `device_events` (device Events tab): USB and peripheral events, also plugged in while the PC was off (`docs/usb-events.md`); unchanged values are not stored (heartbeat 1h) |
| `orbit.clipboard` | 1m | 30s | all Windows (the tray app with the copy report) | JSON object | `clipboard_events` (Reports > Copy-paste): copies in every session and files copied to USB drives, at most 200 per run (`docs/clipboard-report.md`); unchanged values are not stored (heartbeat 1h) |
| `orbit.power` | 15m | 30s | all Windows | JSON object | `Device.hardware.wake` (app/wake.py): "Can be woken" on the device page, the Power menu, the Sleep warning and `GET /devices?wake=`; read by the host sync, not the 30 s refresh; unchanged values are not stored (heartbeat 1h) |
| `orbit.doctor` | 5m / 1h | 30s | all Windows (PC Helper 0.7.3+, template "Orbit Doctor" linked by "Orbit Windows") | JSON object | Orbit Doctor's last run, repairs, checks in back-off and what it only reported (`docs/orbit-doctor.md`); kept in Zabbix only for now (the backend does not read it yet) |
| `orbit.antivirus` | 10m / 1h | 30s | all Windows (T11) | JSON object | `DeviceDetail.security.orbit_av`: Orbit on Windows Security's allowed list, other antivirus, Defender detections of Orbit files (alert "Antivirus acted on an Orbit file"); `docs/setup/antivirus-allow-pc-helper.md` |
| `orbit.neighbors` | 15m | 30s | all Windows (agent 0.2.4) | JSON object | network discovery ("Unknown devices" on Pending): the PC's ARP table, merged over all approved PCs |
| `orbit.policy` | 5m | 30s | all Windows (agent 0.3.0) | JSON object | restrictions (Phase 3): required vs actual and state per setting, USB devices, blocked items (`docs/policy-contract.md` section 3) |
| `orbit.outside` | 2m | 30s | **outside-checker PC only** | JSON object | `Line.static_ip_checks[].outside_ok / latency_ms`, `Line.outside_ok`, req 11, 26 |
| `orbit.linecheck["{$ORBIT.LINE.TARGETS}"]` | 30s | 12s | **line-checker PC only** ("Orbit Line Checker", linked by the backend) | JSON object + dependent numeric items per IP | trading lines: `Line.state`, `probe_checks`, market-hours uptime, req 26 |
| `orbit.internet.detail` | – (on demand / test) | 5s | – | JSON object | troubleshooting only |

The agent-wide `Timeout=10` in `zabbix_agent2.conf` covers the items that don't set their own timeout.
The typical runtime on the dev PC is below 1.5 s per item, including about 0.2 s for powershell.exe to start (see "Measured").

The item timeouts above are set on the items in `infra/zabbix/orbit-windows-template.yaml`. In Zabbix 7.0 the server sends them to the agent; without them the global default of 3s applies.

Auto-registration: `HostMetadata=orbit;<role>;key=<device_key>`, where role is `pc`, `server` or `rdp_server` and `device_key` is the same value as in `orbit.inventory`. `HostInterface` is the PC's own IPv4 towards Orbit (required behind the VM's NAT). The actions (`infra/zabbix/README.md`) are:
- metadata contains `orbit;pc` or `orbit;server` → add the host to `Orbit/Pending` and link the "Orbit Windows" template
- metadata contains `orbit;rdp_server` → link "Orbit Windows" and "Orbit RDP Server" (this one holds `orbit.sessions`)
- metadata contains `;outside_checker` (e.g. `orbit;pc;outside_checker;key=...`) → also link "Orbit Outside Checker" (holds `orbit.outside`)
- "Orbit Line Checker" (holds `orbit.linecheck[...]`) is not linked by an action: the backend links it to the checker PC when a trading line names that PC (see `orbit.linecheck` below).
- metadata contains `orbit;linux` (`orbit;linux;<pc|server>;key=<device_key>`, the Linux agent) → add the host to `Orbit/Pending` and link "Orbit Linux" (see "Linux agent" below)

Standard Zabbix Windows items stay in use for CPU, RAM (`system.cpu.util`, `vm.memory.size[pused]`), network traffic per NIC (`net.if.in/out` → `rx_bps/tx_bps`), uptime (`system.uptime`) and ping. Logon events come from `orbit.logons` (not a Zabbix `eventlog[]` item, which would send every raw event). The Orbit items only add what Zabbix doesn't have out of the box.

---

## orbit.inventory (5m, stored on change / 1h)
```json
{"hostname":"WIN-OBU4J742GQC","fqdn":"WIN-OBU4J742GQC","domain":null,"workgroup":"WORKGROUP","part_of_domain":false,
 "logged_in_user":null,"manufacturer":"Gigabyte Technology Co., Ltd.","model":"B760M H",
 "bios_serial":"Default string","bios_serial_is_placeholder":true,"system_uuid":"03FF0210-04E0-0506-9E06-850700080009",
 "baseboard_serial":"Default string","device_key":"03FF0210-04E0-0506-9E06-850700080009","device_key_source":"system_uuid",
 "bios_version":"F7","chassis":"desktop","chassis_types":[3],
 "cpu":"Intel(R) Core(TM) i5-14600K","cpu_cores":14,"cpu_threads":20,"ram_gb":32,
 "memory_modules":[{"slot":"DDR5-A1","size_gb":16,"speed_mhz":4800,"manufacturer":"Corsair","serial":"00000000"}],
 "disks":[{"name":"C:","size_gb":243.7,"free_gb":177.6,"media":"ssd"}],
 "physical_disks":[{"model":"...","serial":"...","size_gb":238.5,"media":"nvme","health":"healthy","operational_status":"OK",
                    "predict_failure":false,"temperature_c":41,"wear_pct":6,"power_on_hours":9000,"read_errors":0,"write_errors":0}],
 "os":{"name":"Microsoft Windows Server 2022 Standard","version":"10.0.20348","display_version":"21H2","build":"20348.xxxx",
       "architecture":"64-bit","product_type":"server","install_date":"2024-..Z","last_boot_at":"2026-09-22T..Z"},
 "windows_activation":{"status":"notification","status_code":5,"channel":"Retail",
                       "product":"Windows(R), ServerStandard edition","partial_key":"7VCXY"},
 "uptime_seconds":201234,"agent_version":"0.1.0","collected_at":"2026-09-25T04:53:49Z"}
```
- Contract fields: `manufacturer, model, cpu, cpu_cores, ram_gb, disks[{name,size_gb,free_gb,media}], bios_serial` → `hardware`, and `os{name,version,build,install_date,last_boot_at}` → `os`.
- `media` values: `ssd | hdd | nvme | usb | scm | virtual | unknown`. The media type needs SYSTEM or admin rights. As a normal user it is `unknown`.
- `memory_modules` and `physical_disks` feed the hardware-change alert (req 22), e.g. a RAM stick or disk removed.
- **Disk health (agent 0.2.3+, req 28):** each `physical_disks` entry also carries `health` (`healthy | warning | unhealthy | unknown`, from `MSFT_PhysicalDisk.HealthStatus`), `operational_status` (text, e.g. `OK`, `Degraded`, `Predictive Failure`), `predict_failure` (SMART, `root\wmi MSStorageDriver_FailurePredictStatus`; `null` when it cannot be mapped to a disk or read) and, when readable as SYSTEM, the reliability counters `temperature_c`, `wear_pct`, `power_on_hours`, `read_errors`, `write_errors` (uncorrected). A missing counter is `null`; a normal user (no admin) gets `health` but usually `null` for prediction and the counters. The backend (`app/disk_health.py`) turns these into a state per disk and per device (Security page + device "Disks" card). Agents before 0.2.3 omit these fields, and Orbit shows "Needs agent 0.2.3".
- **Identity:** use `device_key` as the device identity instead of `bios_serial` directly. Many desktop boards report a placeholder serial. This dev PC's Gigabyte board returns `"Default string"`, which is not unique. `device_key` takes the first real value of: BIOS serial, then SMBIOS UUID, then baseboard serial, then the MAC of the first physical NIC. `device_key_source` says which one was used.
- `logged_in_user` is the console user (`DOMAIN\user`). It is null on an RDP server with no one at the console. RDP users come from `orbit.sessions`.
- `chassis` (for the Pending page's type guess, `backend/app/type_guess.py`) comes from `Win32_SystemEnclosure.ChassisTypes` (`chassis_types` holds the raw SMBIOS numbers):
  - `vm` first, when the manufacturer + model says Virtual Machine / VMware / VirtualBox / QEMU / KVM / Xen / Hyper-V (Hyper-V guests report a desktop chassis)
  - `rack`: 23 (Rack Mount Chassis)
  - `server`: 17 main system, 18–21 expansion / sub-chassis, 22 storage, 25 multi-system, 28 blade, 29 blade enclosure
  - `laptop`: 8, 9, 10, 11, 14, 30, 31, 32 (portable, laptop, notebook, hand-held, sub-notebook, tablet, convertible, detachable)
  - `desktop`: 3, 4, 5, 6, 7, 13, 15, 16, 24, 34, 35, 36 (desktop, low-profile, pizza box, mini tower, tower, all-in-one, space-saving, lunch box, sealed-case, embedded, mini PC, stick PC)
  - `other`: any other reported value except 2; `unknown`: nothing reported or only 2 ("Unknown")
  - A tower **server** reports 7 (tower) or 17, so it can come out as `desktop`; the admin confirms the type on approval anyway. This dev PC (Gigabyte B760M H, Server 2022, 3 users) reports `desktop` (3), so its guess is `shared_pc`.
- Adding `chassis` needs a rebuilt installer package (the collector ships in the agent zip). Older agents send no `chassis`; the guess then falls back to OS + RDP role.
- `windows_activation` (agent 0.2.1+; stored as `Device.os.windows_activation`, shown on the device page, the device list and the Security page):
  - Read from CIM `SoftwareLicensingProduct`, filtered in WMI to Windows itself (`ApplicationID='55c92734-d682-4d71-983e-d6ec3f16059f' AND PartialProductKey IS NOT NULL`, so Office and other products are skipped), only the needed properties. The licensed row wins when there are several; add-ons (`LicenseIsAddon`, e.g. ESU) are skipped.
  - `status` from `LicenseStatus`: 0 `unlicensed`, 1 `licensed`, 2 / 3 / 4 / 6 `grace` (out-of-box, out-of-tolerance, non-genuine, extended), 5 `notification` (the "Activate Windows" notice; this dev PC), anything else `unknown`. No Windows product key installed at all: `unlicensed`. Query failed or took too long: `unknown` with the other fields null.
  - `channel` from `ProductKeyChannel` / `Description`: `Retail`, `OEM`, `Volume KMS` (GVLK), `Volume MAK`, `Volume KMS host`, `Evaluation`.
  - `partial_key` is only the 5-character `PartialProductKey`; the full product key is never read or sent (the backend also drops anything that looks like a full key).
  - Timing: the query runs on a second runspace while the rest of the inventory is read (cap 6 s, CIM timeout 5 s), because it can take 1–5 s when the Software Protection service has to start. On this PC it took 0.1 s and the item stayed at ~1.45 s (1.44 s before).
  - Older agents send no `windows_activation`: the device list shows "Not reported" and `GET /devices?activation=unknown` lists them.
- **Monitors, keyboards / mice, printers, cable or Wi-Fi (agent 0.2.4)** — shapes in `docs/api-contract.md` ("New agent data"), kept by `app/pc_inventory.py`:
  ```json
  "monitors":[{"manufacturer":"Dell","model":"DELL P2419H","serial":"CN0ABC12","year":2021}],
  "peripherals":{"keyboards":[{"name":"HID Keyboard Device"}],"mice":[{"name":"HID-compliant mouse"}]},
  "printers":[{"name":"HP LaserJet Pro M404","driver":"HP LaserJet Pro M404-M405 PCL 6 (V3)","port":"IP_192.168.5.240","network":true,"default":true,"shared":false}],
  "network_link":{"kind":"wifi","wifi":{"ssid":"Office-5G","signal_pct":72,"band":"5 GHz","rx_mbps":866.7,"tx_mbps":720}}
  ```
  - `monitors`: `root\wmi WmiMonitorID` (EDID) of the active monitors; the 3-letter maker code becomes a name for common makers (DEL → Dell, SAM → Samsung, ...). Needs SYSTEM or admin: a normal user gets `[]`.
  - `peripherals`: `Win32_Keyboard` / `Win32_PointingDevice` (present devices only), one entry per name; the virtual keyboard and mouse of every Remote Desktop session (`TERMINPUT_BUS`) are skipped.
  - `printers`: from the registry, not `Win32_Printer` (the spooler query took 0.7 s on the dev PC and does not show the users' own printer connections to SYSTEM): machine printers (`HKLM\SYSTEM\CurrentControlSet\Control\Print\Printers`), the signed-in users' connections (`HKU\<SID>\Printers\Connections`, `\\server\printer`) and each user's default printer. Skipped: printers Remote Desktop brings from the client (`(redirected 2)`, port `TS001`) and the built-in virtual ones (Print to PDF, XPS, OneNote, Fax). `network` = the network attribute or an IP / WSD / `\\server` port. At most 50.
  - `network_link`: the media of the cards that are up (virtual, VPN, Bluetooth adapters skipped): `ethernet`, `wifi`, `both` or `none`. For Wi-Fi, `netsh wlan show interfaces` (English Windows) gives the SSID, signal, band (or the channel: above 14 = 5 GHz) and link speeds — nothing else: never the Wi-Fi password or the saved profiles. netsh runs only on a PC with a Wi-Fi card that is up. (Windows 11 24H2 may hide the SSID from netsh without location access: then `ssid` is null.)
  - Timing: +60 ms (inventory 1.44 → 1.52 s warm on the dev PC).

## orbit.ips (2m, stored on change / 10m)
```json
[{"interface":"Ethernet","description":"Realtek PCIe GbE Family Controller #2","family":"ipv4","ip":"192.168.5.67","prefix":24,
  "mac":"10:FF:E0:06:9E:85","gateway":"192.168.5.1","dhcp":false,"apipa":false,"speed_mbps":1000}]
```
- Covers interfaces that are up, excluding loopback and tunnel adapters. It lists all IPv4 and non-link-local IPv6 addresses.
- The list is sorted so that IPv4 entries with a gateway come first. Item 0 is `primary_ip`.
- The extra fields (`description, family, apipa, speed_mbps`) are optional for the backend.

## orbit.software (5m, stored on change / 6h)
```json
[{"name":"Google Chrome","version":"154.0.8037.57","publisher":"Google LLC","installed_on":"2026-09-23","scope":"machine"}]
```
- Reads the 64-bit and 32-bit HKLM Uninstall keys (`scope:"machine"`), plus `HKEY_USERS\<SID>` of users who are **logged on at that moment** (`scope:"user"`, e.g. per-user Zoom, AnyDesk or VS Code).
- HKCU of users who are logged off is not loaded, so the service can't see it. Per-user installs of those users show up at the next run after they log on.
- Skips system components, child entries (`ParentKeyName`), updates, hotfixes and KBs. De-duplicates by name + version.
- New-software alert (req 23): diff the list against the previous value and match names such as `AnyDesk|TeamViewer|uTorrent|BitTorrent|qBittorrent|Steam|Epic Games`.

## orbit.ports (5m, stored on change / 10m)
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

On the trading LAN (no gateway, no internet on purpose) `lan_only` is normal. The backend marks a device `internet_expected: false` when all its IPs are in networks whose purpose is `trading` (Networks page); its `lan_only` is then shown neutral ("LAN only (expected)"), counted apart in `/overview`, and the template trigger *LAN only for 5 minutes* (tag `scope=internet`) is left out of its health. The trigger itself still fires in Zabbix (see PROGRESS follow-ups).

Because the agent sends this value only when it can reach the Orbit server, an `offline` value usually arrives late: the agent buffers it on disk (`EnablePersistentBuffer`) and sends it later. The dashboard's live "offline" comes from the agent being unavailable / no data.

`orbit.internet.detail` (the same script with `-Detail`) prints this breakdown:
```json
{"ip":"192.168.5.67","gateway":"192.168.5.1","checks":{"tcp_1_1_1_1":true,"tcp_8_8_8_8":true,"http_msft":true,"gateway_ping":true,"gateway_arp":true},"state":"internet_ok"}
```

## orbit.users (60s, every PC and server)
Same script as `orbit.sessions` (`sessions.ps1 -Users`). One JSON object: machine totals plus one entry per user session.
```json
{"v":1,"collected_at":"2026-09-25T08:51:03Z","cpu_count":20,"mem_total_mb":32535,"gpu":true,
 "cpu_window_s":60.1,"cpu_note":null,
 "users":[{"session_id":5,"username":"SUJEET","domain":"WIN-OBU4J742GQC","state":"active","winstation":"RDP-Tcp#3",
   "client_name":"DESKTOP-EGCKPSS","client_ip":"192.168.5.101","logon_at":"2026-09-25T03:10:02Z","connect_at":"2026-09-25T03:10:01Z",
   "disconnect_at":null,"last_input_at":"2026-09-25T08:47:19Z","idle_seconds":224,
   "cpu_pct":7.0,"mem_mb":8106.4,"process_count":76,"disk_read_bps":3042561,"disk_write_bps":2557724,"gpu_pct":0.0,"connections":12,
   "top_apps":[{"name":"node","count":1,"cpu_pct":6.0,"mem_mb":692.6},{"name":"Code","count":19,"cpu_pct":0.0,"mem_mb":3875.4}],
   "foreground":null,
   "processes":[{"name":"Code","title":"sessions.ps1 - Orbit","cpu_pct":0.0,"mem_mb":3875.4,"count":19}]}]}
```
- Runs on **every** Windows machine (template "Orbit Windows"). A PC normally has one entry (the console user); fast user switching or an RDP session into the PC gives more. An empty `users` array means no one is logged in.
- Per-user numbers cover **all** processes of the session (system ones like dwm and explorer included, the Orbit helper excluded from the app lists):
  - `cpu_pct`: share of the **whole machine** since the previous run (like `orbit.sessions`), `null` only when the session's processes can't be opened (a normal user testing by hand). When the previous run left no usable sample (first run, `users-cpu.json` missing / unreadable / not writable, or runs less than 5 s or more than 15 min apart) the script takes two samples 1.5 s apart (`-SampleMs`) in the same run instead, so the values are never all empty (agent 0.2.1; before, every value stayed `null` as long as the cache could not be used).
  - `mem_mb`: sum of the working sets.
  - `process_count`: number of processes in the session.
  - `disk_read_bps` / `disk_write_bps`: bytes per second from the per-process I/O counters (`GetProcessIoCounters`, the same numbers as the "IO Data Bytes" perf counter). Windows counts file, disk and device I/O here, and some network I/O too, so treat it as "I/O activity", not pure disk. `null` on the first run.
  - `gpu_pct`: from the "GPU Engine" perf counters (`Utilization Percentage`, 100 ns timers, delta since the previous run). For each GPU engine the session's processes are added up; the value is the busiest engine, capped at 100 (what Task Manager shows). `null` when the PC has no such counters (`gpu:false`, e.g. no WDDM 2 driver) or on the first run.
  - `connections`: established TCP connections (IPv4 + IPv6, loopback excluded) owned by the session's processes, read with `GetExtendedTcpTable` (the data behind `Get-NetTCPConnection -State Established`, about 400 ms faster). **This is a proxy for network activity, not bytes**: Windows has no reliable per-user or per-process byte counter without ETW tracing or a filter driver (decision in `docs/project/DECISIONS.md`). Machine-wide traffic stays in `net.if.in/out`.
  - `top_apps`: the 8 busiest program names (CPU first, then memory), each `{name, count, cpu_pct, mem_mb}`.
- `processes`, `foreground`, state, idle and the WTS fields are exactly as in `orbit.sessions` below. `idle_seconds` is `null` when no input time is known (a console session without the session helper).
- `screens` (agent 0.3.0, per user entry): `[{w, h, primary}]`, the screens of that session (width x height in pixels, primary flag) from `[System.Windows.Forms.Screen]::AllScreens`, written by the session helper into its idle file (`<session_id>.json`, key `screens`) and passed through by `sessions.ps1`. A Remote Desktop session with several monitors lists them too. `null` when the helper is older or not running there (disconnected sessions have no fresh helper file); agents before 0.3.0 don't send the key. Sizes are in the helper's own DPI scale (the helper is not DPI aware, so a scaled display can show a smaller size). Backend: `LiveUser.screens`, `DeviceUserOut.screens`, and `DeviceSummary.monitors_count` (the EDID count of `orbit.inventory` `monitors` when it has entries, else the largest session screen count).
- `helper_version` (agent 0.3.0, per user entry, e.g. `"0.3.0"`): the agent version of the session helper running in that session, from its idle file; `null` when the helper is older than 0.3.0 (it doesn't write the field) or not running there. Agents before 0.3.0 don't send the key at all. Backend (`app/device_users.py`): `DeviceUserOut.helper_version`, and `helper_note` ("Old session helper: work hours for this user may be missing until they sign out once") when the key is sent and the helper is older than the device's agent, or missing for more than 3 minutes after the logon. Shown under the user name in the device's Users tab.
- Machine totals: `cpu_count` = logical processors (the `cpu_pct` base), `mem_total_mb` = physical RAM (`GlobalMemoryStatusEx`).
- `cpu_window_s`: seconds the CPU / I/O / GPU values are averaged over (about 60, or about 2 for the in-run sample); `null` when nothing was measured. `cpu_note`: why the previous run's sample was not used (`null` when it was), e.g. `"no sample from a previous run"`, `"previous sample 900 s old"`, `"previous sample unreadable: …"`, `"sample not saved: …"` (the cache write error, so a live PC shows what went wrong). `users` stays the last key: `orbit.sessions` cuts it out of the saved text.
- Cache: `cache\users-cpu.json` holds the previous CPU time, I/O bytes and GPU raw values per process. `cache\users-last.json` holds the last output; `orbit.sessions` reuses it when it is less than 90 s old, and `orbit.users` itself when it is less than 10 s old, so RDP servers that poll both keys measure only once. Both files are in the cache folder (SYSTEM + Administrators only), because they contain user names and window titles.
- **Size guard** (Zabbix text limit 64 KB): above about 60 KB, in this order: titles and `foreground` are dropped, `processes` is cut to 8 per user, `processes` is dropped (the backend then shows `top_apps` in the RDP view), `top_apps` is cut to 3, then dropped. The per-user totals are never dropped.
- Backend: `DeviceDetail.users` (with the client PC matched like RDP sessions), `DeviceDetail.users_totals` (incl. `cpu_window_s`), `DeviceSummary.users_count`, and the per-user bars of `/rdp/servers`. Values older than 3 minutes count as no data. On RDP hosts (RDP servers, shared PCs, and PCs / servers with sessions from other machines) the RDP session list (`RdpSession`) is built from this item, and from `orbit.sessions` only when `orbit.users` has no fresh value.

## orbit.sessions (60s, RDP servers)
The older, array-only form of `orbit.users` (same script, no `-Users`): the `users` array on its own. Its entries carry the per-user fields too, which older backends ignore. It reuses a fresh `orbit.users` result (see above) and only measures by itself (with its own `cache\sessions-cpu.json`) when `orbit.users` is not running.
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
- `cpu_pct`: average share of the **whole machine** since the previous run (about 60 s), based on process CPU times saved in `cache\sessions-cpu.json`; without a usable previous sample, over a 1.5 s sample in the same run (see `orbit.users`).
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
- Reads `C:\ProgramData\Orbit\idle\*.json`, which the session helper writes every 30 s. Files older than 3 min are ignored, and files older than 24 h are deleted. (The helper's `*.activity` files in the same folder are for `orbit.activity`.) For `orbit.sessions` / `orbit.users` a helper file counts only for its own user's session (the session's user from WTS), and its `helper_pid` hides a process only in that session (agent 0.2.6).
- A file is trusted only if its NTFS owner is the user named in it (or Administrators/SYSTEM).
- Backend: `DeviceSummary.last_input_at` = the newest `last_input_at` across the entries.

## orbit.security (5m, stored on change / 1h)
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
- **Agent 0.2.4:** `bitlocker`, `local_admins`, `screen_lock`, `firewall` (shapes in `docs/api-contract.md`). Each part is read on its own; a denied or missing source gives `unknown` / `null` for that part only, never a failed item.
  ```json
  "bitlocker":{"volumes":[{"drive":"C:","protection":"on","status":"Fully encrypted","method":"XTS-AES 128"}],"system_drive":"on","reason":null},
  "local_admins":[{"name":"PC\\Administrator","kind":"user","source":"local","sid":"S-1-5-21-...-500"}],
  "screen_lock":{"enabled":true,"timeout_seconds":600,"source":"policy","users_checked":0,"users_without_lock":0},
  "firewall":{"domain":true,"private":true,"public":true,"active":["private"]}
  ```
  - **BitLocker:** `root\cimv2\Security\MicrosoftVolumeEncryption Win32_EncryptableVolume` (fixed volumes with a letter; `ProtectionStatus`, `ConversionStatus`, `EncryptionMethod`). Needs SYSTEM / admin: a normal user gets `system_drive: "unknown"`, `reason: "access_denied"`. No such namespace (Windows Server without the BitLocker feature, like the dev PC): `system_drive: "off"`, `reason: "not_installed"`.
  - **Local admins:** members of the group with SID `S-1-5-32-544` (the name differs by language) via `NetLocalGroupGetMembers` level 2 (C#, compiled once and cached like the other collectors). Not `Get-LocalGroupMember`, which fails for the whole group when one member is an orphaned SID; such a member is listed by its SID with `source: "unknown"`. `source`: `local` (this PC's accounts, `BUILTIN`, `NT AUTHORITY`), `azure` (SID `S-1-12-1-…` or `AzureAD\`), else `domain`. Works as a normal user. `null` when the group could not be read.
  - **Screen lock:** first the machine policy "Interactive logon: Machine inactivity limit" (`HKLM\...\Policies\System\InactivityTimeoutSecs` > 0 → `source: "policy"`). Otherwise the screen saver of every interactively signed-in user (hives with a `Volatile Environment` key, so service accounts are skipped): the user's Group Policy (`Software\Policies\Microsoft\Windows\Control Panel\Desktop`) wins over their own setting (`Control Panel\Desktop`); it locks when a screen saver is set, active, secure and has a timeout. On = every signed-in user locks (the longest timeout); `none` = nobody's screen locks; `user` = some do, some don't (`users_without_lock`); `unknown` = nobody signed in or nothing readable (a normal user reads only their own hive).
  - **Windows Firewall:** `HNetCfg.FwPolicy2` (the state in effect, Group Policy included; `active` = the profiles in use now). If it fails, the registry: the Group Policy value wins over the local one, and a stopped firewall service (`mpssvc`) means off. (The dev PC has the firewall off on every profile.)
  - Timing: +70 ms (security 0.50 → 0.57 s warm).
- **Fixed in 0.2.4:** the cache file `wu.json` (and the logons cursor, the session helper's file and the sessions CPU cache) is swapped in with `[IO.File]::Replace(tmp, path, [NullString]::Value)`. Before, `$null` was passed, which PowerShell turns into `""`: Replace then failed with "The path is not of a legal form" every time the file already existed, so `wu.json` was never refreshed after its first write, the `orbit.logons` cursor never moved (each run re-read the same window, at most 200 events), and the session helper wrote a new GUID-named file every 30 s.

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
  | 4800 / 4801 | `lock` / `unlock` | always (needs the "Other Logon/Logoff Events" audit policy, off by default: the installer turns on its Success part; Orbit Live also pushes these at once, docs/live-updates.md) |

- Skipped users: machine accounts (`...$`), SYSTEM, LOCAL SERVICE, NETWORK SERVICE, ANONYMOUS LOGON, `DWM-*`, `UMFD-*`. For an admin's linked logon pair (two 4624s, filtered + elevated token) only the first is kept.
- `source_ip` / `source_host` come from 4624/4625 `IpAddress` / `WorkstationName`. `-`, loopback and empty values become `null`. `logon_type` is `null` for 4647, 4800 and 4801. `logon_id` is the hex `TargetLogonId` (`null` for 4625). `session_id` (newer agents): the Windows session of a 4800 / 4801 (`SessionId`), `null` for every other event; the Users tab matches a lock to its session with it.
- **Cursor:** `cache\logons-cursor.json` holds the time and record id of the last event read. The first run looks back 24 h; a cursor older than 7 days is ignored. At most 200 events are printed per run (the rest come next run), and reading stops after 3 s, so the item never hangs.
- The query is a structured XPath query (`EventLogReader`), which filters the logon type inside the event log service. `Get-WinEvent -FilterHashtable` can't filter on `LogonType` in PowerShell 5.1 and has no read timeout.
- **Rights:** the Security log needs LocalSystem (the agent) or admin. As a normal user the output is `[]` and a note goes to stderr.
- Backend: pulls the item's text history (not only the last value, because each value holds only the new events) every 2 min and stores `LogonEvent` rows, de-duplicated on `(device, at, event, username, logon_id)`. After a backend restart it re-reads the last 24 h.

## orbit.activity (5m, agent 0.2.4)
```json
{"day":"2026-09-30","users":[{"username":"pankaj","domain":"WIN-OBU4J742GQC","first_active_at":"2026-09-30T03:40:12Z",
  "last_active_at":"2026-09-30T12:31:05Z","active_seconds":25840,"idle_seconds":4210,
  "apps":[{"app":"excel","title":"Microsoft Excel","seconds":9120},{"app":"xts.tws","title":"XTS Trader Workstation","seconds":7240}]}],
 "collected_at":"2026-09-30T12:35:00Z"}
```
- Work hours and app usage of **today** (India day, UTC+5:30, whatever the PC's time zone), per Windows user, all of the user's sessions of the day added up. Every value is today's total so far: the backend overwrites the day's rows with the newest value (never adds), so a value read twice or a missed one does no harm.
- **Where the numbers come from:** the session helper (`OrbitSessionHelper.ps1`, every 30 s in each user session) keeps `C:\ProgramData\Orbit\idle\<session_id>-<user SID>.activity` (same folder and rules as its idle file: a user can create files there but not list the folder or read other users' files; the helper finds its own file by name and continues it after a restart the same day):
  ```json
  {"v":1,"user":"WIN\\pankaj","user_sid":"S-1-5-21-...","session_id":3,"day":"2026-09-30","first_active_at":"...","last_active_at":"...",
   "active_seconds":25840,"idle_seconds":4210,"pending_idle_seconds":0,"apps":[{"app":"excel","title":"Microsoft Excel","seconds":9120}],
   "tick_at":"...","written_at":"..."}
  ```
  - Each tick adds the time since the previous tick: as **active** when there was keyboard / mouse input within the last 5 minutes, else as **pending idle**. Pending idle becomes idle when the person is active again the same day; the time after the last activity (gone home, PC left signed in) never counts as idle. A gap longer than 3 ticks (PC asleep, helper stopped) counts as nothing. A new IST day starts from zero.
  - `first_active_at` / `last_active_at` are the first and last input times of the day.
  - `apps`: the foreground program's seconds while active: the process name (lower case) and the program's own description from its file (`FileDescription`, e.g. "Microsoft Excel"; read with `QueryFullProcessImageName`, which also works for programs that run as admin). No window titles, keystrokes or screen contents are kept. The lock screen (`LockApp`, `LogonUI`) is not an app. More than 150 programs in a day go to `(other)`.
  - From 0.2.4 on, a running helper notices when an agent update replaced its script (file time changed), starts the new one through `OrbitSessionHelper.vbs` and ends itself, so the new code runs in every signed-in session within a minute. Helpers of 0.2.3 and older don't do that: after the 0.2.3 → 0.2.4 update they keep running until the user signs out, so work hours start at the next sign-in (unless the installer's upgrade restarts them).
- **Collector** `activity.ps1`: reads today's `*.activity` files and adds them up per user SID (the name is the part after `DOMAIN\`, `domain` the part before). A file counts only when it is named `<session>-<SID>.activity` and that SID equals both its `user_sid` and its NTFS owner (SYSTEM / Administrators as owner are accepted: the built-in Administrator's helper writes them); the user name is translated from that SID (the SID itself when Windows can't resolve it) and the file's own `user` field is ignored (agent 0.2.6, security review B4), so nobody can write numbers under someone else's name. Files of other days are ignored and, as SYSTEM, deleted after 3 days. Top 50 apps per user; above 60 KB the app lists are cut to 20, 10, 5, then dropped (the per-user totals never are).
- Backend (`app/pc_data.py`, every 5 min): the history since the previous run (the first run after a start: the latest value only) → `user_activity_days` / `app_usage_days`, newest value per device and day wins. An app that dropped out of the top 50 keeps its last stored seconds. Rows are kept 400 days.

## orbit.events (5m, agent 0.2.4)
```json
{"events":[{"kind":"usb_connected","at":"2026-09-22T21:50:48Z","title":"USB drive connected: HP USB Flash Drive (62.5 GB)",
            "detail":{"vendor":"HP","model":"USB Flash Drive","serial":"25123046851539","size_gb":62.5,"source":"partition_log"},
            "key":"usb:e084596f5bb5fbc5a30c"},
           {"kind":"app_crash","at":"2026-09-29T12:23:29Z","title":"XTS.TWS.exe crashed",
            "detail":{"app":"XTS.TWS.exe","version":"1.160.7.964","module":"KERNELBASE.dll","exception_code":"c0020001","path":"E:\\TWS_x64\\XTS.TWS.exe"},
            "key":"app_crash:f86870a8d27466612c54"}],
 "collected_at":"2026-09-30T07:35:30Z","sources":{"app":"ok","bsod":"ok","usb":"ok"}}
```
(real events of the dev PC: the trading app XTS.TWS crashes, and the USB stick used to install Windows.)
- Events **new since the previous run**, oldest first; each has a stable `key` (kind + a hash of the log record), which the backend stores once per device.

  | `kind` | Source | Kept |
  |---|---|---|
  | `bsod` | System log, `Microsoft-Windows-WER-SystemErrorReporting` 1001 ("rebooted from a bugcheck") | stop code (e.g. `0x00000124`) and its name for common codes (`WHEA_UNCORRECTABLE_ERROR`; 0x124 and 0x101 often mean the CPU), the dump file |
  | `app_crash` | Application log, `Application Error` 1000 | program, version, failing module, exception code, path |
  | `app_hang` | Application log, `Application Hang` 1002 | program, version, path |
  | `usb_connected` | see below | maker, model, serial number, size |

- **USB storage — why this source:** `Microsoft-Windows-Partition/Diagnostic` event **1006** is written on every disk arrival, is **on by default** since Windows 10 1709 / Server 2019, needs no audit policy and no extra logging, is readable without admin, and carries the maker, model, serial number and size. Only `BusType` 7 (USB) is used, and not the removal record (empty partition table and boot sector). One plug-in writes several 1006 records (arrival, partition rescans), so a device counts once per 15 minutes. Fallback when that log does not exist (older Windows): `Microsoft-Windows-Kernel-PnP/Configuration` 410 ("device … was started") for `USBSTOR\` devices, maker / model / serial from the device id. Not used: `DriverFrameworks-UserMode/Operational` (off by default, as on the dev PC), the Security log's 6416 (needs the "Plug and Play Events" audit policy) and the `USBSTOR` registry times (SYSTEM only and only the last plug-in per device). Phones connected as MTP devices are not USB storage and are not listed.
- **Cursor:** `cache\events-cursor.json` holds, per log, the time and record id of the last event read, and when each USB serial was last reported (2 days). The first run looks back 30 days; at most 200 events per run (USB and blue screens first; the rest follow next run); reading stops after 4 s, so the item never hangs. `sources` says per source `ok`, `missing` (no such log), `denied` or `error`.
- Works as a normal user (System, Application and the two `Microsoft-Windows-*` logs are readable by interactive users).
- Backend (`app/pc_data.py`): the item history since the previous run (after a start: 24 h back) → `device_events`, one row per device and `key`. It also compares `local_admins` (from `orbit.security`) with the list seen last time and adds `admin_added` / `admin_removed` rows (and an Event "New admin account on <PC>: <name>").

## orbit.neighbors (15m, agent 0.2.4)
```json
{"collected_at":"2026-09-30T11:23:05Z","source":"api",
 "neighbors":[{"ip":"192.168.5.1","mac":"68:CC:AE:C4:26:D2","state":"reachable","interface":"Ethernet"},
              {"ip":"192.168.5.4","mac":"50:9A:4C:54:F3:B3","state":"stale","interface":"Ethernet"}]}
```
- The PC's **IPv4 neighbour (ARP) table** on its LAN cards: every device it has talked to on its own networks, with the MAC. Orbit merges the tables of all approved PCs into network discovery (`docs/api-contract.md`, "Discovery"). This is how discovery works behind the Orbit VM's VirtualBox NAT, where a scan from the VM sees every address as alive.
- `state`: `reachable` (confirmed within about the last minute), `stale` (learned earlier and not confirmed since; the transitional Probe and Delay states count as stale), `permanent` (a static entry). Unreachable and incomplete entries are left out.
- Left out as well: broadcast and multicast addresses and MACs, `0.0.0.0`, link-local `169.254.x.x`, the PC's own addresses, addresses outside the card's own subnet, all-zero MACs, and every virtual / VPN adapter (VirtualBox, VMware, VPN, TAP, WireGuard, FortiClient, Sophos, Bluetooth, WSL, Hyper-V Default Switch, ...). A Hyper-V `vEthernet` card counts only when it has a default gateway (the host's real LAN card behind an external switch).
- At most 1024 entries (reachable first, then by address). `interface` is the card's name.
- Source: `GetIpNetTable2` (iphlpapi; the same data as `Get-NetNeighbor`, without loading the NetTCPIP module), compiled once and cached like the other collectors (`source: "api"`). If that fails, `arp.exe -a` by its full path (`source: "arp"`; it shows no reachability, so every dynamic entry is `stale`, and only a type word starting with "stat" (static, statisch, statique) is `permanent`). `-ForceArp` forces the fallback for tests.
- Read-only, no network traffic, works as a normal user. On the dev PC: 68 neighbours on both LANs (3 reachable), 0.25 s including powershell.exe start-up; the native read, `arp.exe -a` and `Get-NetNeighbor` list exactly the same entries and states.
- Backend (`app/discovery.py`, each discovery run): the latest value of every **approved** agent's item (tables older than `ORBIT_DISCOVERY_MAX_AGE_DAYS`, 7, ignored), one find per MAC, a small built-in maker hint from the MAC prefix, matched to known devices by MAC (from `orbit.ips`) and IP. Only the latest value is used, so 7 days of history are plenty.

## orbit.policy (5m, agent 0.3.0)
```json
{"v":1,"agent":"0.3.0","edition":"Professional","policy_version":"3f1c0a9e7b2d4c11","fetched_at":"2026-10-04T10:00:05Z","applied_at":"2026-10-04T10:00:07Z","paused":false,
 "settings":{"usb_storage":{"mode":"enforce","required":"read_only","actual":"read_only","state":"restart_pending","detail":"Windows applies this fully after the next restart"},
             "screen_lock":{"mode":"enforce","required":"10","actual":"15","state":"drift","detail":"InactivityTimeoutSecs is 900, should be 600"},
             "cd_dvd":{"mode":"off","required":null,"actual":"allowed","state":"off","detail":null}},
 "unlocks":[],"usb_devices":[{"name":"SanDisk Cruzer USB Device","class":"DiskDrive","storage":true,"vid_pid":"0781:5567"}],
 "blocked":[{"at":"2026-10-04T09:58:00Z","setting":"remote_tools","what":"AnyDesk (anydesk.exe)"}],"errors":[]}
```
(`settings` always lists all 15 settings of the contract; three shown here.)
- The restrictions on the PC, in the shape of `docs/policy-contract.md` section 3. The task **Orbit\Orbit Policy** (`agent/policy/Orbit-Policy.ps1`, SYSTEM, at start-up, at every sign-in, every 15 min) fetches the policy and applies it; this item only reads.
- Per setting: `mode` / `required` = what the dashboard asked for, `actual` = the value read **now** (registry values, service start types, Wi-Fi filters, AppLocker / program guard) in the setting's own words (`other` when it matches none), `state` (`ok`, `drift`, `conflict`, `restart_pending`, `waiting_window`, `report_only`, `unlocked`, `not_supported`, `error`, `off`) and `detail`.
  - `drift`: an enforced value differs now (someone changed it; the task puts it back within 15 min). `conflict`: put back 3 or more times in 24 h. These two are decided here, from the values read now and the re-apply times in the engine's `state.json`.
  - `restart_pending`: a storage access rule (USB, CD/DVD, phones) or the per-direction RDP clipboard changed since the last boot (boot id).
  - `not_supported`, `waiting_window`, `unlocked`, `error` come from the engine's last run.
- `usb_devices`: USB devices present now (`Win32_PnPEntity`, "USB…" ids; hubs and composite parents left out, a pendrive's mass-storage parent merged into its disk), storage first, at most 50. So report-only mode shows which devices a block would hit.
- `blocked`: since the previous run, at most 50, each once (a cursor in `cache\policy-cursor.json`): programs the agent ended (remote tools, cloud drives), storage plugged in while its setting blocks it, and "would be blocked" items in report mode. Read the history, like `orbit.events`.
- `errors`: the engine's last run (e.g. "policy fetch: HTTP 404 (unknown_device); the cached policy stays in force", an unknown setting ignored), at most 20.
- Read-only, about 1 s (the USB list is bounded to 8 s); works as a normal user, who sees every setting `off` without the engine's state. Output stays under 60 KB. Tests: `agent/tests/Test-Policy.ps1`.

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

## orbit.linecheck (30s, line-checker PC only)
```json
{"checked_at":"2026-09-28T09:15:00Z","targets":[{"ip":"172.19.10.1","ok":1,"sent":5,"received":5,"loss_pct":0,"avg_ms":4.2,"max_ms":7}]}
```
- The trading lines' check (the Orbit host can't reach the trading gateways). A PC or server **on the trading network** pings them and reports through its normal agent connection. Template **Orbit Line Checker**, linked by the backend to the device a trading line names as its checker.
- Key `orbit.linecheck["{$ORBIT.LINE.TARGETS}"]`: the backend sets the host macro to every probe IP of the agent-method lines of that device on each line save, so a changed IP reaches the PC within seconds, without a reinstall. Empty macro: `C:\ProgramData\Orbit\line-targets.json` (manual fallback). At most 16 IPs.
- Per IP, all in parallel: 5 ICMP echoes, 200 ms apart, 1 s timeout; the whole run is bounded to about 8 s. `ok` is 1 when at least one echo came back. No admin rights needed. No targets → `{"targets":[],"error":"no targets file"}` and no network traffic.
- The discovery rule *Exchange IPs discovery* makes numeric dependent items per IP (`orbit.linecheck.ok[<ip>]`, `.ms[<ip>]`, `.max[<ip>]`, `.loss[<ip>]`, history 31 days, trends 400 days). The backend reads those (values older than 3 minutes = no data) for the line state, latency, loss and market-hours uptime (`app/exchange_lines.py`). Trigger: *line checker sent no data for `{$ORBIT.LINECHECK.NODATA}`* (3 m). Details: `infra/zabbix/README.md` → "Trading lines".

## orbit.switch.* (managed switches, SNMP, no agent)
Not agent items: SNMP `walk[]` items of the template **Orbit Switch SNMP** (`infra/zabbix/orbit-switch-snmp.yaml`), turned into JSON by JavaScript preprocessing. OIDs and the template choice per brand are in `infra/zabbix/README.md` ("Managed switches").
```json
// orbit.switch.ports (5m)
[{"index":10101,"name":"Gi1/0/1","descr":"GigabitEthernet1/0/1","alias":"Accounts 1","type":6,"admin":1,"oper":1,"speed_mbps":1000}]
// orbit.switch.fdb (5m): bridge port -> ifIndex, learned MACs (self entries dropped); vlan is null for BRIDGE-MIB rows
{"base_ports":{"1":10101},"fdb":[{"mac":"10:FF:E0:06:9E:85","port":1,"vlan":20}]}
// orbit.switch.lldp (15m)
{"local_ports":{"49":{"id":"Gi1/0/48","desc":"GigabitEthernet1/0/48"}},
 "neighbors":[{"local_port":49,"sys_name":"CORE-SW","port_id":"Te1/1/1","port_desc":"","chassis_id":"00 11 22 33 44 55","caps":["bridge","router"]}]}
// orbit.switch.model (1h): plain text, e.g. C9200L-48T-4G
```
- Backend (`map_switch_live` in `app/providers/zabbix.py`): keeps physical ports (ifType 6, 7, 62, 69, 117), joins traffic/errors from the base template's `net.if.*[<oid>.<ifIndex>]` items, maps bridge ports to ifIndex, and matches LLDP local ports by `lldpLocPortId`/`Desc` = `ifName`/`ifDescr` (else the number as ifIndex, then as bridge port). Switch hosts have no `agent.ping`; their `icmpping` item decides online/offline.

## Linux agent (agent/linux, its own version line: 0.1.0)
The Linux PCs and servers run Zabbix Agent 2 plus one Python collector, `agent/linux/collectors/orbit_collect.py` (UserParameters in `agent/linux/zabbix/zabbix_agent2.d/orbit-linux.conf`, run as the `zabbix` user; a root systemd timer refreshes the few root-only parts every 5 minutes). Full details: `agent/linux/README.md`; install: `docs/setup/08-linux-agent.md`.
- **Same keys, same JSON shapes** as the Windows items above, in template **Orbit Linux** (`infra/zabbix/orbit-linux-template.yaml`, same intervals and timeouts): `orbit.inventory`, `orbit.ips`, `orbit.software`, `orbit.ports`, `orbit.internet` (+ `.detail`), `orbit.users` (+ `orbit.users.count`), `orbit.idle`, `orbit.security`, `orbit.logons`, `orbit.neighbors`. The agent also answers `orbit.sessions`, but no Linux template polls it.
- **Not on Linux (yet):** `orbit.activity`, `orbit.events`, `orbit.policy`, `orbit.outside`, `orbit.linecheck[...]`. The dashboard hides what depends on them for Linux devices (no Activity / Events tabs, no restrictions).
- **Auto-registration:** `HostMetadata=orbit;linux;<pc|server>;key=<device_key>` (never contains `orbit;pc` / `orbit;server`, so the Windows actions don't catch it); action "contains `orbit;linux`" → `Orbit/Pending` + "Orbit Linux". `HostInterface` = the machine's IPv4 towards Orbit, PSK identity `orbit-agents`, as on Windows.
- **Linux differences in the JSON** (everything else is the Windows field with the same meaning):
  - `platform: "linux"` on the object items; `orbit.inventory` `os.family: "linux"` (the backend's "is it Linux" test, `app/linux.py`), `os.version` = `VERSION_ID`, `os.build` = the kernel, no `windows_activation` key; `disks[].name` is the mount point; `agent_version` is the Linux agent's own version (0.1.x): not comparable with the Windows 0.2.x / 0.3.x releases, so the Agent updates page lists Linux devices apart and no Windows rollout includes them (they update by running a newer Linux installer).
  - `orbit.inventory` `physical_disks[]` come from `smartctl` (`health` healthy / unhealthy, `operational_status` "OK" / "Predictive Failure"); the disk-health reasons then say "SMART reports …" instead of "Windows reports …".
  - `orbit.users`: `session_id` is a number made from logind's session id (the real one in `session_name`), plus `session_type` (`tty`, `x11`, `wayland`) and `service` (`sshd`, `gdm-password`, `xrdp-sesman`); `client_ip` / `client_name` = the SSH source. No `helper_version` (there is no session helper). A Linux device never becomes an RDP host: its remote sessions are SSH, so they create no `RdpSession` rows and no RDP client devices.
  - `orbit.logons`: plus `method` (`ssh`, `console`, `graphical`, `remote_desktop`). SSH logons come as `logon_type` 10 with `method: "ssh"`; the backend stores them as type **100** (`linux.SSH_LOGON_TYPE`, label "Remote (SSH)"), so they never count as Remote Desktop logons (reconnects, RDP client addresses). No `lock` / `unlock`.
  - `orbit.security`: `antivirus`, `windows_update`, `bitlocker` are null; Linux keys `updates` (apt / dnf counts), `disk_encryption` (LUKS), `firewall` `{tool, enabled, rules, input_policy}` (no domain / private / public), `local_admins` (who can become root). Shapes: `agent/linux/README.md` and `docs/api-contract.md` → "Linux devices".
  - `orbit.neighbors`: `source` is `ip` or `proc`.

## Measured on the dev PC (Server 2022, i5-14600K, run as a **normal user**, 2026-09-25)
| Key | Result | Cold ms | Warm ms | Output bytes |
|---|---|---|---|---|
| orbit.inventory | ok | 1447 | 1414 | 1336 |
| orbit.ips | ok | 185 | 179 | 436 |
| orbit.software | ok | 168 | 166 | 1387 |
| orbit.ports | ok | 631 | 598 | 7195 |
| orbit.internet | ok | 247 | 233 | 11 |
| orbit.sessions | ok | 1031 | 1042 | 3661 |
| orbit.users (3 users, re-measured 2026-09-25) | ok | 653 | 632 | 5888 |
| orbit.sessions reusing a fresh orbit.users | ok | – | 155 | 5791 |
| orbit.idle | ok | 174 | 175 | 109 |
| orbit.security | ok | 547 | 502 | 288 |
| orbit.logons | ok (empty: not admin) | 162 | 136 | 2 |
| orbit.outside | ok (no targets file) | 140 | 129 | 100 |
| orbit.outside (test targets 192.0.2.1 + 127.0.0.1) | ok | 1211 | 1202 | 264 |

The times include powershell.exe start-up. As SYSTEM, inventory also reads the physical-disk media type, sessions reads the CPU of every user's processes, and the QFE fallback returns data.

Agent 0.2.4, measured 2026-09-30 (same PC, normal user, `agent\tests\Test-Collectors.ps1`, ALL OK):

| Key | Result | Cold ms | Warm ms | Output bytes |
|---|---|---|---|---|
| orbit.inventory (+ monitors, keyboards / mice, printers, link) | ok: link=ethernet, 0 monitors (needs SYSTEM), RDP keyboard / mouse and redirected printers skipped | 1614 | 1555 | 1895 |
| orbit.security (+ BitLocker, admins, screen lock, firewall) | ok: bitlocker off (not_installed), 1 admin, screen lock off (none), firewall off on all profiles | 716 | 566 | 696 |
| orbit.activity | ok (1 user from the helper's file) | 192 | 196 | 208 |
| orbit.activity merge test (2 sessions, a faked file of another user and yesterday's file ignored) | ok | – | 214 | – |
| orbit.events | ok: first run 17 real events of 30 days (app crashes / hangs, 1 USB drive), warm run 0 new | 399 | 306 | 97 |
| session helper, 2 passes 2 s apart | ok: same idle file replaced, activity file continued (+2 s) | 304 | – | – |
| orbit.neighbors | ok: 68 neighbours (3 reachable, 65 stale) on Ethernet + Ethernet 2 | 330 | 247 | 6082 |
| orbit.neighbors (`-ForceArp`, arp.exe fallback) | ok: the same 68 entries (all stale: arp.exe shows no reachability) | 248 | 246 | 6070 |

## orbit.usb (1m)
```json
{"v":1,"events":[{"kind":"usb_at_boot","at":"2026-10-06T03:30:00Z","title":"Pen drive SanDisk Cruzer Blade 32 GB was plugged in while the PC was off (seen at boot)",
                  "detail":{"class":"storage","name":"SanDisk Cruzer Blade","vendor":"SanDisk","product":"Cruzer Blade","vid":"0781","pid":"5567","serial":"4C53...","unique_serial":true,
                            "size_bytes":32010928128,"drive":"E:","label":"PEN","fs":"FAT32","user":null,"source":"boot",
                            "window_from":"2026-10-05T13:02:00Z","window_to":"2026-10-06T03:30:00Z"},
                  "key":"usb:at_boot:07815567:1f2e3d4c5b6a:29345790"}],
 "present":2,"setup":{"at":"2026-10-06T03:31:00Z","ok":{"driverframeworks_log":true,"partition_log_size":true,"pnp_log_size":true,"audit_pnp":true}},
 "logs":{"partition":"ok","pnp":"ok","umdf":"ok","security":"ok"},"cleared":[],"error":null}
```
Kinds `usb_connected`, `usb_removed`, `usb_at_boot`, `usb_unseen`; the detail fields, how each layer works and the limits are in `docs/usb-events.md`.

## orbit.antivirus (10m, stored on change / 1h; T11)
```json
{"exclusion":{"state":"blocked","reason":"tamper_protection","paths":["C:\\Program Files\\Orbit","C:\\ProgramData\\Orbit\\cache","C:\\ProgramData\\Orbit\\update","C:\\Program Files\\Mesh Agent"],
              "missing":["C:\\Program Files\\Orbit"],"unsafe":[],"choice":"on","set_at":"2026-10-13T04:00:00Z"},
 "defender":{"present":true,"mode":"Normal","real_time":true,"tamper_protected":true},
 "other_av":[{"name":"Quick Heal Total Security","enabled":true,"up_to_date":true}],
 "detections":[{"at":"2026-10-12T05:00:00Z","event_id":1117,"threat":"Trojan:Win32/Wacatac.B!ml","action":"Quarantine","path":"C:\\Program Files\\Orbit\\tray\\Orbit.exe"}],
 "exclusion_changes":[{"at":"2026-10-08T04:00:00Z","change":"removed","path":"C:\\Program Files\\Orbit"}],
 "events":"ok","collected_at":"2026-10-13T08:00:00Z"}
```
- `exclusion.state`: `yes` | `no` (reason `not_tried`: installed before T11; `removed`; `users_can_write`) | `blocked` (Tamper
  Protection or the "ignore local exclusions" policy; reason `tamper_protection` / `policy` / `not_admin`) | `off` (the
  install's choice) | `no_defender` (Defender not running) | `unknown` (reason `hidden`: Defender could not confirm every
  folder; never `yes` then) | `unsafe` (an excluded folder is no longer safe: reason `owner` / `users_can_write` / `link`;
  listed in `unsafe`; the next install or update takes it off). With the "ignore local exclusions" policy it is always
  `blocked` / `policy`. Each folder is checked with `MpCmdRun -CheckExclusion` first, then the list.
  `paths`: the safe folders the installer allowed (`C:\ProgramData\Orbit\defender.json` `allowed`; never a refused one;
  the MeshCentral agent's only when its `.msh` names Orbit's server), `missing`: of those, not excluded now. Set by
  `Install-Orbit.ps1` (`collectors/OrbitDefender.ps1`, `-NoDefenderExclusion`).
- `detections`: Defender events 1116 / 1117 of the last 30 days for a file inside Orbit's own folders (the program and
  data folders, the MeshCentral agent's when it is Orbit's, the Zabbix agent's when it has `orbit.conf`), newest first,
  at most 20; `exclusion_changes`: event 5007 for an Orbit folder (at most 10). Names, paths and times only; codes,
  passwords and tokens in a command line are masked (again on the server).
- Collector: `collectors/antivirus.ps1` (SYSTEM, about 3-5 s); backend: `app/orbit_av.py` (cleaned into
  `security.orbit_av`, alert rule `pc.av_orbit`, closes after 7 days without a new detection). Windows only.

## orbit.clipboard (1m)
```json
{"v":1,"records":[
  {"at":"2026-10-12T05:01:02.123Z","user":"ravi","domain":"BR1-PC05","session_id":2,"kind":"text","app":"excel","title":"Margin - Excel","len":42,"sha256":"9f86d0..."},
  {"at":"2026-10-12T05:01:09.400Z","user":"ravi","domain":"BR1-PC05","session_id":2,"kind":"files","app":"explorer","title":"Reports","files":[{"n":"client-list.xlsx","s":48213}],"count":1,"bytes":48213},
  {"at":"2026-10-12T05:02:00.000Z","user":"ravi","domain":"BR1-PC05","session_id":2,"kind":"usb","drive":"E: (KINGSTON)","files":[{"n":"client-list.xlsx","s":48213}],"count":1,"bytes":48213}],
 "more":false,"error":null}
```
Kinds `text`, `files`, `image` (`w`, `h`), `other` (`fmt`), `excluded` (password manager: no content), `throttled` (`limit`), `usb`. `preview` (first 100 characters) only where the PC's `clipboard_log` is `preview`. `user` / `domain` come from the SID in the tray's file name, never from the line. Collector: `collectors/clipboard.ps1`; backend: `app/clipboard.py`; everything else in `docs/clipboard-report.md`. With nothing new the value is `{"v":1,"records":[],"more":false,"error":null}` and Zabbix stores it once an hour. Same shape on Linux (`logs` is `root part` / `journal` / `unavailable`; no `setup`). `orbit.events` no longer reports USB drives (this item replaces them). Backend: `app/pc_data.py` reads it with `orbit.events` into `device_events`, titles from `app/usb_events.py`. With nothing new the value does not change, so Zabbix stores it only once an hour (heartbeat).

## orbit.power (15m)
```json
{"v":1,"link":"ethernet","wired_present":true,
 "nic":{"name":"Ethernet","description":"Realtek PCIe GbE Family Controller","mac":"10:FF:E0:06:9E:85","ip":"192.168.5.67","prefix":24,"gateway":"192.168.5.1","speed_mbps":1000},
 "wol":{"magic":"on","shutdown":"on","modern_standby":"off"},"wake_armed":true,"magic_only":null,
 "sleep":{"s3":true,"s0_low_power_idle":false,"hibernate":false,"hybrid_sleep":false,"hibernate_after_s":0},
 "fast_startup":false,"last_sleep":{"at":"2026-10-13T12:30:00Z","state":"sleep"},"last_wake":{"at":"2026-10-13T13:02:00Z","source":"Power Button"},"errors":[]}
```
Can Orbit wake this PC from sleep, read-only (`collectors/power.ps1`; "Fix wake settings" changes these as a job). `link`: `ethernet` | `wifi` | `none` (what the PC uses for its LAN). `nic`: the connected wired card with a default gateway first (`null` on Wi-Fi). `wol`: the card's advanced settings `*WakeOnMagicPacket`, `S5WakeOnLan` / `EnablePME` (shutdown), `*ModernStandbyWoLMagicPacket`: `on` | `off` | `not_supported` (the driver has no such setting) | `unknown`. `wake_armed`: "Allow this device to wake the computer" (`MSPower_DeviceWakeEnable`, else `powercfg /devicequery wake_armed`). `magic_only` needs SYSTEM. `sleep` comes from `GetPwrCapabilities` and the active power plan (language independent; `hibernate` = S4 with a hibernation file; `hibernate_after_s` 0 = never or no hibernation). `last_sleep` / `last_wake`: the newest Kernel-Power 42 / 506 and Power-Troubleshooter 1 events. No timestamp in the value, so unchanged values are discarded (heartbeat 1h). Windows only (not in the Linux template). Backend: `providers/zabbix.py map_inventory` keeps it as `Device.hardware.wake` (+ `as_of`, the item's clock); the rules in `app/wake.py`.