# Orbit — decision log

*Newest first. Each entry records what was decided, why, and what else was considered.*

### 2026-09-25 · Give orbitsvc COM launch rights on VirtualBox (instead of changing the run model)
- **What happened:** VBoxManage under `orbitsvc` (scheduled task, "run whether logged on or not") failed with "Failed to create the VirtualBox object ... E_ACCESSDENIED".
  - The VirtualBox COM AppIDs (VBoxSDS, VBoxSVC) have no own launch permission, so Windows' default applies: Administrators, INTERACTIVE, SYSTEM.
  - A task's batch logon is not INTERACTIVE.
- **What:** `Setup-OrbitHost.ps1` v1.1.0 adds one ACE for `orbitsvc` (local launch and activation; access on VBoxSDS) and keeps the existing entries. `-ComPermissionOnly` applies just this on an already set-up host.
- **Why:** it's the smallest change that keeps the agreed design (hidden account, VM survives RDP logoffs), and it's easy to undo (`-Uninstall` removes the ACE).
- **Alternatives:**
  - Run the VM as `sujeet`: it stops when `sujeet` logs off. Used only as the stop-gap until an admin applies the fix.
  - Give orbitsvc interactive logon: weakens the account and still needs a logged-on session.
  - Add BATCH or Everyone to the machine-wide COM defaults: too broad.
  - VBoxAutostartSvc: needs admin setup too and has known Windows problems.

### 2026-09-25 · orbit-test gets 6 GB RAM, not 8
- **Why:** this PC is also an in-use RDP server and had only ~9.5 GB free. The whole stack used about 1.1 GB in the VM right after the start, and the compose limits are caps.
- **Cost:** with the VM on, host free RAM dropped to about 3 GB. Watch it; stop the test VM when not testing (as planned).

### 2026-09-25 · Configure Zabbix through its API with a script
- **What:** `infra/zabbix/zabbix-api-setup.py` does the template import, host groups, the 4 auto-registration actions, the `orbit-api` user (Admin role, read-only on the Orbit groups) and its token, and replaces the default Admin password. It's safe to re-run.
- **Why:** it's the same steps for orbit-test and orbit-live, with no clicking and no secrets on screen (the output goes into DPAPI files in `E:\Orbit-VM\secrets\`).
- **Admin role, not User role:** the backend also calls `drule.get`/`dhost.get` (network discovery), which need Admin.

### 2026-09-25 · Outside line check from a branch PC, not a cloud server
- **What:** one branch PC checks the 15 head-office static IPs "from outside". It has its own broadband and runs the Orbit agent with an extra collector. There's no cloud VPS.
- **Why:** it's free, adds no outside server to maintain, and the results travel over the normal agent connection. It's not needed for the Phase 1 demo; the firewall already shows line status from inside.
- **Alternative:** a passive Zabbix proxy on a small VPS (about ₹400/month). It stays in `infra/probe/` as an optional fallback.

### 2026-09-25 · Check every script parameter before an admin runs anything
- **What happened:** the first real run of `Setup-OrbitHost.ps1` stopped twice.
  - A user-account description was longer than Windows' 48-character limit.
  - `Set-LocalUser` was given `-UserMayNotChangePassword`, a parameter that only `New-LocalUser` has.
  - The `-DryRun` didn't catch either, because it only prints the steps; the commands inside them never run.
- **What:** `infra/tools/Test-ScriptParameters.ps1` parses every `.ps1` in `infra/` and `agent/` and checks each cmdlet parameter against the real cmdlet, plus the 48-character limit. Run it, and get zero problems, before any script is handed to an admin.
- **Limit:** it catches wrong names, not wrong logic. Steps that need admin rights are only truly tested on the first real run, and every script is written to be safe to re-run.

### 2026-09-25 · 2-step verification: optional, super admins only
- **What:**
  - The Settings card for 2-step verification shows only for super admins, and for anyone who still has it on so they can turn it off.
  - The backend refuses setup and enable for staff.
  - The "Required for admins" text was removed, because it was never enforced. It's now shown as optional.
  - No 2FA code is asked on the password forms.
- **Why:** the user's choice. Staff access is limited by rights and scope, and the dashboard is reachable only from the LAN or VPN.
- **Alternatives:** required for admins, available for everyone, or removed completely.

### 2026-09-25 · PostgreSQL is the reference database for tests
- **What:** the test suite also runs on PostgreSQL 16 (`ORBIT_TEST_DATABASE_URL`). Each test gets its own schema, which is dropped afterwards. SQLite stays the default for quick runs.
  - **Why:** production uses PostgreSQL, and SQLite hid real bugs: it doesn't enforce `VARCHAR` lengths or the `\` LIKE escape.
  - Rejected: truncating all tables between tests (slower, and it leaves sequences and the Alembic state behind), and a separate database per test (much slower to create).
- **Search text is literal:** `%`, `_` and `\` typed in a search box match those characters. They are not wildcards.
- **Input sizes follow the columns:** the API returns 422 for text longer than its column, instead of storing it (SQLite) or failing with a 500 (PostgreSQL).

### 2026-09-25 · Security review: temporary passwords and access rules
- **Temporary passwords:** a password typed by an admin (new account, reset) is temporary. The user must choose a new one at the next sign-in; until then the API allows only `/auth/me`, `/auth/logout` and `/auth/change-password`. The start-up super admin is also flagged, except in demo mode (so previews stay one-click).
  - The new password must differ from the temporary one.
  - Rejected: a per-account "temporary" checkbox. An admin-known password should never stay in use.
- **Scope on writes:** a branch-limited manager can only change what sits in branches fully in their scope. Branches themselves, network scans, and objects with no branch need the "all branches" scope.
  - **Why:** before this, a branch manager could move another branch's room into their own branch and so see its PCs.
- **Step-up passwords share the login lock:** wrong passwords on change-password, 2FA-off and reset-password count as failed logins for that user. A stolen session can't be used to guess the password.
- **2FA codes are single-use** (remembered in memory; a restart forgets them, which only reopens the same 90-second window).
- **Firewall logins follow the address:** changing a firewall's IP without re-entering its logins deletes the saved ones, so they can't be redirected to another machine. Loopback and link-local addresses are refused.
- **CSRF:** SameSite=Strict cookies, plus an Origin check on every write and JSON-only bodies. The Origin must match the address the browser used (`https://orbit:8443`, `https://<host-ip>:8443`, the Vite proxy), or `ORBIT_ALLOWED_ORIGINS`. Needed because mesh.orbit, zabbix.orbit and n8n.orbit count as the same "site" as orbit.
- **Headers:** the API sends nosniff, `X-Frame-Options: DENY`, no-referrer, no-store and a deny-all CSP. Caddy sends a strict CSP for the dashboard. The theme script moved from inline to `/theme-init.js` so no inline script is allowed.
- **Prod start-up:** Orbit refuses to start with `ORBIT_ENV=prod` and a default or short (<32 characters) `ORBIT_SECRET_KEY`, because anyone who knows the key can forge an admin session. The API docs are off in prod.
- **Not done (known limits):** with VirtualBox NAT, every client reaches the VM from one address, so the lockout is effectively per username and audit IPs all show the NAT address. A per-IP lockout was not added, because it would lock out the whole office. Sessions have a fixed 12-hour life with no idle timeout.

### 2026-09-25 · How a PC finds and registers with Orbit behind NAT
- **Server address:** the installer tries the candidates `192.168.5.67` and `192.168.72.67`, with those on the PC's own subnet first. The first that answers on the Zabbix port wins. It writes one tagged hosts line: `<IP> orbit mesh.orbit zabbix.orbit n8n.orbit  # orbit-agent`.
- **ServerActive:** `orbit:10051` (Alt port set: `orbit:20051`), with one entry only.
  - Both host IPs lead to the same VM.
  - Using the name means a move to the Xeon is only a hosts change.
  - Rejected: a `;` failover list of IPs, which adds nothing for a single VM, and raw IPs, which would need a reinstall on a move.
- **HostMetadata:** `orbit;<role>;key=<device_key>`, where `device_key` comes from `inventory.ps1`. It replaces the earlier `serial=<BIOS serial>` idea, because the BIOS serial is often a placeholder. The auto-registration actions still match `orbit;<role>`.
- **HostInterface:** the PC's own IPv4 that routes to the chosen Orbit IP, fixed at install time. The backend takes live IPs from `orbit.ips`, so a DHCP change only makes the Zabbix interface stale.
- **Template follows the collectors and backend:**
  - `orbit.internet` is a plain Character value, not JSON.
  - `orbit.sessions` is a bare JSON array.
  - Items carry their own timeouts, because in Zabbix 7.0 the server's 3s default would otherwise apply.
- **MSI trust:** the Zabbix MSI must have a valid Authenticode signature from Zabbix SIA. On a PC that can't build the chain (offline), the signer name must still be Zabbix SIA and the SHA256 must be a known release.
- **Root CA:** imported into LocalMachine\Root from `bin\orbit-root-ca.crt`. Uninstall removes it only if the installer added it.

### 2026-09-25 · Two password forms, both equally strict
- **What:** "Change password" (Settings) is for yourself. "Reset password" (Staff) is for another person who forgot theirs.
  - Both need the acting person's password, plus a confirm field.
  - No 2FA code is asked on these forms; the user decided it isn't needed.
  - Both log the target out of other sessions.
  - Reset can't be used on your own account.
- **Why:** reset used to need nothing but a new password. That let an unattended admin session take over any account, including the other super admin's.
- **Alternative:** a single form. It was rejected because admins still need a way to help staff who forgot their password.
- **Later (small):** make a reset password temporary, so the user must change it on the next login. This needs a DB column, which will be added after the current migrations land.

### 2026-09-25 · Orbit uses host port 8443, not 443
- **Why:** IIS on the host PC already serves RD Web Access and RD Gateway on port 443 (`/RDWEB`, `/RPC`). Staff may depend on it, so it must not be touched.
- **What:** VirtualBox forwards host 8443 to the VM's 443. The test VM uses 9443. The dashboard is at `https://orbit:8443`.

### 2026-09-25 · English everywhere
- **What:** all product text, docs and commits are in plain English. Chat is in English too.
- **Why:** the user asked for it.

### 2026-09-25 · Device identity is `device_key`
- **What:** `device_key` is the first real value of: BIOS serial → system UUID → baseboard serial → first physical NIC MAC.
- **Why:** the host PC's Gigabyte board reports its BIOS serial as "Default string", so the BIOS serial alone isn't unique.

### 2026-09-25 · VirtualBox instead of Hyper-V
- **Why:** on Server 2022 with a hybrid P/E-core CPU, many people report the host won't boot after Hyper-V is enabled. Recovery needs someone at the console, and this PC is a shared RDP server.
- **Constraints from the user:** no BIOS changes and minimal admin use.
- **What:** VirtualBox installs without a reboot and without network drivers. The VM uses NAT with port forwarding. It runs as a hidden `orbitsvc` account, so a user logging off can't stop it.
- **Alternatives:**
  - Hyper-V: boot risk.
  - WSL2: uses the same hypervisor.
  - Native Windows stack with no Zabbix: kept as plan B, about +1–2 weeks.

### 2026-09-25 · Run Orbit on this PC for now
- **What:** the host is `WIN-OBU4J742GQC` (i5-14600K, 32 GB).
- **Why:** the user chose this. It moves to the Xeon server if it gets slow; Zabbix will show when.
- **Known risk:** the i5-14600K is on Intel's instability list (microcode 0x11D, and the fix needs a BIOS update, which isn't allowed). Mitigations: nightly VM backups, and watching the host for errors.

### 2026-09-24 · Build on free tools, with a custom dashboard on top
- **What:** Zabbix for monitoring, MeshCentral for remote control, and the Orbit app as the single screen.
- **Why:** these are proven and free, and only the dashboard is custom work. Zabbix and MeshCentral also work on their own as a fallback.

### 2026-09-24 · Phase-wise delivery with a demo after each phase
- **Why:** it's safer to commit to management this way than to promise one big deadline.

### 2026-09-24 · n8n only for automations (phase 5)
- **Why:** alerts, reports and backups are easy to change there. Core control stays in Orbit, so Orbit keeps working if n8n is down.
