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
- The installer package `Orbit-Agent-Linux-<version>.tar.gz` (from the dashboard's download, or built with
  `infra/tools/New-OrbitLinuxInstaller.ps1`). Its `bin/` holds `orbit-root-ca.crt` and `orbit-zabbix.psk`; for remote
  control also the MeshCentral agent: open `https://mesh.orbit:8443`, device group **Orbit**, *Add Agent*,
  *Linux / BSD*, and save `meshagents?id=6` as `bin/meshagent` and `meshsettings?id=<group id>` as `bin/meshagent.msh`
  (or just note the group id and use `--mesh-id`).
- Internet for the machine (to get Zabbix Agent 2 from repo.zabbix.com), or the Zabbix package in `bin/packages/`
  (`zabbix-agent2_7.0.*-1+ubuntu22.04_amd64.deb`, `zabbix-agent2-7.0.*.el9.x86_64.rpm`, ...).

## Install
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

What it does, in order (all logged to `/var/log/orbit-install.log`):
1. Checks root, systemd, the distribution and Python 3.6+ (installs `python3` if missing).
2. Installs Zabbix Agent 2 7.0 (from `bin/packages/` if there, else the official Zabbix repository; on RHEL with
   EPEL, EPEL's own zabbix packages are skipped). An agent that is already installed is only configured.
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
7. Self-check: the agent runs, `zabbix_agent2 -t orbit.inventory` gives an inventory, the `zabbix` user reads the same
   device key, nothing listens on TCP 10050, the timer and the Mesh agent run. The last line is
   `=== Orbit install finished OK ===` (warnings above it say what to look at).

Re-running the installer is safe: it changes only what differs and keeps the device key, the update identity and
the PSK. `sudo /opt/orbit/install-orbit-linux.sh --upgrade` keeps the role, server and port set of the first install.

## Check
On the machine:
```bash
systemctl status zabbix-agent2 orbit-root-collect.timer meshagent
tail -n 20 /var/log/orbit-install.log
sudo runuser -u zabbix -- /usr/bin/python3 -I /opt/orbit/collectors/orbit_collect.py orbit.inventory --debug
sudo runuser -u zabbix -- /usr/bin/python3 -I /opt/orbit/collectors/orbit_collect.py orbit.internet.detail
sudo zabbix_agent2 -c /etc/zabbix/zabbix_agent2.conf -t orbit.users
ls -l /var/lib/orbit/root/          # the root data files, refreshed every 5 minutes
cat /var/lib/orbit/agent/errors.log # items that failed, with the reason (normally missing or empty)
```
(RHEL 8: use `/usr/libexec/platform-python` if `/usr/bin/python3` is not installed; the installer wrote the right
path into `/etc/zabbix/zabbix_agent2.d/orbit-linux.conf`.)

On the dashboard: the machine shows up under **Pending** within a few minutes (Zabbix host = the short host name,
metadata `orbit;linux;...`). Approve it and place it in its room. In Zabbix, *Monitoring -> Latest data* shows the
`orbit.*` items with values. In MeshCentral it appears in the **Orbit** group.

## Uninstall
```bash
sudo /opt/orbit/install-orbit-linux.sh --uninstall
```
Removes the root data timer, the MeshCentral agent, the Orbit config, PSK and UserParameters, the `/etc/hosts` line,
`/opt/orbit` and `/var/lib/orbit`. Zabbix Agent 2 itself is removed only if Orbit installed it (with the Zabbix
repository package it added); an agent that was there before gets its own config back from
`zabbix_agent2.conf.orbit-orig`. The install log is kept. `--uninstall --dry-run` shows the steps first.

## What works on Linux, and what doesn't yet
| Works | Not yet (Windows only for now) |
|---|---|
| Up / down, CPU, RAM, network per card, uptime (Zabbix built-in items) | Screenshots (the SYSTEM job is Windows-only) |
| Hardware and OS inventory, disks with SMART health, RAM modules, monitors, printers | Messages to the user's screen |
| All IPs, open ports with process, internet state (same rule as Windows) | Windows-update style patching from the dashboard (Linux shows pending / security update counts only) |
| Logged-in users (ssh, console, desktop) with CPU / RAM / apps per user; RDP-style session list for servers | Software installs and scripts from the dashboard's library (they are PowerShell; MeshCentral's own terminal works) |
| Login history from wtmp, failed logons from btmp / the journal | Restrictions of phase 3 (USB, downloads, copy-paste) |
| Security: pending and security updates, firewall on/off, disk encryption (LUKS), admin accounts (sudo), antivirus if one runs | Signed automatic agent updates (re-run the installer with a new tarball instead) |
| Network discovery from the machine's ARP table | Work hours / app usage (`orbit.activity`), PC events (`orbit.events`), last keyboard / mouse input on servers |
| Remote desktop, terminal and files through MeshCentral | Trading-line checker and outside checker roles |

## Troubleshooting
- **Not in Pending:** `journalctl -u zabbix-agent2 -n 50`. "cannot connect" = the firewall rule or the hosts line
  (`getent hosts orbit`); "PSK" errors = the key or identity differs from Zabbix's auto-registration settings.
- **Items "not supported" in Zabbix:** the template uses a key the agent doesn't allow; see the allow-list in
  `agent/linux/README.md`, "Auto-registration".
- **Serial / RAM / SMART / firewall empty:** the root data is missing or old: `systemctl status orbit-root-collect.service`,
  run `sudo /usr/bin/python3 -I /opt/orbit/collectors/orbit_collect.py --root-refresh --force`. SMART needs the
  `smartmontools` package.
- **Pending updates stay 0 on RHEL:** Orbit reads the package cache only (`dnf -C`); `dnf-makecache.timer` must be on.
