# 03: Setup inside the VM (about 15 min)

The VM must be running (`Invoke-OrbitVMControl.ps1 -Action status` → `running`).

## 1. Send the code to the VM (Windows PowerShell, sujeet)
```
cd C:\Users\SUJEET\Downloads
tar -czf orbit-src.tgz --exclude=.venv --exclude=node_modules --exclude=chat-backup --exclude=.git --exclude=.env -C C:\Users\SUJEET\Downloads Orbit
scp -P 2222 -i $HOME\.ssh\orbit_ed25519 orbit-src.tgz orbit@127.0.0.1:~/
ssh -p 2222 -i $HOME\.ssh\orbit_ed25519 orbit@127.0.0.1 "rm -rf ~/orbit-src && mkdir ~/orbit-src && tar -xzf ~/orbit-src.tgz -C ~/orbit-src --strip-components=1"
```
- `tar` is already part of Windows. Secrets (`.env`) and large folders are not included.
- The first time, if it asks "Are you sure you want to continue connecting", type `yes`.
- If the test VM is on the alt ports, use port `2223`.

## 2. Log in to the VM
```
ssh -p 2222 -i $HOME\.ssh\orbit_ed25519 orbit@127.0.0.1
```

## 3. Run the bootstrap (inside the VM)
```
sudo bash ~/orbit-src/infra/vm/bootstrap.sh
```
- `sudo` password = the guest password (from step 02).
- If the test VM is on the alt ports (9443), run this: `sudo bash ~/orbit-src/infra/vm/bootstrap.sh --port-set alt`
- The script sets up:
  - Updates
  - Docker
  - Firewall (UFW)
  - Time sync
  - `/opt/orbit` folder
  - Secrets (`/opt/orbit/.env`)
  - Nightly backup
  - Starts all containers
- Running it again is safe. Use the same command to update the code: send the new code with step 1, then run this command.

## 4. Check
```
orbit-compose ps
```
- All services should be `running` / `healthy`.
- `orbit-backend` appears only when `backend/Dockerfile` is ready.

## 5. Copy the root certificate to Windows (removes the HTTPS warning)
- In Windows PowerShell:
  ```
  scp -P 2222 -i $HOME\.ssh\orbit_ed25519 orbit@127.0.0.1:/opt/orbit/orbit-root-ca.crt C:\Users\SUJEET\Downloads\Orbit\agent\installer\bin\
  ```
- The **Orbit installer** imports `agent\installer\bin\orbit-root-ca.crt` into *Local Computer → Trusted Root Certification Authorities* on every PC. If you have GPO, you can also push it with GPO.
- To test on your own PC: double-click the file → *Install Certificate* → *Current User* → *Trusted Root Certification Authorities*. This does not need admin rights.
- If the VM is ever rebuilt, Caddy makes a new root CA. Copy it again and re-run the installer on the PCs.

## 6. Hosts file entry (on the admin's browser PC)
- Add this line to `C:\Windows\System32\drivers\etc\hosts` (needs admin; on PCs with the Orbit installer this is done for you):
  ```
  192.168.5.67  orbit mesh.orbit zabbix.orbit n8n.orbit
  ```
- For PCs on 192.168.72.x, use the IP `192.168.72.67`.
- The installer replaces a hand-made line like this with its own tagged line (`# orbit-agent`).

## 7. First login (do this first)
All sites are on host port **8443** (9443 for the test VM on the Alt port set), never 443: IIS owns 443 on the host.
1. **MeshCentral**: https://mesh.orbit:8443. Create an account right away. The first account becomes the admin.
   - Create the device group **Orbit**. Then *Add Agent* → Windows x64 *background service*, and save the exe as `agent\installer\bin\meshagent64-Orbit.exe` for the installer.
2. **Zabbix**: https://zabbix.orbit:8443. Log in with `Admin` / `zabbix`, and **change the password right away**.
   - Import `infra/zabbix/orbit-windows-template.yaml` (*Data collection → Templates → Import*).
   - Create the auto-registration actions (see `infra/zabbix/README.md`).
   - Create the user `orbit-api` + an API token.
3. Put the token in `/opt/orbit/.env`:
   ```
   sudo nano /opt/orbit/.env      # ORBIT_ZABBIX_TOKEN=... and ORBIT_DATA_SOURCE=zabbix
   orbit-compose up -d orbit-backend
   ```
4. **Orbit dashboard**: https://orbit:8443. User `admin`. To see the password: `sudo grep BOOTSTRAP_ADMIN_PASSWORD /opt/orbit/.env`
   - Turn on 2FA.

## 8. Backup check
- In the VM: `sudo orbit-backup`. A backup should be created in `/opt/orbit/backups/<date>`.
- Pull the backup to Windows:
  ```
  .\Pull-OrbitBackup.ps1
  ```
- To make it automatic every day (with a copy to another machine):
  ```
  .\Pull-OrbitBackup.ps1 -RegisterTask -CopyTo \\<other-machine>\OrbitBackup
  ```
- Once a month, export the whole VM as an OVA (`06-move-to-xeon.md`).
