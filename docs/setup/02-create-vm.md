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
   - Creates the VM: `orbit-test` = 4 vCPU, **6 GB RAM**, 100 GB disk (the disk grows slowly as needed).
     - 6 GB, not 8: this PC is also an RDP server and had only ~9.5 GB free RAM. The stack fits in 6 GB.
   - Installs Ubuntu **automatically** (unattended). On this PC it took about **5 min** (2026-09-25).
   - Shows a **guest password** on screen. A DPAPI copy is saved in `E:\Orbit-VM\secrets\orbit-test-guest-password.dpapi` (only `sujeet` can read it).
   - Creates an SSH key: `C:\Users\SUJEET\.ssh\orbit_ed25519`
   - Checks the first boot: it retries a real SSH login for up to 10 min, then presses the power button until the VM is off.
     (VirtualBox NAT accepts TCP on 2222 even before the guest is up, so a plain port check proves nothing.
     The guest also ignores a power-button press that comes before it has finished booting.)
   - **Hands over** the VM to `orbitsvc` and starts it. It first checks that `orbitsvc` can use VirtualBox at all; if not, it stops **before** the VM leaves your account, and gives the VM back to you if the register step fails.
5. **Do not log off during the install.** After the handover, logging off is safe.

To read the guest password later (PowerShell, as `sujeet`):
```
$f = 'E:\Orbit-VM\secrets\orbit-test-guest-password.dpapi'
[Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR((Get-Content $f | ConvertTo-SecureString)))
```
- When you pipe it into `ssh ... sudo -S`, Windows PowerShell 5.1 puts a UTF-8 BOM (and a CR) in front of/after it, so sudo says "Sorry, try again". Type it by hand, or strip both on the Linux side.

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
- Each command waits only as long as its action needs (status 60 s, start 180 s, stop 240 s, export 2 h; change with `-TimeoutSec`).
  If `orbitsvc` has not picked the request up within 60 s, it stops with the task's last result and removes the request.
- `FAILED: VBoxManage cannot reach VirtualBox as orbitsvc (COM access denied)`: an admin must run the one-minute fix in `01-admin-one-time.md` ("Fix for hosts set up with v1.0.0").

## Until the handover works
If the admin fix is not done yet, the VM can run under `sujeet` (it stops if `sujeet` **logs off**; disconnecting is fine):
```
& "C:\Program Files\Oracle\VirtualBox\VBoxManage.exe" startvm orbit-test --type headless
```
After the admin fix: `ssh ... orbit@127.0.0.1 sudo poweroff`, wait until `VBoxManage list runningvms` is empty, then `.\New-OrbitVM.ps1 -Name orbit-test -Step Handover`.

## If the install fails at once with "Unknown variable"
VirtualBox expands every double-at-sign placeholder in the autoinstall template, **comments included**. Never write one in a comment of `infra\host\unattended\ubuntu-autoinstall-user-data.template`.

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
