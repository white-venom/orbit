# 08: Agent on Linux PCs and servers

Goal: a Linux PC or server appears in the **Pending** list on the dashboard, gets approved, and shows its data
(up/down, CPU / RAM / network, hardware, IPs, software, open ports, internet state, logged-in users, login history,
updates and security state), and can be opened remotely through MeshCentral.

Supported: Ubuntu 18.04 or newer, Debian 10 or newer, RHEL / Rocky / AlmaLinux / Oracle Linux 8 or newer
(x86-64; ARM64 works where Zabbix ships packages). The machine needs systemd and root (sudo) once.
How the agent works, what it reads and the JSON it sends: `agent/linux/README.md`.

## Have this ready first
- Step `03` is complete, plus the Linux parts on the server: the **Orbit Linux** template is imported and the
  auto-registration action for metadata `orbit;linux` exists (the Windows actions don't catch Linux hosts).
- The firewall allow rule exists (step `04`) if the machine is on another routed subnet: TCP 10051 and 8443 to
  192.168.5.67. Machines on 192.168.72.x reach 192.168.72.67 directly.
- The installer package `Orbit-Agent-Linux-<version>.tar.gz` on the Orbit server (built and uploaded with
  `infra/tools/New-OrbitLinuxInstaller.ps1 -Upload`): Orbit Linux Setup downloads it from there; for the manual way,
  get it from the dashboard's download. Its `bin/` holds `orbit-root-ca.crt` and `orbit-zabbix.psk`; for remote
  control also the MeshCentral agent: open `https://mesh.orbit:8443`, device group **Orbit**, *Add Agent*,
  *Linux / BSD*, and save `meshagents?id=6` as `bin/meshagent` and `meshsettings?id=<group id>` as `bin/meshagent.msh`
  (or just note the group id and use `--mesh-id`).
- Internet for the machine (to get Zabbix Agent 2 from repo.zabbix.com), or the Zabbix package in `bin/packages/`
  (`zabbix-agent2_7.0.*-1+ubuntu22.04_amd64.deb`, `zabbix-agent2-7.0.*.el9.x86_64.rpm`, ...).

## Install with Orbit Linux Setup (the easy way)
The Linux counterpart of Orbit Setup.exe: one Python file, `agent/linux/orbit-linux-setup.py`, Python 3.6+ standard
library only. It holds **no secrets** (only the public Orbit root CA), so it is on the public download page; the
Linux agent tarball, which carries the Zabbix key, only ever comes from the Orbit server in the office, after the
questions. On the Linux machine, as a user who may use sudo:
```bash
curl -fsSLO https://orbitsetup.vercel.app/orbit-linux-setup.py && sudo python3 orbit-linux-setup.py
```
(A machine without internet: the Orbit server serves the same script with its own root CA filled in, taken from the
newest Linux tarball, at `https://orbit:8443/api/setup/orbit-linux-setup.py`, e.g.
`curl -fsSLO --cacert orbit-root-ca.crt --resolve orbit:8443:192.168.5.67 https://orbit:8443/api/setup/orbit-linux-setup.py`,
or copy the file over with scp. RHEL 8 without `python3`: `sudo /usr/libexec/platform-python orbit-linux-setup.py`.)

What it does (the same steps as the Windows Setup; log `/var/log/orbit-setup.log`, root only):
1. Refuses to run without root (`sudo`), and a second copy at the same time.
2. Finds Orbit: the name `orbit` (when the machine already knows it), then `192.168.5.67` and `192.168.72.67` (the one
   on the machine's own network first), or only `--server ADDRESS`. Every call is HTTPS with the TLS name `orbit`,
   and the server certificate must come from the built-in Orbit root CA. No proxy, no redirects. Nothing found:
   "Orbit was not found. Connect this computer to the office network, ...".
3. Asks for the install code, **only when the Orbit server wants one** (`code_required` in `GET /api/setup/info`;
   with the install code switch off it asks nothing) and shows the code's label and expiry.
4. Branch and room (numbered menus; the code's branch / room is suggested), a name (default: the host name), the user
   and the department (both optional).
5. Shows the consent text from the Orbit server and asks the user's name to agree (Enter stops; nothing installed).
6. Downloads `Orbit-Agent-Linux-<version>.tar.gz` (`GET /api/setup/package?os=linux`) and checks its size and SHA-256
   against what `/api/setup/info` named (`package_linux`), unpacks it into a new folder only root can open (every
   entry checked first: only `Orbit-Agent-Linux-<version>/`, plain files and folders, no links or `..`), runs its
   `install-orbit-linux.sh --server <the Orbit IP>` (`--port-set alt` for the test server's 9443) and shows its
   output. **The folder is always deleted afterwards**, also on errors and Ctrl+C (it holds the Zabbix key).
7. Reads the machine's `device_key` (`/var/lib/orbit/installed.json`) and Orbit identity (`/var/lib/orbit/update-id`,
   root only, never logged) and sends the details with `POST /api/setup/enroll` (`Authorization: Orbit-Agent <id>`),
   like the Windows Setup. Last line: "This PC now waits on Pending in Orbit; IT approves it there."

Options for IT (`python3 orbit-linux-setup.py --help`):
```bash
sudo python3 orbit-linux-setup.py --quiet --branch HO --room "Server room" --alias "Build server" \
     --agree-name "IT team" [--code K7P-4QX-M2] [--user NAME] [--department NAME] [--asset-tag TAG] [--notes TEXT] \
     [--server 192.168.72.67] [--dry-run]
```
- `--quiet` asks nothing: it needs `--branch`, `--room` (id, code or name) and `--agree-name`, plus `--code` when the
  Orbit server asks for a code.
- `--dry-run` checks the server, the code and the answers, and shows what it would do; it downloads, installs and
  sends nothing (runs without root too).
- `--ca FILE` trusts that root CA instead of the built-in one (a copy straight from the repo has none built in:
  the publish step and the Orbit server fill it in).
- Exit codes: 0 done, 1 failed, 2 bad arguments, 3 Orbit not found, 4 code refused, 5 not root, 6 install failed,
  7 installed but the details were not sent, 8 another Setup is running.

The manual way below stays for machines without the office network at install time, or for scripting with the
tarball itself.

## Install by hand (the tarball)
Copy the tarball to the machine (scp, USB stick, or a download link), then as root:
```bash
tar xzf Orbit-Agent-Linux-0.1.0.tar.gz
cd Orbit-Agent-Linux-0.1.0
sudo ./install-orbit-linux.sh --dry-run      # optional: shows every step, changes nothing
sudo ./install-orbit-linux.sh
```
Useful options:
- `--server 192.168.72.67` - other candidates for the Orbit host (default `192.168.5.67,192.168.72.67`; the one on
  the machine's own network is tried first).
- `--role server` or `--role pc` - the guess is: a desktop login screen or a laptop = `pc`, else `server`.
- `--mesh-id <group id>` - download the MeshCentral agent from `https://mesh.orbit:8443` (only the Orbit root CA is
  trusted for it). `--skip-mesh` leaves it out.
- `--port-set alt` - the test VM's ports (20051 / 9443).

What it does, in order (all logged to `/var/log/orbit/install.log`):
1. Checks root, systemd, the distribution and Python 3.6+ (installs `python3` if missing). It refuses a package
   folder that other users can change, and runs from a root-only copy of it (`/var/tmp/orbit-install.*`).
2. Installs Zabbix Agent 2 7.0 (from `bin/packages/` if there, else the official Zabbix repository; on RHEL with
   EPEL, EPEL's own zabbix packages are skipped). An agent that is already installed is only configured. Packages
   are checked like the distribution's own: the repository trusts only Zabbix's signing key, which ships in the
   tarball with its fingerprint pinned in the installer; a package from `bin/packages/` must match the tarball's
   `SHA256SUMS`, and an `.rpm` must also carry that key's signature.
3. Picks the Orbit server (TCP test on 10051, 1.5 s each) and writes **one** `/etc/hosts` line
   `<IP> orbit mesh.orbit zabbix.orbit n8n.orbit # orbit-agent`. When cloud-init rewrites `/etc/hosts` at boot
   (`manage_etc_hosts`), the line also goes into its template.
4. Copies the program to `/opt/orbit`, creates `/var/lib/orbit` and the random update identity, and starts the
   **root data timer** `orbit-root-collect.timer` (reads, as root, what the agent's own user can't: serials, RAM
   modules, SMART, firewall rules, failed logons, pending updates; every 5 minutes).
5. Computes the device key (BIOS serial -> system UUID -> board serial -> MAC, as on Windows) and writes
   `/etc/zabbix/zabbix_agent2.conf`: `ServerActive=orbit:10051`, `HostMetadata=orbit;linux;<role>;key=<key>`,
   `HostInterface=<this machine's IP towards Orbit>`, no listening port (`Server=` empty), the allow-list of item keys,
   and the PSK from `bin/orbit-zabbix.psk` (`/etc/zabbix/orbit-zabbix.psk`, root:zabbix 0640). The package's own config
   is kept once as `zabbix_agent2.conf.orbit-orig`. Restarts the agent.
6. Installs the MeshCentral agent (`meshagent -fullinstall`), or prints the manual steps when the package has none.
7. Self-check: the agent runs, `zabbix_agent2 -t orbit.inventory` (as the `zabbix` user) gives an inventory, the
   `zabbix` user reads the same device key, nothing listens on TCP 10050, the timer and the Mesh agent run. The last
   line is `=== Orbit install finished OK ===` (warnings above it say what to look at). After a good install it
   deletes `bin/orbit-zabbix.psk` and `bin/meshagent.msh` from the unpacked folder; delete the tarball too.

Re-running the installer is safe: it changes only what differs and keeps the device key, the update identity and
the PSK. `sudo /opt/orbit/install-orbit-linux.sh --upgrade` keeps the role, server and port set of the first install.

## Check
On the machine:
```bash
systemctl status zabbix-agent2 orbit-root-collect.timer meshagent orbit-live
sudo tail -n 20 /var/log/orbit/install.log
sudo tail -n 20 /var/log/orbit/live.log   # Orbit Live: instant updates, details at registration, copy records
sudo runuser -u zabbix -- /usr/bin/python3 -I /opt/orbit/collectors/orbit_collect.py orbit.inventory --debug
sudo runuser -u zabbix -- /usr/bin/python3 -I /opt/orbit/collectors/orbit_collect.py orbit.internet.detail
sudo runuser -u zabbix -- zabbix_agent2 -c /etc/zabbix/zabbix_agent2.conf -t orbit.users   # never as root itself
ls -l /var/lib/orbit/root/          # the root data files, refreshed every 5 minutes
cat /var/lib/orbit/agent/errors.log # items that failed, with the reason (normally missing or empty)
```
(RHEL 8: use `/usr/libexec/platform-python` if `/usr/bin/python3` is not installed; the installer wrote the right
path into `/etc/zabbix/zabbix_agent2.d/orbit-linux.conf`.)

On the dashboard: the machine shows up under **Pending** within a few minutes (Zabbix host = the short host name,
metadata `orbit;linux;...`); installed with Orbit Linux Setup, within seconds with its details (Orbit Live sends them,
`../live-updates.md` "Details at registration"). Approve it and place it in its room. In Zabbix, *Monitoring -> Latest data* shows the
`orbit.*` items with values. In MeshCentral it appears in the **Orbit** group.

## Uninstall
```bash
sudo /opt/orbit/install-orbit-linux.sh --uninstall
```
Removes the root data timer, Orbit Live (`orbit-live.service`) and the copy recorder's autostart entry, the MeshCentral
agent (only when Orbit installed it), the Orbit config, PSK and
UserParameters, the `/etc/hosts` line, `/opt/orbit` and `/var/lib/orbit`. Zabbix Agent 2 itself is removed only if
Orbit installed it (with the Zabbix repository definition it added); an agent that was there before gets its own
config back from `zabbix_agent2.conf.orbit-orig`. The install log is kept. `--uninstall --dry-run` shows the steps first.

## What works on Linux, and what doesn't yet
| Works | Not yet (Windows only for now) |
|---|---|
| Up / down, CPU, RAM, network per card, uptime (Zabbix built-in items) | Screenshots (the SYSTEM job is Windows-only) |
| Hardware and OS inventory, disks with SMART health, RAM modules, monitors, printers | Messages to the user's screen |
| All IPs, open ports with process, internet state (same rule as Windows) | Windows-update style patching from the dashboard (Linux shows pending / security update counts only) |
| Logged-in users (ssh, console, desktop) with CPU / RAM / apps per user; RDP-style session list for servers | Software installs and scripts from the dashboard's library (they are PowerShell; MeshCentral's own terminal works) |
| Login history from wtmp, failed logons from btmp / the journal | Restrictions of phase 3 (USB, downloads, copy-paste) |
| Security: pending and security updates, firewall on/off, disk encryption (LUKS), admin accounts (sudo), antivirus if one runs | Agents without the updater: re-run the installer with a new tarball (newer agents update themselves: `07-agent-updates.md` → "Linux updates") |
| Network discovery from the machine's ARP table | Work hours / app usage (`orbit.activity`), PC events (`orbit.events`), last keyboard / mouse input on servers |
| Remote desktop, terminal and files through MeshCentral | Trading-line checker and outside checker roles |
| Instant updates (sign-ins, USB, in use / away) and details at registration: `orbit-live.service` | Lock / unlock events |
| Copy-paste report in X11 desktop sessions (Wayland: one "Not supported" row per session) | Files copied to USB drives (copy report) |

## Troubleshooting
- **Not in Pending:** `journalctl -u zabbix-agent2 -n 50`. "cannot connect" = the firewall rule or the hosts line
  (`getent hosts orbit`); "PSK" errors = the key or identity differs from Zabbix's auto-registration settings.
- **Items "not supported" in Zabbix:** the template uses a key the agent doesn't allow; see the allow-list in
  `agent/linux/README.md`, "Auto-registration".
- **Serial / RAM / SMART / firewall empty:** the root data is missing or old: `systemctl status orbit-root-collect.service`,
  run `sudo /usr/bin/python3 -I /opt/orbit/collectors/orbit_collect.py --root-refresh --force`. SMART needs the
  `smartmontools` package.
- **Pending updates stay 0 on RHEL:** Orbit reads the package cache only (`dnf -C`); `dnf-makecache.timer` must be on.
