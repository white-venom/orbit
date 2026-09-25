# 03: VM ke andar setup (about 15 min)

VM chal raha hona chahiye (`Invoke-OrbitVMControl.ps1 -Action status` → `running`).

## 1. Code VM mein bhejo (Windows PowerShell, sujeet)
```
cd C:\Users\SUJEET\Downloads
tar -czf orbit-src.tgz --exclude=.venv --exclude=node_modules --exclude=chat-backup --exclude=.git --exclude=.env -C C:\Users\SUJEET\Downloads Orbit
scp -P 2222 -i $HOME\.ssh\orbit_ed25519 orbit-src.tgz orbit@127.0.0.1:~/
ssh -p 2222 -i $HOME\.ssh\orbit_ed25519 orbit@127.0.0.1 "rm -rf ~/orbit-src && mkdir ~/orbit-src && tar -xzf ~/orbit-src.tgz -C ~/orbit-src --strip-components=1"
```
- `tar` Windows mein already hota hai. Secrets (`.env`) aur bade folders isme nahi jaate.
- Pehli baar "Are you sure you want to continue connecting" pooche to `yes` likho.
- Test VM alt ports pe hai to port `2223` use karo.

## 2. VM mein login
```
ssh -p 2222 -i $HOME\.ssh\orbit_ed25519 orbit@127.0.0.1
```

## 3. Bootstrap chalao (VM ke andar)
```
sudo bash ~/orbit-src/infra/vm/bootstrap.sh
```
- `sudo` password = guest password (step 02 wala).
- Test VM alt ports (8443) pe hai to ye chalao: `sudo bash ~/orbit-src/infra/vm/bootstrap.sh --port-set alt`
- Script ye karta hai:
  - Updates
  - Docker
  - Firewall (UFW)
  - Time sync
  - `/opt/orbit` folder
  - Secrets (`/opt/orbit/.env`)
  - Nightly backup
  - Saare containers start
- Dobara chalana safe hai. Code update karne ke liye bhi yahi chalao: step 1 se naya code bhejo, phir yahi command.

## 4. Check karo
```
orbit-compose ps
```
- Saare services `running` / `healthy` hone chahiye.
- `orbit-backend` tabhi aayega jab `backend/Dockerfile` ready ho.

## 5. Root certificate Windows pe lao (HTTPS warning hatane ke liye)
- Windows PowerShell mein:
  ```
  scp -P 2222 -i $HOME\.ssh\orbit_ed25519 orbit@127.0.0.1:/opt/orbit/orbit-root-ca.crt E:\Orbit-VM\
  ```
- Ye file **Orbit installer** har PC pe daalega (`certutil -addstore -f Root orbit-root-ca.crt`). GPO ho to GPO se bhi daal sakte ho.
- Apne PC pe test ke liye: file pe double-click → *Install Certificate* → *Current User* → *Trusted Root Certification Authorities*. Isme admin nahi chahiye.

## 6. Hosts file entry (admin browser wale PC pe)
- `C:\Windows\System32\drivers\etc\hosts` mein ye line (admin chahiye; Orbit installer ye khud karega):
  ```
  192.168.5.67  orbit mesh.orbit zabbix.orbit n8n.orbit
  ```
- 192.168.72.x wale PCs ke liye IP `192.168.72.67` likho.

## 7. Pehla login (sabse pehle ye karo)
1. **MeshCentral**: https://mesh.orbit. Turant account banao. Pehla account admin banta hai.
2. **Zabbix**: https://zabbix.orbit. Login `Admin` / `zabbix`, aur **password turant badlo**.
   - `infra/zabbix/orbit-windows-template.yaml` import karo (*Data collection → Templates → Import*).
   - Auto-registration actions banao (`infra/zabbix/README.md` dekho).
   - User `orbit-api` + API token banao.
3. Token ko `/opt/orbit/.env` mein daalo:
   ```
   sudo nano /opt/orbit/.env      # ORBIT_ZABBIX_TOKEN=... aur ORBIT_DATA_SOURCE=zabbix
   orbit-compose up -d orbit-backend
   ```
4. **Orbit dashboard**: https://orbit. User `admin`. Password dekhne ke liye: `sudo grep BOOTSTRAP_ADMIN_PASSWORD /opt/orbit/.env`
   - 2FA on karo.

## 8. Backup check
- VM mein: `sudo orbit-backup`. Backup `/opt/orbit/backups/<date>` mein banna chahiye.
- Windows pe backup pull karo:
  ```
  .\Pull-OrbitBackup.ps1
  ```
- Roz automatic karne ke liye (dusri machine pe copy ke saath):
  ```
  .\Pull-OrbitBackup.ps1 -RegisterTask -CopyTo \\<dusri-machine>\OrbitBackup
  ```
- Mahine mein ek baar poore VM ka OVA export karo (`06-move-to-xeon.md`).
