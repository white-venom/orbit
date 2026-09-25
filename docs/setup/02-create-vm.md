# 02: Create the VM (sujeet, no admin needed, about 25 min)

This step comes after `01`. You do it from your normal account (`sujeet`).

## Download this first
1. **Ubuntu Server 24.04 LTS ISO** (live-server, amd64): https://releases.ubuntu.com/24.04/
   - The file name looks like: `ubuntu-24.04.x-live-server-amd64.iso`
   - Put it in `E:\Orbit-VM\iso\`.
2. Hash: the same page has a `SHA256SUMS` file. Copy the hash from the line for your ISO.

## Create the VM
1. Open PowerShell (normal, not admin):
   ```
   cd C:\Users\SUJEET\Downloads\Orbit\infra\host
   ```
2. Do a dry run first:
   ```
   powershell -ExecutionPolicy Bypass -File .\New-OrbitVM.ps1 -Name orbit-test -IsoPath E:\Orbit-VM\iso\ubuntu-24.04.x-live-server-amd64.iso -IsoSha256 <hash> -DryRun
   ```
3. Real run (same command, without `-DryRun`).
4. The script does all of this by itself:
   - Creates the VM: `orbit-test` = 4 vCPU, 8 GB RAM, 100 GB disk (the disk grows slowly as needed).
   - Installs Ubuntu **automatically** (unattended). It takes 15–20 min.
   - Shows a **guest password** on screen. **Save it in the password manager.**
   - Creates an SSH key: `C:\Users\SUJEET\.ssh\orbit_ed25519`
   - Checks the first boot (whether SSH is running).
   - **Hands over** the VM to `orbitsvc` and starts it.
5. **Do not log off during the install.** After the handover, logging off is safe.

## Ports (set automatically)
| VM | Host ports | SSH |
|---|---|---|
| `orbit-test` (until `orbit-live` exists) | 8443, 10051, 514/udp, 162/udp | 127.0.0.1:2222 |
| `orbit-live` | 8443, 10051, 514/udp, 162/udp | 127.0.0.1:2222 |
| `orbit-test` (when `orbit-live` also exists) | 9443, 20051, 5514/udp, 5162/udp | 127.0.0.1:2223 |

- Only one VM can use a port set at a time.
- To move the test VM to the alt ports:
  ```
  .\Invoke-OrbitVMControl.ps1 -Action stop -Name orbit-test
  .\Invoke-OrbitVMControl.ps1 -Action setports -Name orbit-test -PortSet Alt
  .\Invoke-OrbitVMControl.ps1 -Action start -Name orbit-test
  ```

## Daily commands
```
.\Invoke-OrbitVMControl.ps1 -Action status
.\Invoke-OrbitVMControl.ps1 -Action stop  -Name orbit-test     # the watchdog will not start it again
.\Invoke-OrbitVMControl.ps1 -Action start -Name orbit-test
```
- Log: `E:\Orbit-VM\logs\vmcontrol.log`

## If the install gets stuck
1. Check the status: `.\Invoke-OrbitVMControl.ps1 -Action status`. Or look at the script output during the install.
2. To see the VM screen (install stage only, while the VM still belongs to `sujeet`):
   ```
   .\New-OrbitVM.ps1 -Name orbit-test -Step Install -IsoPath ... -IsoSha256 ... -ShowConsole
   ```
3. If it still does not work, remove the VM and create it again:
   - In VirtualBox Manager: `orbit-test` → Remove → *Delete all files*
   - Or: `& "C:\Program Files\Oracle\VirtualBox\VBoxManage.exe" unregistervm orbit-test --delete`
4. Last option: install Ubuntu by hand from the VirtualBox GUI (in the `-ShowConsole` window).
   - Use the username `orbit` and tick **OpenSSH server**.
   - After that: `.\New-OrbitVM.ps1 -Name orbit-test -Step Verify`, then `-Step Handover`.
