# Orbit Windows agent package

This package covers the endpoint side of Orbit, installed on every Windows PC and server (about 170 machines). It installs:
- **Zabbix Agent 2**, for monitoring. It uses active checks only, so the agent connects out to the Orbit VM on TCP 10051.
- **Orbit collectors**, small PowerShell scripts that Zabbix runs, which report inventory, IPs, software, ports, internet state, logged-in users and their resource use, RDP sessions, idle time, security state, login history and (agent 0.2.4) work hours / app usage, PC events (USB drives, crashes) and the PC's ARP table for network discovery (plus, on one PC each, the trading-line pings and the outside check of the static IPs).
- **Orbit session helper**, which runs hidden in each user's session and reports keyboard/mouse idle time, window titles and today's active time and foreground apps.
- **Orbit tray app** (`Orbit.exe`, agent 0.2.5): the "Orbit" icon near the clock, connected or not, the PC's details; "Change details…" runs `Orbit-Setup.exe /details` (Windows admin). Sources and the installer window **Orbit Setup**: `setup/README.md`.
- **MeshCentral agent**, for remote desktop, terminal, files, power actions, scripts, installs and screenshots (Phase 2, driven by the Orbit backend). It connects out to `wss://mesh.orbit:8443`.
- A hosts-file line for `orbit mesh.orbit zabbix.orbit n8n.orbit`, and **only with `-TrustRootCa`** (the PCs of dashboard users) the Orbit root CA in the Local Computer trusted roots. The agent itself doesn't need it (security review 2026-09-28, `../docs/security-review.md`).

The Orbit VM runs behind VirtualBox NAT on the host `WIN-OBU4J742GQC`. PCs reach it at the host's IPs, `192.168.5.67` (main LAN) or `192.168.72.67` (directly attached LAN), on host ports 10051 (Zabbix) and 8443 (HTTPS). The test VM on the Alt port set uses 20051 and 9443 (`-PortSet Alt`). Host port 443 belongs to IIS and is never used.

No inbound port is opened on the PCs. Everything works with Windows PowerShell 5.1 (Windows 10/11, Server 2016+) and needs no extra modules.

## Files
| Path | What it does |
|---|---|
| `collectors/OrbitCommon.ps1` | Shared helpers: JSON output, UTC timestamps, data folder, cached C# compile, reading helper files |
| `collectors/inventory.ps1` | `orbit.inventory`: hardware, OS, BIOS serial / device key, RAM modules, disks, domain, console user |
| `collectors/ips.ps1` | `orbit.ips`: every IPv4/IPv6 address per interface with prefix, MAC, gateway, DHCP |
| `collectors/software.ps1` | `orbit.software`: installed programs (HKLM 64/32-bit + loaded user hives) |
| `collectors/ports.ps1` | `orbit.ports`: listening TCP and bound UDP ports with process |
| `collectors/internet.ps1` | `orbit.internet`: prints `internet_ok`, `lan_only` or `offline` |
| `collectors/sessions.ps1` | `orbit.users` (`-Users`, every machine): logged-in users with state, idle, CLIENTNAME, client IP and per-user CPU %, RAM, process I/O, GPU %, open TCP connections, top apps, plus machine CPU count and RAM. `orbit.sessions` (RDP servers): the same user list as a bare array, reusing a fresh `orbit.users` result |
| `collectors/idle.ps1` | `orbit.idle`: last keyboard/mouse input per session, from the helper files |
| `collectors/security.ps1` | `orbit.security`: antivirus and Windows Update state. `-WuScan` is the slow update search run by a scheduled task |
| `collectors/logons.ps1` | `orbit.logons`: new logon, logoff, failed logon, lock and unlock events from the Security log since the last run (login history) |
| `collectors/outside.ps1` | `orbit.outside`: **outside-checker PC only**. Pings and TCP-checks the head office's static IPs from a branch broadband line; targets in `C:\ProgramData\Orbit\outside-targets.json` |
| `collectors/linecheck.ps1` | `orbit.linecheck[<ips>]`: **line-checker PC only** (a PC on the trading network). 5 pings per trading-gateway IP every 30 s (loss, avg/max ms). The IPs come from the Zabbix host macro `{$ORBIT.LINE.TARGETS}`, set by the Orbit backend when a trading line names this PC as its checker; fallback `C:\ProgramData\Orbit\line-targets.json`. No installer switch needed. |
| `collectors/activity.ps1` | `orbit.activity` (0.2.4): today's work hours (first / last activity, active / idle time) and foreground app time per user, added up from the session helper's `.activity` files |
| `collectors/events.ps1` | `orbit.events` (0.2.4): USB drives plugged in, blue screens, app crashes and hangs since the last run (Windows event logs) |
| `collectors/neighbors.ps1` | `orbit.neighbors` (0.2.4): the PC's IPv4 neighbour (ARP) table on its LAN cards, for network discovery |
| `helper/OrbitSessionHelper.ps1` | Runs in each user session and writes `C:\ProgramData\Orbit\idle\<session>.json` (idle time, window titles) and `<session>-<user SID>.activity` (today's active time and apps) every 30 s. Screenshots don't use it: a SYSTEM job over MeshCentral takes them (`backend/app/screenshots.py`) |
| `helper/OrbitSessionHelper.vbs` | Starts the helper without a window flash |
| `updater/updater.ps1` | Signed auto-update (task `Orbit Agent Update`, SYSTEM, every 15 min): checks the dashboard, verifies the signature, the package hash and every file, then runs the package's `Install-Orbit.ps1 -Upgrade`. Also restarts a silent Zabbix agent when Orbit says so (watchdog). See "Automatic updates" below |
| `setup/` | Orbit Setup (the installer window) and the tray app `Orbit.exe`: C# sources, built by `infra/tools/New-OrbitSetupExe.ps1` into `installer/bin/tray/` (`setup/README.md`) |
| `VERSION` | The agent version (`0.2.5`). The installer writes it to `C:\Program Files\Orbit\version.txt` at the end of a successful run; `orbit.inventory` reports it as `agent_version` |
| `zabbix/zabbix_agent2.conf.template` | Agent config: active checks, auto-registration metadata, timeouts, persistent buffer |
| `zabbix/zabbix_agent2.d/orbit.conf` | The `UserParameter` lines for all `orbit.*` keys |
| `installer/Install-Orbit.ps1` | The one installer (install / re-run / `-Upgrade` for the updater / `-Uninstall`) |
| `installer/update-pubkey.txt` | Public key that must sign every update. Created once by `infra/tools/New-OrbitAgentSigningKey.ps1` and committed; until it exists, auto-update stays off |
| `installer/Install-Orbit.cmd` | Wrapper for double-click and GPO. It asks for admin rights when needed |
| `installer/Install-Orbit.settings.example.psd1` | Copy it to `Install-Orbit.settings.psd1` to set the server, MSI and Mesh paths once |
| `installer/Push-OrbitInstall.ps1` | Pushes the install to a list of PCs over the admin share + scheduled task, or over WinRM |
| `installer/bin/` | Not in git: the Zabbix MSI, the MeshCentral agent, the Orbit root CA, the Zabbix PSK key and `tray/` (`installer/bin/README.md`) |
| `tests/Test-Collectors.ps1` | Read-only test: syntax check, runs every collector, validates the JSON, measures time |
| `tests/Test-Updater.ps1` | End-to-end test of signed updates in a %TEMP% folder (test keys, a local HTTPS backend, tampered packages, wrong CA, rollback). Installs nothing |
| `tests/Test-AgentHardening.ps1` | Checks the agent config allow-list (every template key allowed, nothing else), the PSK settings and the data-folder repair |
| `tests/Test-SetupBuild.ps1` | Builds Orbit Setup + the tray app and checks them (self-test, TLS pinning and the signed-release check against `setup-test-server.js` on 127.0.0.1). Installs nothing |

The item keys, intervals, sample output and contract mapping are in `../docs/zabbix-items.md`.

## Preparing the package (once)
1. Put these files in `installer\bin\` (details and sources in `installer\bin\README.md`):
   - `zabbix_agent2-7.0.31-windows-amd64-openssl.msi` (already there). The installer checks that it's signed by Zabbix SIA.
   - `orbit-root-ca.crt`, copied from the VM (`/opt/orbit/orbit-root-ca.crt`).
   - The MeshCentral agent exe, e.g. `meshagent64-Orbit.exe`. In MeshCentral (`https://mesh.orbit:8443`), open the device group **Orbit**, choose "Add Agent", then Windows x64 "background service". This exe already carries the server address and group.
   - `orbit-zabbix.psk` (the Zabbix encryption key) and `tray\` (`infra\tools\New-OrbitSetupExe.ps1` puts the tray app there).
   - Usually you don't copy the folder by hand: `infra\tools\New-OrbitRelease.ps1` (or `New-OrbitInstallerZip.ps1`) packs it into `Orbit-Agent-Installer-<version>.zip` (`docs/setup/05-first-test-pcs.md`, `07-agent-updates.md`).
2. Optional: copy `installer\Install-Orbit.settings.example.psd1` to `installer\Install-Orbit.settings.psd1`. The defaults (both host IPs, Main port set, files from `bin\`) need no settings file. Use it for `PortSet = 'Alt'`, other IPs or a fixed role.
3. Put the whole `agent` folder on a share, for example `\\fileserver\orbit$\agent`. Give read access to Domain Computers, or to Everyone in a workgroup.

## What the installer does
It runs as Administrator or SYSTEM, and it is idempotent, so a re-run upgrades in place.
1. **Role:**
   - Workstation OS → `pc`
   - Server with RD Session Host → `rdp_server`
   - Other servers → `server`
   - Override with `-Role`.
2. **Server address:** the candidates (`-OrbitServer`, default `192.168.5.67,192.168.72.67`) on the PC's own subnet are tried first, then the others in order. Each gets a TCP test on the Zabbix port (10051, or 20051 with `-PortSet Alt`) with a 1.5 s timeout, and the first that answers wins. It contacts only the listed addresses and doesn't scan.
   - It writes one hosts line `<ip>  orbit mesh.orbit zabbix.orbit n8n.orbit  # orbit-agent ...`. Re-runs replace it, and older hand-made lines with only these names are removed.
   - Zabbix gets `ServerActive=orbit:10051` (one entry).
   - `HostInterface` = the PC's own IPv4 that routes to that address. It's required because Zabbix sees every agent behind the VM's NAT as the NAT gateway.
3. **Data folder:** creates `C:\ProgramData\Orbit` with its own ACLs.
   - Only SYSTEM and Administrators can read or write it.
   - In `idle\`, users can create files and change only the files they created. They can't list or read other users' files.
   - After it is locked, links (junctions/symlinks) and files or folders not owned by SYSTEM/Administrators are removed (a user could have prepared them before the install). Link targets are never touched.
4. **Root CA:** only with `-TrustRootCa` (or `TrustRootCa = $true` in the settings file) it imports `bin\orbit-root-ca.crt` into Local Computer → Trusted Root Certification Authorities, so browsers on that PC trust the dashboard. Use it on the PCs of people who open the dashboard. `-UntrustRootCa` removes it again. The thumbprint is recorded only when the installer added it. The updater always pins its own copy (step 7).
5. **Files:** copies the collectors and helper to `C:\Program Files\Orbit`, and the tray app (`Orbit.exe` + `Orbit-Setup.exe` from `bin\tray\`) to `C:\Program Files\Orbit\tray\`.
6. **Zabbix Agent 2:**
   - Uses the newest `bin\zabbix_agent2-*-windows-amd64-openssl.msi`, and refuses it unless it's signed by Zabbix SIA.
   - Installs or upgrades the agent silently (`SKIP=fw`, so no firewall rule is added).
   - Writes `zabbix_agent2.conf` from the template (the MSI's copy is kept once as `.orig`) and `zabbix_agent2.d\orbit.conf`. The metadata is `HostMetadata=orbit;<role>;key=<device_key>`, where `device_key` comes from `inventory.ps1`.
   - The agent listens on **no port** (`Server=` empty) and answers only the item keys the Orbit templates use (`AllowKey` list ending in `DenyKey=*`). Collectors run `powershell.exe` by its full path.
   - With `bin\orbit-zabbix.psk` (or `-ZabbixPskPath`) the traffic is encrypted with that pre-shared key; the key is copied to `C:\ProgramData\Orbit\zabbix-agent.psk` and kept on upgrades. Never commit the file.
   - Restarts the service when the config changes.
7. **Scheduled tasks** in folder `\Orbit\`:
   - `Orbit Session Helper` runs at logon of any user, in that user's session, hidden, with one instance per session.
   - `Orbit Tray` starts the tray app at logon of any user, with that user's limited rights, one per session.
   - `Orbit WU Scan` runs as SYSTEM every 6 h and 15 min after boot, and counts pending Windows updates.
   - `Orbit Agent Update` runs `updater\updater.ps1` as SYSTEM every 15 min and 5 min after boot (plus a random 0–5 min wait). `-Upgrade` keeps an existing task as it is, because the updater itself runs in it.
   - Update trust: `installer\update-pubkey.txt` → `C:\Program Files\Orbit\update-pubkey.txt`; the root CA is also pinned as `C:\Program Files\Orbit\orbit-root-ca.crt` (thumbprint in `installed.json`); a random update identity is created once in `C:\ProgramData\Orbit\update-id.txt`.
8. **MeshCentral agent:** runs `meshagent.exe -fullinstall` with the only `bin\meshagent*.exe` (or `-MeshAgentPath`, or a download from `-MeshInstallUrl` such as `https://mesh.orbit:8443/meshagents?id=4&meshid=...&installflags=0`). This is skipped if the "Mesh Agent" service already exists; `-ForceMesh` reinstalls it.
9. **Log:** everything is logged to `C:\ProgramData\Orbit\install.log`. `installed.json` records the chosen IP, port set, metadata and interface.

**Outside checker (one branch PC only):** `Install-Orbit.ps1 -OutsideChecker -OutsideTargets 203.0.113.10,203.0.113.11 [-OutsidePorts 443,3389]`
- Writes `C:\ProgramData\Orbit\outside-targets.json` (`[{"ip":..,"ports":[..]}]`, default port 443) and adds `;outside_checker` to the metadata (`orbit;pc;outside_checker;key=...`). Auto-registration then also links the "Orbit Outside Checker" template (`orbit.outside`, every 2 min).
- Pick a branch PC whose internet goes out through its **own broadband**, not through a head-office line, or the check is not "from outside".
- Re-runs without the switch (GPO, push) keep the role while the targets file exists. `-RemoveOutsideChecker` turns it off; unlink the template in Zabbix by hand.

Uninstall: `Install-Orbit.cmd -Uninstall` removes the tasks, Mesh agent, Zabbix agent, `C:\Program Files\Orbit`, the hosts entry, the root CA (only if the installer added it) and the data folder. It keeps `install.log`.

## Deployment options
**Admin rights needed on the target:** local Administrator, or SYSTEM, for every method.

### 0. Orbit Setup (staff and IT, any PC on the office network)
`Orbit-Setup.exe` from the Orbit server's `/get` page (`https://192.168.5.67:8443/get`), the public page or a pendrive: install code, PC details, consent, then it downloads the signed installer from the Orbit server and runs `Install-Orbit.ps1`. `/quiet` for scripts and GPO. Steps: `docs/setup/05-first-test-pcs.md` → "Orbit Setup"; how it works: `setup/README.md`.

### 1. Double-click (test PC, a few machines)
Run `installer\Install-Orbit.cmd` from the share and accept the UAC prompt. It reads `Install-Orbit.settings.psd1`.

### 2. GPO computer startup script (only if there is an AD domain)
- Go to Computer Configuration → Policies → Windows Settings → Scripts → Startup, and add `\\fileserver\orbit$\agent\installer\Install-Orbit.cmd`.
- It runs as SYSTEM at boot. Re-runs are cheap, because nothing changes when everything is already current.
- The share must be readable by the computer accounts (Domain Computers).

### 3. Remote push (workgroup, today's setup)
Run this from an admin PC:
```powershell
$cred = Get-Credential .\Administrator
.\installer\Push-OrbitInstall.ps1 -ComputerListFile .\pcs.txt -Credential $cred             # admin share + scheduled task
.\installer\Push-OrbitInstall.ps1 -ComputerName HO-R1-PC01 -Credential $cred -Method WinRM  # if WinRM is enabled
```
Prerequisites on the targets for the default Task method:
- File and Printer Sharing is allowed, so `ADMIN$` is reachable on TCP 445.
- The "Remote Scheduled Tasks Management" firewall rule is enabled.
- A local admin account is available.
  - In a workgroup, a local admin other than the built-in Administrator is filtered by remote UAC unless `LocalAccountTokenFilterPolicy=1` is set. The built-in Administrator works without it.

Results are saved to `installer\Push-Results-<time>.csv`.

## Automatic updates (0.2.0 and later)
Operator steps: `docs/setup/07-agent-updates.md`. What happens on the PC, every 15 minutes:
1. `updater.ps1` asks `https://orbit:<port>/api/agent/update-check` with its `device_key` and update identity. The HTTPS certificate must chain to the pinned Orbit root CA; other CAs in the Windows store are not accepted for this channel. No proxy, no redirects, downloads only from `/api/agent/files/<version>/`.
2. When a rollout offers another version, it downloads `manifest.json` + `manifest.sig` and checks the RSA-3072 signature with `update-pubkey.txt`, then the package size and SHA-256, then extracts only the files the manifest lists (no `..`, no extra files) into `C:\ProgramData\Orbit\update\<version>` and checks every file hash.
3. An older version is accepted only with a signed `rollback.json` for exactly that package that has not expired.
4. It runs the package's `installer\Install-Orbit.ps1 -Upgrade` (role, port set, server and outside-checker settings come from `installed.json`) and reports `started` / `updated` / `failed` / `rejected` to the dashboard.
5. On failure the old version stays; the same version is retried after 15 min, 30 min, … up to 24 h. An install cut off by a reboot is reported on the next run.
Log: `C:\ProgramData\Orbit\update.log`. A manual check (admin): `updater.ps1 -VerifyOnly -NoJitter` verifies without installing.
Agents older than 0.2.0 have no updater: install 0.2.0 once by hand or with the push script.

## Antivirus whitelist
Add these if the antivirus flags PowerShell running from these folders or blocks the agents:
- `C:\Program Files\Orbit\` (collectors, helper)
- `C:\ProgramData\Orbit\` (cache DLLs, idle files, logs, Zabbix buffer)
- `C:\Program Files\Zabbix Agent 2\`, including the process `zabbix_agent2.exe`
- `C:\Program Files\Mesh Agent\`, including the process `MeshAgent.exe`
- `%LOCALAPPDATA%\Orbit\` (the helper's compiled DLL, per user)
- `C:\ProgramData\Orbit\cache\*.dll`: the compiled WTS, internet-check and updater helpers. Since 0.2.0 they are never built in or loaded from `%TEMP%` when running as SYSTEM (C:\Windows\Temp is writable by every user)

## Verify on one test PC
1. Install, either by double-click or by push. Then open `C:\ProgramData\Orbit\install.log`, whose last line should be `Orbit install finished OK`.
2. `Get-Service "Zabbix Agent 2","Mesh Agent"` should show both running.
3. Run the collectors by hand, as admin:
   `powershell -NoProfile -ExecutionPolicy Bypass -File "C:\Program Files\Orbit\collectors\internet.ps1" -Detail`
4. Run the full check: `powershell -ExecutionPolicy Bypass -File <package>\agent\tests\Test-Collectors.ps1`, which should end with `Result: ALL OK`.
5. Log off and on again. Within 30 s, `C:\ProgramData\Orbit\idle\<session>.json` should appear.
6. Check the Zabbix frontend:
   - The host appears through auto-registration (metadata `orbit;pc;key=<device_key>`), with the PC's own IP as its interface.
   - Monitoring → Latest data shows the `orbit.*` items with values.
7. In MeshCentral, the PC shows up in its device group.

## Limits and notes
- **Placeholder serials:** some boards report a placeholder BIOS serial. This dev PC's Gigabyte B760M H returns `Default string`. Use `device_key` from `orbit.inventory` as the identity.
- **Per-user software:** installs of users who are logged off are not visible (their HKCU isn't loaded). They appear once the user logs on.
- **Proxy:** `orbit.internet` checks the direct route without a proxy. Proxy-only PCs report `lan_only`.
- **Login history:** `orbit.logons` needs LocalSystem or admin to read the Security log. Run by hand as a normal user it prints `[]` plus a note on stderr, and the test runner marks that as expected. Lock/unlock events (4800/4801) only appear when the "Audit Other Logon/Logoff Events" policy is on (it is off by default); logon, logoff and failed logons are audited by default.
- **Per-user resources (`orbit.users`):** CPU and I/O are averages since the previous run (about 60 s), so the first run after a restart shows them empty. The I/O numbers are the Windows per-process I/O counters (files, disks, devices and some network I/O), not pure disk. GPU is empty on machines without "GPU Engine" counters. There is **no per-user network speed**: Windows has no reliable per-user byte counter, so Orbit shows the number of open TCP connections per user as an activity hint and keeps the machine's traffic from the NIC counters. Run as a normal user, only your own processes have CPU and I/O values; the agent runs as SYSTEM and sees all users.
- **Outside checker:** `orbit.outside` makes one HTTPS call to `https://api.ipify.org` per run to learn the checker's public IP (best effort, `null` if blocked). The test runner probes only `192.0.2.1` (TEST-NET, never answers) and `127.0.0.1`.
- **Helper start:** users who are already logged on during the install get the helper at their next logon. The installer also tries to start it right away.
- **VBScript:** the hidden launcher uses wscript. If a future Windows removes VBScript, the installer falls back to hidden PowerShell, which may flash a window once at logon.
- **Screenshots** need no agent change: an Orbit control job runs one SYSTEM script over MeshCentral that captures each signed-in session with that user's token and uploads the pictures (`backend/app/screenshots.py`).
- **Work hours after an update from 0.2.3 or older:** the old session helper keeps running until the user signs out once; from 0.2.4 on, a helper restarts itself when an update replaces its script.
