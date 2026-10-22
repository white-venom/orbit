# 07 · Agent updates and releases (signed, staged)

Update the Orbit agent on every PC from the dashboard, without visiting the PCs. Each PC checks every 15 minutes, downloads the package, verifies its signature and every file, then runs the package's installer in upgrade mode.

**Why it is safe:** this channel runs code as SYSTEM on every PC, so a PC installs a package only when:
- it is signed with the Orbit signing key, which exists only on the host PC (DPAPI-protected, never in git or the VM);
- the package and every file match the signed list;
- the HTTPS certificate comes from the Orbit root CA pinned at install time;
- a lower version comes with a separately signed rollback permission that has not expired.

A stolen dashboard login can only move PCs between versions you have already signed. It can't add code: the dashboard's **Upload release** accepts only files signed with the host PC's key, and Orbit never signs anything itself.

## Who does what
| Step | Where | Who |
|---|---|---|
| Create the signing key (once) | Host PC, PowerShell, no admin | Operator (Windows user `sujeet`) |
| Build and sign a release | Host PC (`New-OrbitRelease.ps1`) | Operator |
| Upload the release, choose the installer for new installs | Dashboard → Admin → **Agent updates** → Releases | Super admin |
| Roll out, pause, roll back | Dashboard → Admin → **Agent updates** | Super admin |

The older way still works: `Publish-OrbitAgentUpdate.ps1` publishes an update package over SSH (section 3), and `New-OrbitInstallerZip.ps1 -Upload` copies an installer zip. A zip copied that way has no signed release, so **Orbit Setup refuses it**; the dashboard's manual download still works.

## Order for a new version (checklist)
1. Change the agent code, raise `agent\VERSION` (and the two defaults: `$OrbitVersion` in `agent\installer\Install-Orbit.ps1` and `agent\collectors\OrbitCommon.ps1`), test, commit.
2. Host PC: `.\infra\tools\New-OrbitSetupExe.ps1` (Orbit Setup + the tray app into `agent\installer\bin\tray\`).
3. Host PC: `.\infra\tools\New-OrbitRelease.ps1 -Notes "…"` → `%USERPROFILE%\Orbit-releases\Orbit-Release-<v>.zip` ("Releases" below).
4. Deploy the backend if the release needs it (`infra\host\Update-OrbitVM.ps1`).
5. Dashboard: **Admin → Agent updates → Releases → Upload release**, then **Use for new installs** on its row.
6. Host PC: `.\infra\tools\New-OrbitSetupExe.ps1 -UploadOnly $HOME\Downloads\Orbit-Setup-<v>.exe` (the `/get` page) and `.\infra\tools\Publish-OrbitSetupSite.ps1` (the public page): the same file in both places.
   **Steps 4–6 go together when Orbit Setup changed** (0.2.6): after the deploy an older Setup can still install but can't send the PC's details (426 `setup_outdated`), and the new Setup refuses a release older than itself, so upload the release, choose it for new installs and upload the new Setup right after the deploy.
7. Roll out: test PCs → one branch → all (section 4).
8. New `orbit.*` items: `.\infra\host\Import-OrbitZabbixTemplates.ps1` once the PCs run the new version (section 3, step 4).

## 1. Create the signing key (once)
```powershell
cd C:\Users\SUJEET\Downloads\Orbit
.\infra\tools\New-OrbitAgentSigningKey.ps1 -WithPassphrase
```
- The private key goes to `E:\Orbit-VM\secrets\orbit-agent-signing.key.dpapi`. Only this Windows user can open it, and with `-WithPassphrase` only with the passphrase too.
- The public key goes to `agent\installer\update-pubkey.txt`. **Commit it.** The installer copies it to `C:\Program Files\Orbit\update-pubkey.txt` on every PC.
- **Back it up.** Copy the `secrets` folder to an encrypted USB stick, and write the passphrase down somewhere safe. Without the key no PC accepts a new update, and every PC must be reinstalled by hand.

## 2. Put the agent on the PCs (once, by hand)
Agents older than 0.2.0 have no updater, so every PC gets the current agent once, the usual way (`docs/setup/05-first-test-pcs.md`: Orbit Setup, the installer zip, the push script or GPO). The agent folder must contain `installer\update-pubkey.txt` and `installer\bin\orbit-root-ca.crt` (the installer zip and the release have both).
- On the PC, `C:\ProgramData\Orbit\installed.json` should show `"auto_update":true`.
- Task Scheduler → `\Orbit\Orbit Agent Update` should exist (SYSTEM, every 15 minutes).
- On the dashboard, the PC changes from **Not checking in** to **No update planned** within 20 minutes.

## 3. Publish a new version
1. Change the agent code, raise `agent\VERSION` (for example `0.2.0` → `0.2.1`), test, and commit. Then build the tray app with `.\infra\tools\New-OrbitSetupExe.ps1` (no `-NoPackageCopy`): it puts `Orbit.exe` and `Orbit-Setup.exe` into `agent\installer\bin\tray\`, which is not in git, and a package built without them has no tray icon (0.2.4 went out that way).
2. Publish:
   ```powershell
   .\infra\tools\Publish-OrbitAgentUpdate.ps1 -Notes "Fixes the idle helper on Windows 11 24H2"
   ```
   It builds `E:\Orbit-VM\agent-packages\0.2.1\`, signs it, copies it to the VM and registers it. Add `-Name orbit-live` for the live VM.
   - `-IncludeZabbixMsi` also ships a newer Zabbix Agent 2 MSI (about 18 MB). Leave out the MeshCentral agent: MeshCentral updates it by itself.
   - A version can't be published twice with different content. If something is wrong, raise the version again.
3. The version appears under **Published versions**. Nothing changes on the PCs yet.
4. **New Zabbix items** (a new `orbit.*` key in the template): run `.\infra\host\Import-OrbitZabbixTemplates.ps1` **after** the PCs run the new version. Imported earlier, Zabbix asks the old agent, marks the item "Not supported" ("Unknown metric") and only asks again after its retry time (about 10 minutes); harmless, but the data starts later.

## Releases: upload in the dashboard
A **release** is one file, `Orbit-Release-<version>.zip`, built and signed on the host PC. It holds the signed update package (for PCs that have Orbit) and the installer zip for new PCs (the one "Install agent", 1-hour links and Orbit Setup hand out), tied together by a signed `release.json`. Nothing is copied over SSH, and no admin rights are needed.

**Shorter way (request 138):** the **Signing** tab on Agent updates does all of the steps below (build Orbit Setup, sign, upload, use for new installs, publish Orbit Setup) from the dashboard, with only the passphrase typed: see `signing-from-the-dashboard.md`. The manual steps here stay the fallback.

**Before the first release:** the Orbit server must know the update public key. It reads it from `/opt/orbit/agent-packages/update-pubkey.txt`, which `Publish-OrbitAgentUpdate.ps1` puts there (the live server has it since 0.2.1). During a key rotation it also trusts `update-pubkey.previous.txt` next to it.

1. On the host PC, raise `agent\VERSION`, build the tray app (`.\infra\tools\New-OrbitSetupExe.ps1`), make sure `agent\installer\bin\orbit-zabbix.psk` is there, and commit.
2. Build and sign the release:
   ```powershell
   .\infra\tools\New-OrbitRelease.ps1 -Notes "0.2.5: tray app; Orbit Setup checks signed releases"
   ```
   - It asks for the signing key's passphrase, builds the update package and the installer zip in `%TEMP%`, signs `manifest.json` and `release.json` with the same key, checks the finished bundle like the server will, and writes `%USERPROFILE%\Orbit-releases\Orbit-Release-0.2.5.zip` (on C:).
   - It refuses to build without the tray app (`-AllowNoTray` for a test), without the Zabbix key (`-AllowNoPsk`; or give it with `-ZabbixPskPath`), or with a signing key that is not the one in `agent\installer\update-pubkey.txt` (`-UsePreviousKey` during a key rotation).
   - A version that was already published over SSH: `-PackageDir E:\Orbit-VM\agent-packages\0.2.4 -InstallerZip <the zip you built>` makes a release of exactly those files, so Orbit Setup accepts that installer too.
   - The bundle carries the Zabbix key (inside the installer zip). Keep it on the host PC only, and keep every release file: it can be uploaded again after a restore.
3. On the dashboard: **Admin → Agent updates → Releases → Upload release**, pick the file, **Upload**. Orbit asks "Confirm it's you" first, then shows a progress bar and checks:
   - `release.sig` with the trusted update key, then the update package (signature, package hash, every file) and the installer zip (name, size, SHA-256 from `release.json`, the agent version inside, the update key it gives new PCs);
   - the bundle itself: only the 6 expected file names, no `..` or absolute paths, size limits (300 MB in total);
   - versions never change: the same file again says "already uploaded"; another file with the same version is refused.
   A refused upload stores nothing and says why in plain English. Every upload, refusal and choice is in the audit log.
4. The version appears under **Published versions**: roll it out as in section 4 (test PCs first).
5. **Use for new installs** on a release row decides which installer "Install agent", new 1-hour links and Orbit Setup give out. Without a choice they get the newest. If the chosen zip disappears, they get the newest and the page shows a warning. Each row also has **Download** and **Copy 1-hour link** for that version.
6. Put the Orbit Setup of this version on the server and the public page (`05-first-test-pcs.md` → "Orbit Setup", steps 4–5): `New-OrbitSetupExe.ps1 -UploadOnly <Orbit-Setup-<v>.exe>`, `Publish-OrbitSetupSite.ps1`. Both accept only the file `New-OrbitSetupExe.ps1` built (its `<exe>.build.json` record: SHA-256, root CA, update keys) and refuse a changed file or one with another root CA or update keys. Older Setup programs keep working with newer releases, as long as the signing key is the same.

**What Orbit Setup checks:** it has the update public key(s) built in when it is compiled (`New-OrbitSetupExe.ps1` takes `agent\installer\update-pubkey.txt`, and `update-pubkey.previous.txt` if it exists). Before the person fills in anything, it checks the server's `release.json` + `release.sig` with that key and that they name exactly the package offered (version, file name, size, SHA-256); after the download it checks the file again. An unsigned or changed package is refused with "This installer package is not signed by IT. Ask IT to upload it as a release." (the technical reason goes to `C:\ProgramData\Orbit\setup.log`). Rebuild Orbit Setup after a signing key rotation.

**Where uploaded releases live:** the Docker volume `orbit-releases` (`/srv/orbit-releases` in the backend: `packages/<version>/` and `installers/`). Nothing there is ever deleted. The nightly backup keeps the update packages; the installer zips are left out (large, and they hold the Zabbix key), so keep the release files on the host PC.

## 4. Roll it out: test PCs → one branch → everyone
On **Admin → Agent updates**:
1. **Roll out** → *Test PCs (pick devices)* → pick 2–3 PCs → **Start rollout**.
2. Wait 15–20 minutes. The PCs should show **Up to date**. Check one PC's `C:\ProgramData\Orbit\update.log` and its data on the dashboard.
3. **Roll out** again → *Branches* or *Rooms* → pick one → optionally a share (10 %, 25 %, 50 %) → **Start rollout**. Use **Share** on the rollout row to widen it later; PCs already chosen stay in.
4. Finally **Roll out** → *All devices*.

The newest rollout that includes a device decides its version. PCs only move up with a normal rollout; they never go back.

## 4a. Automatic updates (pilot → 25 % → all, by itself)
Instead of rolling out by hand, a super admin can let each new version roll out by itself: **Admin → Agent updates → Automatic updates settings** → tick **Roll out new versions automatically** → **Save** (Orbit asks "Confirm it's you").

**Which version:** the one new installs get (**Releases → Use for new installs**; without a choice, the newest release), once its update package is on the server. So uploading a release and choosing it for new installs is all it takes: new PCs and old PCs end up on the same version. With no installer zip on the server at all, the newest published version is used. Linux: the newest published Linux version.

**Stages** (one automatic rollout per version, shown as rows with an **Automatic** badge under Rollouts):
1. **Pilot devices**: the ones picked in the settings; none picked = the devices in rooms named "Lab" or "Test"; none there = the first 5 online PCs that are not trading PCs. Only when not even those exist does it start at 25 %.
2. **25 % of devices**: a fixed quarter (the same PCs at every check).
3. **All devices**.

A stage moves on when its **soak time** (default 1 day) has passed since it started, at least **Successes needed** of its devices (default 2; all of them when there are fewer; at 25 % also at least half of the PCs that check in) run the new version, and **none failed**. The card shows the stage, how many updated, the time of the next step and, in plain words, what it waits for.

**It stops itself:** when **Pause after failures** devices (default 2) failed to install the version, or at once when a PC **refused** the package (a signature or file check failed). Its rollouts pause (PCs keep what they have), the card says why and an entry appears on the **Alerts** tab ("Automatic agent update paused itself"). Check the failed PCs (`C:\ProgramData\Orbit\install.log`), then **Resume automatic update**: the failures seen so far are accepted and the stage's soak time starts again. A single failure doesn't pause it but holds the stage until the PC succeeds on its own retry (or **Next stage now**).

**By hand:** **Pause automatic update** (no confirmation), **Resume automatic update** and **Next stage now** (skips the soak time; both ask "Confirm it's you"). Turning automatic updates off stops a running automatic rollout; turning it on again goes on from there. A newer version for new installs replaces the running one (its pilot stage starts).

**Manual rollouts win:** a rollout you make by hand after the automatic one started decides for its PCs at every stage (for example to keep one room on the old version: roll the old version out to that room). An automatic rollout counts from when it started, so a newer version's automatic rollout replaces older decisions like any newer rollout.

**Trading PCs** (a category "protected during market hours", or an address on a trading network) get any agent update, automatic or manual, only outside market hours (the segments the office trades; MCX's evening session, 23:55 in the US winter). The device table says "Trading PC: it updates after the market closes …" while it waits. The setting **Trading PCs update only outside market hours** switches this off. An update never restarts a PC; it restarts the Orbit services and the tray icon for a moment.

**On the PCs (agent 0.3.3+):** the update task runs 5 minutes after every start (a PC that was off for weeks updates then), every 15 minutes, and at once when the Orbit Live task hears "an update waits for this PC" in the answer to one of its pushes. The PC Helper (tray icon) and the session helper start at every sign-in; when one is no longer running in a signed-in session (ended in Task Manager, or crashed), Orbit Live starts it again there within about 3 minutes (`C:\ProgramData\Orbit\live.log`: "session guard: … started it again (2nd time today)").

## 4b. Orbit names in Task Manager and the watchdog (T12)
The agent release after T12 renames what people see, so traders stop ending "zabbix" and "meshagent" (details: `agent/README.md`, "Names in Task Manager and the watchdog"):
- **Zabbix agent → service `OrbitMonitor` ("Orbit Monitor")**, run from `OrbitMonitor.exe`, a byte-for-byte copy of the signed `zabbix_agent2.exe`. The upgrade switches over and deletes the old "Zabbix Agent 2" service only when OrbitMonitor keeps running; otherwise it goes back to "Zabbix Agent 2" (install.log "rolled back"), so a PC is never left unmonitored. Task Manager's Processes tab still says `zabbix_agent2.exe` (the signed program's own description; changing it needs Orbit's code-signing certificate, T11).
- **MeshCentral agent → shown as "Orbit Remote"** (service name `Mesh Agent` kept). For the Processes tab name, MeshCentral must serve agents with Orbit's file info: deploy the backend with the new `infra/meshcentral/config.json` (MeshCentral restarts once, signs its agents again, and connected agents update their program by themselves within minutes), then download a new agent for the installer zip (`agent/installer/bin/meshagent64-Orbit.exe`, MeshCentral → the Orbit group → Add Agent → Windows x64) before building the release.
- **Tray → "Orbit PC Helper"** (rebuild with `New-OrbitSetupExe.ps1` as usual).
- **Watchdog:** both services restart after 5 s / 10 s / 60 s when they end; Orbit Live starts a stopped one again within a minute (a disabled one is left alone and reported); the PC Helper comes back within about 3 minutes. The **Alerts** tab shows "Orbit service stopped or disabled on a PC" and, from the 3rd time a day, "PC Helper ended again and again".
- **Deploy the MeshCentral config change after market close.** The new `agentFileInfo` makes every connected MeshAgent download its new program (about 3-4 MB) and restart once, all at about the same time; remote sessions drop for a moment and branch links see a burst.
- PCs that come in through the outside entrance (port 8444) cannot fetch `/meshagents` there, so their agent keeps the old program and retries; they get the new name later, when they are on the office network or after a reinstall.
- The TLS pin is not affected (the certificate and `ignoreAgentHashCheck` are unchanged), so nobody has to re-enrol.
- Uninstall with the new installer removes `OrbitMonitor`; an older installer zip would leave it running, so uninstall with the current one.

## 5. Pause or roll back
- **Pause** on a rollout row stops new installs at once. PCs keep the version they already have. **Resume** continues.
- **Roll back** needs a signed rollback permission for the older version. Create it first on the host PC:
  ```powershell
  .\infra\tools\Publish-OrbitAgentUpdate.ps1 -RollbackTo 0.2.0 -ValidDays 3
  ```
  Then the version row shows **Roll back**. Pick the target (default: all devices) and start. The permission expires after `-ValidDays` (at most 31), so an old version can't be forced onto PCs later.

## Device states on the page
| State | Meaning | What to do |
|---|---|---|
| Up to date | Runs the version its rollout asks for | Nothing |
| Waiting | Gets it at the next check | Wait up to 20 minutes |
| Installing | Verified and installing now | Wait |
| Failed | The install did not finish; the old version stays | Click the badge for the error; see `C:\ProgramData\Orbit\install.log`. The PC retries after 15 min, 30 min, … up to 24 h |
| Rejected | A signature or file check failed; nothing was installed | Take it seriously: the package or the network was tampered with, or the PC has another public key |
| Identity mismatch | Another update identity was used for this PC | After you reinstalled the agent yourself, **Reset identity**. Otherwise find out who else calls with this PC's key |
| Paused | Its rollout is paused | Resume when ready |
| Waiting + "Trading PC: it updates after the market closes" | A trading PC during market hours | Nothing: it updates at its first check after the close |
| No update planned | No rollout includes it | Nothing |
| Not checking in | No updater has called yet | Install the current agent once (step 2), or the PC is off |

## What agents 0.2.4 and 0.2.5 bring
- **0.2.4 (Phase 2b):** new items `orbit.activity` (work hours and app usage per user, from the session helper), `orbit.events` (USB drives, blue screens, app crashes / hangs) and `orbit.neighbors` (the PC's ARP table for network discovery); inventory adds monitors, keyboards / mice, printers and cable or Wi-Fi; security adds BitLocker, local admins, screen lock and Windows Firewall. The tray task is registered but 0.2.4 shipped without the tray app (see section 3, step 1). Session helpers of older agents keep running until the user signs out once, so work hours start after that.
- **0.2.5:** the tray app (`Orbit.exe`, "Orbit" near the clock) and the Orbit Setup that checks signed releases; the first version meant to go out as a release (`New-OrbitRelease.ps1`).

## What agent 0.2.3 brings
- **Disk health (req 28):** `orbit.inventory` now reports each physical disk's health, predictive failure and, as SYSTEM, its reliability counters (temperature, wear, power-on hours, uncorrected errors). Orbit shows them on the device "Disks" card and on the Security page. Devices still on an older agent read "Needs agent 0.2.3".
- **Agent watchdog:** on every 15-minute check the updater reads `zabbix_stale` from Orbit's answer. When Orbit says this PC's Zabbix data is older than 20 minutes while the updater can clearly reach Orbit (the 34-hour silence of 27-28 Sep), the updater restarts the **Zabbix Agent 2** service, at most once an hour (logged in `C:\ProgramData\Orbit\update.log`). This runs even when there is no new version to install.
- Screenshots (req 17) need **no** agent change: an Orbit control job runs one SYSTEM script over MeshCentral.

Publish it once (the signing passphrase is the operator's step):
```powershell
.\infra\tools\Publish-OrbitAgentUpdate.ps1 -Notes "0.2.3: disk health, Zabbix watchdog"
```
Then create a rollout to the test PCs first, widen after checking.

## Check a PC by hand
As an administrator on the PC:
```powershell
powershell -ExecutionPolicy Bypass -File "C:\Program Files\Orbit\updater\updater.ps1" -VerifyOnly -NoJitter
Get-Content C:\ProgramData\Orbit\update.log -Tail 20
```
`-VerifyOnly` checks in, downloads and verifies, but does not install.

## Helper version check (agent 0.3.1)
The session helper (the hidden `OrbitSessionHelper.ps1` in every signed-in session, also RDP) keeps the PC's agent current without waiting for the 15-minute schedule:
- **Stale helper:** every 30 seconds it compares the version it started with against `C:\Program Files\Orbit\version.txt`. A different version means an update replaced it: it starts the installed helper and ends.
- **Newer version waiting:** every 15 minutes (plus up to 3 minutes of jitter; the first check 1–5 minutes after sign-in) it asks Orbit read-only `GET /api/agent/latest?device_key=…&version=…` (no identity, nothing secret, TLS pinned to the Orbit root CA like the updater). When Orbit offers another version (a newer one, or a signed rollback), it runs `schtasks /run /tn "\Orbit\Orbit Agent Update"`, so the SYSTEM updater starts now. The updater still checks in with its own identity and verifies every signature and hash; the helper decides nothing.
- **Limits:** all sessions of a PC share `C:\ProgramData\Orbit\helper-trigger.txt`: one question per 15 minutes and at most one start per 30 minutes per PC. Users may write that file but not delete it; it is only ever read as two times, so editing it can at most delay or hurry this shortcut (the task's own schedule stays).
- **What it needs:** the updater (0.3.1+) writes `C:\Program Files\Orbit\helper-update.json` (dashboard + device key; users can only read it) and creates `helper-trigger.txt` on every run. `Install-Orbit.ps1` (also `-Upgrade`) lets **Users read and run** that one task (`(A;;GRGX;;;BU)` added to the task's security; SYSTEM and Administrators keep full control; no change or delete). The task runs only the installed, signed updater with its fixed arguments.
- **Log:** one line per start in `%LOCALAPPDATA%\Orbit\session-helper.log` of that user.
- Test (no admin, fakes only): `powershell -ExecutionPolicy Bypass -File agent\tests\Test-HelperUpdate.ps1`.

## Linux updates
Linux devices have their own signed update channel and version line (`agent\linux\VERSION`, 0.1.x). The first Linux version with the updater must be installed once by hand (run its `install-orbit-linux.sh` with sudo); after that the device updates itself.
- **On the device:** `orbit-agent-update.timer` (root) starts `/opt/orbit/updater/orbit_updater.py` 5 minutes after boot and every 15 minutes (up to 5 minutes of random wait). It asks `update-check` with `platform=linux` and its update identity (`/var/lib/orbit/update-id`), trusts only `/opt/orbit/orbit-root-ca.crt`, checks `manifest.sig` with `/opt/orbit/update-pubkey.txt` (the same key as Windows; pure-Python RSA check, no extra packages), then the package hash and every file. An older version needs a signed rollback authorization.
- **Install:** it unpacks into `/var/lib/orbit/update/<version>/` (root only), keeps a copy of the running agent as `/var/lib/orbit/update/previous/`, and runs the package's own `install-orbit-linux.sh --upgrade` (keeps role, server, Zabbix key, MeshCentral agent).
- **First run:** the new version must say so in `version.txt`, its root collector must run, the zabbix user must read the same device key with the new collector, and `zabbix-agent2` must be running. Otherwise the previous agent is put back (its own installer) and the update is reported **Failed** with the reason; it is tried again after 15 min, 30 min, … up to 24 h.
- **Report:** started / updated / failed / rejected, like Windows. The Linux devices card on **Agent updates** shows the same states.
- **Build a Linux release:** `.\infra\tools\New-OrbitRelease.ps1 -Linux -Notes "0.1.1: …"` → `%USERPROFILE%\Orbit-releases\Orbit-Release-Linux-<v>.zip`: the signed update package `orbit-agent-linux-<v>.tar.gz` (agent\linux without tests, caches and `bin\`, plus `bin\update-pubkey.txt` and the root CA; never the Zabbix key or MeshCentral files) and the installer tarball for new devices (built with `New-OrbitLinuxInstaller.ps1`, which now also ships `bin\update-pubkey.txt`; `-InstallerTarball` reuses one). Upload it under **Releases** like a Windows release.
- **Roll out:** **Roll out** on the Linux version row. A Linux version only ever reaches Linux devices (also for *All devices*, branches and rooms); a Windows version never reaches them. Pick Linux devices by branch, room or *All devices* (the device picker lists Windows devices).
- **Check by hand:** `sudo /usr/bin/python3 -I /opt/orbit/updater/orbit_updater.py --verify-only`, `sudo tail -20 /var/log/orbit/update.log`, `journalctl -u orbit-agent-update`.
- The old way still works: running a newer `install-orbit-linux.sh` upgrades in place.
- Linux has no per-user session helper (idle time comes from `loginctl`), so there is nothing to restart in user sessions: the collectors run as a new process for every Zabbix item.
- Test (any OS, no root): `python -m unittest discover -s agent/linux/tests` (`test_updater.py`).

## Rotate the signing key (rarely)
1. `.\infra\tools\New-OrbitAgentSigningKey.ps1 -Rotate -WithPassphrase` keeps the old key as *previous* and writes the new public key to the repo. Commit it.
2. Raise `agent\VERSION` and run `Publish-OrbitAgentUpdate.ps1 -UsePreviousKey` (or `New-OrbitRelease.ps1 -UsePreviousKey`). This package is signed with the old key, which the PCs trust, and it carries the new public key.
3. Roll it out to all devices. When every PC is **Up to date**, delete the `orbit-agent-signing.previous.*` files.
4. Rebuild Orbit Setup (`New-OrbitSetupExe.ps1`), so it trusts the new key. While old releases must still install, copy the old public key to `agent\installer\update-pubkey.previous.txt` before you build: Setup then trusts both.

## Files and places
| What | Where |
|---|---|
| Signing key (private) | `E:\Orbit-VM\secrets\orbit-agent-signing.key.dpapi` (+ `.json` info) |
| Public key | `agent\installer\update-pubkey.txt` → PCs: `C:\Program Files\Orbit\update-pubkey.txt` |
| Built packages (local archive) | `E:\Orbit-VM\agent-packages\<version>\` |
| Release bundles (local archive) | `%USERPROFILE%\Orbit-releases\Orbit-Release-<version>.zip` (from `New-OrbitRelease.ps1`) |
| Packages in the VM | `/opt/orbit/agent-packages/<version>/` (read-only in the backend, in the nightly backup) |
| Uploaded releases in the VM | Docker volume `orbit-releases` → `/srv/orbit-releases/packages/<version>/`, `/srv/orbit-releases/installers/` |
| Installer zips copied with `-Upload` | `/opt/orbit/agent-installer/` (every version is kept; `-Keep N` keeps only the newest N) |
| Updater on a PC | `C:\Program Files\Orbit\updater\updater.ps1`, task `\Orbit\Orbit Agent Update` |
| Updater log and state | `C:\ProgramData\Orbit\update.log`, `update-state.json`, staging in `update\` |
| Session helper's update check | `C:\Program Files\Orbit\helper-update.json` (read-only for users), `C:\ProgramData\Orbit\helper-trigger.txt`, `%LOCALAPPDATA%\Orbit\session-helper.log` |
| Linux updater | `/opt/orbit/updater/orbit_updater.py`, `orbit-agent-update.timer`; log `/var/log/orbit/update.log`; state `/var/lib/orbit/update-state.json`; staging and the previous agent in `/var/lib/orbit/update/` |
| Linux packages | Uploaded: `/srv/orbit-releases/packages/linux/<version>/`; host-published: `/opt/orbit/agent-packages/linux/<version>/` (`agent_update_cli register … --platform linux`) |
| Test (no install, temp folder only) | `powershell -ExecutionPolicy Bypass -File agent\tests\Test-Updater.ps1` |
