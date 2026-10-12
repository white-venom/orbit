# Orbit security review (2026-09-28)

This answers three questions:
1. How secure is the dashboard?
2. How secure is the network, and what does Orbit open on it?
3. How secure are the PCs? Does installing Orbit make a PC weaker?

The review looked at the code, and at this PC's real settings (firewall rules, open ports, folder permissions). It took two points of view:
- someone on the office LAN (a staff member at a PC with the agent, or any device on 192.168.5.x / 192.168.72.x)
- a staff user with limited rights in the dashboard

No office machine was scanned or attacked.

**Short answer:**
- The dashboard is mostly in good shape. A lockout problem is fixed. The fake-agent takeover of a device's record (D1) is fixed in the repo: a second agent with a copied identity is never linked and raises a critical event for an admin. The Zabbix PSK switch-over still closes it fully.
- Two problems made PCs weaker after installing Orbit. Both are fixed in the code, and they reach the PCs with the next agent update:
  - any local user could read files as SYSTEM
  - every PC trusted Orbit's certificate authority for all websites
- Network: the MeshCentral man-in-the-middle is fixed in the repo (N1: agents check the server's certificate again; it reaches the live system with the next deploy). Unencrypted Zabbix traffic is still open and has a plan below.

"Fixed now" means fixed in the repo and tested. The live system gets the fixes through the steps in [Live steps](#live-steps-in-order).

---

## 1. The dashboard

### Already protected
- **Passwords:** stored as Argon2 hashes.
- **Login cookie:**
  - HttpOnly, Secure and SameSite=Strict, valid 12 hours.
  - Logging out or changing the password ends every session of that user.
- **2-step verification:** optional for super admins. A code can't be used twice.
- **New accounts and resets:** the user must change the temporary password first.
- **Requests from other web pages are blocked:** the server checks the Origin header and takes JSON bodies only.
- **Strict security headers:** CSP, no framing, no-store.
- **In production:** the API docs are off, a weak secret key is refused, and server errors show no details.
- **Rights and branch/room scope** are checked on the server for devices, sessions, lines and firewalls, on lists and on single items, not only hidden in the menu. The few gaps are in D6 below.
  - A request can't set its own role, rights or scope.
  - A staff user can't widen their scope by moving rooms or devices.
- **Audit log:** every change is recorded, and secrets are blanked out.
- **CSV export:** cells that start with `= + - @` are neutralised, so Excel can't run them as formulas.
- **Firewall passwords and tokens:** stored encrypted, and never sent back to the browser.
- **Agent endpoints:**
  - The update check is rate-limited.
  - The installer download link is signed, valid 1 hour and bound to one version.

### Fixed now
| Was | Risk | Fix |
|---|---|---|
| **Anyone on the LAN could lock the super admins out.** Behind VirtualBox NAT every browser has the same IP, so "5 wrong passwords per user + IP" became "5 wrong passwords per user". Sending 5 wrong passwords every 5 minutes kept `admin` locked out. | High | A browser that has signed in before gets a signed "known browser" cookie (180 days; not a login). Its wrong passwords are counted separately, so other people's guesses don't block it. Unknown browsers still share one counter. Files: `backend/app/security.py`, `backend/app/routers/auth.py` (tests: `test_login_lockout.py`). |
| Many random usernames could grow the lockout table without end | Low | Old entries are dropped above 10,000 (same files). |
| A branch manager could pick **any** PC (another branch's too) as a trading line's checker. Orbit then changed that PC's monitoring in Zabbix. | Medium | Only PCs the user manages (`backend/app/routers/lines.py`, test `test_review_0928.py`). |
| "Open RDP" put the address from the agent into the `.rdp` file as is. An address with a line break could add settings, for example sharing all drives. | Medium | Only the first line is used (`frontend/src/pages/device-detail.tsx`). |
| A failed network scan showed the raw error text (could include SQL or file paths) | Low | The page shows the error type. Details stay in the server log (`backend/app/discovery.py`). |

### Left to do
| # | Problem | Priority | Fix |
|---|---|---|---|
| D1 | **A fake agent could take over a device's record.** Orbit matches agents by `device_key` (BIOS serial / UUID / MAC), and staff can see the serial. A LAN device that registered in Zabbix with the same key was linked to the existing device, even an approved RDP server. Its IPs replaced the real ones, so "Open RDP" led to the attacker's PC, and in phase 2 its MeshCentral link would have been replaced too. | High → **fixed in the repo**; left: PSK | **Fixed in the repo** (`sync_hosts` in `backend/app/providers/zabbix.py`, `backend/app/device_identity.py`; tests `test_identity_conflict.py`): an approved or retired device never moves to another Zabbix host by itself; nothing is copied from the second host; its facts are kept and ONE critical `duplicate_device` event is raised per device and host. A pending device follows a new host only after its old host was silent for 30 minutes (a reinstall). `mesh_node_id` is set only while empty; a changed one waits for an admin (`mesh_link_changed` warning). A new primary IP of a server / RDP server / shared PC raises an `ip_changed` info event. An admin decides on the device page (keep / use the new agent / accept the new link; needs "manage devices" and "confirm it's you"). **Known limit:** an agent that uses the same Zabbix host *name* sends into the same Zabbix host, so Orbit sees one host; the Zabbix PSK `psk-only` mode (see 2, "Zabbix encryption") and the pinned `mesh_node_id` limit that. **Still to do:** the PSK switch-over. |
| D2 | One super admin could deactivate, demote or reset the password of the other without typing their own password | Medium → **fixed in the repo** | **Fixed in the repo** (`backend/app/routers/users.py`, `routers/auth.py`, `deps.py`; tests `test_step_up.py`, `e2e/step-up.spec.ts`): any change to another super admin's account (and creating or promoting one) asks "confirm it's you" (own password, or a single-use 2FA code for a super admin with 2FA on; wrong tries count towards the sign-in lockout) and raises a warning event `admin_account_changed` that the other super admin sees on the Overview. Resets keep their own password check and raise the same event. The same 5-minute step-up now also guards agent updates and every Phase 2 control action. **Still to do (live):** turn on 2-step verification for both super admins (`BEFORE-ROLLOUT.md` row 3). |
| D3 | The agent update identity is "trusted on first use". Someone who knows a PC's `device_key` could claim it before the real PC checks in, and then report fake versions. | Medium | Accept an identity only for a device whose Zabbix inventory reports the same key from the same IP, and keep "reset identity" admin-only (already the case). |
| D4 | "Add switch" links an existing Zabbix host with the same name, and accepts any vendor template | Medium | Link only hosts in the `Orbit/Switches` group that nothing else uses, and use a list of allowed templates. |
| D5 | The audit log shows the same IP (the VM's NAT gateway) for everyone | Medium | The user name is still recorded. Options: A) accept it for now (recommended). B) a small proxy on the host that passes the real IP (one more admin step and component). C) give the VM a bridged network when it moves to the Xeon (real IPs for free; recommended then). |
| D6 | Low items: Overview/tree counts are shown without the matching view right. The audit log and scan status aren't limited to the user's branches. "Test connection" on a firewall can probe any private IP. Zabbix error text reaches the browser. Some text fields have no length limit. The backend accepts a forwarded IP header from any container in the VM. | Low | Check each block's right; super admin only for the audit log (or filter it); block the VM/Docker ranges in the firewall test; generic error text; max lengths; trust the forwarded header from Caddy only. |
| D7 | Staff of branch A see **all** sessions on a head-office RDP server that serves branch A, including branch B's users | Decide | This was a design choice (`scope.py`). If branches must not see each other, show only their own clients plus "other branches: N". |

---

## 2. The network: what Orbit opens

**Open on this PC (checked live).** VirtualBox forwards these to the Orbit VM:

| Port | Used for | Who can reach it |
|---|---|---|
| TCP 8443 | Dashboard, and by host name the MeshCentral agents/web UI (`mesh.orbit`) and the Zabbix web UI (`zabbix.orbit`) | Private ranges only (10/8, 172.16/12, 192.168/16) |
| TCP 10051 | Zabbix agents | Private ranges only |
| UDP 514 / 162 | Syslog and SNMP traps from firewalls and switches | Private ranges only |
| TCP 9443, 20051, UDP 5514, 5162 | The test VM (same, other ports) | Private ranges only |
| TCP 2222 | SSH into the VM | This PC only (127.0.0.1) |

Not published: PostgreSQL, the backend, MeshCentral's own port and n8n. Port 443 (IIS, RD Web) is not touched. PCs open **no** inbound port: the agents only connect out.

### Already protected
- All web traffic uses HTTPS (Caddy, Orbit's own certificate authority).
- The Windows Firewall rules accept private addresses only, on all three profiles.
- The Zabbix default `Admin` password was replaced by a random one at setup. MeshCentral doesn't allow new accounts.
- Agent updates are signed and pinned (see 3), so a network attacker can't push code through them.

### Fixed now
| Was | Risk | Fix |
|---|---|---|
| **n8n (phase 5) would be published before it had an owner.** The first person to open `https://n8n.orbit:8443` becomes its owner, and an n8n owner can run code inside the Orbit VM. | High (phase 5) | The n8n site is commented out in `infra/caddy/Caddyfile`. In phase 5: start n8n, create its owner over an SSH tunnel first, then put the block back. Orbit and Zabbix reach n8n inside the VM anyway. |
| Syslog and trap ports accepted packets from every private address. Behind the NAT the VM can't see who sent them, so any PC could fake firewall log lines or flood them. | Low | `Setup-OrbitHost.ps1 -FirewallSources <firewall/switch IPs>`, or the one-line change in the live steps |
| Zabbix agent traffic can't be encrypted without code | High | The agent and Zabbix side are ready for a pre-shared key (PSK), with a no-downtime switch-over. See the next section. |

### Zabbix encryption (PSK): how to switch over safely
Why: today the agents' reports cross the LAN in clear text. Also, any device that sends `orbit;...` can register as a new PC (it lands in Pending) or send data in an existing PC's name (see D1).
1. Make one key: `python -c "import secrets,sys; open(sys.argv[1],'w').write(secrets.token_hex(32))" agent\installer\bin\orbit-zabbix.psk`. It stays out of git (`*.psk`) and out of update packages.
2. `.\infra\host\Set-OrbitZabbixPsk.ps1 -Mode both`: Zabbix accepts **both** plain and encrypted agents. Nothing breaks.
3. Rebuild the installer zip (it now contains the key) and reinstall the agents: test PCs first, then everyone. The installer keeps MeshCentral and everything else; later updates keep the key.
4. When every PC shows **PSK** in the Zabbix host list (column *Agent encryption*): `.\infra\host\Set-OrbitZabbixPsk.ps1 -Mode psk-only`.
5. Undo at any time: `-Mode both` (or `-Mode off`).

Note: one key for the whole office. A local admin on any PC can read it, and the installer zip contains it, so share the 1-hour download link only with the person installing.

### Left to do
| # | Problem | Priority | Fix |
|---|---|---|---|
| N1 | **MeshCentral agents didn't check the server's certificate** (`ignoreAgentHashCheck: true`). It was set because Caddy's certificate changes every few hours. But it meant a skilled attacker on the same LAN segment (ARP spoofing) could sit between the PCs and MeshCentral and send the agents commands, which run as SYSTEM: MeshCentral signed whatever certificate hash the agent reported. MeshCentral's author calls this setting unsafe for exactly this reason ([MeshCentral issue #1662](https://github.com/Ylianst/MeshCentral/issues/1662)). **Fixed in the repo (option A); it reaches the live system with the next deploy (Live steps 6).** | High | **Done (option A):**<br>- `mesh.orbit` has a fixed certificate: RSA, 2 years, signed by the Orbit root CA. `bootstrap.sh` makes it and renews it 60 days before expiry (`infra/vm/orbit-mesh-cert.sh`, `/opt/orbit/mesh-cert`). Caddy serves it for `mesh.orbit` only; the other sites keep `tls internal`.<br>- MeshCentral reads the same certificate from Caddy inside the VM (`certUrl`) and `ignoreAgentHashCheck` is false. An agent that sees any other certificate gets no answer, so there is nothing to relay.<br>- Agents need no reinstall: they trust MeshCentral's own server key from their `.msh` (checked in the MeshAgent source); the TLS certificate hash is only part of that signed handshake.<br>- Check: `infra\host\Test-OrbitMeshTls.ps1` (read-only, ends with OK or PROBLEM).<br>- **Rollback (one step, in the VM):** `sudo orbit-mesh-hashcheck off`. It is kept across deploys; `on` turns the check back on.<br>- After a VM restart MeshCentral can start before Caddy. Agents that connect first are held for a moment, until MeshCentral reads the certificate again, and then reconnect. That is normal.<br>Option B (not chosen): a separate agent port where MeshCentral does its own TLS (one more port forward and firewall rule, and the agents must move). |
| N2 | Zabbix agent traffic is unencrypted until the PSK steps above are done | High | The PSK steps above |
| N3 | The **Zabbix and MeshCentral login pages** can be reached from every LAN device. A MeshCentral admin login controls every PC. | Medium | **MeshCentral: 2-step verification is now forced in the config** (`passwordRequirements.force2factor`, live with the next deploy). Nobody is locked out: after the password, an account without 2-step verification can only open *My Account* until it adds an authenticator app.<br>- Set it up on every MeshCentral account (Live steps 6) and keep the backup codes offline.<br>- The rule works in the web UI. An account without 2-step verification can still use the API with its password alone, so every account must really set it up.<br>- Login tokens (for the Orbit backend's service account in Phase 2) skip 2-step verification by design. Give that account only the rights it needs.<br>- Never set `skip2factor`: behind the VirtualBox NAT every browser has the same IP.<br>Zabbix: keep `Admin` for setup only. Optional: an extra password (basic auth) in Caddy on `zabbix.orbit` (the setup scripts would need it too). |
| N4 | **The operator account `sujeet` holds every key** on a shared RDP server: the update signing key, the Zabbix/MeshCentral/dashboard admin passwords (DPAPI) and the VM SSH key. Anyone who takes over that Windows account controls all PCs. | Medium | Strong password; don't use this account for web browsing or email; signing key with a strong passphrase and an offline copy (`BEFORE-ROLLOUT.md` rows 1–2). The VM service account `orbitsvc` doesn't need access to `E:\Orbit-VM\secrets` (remove it there, admin step). |
| N5 | The Orbit root CA key is in the VM and in its nightly backups | Low | Keep backup copies on a machine only admins can open. Fewer PCs trust the CA now (see 3), which also limits the damage if the key leaks. |

---

## 3. The PCs: does installing Orbit open anything?

What Orbit puts on a PC:
- Zabbix Agent 2 (runs as SYSTEM, connects out)
- the MeshCentral agent (SYSTEM, full remote control, connects out)
- a session helper in each user's session
- three scheduled tasks (Windows Update scan, auto-update, the helper)
- a hosts-file line

### Already protected
- **No inbound port:** the Zabbix MSI runs without its firewall rule, and MeshCentral connects out.
- **Auto-update:**
  - Only packages signed with the operator's RSA-3072 key are installed.
  - Every file's hash is checked, and paths inside the zip are checked.
  - HTTPS is pinned to the Orbit root CA.
  - Going back to an older version needs a signed, expiring authorization.
  - Updates are unpacked in a folder that only admins can write.
  - Tested: `agent/tests/Test-Updater.ps1`, 38/38.
- **Folder permissions (checked on this PC):**
  - `C:\Program Files\Orbit` and `C:\Program Files\Zabbix Agent 2`: users can only read.
  - `C:\ProgramData\Orbit`: SYSTEM and Administrators only.
  - `idle\`: each user can write only their own file.
- **Session helper data:**
  - It is read as data only (never run).
  - A file counts only if its owner is the user named inside it, so one user can't fake another.
  - Compiled helper code is only loaded from the admin-only folder.
- **Zabbix MSI:** its Zabbix SIA signature is checked before install. Remote commands (`system.run`) are off.

### Fixed now (reaches PCs with the next agent version)
| Was | Risk | Fix |
|---|---|---|
| **Any local user could read any file as SYSTEM.** The Zabbix agent listened on `127.0.0.1:10050` (seen live on this PC) and answered every built-in key. On a shared PC or RDP server, any logged-in user could ask it for other users' files, registry values or WMI data, for example with `zabbix_get`. | High | The agent now listens on **no port** (`Server=` empty; active checks only), and has an **allow-list** of the keys Orbit's templates use (`orbit.*`, CPU, memory, network, uptime). Files, registry, WMI, web and commands are denied, even to someone who controls the Zabbix server. Checked with the real agent on this PC: the config is valid, allowed keys work, file and registry keys are refused. Files: `agent/zabbix/zabbix_agent2.conf.template`, test `agent/tests/Test-AgentHardening.ps1` (it also fails if a template key is ever missing from the list). |
| **Every PC trusted Orbit's root CA for all websites.** Anyone who got its private key (VM disk, backups) could fake any site (bank, broker portal, email) on every office PC without a warning. The agent doesn't need it: the updater pins its own copy, and MeshCentral checks its server key. | High | The installer adds the CA **only with `-TrustRootCa`**. Use it on the PCs of people who open the dashboard. `-UntrustRootCa` removes it. New installs add nothing; PCs that have it keep it until removed (see live steps). |
| SYSTEM tasks and collectors started `powershell.exe` by name. A folder on PATH that users can write to could hold a fake one. | Medium | Full path everywhere: `orbit.conf`, the scheduled tasks, the push installer's `run.cmd`, `Install-Orbit.cmd` and the device-key step |
| A normal user could create `C:\ProgramData\Orbit` **before** Orbit was installed, with a link that makes a SYSTEM collector load their code | Medium | After locking the folder, the installer removes every link and every file or folder not owned by SYSTEM or an admin. Link targets are never touched. Tested with junctions. |
| The push installer copied the package into `C:\Windows\Temp\OrbitSetup`, where any user can add files, before a SYSTEM task ran it | Medium | The folder is created fresh and locked to SYSTEM + Administrators **before** anything is copied |
| Zabbix traffic can't be encrypted | High | PSK support in the installer (`bin\orbit-zabbix.psk`; key file readable by SYSTEM and admins only). See section 2. |

### Left to do
| # | Problem | Priority | Fix |
|---|---|---|---|
| P1 | MeshCentral man-in-the-middle (N1) | High | Fixed in the repo, live with the next deploy. See N1 |
| P2 | MeshCentral gives full remote control of every PC as SYSTEM. That is its job, so its admin login is the key to the office. | Medium | Few MeshCentral accounts, strong passwords, 2-step verification forced in the config and set up on every account (N3) |
| P3 | If staff are local admins on their PCs, they can read the Zabbix key, stop the agents or uninstall them | Medium | Remove local admin rights from staff (already an open question for phase 3) |
| P4 | `MeshInstallUrl` (download the MeshCentral agent during install) needs the CA to be trusted on that PC | Low | Use the bundled `bin\meshagent64-Orbit.exe` (the default in the installer zip) |

---

## 4. Phase 2: Orbit can now control PCs (added 2026-09-30)
What changed: the dashboard can open remote sessions, take screenshots, restart / shut down / wake PCs, run scripts and install software, all through MeshCentral.

### How it is protected
- **Rights per action** (remote view, remote control, screenshot, power, scripts, software install), limited to the branches and rooms a user **manages** (a server seen only because it serves the user's branch can't be controlled).
- **"Confirm it's you"** (own password, or a 2FA code for super admins) within the last 5 minutes before every control action; wrong passwords count towards the login lock.
- **Audit:** one entry per device and action, with the result; refusals too. Remote-session links are never stored or logged.
- **Staff get no MeshCentral account.** Remote sessions are guest links to one device, valid 60 minutes, that can be ended early. View-only is enforced by MeshCentral's server (`desktopMultiplex`).
- **A device is controlled only through the MeshCentral id its own Orbit agent reported** (D1): a fake MeshCentral agent with the same name can't receive commands meant for the real PC.
- **The script and software library is super-admin only.** A job keeps a snapshot (SHA-256) of the script it runs; an edited script is never re-run by a retry.
- **Downloads and uploads by PCs** (installers, screenshots) use one-time tokens per device and job, over HTTPS pinned to the Orbit root CA; an installer's SHA-256 is checked on the PC before it runs.
- **Power guard rules:** hosts with users logged in, trading PCs in market hours and "never switch off" devices are refused unless a super admin forces it (audited as forced).

### What is left
| # | Problem | Priority | Fix |
|---|---|---|---|
| C1 | The MeshCentral login token key (in the VM's root-only `.env`) lets Orbit sign in to MeshCentral as its admin. Whoever gets it, or controls the backend container, controls every PC. | High (by design) | Keep the VM and its backups admin-only (N4, N5). Later: a dedicated MeshCentral account for Orbit with rights on the "Orbit" group only (`BEFORE-ROLLOUT.md` row 14). |
| C2 | A super admin's session plus password can run any script as SYSTEM on every PC. | Medium (by design) | 2-step verification for both super admins (row 3); the audit log shows every run with the script's SHA-256. |
| C3 | The screenshot and install scripts have only run against a simulated MeshCentral. | Medium | The live check on the test PCs (`BEFORE-ROLLOUT.md` row 13). |

---

## Live steps (in order)
None of these reboots this PC or touches its network adapters. RDP users see nothing.

1. **Deploy the dashboard** (`infra\host\Update-OrbitVM.ps1`). This brings the lockout fix, the line-checker scope, the `.rdp` fix and the n8n change in the Caddyfile. The dashboard is away for about a minute. Sessions stay valid.
2. **Publish the next agent version** (bump `agent/VERSION`, then `Publish-OrbitAgentUpdate.ps1`). Roll it out to the test PCs, then to everyone. It brings the no-port agent and the key allow-list. The Zabbix agent restarts for a few seconds on each PC.
   - **This PC first.** It is a shared RDP server, and today its agent answers on `127.0.0.1:10050`. Any user logged in here could read files as SYSTEM through it, for example the operator's VM SSH key. Roll the update to this PC first, or have an admin run `agent\installer\Install-Orbit.cmd` from the repo once. Only the Zabbix agent service restarts; RDP users notice nothing.
   - Check on a PC: `Get-NetTCPConnection -LocalPort 10050` shows nothing, and Zabbix *Latest data* still updates.
   - Rebuild the installer zip too (`New-OrbitInstallerZip.ps1 -Upload`).
3. **Root CA off the PCs that don't need it:**
   - On non-admin PCs, run this as SYSTEM through MeshCentral (*Run commands*, PowerShell). It removes only what the Orbit installer added:
     `$f='C:\ProgramData\Orbit\root-ca-added.txt'; if (Test-Path $f) { $s=New-Object Security.Cryptography.X509Certificates.X509Store('Root','LocalMachine'); $s.Open('ReadWrite'); foreach ($t in Get-Content $f) { $s.Certificates.Find('FindByThumbprint',$t.Trim(),$false) | ForEach-Object { $s.Remove($_) } }; $s.Close(); Remove-Item $f }`
   - Admin PCs keep it. New admin PCs: install with `-TrustRootCa`.
4. **Zabbix PSK:** the 5 steps in section 2 (`Set-OrbitZabbixPsk.ps1 -Mode both -DryRun` first).
5. **Syslog / trap sources**, once the firewall IPs are known. Run in admin PowerShell on this PC:
   `Set-NetFirewallRule -DisplayName 'Orbit - Syslog from firewalls (UDP 514)','Orbit - SNMP traps (UDP 162)' -RemoteAddress 192.168.5.1,<other firewall and switch IPs>`
   It changes only those two inbound UDP rules.
6. **MeshCentral certificate check and 2-step verification (N1, N3).** Comes with the deploy in step 1. MeshCentral restarts once; the agents reconnect by themselves within a minute or two.
   - Then run `infra\host\Test-OrbitMeshTls.ps1` (read-only). After a few minutes it must end with `RESULT: OK` and list both test agents (this PC and the trader PC) as connected.
   - If agents stay away: in the VM `sudo orbit-mesh-hashcheck off` puts the old behaviour back at once. Then look at the check's output.
   - Set up 2-step verification on every MeshCentral account:
     1. Open `https://mesh.orbit:8443` and log in.
     2. Tab *My Account* → section *Account Security* → *Manage authenticator app*.
     3. Scan the QR code with an authenticator app on the phone (Google or Microsoft Authenticator), type the 6-digit code, OK.
     4. *Manage backup codes* → generate them and keep them offline (each one works once if the phone is lost).
     5. Log out and in once: it must ask for the code.
   - Phone and backup codes lost: `docs/setup/03-inside-vm.md` → "MeshCentral 2-step verification".

---

## 5. Phase 2b and agent releases (review of 2026-10-01)
Scope: everything changed since commit `c375f49` (Orbit Setup and the tray app, install codes, consent, `/agent/details`, agent releases, reports and Excel, messages, Windows updates, power rule changes, discovery from the agents' neighbour tables, the host tools and the public Vercel page).

How: code reading, plus small local experiments against the backend in demo mode (FastAPI TestClient, nothing live) and one run of the real `activity.ps1` collector against a test folder. "Confirmed" = shown by an experiment or plain in the code. "Plausible" = the mechanism is in the code, but it was not run end to end.

**Short answer:**
- The release upload and Orbit Setup's own checks (TLS pinning, signed release, safe unpacking) are solid.
- The weak spot is identity. Orbit trusts a `device_key` as if it were a secret, but staff see it, it is printed on the PC's sticker, and some keys can be guessed (`RDP-<PC name>`, `SCAN-<MAC>`). Two new endpoints write to a device on that basis alone: `/api/agent/details` (no login at all) and `/api/setup/enroll` (any valid install code).
- Two privacy gaps in the new reports: work hours can be faked in another user's name, and branch staff see other branches' users on the shared RDP servers.

### Summary
| # | Problem | Priority | Status |
|---|---|---|---|
| B1 | `/agent/details`: any LAN device can claim the identity of a device that has none yet, then rename it and move it to any branch and room. This also locks the real PC's updates out. | High | **fixed 2026-10-01** (with B2): `/agent/details` never claims an identity (agent devices with an identity only; else 403 `agent_identity_unknown`); a room change from an approved PC is a request IT approves (`room_change_requested`) |
| B2 | `/setup/enroll` accepts any `device_key`. With any valid code you can take over another branch's pending PC, or fake the consent record on an approved PC. | Medium-High | **fixed 2026-10-01**: Orbit Setup sends the PC's update identity (`update-id.txt`) with enroll; it must match the device's identity (the first enroll claims it when the device has none); a mismatch is refused (403, audited, `setup_identity_mismatch` event) and an enrollment is never replaced by another identity. Left until D3: before the updater's first check-in the first claim wins (needs a valid code, the device_key and timing). Enrollments made before the fix still apply but give branch staff no scope |
| B3 | Orbit Setup runs elevated from the Downloads folder and loads `wtsapi32.dll` / `netapi32.dll` / `secur32.dll` from its own folder first, so a planted DLL runs as admin. | Medium | **fixed 2026-10-01**: System32-only DLL search (`DefaultDllImportSearchPaths` + `SetDefaultDllDirectories` first in Main); `orbit-setup.ini` is read only from a pendrive or CD |
| B4 | Work hours / app usage: the user name in a session file is never checked against its SID. Any user can add hours or apps under another user's name. | Medium | **fixed 2026-10-01** (agent 0.2.6): the user comes only from the SID in the file name, which must match `user_sid` and the file owner; the name is translated from the SID. Same weakness found and fixed in `sessions.ps1` (a helper file now counts only for its own user's session). Still open: a note on the report pages that numbers come from the user's own session |
| B5 | Work hours, app usage and compliance reports use the "see" scope. Branch staff see other branches' users on the head-office RDP servers. | Medium | **fixed 2026-10-01**: work hours, app usage and the compliance report use the manage scope (a server that only serves the branch is left out) |
| B6 | An install code is now the key to the Zabbix PSK and the MeshCentral agent. Codes go to end users, last up to 30 days and cover up to 500 PCs. A used-up code keeps working with a known `device_key`. | Medium | **fixed 2026-10-01** (in part): staff codes at most 7 days / 50 PCs; a used-up code no longer serves info or the package; downloads counted in the database (survives a deploy). Left: move to PSK-only, per-PC PSK later; codes made before the fix keep their limits |
| B7 | A user-created `C:\ProgramData\Orbit` is locked in place, not replaced. A handle the user opened earlier keeps its rights and allows a swap of the setup folder while it runs as admin. | Medium | **fixed 2026-10-01**: a user-owned `C:\ProgramData\Orbit` is renamed aside and a new one created with its ACL in the create call (installer and Setup); Setup unpacks under the admin-only `C:\Program Files\Orbit\setup-temp` |
| B8 | 30 wrong install codes in 10 minutes from one LAN device block every valid code in the whole office. | Low-Medium | **fixed 2026-10-01**: only wrong codes get 429 while their budget is used up; valid codes keep working; the overall cap stays; a `setup_code_guessing` warning event (at most hourly) |
| B9 | Discovery poisoning: one agent (or anyone sending as one while PSK is "both") can add about 1,000 fake devices every 30 minutes. Retired rows are never deleted. | Low-Medium | **fixed 2026-10-01**: a new MAC needs two sightings (two PCs, or a later table from the same PC; first sightings kept 2 days); at most 32 new devices per PC and 128 per run; untouched auto-retired rows deleted after 30 days; neighbour tables refresh "last seen" only of scan-found devices |
| B10 | "Trading PC" and "never switch off" can be cleared by anyone with `power.control`, without step-up. After that the market-hours rule no longer protects the PC. | Low | **fixed 2026-10-01**: clearing either flag needs "Confirm it's you" and leaves a warning event (`power_rule_cleared`) |
| B11 | Public page: the publish and upload scripts accept any `Orbit-Setup-<v>.exe` in Downloads that carries the right version strings, and the page teaches "Run anyway". | Low | **fixed 2026-10-01**: `New-OrbitSetupExe.ps1` writes `<exe>.build.json` (SHA-256, root CA, update keys); `-UploadOnly` and `Publish-OrbitSetupSite.ps1` refuse a file that changed since its build or carries another root CA or other update keys. 2-step verification for the Vercel and GitHub accounts: the user's step |
| B12 | Orbit Setup accepts any signed release, including an older one. A stolen super-admin session can make new installs get an old version. | Low | **fixed 2026-10-01**: Orbit Setup refuses a release older than its own version |
| B13 | Pop-up messages show "Message from SYSTEM" with no sender, which makes phishing easy. `power.schedule` alone can switch PCs off at once ("Run now"). | Low | **fixed 2026-10-01**: every pop-up starts with "Orbit message from <name>:" (the preview shows it too); the `power.schedule` right says that "Run now" acts at once. `details.json` stays readable for the tray (no secrets in it): accepted |

### Details

**B1. `/api/agent/details` trusts the first identity it sees (High, confirmed)**
- Where:
  - `backend/app/routers/setup.py:427-475` (`_pc_device`, GET/POST `/agent/details`)
  - `backend/app/routers/agent_updates.py:69-89` (`_status_row`: no row, or an empty `secret_hash`, means the caller's secret is stored)
  - `backend/app/setup.py:547-595` (`pc_update`: an approved device moves at once, to any room of any branch, `all_rooms`)
- Which devices can be claimed: any device in state pending or approved, of any kind. The real updater never claims some of them, so they stay open forever:
  - RDP-only clients (`RDP-<CLIENTNAME>`: the PC name is enough)
  - switches and printers added by hand (key = serial)
  - scan finds (`SCAN-<MAC>`)
  - agents without an updater
  - a new PC in the 2–15 minutes before its first update check
  - any PC after a super admin uses "reset identity"
- Experiment (demo data, no login), one POST with a random secret each:
  - moved a branch PC known only from RDP (`RDP-BR2-R2-PC14`) to Head Office
  - moved a manual switch (`PF81AGS`) to Branch 3
  - renamed six approved PCs
  - a second caller then got 403 `agent_identity_mismatch`, and so would the real updater
- Impact:
  - The dashboard's placement (branch → room) can be changed from the LAN without a login. Scope rules and the Phase 3 per-group rules depend on it.
  - A pending PC's requested room also decides who sees and approves it (`asked_ids`, B2).
  - The GET answer shows the device's notes and the full branch/room list.
  - Each move raises only an `info` event.
- Fix:
  1. `/agent/details` never creates or claims an identity. It needs an existing `AgentUpdateStatus` row whose secret the updater set. Otherwise 403 "the updater has not checked in yet".
  2. Only devices with `discovered_by = "agent"` of an agent type.
  3. Close the first-use window: Orbit Setup sends the PC's update identity with `/setup/enroll`, and the server claims it there (the install code authenticates it). Install-Orbit runs the first update check at the end of the install.
  4. A room change from the PC never moves an approved device by itself. It becomes a request (warning event) that someone who manages the target room approves.
  5. Longer term (D3): bind the identity to the Zabbix channel. The agent reports the SHA-256 of its update secret in `orbit.inventory`, and the server accepts only that one (strong once Zabbix runs `psk-only`).

**B2. `/setup/enroll` accepts any `device_key` (Medium-High, confirmed)**
- Where:
  - `backend/app/routers/setup.py:310-387`
  - `backend/app/setup.py:468-516` (`enroll`), `:364-388` (`_apply`, `apply_enrollment`), `:228-242` (`check_code`)
  - `backend/app/scope.py:54-69, 92-98` (`asked_ids`)
  - `backend/app/remote.py:48-57` (consent turns "prompt" into "notify")
- What the code allows, for anyone holding a valid code who knows (or guesses) a device's key:
  - **Pending device:** everything Setup recorded for it is replaced, including the requested room, even when another code enrolled it. With `asked_ids` the PC then shows up for the staff of the new room's branch, who can approve it into their branch. The Pending page also pre-selects that room for a super admin.
  - **Approved device:** empty detail fields are filled in, and the consent record (who agreed, when) is replaced. For a device type set to "prompt", remote sessions then no longer ask the person at the PC.
  - **Device not known yet:** the enrollment waits and is applied when that PC first appears.
- Experiment: a Branch 1 staff user (`devices.install` + `devices.manage`) used their own code to move a Head Office pending PC into Branch 1 and approve it. The same code replaced the consent of an approved Head Office PC.
- Fix:
  1. Bind the enrollment to the PC: Orbit Setup runs as admin after the install and can send the update identity from `update-id.txt`. The server accepts the enrollment only when the device is unknown, or its identity matches (or it has none yet: then claim it here, see B1).
  2. Never replace an enrollment made with another code, and never change consent or details of an approved device, without a matching identity.
  3. `asked_ids`: count only enrollments that came from Orbit Setup (`source = "setup"`), not a room chosen on the PC.
  4. On Pending, show which code (creator, branch) asked for the room.

**B3. Orbit Setup loads DLLs from its own folder while elevated (Medium, plausible)**
- Where:
  - `agent/setup/src/Setup/SetupSystem.cs:512-525` (`DllImport` of `wtsapi32.dll`, `netapi32.dll`, `secur32.dll`)
  - `SetupForm.cs:686` (called on the consent page)
  - `Program.cs:24-26` (`orbit-setup.ini` is read from the same folder)
- These DLLs are not Windows "known DLLs". .NET's default `DllImport` search looks in the program's folder first. That folder is usually Downloads, which the PC's user can write to.
- Impact: a standard user (or malware in their session) could get code run as admin when IT types the admin password for Orbit Setup.
- Fix:
  - `[assembly: DefaultDllImportSearchPaths(DllImportSearchPath.System32)]` in Setup and the tray.
  - Call `SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_SYSTEM32)` (kernel32) as the first line of `Main`.
  - Read `orbit-setup.ini` only when the folder is not user-writable or is on removable media.
  - The copy in `C:\Program Files\Orbit\tray` is not affected.

**B4. Work hours can be written in another user's name (Medium, confirmed)**
- Where: `agent/collectors/activity.ps1:40-53`. The owner check compares the file owner with `user_sid` from the file. The name shown comes from the file's `user` field, which is never compared with that SID.
- Users can create files in `idle\` (by design), and the backend adds up rows with the same name (`backend/app/pc_data.py:115-167`).
- Experiment: the real collector reported a test file owned by the operator's SID as user "bob", with uTorrent time.
- Impact: on a shared PC or RDP server, one user can add work hours or apps (e.g. torrent, games) to a colleague's report.
- Fix:
  - Take the name from the SID (`SecurityIdentifier.Translate([NTAccount])`) and ignore the `user` field.
  - Accept only file names `<session>-<sid>.activity` where `sid` = the owner.
  - Note on the report pages that the numbers are measured on the user's own session.
- Check `idle.ps1` / `sessions.ps1` for the same pattern.

**B5. Reports show other branches' users on the shared RDP servers (Medium, confirmed)**
- Where: `backend/app/reports.py:121-134` (`device_conditions` uses `scope.device_filter()`), `:421-432` (compliance), `backend/app/routers/pc_data.py:30-34`.
- The "see" scope includes head-office servers that serve the user's branch.
- Experiment: Branch 1 staff with `reports.work_hours` got 501 rows from Head Office RDP servers, with `*.br2` and `*.br3` users in them.
- This extends D7 from session lists to personal data (work hours, apps, failed logins).
- Fix:
  - Personal-data reports use the manage scope.
  - On a serving server, show only rows of users whose session came from a client PC in the user's scope (CLIENTNAME mapping), or only to "all branches" users.
  - Decide this together with D7.

**B6. Install codes now unlock the Zabbix PSK and the MeshCentral agent (Medium, design)**
- Where:
  - `backend/app/routers/setup.py:279-298` (`/setup/package`)
  - `backend/app/setup.py:53-54` (up to 720 h, 500 PCs), `:238-241` (a used-up code still works for a `device_key` that enrolled with it)
  - The per-code download limit is in memory, so it resets on every deploy.
- Before Phase 2b the zip needed a `devices.manage` login or a 1-hour link. Now a code typed by end users is enough, and codes get passed around.
- Fix:
  - Lower the limits for staff (e.g. 72 h and 50 PCs; more only for super admins).
  - Revoke codes after the batch, and show the download count per code.
  - Go to `psk-only` soon.
  - Later: a per-PC PSK set by Orbit after enroll, so the package no longer carries the shared key.

**B7. A user-created data folder is locked in place, not replaced (Medium, plausible)**
- Where: `agent/setup/src/Setup/SetupSystem.cs:140-190` (`PrepareDataDir`, `NewRunDir`) and `agent/installer/Install-Orbit.ps1:502-534` (`New-OrbitDataDir`).
- A normal user can create `C:\ProgramData\Orbit` before Orbit is installed. Changing its ACL afterwards does not take back rights on handles that were opened before the change.
- The setup folder and the package that Install-Orbit.ps1 reads while it runs as admin sit inside that folder.
- Fix:
  - If the folder exists and its owner is not SYSTEM / Administrators / TrustedInstaller, rename it aside (`Orbit.untrusted-<random>`). Create a new one with its ACL in the create call, then check the owner.
  - Unpack the package under `C:\Program Files\Orbit\setup-work` (a parent users can't write to).

**B8. Install-code lockout can be triggered by anyone (Low-Medium, confirmed)**
- Where: `backend/app/routers/setup.py:197` (`blocked("setup:wrong")` stops valid codes too), `backend/app/setup.py:706-709`.
- Experiment: after 30 wrong codes, the valid demo code got 429.
- 40-bit codes plus the global 600/min cap already make guessing take centuries per code.
- Fix: when the wrong-code budget is used up, still accept codes that are valid (or use 10-character codes), and raise an event when the budget is hit.
- The 600/min global cap stays a NAT limit (D5).

**B9. Discovery can be flooded by one agent (Low-Medium)**
- Where: `backend/app/discovery.py:82` (1,024 neighbours per agent), `:608-648`, `:826-852`.
- Every new MAC creates a pending row plus a `new_device` event, every 30 minutes. Auto-retired rows are never deleted.
- A neighbour entry with a known device's MAC also keeps that device's "last seen" fresh (`:801-806`).
- While Zabbix PSK is "both", data can be sent in an approved PC's name without the key.
- Fix:
  - Cap new rows per run (e.g. 100) and per reporting agent (e.g. 30).
  - Create a row only after a MAC was seen in two runs or by two agents.
  - Delete untouched auto-retired scan rows after 30 days.
  - Don't let neighbour tables refresh an agent device's "last seen".

**B10. Guard flags can be cleared without step-up (Low)**
- Where: `backend/app/routers/power.py:377-399` (`power_protect`, `trading-pc`; `power.control`, no step-up).
- Fix: turning a flag on stays as it is. Turning it off needs a super admin (or step-up plus a warning event on the Overview).

**B11. Public download: supply chain (Low)**
- Where: `infra/tools/Publish-OrbitSetupSite.ps1:49-63` (picks the highest-numbered `Orbit-Setup-*.exe` in Downloads), `infra/tools/New-OrbitSetupExe.ps1:177-191` (`-UploadOnly`).
- Both check only the file name and the version strings, and any EXE can carry those.
- The page teaches users to click "Run anyway". The EXE contains the two internal server IPs (minor).
- Fix:
  - Build into `$HOME\Orbit-releases`, not Downloads.
  - Write the SHA-256 there at build time; both scripts require it.
  - Check the built-in root CA and update keys before publishing.
  - Turn on 2-step verification for the Vercel and GitHub accounts.
  - IT compares the SHA-256 with `https://orbit:8443/get`.
  - Later: a code-signing certificate.

**B12. No minimum version in Orbit Setup (Low)**
- Where: `agent/setup/src/Setup/ReleaseCheck.cs:155-176`.
- Fix: refuse a release older than Setup's own version (or a minimum built in at build time).

**B13. Design notes (Low)**
- `msg.exe` boxes show "Message from SYSTEM". Prefix every message with "Message from IT (Orbit), sent by <name>" (`backend/app/messages.py`).
- `power.schedule` alone can switch PCs off now through "Run now" (rules and step-up still apply). Say so on the Staff page.
- `details.json` is readable by every user on shared PCs. Keep sensitive notes out of it.

### Checked and fine
- **Release upload** (`backend/app/agent_releases.py`, `routers/agent_updates.py`):
  - The signature over the exact `release.json` bytes is checked before anything is parsed.
  - Fixed member names only. Duplicates, encryption, unusual compression, more than 12 entries and oversized members are refused.
  - Members are streamed with size caps. Nothing is ever extracted by a name from the zip.
  - The installer hash must match the signed release.
  - Staging uses random names in the backend-only volume and is removed in `finally`. The commit runs under a lock and re-checks for conflicts. Versions never change.
  - Trusted keys come only from the read-only host folder.
  - Preflight and upload both need a super admin and step-up. Uploads are rate-limited, and the Origin check covers the binary upload.
- **Per-version installer links:** super admin only, and the token is bound to one version.
- **Orbit Setup TLS:** the name must be "orbit". The chain must end at the built-in root (by thumbprint), and only "untrusted root" is tolerated. TLS 1.2, no proxy, no redirects, answer sizes limited.
- **Orbit Setup release check:**
  - RSA-3072 or longer, built-in keys only, signature over the exact bytes.
  - Exact filename, size and SHA-256. The download is hashed again before unpacking.
  - Unpacking refuses `..`, drive or stream names, device names, duplicates, more than 5,000 files and more than 400 MB.
  - The run folder is admin-only and removed afterwards.
  - PowerShell is started by full path with `-NoProfile`. Its arguments are an IP object and a fixed path.
- **Tray app:** no network calls, `asInvoker`, runs from Program Files. "Change details" elevates the Program Files copy of Setup. The update identity file is admin-only.
- **Excel exports:** every text cell is forced to text, so `=`, `+`, `-` and `@` never become formulas (tested). Control characters are removed. Downloads are audited.
- **Messages:** the text is a single-quoted PowerShell literal (curly quotes doubled). Line breaks, double quotes and a trailing backslash are removed, and a leading `/ - @` is neutralised. It is the last argument to `msg.exe`, started by full path.
- **Windows Update job:** no user input goes into the script. A restart goes through the power rules.
- **Install codes:** only the SHA-256 is stored and the code is shown once. A code works only while its creator is active and holds `devices.install`. The rooms offered are the creator's current scope. Uses are counted in one atomic UPDATE.
- **`control_devices`, messages and updates:** agent devices only, manage scope, approved devices, step-up.
- **`discovery_cli` purge:** dry run by default, strict "untouched" filter, refuses when other rows point at a device, backup first, arguments checked by regex.
- **Vercel page:** strict CSP (`default-src 'none'`), no scripts, `noindex`. Nothing secret is published.
- **New-OrbitRelease.ps1:** the private key stays in DPAPI. Staging in `%TEMP%` is removed in `finally`. The bundle is checked like the server checks it. It carries the Zabbix key in `$HOME\Orbit-releases` (see N4).
- **PC data ingestion:** values are capped (apps per user, events, detail keys, string lengths).

---

## 6. Review of 5 Oct 2026 (dashboard, network, connected PCs)
Scope: the current working tree (the live `af93f33` plus today's unreleased work) and the live setup as documented. This pass covered:
- sign-in and "Remember me"
- the API hardening
- secrets and `.gitignore`
- the VM stack (compose, Caddy, MeshCentral, syslog, Zabbix PSK, backups)
- the host scripts and the public download page
- the agent's Zabbix config
- read-only checks of this host: folder permissions, Windows Firewall profiles, listening ports

The Linux agent (`agent/linux/**`) and its server side (Linux scripts, power, installer download) were reviewed in depth: C10–C13 and C20.

Nothing was changed, scanned or attacked. Not reviewed in depth in this pass:
- the Phase 3 policy engine (`agent/policy/**`), `SessionRelaunch.ps1` and the tray's USB request (`UsbAccess.cs`)
- the new restriction / USB-request / retention routes
- the Files explorer: it is claimed on the board but not in the backend yet

Review them before agent 0.3.0 is released (C21).

**Short answer**
1. **How secure is the dashboard?** The code is in good shape. Sessions, step-up, CSRF and origin checks, CSP and scope checks are solid, and the earlier fixes still hold. Two weak spots are live settings, not code:
   - the `admin` account still has the short test password, and 2FA is not on for the super admins or for MeshCentral
   - a super admin, or a MeshCentral admin, can run anything as SYSTEM on every PC
2. **How secure is the network, and what does Orbit open?**
   - Orbit opens TCP 8443 and 10051, and UDP 514 and 162, on this PC. With the Windows Firewall **off** (checked today on all three profiles), every device that can route to this PC reaches them, on both LANs, including the trading LAN.
   - Zabbix still accepts unencrypted agents (PSK mode "both"). Any LAN device can send fake data in a PC's name: line checks, inventory, restriction compliance.
   - Syslog accepts anything from anyone.
3. **Is Orbit opening a hole on the connected systems?**
   - On the PCs themselves: no new listening port, and the earlier fixes hold.
   - **On this PC (the shared RDP server) there is one critical hole.** The backup copies in `C:\Orbit-Backups` hold every Orbit secret, and every Windows user here can read them: Pankaj, JJ BHAI, Administrator and any process running as them. With them, a person can take over MeshCentral and run commands as SYSTEM on every PC. **Fix it today (C1).**
   - A stale agent 0.2.0 copy in `C:\Orbit-Agent` would bring back the old "read any file as SYSTEM" hole if an admin ran it (C5).
   - The unreleased Linux agent opens no port and doesn't add the Orbit CA to the system trust store. Its installer still needs fixes before release (C11–C13).
   - A forged inventory can make Orbit treat a Windows PC as Linux, which switches its Phase 3 restrictions off (C10).

**Top risks, in order:** C1 (secrets readable on this PC) → C3 (test password, no 2FA) → C2 (unencrypted Zabbix) → C4 (host firewall off).

### Summary
| # | Severity | Problem | Fix type |
|---|---|---|---|
| C1 | **Critical** | Pulled backups in `C:\Orbit-Backups` (all secrets, CA key, MeshCentral keys) are readable by every user of this RDP server | User step now + code fix + key rotation |
| C2 | High | Zabbix PSK still "both": unencrypted agents and auto-registration accepted; one shared key, also exposed by C1 | User step (reinstall 2 PCs, new key) + live setting (`psk-only`) |
| C3 | High | `admin` has the short test password; no 2FA on the dashboard super admins or the MeshCentral accounts; both login pages reachable from every LAN | User step |
| C4 | High | Windows Firewall off on this host: all Orbit ports (and everything else here) open to every routable address | Admin step (after hours) |
| C5 | Medium | Stale agent 0.2.0 in `C:\Orbit-Agent` (user-writable, `Server=127.0.0.1`, README says "run as administrator") | User step (delete) |
| C6 | Medium | Syslog UDP 514: no source check, no rate or disk limit; one new folder per forged `devname` | Live setting + config fix |
| C7 | Medium | Agent identity is still trust-on-first-use (D3); it now also guards the policy channel and USB requests | Code fix |
| C8 | Medium | Restriction policies are not signed; their integrity rests on the TLS pin to the root CA, whose key is exposed by C1 | Code fix (before 0.3.0) |
| C9 | Medium | Update signing key: 12-digit passphrase, only copy on this PC (rows 1–2) | User step |
| C10 | Medium | A forged `orbit.inventory` can mark a Windows PC as Linux, which switches off its restrictions and updates | Code fix |
| C11 | Medium | Linux install commands on the dashboard use `curl -k`, and they keep going after a failed hash check | Code fix |
| C12 | Medium | Linux installer installs Zabbix packages with no signature or hash check | Code fix |
| C13 | Medium | Linux: root follows zabbix-owned links when an item is tested with `sudo zabbix_agent2 -t` (as the guide says) | Code + doc fix |
| C14 | Low-Medium | Container images on moving tags (`latest`, `alpine-7.0-latest`) | Live setting |
| C15 | Low | Dashboard used by IP with a certificate warning, so users learn to click through; HSTS does nothing for an IP | User step |
| C16 | Low | 2FA adds nothing to step-up, and turning 2FA off needs only the password | Code fix |
| C17 | Low | "Remember me" offered by default (7 days, no idle timeout); the password rule is length only (10) | Live setting / code fix |
| C18 | Low | Still open from section 1: D4, D5, D6, D7 | As in section 1 |
| C19 | Low (Phase 4) | Firewalls will trust 192.168.5.67 = this shared RDP server; firewall tokens will be encrypted with a key derived from `ORBIT_SECRET_KEY` | Design note + live setting |
| C20 | Low | Linux small items: PSK left on disk after install, helper code run from the unpack folder, install-log link race, `agent/linux/bin` not git-ignored, timer hardening, no signed updater, uninstall removes a Mesh agent Orbit didn't install | Code fix |
| C21 | Open | Deep review of the policy engine, session relaunch, USB request and the new routes | Review before release |

### Details

**C1. Every Orbit secret is readable by every user of this RDP server (Critical, confirmed)**
- Where: `C:\Orbit-Backups\backups\2026-09-26_0131` … `2026-09-30_0133`, pulled by hand on 30 Sep with `Pull-OrbitBackup.ps1 -Destination C:\Orbit-Backups\backups` because E: was filling.
  - A folder made under `C:\` inherits **BUILTIN\Users: Read**. Checked today on the folder and on `orbit-secrets.tar.gz`.
  - `infra/host/Pull-OrbitBackup.ps1:72` creates the destination with no ACL of its own.
  - `infra/backup/orbit-backup.sh:65-88` puts these in each backup:
    - `/opt/orbit/.env`: `ORBIT_SECRET_KEY`, `ORBIT_MESH_TOKEN_KEY`, the database passwords, the bootstrap admin password
    - `caddy-data.tar.gz`: the Orbit root CA private key
    - `meshcentral.tar.gz`: MeshCentral's database with its login-cookie key, and its server private keys
    - `orbit.dump`: users, TOTP secrets, `session_version`
    - `zabbix.dump`: the Zabbix PSK
- Who can read them: every account that signs in to this server (profiles today: Administrator, JJ BHAI, Pankaj, SUJEET), and any program running as them. The VM folder `E:\Orbit-VM` is locked correctly; only this copy is open.
- Risk for this office:
  - With MeshCentral's login-cookie key, a person can sign in to `https://mesh.orbit:8443` as Orbit's MeshCentral admin, which skips 2FA. They then get desktop, terminal and files as SYSTEM on every PC and server with the agent, including the trading PCs. They need only this server and a browser.
  - With `ORBIT_SECRET_KEY`, they can forge a super-admin session and a step-up grant (`backend/app/security.py:50-65, 89-100`). That gives scripts as SYSTEM through the dashboard.
  - With the root CA key, they can impersonate the dashboard on the LAN. Update packages stay safe, because they are signed separately.
  - With the MeshCentral server keys, a LAN man-in-the-middle can again send commands to agents (N1 relies on these keys staying private).
  - Windows doesn't log file reads, so nobody can tell whether the files were copied.
- Fix:
  1. **Today (operator, no admin; the operator account created the folder):**
     - Remove the inherited Users access: `icacls C:\Orbit-Backups /inheritance:r /grant:r "SUJEET:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F"`
     - Or move the folders into `E:\Orbit-VM\backups`, which is already locked, now that E: has space.
     - Check with `icacls C:\Orbit-Backups\backups\*\orbit-secrets.tar.gz`: no `BUILTIN\Users` line.
  2. **Rotate what is cheap to rotate** (assume a copy was taken):
     - **MeshCentral login-cookie key:** set a new random `settings.loginCookieEncryptionKey` in the rendered MeshCentral config. `bootstrap.sh` reads a config key first, so re-running it brings `ORBIT_MESH_TOKEN_KEY` along. Then `Test-OrbitMeshLink.ps1` must say OK. This needs a small `bootstrap.sh` / config-template change.
     - **`ORBIT_SECRET_KEY`:** everyone signs in again. Set `ORBIT_ENCRYPTION_KEY` at the same time. No firewall secrets are stored yet, so nothing is lost.
     - **Passwords:** the dashboard `admin` password (C3) and the MeshCentral account passwords.
     - **A new Zabbix PSK** before the two pending reinstalls (C2). Only this PC, the trader PC and the lab use it today.
  3. **Rotate the expensive ones at the move to `orbit-live`** (BEFORE-ROLLOUT row 4): start that VM fresh, with a new Caddy CA and new MeshCentral server keys, rather than copying the old secrets. Until then, the risk left over from step 2 is a LAN man-in-the-middle by someone who copied the files.
  4. **Code:**
     - `Pull-OrbitBackup.ps1` creates the destination with a protected ACL (SYSTEM, Administrators, operator), like `Setup-OrbitHost.ps1:630-643`. It refuses, or fixes, a destination where Users, Everyone or Authenticated Users can read. It warns when `-CopyTo` is readable by others.
     - `orbit-backup.sh` encrypts `orbit-secrets`, `caddy-data` and `meshcentral` with a key that is kept offline.

**C2. Zabbix still accepts unencrypted agents (High, confirmed; N2 still open since 30 Sep)**
- Where: live mode "both" (`infra/zabbix/zabbix-psk-setup.py:35`, `tls_accept=3` on auto-registration and on the Orbit hosts). BEFORE-ROLLOUT row 7 and queue rows 6–7.
- Risk:
  - Any device on either LAN can register as a new PC (it lands in Pending) or send values in an existing PC's name. Active checks need only the host name.
  - For a broker this includes `orbit.linecheck`: a trading line can be shown **up** while it is down. It also includes `orbit.policy` (Phase 3 compliance shows "ok" while a PC is open), inventory, sessions and the neighbour tables.
  - Even in `psk-only`, one key for all PCs lets any holder (a local admin on any PC, anyone with a valid install code: B6, and C1) send as any PC.
- Fix:
  1. Make a new key (C1 step 2).
  2. Reinstall this PC and the trader PC with the 0.2.6 installer or Orbit Setup.
  3. `Set-OrbitZabbixPsk.ps1 -Mode psk-only`.
  4. Later: a per-PC PSK set after enroll, so the package no longer carries a shared key (B6).

**C3. Test password and no 2FA on the two master keys (High, live settings)**
- Where:
  - BEFORE-ROLLOUT row 3: the `admin` account has the short test password, no 2FA.
  - Row 11: MeshCentral accounts not enrolled in 2FA.
  - Queue row 8.
  - The password rule is only `min_length=10` (`backend/app/schemas.py:123, 162, 177`).
- Risk:
  - Both login pages are reachable from every LAN device: `https://<host>:8443` and `https://mesh.orbit:8443`.
  - Behind the NAT, unknown browsers share one lockout bucket. A guesser gets about 1,440 tries a day per username on the dashboard. MeshCentral has its own throttle.
  - MeshCentral's API accepts a password without 2FA until the account enrols (N3).
  - Either account means SYSTEM on every PC.
- Fix (user):
  - A long random `admin` password. Never reuse one that appears in the repo (the dev and e2e default `orbit-admin-123`).
  - 2FA for both super admins.
  - 2FA enrolment on every MeshCentral account (Live steps 6).
  - Optional code fix: refuse passwords from a short list of common ones.

**C4. The host's Windows Firewall is off (High, confirmed today)**
- Where:
  - `Get-NetFirewallProfile`: Domain, Private and Public all disabled.
  - VirtualBox listens on `0.0.0.0` for 8443, 10051, UDP 514 and UDP 162 (`infra/host/OrbitVM.Common.ps1:174-177`: only SSH is bound to `127.0.0.1`).
- Risk:
  - The Orbit rules ("private ranges only", and the planned syslog source limit in Live steps 5) do nothing while the firewall is off.
  - The trading LAN 192.168.72.x reaches Orbit, and so does anything the office firewalls route to this PC.
  - Everything else on this RDP server is equally open (RDP, SMB, IIS). That is outside Orbit, but it is the host Orbit runs on.
- Fix (admin, after office hours; it can cut RDP if done wrong):
  - First list the inbound allow rules for RDP (3389), IIS / RD Gateway (443) and anything users rely on.
  - Then turn the firewall on for all profiles.
  - Then apply Live steps 5 (syslog and traps only from the firewall IPs).
  - Check from a second PC that RDP and the dashboard still work.

**C5. A stale agent 0.2.0 sits in a user-writable folder (Medium, confirmed)**
- Where: `C:\Orbit-Agent`, from 28 Sep.
  - Its `agent\zabbix\zabbix_agent2.conf.template:20` has `Server=127.0.0.1`: the old High finding, any local user reads any file as SYSTEM.
  - Its `README-INSTALL.txt` tells an admin to run `Install-Orbit.cmd` "as administrator", and says it also upgrades a PC that already has Orbit.
  - The folder inherits **Users: create files and folders** from `C:\`, so a user can add `agent\installer\Install-Orbit.settings.psd1`. The old installer reads it (`Install-Orbit.ps1:184-196`), and its `MeshAgentPath` is run as SYSTEM.
- Risk: an admin following that README on this server (queue row 6 asks for an admin reinstall here) would either downgrade the agent and reopen the SYSTEM file-read hole, or run a user's planted program as SYSTEM.
- Fix (user):
  - Delete `C:\Orbit-Agent`. The admin reinstall uses the 0.2.6 installer or Orbit Setup.
  - Guide 05 should say: extract an installer zip only into a folder that users can't write to (not under `C:\` directly, not a shared Desktop), or use Orbit Setup, which unpacks under Program Files (B7).

**C6. Syslog is open to anyone and unbounded (Medium, confirmed in config)**
- Where: `infra/syslog/syslog-ng.conf:28` (64 KB messages), `:31-37` (UDP, no source filter), `:63-73` (one folder per `devname` / `device_serial_id`). `docker-compose.yml:296-300` has no disk quota.
- Risk:
  - With C4, any device can flood port 514 and fill the VM's disk. PostgreSQL, Zabbix and Orbit then stop, and VirtualBox pauses the VM when the host disk fills.
  - Forged lines can also fake "threats blocked" and "data used per site".
- Fix:
  - C4 plus Live steps 5 (source IPs).
  - In syslog-ng: a rate limit (`throttle()` on the source, or `log-fetch-limit`), a size cap per day file, and a filter that keeps only known firewall `devname` / serial values (from Orbit's firewall list) for `by-firewall/`.
  - A Zabbix trigger on the VM's free disk space.
- Built (2026-10-12, config part; the source-IP part stays C4 + Live step 5):
  - `infra/syslog/syslog-ng.conf`: messages cut at 8 KB; `rate-limit()` per sender (the firewall name in the message, 1,000/s) and in total (3,000/s), over-limit messages written nowhere (a sample of at most 2 lines/s in `intake/over-limit-*.log`); bounded queues (`log_fifo_size`); by-firewall folder names cut to 64 characters; syslog-ng's counters every 5 minutes in `intake/syslog-ng-*.log` (pruned with the other syslog files). The deploy checks the file with `--syntax-only` and keeps the running config if it fails.
  - SNMP traps (`infra/snmptraps/`): `orbit-trap-limit.sh` in front of Zabbix's trap handler: 8 KB per trap, 600 a minute per sender and 3,000 in total, `snmptraps.log` moved aside at 100 MB (the image runs no logrotate); hourly counters. Test: `infra/tests/Test-OrbitTrapLimit.ps1`.
  - Visible: the Firewalls page's "Log intake" line (received, over the rate limit, dropped; a warning when anything was lost), `GET /firewalls` `intake`.
  - Not done: a per-day size cap in syslog-ng (needs syslog-ng 4.10 `logrotate()`); the known-names filter for `by-firewall/`.

**C7. Agent identity is still trust-on-first-use (Medium, confirmed; D3 still open)**
- Where: `backend/app/routers/agent_updates.py:70-99` (`_status_row` claims an identity on the first update check). `backend/app/agent_updates.py:504-514` (`find_device` returns any non-retired device, including RDP-only clients, switches and scan finds).
- Since Phase 3, the same identity guards `GET /api/agent/policy` (`docs/policy-contract.md` §2) and the USB requests.
- Risk: someone who knows a new PC's `device_key` and checks in before its updater does:
  - locks the real PC out of updates **and of new policies** (it keeps enforcing its cached one)
  - reports fake versions
  - reads that PC's policy, including the office Wi-Fi SSIDs of `wifi_office_only`
- Fix:
  - Claim identities only for agent devices (`discovered_by = "agent"`), never for RDP / scan / manual rows.
  - Bind the claim to the Zabbix channel, as planned in D3: the agent reports the SHA-256 of its update identity in `orbit.inventory`, and the server accepts only that one. It is strong once C2 is `psk-only`.

**C8. Restriction policies are not signed (Medium, plausible; before agent 0.3.0)**
- Where: `docs/policy-contract.md` §2. The policy comes over HTTPS pinned to the Orbit root CA, and its integrity is only that pin. `stricter_allowed` (the Trading PC / market-hours guard) is decided by the server and sent to the agent.
- Risk:
  - A forged policy can set `paused: true` (every restriction lifted) or enforce Wi-Fi deny-all, USB block or screen lock on trading PCs during market hours. Forging it takes someone who can man-in-the-middle a PC on its LAN segment and has the root CA key (C1).
  - The same holds for anyone who controls the backend, which is by design.
- Fix:
  - Before 0.3.0, sign each policy answer with a key of its own whose public half ships in the agent package. A CA-key holder then can't forge policies; only the backend can.
  - Add a local guard in the agent: on a Trading PC (flag cached at install / last good policy), apply stricter changes only outside the market window by the agent's own clock.

**C9. Update signing key (Medium, open; rows 1–2)**
- The passphrase is 12 digits, and the only copy is DPAPI under `sujeet` on this shared server.
- Whoever runs code as `sujeet` can sign an "update" that every PC installs as SYSTEM.
- Fix (user): `New-OrbitAgentSigningKey.ps1 -Rotate -WithPassphrase` with a long passphrase, plus an offline copy. Do it before the department rollout, while few PCs need the new key.

**C10. A forged inventory can switch a Windows PC's restrictions off (Medium, plausible)**
- Where:
  - `backend/app/providers/zabbix.py:473-482, 539-549` (the OS is taken from `orbit.inventory`) and `:2224-2235` (`Device.os` is overwritten on every sync).
  - `backend/app/linux.py:45-62`: `is_linux()` reads the reported `os.family`.
  - That flag decides:
    - `restrictions.py:590-593` and `routers/restrictions.py:184-187`: the PC is sent the all-off policy
    - `agent_updates.py:482-485`: no Windows updates
    - `control.py:100-102`: no screenshots, no PowerShell
- Risk: anyone who can send `orbit.inventory` for a host can mark a Windows PC as Linux with `{"os":{"family":"linux"}}`. While C2 is open, that is any LAN device; later, any holder of the shared PSK. The PC then drops its USB / download / clipboard rules, stops getting updates, and the compliance report says "Not applicable".
- Fix (code):
  - Fix the OS family at approval, from the registration metadata or template (`orbit;linux` vs `orbit;pc|server`).
  - Treat a later change like the MeshCentral-id change (`zabbix.py:2236-2242`): keep the old value, raise a critical event, and let an admin decide.
  - A device whose Windows updater ever checked in stays Windows for restrictions.

**C11. Linux install commands skip TLS checking (Medium, confirmed)**
- Where: `frontend/src/lib/linux.ts:74-77` builds `curl -fkLo <file> 'https://192.168.5.67:8443/api/agent-installer/download?token=…'`, then `sha256sum -c`, `tar` and `sudo bash` as separate lines.
- Risk:
  - A LAN man-in-the-middle gets the 1-hour token (10 downloads). With it they get the tarball, which holds the office-wide Zabbix PSK and possibly the MeshCentral enrolment file.
  - Because the lines aren't chained, a failed hash check doesn't stop `sudo bash`.
- Fix (code): the dialog writes the public Orbit root CA to a file first, then runs one chain: `umask 077 && curl -fL --cacert orbit-ca.crt --resolve orbit:8443:<ip> -o F 'https://orbit:8443/…' && echo '<sha>  F' | sha256sum -c - && tar -xzf F && cd D && sudo bash install-orbit-linux.sh`.

**C12. Linux installer: Zabbix packages are not verified (Medium, confirmed)**
- Where: `agent/linux/install-orbit-linux.sh`
  - `:320-326`: bundled `.deb` / `.rpm` go through `apt-get install ./pkg` or `dnf install ./pkg`, which don't check signatures for local files.
  - `:336-345`: `zabbix-release` is downloaded using the system CAs (`orbit_setup.py:364`; a redirect to http is followed, `:365`), installed with `dpkg -i` / `rpm -Uvh`, and its repository key is imported by `dnf -y`.
  - The Windows installer checks the Zabbix MSI's signature.
- Risk: a tampered bundled package, or a TLS break (for example a firewall's SSL inspection CA), gives root on every Linux machine installed this way.
- Fix (code):
  - Ship Zabbix's repository key in the tarball, with its fingerprint pinned in the script.
  - Write the repository definition yourself (`signed-by=` / `gpgcheck=1`) instead of installing the downloaded release package.
  - Check bundled packages first (`rpm -K` or a SHA-256 list).
  - Refuse any download whose final URL is not https.

**C13. Linux: root can be tricked through the zabbix user's state folder (Medium, confirmed in code; a race)**
- Where: `agent/linux/collectors/orbit_collect.py`
  - `:241-263`: `write_file_atomic` calls `chmod` / `chown` by path after the open.
  - `:266-280`: `write_state` writes into the zabbix-owned `/var/lib/orbit/agent`, even when it runs as root.
  - Callers: `:2217, 2226, 2466`.
  - `docs/setup/08-linux-agent.md:70` tells admins to test items with `sudo zabbix_agent2 -t …`, which runs them as root.
- Risk: code running as the zabbix user swaps the temp file for a link to, say, `/etc/shadow` between the open and the `chown`. Root then gives that file to zabbix, which leads to root.
- Fix:
  - Code: `os.fchmod` / `os.fchown` on the open file, and `write_state` returns at once when it runs as root (as `log_error` does at `:3063`).
  - Doc: test items with `sudo runuser -u zabbix -- zabbix_agent2 -t …`.

**C14. Moving image tags (Low-Medium, open; row 12)**
- Where: `infra/docker-compose.yml:167` (MeshCentral `latest`), `:297` (syslog-ng `latest`), `:313` (n8n `latest`), `:75` (Zabbix `alpine-7.0-latest`).
- Risk: a deploy can pull a changed or broken image with no review. The MeshCentral certificate check relies on its log text.
- Fix (live): pin tested tags, or digests, in `/opt/orbit/.env`. Update them on purpose.

**C15. Certificate warnings teach users to click through (Low)**
- Where: the dashboard answers on `https://192.168.5.67:8443` (`infra/caddy/Caddyfile:63`). The Orbit root CA is not on the admin PCs (row 6). HSTS (`Caddyfile:38`) is ignored for IP addresses.
- Risk: users used to "Proceed anyway" will also accept an attacker's certificate on the LAN, and type the admin password into it.
- Fix (user): install the root CA on the PCs of dashboard users (installer `-TrustRootCa`, or a GPO). Always use `https://orbit:8443`. Treat any warning as an alarm.

**C16. 2FA doesn't strengthen step-up (Low)**
- Where: `backend/app/routers/auth.py:261-273` (a super admin with 2FA can still step up with the password alone) and `:351-361` (turning 2FA off needs only the password).
- Risk: a stolen session plus the password (shoulder-surfed) is enough for control actions and to remove 2FA.
- Fix (code): for a super admin with 2FA on, require the 2FA code for step-up and for `/totp/disable`, or both the password and the code.

**C17. "Remember me" and password rule (Low)**
- Where: `backend/app/app_settings.py:41` (`auth.allow_remember` default **on**), `config.py:48` (7 days); the box starts unticked. There is no idle timeout. The password rule is length only.
- Risk: on a PC where several people share one Windows login, a remembered dashboard session stays signed in for a week. Step-up still guards control actions.
- Fix:
  - Live: turn "Allow Remember me" off unless it is needed.
  - Code: default off, and an idle timeout (e.g. 60 minutes without a request) for remembered sessions.

**C18. Still open from section 1 (Low)**
- D4: `ensure_switch_host` still links any existing Zabbix host with the same name and takes any vendor template (`backend/app/providers/zabbix.py:1033-1039`).
- D5 / D6:
  - `uvicorn --forwarded-allow-ips "*"` (`backend/Dockerfile`, last line).
  - The audit log is not limited to the user's branches (`backend/app/routers/audit.py:22-46`; it includes failed-login usernames).
- D7: unchanged.

**C19. Phase 4 note (Low)**
- Guide 04 makes 192.168.5.67 the firewalls' trusted host for SNMP and the API. Behind the NAT that address is this shared RDP server, so every user here shares it.
- Live: `ORBIT_ENCRYPTION_KEY` is not set (`infra/docker-compose.yml` does not pass it), so firewall tokens would be encrypted with a key derived from `ORBIT_SECRET_KEY` (`backend/app/config.py:121-126`). Both keys are exposed by C1 today.
- Fix:
  - Set `ORBIT_ENCRYPTION_KEY` before any firewall secret is saved.
  - Keep firewall API accounts read-only until the VM has its own IP (bridged network on the Xeon, D5 option C).

**C20. Linux agent: smaller items (Low)**
- **The PSK stays on disk after install:**
  - `install-orbit-linux.sh:479-497` never removes `bin/orbit-zabbix.psk` (or `bin/meshagent.msh`) from the unpack folder.
  - `curl -o` makes the tarball 0644. On Ubuntu 20.04 / Debian 11 home folders are 0755, so other users can read it.
  - Fix: delete them after a good install, end the dashboard chain with `rm -rf`, and use `umask 077`.
- **Helper code runs from the unpack folder as root** (`:103-104, 462-463, 521-526`). This is the Linux form of the old `C:\Windows\Temp\OrbitSetup` finding.
  - Fix: refuse a folder that is group- or world-writable or owned by someone else, or copy the package to a fresh root-only `mktemp -d` first.
- **Install-log link race** (`:108-112`: `rm`, then `touch` / `chmod` / `chown` by path in `/var/log`, which is root:syslog 0775 on Ubuntu).
  - Fix: use `/var/log/orbit/` (0700, refused if it isn't a root-owned folder), or open the log with `O_EXCL | O_NOFOLLOW`.
- **`agent/linux/bin/` and `agent/linux/install-orbit-linux.settings` are not in `.gitignore`.** `New-OrbitLinuxInstaller.ps1:17-19` puts `meshagent.msh` and packages there.
  - Fix: add both to `.gitignore`.
- **The root timer could be tighter** (`systemd/orbit-root-collect.service:12-24`).
  - Fix: add `ProtectSystem=full`, `ReadWritePaths=/var/lib/orbit/root`, `ProtectKernelModules`, `RestrictNamespaces` and similar; test that `meshagent -nodeid` still works.
- **No Linux updater yet.** A new version is checked only against the SHA-256 the same server shows.
  - Fix: when an updater comes, reuse the Windows model (signed release, pinned key, CA-pinned download, root-only staging).
- **Uninstall removes any MeshCentral agent**, even one that was there before Orbit (`:716` ignores `MESH_BY_ORBIT`).
- **Fine:**
  - no listening port (`Server=` empty); the allow-list ends with `DenyKey=*` before the includes
  - user parameters take no parameters; no `shell=True` or `bash -c` in the collectors; Python runs with `-I` from root-owned `/opt/orbit`
  - the agent runs as zabbix with no sudo rule
  - the PSK file is 0640 root:zabbix
  - the Orbit CA is only a pinned copy, **not** added to the system trust store
  - no `curl | bash`; no changes to the firewall, SELinux, AppArmor or sudoers
  - server side, bash scripts travel base64-encoded, the power commands take no user text (`mesh/client.py:155-172`, `power.py:127-144`), and the tarball download has the same rights, token and audit as the Windows zip

**C21. Still to review before release (open)**
- These were not covered in depth here:
  - `agent/policy/**`: the SYSTEM registry writes, AppLocker, `netsh wlan` filters, fail-open / fail-closed, and the before-value restore
  - `agent/updater/SessionRelaunch.ps1`: which binary is started in each user session, from which path, with which token
  - `agent/setup/src/Tray/UsbAccess.cs` and `routers/restriction_requests.py`: request token storage and binding, whether a user can unlock USB without IT
  - `restrictions.py` / `retention.py` routers: scope, step-up, audit
  - the Files explorer, once it exists: path rules, rights, audit, size limits
- Do this before agent 0.3.0 leaves the lab.
- Note: the existing remote "files" guest link already gives SYSTEM-level file access to anyone with `remote.control` on that device (by design, like the terminal).

### Earlier findings: status today
| Item | Status |
|---|---|
| Section 3 agent hardening (no port, key allow-list, `system.run` denied) | **Holds** in `agent/zabbix/zabbix_agent2.conf.template:25, 61-74`; the only `[*]` user parameter (`orbit.linecheck`) is protected by Zabbix's default `UnsafeUserParameters=0` |
| N1 MeshCentral certificate check | Holds in `infra/meshcentral/config.json:11`; weakened by C1 (server keys in the readable backups) |
| N2 Zabbix PSK | Open → C2 |
| N3 / P2 MeshCentral 2FA | Forced in config; accounts not enrolled → C3 |
| N4 operator account holds every key | Open; made worse by C1 |
| B11 public page supply chain | Holds (`Publish-OrbitSetupSite.ps1:71-72` requires the build record) |
| D2 step-up for super-admin changes | Holds (`deps.py:119-140`, `auth.py:255-291`) |
| D3, D4, D5, D6, D7 | Open → C7, C18 |
| BEFORE-ROLLOUT rows 1, 2, 3, 5, 7, 9, 10, 11, 12 | Open |

### Checked and fine
- **Sign-in:**
  - JWT HS256 with required `exp/iat/sub/sv`
  - cookies `Secure`, `HttpOnly`, `SameSite=Strict`
  - logout and password change end every session (`session_version`)
  - turning "Remember me" off ends remembered sessions (`deps.py:64-66`)
  - step-up is bound to the exact session cookie and lasts 5 minutes
  - wrong step-up passwords count towards the lockout
  - 2FA codes work once
- **API:**
  - same-origin check and JSON-only bodies, with binary uploads on a fixed list (`middleware.py:32-36`)
  - `/api` responses carry `default-src 'none'` CSP, no framing, no-store
  - the dashboard CSP is `script-src 'self'`
  - no `dangerouslySetInnerHTML` in the frontend
  - production refuses a weak secret and hides the API docs
- **Secrets in git:**
  - no private key in the tree
  - the PSK file is in the ignored `agent/installer/bin/`
  - `.gitignore` covers `*.psk *.key *.pem .env secrets/`
  - the repo folder is SYSTEM / Administrators / `sujeet` only
  - the e2e password is the dev default only
- **Host:**
  - VM SSH is key-only (`ubuntu-autoinstall-user-data.template:30-34`) on `127.0.0.1:2222`
  - `E:\Orbit-VM`, `C:\Orbit-Lab` and `C:\Users\SUJEET\Orbit-releases` are locked to admins, SYSTEM and the operator
  - `C:\ProgramData\Orbit` is not readable by a standard user
- **VM:**
  - `.env` is 0600 root
  - in-VM backups are root:orbit 0750
  - ufw is on
  - the backend container runs as uid 10001
  - Python dependencies are pinned
  - the Zabbix API user has no web UI access
  - the templates have no trapper items
- **Public page:**
  - CSP `default-src 'none'`, no scripts, `noindex`
  - the EXE carries no secrets: the package needs an install code
- **Excel export:** XML-escaped, and text cells are never formulas (`reports.py:863-879`).

### Do now (in order)
1. Lock or move `C:\Orbit-Backups`, and delete `C:\Orbit-Agent` (C1, C5). Operator, 2 minutes, no admin.
2. Rotate the cheap keys: MeshCentral login-cookie key, `ORBIT_SECRET_KEY` + set `ORBIT_ENCRYPTION_KEY`, the `admin` and MeshCentral passwords, a new Zabbix PSK (C1).
3. Turn on 2FA: both super admins and every MeshCentral account (C3).
4. Reinstall this PC and the trader PC with the new key, then `psk-only` (C2).
5. After hours, as admin: Windows Firewall on, then the syslog/trap source limits (C4, C6).
6. Before the department rollout:
   - new signing-key passphrase + offline copy (C9)
   - pinned images (C14)
   - C10 fixed before Phase 3 enforces anything
   - C11–C13 and C20 fixed before the first Linux install
   - the C21 review before agent 0.3.0 (done: section 6.1; fix C21.1 to C21.7 first)

### 6.1 Review of the Phase 3 engine, session relaunch, USB requests and new routes (C21)
Date: 5 Oct 2026. Read-only review of the working tree. Nothing was run, changed or scanned.

Read in full:
- `agent/policy/Orbit-Policy.ps1`, `agent/policy/OrbitPolicy.Common.ps1`, `agent/collectors/policy.ps1`
- `agent/updater/SessionRelaunch.ps1`, with its call sites in `updater.ps1` (`Invoke-OrbitUpdaterRelaunch`) and `Install-Orbit.ps1` (`Invoke-OrbitSessionRelaunchStep`, `Register-OrbitPolicyTask`, `Invoke-OrbitPolicyRestore`, `Invoke-Uninstall`, `Copy-OrbitFiles`)
- `agent/setup/src/Tray/UsbAccess.cs` and the USB parts of `TrayApp.cs`
- `backend/app/routers/restrictions.py`, `restriction_requests.py`, `retention.py`
- `backend/app/restrictions.py`, `restriction_requests.py`, `retention.py`

Already known and not repeated here:
- (a) the temp folder handling in `Push-OrbitInstall.ps1`
- (b) "enforce" with the loosest value removing settings Orbit never set
- (c) `wifi_office_only` cutting off a Wi-Fi-only PC
- (d) unsigned policies (C8)

Short answer:
- **Can a standard Windows user gain rights through the engine, the tasks or the tray?** No path found. Every file or folder that SYSTEM reads or writes is admin-only, and the session relaunch starts only fixed files from `C:\Program Files\Orbit` with the session user's own token.
- **What is weak is the failure behaviour.** Several failure paths leave a PC restricted for good (C21.1 to C21.5), or let a single LAN host stop policy changes from reaching PCs (C21.7).
- **One rights gap on the server:** the `restrictions.assign` right can do what only `restrictions.unlock` and super admins are meant to do (C21.6).

| # | Severity | Status | Problem |
|---|---|---|---|
| C21.1 | **High** | confirmed | Uninstall says "restrictions undone" even when the undo failed, then deletes the before-values |
| C21.2 | Medium | confirmed | The before-values are saved only at the very end of a run; a crash or kill after the first write loses them |
| C21.3 | Medium | confirmed | `sc.exe` / `netsh` calls can hang forever (the timeout never fires), which brings on C21.2 |
| C21.4 | Medium | confirmed | The cached policy never expires: a PC the server answers 403 / 404 for, or can't reach, can't be paused or unlocked |
| C21.5 | Medium | confirmed | Unlocks end on the PC's own clock; a PC with a wrong clock keeps USB open for days |
| C21.6 | Medium | confirmed | `restrictions.assign` is a permanent unlock: "off" exceptions, loose profiles, and RDP hosts of other branches |
| C21.7 | Medium | confirmed | Anyone on the LAN can use up the shared agent rate limit (and any one PC's) before identity is checked |
| C21.8 | Low-Medium | confirmed | The request's user name is self-declared, and the request token is shared by everyone on the PC |
| C21.9 | Low-Medium | confirmed | Two approvers can approve the same request twice (no guard on the state change) |
| C21.10 | Low-Medium | confirmed | The engine fails silently: nothing is stored, and the dashboard keeps showing the old good state |
| C21.11 | Low-Medium | plausible | The policy task keeps running while its own files are being replaced during an upgrade |
| C21.12 | Low | confirmed | "Apply now" reports "ok" when the PC skipped the run because another run held the lock |
| C21.13 | Low | plausible | Sign-in storms on RDP servers: one PowerShell per sign-in and the 12-per-10-minutes fetch limit |
| C21.14 | Low | confirmed | `GET /restrictions/unlocks` cuts the list at 2000 rows before the scope filter |
| C21.15 | Low | confirmed | The server accepts Wi-Fi names the agent refuses (trailing backslash); Unicode controls pass the text check |
| C21.16 | Low | plausible | Program blocking is by file name: a renamed program passes, an unrelated program with the same name is ended |
| C21.17 | Low | plausible | Data kept: the audit log can be cut to 365 days by one super admin; the nightly deletion leaves no audit row |

**C21.1. Uninstall hides a failed undo, then deletes the before-values (High, confirmed)**
- Where:
  - `Install-Orbit.ps1:1005-1022` (`Invoke-OrbitPolicyRestore`)
  - `Install-Orbit.ps1:1230` and `:1247-1252` (`Invoke-Uninstall`)
  - `Orbit-Policy.ps1:721-740` (`Invoke-OrbitRestoreAllRun`) and `:806` (`return 0`)
- What goes wrong:
  - `-RestoreAll` catches every per-setting error (`:725-727`, only logged) and still exits 0.
  - The installer reads exit 0 and logs "every Orbit restriction undone" (`:1017`).
  - It then removes the task, the engine and the whole data folder (`:1231-1252`), including `policy\before.json`.
  - Nothing is left that knows what Orbit changed. A `netsh` or `sc.exe` error, a locked registry value, or the 3-minute timeout (`:1016`) leaves behind:
    - Group Policy registry values (USB, CD, clipboard, downloads)
    - a disabled USBSTOR / ICS service
    - a **Wi-Fi "deny all" filter** that nobody will think to look for
  - On a trader PC this surfaces as "USB / Wi-Fi stopped working after Orbit was removed".
- Fix:
  - Make `-RestoreAll` exit 1 when any record could not be restored.
  - In `Invoke-Uninstall`, when the undo failed, keep `C:\ProgramData\Orbit\policy\before.json` and `Orbit-Policy.ps1`, do not remove the data folder, exit non-zero, and tell the admin. Allow `-Uninstall -Force` only with a written warning.
  - Also handle the same case for a damaged `before.json` (C21.10): the engine refuses to run, so the uninstall cannot undo either.

**C21.2. Before-values are saved only at the end of the run (Medium, confirmed)**
- Where: `Orbit-Policy.ps1:249-256` (a before-record is made in memory, then the value is written) against `:776-781` (`before.json` saved once, at the end; `:796-799` the outer catch returns without saving).
- What goes wrong:
  - The run can end between the first registry / service / netsh write and the final save: power loss, a reboot (the task also starts at boot), the 20-minute task limit (C21.3), `Stop-ScheduledTask`, the uninstaller's `Stop-Process` (`Install-Orbit.ps1:1011-1013`), a full disk, or any exception outside the per-setting try (for example in `Sync-OrbitAppLocker`, `Stop-PolPrograms`, or building the state).
  - The values are changed but not recorded. At the next run `New-PolBeforeRecord` reads the value Orbit itself wrote and stores it as "what the PC had".
  - When the admin later sets the setting to Off, or pauses, or uninstalls, Orbit "restores" its own value. The restriction stays, and no log line says so.
- Fix: write-ahead. Save `before.json` (the existing atomic temp + replace) right after a new before-record is made and before the first write of that slot, and again in a `finally`. The file is small and a run makes at most a few dozen writes.

**C21.3. A hung `sc.exe` or `netsh` blocks the run until the task is killed (Medium, confirmed)**
- Where:
  - `OrbitPolicy.Common.ps1:109-113` (`Invoke-PolExe`): `StandardOutput.ReadToEnd()` comes before `WaitForExit($TimeoutMs)`, so the 30 s timeout never fires while the child holds its pipe open.
  - `:665-667` (`Get-OrbitWlanState`): the same, with 15 s.
- What goes wrong:
  - `netsh wlan ...` is known to hang when the WLAN service is stuck, and `sc.exe` can wait on the service manager.
  - The run then holds `policy.lock` (`Orbit-Policy.ps1:753`) until the task's 20-minute limit kills it. Every other run in that time says "skipped" (`:754`).
  - The kill leaves exactly the state in C21.2.
- Fix: read stdout and stderr with `ReadToEndAsync()`, call `WaitForExit` first, and kill the process on timeout (the code already does this for stderr). Use a 20 s limit for `netsh` and a 30 s limit for `sc.exe`.

**C21.4. A cached policy never expires and can't be changed from the dashboard (Medium, confirmed)**
- Where: `Orbit-Policy.ps1:227-239` (any non-200 answer, or no connection, keeps the cache in force without limit). Server side, `routers/restrictions.py:177-181`.
- What goes wrong:
  - **Pause and unlock don't reach such a PC.** The emergency pause and the unlock live only in the server's answer.
  - A PC that gets 404 `unknown_device` (the device was deleted, its `device_key` changed after a board swap or re-image), 403 `agent_identity_mismatch` (reinstall, trust-on-first-use, C7), or no connection (branch VPN down, this host off) cannot see them.
  - The row on the dashboard may not exist any more, so nobody can unlock it from there.
  - For a trader PC the cost is highest at the moment the exchange line fails and a phone hotspot is the backup (tethering is blocked) or when a pendrive is needed urgently.
- Fix: keep the strict behaviour for short outages, but:
  - show "last successful fetch" on the device page and flag a PC that has not fetched for more than a day
  - on 404 / 403, count the answers and, after N days (for example 7), restore the before-values and report "not managed any more"
  - add a local, admin-only off switch that does not need the server: `Orbit-Policy.ps1 -RestoreAll` run through MeshCentral as SYSTEM already exists, so document it as the break-glass step in the runbook

**C21.5. Unlocks end on the PC clock (Medium, confirmed)**
- Where: `Orbit-Policy.ps1:88` and `:599` (`$script:Now = [datetime]::UtcNow`, the unlock is active while `until > now`), `OrbitPolicy.Common.ps1:256-258` (`generated_at` is read and then not used).
- What goes wrong:
  - The server sends an absolute `until` (at most 4 h by default). A PC whose clock is days behind (dead BIOS battery, a restored VM, a manually changed clock by a local admin) keeps USB open for days.
  - A standard user cannot set the system time, so this is mainly an error case. On this fleet it is a real one: the boards report "Default string" serials, and several PCs are cheap builds.
- Fix: compute the remaining time from the server's clock when the answer arrives (`until - generated_at`), keep an end time based on a monotonic clock (`Stopwatch` / boot time) and the PC clock together, and use the earlier end. Refuse to extend an unlock when the PC clock is more than 10 minutes away from `generated_at`, and report the skew.

**C21.6. `restrictions.assign` is a permanent unlock, and reaches RDP hosts (Medium, confirmed)**
- Where:
  - `routers/restrictions.py:951-990` (`set_exception`)
  - `:582-656` (`set_assignment`), `:605-611` (device level)
  - `app/permissions.py:75-85` (the right names)
- What goes wrong:
  - **An "off" exception is an unlock with no end.** `ExceptionTarget` needs only `restrictions.assign`, the device in the manage scope, step-up and a note of 3 characters.
    - It has no time limit (the unlock path has a 5-minute to 4-hour limit) and no separate right.
    - The same staff user can give a room or device the "IT (open)" profile.
    - So the split `assign` / `unlock`, and the 4-hour limit, can be bypassed by anyone who holds `assign`.
    - Trading rooms are only protected for stricter changes (the change window); loosening is never held back.
  - **Shared servers of other branches.** The rule "default and RDP hosts: super admins" (`:585-587`) applies to the two base targets only.
    - A device-level assignment or exception on an RDP server or shared PC needs only the manage scope of the room it sits in.
    - A branch admin whose scope includes the head-office room with the RDP servers can turn off clipboard, drive and device blocking for every branch working on that server.
    - Audit is written (`restrictions.exception`, `restrictions.assign`), so it is visible afterwards, not prevented.
- Fix:
  - Give exceptions an end time (default 24 h, or the unlock limit) or make "off" / looser exceptions need `restrictions.unlock`.
  - A looser profile than the current one, or any change on `rdp_server` / `shared_pc` devices, needs a super admin (or a second approval).
  - Offer exception and assignment changes on RDP hosts to super admins only, as for the base targets.

**C21.7. Unauthenticated calls can use up the agent rate limits (Medium, confirmed)**
- Where:
  - `routers/restriction_requests.py:111-117` and `:163-165` (`_limit` before the token is checked)
  - `routers/restrictions.py:177-178` (`policy:{device_key}` before the identity is checked)
  - `routers/agent_updates.py:55-59` and `app/agent_updates.py:581-617` (`GLOBAL_LIMIT` 1200 per minute, one counter for all agents)
- What goes wrong:
  - The checks that run before the limiter are only the **format** of the header (a 64-character hex string; any value passes).
  - A device on the LAN (Windows Firewall is off, C4) can send 1200 calls a minute and every PC then gets 429 on policy, update checks and USB requests.
  - Or it can send 12 calls to `/api/agent/policy?device_key=<victim>` in 10 minutes and the victim PC never gets its answer. Device keys are not secret: `usb-status.json` shows each PC's key to every user of that PC.
  - **Unlock and pause are delivered through this fetch**, so the attacker can keep a PC (or all PCs) from receiving them.
  - The agent honours `Retry-After` for up to a day (`Orbit-Policy.ps1:228-231`), though the server sends at most 600 s.
  - The same calls also tell the attacker which device keys exist (404 vs 403) and which request ids exist.
  - The limiter also drops "the oldest half" of its keys when it is full (`agent_updates.py:609-611`), which resets the global counter.
- Fix:
  - Count the global and the per-key limits only after the secret or token has been verified. Keep a separate, small bucket for failed checks, and answer unknown and wrong-token cases the same way.
  - For anything arriving from the VM's NAT address, limit on the verified identity, never on the claimed key.
  - Cap the number of keys per bucket and never drop the global counter.

**C21.8. Request user name is self-declared; the token is shared (Low-Medium, confirmed)**
- Where: `UsbAccess.cs:177-184` (`UserName()`), `:186-194` (body), `routers/restriction_requests.py:49-53` and `:172`, `app/restriction_requests.py:58-80` (one token per device).
- What goes wrong:
  - The token file is readable by every account on the PC. The server cannot tell which Windows user is asking, and it believes the `username` in the body.
  - On an RDP server or a shared PC (many users, one device) anybody can send a request in a colleague's or a manager's name, with any reason. IT approves "Asked on the PC by <name>: <reason>" (`restriction_requests.py:343`).
  - The tray itself is not needed to do this: one HTTPS call with the token is enough.
  - `_clean_text` blocks only ASCII control characters (`software.py:49`). Bidirectional and zero-width characters pass and can change how the name or reason reads on the dashboard and in the Events list.
  - The token cannot be used for anything but asking (bound to one device, SHA-256 stored, previous one also valid), so the damage is a wrong approval, not more rights.
- Fix:
  - Show next to each request whether that user name has an open session on the PC (from `orbit.users` / `orbit.sessions`), and mark it "not signed in" if not.
  - Send the Windows session id from the tray and have the engine write the token and status per session. Alternatively, accept the request only for a user who is signed in, according to the last session data.
  - Strip Unicode format characters (category Cf) in `_clean_text`.

**C21.9. Double approval (Low-Medium, confirmed)**
- Where: `routers/restriction_requests.py:330-371`.
- What goes wrong:
  - `_still_open` reads the state, and the change is written much later, with no row lock and no `WHERE state = 'pending'`.
  - Two approvers who click within the same second each create an unlock and an audit entry. The second overwrites `unlock_id`.
  - The same happens for approve against decline.
  - The same gap exists in `create_usb_request` (the open-request count, `:188-198`), which only lets 1 or 2 extra requests through.
- Fix: update with `UPDATE ... SET state='approved' WHERE id=:id AND state='pending'` and continue only when one row changed, or lock the request row with `SELECT ... FOR UPDATE`.

**C21.10. The engine fails silently (Low-Medium, confirmed)**
- Where: `Orbit-Policy.ps1:769-771` (a damaged `before.json` stops the whole run) and `:796-799` (the outer catch writes only the log and returns 1).
- What goes wrong:
  - `state.json` is not updated, so `orbit.policy` (`collectors/policy.ps1`) keeps reporting the last good state with an old `applied_at` and no error.
  - A PC that cannot apply anything (a damaged `before.json`, a locked data folder, a missing Common file after a bad update) looks compliant until a value drifts.
  - `-RestoreAll` stops at the same check, so the uninstall can't undo either (C21.1).
- Fix:
  - On the outer failure, write the error into `state.json` (a small `last_error` and `last_run_failed_at`) before returning.
  - Make the collector report `error` for every setting when `applied_at` is older than 45 minutes.
  - For a damaged `before.json`, keep a `.bak` copy of the last good file and restore from it automatically.

**C21.11. The policy task keeps running during an upgrade (Low-Medium, plausible)**
- Where: `Install-Orbit.ps1:637-649` (`Copy-OrbitFiles`) against `:992-998` (triggers at start-up, at every sign-in, every 15 minutes; `MultipleInstances Parallel`).
- What goes wrong:
  - Files are removed and copied while a run (SYSTEM) may start. A run that reads the new `Orbit-Policy.ps1` with the old `OrbitPolicy.Common.ps1` (or the other way round) fails early, or, if the before-record format has changed, mis-restores. `Get-OrbitHttpHelperSource` also parses `updater.ps1` while it is being replaced (`:149-157`).
  - The task is disabled only for uninstall (`:1009`).
- Fix: disable the policy task and wait for `policy.lock` (and `guard.lock`) before copying, then enable it after `Register-OrbitPolicyTask`. Write new files to a staging folder and rename.

**C21.12. "Apply now" can report success when nothing ran (Low, confirmed)**
- Where: `Orbit-Policy.ps1:751-755` (a run that finds the lock held returns 0) and `app/restrictions.py:1628-1649` (the job treats a started task as "ok").
- What goes wrong: an approved unlock or a pause is shown as applied, but the PC skipped that run. It gets the change only at the next 15-minute run or sign-in.
- Fix: when the lock is held, write a marker file; the run in progress re-reads the policy after it ends. Or have the job script wait for the task to finish and read `state.json`'s `applied_at` before it reports.

**C21.13. Sign-in storms on RDP servers (Low, plausible)**
- Where: `Install-Orbit.ps1:995` (any user, at sign-in), `routers/restrictions.py:111` (`POLICY_LIMIT` 12 per 10 minutes), `app/restriction_requests.py:58-69` (a new token on every fetch).
- What goes wrong:
  - At the start of the day 20 or more users sign in to one RDP server within minutes. Each sign-in starts a PowerShell process (about a second of CPU, plus the 60 s guard-lock wait loop, `Orbit-Policy.ps1:449-455`).
  - The runs that get the lock each fetch the policy, so the per-device limit of 12 can be hit, the fetch is delayed, and the cached policy stays in force (an unlock is late).
- Fix: do the sign-in run only when the last successful run is older than 2 minutes (read `applied_at` first); the per-device limit stays as it is.

**C21.14. Unlock list is cut before the scope filter (Low, confirmed)**
- Where: `routers/restrictions.py:1041-1049` (`q.limit(2000)`, then a Python filter by scope).
- What goes wrong: once the table holds more than 2000 unlocks, a branch-scoped user's history misses their own older rows, because the newest 2000 of all branches are read first. Only the history view is affected.
- Fix: apply `scope.device_filter()` in the query, as `blocked_activity` and `_scoped` already do.

**C21.15. Validators differ between server and agent (Low, confirmed)**
- Where: `app/restrictions.py:278` and `:307-319` (`clean_ssids`) against `OrbitPolicy.Common.ps1:214-221` (`Test-PolSsid` refuses a name that ends in a backslash).
- What goes wrong:
  - The dashboard accepts such an SSID. The agent refuses the whole `wifi_office_only` entry ("invalid", keeps the last applied state), so the setting stays at its old value with an error that nobody sees on the policy page.
  - The same goes for text fields that use `_clean_text` (see C21.8): the control-character rule is ASCII only.
- Fix: reject a trailing backslash on the server, and keep one shared rule list for both sides (a test that feeds the same strings to both).

**C21.16. Program blocking by file name (Low, plausible)**
- Where: `OrbitPolicy.Common.ps1:62-71` and `:836-849` (rules `*\<name>.exe`); `Orbit-Policy.ps1:410-440` (kill by process name).
- What goes wrong:
  - A renamed copy of AnyDesk or a torrent client is not matched. On Windows Pro, AppLocker policy can be set but is not enforced (AppLocker enforcement needs Enterprise / Education / Server), so there only the guard (up to 3 seconds late) works.
  - The other way round, any program called `deluge`, `vuze`, `dropbox`, `rustdesk` and so on is ended in every session, whatever its path.
  - The effect is limited to one's own processes (no rights are gained), but it should be said to the department heads as a speed bump, not a lock. This is expected for the plan; it is written here so nobody counts on it.
- Fix: also match on the file's signature or the original file name (version resource) in the guard, and show "AppLocker not enforced on this edition" in the device's detail.

**C21.17. Data kept (Low, plausible)**
- Where: `app/retention.py:93` (audit floor 365 days), `routers/retention.py:100-109`, `app/retention.py:316-334`.
- What to know:
  - One super admin (with step-up) can lower the audit log to 365 days. The change is audited, and the entry is itself removed after that period.
  - The nightly run deletes up to 1,000,000 rows per kind and writes no audit row, only `retention.last_run` (overwritten each night) and a log line.
  - For a broking firm check the retention the firm's own audit and exchange rules ask for, and raise the floor if needed.
- Fix: raise the audit floor to the firm's rule (730 days is the default), write one audit row per night with the counts per kind, and keep the audit log's own deletion in a second table or a nightly export.

**Checked and fine (this pass)**
- **Files and folders SYSTEM uses**
  - `C:\ProgramData\Orbit\policy` is made by the engine under the admin-only data folder. Users get only "traverse" on it (`Orbit-Policy.ps1:513-524`, `Install-Orbit.ps1:584-588`).
  - Only `usb-status.json` and `request-token.txt` are readable by Users, and both are written next to the file and swapped in. Their ACL is set on the temp file before the swap and again after (`:526-535`).
  - Nothing in a user-writable place is read, executed or parsed by SYSTEM. `state.json`, `before.json`, `policy.json`, `guard.*`, `applocker.xml`, and the program-guard lock files are all admin-only.
  - The Firefox `no-downloads` folder inherits the admin-only ACL, so Users can't write there. That is the intent.
- **The task**
  - It runs as SYSTEM from `C:\Program Files\Orbit\policy\Orbit-Policy.ps1`, with the path quoted (`Install-Orbit.ps1:990`). The task definition is admin-only.
  - The test switches (`-RegistryRoot`, `-FactsFile`, `-PolicyFile`, `-Offline`, `-NowUtc`) are refused for the real registry unless `-PlanOnly` is used (`Orbit-Policy.ps1:811-814`).
  - The collector takes no parameters from Zabbix, and it ignores `-FactsFile` for HKLM (`policy.ps1:31`).
- **The map**
  - Server answers are checked strictly (known keys, modes, values; Wi-Fi names to 1-32 bytes, no quote or control character; size 256 KB).
  - The server cannot name a registry key, a program or a command; everything is the fixed map in `OrbitPolicy.Common.ps1`.
  - An existing AppLocker allow-list of the PC is never widened (`:364-367`).
- **Fetching the policy:** HTTPS pinned to the Orbit root CA, update identity in the header, no proxy and no redirect, the CA file compared with the pinned thumbprint (`Get-OrbitPolicyAnswer`).
- **Session relaunch**
  - It runs only as SYSTEM and starts only `wscript.exe` + the installed `.vbs`, the installed helper `.ps1` with `-File`, or the installed `tray\Orbit.exe` (`SessionRelaunch.ps1:191-227`, `:266-281`). All are under `C:\Program Files\Orbit` (admin-only).
  - The process is started with the session user's own token (`WTSQueryUserToken`), from `System32`, with that user's environment and no window. It is never SYSTEM in the user's session.
  - It ends only Orbit's own processes, never session 0, only when pid and start time still match, and only after the token test. A copy of the helper elsewhere, `Orbit-Setup.exe` and unrelated programs are not matched.
  - A second helper is blocked by the helper's own mutex; the tray also holds `Local\Orbit.Tray`.
- **The tray's request**
  - The request goes over the pinned HTTPS client only, to the dashboard address from a SYSTEM-written file, and the token is checked as 64 hex characters.
  - The token is not logged and not reported (`Orbit-Policy.ps1:91`; `state.json` has none).
  - The server keeps only the SHA-256 of the newest and the previous token, compares in constant time, and binds the token to the device: PC A cannot ask for PC B (`restriction_requests.py:58-80`).
  - A request needs USB to be enforced (read only, company only or blocked) and not already unlocked. Per device: 3 open requests and 10 per day. The tray cannot unlock anything itself: only an approval through the unlock endpoint can.
- **Routes**
  - Approve, decline and the list use the manage or view scope of the device, the right `restrictions.unlock`, step-up (approve), and write an audit entry for each decision and each refusal (`require_device_control`).
  - The profile, pause, settings and retention routes need a super admin with step-up and write an audit entry with the old and the new values. Request bodies have length limits; no SQL is built from text.
  - `retention`: GET and PATCH are super admin only (PATCH with step-up), values are whole numbers within the limits per kind, unknown kinds are refused, and the change is audited.
- **Nothing found** for: SQL injection, a standard user changing another user's or another branch's PC through these routes, or the tray being sent to a server other than Orbit.
