# 07 · Agent updates (signed, staged)

Update the Orbit agent on every PC from the dashboard, without visiting the PCs. Each PC checks every 15 minutes, downloads the package, verifies its signature and every file, then runs the package's installer in upgrade mode.

**Why it is safe:** this channel runs code as SYSTEM on every PC, so a PC installs a package only when:
- it is signed with the Orbit signing key, which exists only on the host PC (DPAPI-protected, never in git or the VM);
- the package and every file match the signed list;
- the HTTPS certificate comes from the Orbit root CA pinned at install time;
- a lower version comes with a separately signed rollback permission that has not expired.

A stolen dashboard login can only move PCs between versions you have already signed. It can't add code: the dashboard has no upload button.

## Who does what
| Step | Where | Who |
|---|---|---|
| Create the signing key (once) | Host PC, PowerShell, no admin | Operator (Windows user `sujeet`) |
| Build, sign and publish a version | Host PC | Operator |
| Roll out, pause, roll back | Dashboard → Admin → **Agent updates** | Super admin |

## 1. Create the signing key (once)
```powershell
cd C:\Users\SUJEET\Downloads\Orbit
.\infra\tools\New-OrbitAgentSigningKey.ps1 -WithPassphrase
```
- The private key goes to `E:\Orbit-VM\secrets\orbit-agent-signing.key.dpapi`. Only this Windows user can open it, and with `-WithPassphrase` only with the passphrase too.
- The public key goes to `agent\installer\update-pubkey.txt`. **Commit it.** The installer copies it to `C:\Program Files\Orbit\update-pubkey.txt` on every PC.
- **Back it up.** Copy the `secrets` folder to an encrypted USB stick, and write the passphrase down somewhere safe. Without the key no PC accepts a new update, and every PC must be reinstalled by hand.

## 2. Put 0.2.0 on the PCs (once, by hand)
Agents older than 0.2.0 have no updater, so install 0.2.0 once, the usual way (`docs/setup/05-first-test-pcs.md`: double-click, push script or GPO). The agent folder must contain `installer\update-pubkey.txt` and `installer\bin\orbit-root-ca.crt`.
- On the PC, `C:\ProgramData\Orbit\installed.json` should show `"auto_update":true`.
- Task Scheduler → `\Orbit\Orbit Agent Update` should exist (SYSTEM, every 15 minutes).
- On the dashboard, the PC changes from **Not checking in** to **No update planned** within 20 minutes.

## 3. Publish a new version
1. Change the agent code, raise `agent\VERSION` (for example `0.2.0` → `0.2.1`), test, and commit.
2. Publish:
   ```powershell
   .\infra\tools\Publish-OrbitAgentUpdate.ps1 -Notes "Fixes the idle helper on Windows 11 24H2"
   ```
   It builds `E:\Orbit-VM\agent-packages\0.2.1\`, signs it, copies it to the VM and registers it. Add `-Name orbit-live` for the live VM.
   - `-IncludeZabbixMsi` also ships a newer Zabbix Agent 2 MSI (about 18 MB). Leave out the MeshCentral agent: MeshCentral updates it by itself.
   - A version can't be published twice with different content. If something is wrong, raise the version again.
3. The version appears under **Published versions**. Nothing changes on the PCs yet.

## 4. Roll it out: test PCs → one branch → everyone
On **Admin → Agent updates**:
1. **Roll out** → *Test PCs (pick devices)* → pick 2–3 PCs → **Start rollout**.
2. Wait 15–20 minutes. The PCs should show **Up to date**. Check one PC's `C:\ProgramData\Orbit\update.log` and its data on the dashboard.
3. **Roll out** again → *Branches* or *Rooms* → pick one → optionally a share (10 %, 25 %, 50 %) → **Start rollout**. Use **Share** on the rollout row to widen it later; PCs already chosen stay in.
4. Finally **Roll out** → *All devices*.

The newest rollout that includes a device decides its version. PCs only move up with a normal rollout; they never go back.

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
| No update planned | No rollout includes it | Nothing |
| Not checking in | No updater has called yet | Install 0.2.0 once (step 2), or the PC is off |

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

## Rotate the signing key (rarely)
1. `.\infra\tools\New-OrbitAgentSigningKey.ps1 -Rotate -WithPassphrase` keeps the old key as *previous* and writes the new public key to the repo. Commit it.
2. Raise `agent\VERSION` and run `Publish-OrbitAgentUpdate.ps1 -UsePreviousKey`. This package is signed with the old key, which the PCs trust, and it carries the new public key.
3. Roll it out to all devices. When every PC is **Up to date**, delete the `orbit-agent-signing.previous.*` files.

## Files and places
| What | Where |
|---|---|
| Signing key (private) | `E:\Orbit-VM\secrets\orbit-agent-signing.key.dpapi` (+ `.json` info) |
| Public key | `agent\installer\update-pubkey.txt` → PCs: `C:\Program Files\Orbit\update-pubkey.txt` |
| Built packages (local archive) | `E:\Orbit-VM\agent-packages\<version>\` |
| Packages in the VM | `/opt/orbit/agent-packages/<version>/` (read-only in the backend, in the nightly backup) |
| Updater on a PC | `C:\Program Files\Orbit\updater\updater.ps1`, task `\Orbit\Orbit Agent Update` |
| Updater log and state | `C:\ProgramData\Orbit\update.log`, `update-state.json`, staging in `update\` |
| Test (no install, temp folder only) | `powershell -ExecutionPolicy Bypass -File agent\tests\Test-Updater.ps1` |
