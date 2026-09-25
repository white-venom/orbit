# 05: Agent on the first 2–3 test PCs

Goal: 2–3 PCs appear in the **Pending** list on the dashboard, get approved, and show data. Include one RDP server too.

## Have this ready first
- Step `03` is complete: the template is imported in Zabbix and the auto-registration actions are created.
- The firewall allow rule exists (step `04`), if the test PC is on a different subnet.
- You have admin rights on the test PC (to install the agent).

## On each test PC
1. **Network check** (PowerShell):
   ```
   Test-NetConnection 192.168.5.67 -Port 10051
   Test-NetConnection 192.168.5.67 -Port 8443
   ```
   - Both should show `TcpTestSucceeded : True`.
   - If you get `False`:
     - Check the firewall rule (step 04).
     - Check the Windows Firewall rule on the host (step 01).
     - Check whether the VM is running: `Invoke-OrbitVMControl.ps1 -Action status`
2. **Hosts file** (admin):
   ```
   192.168.5.67  orbit mesh.orbit zabbix.orbit n8n.orbit
   ```
   - For a PC on 192.168.72.x, use `192.168.72.67`.
3. **Root certificate** (admin):
   ```
   certutil -addstore -f Root orbit-root-ca.crt
   ```
4. Run the **Orbit installer**. Until the installer is ready, do it by hand:
   - Install Zabbix Agent 2 (7.0 LTS, MSI): https://www.zabbix.com/download_agents
   - In the agent config `C:\Program Files\Zabbix Agent 2\zabbix_agent2.conf`:
     ```
     Server=
     ServerActive=orbit:10051
     Hostname=<PC name>
     HostMetadata=orbit;pc;serial=<BIOS serial>
     HostInterface=<PC IP>
     ```
     - On an RDP server, write `orbit;rdp_server`.
     - To see the BIOS serial: `(Get-CimInstance Win32_BIOS).SerialNumber`
   - Restart the service: `Restart-Service "Zabbix Agent 2"`
   - **MeshCentral agent**: https://mesh.orbit → *Add Device Group* (for example `Test`) → *Add Agent* → download the Windows installer and run it on the PC.
5. **If the test VM is on the alt ports** (9443/20051), write `ServerActive=orbit:20051`. The MeshCentral agent link uses 9443 by itself.

## Check (within 5 minutes)
1. Zabbix → *Monitoring → Hosts*: the PC appears in the `Orbit/Pending` group, and values appear in *Latest data*.
2. MeshCentral: the device shows **online**. The screen is visible from the *Desktop* tab.
3. Orbit dashboard → **Pending**: the PC appears. Approve it → choose a room → the PC appears on the dashboard.
4. On the RDP server: connect by RDP from some PC. The session and CLIENTNAME appear in the dashboard's RDP view.
5. Internet test: cut the PC's internet (only the gateway/DNS). Within 5 min it should show "LAN only".
6. Offline test: shut down the PC. Within 3 min it should show "unavailable".

## If something goes wrong
- Agent log: `C:\Program Files\Zabbix Agent 2\zabbix_agent2.log`
- `cannot connect` error = network/firewall problem (repeat step 1).
- Host appeared in Zabbix but shows the IP `10.254.2.2` = `HostInterface` is missing. Add that line.
- Logs inside the VM: `orbit-compose logs -f zabbix-server`
