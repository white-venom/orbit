# 05: Agent on the PCs (first the 2–3 test PCs)

Goal: 2–3 PCs appear in the **Pending** list on the dashboard, get approved, and show data. Include one RDP server too. The same steps later serve the department and the full rollout.

| Way to install | For whom | Where |
|---|---|---|
| **Orbit Setup** (a window: install code, PC details, consent) | Staff and IT, any PC on the office network | "Orbit Setup" below |
| Installer zip + one admin PowerShell line | IT, test PCs | "On each test PC" below |
| **Install agent** on the dashboard (download or 1-hour link) | PCs Orbit already knows without the agent | "Install from the dashboard" below |
| **Install by IP** from the dashboard (a relay PC does it) | PCs nobody can sit at, by their IP | "Install by IP" below |
| Push script or GPO startup script | Many PCs at once | `agent/README.md` → "Deployment options"; `Orbit-Setup.exe /quiet` below |

All of them need **Windows admin rights on the PC** once.

## Have this ready first
- Step `03` is complete: the template is imported in Zabbix and the auto-registration actions are created.
- The firewall allow rule exists (step `04`), if the test PC is on another routed subnet. PCs on 192.168.72.x reach the host directly at 192.168.72.67.
- You have admin rights on the test PC (to install the agent).
- The package folder `agent\installer\bin\` holds the files listed in `agent/installer/bin/README.md`:
  - `zabbix_agent2-7.0.31-windows-amd64-openssl.msi` (already there)
  - `orbit-root-ca.crt`, copied from the VM (step 03, section 5), straight into `agent\installer\bin\`
  - the MeshCentral agent: open `https://mesh.orbit:8443`, create the device group **Orbit**, choose *Add Agent*, then Windows x64 *background service*, and save the exe as `agent\installer\bin\meshagent64-Orbit.exe`
  - `orbit-zabbix.psk` (the Zabbix encryption key) and, for the tray icon, `tray\` from `New-OrbitSetupExe.ps1` (see "Orbit Setup" below)

## On each test PC
1. **Network check** (PowerShell). Use the host IP on the PC's own LAN: `192.168.5.67`, or `192.168.72.67` for a PC on 192.168.72.x.
   ```
   Test-NetConnection 192.168.5.67 -Port 10051
   Test-NetConnection 192.168.5.67 -Port 8443
   ```
   - Both should show `TcpTestSucceeded : True`. With the test VM on the Alt port set, test 20051 and 9443.
   - If you get `False`:
     - Check the firewall rule (step 04).
     - Check the Windows Firewall rule on the host (step 01).
     - Check whether the VM is running: `Invoke-OrbitVMControl.ps1 -Action status`
2. Copy the whole `agent` folder to the PC (or open it from a share). Easiest: build the zip once on the host with
   `.\infra\tools\New-OrbitInstallerZip.ps1` (it needs the update key from `07-agent-updates.md` step 1 first) and
   copy `Downloads\Orbit-Agent-Installer-<version>.zip` to each PC.
3. Run the **Orbit installer** as admin. Double-click `agent\installer\Install-Orbit.cmd`, or in an admin PowerShell:
   ```
   powershell -ExecutionPolicy Bypass -File .\agent\installer\Install-Orbit.ps1
   ```
   The defaults need no parameters: candidate IPs `192.168.5.67,192.168.72.67`, the Main port set (10051/8443), and the MSI, Mesh agent and root CA from `installer\bin\`. The parameters are:

   | Parameter | Default | Use |
   |---|---|---|
   | `-OrbitServer` | `192.168.5.67,192.168.72.67` | Candidate IPs. The ones on the PC's own subnet are tried first. |
   | `-PortSet` | `Main` | `Alt` = test VM on 20051/9443 |
   | `-Role` | `auto` | `pc`, `server` or `rdp_server` |
   | `-ZabbixMsiPath` | newest `bin\zabbix_agent2-*-windows-amd64-openssl.msi` | Signer must be Zabbix SIA |
   | `-MeshAgentPath` | the only `bin\meshagent*.exe` | |
   | `-MeshInstallUrl` | none | `https://mesh.orbit:8443/meshagents?id=4&meshid=<id>&installflags=0` instead of the exe |
   | `-RootCaPath` | `bin\orbit-root-ca.crt` | Always pinned for auto-updates |
   | `-TrustRootCa` / `-UntrustRootCa` | off | Add (or remove) the Orbit root CA in the Windows trust store, so browsers trust the dashboard. Only on PCs of people who open the dashboard. |
   | `-ZabbixPskPath` / `-ZabbixPskIdentity` | `bin\orbit-zabbix.psk` if present / `orbit-agents` | Encrypt the agent's traffic (`docs/security-review.md` → "Zabbix encryption") |
   | `-SkipMesh` / `-ForceMesh` | off | Skip, or reinstall, the MeshCentral agent |
   | `-OutsideChecker` + `-OutsideTargets` | off | One branch PC only: check the static IPs from outside (see below) |
   | `-OutsidePorts` | `443` | TCP ports tested on every target IP (ping is always done) |
   | `-RemoveOutsideChecker` | off | Turns the outside-checker role off again |
   | `-Upgrade` | off | Used by the auto-updater: keeps role, port set, server and outside-checker settings from `installed.json` |
   | `-Uninstall` | off | Removes everything the installer added |

   The same keys (except the switches) can go in `installer\Install-Orbit.settings.psd1` (copy the `.example` file).
4. What the installer does on its own (no manual steps any more):
   - Hosts file: one line `<IP>  orbit mesh.orbit zabbix.orbit n8n.orbit  # orbit-agent ...`, for the IP that answered.
   - Root CA: pinned for the auto-updates (`C:\Program Files\Orbit\orbit-root-ca.crt`); added to *Local Computer → Trusted Root Certification Authorities* only with `-TrustRootCa`.
   - Zabbix Agent 2 config: `ServerActive=orbit:10051`, `HostMetadata=orbit;<role>;key=<device_key>`, `HostInterface=<the PC's IP>`.
   - MeshCentral agent, scheduled tasks (session helper, tray icon, Windows Update scan, agent update, Orbit Live) and collectors.
   - Audit policy: the subcategory **"Other Logon/Logoff Events"** (Success only) is turned on, so Windows logs the
     PC's lock and unlock (4800 / 4801) for the login history and Orbit Live. Nothing else in the audit policy changes.
     When it was already on, Orbit leaves it to its owner; when Orbit turned it on (`C:\ProgramData\Orbit\lock-audit.json`
     says so), updates keep it on and `-Uninstall` turns it off again. Check:
     `auditpol /get /subcategory:{0CCE921C-69AE-11D9-BED3-505054503030}`.
5. Check `C:\ProgramData\Orbit\install.log`. The last line should be `=== Orbit install finished OK ===`. `C:\ProgramData\Orbit\installed.json` shows the chosen IP, port set, metadata and interface.
6. Open `https://orbit:8443` in a browser on the PC. With `-TrustRootCa` (PCs of dashboard users) there is no certificate warning; other PCs show one, which is expected.

## Orbit Setup (the easy installer)
For staff who aren't technical: a normal window, **Next → Next → Install**. No PowerShell, no zip. The PC then appears under **Pending** with its alias, branch, room and the other details filled in, and its user's consent recorded. How it works: `agent/setup/README.md`.

`Orbit-Setup.exe` holds no secrets. It only works on the office network with an **install code** made on the dashboard; the installer package (Zabbix key, MeshCentral agent) comes from the Orbit server over HTTPS that trusts only the Orbit root CA built into it. It is **not code-signed**, so a web download shows "Windows protected your PC" once.

### Operator, once per agent version (host PC, no admin)
Orbit Setup installs **only an installer zip that is part of a signed release**, so a new version goes out as a release (details: `07-agent-updates.md` → "Releases").
1. Build Orbit Setup and the tray app (needs `agent\installer\bin\orbit-root-ca.crt` from the current VM and `agent\installer\update-pubkey.txt`):
   ```
   .\infra\tools\New-OrbitSetupExe.ps1
   ```
   It makes `Downloads\Orbit-Setup-<version>.exe` and `Downloads\Orbit-Setup.exe`, and puts `Orbit.exe` + `Orbit-Setup.exe` into `agent\installer\bin\tray\` for the installer zip.
2. Build and sign the release (it builds the installer zip with the tray app and the Zabbix key inside):
   ```
   .\infra\tools\New-OrbitRelease.ps1 -Notes "0.2.5: tray app"
   ```
   Result: `%USERPROFILE%\Orbit-releases\Orbit-Release-<version>.zip`.
3. On the dashboard (super admin): **Admin → Agent updates → Releases → Upload release**, pick that file. Then **Use for new installs** on its row (without a choice, new installs get the newest).
4. Put the same Orbit Setup on the Orbit server (PCs download it from the `/get` page):
   ```
   .\infra\tools\New-OrbitSetupExe.ps1 -UploadOnly $HOME\Downloads\Orbit-Setup-<version>.exe
   ```
   - It copies the file into the VM (`/opt/orbit/agent-installer/`, SHA-256 checked, newest 3 kept) without building again: two builds differ byte for byte, and the server and the public page should offer the same file. `-Name orbit-live` for the live VM later.
   - `New-OrbitSetupExe.ps1 -Upload` builds and uploads in one go (then publish that new build on the public page too).
5. Optional: the public link (see *Sharing* below).
- **After a new VM** (a new Orbit root CA) or a signing key rotation, build Orbit Setup again. An old copy refuses the new server ("not the Orbit server this Setup belongs to"), on purpose.
- An installer zip copied with `New-OrbitInstallerZip.ps1 -Upload` (no release) still works for "Install agent" below, but Orbit Setup refuses it ("This installer package is not signed by IT").
- Check a build without installing anything: `powershell -File agent\tests\Test-SetupBuild.ps1`.

### On the dashboard: an install code
Make an install code on **Admin → Install codes** (branch / room, valid for some hours and a number of PCs; staff who are not super admins: at most 7 days and 50 PCs). It is shown once, like `K7P-4QX-M2`. Give it to the person at the PC (phone, chat) or put it in `orbit-setup.ini` on a pendrive. Staff limited to some branches can make codes for their own rooms only, and they see the new PC on **Pending** once Orbit Setup has asked for one of those rooms.

### On the PC
1. Get Orbit Setup: the Orbit server's `/get` page, the public link, or a pendrive.
   - The `/get` link the Install codes page shows uses the host IP (`https://192.168.5.67:8443/get`), because a PC without Orbit has no `orbit` name yet. A PC on the 192.168.72.x LAN opens `https://192.168.72.67:8443/get` instead. The code can travel in the link (`/get#code=…`).
   - The first time, the browser warns about the certificate (the PC doesn't trust the Orbit root CA): *Advanced → Continue*. Setup itself checks the server against the root CA built into it.
2. Open it.
   - Web download only: the browser may say the file isn't commonly downloaded: choose **Keep** (Edge: **…** → **Keep** → **Show more** → **Keep anyway**). Then Windows says **"Windows protected your PC"**: **More info** → **Run anyway**.
   - **Yes** on the admin prompt. A standard user's PC asks for an admin password: IT types it.
3. **Next** → Setup finds Orbit by itself (if not: check the network cable / office Wi-Fi, or type the address IT gives, e.g. `192.168.72.67`) → **Next**.
4. Type the **install code** → **Next**.
5. **About this PC**: alias (default: the computer name), branch and room (required, preselected from the code), user's name, department, asset tag, notes → **Next**.
6. **Permissions**: the PC's user reads what IT can do, what Orbit collects and what it never does, types their name and ticks **I agree** → **Install** (2–5 minutes, a progress bar and a log).
7. **Done**: "This PC is waiting on the Orbit dashboard under Pending". The **Orbit icon** appears near the clock (right-click: *PC details*, *Change details…*, *About Orbit*).
8. On the dashboard, approve the PC on **Pending** (its details and the suggested room are already there).

Setup again on a PC that already has Orbit reinstalls it and sends the details again; with the same code it doesn't use up another PC.

### Pendrive
Copy `Orbit-Setup.exe` to the pendrive. To save typing, add `orbit-setup.ini` next to it (Orbit Setup 0.2.6+ reads it only from a pendrive or CD, never from Downloads):
```
code=K7P-4QX-M2
branch=HO
room=R2
```
Setup fills these in (other keys: `server=`, `alias=`, `user=`, `department=`, `asset=`, `notes=`). Files from a pendrive usually don't get the "Windows protected your PC" warning.

### IT: many PCs without a window
As admin or SYSTEM (e.g. a MeshCentral script or a GPO startup script):
```
Orbit-Setup.exe /quiet /code=K7P-4QX-M2 /alias="Front desk" /branch=HO /room=R2 /agree-name="Pankaj Kumar"
```
- `/branch` and `/room` take the ID, the code or the name; without them the code's defaults are used. Optional: `/user=`, `/department=`, `/asset=`, `/notes=`, `/server=`. `/agree-name` is required as SYSTEM (the person who agrees for that PC).
- Exit codes: 0 done, 1 failed, 2 bad arguments, 3 Orbit not found, 4 code refused, 5 not an admin, 6 install failed, 7 installed but the details were not sent, 8 another Setup is running. Log: `C:\ProgramData\Orbit\setup.log`.

### Sharing: the public Vercel link
The short `vercel.app` address the user prefers. Run in a normal PowerShell on the host PC:
```
$env:Path = "C:\Users\SUJEET\tools\node-v24.21.0-win-x64;" + $env:Path
vercel login                                   # once: opens the browser to sign in
.\infra\tools\Publish-OrbitSetupSite.ps1       # the page (web\setup-site) + the newest Downloads\Orbit-Setup-<version>.exe
```
- It publishes the newest `Downloads\Orbit-Setup-<version>.exe` (or `-SetupExe <file>`): use the same file that went to the Orbit server in step 4 above.
- It prints the link to share and checks the download from it (SHA-256). The live page is **https://orbitsetup.vercel.app** (Orbit Setup 0.2.5 since 2026-10-01).
- Save that link once on **Admin → Install codes → Public page** (super admins): staff then see it next to every new code.
- `-StageOnly` only prepares the folder (open its `index.html` to look at the page); nothing is published.
- Share the short production link. The long per-deployment link may ask for a Vercel login (Vercel's deployment protection).
- The page is public on purpose: the file does nothing outside the office network or without a code.

### If something goes wrong
- **"Orbit was not found"**: the PC isn't on the office network, or its subnet has no route to the host (firewall allow rule, step 04). Type the host IP on the PC's own LAN.
- **"… not the Orbit server this Setup belongs to"**: Setup was built with another root CA. Build it again (`New-OrbitSetupExe.ps1 -Upload`).
- **Code messages** (not right / expired / used up / cancelled): make a new code on the dashboard.
- **"Orbit could not be installed: …"**: the reason is the installer's last error; details in `C:\ProgramData\Orbit\install.log` and `setup.log`. **Copy details** puts the whole log on the clipboard.
- **"Orbit is installed, but the PC's details could not be sent"**: the PC still appears under Pending (from the agent). **Send again**, or fill the details in on the dashboard.
- **Tray → Change details… says Orbit doesn't know this PC yet**: wait a few minutes after the install. "Did not accept this PC's identity": reset it on **Agent updates**.

## Install from the dashboard
PCs Orbit already knows without the agent (RDP-connected PCs, scan finds, PCs added by hand) show **Install agent** on their device page (header and the "No Orbit agent on this PC" card). The Pending page has **Install agent on a PC** for any other PC. Only users with "Add, approve, move and retire devices" see it.
1. **Operator, once per agent version:** the usual way is the signed release of the Orbit Setup steps above (its installer zip serves this dialog too). Without a release (host PC, in the Orbit folder, needs the update key from `07-agent-updates.md`):
   ```
   .\infra\tools\New-OrbitInstallerZip.ps1 -Upload
   ```
   - It builds the zip (or reuses `Downloads\Orbit-Agent-Installer-<version>.zip`; `-Force` builds it again), copies it into the VM (`/opt/orbit/agent-installer/`) over SSH and checks the SHA-256. Every version stays there (`-Keep N` keeps only the newest N). `-Name orbit-live` for the live VM. Orbit Setup refuses such a zip; this dialog takes it.
   - First time only: the backend needs the new read-only mount from `infra/docker-compose.yml`, so redeploy the VM (`Update-OrbitVM.ps1`) once.
   - Until a zip is uploaded, the dialog says "No installer on the Orbit server yet" and shows this command.
2. **On the dashboard**, open the PC's page → **Install agent**. The dialog shows the four steps with copy buttons:
   1. Network check: `Test-NetConnection <host IP> -Port 10051` (192.168.72.67 for a PC on 192.168.72.x, else 192.168.5.67).
   2. **Download installer** (saves the zip here), or **Copy 1-hour link** and open it in a browser on the PC (no sign-in needed; it works for 1 hour and at most 10 downloads). The first time, the PC's browser warns about the certificate: choose *Advanced → Continue* (only PCs installed with `-TrustRootCa`, meant for dashboard users, trust the Orbit certificate).
   3. In an admin PowerShell on the PC, one line at a time:
      ```
      Expand-Archive -LiteralPath "$env:USERPROFILE\Downloads\Orbit-Agent-Installer-<version>.zip" -DestinationPath C:\Orbit-Agent -Force
      & C:\Orbit-Agent\agent\installer\Install-Orbit.cmd
      Get-Content C:\ProgramData\Orbit\install.log -Tail 1
      ```
      The last line must be `=== Orbit install finished OK ===`.
   4. Within about 2 minutes the PC appears under **Pending**. Approve it. For an RDP-connected PC it replaces the old entry and keeps its RDP history; if the old entry had a room, Pending pre-selects that room ("Was in <branch> → <room> as an RDP-connected PC").
- Every download and every link is in the audit log ("Downloaded the agent installer", "Made a 1-hour installer download link").

## Install by IP (no one at the PC)
For PCs that are on but that nobody can sit at (a server room, a locked office): one Orbit PC on their network — the **relay** — installs the agent on them by their IP. Open it from **Install agent → Install on PCs by IP…**, or from **Pending → Unknown devices**, where a scan-found Windows PC has an **Install Orbit…** button. Needs "Install Orbit on PCs" (`devices.install`) and "Confirm it's you".
1. Type one PC per line (IP or hostname; at most 50).
2. Type a **Windows admin account** for those PCs. It is typed each time and **never stored** by Orbit.
3. Pick the **relay PC** (Orbit suggests an online one on the same network). It must already run the Orbit agent and have a remote-control link.
4. **Install Orbit** → Orbit makes a job on the relay and opens it. Each PC shows `OK`, `Unreachable`, `Access denied` or `Install failed`. A PC that installs appears under **Pending** by itself within about 2 minutes.

Each **target PC** must have:
- the PC **on**;
- **File and Printer Sharing** (TCP 445) and **Remote Scheduled Tasks Management** (TCP 135) allowed in its firewall;
- the typed account a **local administrator** on it.

In a **workgroup** (no domain), remote admin is blocked for a normal local admin account unless you use the **built-in Administrator** account, or set `LocalAccountTokenFilterPolicy=1` once on the target PC:
```
reg add HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System /v LocalAccountTokenFilterPolicy /t REG_DWORD /d 1 /f
```
"Access denied" in the result means the password was wrong or this is the cause.

## Check (within 5 minutes)
1. Zabbix → *Monitoring → Hosts*: the PC appears in the `Orbit/Pending` group with its own IP (not `10.254.2.2`), and values appear in *Latest data*.
2. MeshCentral (`https://mesh.orbit:8443`): the device shows **online** in the group **Orbit**. The screen is visible from the *Desktop* tab.
3. Orbit dashboard → **Pending**: the PC appears. Approve it → choose a room → the PC appears on the dashboard.
4. On the RDP server: connect by RDP from some PC. The session and CLIENTNAME appear in the dashboard's RDP view.
5. Internet test: cut the PC's internet (only the gateway/DNS). Within 5 min it should show "LAN only".
6. Offline test: shut down the PC. Within 3 min it should show "unavailable".

## Network discovery (devices without the agent)
Orbit lists printers, phones, cameras and other devices without the agent as **Unknown devices** on the Pending page. It is **off by default** (on, in agent mode, on `orbit-test` since 2026-10-01).

**How it finds them (default: from the agents).** Every approved PC with agent 0.2.4 or later sends its network neighbour (ARP) table every 15 minutes (item `orbit.neighbors`): the devices it has talked to on its own LANs, with their MAC addresses. Orbit merges these tables, so a device seen by any PC is listed once, by its MAC, with a maker hint (HP, Canon, Hikvision, ...). Devices that already have the agent, manual devices and firewalls are recognised and not listed. No firewall rule is needed.
1. Install / update the agent (0.2.4 or later) on the PCs and approve them. The more PCs per LAN, the more complete the list (a quiet printer shows up once some PC has printed to it).
2. In `/opt/orbit/.env` set `ORBIT_DISCOVERY_ENABLED=true` (`ORBIT_DISCOVERY_SOURCES` stays `agents`), then run `orbit-compose up -d orbit-backend`.
3. Orbit → **Pending** → *Unknown devices* → **Scan now**. The line "Last scan: … · N found" updates when the run ends. After that it runs every 30 minutes (`ORBIT_DISCOVERY_INTERVAL_MINUTES`). A device not seen for 7 days (`ORBIT_DISCOVERY_MAX_AGE_DAYS`) drops off the list and comes back when a PC sees it again.
- **A run that listed false devices** (e.g. a scan from the VM): `.\infra\host\Clear-OrbitScanFinds.ps1 -RunId <run id>` shows what it would delete (dry run); the same with `-Apply` deletes the run's untouched finds and their events, after a database backup. Finds someone edited, ignored or approved stay.

**Why not a scan from the VM.** The Orbit VM sits behind VirtualBox NAT. The NAT answers for addresses that don't exist, so a scan from the VM sees almost every address as alive (the first live scan on 2026-09-30 "found" 490 of 508 addresses; they were removed with `infra\host\Clear-OrbitScanFinds.ps1`). That scan (`ORBIT_DISCOVERY_SOURCES=agents,active`) is therefore off. If it is switched on anyway, Orbit notices such a network, adds nothing from it and says so in the scan notes. It only makes sense once Orbit runs on a machine that sits on the office LANs itself (e.g. a bridged VM on the Xeon); then list the subnets on the **Networks** page or in `ORBIT_DISCOVERY_SUBNETS` and allow ICMP echo, TCP 22, 23, 80, 135, 139, 443, 445, 515, 554, 631, 3389, 8080, 9100 and UDP 137 from it. Zabbix network discovery rules are read only with that scan, because they probe from the VM too.

## Outside checker (branch PC)
One branch PC checks the head office's 15 static IPs "from outside" and reports through its normal agent. No cloud server is needed. It's not needed for the Phase 1 demo.
1. Pick a branch PC that stays on in office hours and whose internet goes out through the **branch's own broadband** (not through a head-office line or VPN). Check it with `(Invoke-RestMethod https://api.ipify.org)`: the answer must **not** be one of the head-office static IPs.
2. Install (or re-run) the agent on it with the extra switches, as admin:
   ```
   powershell -ExecutionPolicy Bypass -File .\agent\installer\Install-Orbit.ps1 -OutsideChecker -OutsideTargets 203.0.113.10,203.0.113.11,... -OutsidePorts 443
   ```
   - Use the real static IPs. Add ports that are meant to be open from outside (e.g. the VPN port). Ping alone is often blocked by the firewall.
   - The log shows `Outside checker: N target IP(s)`, and `installed.json` shows `"outside_checker":true` and metadata `orbit;pc;outside_checker;key=...`.
3. Zabbix: auto-registration action 5 (`infra/zabbix/README.md`) links **Orbit Outside Checker** to that host. Within 5 minutes *Latest data* shows `orbit.outside`.
4. Orbit → **Lines**: each static IP shows "outside" OK/failed. A line is reachable from outside when at least one of its IPs answers. No data for 10 minutes = unknown.
- To change the IP list later, re-run step 2 with the new list. To stop: `-RemoveOutsideChecker`, then unlink the template in Zabbix.

## Copying a PC image with Orbit installed
A disk image (clone) of a PC that already has Orbit carries that PC's Orbit identity: the key in `installed.json` and in the Zabbix `HostMetadata`, the update identity (`update-id.txt`) and the MeshCentral agent's id.

**Best practice**
- Install Orbit **after** imaging: build the master image without Orbit, then run Orbit Setup (or the installer zip) on each copy.
- If the master already has Orbit: remove it first (`Install-Orbit.cmd -Uninstall`), then generalize the master with `sysprep /generalize` and capture it. Sysprep alone does not remove Orbit's identity.
- Give every copy its **own Windows name** before it joins the network. Two PCs with one name report into one Zabbix host, and Orbit can't split their data until one is renamed.

**What Orbit does by itself (agent 0.3.0 or later)**
- The agent compares the key it was installed with against this PC's own BIOS serial, UUID, board serial and MACs. If none matches, the PC is a copy. Then the updater (within 15 minutes) or the next run of the installer gives it its own identity: a new update identity, its own `HostMetadata` key (the Zabbix agent restarts), and a new MeshCentral id (`MeshAgent.exe -resetnodeid`, the Mesh agent restarts). `install.log` / `update.log` say "This PC is a copy of <key>: new Orbit identity made", and `installed.json` keeps `copied_from`.
- **Pending** shows the copy as "Copy of <original>? Its Orbit identity is being renewed" (no room is suggested). Approve it like any PC.
- The dashboard never merges the two PCs:
  - An update identity that already belongs to another device is refused (409 `identity_in_use`). Overview gets one warning: "Possible copied PC: <name> uses the Orbit identity of <original>".
  - A MeshCentral id that another device already uses is never linked by itself. Remote control of the original can't reach the copy.
  - A second PC reporting under the original's Windows name never overwrites the original's serial or data. The original's page then shows "Two agents claim to be …" with **Keep current** (a copy) or **Use the new agent** (the same PC with a new mainboard: the device takes the new hardware key).
- **Older agents (0.2.6 and before)** don't check this themselves. Run the newest Orbit installer (or Orbit Setup) once on the copy. If the copy had already run an older installer again, the server's 409 still makes the new agent renew its identity on its first check-in.
- **Linux:** the Linux installer does the same check (`orbit_collect.py --copy-check`): a new update identity, its own key and `copied_from`. It also restarts the Mesh agent, which makes a new id by itself when the copy's network cards have other MAC addresses.

## If something goes wrong
- Installer log: `C:\ProgramData\Orbit\install.log`
- Agent log: `C:\Program Files\Zabbix Agent 2\zabbix_agent2.log`
- `cannot connect` error = network/firewall problem (repeat step 1).
- Host appeared in Zabbix but shows the IP `10.254.2.2` = `HostInterface` is missing (the log says "HostInterface not set"). Check the PC's IP settings, then re-run the installer.
- Certificate warning on `https://orbit:8443` = normal on PCs installed without `-TrustRootCa`. On a dashboard user's PC: re-run the installer with `-TrustRootCa` (and check that `bin\orbit-root-ca.crt` is from the current VM build).
- Logs inside the VM: `orbit-compose logs -f zabbix-server`
