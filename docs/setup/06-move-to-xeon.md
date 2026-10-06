# 06: Move to the Xeon server (when this PC gets slow)

**When to move:** Zabbix shows this PC's (`WIN-OBU4J742GQC`) CPU or RAM staying above ~80%, or RDP users complain.

## Check the Xeon first
1. Check the Windows edition on the Xeon: `winver`
   - Server / Pro / Enterprise → VirtualBox will work. Follow the steps in this guide.
   - Home → upgrade it, or install Proxmox (Proxmox can also import the OVA).
2. VT-x must be on: Task Manager → Performance → CPU → "Virtualization: Enabled".
3. RAM: 10 GB free for the VM. Disk: 200 GB free.

## Monthly OVA export (it is a backup and also practice for the move)
1. At a low-traffic time (after office hours):
   ```
   .\Invoke-OrbitVMControl.ps1 -Action stop -Name orbit-live
   .\Invoke-OrbitVMControl.ps1 -Action export -Name orbit-live -TimeoutSec 7200
   .\Invoke-OrbitVMControl.ps1 -Action start -Name orbit-live
   ```
2. The file is created here: `E:\Orbit-VM\export\orbit-live-<date>.ova`
   - Copy it to another machine.
   - Delete old OVAs. Keep only the last 2.
3. Downtime is about 10–20 min. During this time the agents keep their data in a buffer.

## Move steps (after office hours, about 1 hour)
1. **On the Xeon:** an admin runs the script from `01-admin-one-time.md`. Give the operator user's name there (`-OperatorUser <name>`).
2. **On this PC:** export the latest OVA (step 1 above). But **do not start** the VM.
3. Copy the OVA to `E:\Orbit-VM\iso\` (or any folder) on the Xeon.
4. **On the Xeon (operator):**
   ```
   & "C:\Program Files\Oracle\VirtualBox\VBoxManage.exe" import E:\Orbit-VM\iso\orbit-live-<date>.ova --vsys 0 --vmname orbit-live --basefolder E:\Orbit-VM\VMs
   ```
   Then do the handover:
   ```
   .\New-OrbitVM.ps1 -Name orbit-live -Step Handover
   ```
   - The NAT port forwards come with the OVA.
   - Check: `.\Invoke-OrbitVMControl.ps1 -Action status` should show the ports 8443/10051/514/162.
5. **Give the agents the new address.** Agents connect to the name `orbit`, not to an IP. So:
   - From MeshCentral, run a script on all PCs that writes the Xeon's IP in front of `orbit mesh.orbit zabbix.orbit n8n.orbit` in the hosts file. Keep the `# orbit-agent` tag on that line so the installer can find it later.
   - Or re-run the installer with the new address: `Install-Orbit.ps1 -OrbitServer <Xeon IP>` (also set it in `Install-Orbit.settings.psd1`). It replaces the tagged line and the `HostInterface`.
   - If there is a DNS entry in the firewall, change the IP of `orbit` there too.
   - No reinstall is needed. The Orbit root CA lives inside the VM, so it moves with the OVA: agents, the updater and Orbit Setup keep trusting the server.
   - The host IPs 192.168.5.67 / 192.168.72.67 are also built into a few places, used before a PC has its hosts line: the installer's default `-OrbitServer` (`agent\installer\Install-Orbit.ps1`), Orbit Setup (`DefaultCandidates` in `agent\setup\src\Setup\SetupModel.cs`; until it is rebuilt, type the Xeon's IP in Setup or put `server=<IP>` in `orbit-setup.ini`), the dashboard's "Install agent" dialog (`ORBIT_HOST_IPS` in `frontend\src\lib\install-agent.ts`) and Caddy's `ORBIT_HOST_IPS` (default in `infra/docker-compose.yml`; set it in the VM's `/opt/orbit/.env`). Change them, then rebuild and upload Orbit Setup (`05-first-test-pcs.md`).
   - **PCs on other networks** (`outside-networks.md`): point the office firewall's port-forward (public 8443 → 8444, 10051 → 10051) at the Xeon's IP. Their PCs keep the public address in their hosts file, so nothing changes on them. Only if the public address itself changes: edit `agent\installer\orbit-public-address.txt`, rebuild Orbit Setup and the installer zip, and push the new address to those PCs with one MeshCentral script.
6. **Update the firewalls:** in the allow rule, SNMP host, API trusted host and syslog server, replace 192.168.5.67 with the Xeon's IP (step `04`).
7. **Outside checker:** nothing to change. The branch PC reports through its normal agent connection. (Only if the optional cloud probe in `infra/probe/` is used: add the Xeon's public IP to the VPS firewall and to `ORBIT_OFFICE_IPS`.)
8. **Check:** devices show online on the dashboard. "Last seen" updates in Zabbix.
9. **On this PC**, keep the old VM stopped. Do not delete it:
   ```
   .\Invoke-OrbitVMControl.ps1 -Action stop -Name orbit-live
   ```
   - If everything works well for 2 weeks, run `-Action unregister` and remove the files.

## Rollback (if there is a problem on the Xeon)
- Stop the VM on the Xeon.
- On this PC, run `-Action start -Name orbit-live`.
- Change the hosts file / DNS back to 192.168.5.67.
