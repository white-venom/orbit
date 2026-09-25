# 05: Agent on the first 2–3 test PCs

Goal: 2–3 PCs appear in the **Pending** list on the dashboard, get approved, and show data. Include one RDP server too.

## Have this ready first
- Step `03` is complete: the template is imported in Zabbix and the auto-registration actions are created.
- The firewall allow rule exists (step `04`), if the test PC is on another routed subnet. PCs on 192.168.72.x reach the host directly at 192.168.72.67.
- You have admin rights on the test PC (to install the agent).
- The package folder `agent\installer\bin\` holds the files listed in `agent/installer/bin/README.md`:
  - `zabbix_agent2-7.0.31-windows-amd64-openssl.msi` (already there)
  - `orbit-root-ca.crt`, copied from the VM (step 03, section 5), straight into `agent\installer\bin\`
  - the MeshCentral agent: open `https://mesh.orbit:8443`, create the device group **Orbit**, choose *Add Agent*, then Windows x64 *background service*, and save the exe as `agent\installer\bin\meshagent64-Orbit.exe`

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
2. Copy the whole `agent` folder to the PC (or open it from a share).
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
   | `-RootCaPath` | `bin\orbit-root-ca.crt` | |
   | `-SkipMesh` / `-ForceMesh` | off | Skip, or reinstall, the MeshCentral agent |
   | `-Uninstall` | off | Removes everything the installer added |

   The same keys (except the switches) can go in `installer\Install-Orbit.settings.psd1` (copy the `.example` file).
4. What the installer does on its own (no manual steps any more):
   - Hosts file: one line `<IP>  orbit mesh.orbit zabbix.orbit n8n.orbit  # orbit-agent ...`, for the IP that answered.
   - Root CA: imported into *Local Computer → Trusted Root Certification Authorities*.
   - Zabbix Agent 2 config: `ServerActive=orbit:10051`, `HostMetadata=orbit;<role>;key=<device_key>`, `HostInterface=<the PC's IP>`.
   - MeshCentral agent, scheduled tasks and collectors.
5. Check `C:\ProgramData\Orbit\install.log`. The last line should be `=== Orbit install finished OK ===`. `C:\ProgramData\Orbit\installed.json` shows the chosen IP, port set, metadata and interface.
6. Open `https://orbit:8443` in a browser on the PC. There should be no certificate warning.

## Check (within 5 minutes)
1. Zabbix → *Monitoring → Hosts*: the PC appears in the `Orbit/Pending` group with its own IP (not `10.254.2.2`), and values appear in *Latest data*.
2. MeshCentral (`https://mesh.orbit:8443`): the device shows **online** in the group **Orbit**. The screen is visible from the *Desktop* tab.
3. Orbit dashboard → **Pending**: the PC appears. Approve it → choose a room → the PC appears on the dashboard.
4. On the RDP server: connect by RDP from some PC. The session and CLIENTNAME appear in the dashboard's RDP view.
5. Internet test: cut the PC's internet (only the gateway/DNS). Within 5 min it should show "LAN only".
6. Offline test: shut down the PC. Within 3 min it should show "unavailable".

## Network discovery (devices without the agent)
Orbit can scan the office subnets and list printers, phones, cameras and other devices without the agent as **Unknown devices** on the Pending page. It is **off by default**. Turn it on only after the VM is up, and only inside the VM (never on the host PC).
1. Add the office subnets on the Orbit **Networks** page (or list them in `ORBIT_DISCOVERY_SUBNETS`, e.g. `192.168.5.0/24,10.10.2.0/24`). /16 or larger is skipped; at most 4096 IPs per run.
2. In `/opt/orbit/.env` set `ORBIT_DISCOVERY_ENABLED=true`, then run `orbit-compose up -d orbit-backend`.
3. Firewall: the allow rules must let the **VM host's LAN IP** (the VM is behind NAT, so probes leave from the host) reach the scanned subnets on ICMP echo, TCP 22, 23, 80, 135, 139, 443, 445, 515, 554, 631, 3389, 8080, 9100 and UDP 137. Without them, only devices on the host's own subnet are found.
4. Orbit → **Pending** → *Unknown devices* → **Scan now**. The line "Last scan: … · N found" updates when the run ends. After that it runs every 30 minutes (`ORBIT_DISCOVERY_INTERVAL_MINUTES`).
- Behind NAT there are no MAC addresses, so a device is identified by its IP. A DHCP device that changes IP shows up again under the new IP; the old entry is removed after 7 days unseen.
- If a Zabbix discovery rule exists (Zabbix → *Data collection → Discovery*), Orbit also reads its results.

## If something goes wrong
- Installer log: `C:\ProgramData\Orbit\install.log`
- Agent log: `C:\Program Files\Zabbix Agent 2\zabbix_agent2.log`
- `cannot connect` error = network/firewall problem (repeat step 1).
- Host appeared in Zabbix but shows the IP `10.254.2.2` = `HostInterface` is missing (the log says "HostInterface not set"). Check the PC's IP settings, then re-run the installer.
- Certificate warning on `https://orbit:8443` = `bin\orbit-root-ca.crt` was missing or is from an older VM build. Copy the current one and re-run the installer.
- Logs inside the VM: `orbit-compose logs -f zabbix-server`
