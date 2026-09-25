# Orbit — decision log

*Newest first. Each entry records what was decided, why, and what else was considered.*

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
