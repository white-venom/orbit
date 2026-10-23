# 03: Setup inside the VM (about 15 min)

The VM must be running (`Invoke-OrbitVMControl.ps1 -Action status` → `running`).

## Updating an existing VM: one command
From Windows (`sujeet`, no admin), deploy the last commit, including a fresh dashboard build:
```
cd C:\Users\SUJEET\Downloads\Orbit\infra\host
powershell -ExecutionPolicy Bypass -File .\Update-OrbitVM.ps1
```
- It reads the VM guest password from `E:\Orbit-VM\secrets` for `sudo`, and never shows it.
- It checks `/api/health` and that the dashboard page loads on `https://192.168.5.67:8443` at the end.
- `-SkipUiBuild` deploys the backend only (when the dashboard did not change). `-Name orbit-live` for the live VM later.
- Migrations run by themselves when the backend starts.
- **Before a release:** run `infra\tools\Test-OrbitDependencies.ps1` (pip-audit, npm audit and Trivy on the libraries and images; exit 1 = a HIGH/CRITICAL finding with a fix; `-Install` sets up the tools once, `-SkipImages` is the quick version). Once per clone, run `infra\tools\Install-OrbitGitHooks.ps1`: it adds the secret check (gitleaks) that stops a commit with a password, key or token in it. **The same checks run on GitHub** (`.github/workflows/checks.yml`, tab Actions of `white-venom/orbit`): backend, frontend and Linux agent tests plus the secret, library and config scans on every pull request and push to main / release; Playwright and the Windows agent tests on `release/**` pushes and Sundays; everything nightly at 02:00 IST. Check that the release branch's run is green before deploying.
- **After a successful deploy** the script frees disk in the VM by itself: `docker image prune -f` and `docker builder prune` (keeps about 1 GB of cache). If this fails it only warns; the deploy stays good. Going back (`Orbit-Recover.ps1` option 4) rebuilds from the last good commit's source, so it does not need the removed images.
- A new `orbit.*` item in the Zabbix template: `powershell -ExecutionPolicy Bypass -File .\Import-OrbitZabbixTemplates.ps1`, **after** the PCs run the agent version that has it (`07-agent-updates.md`).
- The manual steps below are the same thing, done by hand.

## 1. Send the code to the VM (Windows PowerShell, sujeet)
Preferred: the last commit (what was tested), not the working folder with half-done edits:
```
cd C:\Users\SUJEET\Downloads\Orbit
C:\Users\SUJEET\tools\git\cmd\git.exe archive --format=tar.gz --prefix=Orbit/ -o ..\orbit-src.tgz HEAD
scp -P 2222 -i $HOME\.ssh\orbit_ed25519 ..\orbit-src.tgz orbit@127.0.0.1:~/
ssh -p 2222 -i $HOME\.ssh\orbit_ed25519 orbit@127.0.0.1 "rm -rf ~/orbit-src && mkdir ~/orbit-src && tar -xzf ~/orbit-src.tgz -C ~/orbit-src --strip-components=1"
```
- Without git: `tar -czf orbit-src.tgz --exclude=.venv --exclude=node_modules --exclude=chat-backup --exclude=.git --exclude=.env -C C:\Users\SUJEET\Downloads Orbit`
- Secrets (`.env`) and large folders are not included.
- `scp` with **two** remote files in one command fails on Windows OpenSSH ("filename does not match request"). Copy one file per command.

### Dashboard build (on Windows, optional but faster)
The VM can build the dashboard itself (bootstrap uses a `node:22-alpine` container). On 2026-09-25 it was built on Windows instead, into a scratch folder so the repo's `frontend\dist` and the live preview are not touched:
```
$env:Path = "C:\Users\SUJEET\tools\node-v24.21.0-win-x64;$env:Path"
cd C:\Users\SUJEET\Downloads\Orbit\frontend
.\node_modules\.bin\tsc.cmd -b --noEmit
.\node_modules\.bin\vite.cmd build --outDir $env:TEMP\orbit-dist\dist --emptyOutDir
tar -czf $env:TEMP\orbit-dist.tgz -C $env:TEMP\orbit-dist dist
scp -P 2222 -i $HOME\.ssh\orbit_ed25519 $env:TEMP\orbit-dist.tgz orbit@127.0.0.1:~/
```
In the VM, unpack it to `/opt/orbit/src/frontend/dist` **before** the bootstrap and run the bootstrap with `--skip-ui-build`
(its rsync excludes `frontend/dist/`, so the files stay; Caddy serves `ORBIT_UI_DIST` = `/opt/orbit/src/frontend/dist`):
```
sudo mkdir -p /opt/orbit/src/frontend && sudo rm -rf /opt/orbit/src/frontend/dist && sudo tar -xzf ~/orbit-dist.tgz -C /opt/orbit/src/frontend
sudo bash ~/orbit-src/infra/vm/bootstrap.sh --skip-ui-build
```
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
- `sudo` password = the guest password (from step 02; see there how to read the DPAPI copy).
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

- On 2026-09-25 the first run took about 8 minutes (updates, Docker, image pulls, backend build).

## 4. Check
```
sudo orbit-compose ps
```
- `sudo` is needed: the `orbit` user is not in the `docker` group (on purpose; that group equals root).
- All services should be `running` / `healthy` (`zabbix-server`, `meshcentral` and `zabbix-agent` have no healthcheck, so they only show `Up`).
- `orbit-backend` appears only when `backend/Dockerfile` is ready.
- Memory measured on `orbit-test` (6 GB) right after the start, before any agents: postgres 198 MB, backend 85 MB, MeshCentral 79 MB, Zabbix server 61 MB, Zabbix web 27 MB, Caddy 13 MB, syslog 5 MB; the whole VM used about 1.1 GB. The compose memory limits are caps, not reservations.
- From Windows (no hosts entry needed):
  ```
  curl.exe -sk --resolve orbit:8443:127.0.0.1 https://orbit:8443/api/health
  curl.exe -sk -o NUL -w "%{http_code}" --resolve zabbix.orbit:8443:127.0.0.1 https://zabbix.orbit:8443/
  curl.exe -sk -o NUL -w "%{http_code}" --resolve mesh.orbit:8443:127.0.0.1 https://mesh.orbit:8443/
  ```
  A TCP connect to port 10051 always succeeds (VirtualBox NAT answers even when Zabbix is down). To prove Zabbix itself answers, send an "active checks" request; an unknown host gets `{"response":"failed","info":"host [...] not found"}`.

## 5. Copy the root certificate to Windows (removes the HTTPS warning)
- In Windows PowerShell:
  ```
  scp -P 2222 -i $HOME\.ssh\orbit_ed25519 orbit@127.0.0.1:/opt/orbit/orbit-root-ca.crt C:\Users\SUJEET\Downloads\Orbit\agent\installer\bin\
  ```
- The **Orbit installer** always pins `agent\installer\bin\orbit-root-ca.crt` for its auto-updates. It adds it to *Local Computer → Trusted Root Certification Authorities* only with `-TrustRootCa`: use that on the PCs of people who open the dashboard, not on every PC (a CA trusted everywhere could fake any website if its key ever leaked; `docs/security-review.md`). A GPO for the admin PCs works too.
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
Done for `orbit-test` on 2026-09-25 (all passwords are DPAPI files in `E:\Orbit-VM\secrets\`, readable only by `sujeet`).
1. **MeshCentral**: https://mesh.orbit:8443. Create an account right away. The first account becomes the admin.
   - 2-step verification is forced (section 9): at the first login MeshCentral keeps you on *My Account* until you add an authenticator app.
   - Without the browser (what was done): in the VM,
     `sudo docker exec -w /opt/meshcentral orbit-meshcentral-1 node meshcentral/meshcentral --createaccount orbitadmin --pass '<pw>' --email orbitadmin@orbit.lan`,
     then `sudo docker restart orbit-meshcentral-1`. The first account is site admin by itself (`--adminaccount` only works while MeshCentral is stopped).
   - Create the device group **Orbit**. Then *Add Agent* → Windows x64 *background service*, and save the exe as `agent\installer\bin\meshagent64-Orbit.exe` for the installer.
   - Without the browser: `meshctrl.js adddevicegroup --name Orbit` and `meshctrl.js agentdownload --type 4 --installflags 2 --id '<group id>'`.
     `agentdownload` only works over https, so inside the MeshCentral container point it at Caddy:
     add `<caddy container IP> mesh.orbit` to the container's `/etc/hosts` and use `--url wss://mesh.orbit:443`.
     The exe is signed with MeshCentral's own code-signing certificate, so Windows shows the signature as not trusted.
2. **Zabbix**: https://zabbix.orbit:8443. Log in with `Admin` / `zabbix`, and **change the password right away**.
   - All of the following is done by `infra\zabbix\zabbix-api-setup.py` (run on Windows; see the top of the file). It also replaces the default Admin password:
   - Import `infra/zabbix/orbit-windows-template.yaml` (*Data collection → Templates → Import*).
   - Create the auto-registration actions (see `infra/zabbix/README.md`).
   - Create the user `orbit-api` + an API token.
3. Put the token in `/opt/orbit/.env`:
   ```
   sudo nano /opt/orbit/.env      # ORBIT_ZABBIX_TOKEN=... and ORBIT_DATA_SOURCE=zabbix
   sudo orbit-compose up -d orbit-backend
   ```
   - Check: `/api/health` shows `"data_source":"zabbix"`, and the backend log shows `zabbix sync`.
   - The VM's own agent registers as host `orbit-vm` in `Orbit/Infrastructure` within a minute of the actions existing.
4. **Orbit dashboard**: https://orbit:8443. User `admin`. To see the password: `sudo grep BOOTSTRAP_ADMIN_PASSWORD /opt/orbit/.env`
   - Turn on 2FA.

## 8. Backup check
- In the VM: `sudo orbit-backup`. A backup should be created in `/opt/orbit/backups/<date>`.
- Pull the backup to Windows (default folder `E:\Orbit-VM\backups`; while E: is filling up, use `-Destination C:\Orbit-Backups\backups`):
  ```
  .\Pull-OrbitBackup.ps1
  ```
- To make it automatic every day (with a copy to another machine; Windows asks for your password once, because the task also runs while you are logged off):
  ```
  .\Pull-OrbitBackup.ps1 -RegisterTask -CopyTo \\<other-machine>\OrbitBackup
  ```
- Once a month, export the whole VM as an OVA (`06-move-to-xeon.md`).

### Second copy on GitHub (encrypted)
Why: the pulled backups sit on this PC; if it dies, they die with it. Each backup folder also goes, encrypted, to a separate **private** GitHub repo as a release file (not a git commit). Scripts: `infra\host\Push-OrbitBackupToGitHub.ps1` (upload) and `Get-OrbitBackupFromGitHub.ps1` (restore). No admin.

**One time, in this order:**
1. **Ops:** create the repo private, with one commit (a release needs one):
   ```
   gh repo create white-venom/orbit-backups --private --add-readme --description "Orbit encrypted backups"
   ```
   Leave "release immutability" off in its settings, or old tags can't be deleted.
2. **The user:** choose the backup passphrase (asked twice, at least 16 characters, e.g. 5 or more random words):
   ```
   cd C:\Users\SUJEET\Downloads\Orbit\infra\host
   powershell -ExecutionPolicy Bypass -File .\Push-OrbitBackupToGitHub.ps1 -SetPassphrase
   ```
   - It is saved DPAPI-protected for this Windows user only (`%LOCALAPPDATA%\OrbitBackup\passphrase.dpapi`), never printed or logged.
   - **Keep a copy OFF this PC** (password manager on the phone, or paper in the office safe). Without it nobody can open the GitHub copies, and the saved copy dies with this PC.
   - Check the written copy any time: `-TestPassphrase`.
3. **First run by hand:** `-WhatIf` shows the plan (nothing changes), then run it without `-WhatIf`. It ends with `RESULT: OK` or `RESULT: FAIL`.
4. **Every night:** `-RegisterTask` makes the task *Orbit backup to GitHub (your user name)*, daily at 02:30: it runs `Pull-OrbitBackup.ps1` (from the VM) and then the upload. It asks for your Windows password once (it goes to Task Scheduler; the script doesn't keep it), because the task runs while you are signed out.
   - If Windows refuses, the script prints the exact lines for an admin to run.
   - After a Windows password change, run `-RegisterTask` again.
   - The separate *Orbit backup pull* task is then not needed.

**What a run does:**
- Refuses to upload unless the repo exists and is **PRIVATE**.
- For each backup folder in `C:\Orbit-Backups\backups` that isn't on GitHub yet: checks its `SHA256SUMS`, zips and encrypts it, uploads it as release `backup-<yyyy-mm-dd_HHMM>` (one `orbit-backup-<stamp>.orbitbak` file; the release notes hold its SHA-256).
- Then downloads it again, checks the SHA-256, decrypts it into a temporary folder and compares every file. A copy that fails this is deleted from GitHub again, and the next run retries.
- Retention: the newest backup of each of the last **14 days** with a backup, plus the first backup of each of the last **12 months**. Older `backup-*` releases are deleted with their tags. Other releases are never touched.
- Log: `C:\Orbit-Backups\logs\github-backup.log`. Exit code 0 = OK, 1 = a backup failed, 2 = setup problem (no passphrase, gh not signed in, repo missing or not private).
- Temporary files: `C:\Orbit-Backups\github-work` (you, SYSTEM and Administrators only), emptied after each backup.
- Encryption (file format at the top of `OrbitBackup.Common.ps1`): AES-256-CBC + HMAC-SHA256 (encrypt-then-MAC), key from the passphrase with PBKDF2-SHA256, 600,000 iterations, a random salt and IV per file. GCM isn't in Windows PowerShell 5.1's .NET.
- **Once a month, a test restore:** `powershell -ExecutionPolicy Bypass -File .\Get-OrbitBackupFromGitHub.ps1 -VerifyOnly` (downloads the newest, decrypts it, checks it, keeps nothing).

### Restore from GitHub (this PC is dead)
On any Windows PC (the Xeon, or a new machine):
1. Install the GitHub CLI (https://cli.github.com, or the portable zip) and sign in: `gh auth login` (white-venom, or an account that can read the backup repo).
2. Get the Orbit scripts: `gh repo clone white-venom/orbit`, then `cd orbit\infra\host`.
3. See the backups: `powershell -ExecutionPolicy Bypass -File .\Get-OrbitBackupFromGitHub.ps1 -List`
4. Get one (leave out `-Tag` for the newest):
   ```
   powershell -ExecutionPolicy Bypass -File .\Get-OrbitBackupFromGitHub.ps1 -Tag 2026-10-05_0130 -Destination C:\Orbit-Restore
   ```
   - Type the passphrase from your copy kept off the old PC.
   - It downloads the file (`gh release download`), checks the SHA-256 against the release notes, then the passphrase and the HMAC tag over the whole file (a wrong passphrase or a changed file is refused before anything is decrypted). Then it decrypts and unpacks to `C:\Orbit-Restore\<stamp>` (you, SYSTEM and Administrators only) and checks `SHA256SUMS`.
   - No GitHub CLI? Download the `.orbitbak` file from the release page in a browser and use `-File <path to the .orbitbak>` instead of `-Tag`.
5. Build the new host and VM: `01-admin-one-time.md`, `02-create-vm.md`, then steps 1–3 of this guide. Or import the newest monthly OVA (`06-move-to-xeon.md`) and bring it up to date with the backup.
6. Restore the folder into the VM with `Restore-OrbitBackup.ps1` when the repo has it (`Get-Help .\Restore-OrbitBackup.ps1 -Detailed`). Until then, by hand. What each file holds:

   | File | Restores |
   |---|---|
   | `orbit-secrets.tar.gz` | `/opt/orbit`: `.env`, `meshcentral/config.json`, `orbit-root-ca.crt` (same keys and root CA, so PCs keep trusting the server) |
   | `caddy-data.tar.gz` | Caddy's `/data` (the Orbit root CA) |
   | `door-ca.tar.gz` | the backend's `/srv/orbit-door-ca` (the outside door's CA; volume `orbit-door-ca`, owner 10001, key mode 600). Without it PCs outside the office get new door certificates by themselves within a day (`docs/setup/outside-door-safety.md`) |
   | `policy-key.tar.gz` | the backend's `/srv/orbit-policy-key` (the restriction-policy signing key; volume `orbit-policy-key`, owner 10001, key mode 600). Put it back before the stack starts: without it a rebuilt server signs policies with a new key and the PCs keep their last trusted policy until they get the new public key |
   | `meshcentral.tar.gz` | MeshCentral's `/opt/meshcentral` (devices, agent certificates, users) |
   | `globals.sql`, `orbit.dump`, `zabbix.dump` | PostgreSQL: `psql -f globals.sql`, then `pg_restore` into the `orbit` and `zabbix` databases |
   | `agent-packages.tar.gz`, `orbit-releases-packages.tar.gz` | `/opt/orbit/agent-packages` and the backend's `/srv/orbit-releases` (signed agent updates) |
   | `n8n.tar.gz` | n8n's `/home/node/.n8n` (only once n8n runs) |
7. If the new server has another IP, point the agents to it (`06-move-to-xeon.md`, step 5).
8. Delete `C:\Orbit-Restore` when done (it holds the server's secrets).

## 9. MeshCentral: certificate check and 2-step verification
Why: `docs/security-review.md`, N1 and N3.

**What the bootstrap does (nothing to do by hand):**
- It makes a fixed certificate for `mesh.orbit` in `/opt/orbit/mesh-cert`: RSA, 2 years, signed by the Orbit root CA (the same root as the dashboard, so PCs need nothing new).
- Caddy serves it for `mesh.orbit` only (`MESH_TLS_MODE=file` in `/opt/orbit/.env`). A fresh VM starts with Caddy's own certificate, because the root CA exists only after Caddy's first start; the bootstrap switches over at its end.
- MeshCentral reads the same certificate from Caddy (`certUrl`) and agents are checked against it (`ignoreAgentHashCheck: false`).
- MeshCentral is restarted only when its config or that certificate changed. Agents reconnect by themselves.
- Renewal: every bootstrap run (so every `Update-OrbitVM.ps1`) renews the certificate when less than 60 days are left. Deploy at least once in that window; `Test-OrbitMeshTls.ps1` warns 30 days before the end.

**Check (Windows, sujeet):** `powershell -ExecutionPolicy Bypass -File .\infra\host\Test-OrbitMeshTls.ps1`. It is read-only and ends with `RESULT: OK` or `RESULT: PROBLEM` and the reasons.

**Rollback (in the VM), if agents stop connecting:**
```
sudo orbit-mesh-hashcheck off      # the old behaviour: agents are not checked (unsafe on the LAN)
sudo orbit-mesh-hashcheck on       # the check back on
sudo orbit-mesh-hashcheck status
```
The choice is kept in `/opt/orbit/.env` (`MESH_AGENT_HASH_CHECK`), so later deploys keep it.

**2-step verification** (forced for every MeshCentral account):
1. https://mesh.orbit:8443 → log in → tab *My Account* → *Account Security* → *Manage authenticator app*.
2. Scan the QR code with an authenticator app, type the 6-digit code, OK.
3. *Manage backup codes* → generate and keep them offline.

**Phone and backup codes lost** (break-glass, in the VM; not tested here, from MeshCentral's `--resetaccount` help). It removes 2-step verification and sets a new password. MeshCentral must be stopped:
```
sudo orbit-compose stop meshcentral
sudo orbit-compose run --rm --no-deps --entrypoint node meshcentral /opt/meshcentral/meshcentral/meshcentral --configfile /opt/meshcentral/meshcentral-data/config.json --resetaccount <user> --pass '<temporary password>'
sudo orbit-compose start meshcentral
```
Then log in, change the password and set up 2-step verification again.

## 10. Remote control: Orbit's MeshCentral login (Phase 2)
Why: the dashboard's "Remote" button, power actions, scripts and screenshots go through MeshCentral. Staff get no MeshCentral account: Orbit talks to MeshCentral as one MeshCentral account, inside the VM (`backend/app/mesh/client.py`).

**What the bootstrap does (nothing to do by hand):**
- It copies MeshCentral's **login token key** into `/opt/orbit/.env` as `ORBIT_MESH_TOKEN_KEY` (root only, never printed). The backend makes its own short login cookies with it (2 minutes, one per connection). They skip MeshCentral's 2-step verification, like MeshCentral's own tools.
- It sets `ORBIT_MESH_USER` to the MeshCentral account Orbit acts as: MeshCentral's oldest site admin (on `orbit-test`: `user//orbitadmin`, who made the device group **Orbit**). A value you set there yourself is kept while that account exists. Its actions show under that name in MeshCentral's own log.
- The key is read from MeshCentral's own database file, read-only. `meshcentral --logintokenkey` would print the same key, but it starts a second MeshCentral process that rewrites that file while the server runs, so the bootstrap doesn't use it.
- When either value changed, it re-creates `orbit-backend` so the backend picks them up.
- Orbit uses only the devices in the MeshCentral device group **Orbit**. A device is linked to its MeshCentral node only through the node id its own Orbit agent reports (agent 0.2.1 or later), never by name.
- MeshCentral runs with `desktopMultiplex: true` (`infra/meshcentral/config.json`): it then drops keyboard and mouse input of view-only viewers on the server, so staff with only the "view only" right really can't take control. The first deploy with it restarts MeshCentral once; agents reconnect by themselves.
- The first bootstrap on a new VM: MeshCentral has no admin account yet, so the bootstrap warns and remote control stays off. Create the account (step 7), then run the bootstrap again.

**Check (Windows, sujeet):** `powershell -ExecutionPolicy Bypass -File .\infra\host\Test-OrbitMeshLink.ps1`. It is read-only and ends with `RESULT: OK` or `RESULT: PROBLEM` and the reasons. It shows whether the key is set (never the key), whether it matches MeshCentral's, the account, whether the backend container has it, and the backend's own check: `docker exec <backend> python -m app.mesh.check` logs in to MeshCentral, reads the device list and prints counts only.

**Where it shows in the dashboard:** *Settings → Remote control* (super admins): the MeshCentral connection, how many devices are linked, the consent mode per device type and how long a session link is valid.

**If MeshCentral is ever rebuilt** (new database, so a new key): deploy again. The bootstrap copies the new key.
