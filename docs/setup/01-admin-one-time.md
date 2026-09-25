# 01: Admin ka one-time step (about 10 min, reboot nahi)

Ye step **sirf ek baar** hota hai, aur isme **admin** chahiye. Iske baad sab kaam `sujeet` (normal user) karega.
- Koi reboot nahi hota.
- Network drop nahi hota.
- Logged-in RDP users ko kuch pata nahi chalega.

## Script kya karta hai
1. VirtualBox install karta hai, **sirf core app**. Bridged/host-only network drivers, USB aur Python nahi daalta. Isliye NIC ko koi touch nahi karta.
2. Windows Firewall mein "Orbit - ..." rules banata hai. Ports: 443, 10051, 514/udp, 162/udp, aur test ke liye 8443, 20051, 5514/udp, 5162/udp.
   - Rules sirf private IPs (10.x, 172.16-31.x, 192.168.x) ke liye hain.
   - Domain, Private aur Public teeno profiles cover hote hain. `Ethernet 2` Public profile pe hai, isliye Public zaroori hai.
3. Local user `orbitsvc` banata hai. Normal user hai, admin nahi. Ye RDP/login nahi kar sakta.
   - Password random hai, kahin save nahi hota. Sirf Task Scheduler ke paas rehta hai.
4. `\Orbit\` folder mein 3 scheduled tasks banata hai:
   - **Orbit VM autostart**: boot ke 2 min baad VM start karta hai, bina kisi ke login kiye. VM crash ho jaye to phir se start karta hai.
   - **Orbit VM control**: `sujeet` isse VM start/stop/status kar sakta hai, bina admin ke.
   - **Orbit VM graceful stop**: Windows shutdown/restart shuru hote hi VM ko band karne ki koshish karta hai (neeche limitation dekho).
5. VirtualBox processes ke liye power throttling band karta hai, taaki VM E-cores pe na chale.
6. `E:\Orbit-VM\` folder banata hai. `sujeet` aur `orbitsvc` dono ko access milta hai.

## Pehle ye files ready rakho (koi bhi user download kar sakta hai)
1. **VirtualBox 7.1+ Windows installer**: https://www.virtualbox.org/wiki/Downloads
   - Hash ke liye: `https://download.virtualbox.org/virtualbox/<version>/SHA256SUMS`. Apni file ki line copy karo.
   - Extension Pack **mat** lo (licence issue).
2. **VC++ runtime (x64)**, sirf agar missing ho: https://aka.ms/vs/17/release/vc_redist.x64.exe
3. Dono files `C:\Install\` jaisi jagah rakho. Orbit repo bhi PC pe ho (jaise `C:\Users\SUJEET\Downloads\Orbit`).

## Admin ke steps
1. Admin account se login karo. **PowerShell → Run as administrator**.
2. Repo folder mein jao:
   ```
   cd C:\Users\SUJEET\Downloads\Orbit\infra\host
   ```
3. **Pehle dry-run** (kuch change nahi hota, sirf dikhata hai kya hoga):
   ```
   powershell -ExecutionPolicy Bypass -File .\Setup-OrbitHost.ps1 -VirtualBoxInstaller C:\Install\VirtualBox-7.1.x-xxxxxx-Win.exe -VirtualBoxSha256 <hash> -DryRun
   ```
4. Output mein **Pre-flight checks** dekho:
   - `FAIL` ho to ruk jao aur Orbit wale bande ko batao.
   - `WARN` padh lo. Jaise RAM kam hai ya koi port busy hai.
   - Agar VC++ runtime missing ho to command mein ye bhi jodo: `-VCRedistInstaller C:\Install\vc_redist.x64.exe`
5. Sab theek hai to **asli run** (wahi command, bina `-DryRun`):
   ```
   powershell -ExecutionPolicy Bypass -File .\Setup-OrbitHost.ps1 -VirtualBoxInstaller C:\Install\VirtualBox-7.1.x-xxxxxx-Win.exe -VirtualBoxSha256 <hash>
   ```
   - Sirf WARN hain aur tumne unhe accept kar liya hai, to end mein `-Force` jodo.
6. End mein **Summary** aayega. Log file: `C:\ProgramData\Orbit\host-setup.log`
7. Admin ka kaam khatam. Admin logout kar sakta hai.

## Check (ab `sujeet` se, admin nahi)
```
cd C:\Users\SUJEET\Downloads\Orbit\infra\host
.\Invoke-OrbitVMControl.ps1 -Action status
```
- Output `OK: No VMs registered for orbitsvc.` aaye to sahi hai. Abhi VM bana nahi hai.

## Limitations (short)
- **Graceful stop best-effort hai.** Windows shutdown ke time tasks ko kam time milta hai.
  - Agar VM 90 sec mein band nahi hua, to state save hoti hai. Agar wo bhi na ho paye, to next boot pe VM "power cut" jaisa start hota hai. Database khud recover kar leta hai.
  - Planned reboot se pehle: `.\Invoke-OrbitVMControl.ps1 -Action stop -Name orbit-live`
  - Reboot ke baad: `.\Invoke-OrbitVMControl.ps1 -Action start -Name orbit-live`
- Script dobara chalana safe hai. Ye repair karta hai aur `orbitsvc` ka naya password set karta hai.
- Wapas hatana ho to: `.\Setup-OrbitHost.ps1 -Uninstall`. VM files rehti hain. VirtualBox bhi hatana hai to `-UninstallVirtualBox` jodo.
- Agar kabhi Windows Firewall ka "Allow access?" popup VirtualBox ke liye aaye, to **Cancel mat dabao**. Cancel se Block rule ban jaata hai, jo Orbit ke rules ko override karta hai. Aisa ho jaye to admin wo Block rule disable kare.
