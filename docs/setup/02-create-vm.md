# 02: VM banana (sujeet, admin nahi chahiye, about 25 min)

Ye step `01` ke baad hota hai. Tum apne normal account (`sujeet`) se karoge.

## Pehle ye download karo
1. **Ubuntu Server 24.04 LTS ISO** (live-server, amd64): https://releases.ubuntu.com/24.04/
   - File ka naam aisa hoga: `ubuntu-24.04.x-live-server-amd64.iso`
   - Isse `E:\Orbit-VM\iso\` mein rakho.
2. Hash: usi page pe `SHA256SUMS` file hai. Apni ISO wali line ka hash copy karo.

## VM banao
1. PowerShell (normal, admin nahi) kholo:
   ```
   cd C:\Users\SUJEET\Downloads\Orbit\infra\host
   ```
2. Pehle dry-run karo:
   ```
   powershell -ExecutionPolicy Bypass -File .\New-OrbitVM.ps1 -Name orbit-test -IsoPath E:\Orbit-VM\iso\ubuntu-24.04.x-live-server-amd64.iso -IsoSha256 <hash> -DryRun
   ```
3. Asli run (wahi command, bina `-DryRun`).
4. Script ye sab khud karega:
   - VM banata hai: `orbit-test` = 4 vCPU, 8 GB RAM, 100 GB disk (disk dheere-dheere badhti hai).
   - Ubuntu **khud install** karta hai (unattended). 15–20 min lagte hain.
   - Ek **guest password** screen pe dikhata hai. **Isse password manager mein save karo.**
   - SSH key banata hai: `C:\Users\SUJEET\.ssh\orbit_ed25519`
   - Pehla boot check karta hai (SSH chal raha hai ya nahi).
   - VM ko `orbitsvc` ko **handover** karta hai aur start karta hai.
5. **Install ke time logoff mat karna.** Handover ke baad logoff safe hai.

## Ports (khud set hote hain)
| VM | Host ports | SSH |
|---|---|---|
| `orbit-test` (jab tak `orbit-live` nahi bana) | 443, 10051, 514/udp, 162/udp | 127.0.0.1:2222 |
| `orbit-live` | 443, 10051, 514/udp, 162/udp | 127.0.0.1:2222 |
| `orbit-test` (jab `orbit-live` bhi hai) | 8443, 20051, 5514/udp, 5162/udp | 127.0.0.1:2223 |

- Ek port set ek time pe sirf ek VM use kar sakta hai.
- Test VM ko alt ports pe shift karna ho to:
  ```
  .\Invoke-OrbitVMControl.ps1 -Action stop -Name orbit-test
  .\Invoke-OrbitVMControl.ps1 -Action setports -Name orbit-test -PortSet Alt
  .\Invoke-OrbitVMControl.ps1 -Action start -Name orbit-test
  ```

## Roz ke commands
```
.\Invoke-OrbitVMControl.ps1 -Action status
.\Invoke-OrbitVMControl.ps1 -Action stop  -Name orbit-test     # watchdog dobara start nahi karega
.\Invoke-OrbitVMControl.ps1 -Action start -Name orbit-test
```
- Log: `E:\Orbit-VM\logs\vmcontrol.log`

## Agar install atak jaye
1. Status check karo: `.\Invoke-OrbitVMControl.ps1 -Action status`. Ya install ke time script ka output dekho.
2. VM screen dekhni ho (sirf install stage, jab VM abhi `sujeet` ke paas hai):
   ```
   .\New-OrbitVM.ps1 -Name orbit-test -Step Install -IsoPath ... -IsoSha256 ... -ShowConsole
   ```
3. Phir bhi na chale to VM hatao aur dobara banao:
   - VirtualBox Manager mein `orbit-test` → Remove → *Delete all files*
   - Ya: `& "C:\Program Files\Oracle\VirtualBox\VBoxManage.exe" unregistervm orbit-test --delete`
4. Last option: VirtualBox GUI se manually Ubuntu install karo (`-ShowConsole` wali window mein).
   - Username `orbit` rakho aur **OpenSSH server** tick karo.
   - Uske baad: `.\New-OrbitVM.ps1 -Name orbit-test -Step Verify`, phir `-Step Handover`.
