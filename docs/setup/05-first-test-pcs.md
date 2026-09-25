# 05: Pehle 2–3 test PCs pe agent

Goal: 2–3 PCs dashboard mein **Pending** list mein aayein, approve ho, aur data dikhe. Ek RDP server bhi lo.

## Pehle ye ready ho
- Step `03` complete ho: Zabbix mein template import aur auto-registration actions ban chuke hon.
- Firewall allow rule ho (step `04`), agar test PC doosre subnet pe hai.
- Test PC pe admin rights ho (agent install ke liye).

## Har test PC pe
1. **Network check** (PowerShell):
   ```
   Test-NetConnection 192.168.5.67 -Port 10051
   Test-NetConnection 192.168.5.67 -Port 443
   ```
   - Dono `TcpTestSucceeded : True` hone chahiye.
   - `False` aaye to:
     - Firewall rule check karo (step 04).
     - Host pe Windows Firewall rule check karo (step 01).
     - VM chal raha hai ya nahi: `Invoke-OrbitVMControl.ps1 -Action status`
2. **Hosts file** (admin):
   ```
   192.168.5.67  orbit mesh.orbit zabbix.orbit n8n.orbit
   ```
   - 192.168.72.x wale PC ke liye `192.168.72.67` likho.
3. **Root certificate** (admin):
   ```
   certutil -addstore -f Root orbit-root-ca.crt
   ```
4. **Orbit installer** chalao. Jab tak installer ready nahi hai, manually karo:
   - Zabbix Agent 2 (7.0 LTS, MSI) install karo: https://www.zabbix.com/download_agents
   - Agent config `C:\Program Files\Zabbix Agent 2\zabbix_agent2.conf` mein:
     ```
     Server=
     ServerActive=orbit:10051
     Hostname=<PC ka naam>
     HostMetadata=orbit;pc;serial=<BIOS serial>
     HostInterface=<PC ki IP>
     ```
     - RDP server pe `orbit;rdp_server` likho.
     - BIOS serial dekhne ke liye: `(Get-CimInstance Win32_BIOS).SerialNumber`
   - Service restart karo: `Restart-Service "Zabbix Agent 2"`
   - **MeshCentral agent**: https://mesh.orbit → *Add Device Group* (jaise `Test`) → *Add Agent* → Windows installer download karke PC pe chalao.
5. **Test VM alt ports pe hai** (8443/20051) to `ServerActive=orbit:20051` likho. MeshCentral agent ka link khud 8443 use karega.

## Check (5 minute ke andar)
1. Zabbix → *Monitoring → Hosts*: PC `Orbit/Pending` group mein dikhe, aur *Latest data* mein values aayein.
2. MeshCentral: device **online** dikhe. *Desktop* tab se screen dikhe.
3. Orbit dashboard → **Pending**: PC dikhe. Approve karo → room choose karo → PC dashboard pe aa jaye.
4. RDP server pe: kisi PC se RDP karo. Dashboard ke RDP view mein session aur CLIENTNAME dikhe.
5. Internet test: PC ka internet (sirf gateway/DNS) band karo. 5 min mein "LAN only" dikhe.
6. Offline test: PC band karo. 3 min mein "unavailable" dikhe.

## Kuch galat ho to
- Agent log: `C:\Program Files\Zabbix Agent 2\zabbix_agent2.log`
- `cannot connect` error = network/firewall problem (step 1 dobara karo).
- Host Zabbix mein aaya par IP `10.254.2.2` dikh rahi hai = `HostInterface` missing hai. Wo line add karo.
- VM ke andar logs: `orbit-compose logs -f zabbix-server`
