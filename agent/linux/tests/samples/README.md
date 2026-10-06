# Sample command outputs for the Linux collector tests

These files feed the parsers in `../test_collect.py`. They were written by hand in the exact format each tool
prints on that distribution (iproute2, util-linux, systemd, dpkg / rpm, apt / dnf, ufw / nft, smartmontools,
dmidecode), because no Linux machine was available when the agent was built. Replace them with real captures from
the lab VMs when you can: run the command shown below on the machine and save the output under the same name.

| File | Command |
|---|---|
| `os-release` | `cat /etc/os-release` |
| `ip_addr.json` | `ip -j addr` |
| `proc_net_route`, `proc_ipv6_route` | `cat /proc/net/route`, `cat /proc/net/ipv6_route` |
| `ip_neigh.json` | `ip -j -4 neigh show` |
| `ss.txt` | `sudo ss -H -tulpn` (as root: with process names) |
| `lsblk.json` | `lsblk -J -b -o NAME,KNAME,TYPE,SIZE,ROTA,TRAN,MODEL,SERIAL,MOUNTPOINT,FSTYPE` |
| `mounts` | `cat /proc/self/mounts` |
| `cpuinfo`, `meminfo` | `cat /proc/cpuinfo`, `cat /proc/meminfo` |
| `dmidecode17.txt` | `sudo dmidecode -t 17` |
| `dpkg.txt` | `dpkg-query -W -f='${Package}\t${Version}\t${Maintainer}\t${db:Status-Abbrev}\t${Architecture}\n'` |
| `extended_states` | `cat /var/lib/apt/extended_states` |
| `rpm.txt` | `rpm -qa --qf '%{NAME}\t%{VERSION}-%{RELEASE}\t%{VENDOR}\t%{INSTALLTIME}\t%{ARCH}\n'` |
| `snap.txt` | `snap list` |
| `loginctl_list.txt`, `loginctl_show.txt` | `loginctl list-sessions --no-legend`, `loginctl show-session <ids> -p Id -p Name ...` |
| `apt_upgradable.txt` | `apt list --upgradable` |
| `dnf_check_update.txt`, `dnf_updateinfo.txt` | `dnf -q -C check-update`, `dnf -q -C updateinfo list --security` |
| `ufw_status.txt`, `nft_ruleset.txt` | `sudo ufw status`, `sudo nft list ruleset` |
| `group`, `passwd`, `sudoers` | `/etc/group`, `/etc/passwd`, `/etc/sudoers` (+ `/etc/sudoers.d/*`) |
| `smartctl_nvme.json`, `smartctl_sata.json` | `sudo smartctl -j -H -A -i /dev/<disk>` |
| `input_devices` | `cat /proc/bus/input/devices` |
| `lpstat_v.txt`, `lpstat_d.txt` | `lpstat -v`, `lpstat -d` |
| `iw_link.txt` | `iw dev <wifi card> link` |
| `proc_net_tcp` | `cat /proc/net/tcp` |
| `journal_auth.jsonl` | `journalctl -o json SYSLOG_FACILITY=4 SYSLOG_FACILITY=10` |

wtmp / btmp records are built inside the test with the real 384-byte `struct utmp` layout.
