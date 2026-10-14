# Orbit Linux agent (version in `VERSION`, 0.1.0)

The Linux counterpart of the Windows agent (`../README.md`), for Linux PCs and servers in the office
(Ubuntu 18.04+, Debian 10+, RHEL / Rocky / AlmaLinux / Oracle Linux 8+). It installs:
- **Zabbix Agent 2 (7.0 LTS)**, active checks only: it connects out to Orbit on TCP 10051 and listens on no port.
- **The Orbit collectors**: one Python program, `collectors/orbit_collect.py`, standard library only (Python 3.6+,
  so RHEL 8's `platform-python` works). The item keys and JSON shapes are those of the Windows agent
  (`../../docs/zabbix-items.md`); the Linux differences are listed below.
- **The root data timer** `orbit-root-collect.timer`: reads, as root, the few things the `zabbix` user can't.
- **The MeshCentral agent** for remote desktop / terminal / files (when the package carries it or `--mesh-id` is given).
- The `/etc/hosts` line `<IP> orbit mesh.orbit zabbix.orbit n8n.orbit # orbit-agent`, as on Windows.

Install, check and remove: `../../docs/setup/08-linux-agent.md`. The easy way is **Orbit Linux Setup**
(`orbit-linux-setup.py`, below), the Linux counterpart of Orbit Setup.exe.

## Files
| Path | What it is |
|---|---|
| `orbit-linux-setup.py` | **Orbit Linux Setup**: the public setup script (`sudo python3 orbit-linux-setup.py`). No secrets, only the Orbit root CA (placeholder `{{ORBIT_ROOT_CA}}` here; filled in by `Publish-OrbitSetupSite.ps1` and by the Orbit server). Finds Orbit over pinned HTTPS, asks the install code only when the server wants one, branch / room / name / consent, downloads this tarball from the server (`/api/setup/package?os=linux`, SHA-256 checked), runs `install-orbit-linux.sh`, then enrolls with the update identity. Log `/var/log/orbit-setup.log` |
| `install-orbit-linux.sh` | The installer (bash, run as root): install / re-run, `--upgrade`, `--uninstall`, `--dry-run`. Runs from a root-only copy of the package (`/var/tmp/orbit-install.*`, 0700) and refuses a package folder other users can change. Log: `/var/log/orbit/install.log` |
| `orbit_setup.py` | The installer's helpers (server choice, hosts file, config rendering, PSK check, state file, downloads). In Python so the unit tests cover them |
| `collectors/orbit_collect.py` | All items (`orbit_collect.py <key>`) and the root data refresh (`--root-refresh`), `--device-key`, `--role` |
| `zabbix/zabbix_agent2.conf.template` | The agent config (same hardening as Windows: `Server=` empty, allow-list ending in `DenyKey=*`, PSK, persistent buffer) |
| `zabbix/zabbix_agent2.d/orbit-linux.conf` | The `UserParameter` lines (`{{PYTHON}}` is filled in) |
| `systemd/orbit-root-collect.service`, `.timer` | The root data job, every 5 minutes |
| `updater/orbit_updater.py` | The signed updater (root, standard library only): asks Orbit every 15 minutes (`systemd/orbit-agent-update.service`, `.timer`), checks the RSA signature with `/opt/orbit/update-pubkey.txt` (the Windows key, shipped as `bin/update-pubkey.txt`), the package and file hashes, runs the package's `install-orbit-linux.sh --upgrade` and puts the previous agent back when the new one fails its first run. Log `/var/log/orbit/update.log`; guide `../../docs/setup/07-agent-updates.md` ("Linux updates") |
| `updater/orbit_live.py` | **Orbit Live** (root, `systemd/orbit-live.service`): pushes sign-ins, USB devices and in use / away to Orbit at once, the machine's details right after the install and after Orbit Linux Setup (`/var/lib/orbit/enrolled-at`), and the copy records of the desktop sessions; the same push, identity and limits as Windows (`../../docs/live-updates.md`, "Linux"). Log `/var/log/orbit/live.log` |
| `clip/orbit_clip.py`, `clip/orbit-clip.desktop` | The copy recorder of each desktop session (X11 only; started by `/etc/xdg/autostart/orbit-clip.desktop` as the user): metadata of each copy to Orbit Live over `/run/orbit/clip.sock`; a Wayland session is reported as "not supported" (`../../docs/clipboard-report.md`, "Linux") |
| `tests/` | `python -m unittest discover -s agent/linux/tests` (runs on Windows too), sample outputs in `tests/samples/` |

## Package layout (`Orbit-Agent-Linux-<version>.tar.gz`)
Built by `infra/tools/New-OrbitLinuxInstaller.ps1` (the server-side work). The tarball is this folder without
`tests/`, plus `bin/`:
```
Orbit-Agent-Linux-0.1.0/
  install-orbit-linux.sh        (mode 0755, LF line endings)
  orbit_setup.py
  orbit-linux-setup.py          Orbit Linux Setup with its CA placeholder: the Orbit server serves it from here, with
                                bin/orbit-root-ca.crt filled in, at /api/setup/orbit-linux-setup.py (never the key)
  VERSION
  README.md
  collectors/orbit_collect.py
  zabbix/zabbix_agent2.conf.template
  zabbix/zabbix_agent2.d/orbit-linux.conf
  zabbix/zabbix-repo-key-B5333005.asc   Zabbix's repository key (= repo.zabbix.com/RPM-GPG-KEY-ZABBIX-B5333005);
                                the installer accepts it only with the fingerprint pinned in install-orbit-linux.sh
  systemd/orbit-root-collect.service
  systemd/orbit-root-collect.timer
  install-orbit-linux.settings  (optional: ORBIT_SERVER=, PORT_SET=, ROLE=, MESH_ID=, PSK_IDENTITY=)
  bin/
    orbit-root-ca.crt           Caddy's root CA (/opt/orbit/orbit-root-ca.crt in the VM): pins mesh.orbit downloads
    orbit-zabbix.psk            the Zabbix PSK (hex). Never in git; the tarball is as secret as the Windows zip
    packages/                   optional, for machines without internet:
      zabbix-agent2_7.0.<n>-1+ubuntu22.04_amd64.deb   (one per distro/version: +ubuntu24.04, +debian12, ...)
      zabbix-agent2-7.0.<n>-release1.el9.x86_64.rpm   (and .el8)
      SHA256SUMS                written by New-OrbitLinuxInstaller.ps1; a package not listed (or changed) is refused
    meshagent                   optional: MeshCentral "meshagents?id=6" (Linux x86-64; meshagent-aarch64 for ARM64)
    meshagent.msh               optional: MeshCentral "meshsettings?id=<group id>" of the Orbit device group
```
Without `bin/packages/` the installer adds the official repository itself (`repo.zabbix.com/zabbix/7.0/...`):
`/etc/apt/sources.list.d/orbit-zabbix.list` with `signed-by=/etc/apt/keyrings/orbit-zabbix.gpg`, or
`/etc/yum.repos.d/orbit-zabbix.repo` with `gpgcheck=1` (Zabbix doesn't sign its rpm repository metadata, so
`repo_gpgcheck=0`). Both trust only the shipped key, after its fingerprint matched the pinned one; no
`zabbix-release` package is downloaded. A Zabbix 7.0 repository the machine already has is used as it is. A package
from `bin/packages/` must match `SHA256SUMS`, and an `.rpm` must also pass `rpm -K` against a database holding only
the pinned key (security review C12).
Without `bin/meshagent` it downloads the agent from `https://mesh.orbit:<port>/meshagents?id=<arch>` and
`/meshsettings?id=<group id>` when `--mesh-id` is given, trusting only `bin/orbit-root-ca.crt`; otherwise it prints
the manual steps. The tar must keep the exec bit of `install-orbit-linux.sh` and LF line endings (`git` on Windows
may convert them: build the tarball from the files as committed, `.gitattributes` `*.sh text eol=lf` is advised).

## Orbit Linux Setup (`orbit-linux-setup.py`)
The public setup script, like Orbit Setup.exe (`../setup/README.md`): one file, Python 3.6+ standard library only, run
as `sudo python3 orbit-linux-setup.py` (it refuses without root). It holds **no secrets**: only the Orbit root CA
certificate, which `infra/tools/Publish-OrbitSetupSite.ps1` fills in from `agent/installer/bin/orbit-root-ca.crt` (the
same CA as the EXE; the publish refuses a different one or anything that looks like a key) and the Orbit server fills
in from `bin/orbit-root-ca.crt` of the newest tarball. The tarball itself (with the Zabbix key) is never public.
1. Finds Orbit: `orbit` (if the name resolves, not to 127.x), `192.168.5.67`, `192.168.72.67` (own network first), or
   only `--server`. `GET /api/health`, all candidates at once. HTTPS always with the TLS name `orbit`, verified
   against the built-in CA only (TLS 1.2+), no proxy, no redirects.
2. `GET /api/setup/info` without a code: `code_required` false (the server's install code switch is off) = no code
   question; true, missing, a 403 `code_required` or an older server's 422 = ask for the code (3 tries; `--code`).
3. Branch / room menus (id, code or name with `--branch` / `--room`), name (default: the host name), user, department.
4. The consent text from the server; the user's name to agree (`--agree-name`).
5. `GET /api/setup/package?os=linux[&code=]` into a fresh `mkdtemp` folder (0700), size + SHA-256 = `package_linux`
   of the info; safe unpack (only `Orbit-Agent-Linux-<version>/`, plain files and folders, no links, `..` or absolute
   names, at most 5000 entries / 400 MB); `bash install-orbit-linux.sh --server <IP> [--port-set alt]` (30 minutes at
   most), success = exit 0 and `=== Orbit install finished OK ===`. The folder is deleted in a `finally` (also on
   SIGTERM / SIGHUP / Ctrl+C); if that fails, a warning says how to delete it.
6. `POST /api/setup/enroll` (the Windows `EnrollIn`, `code` left out without one) with
   `Authorization: Orbit-Agent <update-id>` from `/var/lib/orbit/update-id` and `device_key` / `hostname` from
   `/var/lib/orbit/installed.json`, plus `setup_version` and `agent_version` (installed.json's `version`) for the
   device's access history on the dashboard (an older server ignores them).
Errors are plain English (the server's own `detail` first: 403 `code_*`, 426, 429 with the wait from `Retry-After`).
`--quiet` asks nothing (`--branch`, `--room`, `--agree-name`, and `--code` when the server wants one); `--dry-run`
changes nothing and runs without root. Log `/var/log/orbit-setup.log` (0600; the code as `K7P-***`, never the
identity). Tests: `tests/test_linux_setup.py` (a local HTTPS server with test certificates made by the `cryptography`
package or `openssl`; without either the HTTPS tests are skipped).

## What gets installed where
| Path | Owner / mode | What |
|---|---|---|
| `/opt/orbit/` | root 0755 / files 0644 | collectors, installer copy (for `--uninstall` / re-runs), templates, `version.txt` (written last), `orbit-root-ca.crt` |
| `/etc/zabbix/zabbix_agent2.conf` | root 0644 | Orbit's config; the package's own is kept once as `zabbix_agent2.conf.orbit-orig` |
| `/etc/zabbix/zabbix_agent2.d/orbit-linux.conf` | root 0644 | the UserParameters |
| `/etc/zabbix/orbit-zabbix.psk` | root:zabbix 0640 | the PSK (the agent runs as `zabbix` and must read it) |
| `/var/lib/orbit/` | root:zabbix 0750 | `installed.json` (0640), `update-id` (root 0600, 64 hex, kept across upgrades) |
| `/var/lib/orbit/root/` | root:zabbix 0750, files 0640 | the root data files (below) |
| `/var/lib/orbit/agent/` | zabbix 0700 | the agent's own files: CPU samples, last `orbit.users`, logons cursor, `errors.log`, the Zabbix persistent buffer |
| `/etc/systemd/system/orbit-root-collect.{service,timer}` | root 0644 | the root data job |
| `/etc/systemd/system/orbit-live.service` | root 0644 | Orbit Live (instant pushes, details at registration, copy records) |
| `/etc/xdg/autostart/orbit-clip.desktop` | root 0644 | starts the copy recorder in every desktop session (only where `/etc/xdg/autostart` exists, or role pc) |
| `/run/orbit/` | root 0755 | `clip.sock` (0666: the recorders' local socket), `clipboard-log` (0644: off / metadata / preview), `live.lock` |
| `/var/lib/orbit/live-state.json`, `clip-spool.jsonl`, `enrolled-at` | root 0600 | Orbit Live's state (the details marker), the copy records waiting for Orbit, Orbit Linux Setup's "details sent" mark |
| `/var/log/orbit/install.log` | root 0700 folder, file 0600 | installer log (kept by `--uninstall`) |
| `/etc/apt/sources.list.d/orbit-zabbix.list` + `/etc/apt/keyrings/orbit-zabbix.gpg`, or `/etc/yum.repos.d/orbit-zabbix.repo` + `/etc/pki/rpm-gpg/RPM-GPG-KEY-ORBIT-ZABBIX-B5333005` | root 0644 | the Zabbix repository, only when Orbit added it (removed by `--uninstall`) |

The spec asked for `/var/lib/orbit` as 0700 root; it is 0750 root:zabbix instead, because the collectors run as the
`zabbix` user and must read `root/` and `installed.json`. The secret-ish files inside stay root-only (`update-id`)
and nothing there is writable by `zabbix` except its own `agent/` folder, which root never reads.

## Root data: why a timer and not sudo
Most items need no rights. What only root can read: the DMI serials / UUID (`/sys/class/dmi/id/product_serial`,
`product_uuid`, `board_serial` are mode 0400, and they are the **device key**), RAM modules (`dmidecode`), SMART
(`smartctl`), the processes behind other users' ports (`ss -p`), failed logons (`/var/log/btmp`), firewall rules
(`ufw status`, `nft list ruleset`), sudoers, whether root has a usable password (`/etc/shadow`), and the MeshCentral
node id (`meshagent -nodeid`).

**Chosen: a root systemd timer that writes cache files** (`orbit_collect.py --root-refresh`, every 5 minutes), not a
`/etc/sudoers.d/orbit-zabbix` rule:
- The `zabbix` user gets **no extra right at all**. A sudo rule, even for exact commands, is a root door for whoever
  controls the agent process, and sudo would log a PAM session every minute per item.
- The root job runs fixed, read-only commands by absolute path with a clean environment and **takes no input** from
  the `zabbix` user (it never reads or writes `/var/lib/orbit/agent/`; an item run by hand as root keeps no state
  there either, and items are tested with `sudo runuser -u zabbix -- zabbix_agent2 -t <key>`). systemd hardening:
  `NoNewPrivileges`, `ProtectSystem=full`, `PrivateTmp`, `ProtectHome=read-only`, `ProtectKernelModules`,
  `ProtectKernelTunables`, `ProtectKernelLogs`, `ProtectControlGroups`, `RestrictNamespaces`, `RestrictSUIDSGID` and
  more (the unit file says why each one is in or out), `Nice=10`, idle I/O.
- Cost: those parts are up to 5 minutes old (hardware and SMART hourly, updates every 6 hours) - the same pattern as
  the Windows `Orbit WU Scan` task. Ports and logons stay live: the collector reads them itself and only fills in
  process names / failed logons from the root data.

| Part (`/var/lib/orbit/root/<part>.json`) | Refreshed | Content |
|---|---|---|
| `ports` | every run | `ss -H -tulpn` as root (process + pid of every port) |
| `failed` | every run | failed logons of the last 7 days from btmp (or the journal: sshd, login, gdm, lightdm, sddm, xrdp), max 500 |
| `firewall` | every run | `{tool, enabled, rules, input_policy}` from ufw / firewalld / nft / iptables |
| `admins` | every run | sudoers principals with `ALL`, root password state (`locked` / `set` / `empty`; never a hash) |
| `hw` | hourly | DMI serials and UUID, RAM modules, install date |
| `mesh` | hourly (5 min while the id is missing) | `mesh_node_id` (`node//...`, same format as Windows) |
| `smart` | hourly | per disk: health, temperature, power-on hours, NVMe wear, uncorrected errors (needs `smartmontools`) |
| `updates` | 6 hours | pending / security update counts, reboot needed, last install. Never refreshes the package lists itself (no network): it reads what `apt-daily.timer` / `dnf-makecache.timer` left (`dnf -C`) |

**Device key stability:** the installer computes the key as root straight from DMI, the timer writes the same values
into `root/hw.json`, and the collector (as `zabbix`) reads them from there; if that file is ever missing, it uses
the key recorded in `installed.json` (`device_key_source: "installed"`), so the key never silently falls back to a MAC.

## Items
All are UserParameters without parameters, run as `zabbix` through `python3 -I` (full path). Each finishes in a
few seconds; a watchdog ends any item after 18 s (6 s for the internet check), so the 20 s / 30 s item timeouts of
the Windows template fit unchanged. Output is compact UTF-8 JSON; **nothing is written to stderr** (Agent 2 would
mix it into the value); the exit code is always 0; on failure an object item has an `"error"` field and an array
item is `[]` (the reason goes to `/var/lib/orbit/agent/errors.log`). Run any item by hand with `--debug`.

| Key | Reads (as `zabbix` unless noted) |
|---|---|
| `orbit.inventory` | `/etc/os-release`, `/sys/class/dmi/id/*` (public fields) + `root/hw.json` (serials, UUID, RAM modules), `/proc/cpuinfo` (`lscpu` on ARM64), `/proc/meminfo`, `lsblk -J`, `/proc/self/mounts` + `statvfs`, `root/smart.json`, `loginctl` (console user), `/proc/stat` (boot), `/sys/class/drm/*/edid` (monitors), `/proc/bus/input/devices`, `lpstat -v/-d` (printers; passwords in URIs removed), `iw dev <card> link` (Wi-Fi), `systemd-detect-virt`, `root/mesh.json` |
| `orbit.ips` | `ip -j addr`, `/proc/net/route`, `/proc/net/ipv6_route`, `/run/udev/data/n<index>` (card model), `/sys/class/net/*` (driver, speed) |
| `orbit.software` | `dpkg-query` + `/var/lib/apt/extended_states` (dependency-only packages left out, like libraries on Windows) + `/var/lib/dpkg/info/*.list` dates, or `rpm -qa`; `snap list`; `flatpak list --app` |
| `orbit.ports` | `ss -H -tulpn` + process names from `root/ports.json` |
| `orbit.internet` / `.detail` | TCP 443 to 1.1.1.1 and 8.8.8.8, the msftconnecttest HTTP check, `ping` to the gateway, the gateway's neighbour state (`ip neigh`): same rule and names as Windows |
| `orbit.users` | `loginctl list-sessions` + `show-session` (fallback `/run/utmp`), `/proc/<pid>/stat` + `cgroup` (per-session CPU / RAM / processes), `/proc/net/tcp{,6}` (connections per user), `/dev/<tty>` time (idle) |
| `orbit.users.count` | `loginctl` only (a number). The Windows template uses a dependent item instead; either works |
| `orbit.sessions` | the `users` array of a fresh `orbit.users` (< 90 s), like Windows |
| `orbit.idle` | desktop (x11 / wayland) sessions only, from logind's idle hint; `[]` on servers |
| `orbit.logons` | `/var/log/wtmp` (logon / logoff) + `root/failed.json`, a cursor per source in `agent/logons-cursor.json`, first run 24 h back, max 200 per run |
| `orbit.security` | `root/updates.json` (else `apt list --upgradable`), `lsblk` (LUKS), `/etc/group` + `/etc/passwd` + `root/admins.json`, `/etc/dconf/db/*.d/*` (screen lock policy), `root/firewall.json` (else `/etc/ufw/ufw.conf`, `systemctl is-active firewalld`), running antivirus processes |
| `orbit.neighbors` | `ip -j -4 neigh` (fallback `/proc/net/arp`) on the physical LAN cards, same filters and state names as Windows |

Not on Linux (yet): `orbit.activity`, `orbit.events`, `orbit.outside`, `orbit.linecheck[...]` (the last one would be a
small addition if a Linux server should be the trading-line checker).

## Linux differences in the JSON (for the backend and the "Orbit Linux" template)
Everything not listed here is the Windows field with the same meaning.
- **Every object item** that has a platform choice carries `"platform": "linux"` (inventory, users, security).
- **`orbit.inventory`**
  - `os.family: "linux"`, `os.name` = `PRETTY_NAME`, `os.version` = `VERSION_ID` ("22.04", "9.4"),
    `os.display_version: null`, `os.build` = kernel release, `os.product_type`: `workstation` (pc) or `server`;
    extra `os.id`, `os.id_like`, `os.codename`, `os.kernel`, `os.machine`.
  - **No `windows_activation` key** (absent, not null, so the backend shows nothing instead of "unknown").
  - `disks[].name` is the mount point (`/`, `/home`, `/data`), plus `device` and `fstype`.
  - `physical_disks[]` adds `name` (kernel name, `nvme0n1`); `read_errors` = NVMe media errors or ATA attribute 187.
  - `domain`: the Kerberos realm when the machine is joined (SSSD / Winbind), else null; `workgroup` null.
  - `logged_in_user`: the user of the active local seat session (plain `user`, no `DOMAIN\`).
  - `device_key_source` can also be `devicetree_serial` (ARM boards) or `installed` (see above).
  - Extra: `role` (`pc` / `server`, as in the metadata), `root_data_age_s`, `mesh_node_id` (same format as Windows).
  - `agent_version` is the Linux agent's own version (0.1.0); it is not comparable with the Windows 0.2.x line.
- **`orbit.software`**: `scope` is always `machine`; extra `source` (`dpkg`, `rpm`, `snap`, `flatpak`).
  `publisher` is `Ubuntu` / `Debian` for distribution packages, else the maintainer / vendor name. Above 60 KB the
  libraries / docs / fonts / kernel modules go first, third-party packages always stay.
- **`orbit.ports`**: same keys; `process` / `pid` are null only for a port opened after the last root data run.
- **`orbit.users` / `orbit.sessions`**
  - `session_id` is a number: logind `"3"` -> 3, `"c2"` -> 1000002, anything else a stable number from 2000000;
    the real id is in `session_name`. Extra: `session_type` (`tty`, `x11`, `wayland`), `service` (`sshd`, `gdm-password`, `xrdp-sesman`).
  - `domain` = the host name; `winstation` = the tty (`pts/0`) or display; `client_ip` / `client_name` = logind's
    remote host (ssh; an IP or a name); `state: "disconnected"` = a logind session that is closing.
  - `disk_read_bps` / `disk_write_bps` / `gpu_pct` / `foreground` are always null, `gpu` is false; `processes[].title` null.
  - `connections` counts established TCP per user (on the user's first session).
- **`orbit.logons`**: same keys plus `method` (`ssh`, `console`, `graphical`, `remote_desktop`). `logon_type` is
  2 for local logons and **10 for ssh** (the backend labels 10 "Remote Desktop": for Linux devices "Remote (SSH)"
  reads better, and SSH source IPs should not count as RDP clients). `logon_id` = `0x<pid>` of the session; the
  logoff carries the logon's id. No `lock` / `unlock` events on Linux.
- **`orbit.security`** (Windows-only parts are null, the Linux ones are new keys):
  ```json
  {"platform":"linux","antivirus":null,"windows_update":null,"bitlocker":null,
   "updates":{"manager":"apt","pending_count":4,"security_count":2,"reboot_required":false,
              "last_installed_at":"2026-09-24T04:28:23Z","lists_updated_at":"2026-10-04T06:12:00Z",
              "scanned_at":"2026-10-04T08:00:10Z","error":null},
   "disk_encryption":{"system_drive":"on","volumes":[{"name":"dm_crypt-0","device":"dm-0","mountpoints":["/"],"protection":"on"}],"reason":null},
   "local_admins":[{"name":"sujeet","kind":"user","source":"local","sid":null,"uid":1000,"via":["sudo"]}],
   "screen_lock":{"enabled":null,"timeout_seconds":null,"source":"unknown","users_checked":0,"users_without_lock":0},
   "firewall":{"tool":"ufw","enabled":true,"rules":3,"input_policy":null},
   "root_data_age_s":120,"collected_at":"2026-10-04T08:01:00Z"}
  ```
  - `firewall` has **no `domain` / `private` / `public` keys**: the backend's Windows rule then says "unknown";
    a Linux rule should use `enabled` (`tool`: `ufw`, `firewalld`, `nftables`, `iptables`, `none`, `unknown`).
  - `local_admins`: accounts that can become root (members of the groups sudoers gives `ALL`, sudoers users, root
    when its password is usable). `kind` / `source` use the Windows words; `via` says why.
  - `antivirus`: a running ClamAV / Defender for Endpoint / CrowdStrike / Sophos / Trend / ESET / Kaspersky /
    Carbon Black / SentinelOne / Bitdefender / Wazuh agent, `up_to_date` only for ClamAV; null when none.
  - `screen_lock`: only the system-wide GNOME dconf policy is read; otherwise `unknown` (servers always).
- **`orbit.neighbors`**: `source` is `ip` or `proc` (Windows: `api` / `arp`).
- **`orbit.ips`**: tunnels get the description `VPN tunnel (<name>)` and container / VM bridges
  `Virtual bridge for containers or VMs (host-only)`, so `backend/app/agent_networks.py` skips their networks;
  veth / calico / flannel interfaces are left out.

## Auto-registration
`HostMetadata=orbit;linux;<pc|server>;key=<device_key>` (key limited to `A-Z a-z 0-9 . _ : -`). It contains neither
`orbit;pc` nor `orbit;server`, so the Windows actions don't catch Linux hosts: the server side needs an action
"contains `orbit;linux`" (add host, group `Orbit/Pending`, link "Orbit Linux"). `Hostname` = the short host name,
`HostInterface` = the machine's IPv4 towards Orbit (required behind the VM's NAT), PSK identity `orbit-agents`.
Built-in keys the agent allows (a template key outside this list is "not supported"): `agent.ping`, `agent.hostname`,
`agent.version`, `system.uptime`, `system.boottime`, `system.cpu.util[*]`, `system.cpu.load[*]`, `system.cpu.num[*]`,
`vm.memory.size[*]`, `vm.memory.utilization`, `system.swap.size[*]`, `net.if.discovery`, `net.if.in[*]`,
`net.if.out[*]`, `net.if.total[*]`, `vfs.fs.discovery`, `vfs.fs.get`, `vfs.fs.size[*]`, `vfs.fs.inode[*]`.

## Tests
`python -m unittest discover -s agent/linux/tests -v` (78 tests, about 0.2 s, any OS): every parser against the
sample outputs of Ubuntu 22.04 / 24.04, RHEL 9 and RHEL 8 (`tests/samples/README.md` says how to replace them with real
captures), every item's JSON against the field names of `docs/zabbix-items.md`, the device key rules, the internet
rule, the logons cursor, the size guards, the installer helper, the rendered configs (same hardening as Windows),
Python 3.6 grammar. The installer itself is checked with ShellCheck 0.10 (`shellcheck -s bash -x install-orbit-linux.sh`:
clean, also with `-o all -S warning`). `test_linux_setup.py` (35 tests) covers Orbit Linux Setup: options, server
order, the pinned TLS against a local HTTPS server (wrong CA / wrong name refused), info / package / enroll, the code
switch, SHA-256 mismatch, unsafe tarballs, the work folder always deleted, `--quiet` and `--dry-run`. Its 16 HTTPS
tests need the `cryptography` package (e.g. `backend/.venv`) or the `openssl` command, else they are skipped.
