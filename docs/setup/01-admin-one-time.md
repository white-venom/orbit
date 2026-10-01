# 01: One-time admin step (about 10 min, no reboot)

This step is done **only once**, and it needs an **admin**. After this, all work is done by `sujeet` (a normal user).
- No reboot.
- No network drop.
- Logged-in RDP users will not notice anything.

## What the script does
1. Installs VirtualBox, **core app only**. It does not add the bridged/host-only network drivers, USB or Python. So the NIC is not touched.
2. Creates "Orbit - ..." rules in Windows Firewall. Ports: 8443, 10051, 514/udp, 162/udp, and for testing 9443, 20051, 5514/udp, 5162/udp. (Port 443 is not used: IIS on this PC serves RD Web Access there.)
   - The rules apply only to private IPs (10.x, 172.16-31.x, 192.168.x). `-FirewallSources <IPs>` limits syslog and SNMP traps to the firewalls' and switches' management IPs (`docs/security-review.md`, "Live steps").
   - They cover all three profiles: Domain, Private and Public. `Ethernet 2` is on the Public profile, so Public is required.
3. Creates the local user `orbitsvc`. It is a normal user, not an admin. It cannot use RDP or log in.
   - The password is random and is not saved anywhere. Only Task Scheduler holds it.
4. Creates 3 scheduled tasks in the `\Orbit\` folder:
   - **Orbit VM autostart**: starts the VM 2 min after boot, without anyone logging in. If the VM crashes, it starts it again.
   - **Orbit VM control**: lets `sujeet` start/stop/check the VM without admin rights.
   - **Orbit VM graceful stop**: tries to shut down the VM as soon as a Windows shutdown/restart begins (see the limitation below).
   - Gives `orbitsvc` permission to start VirtualBox through COM (since v1.1.0). Without it, the tasks fail with `E_ACCESSDENIED`: Windows lets only INTERACTIVE users, admins and SYSTEM start VirtualBox by default, and a scheduled task runs as a *batch* logon.
5. Turns off power throttling for the VirtualBox processes, so the VM does not run on E-cores.
6. Creates the `E:\Orbit-VM\` folder. Both `sujeet` and `orbitsvc` get access.

## Get these files ready first (any user can download them)
1. **VirtualBox 7.1+ Windows installer**: https://www.virtualbox.org/wiki/Downloads
   - For the hash: `https://download.virtualbox.org/virtualbox/<version>/SHA256SUMS`. Copy the line for your file.
   - Do **not** get the Extension Pack (licence issue).
2. **VC++ runtime (x64)**, only if it is missing: https://aka.ms/vs/17/release/vc_redist.x64.exe
3. Put both files in a place like `C:\Install\`. The Orbit repo must also be on the PC (for example `C:\Users\SUJEET\Downloads\Orbit`).

## Admin steps
1. Log in with the admin account. **PowerShell → Run as administrator**.
2. Go to the repo folder:
   ```
   cd C:\Users\SUJEET\Downloads\Orbit\infra\host
   ```
3. **Dry run first** (changes nothing, only shows what will happen):
   ```
   powershell -ExecutionPolicy Bypass -File .\Setup-OrbitHost.ps1 -VirtualBoxInstaller C:\Install\VirtualBox-7.1.x-xxxxxx-Win.exe -VirtualBoxSha256 <hash> -DryRun
   ```
4. Look at the **Pre-flight checks** in the output:
   - If there is a `FAIL`, stop and tell the Orbit person.
   - Read any `WARN`. For example, low RAM or a busy port.
   - If the VC++ runtime is missing, also add this to the command: `-VCRedistInstaller C:\Install\vc_redist.x64.exe`
5. If everything is fine, do the **real run** (same command, without `-DryRun`):
   ```
   powershell -ExecutionPolicy Bypass -File .\Setup-OrbitHost.ps1 -VirtualBoxInstaller C:\Install\VirtualBox-7.1.x-xxxxxx-Win.exe -VirtualBoxSha256 <hash>
   ```
   - If there are only WARNs and you have accepted them, add `-Force` at the end.
6. A **Summary** appears at the end. Log file: `C:\ProgramData\Orbit\host-setup.log`
7. The admin's work is done. The admin can log out.

## Check (now as `sujeet`, not admin)
```
cd C:\Users\SUJEET\Downloads\Orbit\infra\host
.\Invoke-OrbitVMControl.ps1 -Action status
```
- If the output is `OK: No VMs registered for orbitsvc.`, it is correct. The VM has not been created yet.
- If it says `FAILED: VBoxManage cannot reach VirtualBox as orbitsvc (COM access denied)`, the host was set up with v1.0.0 of the script. See the next section.

## Fix for hosts set up with v1.0.0 (admin, 1 min, no reboot)
v1.0.0 did not give `orbitsvc` the COM permission, so the control task could not drive VirtualBox. Only this step is needed; nothing else is changed and the password of `orbitsvc` stays the same:
```
cd C:\Users\SUJEET\Downloads\Orbit\infra\host
powershell -ExecutionPolicy Bypass -File .\Setup-OrbitHost.ps1 -ComPermissionOnly -DryRun
powershell -ExecutionPolicy Bypass -File .\Setup-OrbitHost.ps1 -ComPermissionOnly
```
- It adds `orbitsvc` to the launch permission of the two VirtualBox COM AppIDs and to the access list of VBoxSDS. The existing entries (admins, INTERACTIVE, SYSTEM) stay.
- It also copies the current control scripts to `E:\Orbit-VM\bin`.
- If a VM is running, VBoxSDS picks up the new access list after all VMs stop. The handover in `02` stops the VM first, so this happens by itself.

## Limitations (short)
- **Graceful stop is best-effort.** Tasks get little time during a Windows shutdown.
  - If the VM does not stop within 90 sec, its state is saved. If that also fails, the VM starts on the next boot as if after a power cut. The database recovers by itself.
  - Before a planned reboot: `.\Invoke-OrbitVMControl.ps1 -Action stop -Name orbit-live`
  - After the reboot: `.\Invoke-OrbitVMControl.ps1 -Action start -Name orbit-live`
- Running the script again is safe. It repairs the setup and sets a new password for `orbitsvc`.
- To remove it: `.\Setup-OrbitHost.ps1 -Uninstall`. The VM files are kept. To remove VirtualBox too, add `-UninstallVirtualBox`.
- If a Windows Firewall "Allow access?" popup ever appears for VirtualBox, **do not click Cancel**. Cancel creates a Block rule, which overrides the Orbit rules. If this happens, an admin must disable that Block rule.
