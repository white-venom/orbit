# MeshCentral 1.2.6 → 1.3.0 (after hours)

**Why:** the image scan (request 149b, OPEN-ITEMS O105) found 3 critical + 9 high fixable holes in the 1.2.6 image (handlebars 4.7.9, proxy-addr 2.0.7, …). The 1.3.0 image has 0 critical and 6 high.

**When:** after market hours (after 15:30), with the live lock taken. Open remote sessions drop once, and agents reconnect by themselves within about a minute.

## What changes in 1.3.0 (checked in the source, 23 Oct 2026)
The two GitHub tags were compared file by file (`git diff --no-index`).
- **No change** to the parts Orbit relies on:
  - the guest page (`views/sharing*.handlebars`, `public/scripts/*`): `connectDesktop(e, contype, tsid, consent)`, the toolbar, `sendCAD()`
  - `meshuser.js`: nodes, meshes, device shares, runcommands, removedevices
  - `meshrelay.js` (the files relay `p=5`), `meshagent.js`, `meshdesktopmultiplex.js`
  - `common.js`, the login cookie code, `db.js` (no database change), `backup.js`
  - `webserver.js` (`handleDomainRedirect` / `~showversion`, `certUrl`, the agent hash check, `PerformWSSessionAuth`): the only change is where it finds MeshCentralRouter / Assistant.
- **The one real change: the agent programs are no longer in the image.**
  - At start, MeshCentral 1.3.0 takes them from `meshcentral-data/agentbuilds/legacy-1.2.6/`, where each file is checked by size and SHA384.
  - It downloads any missing ones from MeshAgent's GitHub release `legacy-1.2.6` (in the background, without blocking the start).
  - All 31 files are byte for byte the same as the ones 1.2.6 shipped (SHA384 checked). So **PCs get no agent update**, and the agent hash, the certificate check and the `.msh` files stay the same.
  - Until the files are there, `/meshagents?id=4` has nothing to serve, so a new Orbit Setup install or "Repair remote control" fails. Step 3 below copies the files in before the switch, so no GitHub download is needed.
- Orbit's config (`infra/meshcentral/config.json`):
  - `settings.agentDownloads`: no daily GitHub check and no copies of newer agent releases.
  - `autoBackup.backupIgnoreFilesGlob`: MeshCentral's own daily zip leaves out the ~115 MB of agent files.
  - 1.2.6 ignores both keys.
- The backend accepts both versions for the Remote Desktop user's session (`TESTED_MESH_VERSIONS = ("1.2.6", "1.3.0")`), so the way back needs no code change.

**Note:** the deploy keeps a VM's explicit pin: `bootstrap.sh` changes `MESHCENTRAL_IMAGE` only when it is empty or `:latest`. So deploying the release does **not** switch the live VM. Step 4 does that on purpose. A new VM gets 1.3.0 from `.env.example`.

## Steps
VM shell: `ssh -p 2222 -i $HOME\.ssh\orbit_ed25519 orbit@127.0.0.1`.

0. **Deploy the release** that has this change (config + backend), as usual with `Update-OrbitVM.ps1`. MeshCentral restarts once because its config changed. It still runs 1.2.6.
1. **Note the numbers before the switch** (Windows, sujeet):
   - `powershell -ExecutionPolicy Bypass -File .\infra\host\Test-OrbitMeshLink.ps1`: write down "linked / online".
   - `powershell -ExecutionPolicy Bypass -File .\infra\host\Test-OrbitMeshTls.ps1`: it should say `RESULT: OK`.
2. **Back up MeshCentral's data** (in the VM):
   ```
   sudo mkdir -p /root/mc-backup
   sudo sh -c 'orbit-compose exec -T meshcentral tar czf - -C /opt/meshcentral meshcentral-data meshcentral-files > /root/mc-backup/meshcentral-before-1.3.0.tgz'
   sudo ls -l /root/mc-backup/
   ```
   This is the same copy the nightly `orbit-backup.sh` makes. The file should be several MB; 0 bytes means it failed, so stop there.
3. **Copy the agent programs in** (while 1.2.6 still runs; 1.2.6 ignores this folder):
   ```
   sudo orbit-compose exec -T meshcentral sh -c 'set -e; b=/opt/meshcentral/meshcentral-data/agentbuilds; d=$b/legacy-1.2.6; mkdir -p "$d"; chmod 700 "$b" "$d"; cd /opt/meshcentral/meshcentral/agents; for f in MeshCmd*.exe MeshService*.exe meshagent_*; do [ -f "$f" ] && cp -p "$f" "$d/"; done; ls "$d" | wc -l'
   ```
   Expect **31**. If a file differs, 1.3.0 doesn't use it and downloads that one from GitHub instead.
4. **Switch the image:**
   ```
   sudo sed -i 's#^MESHCENTRAL_IMAGE=.*#MESHCENTRAL_IMAGE=ghcr.io/ylianst/meshcentral:1.3.0#' /opt/orbit/.env
   grep ^MESHCENTRAL_IMAGE= /opt/orbit/.env
   sudo orbit-compose pull meshcentral
   sudo orbit-compose up -d meshcentral
   sudo orbit-compose logs --tail 80 meshcentral
   ```
   - Good sign: `MeshCentral HTTP server running`, and no line about default agent downloads.
   - Bad signs: `Release asset not found`, `does not match its expected size and SHA384`, `Unable to load the downloaded default agent files`.
   - The digest should be `sha256:1f678b70c676ce744e37e0fe91674d2649756579da8eea28a2d41404f235d68f`. Check it with `sudo docker image inspect ghcr.io/ylianst/meshcentral:1.3.0 --format '{{index .RepoDigests 0}}'`.
5. **Checks:**
   - Version: `sudo orbit-compose exec -T orbit-backend python -c "import httpx;print(httpx.get('http://meshcentral:4430/orbit-version').text)"` should print `MeshCentral v1.3.0`.
   - Agent download: `sudo orbit-compose exec -T orbit-backend python -c "import httpx;r=httpx.get('http://meshcentral:4430/meshagents?id=4');print(r.status_code,len(r.content))"` should print `200` and about 3.4 MB.
   - `Test-OrbitMeshLink.ps1` and `Test-OrbitMeshTls.ps1` should both say `RESULT: OK`. The "online" count should be back to the number from step 1 within a few minutes.
   - On a lab PC (e.g. ORBIT-LAB-05), from the dashboard:
     - Remote → Screen with control
     - a view-only link (no input)
     - the **Ctrl+Alt+Del** button after Disconnect
     - Terminal
     - Files (browse, upload, download)
     - a screenshot
     - a small script job
   - On an RDP server with a user signed in (WIN-4MAVCETH9KR): Remote → pick the user's session. The session picker is offered (not "Console only"), and the user sees the notice and bar.
   - The next day: still no agent update wave (the binaries are the same), and `Test-OrbitMeshLink.ps1` is OK.

## Way back
- **The database is not migrated:** `db.js` is the same in both versions, and 1.3.0 adds only the `agentbuilds/` folder (1.2.6 ignores it).
- **Quick way back** (no data restore needed). In the VM:
  ```
  sudo sed -i 's#^MESHCENTRAL_IMAGE=.*#MESHCENTRAL_IMAGE=ghcr.io/ylianst/meshcentral:1.2.6#' /opt/orbit/.env
  sudo orbit-compose up -d meshcentral
  ```
  - The backend still accepts 1.2.6, and later deploys keep this pin.
  - Then run `Test-OrbitMeshLink.ps1` and `Test-OrbitMeshTls.ps1`.
- **Only if MeshCentral's data is damaged:** restore the backup from step 2.
  1. Find the volume names with `sudo docker volume ls | grep meshcentral`.
  2. Run:
     ```
     sudo orbit-compose stop meshcentral
     sudo docker run --rm --entrypoint sh -v <data volume>:/opt/meshcentral/meshcentral-data -v <files volume>:/opt/meshcentral/meshcentral-files -v /root/mc-backup:/b:ro ghcr.io/ylianst/meshcentral:1.2.6 -c 'cd /opt/meshcentral && find meshcentral-data meshcentral-files -mindepth 1 -maxdepth 1 -exec rm -rf {} + && tar xzf /b/meshcentral-before-1.3.0.tgz'
     sudo orbit-compose up -d meshcentral
     ```
- After a way back, set `.env.example` back to 1.2.6 in the repo too, so a new VM doesn't get 1.3.0.
