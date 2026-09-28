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
- The dashboard is mostly in good shape. A lockout problem is fixed. One High item is left: a fake agent could take over a device's record (D1).
- Two problems made PCs weaker after installing Orbit. Both are fixed in the code, and they reach the PCs with the next agent update:
  - any local user could read files as SYSTEM
  - every PC trusted Orbit's certificate authority for all websites
- Two network items are still open (MeshCentral man-in-the-middle and unencrypted Zabbix traffic). Both have a plan below.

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
| D1 | **A fake agent can take over a device's record.** Orbit matches agents by `device_key` (BIOS serial / UUID / MAC), and staff can see the serial. A LAN device that registers in Zabbix with the same key is linked to the existing device, even an approved RDP server. Its IPs replace the real ones, so "Open RDP" leads to the attacker's PC. In phase 2 its MeshCentral link would be replaced too. | High | 1) Zabbix PSK (see 2, "Zabbix encryption") stops unknown devices from registering. 2) In `sync_hosts` (`backend/app/providers/zabbix.py`), never move an **approved** device to a second Zabbix host while the first one is still reporting. Raise a "duplicate device" event for an admin instead, and never overwrite its MeshCentral link automatically. |
| D2 | One super admin can deactivate, demote or reset the password of the other, without typing their own password | Medium | Ask for your own password for these actions on a super admin, and raise an event. Turn on 2-step verification for both super admins (`BEFORE-ROLLOUT.md` row 3). |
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
| N1 | **MeshCentral agents don't check the server's certificate** (`ignoreAgentHashCheck: true` in `infra/meshcentral/config.json`). It was set because Caddy's certificate changes every few hours. But it means a skilled attacker on the same LAN segment (ARP spoofing) could sit between the PCs and MeshCentral and send the agents commands, which run as SYSTEM. MeshCentral's author calls this setting unsafe for exactly this reason ([MeshCentral issue #1662](https://github.com/Ylianst/MeshCentral/issues/1662)). | High | **A (recommended):** give `mesh.orbit` a long-lived certificate of its own (for example 2 years, signed by the Orbit root CA), let MeshCentral read it (`certUrl`, with a Docker network alias `mesh.orbit` on Caddy), and set `ignoreAgentHashCheck` back to false. Agents need no reinstall: they trust the server's identity key, not the certificate. Test on `orbit-test` with 1–2 agents first. **B:** a separate agent port where MeshCentral does its own TLS (one more port forward and firewall rule, and the agents must move). |
| N2 | Zabbix agent traffic is unencrypted until the PSK steps above are done | High | The PSK steps above |
| N3 | The **Zabbix and MeshCentral login pages** can be reached from every LAN device. A MeshCentral admin login controls every PC. | Medium | Turn on 2-step verification for every MeshCentral admin account now. Later, force it in the config (`passwordRequirements.force2factor`). Keep Zabbix `Admin` for setup only. Optional: an extra password (basic auth) in Caddy on `zabbix.orbit` (the setup scripts would need it too). |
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
| P1 | MeshCentral man-in-the-middle (N1) | High | See N1 |
| P2 | MeshCentral gives full remote control of every PC as SYSTEM. That is its job, so its admin login is the key to the office. | Medium | Few MeshCentral accounts, 2-step verification on all (N3), strong passwords |
| P3 | If staff are local admins on their PCs, they can read the Zabbix key, stop the agents or uninstall them | Medium | Remove local admin rights from staff (already an open question for phase 3) |
| P4 | `MeshInstallUrl` (download the MeshCentral agent during install) needs the CA to be trusted on that PC | Low | Use the bundled `bin\meshagent64-Orbit.exe` (the default in the installer zip) |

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
6. **MeshCentral:** turn on 2-step verification for its admin accounts today. Plan N1 option A as its own task on `orbit-test`.
