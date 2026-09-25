# 06: Xeon server pe shift karna (jab ye PC slow ho)

**Kab shift karein:** Zabbix mein is PC (`WIN-OBU4J742GQC`) ka CPU ya RAM lagatar ~80% se upar rahe, ya RDP users complain karein.

## Pehle Xeon check karo
1. Xeon pe Windows edition dekho: `winver`
   - Server / Pro / Enterprise ho → VirtualBox chalega. Isi guide ke steps follow karo.
   - Home ho → upgrade karo, ya Proxmox install karo (OVA Proxmox mein bhi import hota hai).
2. VT-x on ho: Task Manager → Performance → CPU → "Virtualization: Enabled".
3. RAM: VM ke liye 10 GB free ho. Disk: 200 GB free ho.

## Mahine ka OVA export (backup bhi hai, shift ki practice bhi)
1. Kam traffic wale time pe (after office hours):
   ```
   .\Invoke-OrbitVMControl.ps1 -Action stop -Name orbit-live
   .\Invoke-OrbitVMControl.ps1 -Action export -Name orbit-live -TimeoutSec 7200
   .\Invoke-OrbitVMControl.ps1 -Action start -Name orbit-live
   ```
2. File yahan banti hai: `E:\Orbit-VM\export\orbit-live-<date>.ova`
   - Isse dusri machine pe copy karo.
   - Purane OVA delete karo, sirf last 2 rakho.
3. Downtime about 10–20 min. Is time agents apna data buffer mein rakhte hain.

## Shift ke steps (after office hours, about 1 hour)
1. **Xeon pe:** admin `01-admin-one-time.md` wala script chalaye. Wahan operator user ka naam do (`-OperatorUser <naam>`).
2. **Is PC pe:** latest OVA export karo (upar wala step 1). Lekin VM ko **start mat karo**.
3. OVA ko Xeon ke `E:\Orbit-VM\iso\` (ya kisi bhi folder) mein copy karo.
4. **Xeon pe (operator):**
   ```
   & "C:\Program Files\Oracle\VirtualBox\VBoxManage.exe" import E:\Orbit-VM\iso\orbit-live-<date>.ova --vsys 0 --vmname orbit-live --basefolder E:\Orbit-VM\VMs
   ```
   Phir handover karo:
   ```
   .\New-OrbitVM.ps1 -Name orbit-live -Step Handover
   ```
   - NAT port forwards OVA ke saath aa jaate hain.
   - Check: `.\Invoke-OrbitVMControl.ps1 -Action status` mein ports 443/10051/514/162 dikhne chahiye.
5. **Agents ko naya address do.** Agents IP pe nahi, `orbit` naam pe connect karte hain. Isliye:
   - MeshCentral se sab PCs pe ek script chalao, jo hosts file mein `orbit mesh.orbit zabbix.orbit n8n.orbit` ke aage Xeon ki IP likh de.
   - Agar firewall mein DNS entry hai, to wahan bhi `orbit` ki IP badlo.
   - Koi reinstall nahi chahiye.
6. **Firewalls update karo:** allow rule, SNMP host, API trusted host aur syslog server mein 192.168.5.67 ki jagah Xeon ki IP daalo (step `04`).
7. **Probe:** agar Xeon ka traffic kisi aur public IP se bahar jaata hai, to VPS ke firewall aur probe `.env` ke `ORBIT_OFFICE_IPS` mein wo IP add karo.
8. **Check:** dashboard pe devices online dikhein. Zabbix pe "Last seen" update ho.
9. **Is PC pe** purana VM band rakho, delete mat karo:
   ```
   .\Invoke-OrbitVMControl.ps1 -Action stop -Name orbit-live
   ```
   - 2 hafte sab theek chale, tab `-Action unregister` karo aur files hatao.

## Rollback (agar Xeon pe problem ho)
- Xeon wala VM stop karo.
- Is PC pe `-Action start -Name orbit-live` chalao.
- Hosts file / DNS mein wapas 192.168.5.67 kar do.
