#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
orbit_collect.py - the Orbit collectors for Linux PCs and servers (version in ../VERSION).

Zabbix Agent 2 runs one item per call through the UserParameters in zabbix/zabbix_agent2.d/orbit-linux.conf:

    /usr/bin/python3 -I /opt/orbit/collectors/orbit_collect.py orbit.inventory

Items (same keys and JSON shapes as the Windows agent, docs/zabbix-items.md; the Linux differences are listed in
agent/linux/README.md):
    orbit.inventory  orbit.ips  orbit.software  orbit.ports  orbit.internet  orbit.internet.detail
    orbit.users  orbit.users.count  orbit.sessions  orbit.idle  orbit.logons  orbit.security  orbit.neighbors  orbit.usb

Every item: one compact JSON document on stdout (orbit.internet: one word), nothing on stderr (Zabbix Agent 2 would
mix it into the value), exit code 0, done in a few seconds (a watchdog stops it after 18 s). When something fails,
an object item carries an "error" field and an array item is an empty list; the reason is kept in
/var/lib/orbit/agent/errors.log.

The items run as the "zabbix" user. What only root can read (DMI serials, RAM modules, SMART, the processes behind
other users' ports, failed logons, firewall rules, pending updates, sudoers) comes from the root data files in
/var/lib/orbit/root/, written every 5 minutes by the systemd timer orbit-root-collect.timer, which runs
"orbit_collect.py --root-refresh" as root. No sudo rule is needed (README.md, "Root data").

Other commands (installer and troubleshooting):
    --root-refresh [--force] [--skip-slow] [--only part,part]   root only: refresh /var/lib/orbit/root/*.json
    --device-key      print the device key (line 1) and where it came from (line 2)
    --copy-check      print the key installed.json has when it is another machine's (a copied disk image), else ''
    --role            print pc or server
    --version         print the agent version
    --list            print the item keys
    <item> --debug    run one item and show errors on stderr

Standard library only. Python 3.6 or newer (Ubuntu 18.04+, Debian 10+, RHEL 8 platform-python).
"""

import base64
import binascii
import calendar
import glob
import ipaddress
import json
import os
import re
import signal
import socket
import stat as statmod
import struct
import subprocess
import sys
import threading
import time
import traceback
import warnings

try:
    import grp
    import pwd
except ImportError:  # not Linux: only the unit tests run here
    grp = None
    pwd = None

AGENT_VERSION_FALLBACK = '0.1.1'
DATA_DIR = os.environ.get('ORBIT_DATA_DIR') or '/var/lib/orbit'
ROOT_DIR = os.path.join(DATA_DIR, 'root')        # written by root (the timer), readable by the zabbix group
STATE_DIR = os.path.join(DATA_DIR, 'agent')      # the zabbix user's own files (CPU samples, logons cursor, errors)
INSTALLED_FILE = os.path.join(DATA_DIR, 'installed.json')
SAFE_PATH = ('/usr/sbin', '/usr/bin', '/sbin', '/bin')
CMD_ENV = {'PATH': ':'.join(SAFE_PATH), 'LC_ALL': 'C', 'LANG': 'C'}
ITEM_BUDGET_S = 18
MAX_JSON = 60000                                 # Zabbix text values are cut at 64 KB
IDLE_THRESHOLD_S = 900
GIB = 1024.0 ** 3
MAC_RE = re.compile(r'^[0-9A-F]{2}(:[0-9A-F]{2}){5}$')


class ItemTimeout(Exception):
    """Raised by the watchdog when an item runs too long."""


# ================================================================ basics

def is_root():
    return hasattr(os, 'geteuid') and os.geteuid() == 0


def euid():
    """The effective user id, or None where there is none (the unit tests on Windows)."""
    return os.geteuid() if hasattr(os, 'geteuid') else None


def now_iso(ts=None):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() if ts is None else ts))


def iso_or_none(ts):
    """Epoch seconds -> "2026-09-25T04:12:00Z"; None for missing values and times before 1990 (as on Windows)."""
    if ts is None or isinstance(ts, bool):
        return None
    try:
        ts = float(ts)
    except (TypeError, ValueError):
        return None
    if ts < 631152000 or ts > 7258118400:
        return None
    return now_iso(ts)


def parse_iso(text):
    m = re.match(r'^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})', text or '')
    if not m:
        return None
    try:
        return float(calendar.timegm(tuple(int(x) for x in m.groups())))
    except (ValueError, OverflowError):
        return None


def local_date(ts):
    try:
        return time.strftime('%Y-%m-%d', time.localtime(float(ts)))
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def to_int(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def to_bool(v):
    if isinstance(v, bool):
        return v
    if v in (1, '1', 'yes', 'true', 'True'):
        return True
    if v in (0, '0', 'no', 'false', 'False'):
        return False
    return None


def clean_text(v, limit=200):
    if v is None:
        return None
    t = str(v).replace('\x00', '').strip()
    return t[:limit] if t else None


def short_error(e):
    return ('%s: %s' % (type(e).__name__, e))[:300]


def read_bytes(path, limit=8 * 1024 * 1024):
    try:
        with open(path, 'rb') as f:
            return f.read(limit)
    except (OSError, IOError):
        return None


def read_text(path, limit=8 * 1024 * 1024):
    data = read_bytes(path, limit)
    return None if data is None else data.decode('utf-8', 'replace')


def read_line(path):
    t = read_text(path, 65536)
    return clean_text(t.split('\n', 1)[0] if t else None)


def load_json(path):
    t = read_text(path)
    if not t:
        return None
    try:
        return json.loads(t)
    except ValueError:
        return None


def to_json(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':'))


def json_size(obj):
    return len(to_json(obj).encode('utf-8'))


def write_out(text):
    """stdout as UTF-8 whatever the locale (Python 3.6 under LANG=C would refuse non-ASCII names)."""
    data = text.encode('utf-8', 'replace')
    out = getattr(sys.stdout, 'buffer', None)
    if out is not None:
        out.write(data)
        out.flush()
    else:
        sys.stdout.write(text)
        sys.stdout.flush()


def which(name):
    """A command by absolute path, or found only in the system folders (never in a PATH a user could change)."""
    if os.path.isabs(name):
        return name if os.path.isfile(name) and os.access(name, os.X_OK) else None
    for d in SAFE_PATH:
        p = os.path.join(d, name)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def run(args, timeout=5.0, cwd=None):
    """(exit code, stdout text) of a command; (None, '') when it is missing, fails to start or takes too long.
    stderr is dropped; the command gets a fixed PATH and the C locale; a command that hangs is killed with its
    whole process group."""
    exe = which(args[0])
    if not exe:
        return None, ''
    try:
        p = subprocess.Popen([exe] + [str(a) for a in args[1:]], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, env=CMD_ENV, cwd=cwd, close_fds=True,
                             start_new_session=True)
    except (OSError, ValueError):
        return None, ''
    try:
        out, _ = p.communicate(timeout=timeout)
    except BaseException as e:   # timeout, or the item watchdog
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (OSError, AttributeError):
            try:
                p.kill()
            except OSError:
                pass
        try:
            p.communicate(timeout=2)
        except Exception:
            pass
        if isinstance(e, subprocess.TimeoutExpired):
            return None, ''
        raise
    return p.returncode, out.decode('utf-8', 'replace')


def write_file_atomic(path, text, mode=0o640, gid=None, uid=0):
    """Writes a file through a new temporary file in the same folder:
    - the temporary file is created with O_EXCL | O_NOFOLLOW, so a link planted under its name makes the open fail
      instead of being followed;
    - mode and owner are set on the open file (fchmod / fchown), never by path, so swapping the name for a link
      afterwards changes nothing (docs/security-review.md C13);
    - the rename replaces whatever is at the target (also a link) and never writes through it."""
    d = os.path.dirname(path) or '.'
    tmp = os.path.join(d, '.%s.%d.tmp' % (os.path.basename(path), os.getpid()))
    try:
        os.unlink(tmp)   # left by a killed run; unlink removes a link itself, never its target
    except OSError:
        pass
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    fd = os.open(tmp, flags, mode)
    try:
        with os.fdopen(fd, 'wb') as f:
            if hasattr(os, 'fchmod'):
                os.fchmod(f.fileno(), mode)
            else:
                os.chmod(tmp, mode)   # Windows (unit tests only): no fchmod there, and no links either
            if gid is not None and hasattr(os, 'fchown'):
                os.fchown(f.fileno(), uid, gid)
            f.write(text.encode('utf-8'))
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_state(name, text):
    """A file of the zabbix user's own state (STATE_DIR). Root never writes there: the folder belongs to the zabbix
    user, who could swap a name for a link between root's steps (docs/security-review.md C13). A run by hand as root
    (zabbix_agent2 -t without runuser) keeps no state, like log_error. The zabbix user writes only into its own real
    folder."""
    if is_root():
        return
    me = euid()
    if me is not None:
        st = os.lstat(STATE_DIR)
        if not statmod.S_ISDIR(st.st_mode) or st.st_uid != me:
            raise OSError('%s is not a folder of this user' % STATE_DIR)
    write_file_atomic(os.path.join(STATE_DIR, name), text, 0o600)


def read_state(name, limit=8 * 1024 * 1024):
    """(text, mtime) of a file in STATE_DIR, or (None, None). Root never reads this folder (a link planted there
    could make root read any file). Otherwise the file is opened without following a link and used only when it is a
    plain file owned by this user (O_NONBLOCK: a planted FIFO can't make the item hang)."""
    if is_root():
        return None, None
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0)
    try:
        fd = os.open(os.path.join(STATE_DIR, name), flags)
    except OSError:
        return None, None
    try:
        st = os.fstat(fd)
        me = euid()
        if not statmod.S_ISREG(st.st_mode) or (me is not None and st.st_uid != me):
            return None, None
        chunks, size = [], 0
        while size < limit:
            chunk = os.read(fd, min(65536, limit - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        return b''.join(chunks).decode('utf-8', 'replace'), st.st_mtime
    except OSError:
        return None, None
    finally:
        os.close(fd)


def load_state_json(name, max_age_s=None):
    """A JSON state file (read_state), or None when it is missing, not JSON or older than max_age_s."""
    text, mtime = read_state(name)
    if not text or (max_age_s is not None and (mtime is None or time.time() - mtime >= max_age_s)):
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def agent_version():
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for name in ('version.txt', 'VERSION'):
        t = read_line(os.path.join(base, name))
        if t and re.match(r'^\d{1,4}\.\d{1,4}\.\d{1,6}$', t):
            return t
    return AGENT_VERSION_FALLBACK


def short_hostname():
    return (socket.gethostname() or 'localhost').split('.')[0]


def zabbix_gid():
    if grp is None:
        return None
    try:
        return grp.getgrnam('zabbix').gr_gid
    except KeyError:
        return None


class Gather(object):
    """Runs the pieces of an item one by one: a piece that fails gives its default and a warning, never a failed
    item (the watchdog still stops the whole item)."""

    def __init__(self):
        self.warnings = []

    def get(self, label, fn, default=None):
        try:
            return fn()
        except ItemTimeout:
            raise
        except Exception as e:
            self.warnings.append('%s: %s' % (label, short_error(e)))
            return default


def read_root_part(name):
    o = load_json(os.path.join(ROOT_DIR, name + '.json'))
    return o if isinstance(o, dict) else None


def part_age(part):
    if not isinstance(part, dict):
        return None
    try:
        return max(0, int(time.time() - float(part.get('at'))))
    except (TypeError, ValueError):
        return None


def boot_time(stat_text=None):
    t = stat_text if stat_text is not None else (read_text('/proc/stat', 1024 * 1024) or '')
    m = re.search(r'^btime\s+(\d+)', t, re.M)
    return float(m.group(1)) if m else None


# ================================================================ identity, hardware, OS

PLACEHOLDER_RE = re.compile(
    r'^(|default string|to be filled by o\.e\.m\.?|system serial number|chassis serial number|'
    r'base board serial number|serialnumber|none|n/?a|not specified|not applicable|invalid|oem|o\.e\.m\.?|0+|'
    r'1234567890|123456789|x+|\.+)$')
UUID_PLACEHOLDER = '03000200-0400-0500-0006-000700080009'


def is_real_id(v):
    """False for empty values and the placeholder serials cheap boards ship with (same list as Windows)."""
    if v is None:
        return False
    return not PLACEHOLDER_RE.match(str(v).replace('\x00', '').strip().lower())


def clean_uuid(v):
    t = (v or '').replace('\x00', '').strip().upper()
    if not t or re.match(r'^[0F-]+$', t) or t == UUID_PLACEHOLDER:
        return None
    return t


def pick_first_mac(nics):
    """MAC of the first physical card: cable before Wi-Fi, then the lowest interface index; randomised or
    user-set addresses only when there is nothing else."""
    good = [n for n in nics if MAC_RE.match((n.get('mac') or '').upper())
            and (n.get('mac') or '').upper() != '00:00:00:00:00:00'
            and not (int((n.get('mac') or '0')[:2], 16) & 1)]
    for pool in ([n for n in good if str(n.get('assign_type')) not in ('1', '3')], good):
        if pool:
            pool = sorted(pool, key=lambda n: (1 if n.get('wireless') else 0, n.get('ifindex') or 0, n.get('name')))
            return pool[0]['mac'].upper()
    return None


def pick_device_key(bios_serial, uuid, board_serial, mac, dt_serial=None):
    """The first real one of: BIOS (system) serial, SMBIOS UUID, baseboard serial, device-tree serial (ARM boards),
    MAC of the first physical card. Same order and rules as the Windows agent."""
    if is_real_id(bios_serial):
        return bios_serial.strip(), 'bios_serial'
    if uuid:
        return uuid, 'system_uuid'
    if is_real_id(board_serial):
        return board_serial.strip(), 'baseboard_serial'
    if is_real_id(dt_serial):
        return dt_serial.strip(), 'devicetree_serial'
    if mac:
        return mac, 'mac'
    return None, None


MAC_KEY_RE = re.compile(r'^([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$')


def key_text(v):
    """A device key the way HostMetadata spells it (only A-Z a-z 0-9 . _ : -), in lower case."""
    return re.sub(r'[^A-Za-z0-9._:-]', '', str(v or '')).lower()


def copied_from_key(installed_key, ident, nics, current_key, dt_serial=None):
    """Lab bug L10 (same rule as the Windows agent): the key this machine was installed with (installed.json) when it is
    none of this machine's own identity values, so the machine was made from a disk image of that one. None when it is
    its own key, or when that can't be told (no key, a placeholder, or the serials could not be read)."""
    ident = ident or {}
    if not installed_key or not current_key or ident.get('source') is None or not is_real_id(installed_key):
        return None
    mine = [current_key, clean_uuid(ident.get('system_uuid'))]
    mine += [str(v).strip() for v in (ident.get('bios_serial'), ident.get('baseboard_serial'), dt_serial) if is_real_id(v)]
    if MAC_KEY_RE.match(str(installed_key).strip()):
        mine += [n.get('mac') for n in nics or []]
    want = key_text(installed_key)
    if any(m and key_text(m) == want for m in mine):
        return None
    return str(installed_key).strip()


SERVER_CHASSIS = {17, 18, 19, 20, 21, 22, 25, 28, 29}
LAPTOP_CHASSIS = {8, 9, 10, 11, 14, 30, 31, 32}
DESKTOP_CHASSIS = {3, 4, 5, 6, 7, 13, 15, 16, 24, 34, 35, 36}
VM_RE = re.compile(r'Virtual Machine|VMware|VirtualBox|innotek|QEMU|KVM|Xen|Bochs|Parallels|Hyper-V|OpenStack|'
                   r'Amazon EC2|Google Compute Engine|DigitalOcean', re.I)


def chassis_name(types, hw_text, virt=None):
    """vm | rack | server | laptop | desktop | other | unknown (rules of docs/zabbix-items.md, orbit.inventory)."""
    if VM_RE.search(hw_text or '') or (virt and virt not in ('none', '')):
        return 'vm'
    types = set(types or [])
    if 23 in types:
        return 'rack'
    if types & SERVER_CHASSIS:
        return 'server'
    if types & LAPTOP_CHASSIS:
        return 'laptop'
    if types & DESKTOP_CHASSIS:
        return 'desktop'
    if types - {2}:
        return 'other'
    return 'unknown'


def parse_os_release(text):
    out = {}
    for line in (text or '').splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        k, v = line.split('=', 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in '"\'':
            v = v[1:-1]
        out[k.strip()] = v.replace('\\"', '"').replace('\\$', '$').replace('\\`', '`').replace('\\\\', '\\')
    return out


def parse_cpuinfo(text):
    """(model name, physical cores, logical CPUs) from /proc/cpuinfo."""
    name = None
    threads = 0
    cores = set()
    phys = core = None
    for line in (text or '').splitlines() + ['']:
        if not line.strip():
            if core is not None:
                cores.add((phys, core))
            phys = core = None
            continue
        if ':' not in line:
            continue
        k, v = [x.strip() for x in line.split(':', 1)]
        if k == 'processor':
            threads += 1
        elif k in ('model name', 'Processor', 'cpu model') and not name and v:
            name = re.sub(r'\s+', ' ', v)
        elif k == 'physical id':
            phys = v
        elif k == 'core id':
            core = v
    return name, (len(cores) or threads), threads


def parse_lscpu_model(text):
    """CPU name from "lscpu" (ARM64 /proc/cpuinfo has no "model name"): "Cortex-A72" or "Neoverse-N1"."""
    vendor = model = None
    for line in (text or '').splitlines():
        if ':' not in line:
            continue
        k, v = [x.strip() for x in line.split(':', 1)]
        if k == 'Model name' and v and v != '-' and not model:
            model = v
        elif k == 'Vendor ID' and v and not vendor:
            vendor = v
    if model and vendor and vendor not in model and vendor not in ('GenuineIntel', 'AuthenticAMD'):
        return '%s %s' % (vendor, model)
    return model


def parse_meminfo(text):
    out = {}
    for line in (text or '').splitlines():
        m = re.match(r'^(\w+):\s+(\d+)', line)
        if m:
            out[m.group(1)] = int(m.group(2))
    return out


def parse_size_gb(text):
    m = re.match(r'^\s*(\d+(?:\.\d+)?)\s*(kB|KB|MB|GB|TB)\b', text or '')
    if not m:
        return None
    mult = {'kB': 1 / 1048576.0, 'KB': 1 / 1048576.0, 'MB': 1 / 1024.0, 'GB': 1.0, 'TB': 1024.0}[m.group(2)]
    return round(float(m.group(1)) * mult, 1) or None


DMI_JUNK = {'not specified', 'unknown', 'not provided', 'none', 'no dimm', '[empty]', 'empty', 'n/a', 'undefined',
            'not available', 'to be filled by o.e.m.'}


def clean_dmi(v):
    t = clean_text(v)
    return None if not t or t.lower() in DMI_JUNK else t


def parse_dmidecode_memory(text):
    """RAM modules from "dmidecode -t 17" (root only): [{slot, size_gb, speed_mhz, manufacturer, serial}]."""
    mods = []
    for block in re.split(r'\n\s*\n', text or ''):
        if 'Memory Device' not in block:
            continue
        f = {}
        for line in block.splitlines():
            m = re.match(r'^\s+([^:]+):\s*(.*?)\s*$', line)
            if m and m.group(1) not in f:
                f[m.group(1)] = m.group(2)
        size = parse_size_gb(f.get('Size'))
        if not size:
            continue   # "No Module Installed"
        speed = None
        m = re.match(r'^(\d+)', f.get('Speed') or '')
        if m and int(m.group(1)) > 0:
            speed = int(m.group(1))
        mods.append({'slot': clean_dmi(f.get('Locator')), 'size_gb': size, 'speed_mhz': speed,
                     'manufacturer': clean_dmi(f.get('Manufacturer')), 'serial': clean_dmi(f.get('Serial Number'))})
    return mods


def parse_lsblk(text):
    """lsblk -J -b -o NAME,KNAME,TYPE,SIZE,ROTA,TRAN,MODEL,SERIAL,MOUNTPOINT,FSTYPE -> the device tree, with the
    differences between util-linux versions smoothed out (ROTA "0"/"1" or true/false, SIZE text or number)."""
    try:
        data = json.loads(text or '')
    except ValueError:
        return []

    def norm(n):
        if not isinstance(n, dict):
            return None
        kids = [c for c in (norm(x) for x in n.get('children') or []) if c]
        mps = n.get('mountpoints')
        mp = n.get('mountpoint')
        if not mp and isinstance(mps, list):
            mp = next((x for x in mps if x), None)
        return {'name': n.get('name') or '', 'kname': n.get('kname') or n.get('name') or '',
                'type': (n.get('type') or '').lower(), 'size': to_int(n.get('size')) or 0,
                'rota': to_bool(n.get('rota')), 'tran': clean_text(n.get('tran')), 'model': clean_text(n.get('model')),
                'serial': clean_text(n.get('serial')), 'mountpoint': mp, 'fstype': clean_text(n.get('fstype')),
                'children': kids}
    devs = data.get('blockdevices') if isinstance(data, dict) else None
    return [d for d in (norm(x) for x in devs or []) if d]


def walk_tree(nodes, top=None):
    """(node, top-level disk) for every node of the lsblk tree."""
    for n in nodes:
        t = top or n
        yield n, t
        for x in walk_tree(n['children'], t):
            yield x


VIRTUAL_DISK_RE = re.compile(r'QEMU|VBOX|VMware|Virtual|Xen', re.I)


def media_of(disk):
    """usb | nvme | virtual | hdd | ssd | unknown for a top-level lsblk disk."""
    if not disk:
        return 'unknown'
    tran = (disk.get('tran') or '').lower()
    name = disk.get('kname') or disk.get('name') or ''
    if tran == 'usb':
        return 'usb'
    if tran == 'nvme' or name.startswith('nvme'):
        return 'nvme'
    if VIRTUAL_DISK_RE.search(disk.get('model') or '') or re.match(r'^(vd|xvd)[a-z]', name):
        return 'virtual'
    if disk.get('rota') is True:
        return 'hdd'
    if disk.get('rota') is False:
        return 'ssd'
    return 'unknown'


REAL_FS = {'ext2', 'ext3', 'ext4', 'xfs', 'btrfs', 'zfs', 'f2fs', 'jfs', 'reiserfs', 'ntfs', 'ntfs3', 'fuseblk',
           'exfat', 'vfat', 'bcachefs'}
SKIP_MOUNT_RE = re.compile(r'^/(snap|run|proc|sys|dev|media|var/lib/docker|var/lib/containers|var/snap|boot/efi|efi)(/|$)')


def unescape_mount(s):
    return re.sub(r'\\([0-7]{3})', lambda m: chr(int(m.group(1), 8)), s)


def select_mounts(text):
    """The real file systems from /proc/self/mounts (what Windows calls fixed drives): [(device, mountpoint, fs)],
    one per device (its shortest mount point), "/" first. Network, snap, container and EFI mounts are skipped."""
    seen = {}
    order = []
    for line in (text or '').splitlines():
        p = line.split()
        if len(p) < 3:
            continue
        dev, mp, fs = unescape_mount(p[0]), unescape_mount(p[1]), p[2]
        if fs not in REAL_FS or SKIP_MOUNT_RE.match(mp):
            continue
        if fs == 'zfs':
            key = 'zfs:' + dev.split('/')[0]
        elif dev.startswith('/dev/') and not dev.startswith('/dev/loop'):
            key = dev
        else:
            continue
        if key in seen:
            if len(mp) < len(seen[key][1]):
                seen[key] = (dev, mp, fs)
            continue
        seen[key] = (dev, mp, fs)
        order.append(key)
    return sorted((seen[k] for k in order), key=lambda x: (x[1] != '/', x[1]))


def build_disks(mounts, tree, sizes, dev_knames=None):
    """orbit.inventory disks: [{name: mount point, size_gb, free_gb (free for normal users), media}]."""
    knames = {}
    tops = {}
    for n, top in walk_tree(tree):
        knames.setdefault(n['kname'], top)
        if n.get('mountpoint'):
            tops.setdefault(n['mountpoint'], top)
    out = []
    for dev, mp, fs in mounts:
        s = sizes.get(mp)
        if not s:
            continue
        kname = (dev_knames or {}).get(dev) or os.path.basename(dev)
        top = knames.get(kname) or tops.get(mp)
        out.append({'name': mp, 'size_gb': round(s[0] / GIB, 1), 'free_gb': round(s[1] / GIB, 1),
                    'media': media_of(top), 'device': dev, 'fstype': fs})
    return out


def build_physical_disks(tree, smart):
    """orbit.inventory physical_disks with the disk-health fields of agent 0.2.3 (from smartctl, root data)."""
    disks = (smart or {}).get('disks') or {}
    out = []
    for d in tree:
        name = d.get('kname') or d.get('name') or ''
        if d.get('type') != 'disk' or re.match(r'^(loop|ram|zram|sr|fd|nbd|md)', name) or d.get('size', 0) <= 0:
            continue
        e = {'model': d.get('model'), 'serial': d.get('serial'), 'size_gb': round(d['size'] / GIB, 1),
             'media': media_of(d), 'health': 'unknown', 'operational_status': None, 'predict_failure': None,
             'temperature_c': None, 'wear_pct': None, 'power_on_hours': None, 'read_errors': None,
             'write_errors': None, 'name': name}
        s = disks.get(name)
        if isinstance(s, dict):
            for k in ('health', 'operational_status', 'predict_failure', 'temperature_c', 'wear_pct',
                      'power_on_hours', 'read_errors', 'write_errors'):
                if s.get(k) is not None:
                    e[k] = s[k]
            if not e['serial'] and s.get('serial'):
                e['serial'] = s['serial']
        out.append(e)
    return out


def parse_smartctl(text):
    """One disk from "smartctl -j -H -A" (smartmontools 7+), or the health line of older text output."""
    out = {'health': 'unknown', 'operational_status': None, 'predict_failure': None, 'temperature_c': None,
           'wear_pct': None, 'power_on_hours': None, 'read_errors': None, 'write_errors': None, 'serial': None}
    try:
        j = json.loads(text or '')
    except ValueError:
        j = None
    if isinstance(j, dict):
        passed = (j.get('smart_status') or {}).get('passed') if isinstance(j.get('smart_status'), dict) else None
        if passed is True:
            out.update(health='healthy', operational_status='OK', predict_failure=False)
        elif passed is False:
            out.update(health='unhealthy', operational_status='Predictive Failure', predict_failure=True)
        temp = (j.get('temperature') or {}).get('current') if isinstance(j.get('temperature'), dict) else None
        if to_int(temp) and to_int(temp) > 0:
            out['temperature_c'] = to_int(temp)
        hours = (j.get('power_on_time') or {}).get('hours') if isinstance(j.get('power_on_time'), dict) else None
        out['power_on_hours'] = to_int(hours)
        nv = j.get('nvme_smart_health_information_log')
        if isinstance(nv, dict):
            out['wear_pct'] = to_int(nv.get('percentage_used'))
            out['read_errors'] = to_int(nv.get('media_errors'))
            if out['temperature_c'] is None and to_int(nv.get('temperature')):
                out['temperature_c'] = to_int(nv.get('temperature'))
        table = ((j.get('ata_smart_attributes') or {}).get('table')
                 if isinstance(j.get('ata_smart_attributes'), dict) else None) or []
        for a in table:
            if isinstance(a, dict) and a.get('id') == 187:
                out['read_errors'] = to_int((a.get('raw') or {}).get('value'))
        out['serial'] = clean_text(j.get('serial_number'))
        return out
    t = text or ''
    m = re.search(r'SMART overall-health self-assessment test result:\s*(\S+)|SMART Health Status:\s*(\S+)', t)
    if m:
        word = (m.group(1) or m.group(2) or '').upper()
        if word in ('PASSED', 'OK'):
            out.update(health='healthy', operational_status='OK', predict_failure=False)
        elif word:
            out.update(health='unhealthy', operational_status='Predictive Failure', predict_failure=True)
    return out


PNP_MAKERS = {'DEL': 'Dell', 'SAM': 'Samsung', 'SEC': 'Samsung', 'ACR': 'Acer', 'AUS': 'ASUS', 'LEN': 'Lenovo',
              'HWP': 'HP', 'HPN': 'HP', 'GSM': 'LG', 'LGD': 'LG', 'BNQ': 'BenQ', 'PHL': 'Philips', 'VSC': 'ViewSonic',
              'AOC': 'AOC', 'SNY': 'Sony', 'ENC': 'EIZO', 'NEC': 'NEC', 'IVM': 'iiyama', 'MSI': 'MSI',
              'GBT': 'Gigabyte', 'HKC': 'HKC', 'AUO': 'AU Optronics', 'BOE': 'BOE', 'CMN': 'Innolux', 'SHP': 'Sharp',
              'MEI': 'Panasonic', 'FUS': 'Fujitsu', 'APP': 'Apple', 'HSD': 'Hannspree', 'XMI': 'Xiaomi'}


def parse_edid(data):
    """One monitor from its EDID (/sys/class/drm/*/edid, readable by every user)."""
    if not data or len(data) < 128 or data[:8] != b'\x00\xff\xff\xff\xff\xff\xff\x00':
        return None
    v = (data[8] << 8) | data[9]
    code = ''.join(chr(((v >> s) & 31) + 64) for s in (10, 5, 0))
    model = serial = None
    for off in (54, 72, 90, 108):
        blk = data[off:off + 18]
        if len(blk) == 18 and blk[0] == 0 and blk[1] == 0 and blk[2] == 0:
            txt = blk[5:18].split(b'\n')[0].decode('ascii', 'replace').strip()
            if blk[3] == 0xFC and txt:
                model = txt
            elif blk[3] == 0xFF and txt:
                serial = txt
    if not serial:
        num = struct.unpack('<I', data[12:16])[0]
        if num:
            serial = str(num)
    if serial and re.match(r'^0+$', serial):
        serial = None
    year = data[17] + 1990
    return {'manufacturer': PNP_MAKERS.get(code, code), 'model': model, 'serial': serial,
            'year': year if 1990 <= year <= 2100 else None}


INPUT_SKIP_RE = re.compile(r'virtual|xrdp|vnc|spice|power button|sleep button|lid switch|video bus|pc speaker|'
                           r'hda |hdmi|headphone|wmi hotkeys|consumer control|system control', re.I)


def parse_input_devices(text):
    """Keyboards and mice from /proc/bus/input/devices: {keyboards: [{name}], mice: [{name}]}."""
    kb = {}
    mice = {}
    for block in re.split(r'\n\s*\n', text or ''):
        name = None
        handlers = []
        ev = 0
        for line in block.splitlines():
            if line.startswith('N: Name='):
                name = line[8:].strip().strip('"').strip()
            elif line.startswith('H: Handlers='):
                handlers = line[12:].split()
            elif line.startswith('B: EV='):
                try:
                    ev = int(line[6:].strip(), 16)
                except ValueError:
                    ev = 0
        if not name or INPUT_SKIP_RE.search(name):
            continue
        if 'kbd' in handlers and ev & 0x100000:   # EV_REP: a real keyboard, not a power button
            kb.setdefault(name.lower(), {'name': name})
        if any(re.match(r'^mouse\d+$', h) for h in handlers):
            mice.setdefault(name.lower(), {'name': name})
    return {'keyboards': list(kb.values()), 'mice': list(mice.values())}


def strip_userinfo(uri):
    """Drops "user:password@" from a printer URI (smb://user:pass@server/printer)."""
    return re.sub(r'^([A-Za-z][\w+.-]*://)[^/@]*@', r'\1', uri or '')


def parse_lpstat(v_text, d_text):
    """CUPS printers from "lpstat -v" and "lpstat -d": [{name, driver, port, network, default, shared}]."""
    default = None
    m = re.search(r'system default destination:\s*(\S+)', d_text or '')
    if m:
        default = m.group(1)
    out = []
    for line in (v_text or '').splitlines():
        m = re.match(r'^device for (\S+?):\s*(\S+)\s*$', line.strip())
        if not m:
            continue
        name, uri = m.group(1), strip_userinfo(m.group(2))
        scheme = uri.split(':', 1)[0].lower()
        if scheme in ('cups-pdf', 'cups-brf'):
            continue
        network = scheme in ('ipp', 'ipps', 'http', 'https', 'socket', 'lpd', 'smb', 'dnssd', 'implicitclass') or \
            uri.startswith('hp:/net') or uri.startswith('hpfax:/net')
        out.append({'name': name, 'driver': None, 'port': uri, 'network': bool(network), 'default': name == default,
                    'shared': None})
    return out[:50]


def parse_iw_link(text):
    """Wi-Fi link from "iw dev <card> link": SSID, signal, band and link speeds (never keys or saved networks)."""
    w = {'ssid': None, 'signal_pct': None, 'band': None, 'rx_mbps': None, 'tx_mbps': None}
    if not text or 'Not connected' in text:
        return w
    for line in text.splitlines():
        s = line.strip()
        try:
            if s.startswith('SSID:'):
                w['ssid'] = s[5:].strip()[:64] or None
            elif s.startswith('freq:'):
                f = float(s[5:].split()[0])
                w['band'] = '6 GHz' if f >= 5925 else ('5 GHz' if f >= 4900 else '2.4 GHz')
            elif s.startswith('signal:'):
                dbm = float(s[7:].split()[0])
                w['signal_pct'] = max(0, min(100, int(round(2 * (dbm + 100)))))
            elif s.startswith('rx bitrate:'):
                w['rx_mbps'] = round(float(s.split()[2]), 1)
            elif s.startswith('tx bitrate:'):
                w['tx_mbps'] = round(float(s.split()[2]), 1)
        except (ValueError, IndexError):
            continue
    return w


def parse_dmi_public(base='/sys/class/dmi/id'):
    out = {}
    for k in ('sys_vendor', 'product_name', 'product_version', 'bios_vendor', 'bios_version', 'board_vendor',
              'board_name', 'chassis_type', 'chassis_vendor'):
        out[k] = clean_dmi(read_line(os.path.join(base, k)))
    return out


def read_dmi_private(base='/sys/class/dmi/id'):
    """The serials only root can read (mode 0400)."""
    return {'bios_serial': clean_text(read_line(os.path.join(base, 'product_serial'))),
            'system_uuid': clean_text(read_line(os.path.join(base, 'product_uuid'))),
            'baseboard_serial': clean_text(read_line(os.path.join(base, 'board_serial'))),
            'chassis_serial': clean_text(read_line(os.path.join(base, 'chassis_serial')))}


def devicetree_serial():
    t = read_text('/sys/firmware/devicetree/base/serial-number', 256)
    return clean_text(t)


def list_physical_nics(base='/sys/class/net'):
    out = []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for name in names:
        p = os.path.join(base, name)
        if not os.path.exists(os.path.join(p, 'device')) or read_line(os.path.join(p, 'type')) != '1':
            continue
        out.append({'name': name, 'mac': (read_line(os.path.join(p, 'address')) or '').upper(),
                    'ifindex': to_int(read_line(os.path.join(p, 'ifindex'))) or 0,
                    'wireless': os.path.isdir(os.path.join(p, 'wireless')) or os.path.exists(os.path.join(p, 'phy80211')),
                    'assign_type': read_line(os.path.join(p, 'addr_assign_type'))})
    return out


def identity_inputs():
    """The serials for the device key: straight from DMI as root, else the root data file, else nothing
    (then the installer's recorded key is used, so the key never flips because the root data is missing)."""
    if is_root():
        d = read_dmi_private()
        d['source'] = 'dmi'
        return d
    hw = read_root_part('hw')
    if hw and isinstance(hw.get('dmi'), dict):
        d = dict(hw['dmi'])
        d['source'] = 'root_data'
        return d
    return {'source': None}


def installed_state():
    o = load_json(INSTALLED_FILE)
    return o if isinstance(o, dict) else {}


def device_key_now(identity=None, nics=None):
    ident = identity if identity is not None else identity_inputs()
    nics = nics if nics is not None else list_physical_nics()
    if ident.get('source') is None:
        k = installed_state().get('device_key')
        if k:
            return str(k), 'installed'
    return pick_device_key(clean_text(ident.get('bios_serial')), clean_uuid(ident.get('system_uuid')),
                           clean_text(ident.get('baseboard_serial')), pick_first_mac(nics), devicetree_serial())


def has_display_manager():
    return os.path.lexists('/etc/systemd/system/display-manager.service')


def detect_role(chassis, display_manager):
    """pc or server (HostMetadata orbit;linux;<role>): rack/server chassis -> server; a display manager (desktop
    login screen) or a laptop -> pc; anything else -> server."""
    if chassis in ('rack', 'server'):
        return 'server'
    if display_manager or chassis == 'laptop':
        return 'pc'
    return 'server'


def arch_bits(machine):
    m = (machine or '').lower()
    if m in ('x86_64', 'amd64', 'aarch64', 'arm64', 'ppc64le', 'ppc64', 's390x', 'riscv64', 'loongarch64'):
        return '64-bit'
    if m:
        return '32-bit'
    return None


def install_date_guess(paths=('/var/log/installer', '/root/anaconda-ks.cfg', '/lost+found', '/etc/machine-id')):
    best = None
    for p in paths:
        try:
            t = os.stat(p).st_mtime
        except OSError:
            continue
        if t > 946684800 and (best is None or t < best):
            best = t
    return best


def build_inventory(raw):
    """orbit.inventory from the gathered raw inputs (see collect_inventory)."""
    now = raw.get('now') or time.time()
    osr = parse_os_release(raw.get('os_release'))
    dmi = raw.get('dmi') or {}
    ident = raw.get('identity') or {}
    bios_serial = clean_text(ident.get('bios_serial'))
    uuid = clean_uuid(ident.get('system_uuid'))
    board = clean_text(ident.get('baseboard_serial'))
    if ident.get('source') is None and raw.get('installed_key'):
        key, key_source = str(raw['installed_key']), 'installed'
    else:
        key, key_source = pick_device_key(bios_serial, uuid, board, pick_first_mac(raw.get('nics') or []),
                                          raw.get('devicetree_serial'))
    # L10: installed with another machine's key = a copy of its disk image (the installer renews the identity).
    copied = copied_from_key(raw.get('installed_key'), ident, raw.get('nics'), key if key_source != 'installed' else None,
                             raw.get('devicetree_serial'))
    renewed = not copied and bool(raw.get('installed_copied_from'))
    copied = copied or raw.get('installed_copied_from') or None
    types = [int(dmi['chassis_type'])] if (dmi.get('chassis_type') or '').isdigit() else []
    chassis = chassis_name(types, '%s %s' % (dmi.get('sys_vendor') or '', dmi.get('product_name') or ''),
                           raw.get('virt'))
    role = detect_role(chassis, raw.get('display_manager'))
    cpu, cores, threads = parse_cpuinfo(raw.get('cpuinfo'))
    cpu = cpu or parse_lscpu_model(raw.get('lscpu'))
    if not threads:
        threads = raw.get('cpu_count') or 0
        cores = cores or threads
    modules = raw.get('memory_modules') or []
    mem = parse_meminfo(raw.get('meminfo'))
    if modules:
        ram_gb = round(sum(m.get('size_gb') or 0 for m in modules), 1)
    else:
        ram_gb = round(mem.get('MemTotal', 0) * 1024 / GIB, 1) or None
    tree = parse_lsblk(raw.get('lsblk'))
    sessions = raw.get('sessions') or []
    console = next((s['user'] for s in sessions if s.get('seat') == 'seat0' and s.get('active')), None)
    btime = raw.get('btime')
    uptime = to_int(raw.get('uptime'))
    monitors = [m for m in (parse_edid(e) for e in raw.get('edids') or []) if m]
    printers = parse_lpstat(raw.get('lpstat_v'), raw.get('lpstat_d'))
    kinds = raw.get('link_kinds') or set()
    kind = 'both' if {'wifi', 'ethernet'} <= set(kinds) else ('wifi' if 'wifi' in kinds else
                                                             ('ethernet' if 'ethernet' in kinds else 'none'))
    wifi = parse_iw_link(raw.get('iw_link')) if 'wifi' in kinds else None
    domain = raw.get('domain')
    result = {
        'hostname': raw.get('hostname'),
        'fqdn': raw.get('fqdn') or raw.get('hostname'),
        'domain': domain,
        'workgroup': None,
        'part_of_domain': bool(domain),
        'logged_in_user': console,
        'manufacturer': dmi.get('sys_vendor'),
        'model': dmi.get('product_name'),
        'bios_serial': bios_serial,
        'bios_serial_is_placeholder': not is_real_id(bios_serial),
        'system_uuid': uuid,
        'baseboard_serial': board,
        'device_key': key,
        'device_key_source': key_source,
        'bios_version': dmi.get('bios_version'),
        'chassis': chassis,
        'chassis_types': types,
        'cpu': cpu,
        'cpu_cores': cores,
        'cpu_threads': threads,
        'ram_gb': ram_gb,
        'memory_modules': modules,
        'disks': build_disks(raw.get('mounts') or [], tree, raw.get('fs_sizes') or {}, raw.get('dev_knames')),
        'physical_disks': build_physical_disks(tree, raw.get('smart')),
        'os': {
            'name': osr.get('PRETTY_NAME') or osr.get('NAME') or 'Linux',
            'version': osr.get('VERSION_ID'),
            'display_version': None,
            'build': raw.get('kernel'),
            'architecture': arch_bits(raw.get('machine')),
            'product_type': 'workstation' if role == 'pc' else 'server',
            'install_date': iso_or_none(raw.get('install_date')),
            'last_boot_at': iso_or_none(btime),
            'family': 'linux',
            'id': osr.get('ID'),
            'id_like': osr.get('ID_LIKE'),
            'codename': osr.get('VERSION_CODENAME') or osr.get('UBUNTU_CODENAME'),
            'kernel': raw.get('kernel'),
            'machine': raw.get('machine'),
        },
        'monitors': monitors,
        'peripherals': parse_input_devices(raw.get('input_devices')),
        'printers': printers,
        'network_link': {'kind': kind, 'wifi': wifi},
        'uptime_seconds': uptime,
        'mesh_node_id': raw.get('mesh_node_id'),
        'copied_from': copied,
        'identity_renewed': renewed,
        'agent_version': raw.get('agent_version') or AGENT_VERSION_FALLBACK,
        'platform': 'linux',
        'role': role,
        'root_data_age_s': raw.get('root_data_age_s'),
        'collected_at': now_iso(now),
    }
    return result


def lsblk_text():
    for cols in ('NAME,KNAME,TYPE,SIZE,ROTA,TRAN,MODEL,SERIAL,MOUNTPOINT,FSTYPE', 'NAME,KNAME,TYPE,SIZE,ROTA,MODEL,MOUNTPOINT'):
        rc, out = run(['lsblk', '-J', '-b', '-o', cols], 5)
        if rc == 0 and out.strip().startswith('{'):
            return out
    return ''


def fs_sizes(mounts):
    sizes = {}
    for dev, mp, fs in mounts:
        try:
            st = os.statvfs(mp)
        except OSError:
            continue
        sizes[mp] = (st.f_blocks * st.f_frsize, st.f_bavail * st.f_frsize)
    return sizes


def edid_blobs():
    out = []
    for status in sorted(glob.glob('/sys/class/drm/card*-*/status')):
        if read_line(status) != 'connected':
            continue
        data = read_bytes(os.path.join(os.path.dirname(status), 'edid'), 4096)
        if data:
            out.append(data)
    return out[:16]


def link_kinds(links):
    kinds = set()
    wifi_name = None
    for l in links:
        name = l['ifname']
        if not is_up(l) or VIRTUAL_IF_RE.match(name) or not os.path.exists('/sys/class/net/%s/device' % name):
            continue
        if os.path.isdir('/sys/class/net/%s/wireless' % name) or os.path.exists('/sys/class/net/%s/phy80211' % name):
            kinds.add('wifi')
            wifi_name = wifi_name or name
        else:
            kinds.add('ethernet')
    return kinds, wifi_name


def kerberos_realm():
    """A Linux PC joined to a domain (SSSD / Winbind): the default realm, else None."""
    if not (os.path.exists('/etc/sssd/sssd.conf') or os.path.exists('/var/lib/samba/private/secrets.tdb')):
        return None
    m = re.search(r'^\s*default_realm\s*=\s*(\S+)', read_text('/etc/krb5.conf', 65536) or '', re.M)
    return m.group(1) if m else 'unknown'


def collect_inventory():
    g = Gather()
    hw = read_root_part('hw') or {}
    mounts = g.get('mounts', lambda: select_mounts(read_text('/proc/self/mounts')), [])
    links = g.get('links', read_links, [])
    kinds, wifi_name = g.get('link kinds', lambda: link_kinds(links), (set(), None))
    lp = which('lpstat')
    ident = g.get('identity', identity_inputs, {'source': None})
    cpuinfo = read_text('/proc/cpuinfo') or ''
    raw = {
        'now': time.time(),
        'hostname': short_hostname(),
        'fqdn': socket.gethostname() if '.' in socket.gethostname() else None,
        'domain': g.get('domain', kerberos_realm),
        'os_release': read_text('/etc/os-release') or read_text('/usr/lib/os-release'),
        'dmi': g.get('dmi', parse_dmi_public, {}),
        'identity': ident,
        'installed_key': installed_state().get('device_key'),
        'installed_copied_from': installed_state().get('copied_from'),
        'nics': g.get('nics', list_physical_nics, []),
        'devicetree_serial': g.get('dt serial', devicetree_serial),
        'virt': g.get('virt', lambda: run(['systemd-detect-virt', '--vm'], 3)[1].strip()),
        'display_manager': has_display_manager(),
        'cpuinfo': cpuinfo,
        'lscpu': '' if 'model name' in cpuinfo else run(['lscpu'], 3)[1],
        'cpu_count': os.cpu_count(),
        'meminfo': read_text('/proc/meminfo'),
        'memory_modules': (parse_dmidecode_memory(run(['dmidecode', '-t', '17'], 5)[1]) if is_root()
                           else hw.get('memory_modules') or []),
        'lsblk': g.get('lsblk', lsblk_text, ''),
        'mounts': mounts,
        'fs_sizes': g.get('statvfs', lambda: fs_sizes(mounts), {}),
        'dev_knames': {d: os.path.basename(os.path.realpath(d)) for d, mp, fs in mounts if d.startswith('/dev/')},
        'smart': read_root_part('smart'),
        'sessions': g.get('sessions', lambda: list_sessions()[0], []),
        'btime': boot_time(),
        'uptime': (read_text('/proc/uptime') or '0').split()[0],
        'kernel': os.uname().release,
        'machine': os.uname().machine,
        'install_date': hw.get('install_date') or install_date_guess(),
        'edids': g.get('monitors', edid_blobs, []),
        'input_devices': read_text('/proc/bus/input/devices'),
        'lpstat_v': run(['lpstat', '-v'], 3)[1] if lp else '',
        'lpstat_d': run(['lpstat', '-d'], 3)[1] if lp else '',
        'link_kinds': kinds,
        'iw_link': run(['iw', 'dev', wifi_name, 'link'], 3)[1] if wifi_name else '',
        'mesh_node_id': (read_root_part('mesh') or {}).get('mesh_node_id'),
        'agent_version': agent_version(),
        'root_data_age_s': part_age(hw),
    }
    out = build_inventory(raw)
    if g.warnings:
        out['warnings'] = g.warnings[:10]
    return out


# ================================================================ network: interfaces, routes, neighbours

VIRTUAL_IF_RE = re.compile(r'^(docker\d*|br-[0-9a-f]{6,}|veth\w*|virbr\d+(-nic)?|vboxnet\d+|vmnet\d+|lxcbr\d+|'
                           r'lxdbr\d+|podman\d+|cni\w*|flannel\w*|cali\w*|kube\w*|vxlan\w*|genev\w*|dummy\d*|'
                           r'tun\d+|tap\w*|wg\w*|ppp\d+|zt\w*|tailscale\d*|nordlynx|ipsec\w*|gre\w*|sit\d+|'
                           r'ip6tnl\w*|tunl\d+|ip_vti\w*|nlmon\w*|erspan\w*|ip6gre\w*)$')
NOISE_IF_RE = re.compile(r'^(veth\w*|cali\w*|flannel\w*|cni\w*|vxlan\w*|genev\w*|dummy\d*|nlmon\w*|ip_vti\w*|'
                         r'gre0|gretap0|erspan0|sit0|ip6tnl0|tunl0|ip6gre0)$')
VPN_IF_RE = re.compile(r'^(tun|tap|wg|ppp|zt|tailscale|nordlynx|ipsec)')


def iface_description(name, model=None, driver=None, wireless=False):
    """A text like the Windows adapter description. Tunnels and container / VM bridges get words the backend's
    VPN / virtual-adapter filter knows ("VPN", "host-only"), so their networks are not taken for office LANs."""
    if VPN_IF_RE.match(name):
        return 'VPN tunnel (%s)' % name
    if VIRTUAL_IF_RE.match(name):
        return 'Virtual bridge for containers or VMs (host-only)'
    if model:
        return model[:160]
    if driver:
        return '%s %s' % (driver, 'Wi-Fi' if wireless else 'Ethernet')
    return name


def _norm_link(x):
    addrs = []
    for a in x.get('addr_info') or []:
        if not isinstance(a, dict) or not a.get('local') or a.get('family') not in ('inet', 'inet6'):
            continue
        addrs.append({'family': 'ipv4' if a['family'] == 'inet' else 'ipv6', 'ip': str(a['local']),
                      'prefix': to_int(a.get('prefixlen')), 'dynamic': bool(a.get('dynamic')), 'scope': a.get('scope')})
    mac = (x.get('address') or '').upper()
    return {'ifindex': to_int(x.get('ifindex')), 'ifname': str(x.get('ifname')), 'flags': list(x.get('flags') or []),
            'operstate': x.get('operstate'), 'link_type': x.get('link_type'),
            'mac': mac if MAC_RE.match(mac) and mac != '00:00:00:00:00:00' else None, 'addrs': addrs}


def parse_ip_addr(text, link_text=None):
    """"ip -j addr" (iproute2 4.13+) -> [{ifindex, ifname, flags, operstate, link_type, mac, addrs}].
    Falls back to the text of "ip -o addr" (+ "ip -o link")."""
    t = (text or '').strip()
    if t.startswith('['):
        try:
            data = json.loads(t)
        except ValueError:
            data = None
        if isinstance(data, list):
            return [_norm_link(x) for x in data if isinstance(x, dict) and x.get('ifname')]
    return parse_ip_addr_text(t, link_text)


def parse_ip_addr_text(addr_text, link_text=None):
    links = {}
    for line in (link_text or '').splitlines():
        m = re.match(r'^(\d+):\s+([^:@\s]+)(?:@\S+)?:\s+<([^>]*)>', line)
        if not m:
            continue
        mac = re.search(r'link/(\S+)\s+([0-9a-fA-F:]{17})', line)
        st = re.search(r'\bstate (\S+)', line)
        links[m.group(2)] = {'ifindex': int(m.group(1)), 'ifname': m.group(2), 'flags': m.group(3).split(','),
                             'operstate': st.group(1) if st else None,
                             'link_type': (mac.group(1) if mac else ('loopback' if 'LOOPBACK' in m.group(3) else None)),
                             'mac': mac.group(2).upper() if mac and mac.group(2) != '00:00:00:00:00:00' else None,
                             'addrs': []}
    for line in (addr_text or '').splitlines():
        m = re.match(r'^(\d+):\s+(\S+)\s+(inet6?)\s+([0-9a-fA-F.:]+)/(\d+)', line)
        if not m:
            continue
        name = m.group(2)
        l = links.setdefault(name, {'ifindex': int(m.group(1)), 'ifname': name, 'flags': ['UP', 'LOWER_UP'],
                                    'operstate': 'UNKNOWN', 'link_type': 'loopback' if name == 'lo' else 'ether',
                                    'mac': None, 'addrs': []})
        l['addrs'].append({'family': 'ipv4' if m.group(3) == 'inet' else 'ipv6', 'ip': m.group(4),
                           'prefix': int(m.group(5)), 'dynamic': ' dynamic ' in line + ' ',
                           'scope': (re.search(r'scope (\S+)', line) or [None, None])[1]})
    return sorted(links.values(), key=lambda l: l['ifindex'] or 0)


def is_up(link):
    f = link.get('flags') or []
    if 'UP' not in f or 'NO-CARRIER' in f:
        return False
    return link.get('operstate') in ('UP', 'UNKNOWN', None) or 'LOWER_UP' in f


def is_loopback(link):
    return link.get('link_type') == 'loopback' or 'LOOPBACK' in (link.get('flags') or [])


def parse_proc_route(text):
    """IPv4 default gateways from /proc/net/route: ({interface: gateway}, the default gateway with the lowest
    metric)."""
    best = {}
    for line in (text or '').splitlines()[1:]:
        p = line.split()
        if len(p) < 8:
            continue
        try:
            flags, metric = int(p[3], 16), int(p[6])
            if p[1] != '00000000' or p[7] != '00000000' or not (flags & 0x1) or not (flags & 0x2):
                continue
            ip = socket.inet_ntoa(struct.pack('<I', int(p[2], 16)))
        except (ValueError, struct.error):
            continue
        if p[0] not in best or metric < best[p[0]][1]:
            best[p[0]] = (ip, metric)
    overall = min(best.values(), key=lambda v: v[1])[0] if best else None
    return dict((k, v[0]) for k, v in best.items()), overall


def parse_ipv6_route(text):
    """IPv6 default gateways from /proc/net/ipv6_route: {interface: gateway}."""
    best = {}
    for line in (text or '').splitlines():
        p = line.split()
        if len(p) < 10 or p[0] != '0' * 32 or p[1] != '00' or p[4] == '0' * 32:
            continue
        try:
            ip = str(ipaddress.IPv6Address(binascii.unhexlify(p[4])))
            metric = int(p[5], 16)
        except (ValueError, binascii.Error):
            continue
        if p[9] not in best or metric < best[p[9]][1]:
            best[p[9]] = (ip, metric)
    return dict((k, v[0]) for k, v in best.items())


def build_ips(links, gw4, gw6, info=None):
    """orbit.ips: every IPv4 and non-link-local IPv6 address of the cards that are up (loopback, container veths
    and similar noise left out), IPv4 with a gateway first so item 0 is the primary IP."""
    info = info or {}
    rows = []
    for l in links:
        name = l['ifname']
        if not is_up(l) or is_loopback(l) or NOISE_IF_RE.match(name):
            continue
        meta = info.get(name) or {}
        desc = iface_description(name, meta.get('model'), meta.get('driver'), meta.get('wireless'))
        dhcp = any(a['dynamic'] for a in l['addrs'] if a['family'] == 'ipv4')
        for a in l['addrs']:
            ip = a['ip'].split('%')[0]
            if a['family'] == 'ipv6':
                try:
                    addr = ipaddress.IPv6Address(ip)
                except ValueError:
                    continue
                if addr.is_link_local or addr.is_loopback:
                    continue
            elif ip.startswith('127.'):
                continue
            v4 = a['family'] == 'ipv4'
            rows.append({'interface': name, 'description': desc, 'family': a['family'], 'ip': ip,
                         'prefix': a['prefix'], 'mac': l.get('mac'),
                         'gateway': (gw4 if v4 else gw6).get(name), 'dhcp': dhcp,
                         'apipa': bool(v4 and ip.startswith('169.254.')), 'speed_mbps': meta.get('speed')})
    rows.sort(key=lambda r: (0 if r['family'] == 'ipv4' and r['gateway'] else (1 if r['family'] == 'ipv4' else 2),
                             r['interface']))
    return rows


def nic_info(links):
    """Per card: udev model name, driver, Wi-Fi or not, speed (all readable by every user)."""
    info = {}
    for l in links:
        name = l['ifname']
        base = '/sys/class/net/' + name
        model = None
        udev = read_text('/run/udev/data/n%s' % l.get('ifindex'), 65536) or ''
        vendor = re.search(r'^E:ID_VENDOR_FROM_DATABASE=(.+)$', udev, re.M)
        prod = re.search(r'^E:ID_MODEL_FROM_DATABASE=(.+)$', udev, re.M)
        if prod:
            model = ('%s %s' % (vendor.group(1).strip(), prod.group(1).strip())) if vendor else prod.group(1).strip()
        driver = None
        try:
            driver = os.path.basename(os.readlink(base + '/device/driver'))
        except OSError:
            pass
        speed = to_int(read_line(base + '/speed'))
        info[name] = {'model': model, 'driver': driver,
                      'wireless': os.path.isdir(base + '/wireless') or os.path.exists(base + '/phy80211'),
                      'speed': speed if speed and speed > 0 else None,
                      'physical': os.path.exists(base + '/device')}
    return info


def read_links():
    rc, out = run(['ip', '-j', 'addr'], 5)
    if rc == 0 and out.strip().startswith('['):
        return parse_ip_addr(out)
    return parse_ip_addr(run(['ip', '-o', 'addr', 'show'], 5)[1], run(['ip', '-o', 'link', 'show'], 5)[1])


def collect_ips():
    links = read_links()
    gw4, _ = parse_proc_route(read_text('/proc/net/route'))
    gw6 = parse_ipv6_route(read_text('/proc/net/ipv6_route'))
    return build_ips(links, gw4, gw6, nic_info(links))


NEIGH_STATES = {'REACHABLE': 'reachable', 'STALE': 'stale', 'DELAY': 'stale', 'PROBE': 'stale',
                'PERMANENT': 'permanent'}


def parse_ip_neigh(text):
    """"ip -j -4 neigh" (or the text form) -> [(ip, MAC, state word, interface)]; unusable states dropped."""
    rows = []
    t = (text or '').strip()
    if t.startswith('['):
        try:
            data = json.loads(t)
        except ValueError:
            data = []
        for x in data if isinstance(data, list) else []:
            if not isinstance(x, dict) or not x.get('dst') or not x.get('lladdr'):
                continue
            st = x.get('state')
            st = st if isinstance(st, list) else [st]
            word = next((NEIGH_STATES[s] for s in st if s in NEIGH_STATES), None)
            if word:
                rows.append((str(x['dst']), str(x['lladdr']).upper(), word, str(x.get('dev') or '')))
        return rows
    for line in t.splitlines():
        m = re.match(r'^(\d+\.\d+\.\d+\.\d+)\s+dev\s+(\S+)\s+lladdr\s+([0-9a-fA-F:]{17})\b.*?\s(\w+)\s*$', line)
        if m and m.group(4) in NEIGH_STATES:
            rows.append((m.group(1), m.group(3).upper(), NEIGH_STATES[m.group(4)], m.group(2)))
    return rows


def parse_proc_arp(text):
    """/proc/net/arp fallback (no reachability there: complete = stale, ATF_PERM = permanent)."""
    rows = []
    for line in (text or '').splitlines()[1:]:
        p = line.split()
        if len(p) < 6:
            continue
        try:
            flags = int(p[2], 16)
        except ValueError:
            continue
        if not flags & 0x2:
            continue
        rows.append((p[0], p[3].upper(), 'permanent' if flags & 0x4 else 'stale', p[5]))
    return rows


def lan_cards(links):
    """{interface: [IPv4Network]} of the cards on a real LAN (up, not virtual, prefix /8 to /30)."""
    cards = {}
    for l in links:
        if not is_up(l) or is_loopback(l) or VIRTUAL_IF_RE.match(l['ifname']):
            continue
        nets = []
        for a in l['addrs']:
            if a['family'] != 'ipv4' or a['ip'].startswith('169.254.') or not a['prefix'] or not 8 <= a['prefix'] <= 30:
                continue
            try:
                nets.append(ipaddress.IPv4Network('%s/%s' % (a['ip'], a['prefix']), strict=False))
            except ValueError:
                continue
        if nets:
            cards[l['ifname']] = nets
    return cards


def build_neighbors(rows, links, source, now=None, limit=1024):
    """orbit.neighbors: the IPv4 neighbour (ARP) table on the LAN cards, same filters as Windows."""
    cards = lan_cards(links)
    own = set(a['ip'] for l in links for a in l['addrs'] if a['family'] == 'ipv4')
    rank = {'reachable': 0, 'stale': 1, 'permanent': 2}
    seen = set()
    out = []
    for ip, mac, state, dev in rows:
        nets = cards.get(dev)
        if not nets or not MAC_RE.match(mac) or mac == '00:00:00:00:00:00' or int(mac[:2], 16) & 1:
            continue
        if ip in own or ip == '0.0.0.0' or ip.startswith('169.254.'):
            continue
        try:
            addr = ipaddress.IPv4Address(ip)
        except ValueError:
            continue
        if int(addr) >= 0xE0000000:
            continue
        if not any(addr in n and addr != n.network_address and addr != n.broadcast_address for n in nets):
            continue
        if (ip, mac) in seen:
            continue
        seen.add((ip, mac))
        out.append((rank[state], int(addr), {'ip': ip, 'mac': mac, 'state': state, 'interface': dev}))
    out.sort(key=lambda x: (x[0], x[1]))
    return {'collected_at': now_iso(now), 'source': source, 'neighbors': [x[2] for x in out[:max(0, limit)]]}


def collect_neighbors():
    links = read_links()
    rc, out = run(['ip', '-j', '-4', 'neigh', 'show'], 5)
    source = 'ip'
    if rc != 0 or not out.strip().startswith('['):
        rc, out = run(['ip', '-4', 'neigh', 'show'], 5)
    rows = parse_ip_neigh(out) if rc == 0 else []
    if rc != 0:
        source = 'proc'
        rows = parse_proc_arp(read_text('/proc/net/arp'))
    return build_neighbors(rows, links, source)


# ================================================================ internet state

OUTSIDE_CHECKS = ('tcp_1_1_1_1', 'tcp_8_8_8_8', 'http_msft')
INTERNET_CHECKS = OUTSIDE_CHECKS + ('gateway_ping', 'gateway_arp')   # the names of orbit.internet.detail (Windows)


def internet_state(checks, has_ip=True):
    """Same rule as Windows: 2 of the 3 outside checks -> internet_ok; else the gateway or 1 outside check ->
    lan_only; else offline (also with no usable IPv4)."""
    if not has_ip:
        return 'offline'
    outside = sum(1 for k in OUTSIDE_CHECKS if checks.get(k))
    if outside >= 2:
        return 'internet_ok'
    if checks.get('gateway_ping') or checks.get('gateway_arp') or outside >= 1:
        return 'lan_only'
    return 'offline'


def _tcp(ip, port, timeout):
    try:
        s = socket.create_connection((ip, port), timeout)
        s.close()
        return True
    except (OSError, socket.timeout):
        return False


def _http_msft(timeout):
    import urllib.request
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request('http://www.msftconnecttest.com/connecttest.txt',
                                     headers={'User-Agent': 'OrbitAgent'})
        resp = opener.open(req, timeout=timeout)
        body = resp.read(256).decode('ascii', 'replace')
        return resp.getcode() == 200 and body.strip() == 'Microsoft Connect Test'
    except Exception:
        return False


def _gateway_neigh_ok(gw):
    rc, out = run(['ip', '-j', 'neigh', 'show', gw], 2)
    if rc == 0 and out.strip().startswith('['):
        try:
            for x in json.loads(out):
                st = x.get('state') if isinstance(x, dict) else None
                st = st if isinstance(st, list) else [st]
                if 'REACHABLE' in st or 'PERMANENT' in st:
                    return True
        except ValueError:
            pass
        return False
    rc, out = run(['ip', 'neigh', 'show', gw], 2)
    return bool(re.search(r'\b(REACHABLE|PERMANENT)\b', out or ''))


def check_internet(timeout=1.5):
    links = read_links()
    gw4, gw = parse_proc_route(read_text('/proc/net/route'))
    ip = None
    for l in links:
        if not is_up(l) or is_loopback(l):
            continue
        v4 = [a['ip'] for a in l['addrs'] if a['family'] == 'ipv4' and not a['ip'].startswith('169.254.')]
        if v4 and (not ip or (gw and gw4.get(l['ifname']) == gw)):
            ip = v4[0]
    info = {'ip': ip, 'gateway': gw, 'checks': None}
    if not ip:
        return 'offline', info
    res = {}
    jobs = {'tcp_1_1_1_1': lambda: _tcp('1.1.1.1', 443, timeout), 'tcp_8_8_8_8': lambda: _tcp('8.8.8.8', 443, timeout),
            'http_msft': lambda: _http_msft(timeout)}
    if gw:
        jobs['gateway_ping'] = lambda: run(['ping', '-n', '-c', '1', '-W', '1', gw], 2)[0] == 0
    threads = []
    for k, fn in jobs.items():
        def worker(k=k, fn=fn):
            try:
                res[k] = bool(fn())
            except Exception:
                res[k] = False
        t = threading.Thread(target=worker)
        t.daemon = True
        t.start()
        threads.append(t)
    deadline = time.time() + timeout + 0.3
    for t in threads:
        t.join(max(0.0, deadline - time.time()))
    checks = dict((k, bool(res.get(k))) for k in INTERNET_CHECKS[:-1])
    checks['gateway_arp'] = bool(gw) and _gateway_neigh_ok(gw)
    info['checks'] = checks
    return internet_state(checks), info


def collect_internet():
    return check_internet()[0]


def collect_internet_detail():
    state, info = check_internet()
    info['state'] = state
    return info


# ================================================================ software

NOISE_PKG_RE = re.compile(
    r'^(lib(?!reoffice).*|.*-(dev|devel|doc|docs|dbg|dbgsym|debuginfo|debugsource|common|data|l10n|locale|locales|man|help|'
    r'tests?)|fonts?-.*|.*-fonts?|gir1\.2-.*|python3?-.*|perl-.*|.*-perl|ruby-.*|golang-.*|node-.*|'
    r'language-pack-.*|hunspell-.*|hyphen-.*|mythes-.*|'
    r'linux-(headers|modules|modules-extra|image|tools|objects|signatures|buildinfo|hwe)-\d.*|'
    r'kernel-(core|modules|modules-core|modules-extra|devel|headers|tools|tools-libs)|.*-firmware|firmware-.*|'
    r'xserver-xorg-(video|input)-.*|gstreamer.*|texlive-.*|tzdata.*|.*-locale-.*)$')
DISTRO_PUBLISHER_RE = re.compile(r'^(Ubuntu|Debian)$|red hat|rocky|almalinux|centos|fedora|oracle america', re.I)


def publisher_name(raw):
    low = (raw or '').lower()
    if not low or low in ('(none)',):
        return None
    if 'ubuntu' in low or 'canonical' in low:
        return 'Ubuntu'
    if 'debian' in low:
        return 'Debian'
    t = re.sub(r'\s*<[^>]*>', '', raw).strip()
    return t[:120] or None


def parse_dpkg_query(text):
    """dpkg-query -W -f='${Package}\\t${Version}\\t${Maintainer}\\t${db:Status-Abbrev}\\t${Architecture}\\n'."""
    out = []
    for line in (text or '').splitlines():
        p = line.split('\t')
        if len(p) < 4 or not p[0].strip():
            continue
        if len(p[3]) < 2 or p[3][1] != 'i':
            continue   # only installed packages ("ii", "hi")
        out.append({'name': p[0].strip(), 'version': p[1].strip(), 'maintainer': p[2].strip(),
                    'arch': p[4].strip() if len(p) > 4 else ''})
    return out


def parse_extended_states(text):
    """Packages apt installed only as dependencies (/var/lib/apt/extended_states, Auto-Installed: 1)."""
    auto = set()
    name = arch = None
    for line in (text or '').splitlines() + ['']:
        if not line.strip():
            name = arch = None
        elif line.startswith('Package:'):
            name = line.split(':', 1)[1].strip()
        elif line.startswith('Architecture:'):
            arch = line.split(':', 1)[1].strip()
        elif line.startswith('Auto-Installed:') and line.split(':', 1)[1].strip() == '1' and name:
            auto.add(name)
            if arch:
                auto.add('%s:%s' % (name, arch))
    return auto


def parse_rpm_qa(text):
    """rpm -qa --qf '%{NAME}\\t%{VERSION}-%{RELEASE}\\t%{VENDOR}\\t%{INSTALLTIME}\\t%{ARCH}\\n'."""
    out = []
    for line in (text or '').splitlines():
        p = line.split('\t')
        if len(p) < 4 or not p[0].strip() or p[0] == 'gpg-pubkey':
            continue
        out.append({'name': p[0].strip(), 'version': p[1].strip(), 'vendor': p[2].strip(),
                    'installtime': to_int(p[3]), 'arch': p[4].strip() if len(p) > 4 else ''})
    return out


def parse_snap_list(text):
    out = []
    for line in (text or '').splitlines()[1:]:
        p = line.split()
        if len(p) < 4:
            continue
        notes = p[-1] if len(p) >= 6 else '-'
        if set(notes.split(',')) & {'base', 'core', 'snapd', 'disabled'}:
            continue
        pub = p[-2] if len(p) >= 6 else None
        pub = re.sub(r'[✓✴*]+$', '', pub or '').strip() or None
        out.append({'name': p[0], 'version': p[1], 'publisher': None if pub in ('-', None) else pub})
    return out


def parse_flatpak_list(text):
    """flatpak list --app --columns=name,application,version,origin (tab-separated)."""
    out = []
    for line in (text or '').splitlines():
        p = line.split('\t')
        if len(p) < 2 or not p[0].strip():
            continue
        out.append({'name': p[0].strip(), 'version': (p[2].strip() if len(p) > 2 else '') or None,
                    'origin': p[3].strip() if len(p) > 3 else None})
    return out


def software_size_guard(items, limit=MAX_JSON):
    """Keeps orbit.software under the Zabbix text limit. In this order: library / documentation / font / kernel
    module packages go, then distribution publishers and the install dates of distribution packages, then the
    last distribution packages. Third-party packages (what the new-software alert looks for) always stay."""
    if json_size(items) <= limit:
        return items
    items = [i for i in items if not (i.get('source') in ('dpkg', 'rpm') and NOISE_PKG_RE.match(i['name']))]
    if json_size(items) <= limit:
        return items
    distro = [i.get('source') in ('dpkg', 'rpm') and
              (not i.get('publisher') or bool(DISTRO_PUBLISHER_RE.search(i['publisher']))) for i in items]
    for i, d in zip(items, distro):
        if d:
            i['publisher'] = None
    if json_size(items) <= limit:
        return items
    for i, d in zip(items, distro):
        if d:
            i['installed_on'] = None
        i.pop('source', None)
    if json_size(items) <= limit:
        return items
    keep = [i for i, d in zip(items, distro) if not d]
    size = json_size(keep)
    for i, d in zip(items, distro):
        if d:
            n = json_size(i) + 1
            if size + n > limit:
                break
            keep.append(i)
            size += n
    keep.sort(key=lambda i: i['name'].lower())
    return keep


def build_software(raw):
    """orbit.software: [{name, version, publisher, installed_on, scope: "machine", source}]. dpkg packages that apt
    installed only as dependencies are left out (like libraries on Windows), plus snaps and flatpak apps."""
    items = []
    seen = set()

    def add(name, ver, pub, date, source):
        key = (name.lower(), ver or '')
        if key in seen:
            return
        seen.add(key)
        items.append({'name': name, 'version': ver or None, 'publisher': pub, 'installed_on': date,
                      'scope': 'machine', 'source': source})
    if raw.get('dpkg'):
        auto = parse_extended_states(raw.get('extended_states'))
        dates = raw.get('dpkg_dates') or {}
        for p in parse_dpkg_query(raw['dpkg']):
            if p['name'] in auto or ('%s:%s' % (p['name'], p['arch'])) in auto:
                continue
            add(p['name'], p['version'], publisher_name(p['maintainer']), dates.get(p['name']), 'dpkg')
    if raw.get('rpm'):
        for p in parse_rpm_qa(raw['rpm']):
            add(p['name'], p['version'], clean_text(p['vendor'], 120) if p['vendor'] != '(none)' else None,
                local_date(p['installtime']) if p['installtime'] else None, 'rpm')
    for s in parse_snap_list(raw.get('snap')):
        add(s['name'], s['version'], s['publisher'], None, 'snap')
    for f in parse_flatpak_list(raw.get('flatpak')):
        add(f['name'], f['version'], None, None, 'flatpak')
    items.sort(key=lambda i: i['name'].lower())
    return software_size_guard(items)


def dpkg_dates(names):
    """Last install / upgrade date of each package: the time of its file list in /var/lib/dpkg/info."""
    out = {}
    for n in names:
        for cand in ('/var/lib/dpkg/info/%s.list' % n, ) + tuple(glob.glob('/var/lib/dpkg/info/%s:*.list' % n)):
            try:
                out[n] = local_date(os.stat(cand).st_mtime)
                break
            except OSError:
                continue
    return out


def collect_software():
    raw = {}
    if which('dpkg-query'):
        # dpkg-query and rpm expand the \t and \n escapes of the format themselves.
        rc, out = run(['dpkg-query', '-W', '-f',
                       '${Package}\\t${Version}\\t${Maintainer}\\t${db:Status-Abbrev}\\t${Architecture}\\n'], 10)
        raw['dpkg'] = out
        raw['extended_states'] = read_text('/var/lib/apt/extended_states') or ''
        auto = parse_extended_states(raw['extended_states'])
        raw['dpkg_dates'] = dpkg_dates([p['name'] for p in parse_dpkg_query(out) if p['name'] not in auto])
    if which('rpm'):
        raw['rpm'] = run(['rpm', '-qa', '--qf',
                          '%{NAME}\\t%{VERSION}-%{RELEASE}\\t%{VENDOR}\\t%{INSTALLTIME}\\t%{ARCH}\\n'], 15)[1]
    if which('snap'):
        raw['snap'] = run(['snap', 'list'], 5)[1]
    if which('flatpak'):
        raw['flatpak'] = run(['flatpak', 'list', '--app', '--columns=name,application,version,origin'], 5)[1]
    return build_software(raw)


# ================================================================ ports

def split_hostport(s):
    host, sep, port = (s or '').rpartition(':')
    if not sep or not port.isdigit():
        return None, None
    host = host.strip('[]').split('%')[0]
    if host in ('*', ''):
        host = '0.0.0.0'
    return host, int(port)


def parse_ss(text):
    """"ss -H -tulpn": listening TCP ports and bound UDP ports below 49152 (like Windows):
    [{proto, port, address, process, pid}]. Without root, process and pid are known for own processes only."""
    rows = {}
    for line in (text or '').splitlines():
        p = line.split()
        if len(p) < 5 or p[0].lower() not in ('tcp', 'udp'):
            continue
        proto, state = p[0].lower(), p[1]
        if proto == 'tcp' and state != 'LISTEN':
            continue
        addr, port = split_hostport(p[4])
        if port is None or (proto == 'udp' and port >= 49152):
            continue
        name = pid = None
        m = re.search(r'users:\(\("((?:[^"\\]|\\.)*)",pid=(\d+)', ' '.join(p[6:]))
        if m:
            name, pid = m.group(1), int(m.group(2))
        key = (proto, port, addr)
        if key not in rows or (rows[key]['process'] is None and name):
            rows[key] = {'proto': proto, 'port': port, 'address': addr, 'process': name, 'pid': pid}
    return [rows[k] for k in sorted(rows)]


def merge_ports(own, cached):
    """Fills the process name of other users' ports from root's last list (root data part "ports")."""
    idx = dict(((r.get('proto'), r.get('port'), r.get('address')), r) for r in cached or []
               if isinstance(r, dict) and r.get('process'))
    for r in own:
        if not r['process']:
            c = idx.get((r['proto'], r['port'], r['address']))
            if c:
                r['process'], r['pid'] = c['process'], c.get('pid')
    return own


def ss_text():
    rc, out = run(['ss', '-H', '-tulpn'], 5)
    if rc != 0:
        rc, out = run(['ss', '-tulpn'], 5)
    return out if rc == 0 else ''


def collect_ports():
    own = parse_ss(ss_text())
    if not is_root():
        merge_ports(own, (read_root_part('ports') or {}).get('ports'))
    return own


# ================================================================ sessions and users

SKIP_SERVICES = {'crond', 'cron', 'atd', 'systemd-user', 'sudo', 'su', 'su-l', 'runuser', 'runuser-l', 'polkit-1'}
LOGIND_PROPS = ('Id', 'Name', 'User', 'TimestampMonotonic', 'Seat', 'TTY', 'Display', 'Remote', 'RemoteHost',
                'Service', 'Type', 'Class', 'Active', 'State', 'IdleHint', 'IdleSinceHintMonotonic', 'Leader')
GRAPHICAL = ('x11', 'wayland', 'mir')


def session_number(sid):
    """orbit.users session_id must be a number: logind "3" -> 3, "c2" -> 1000002, others a stable hash."""
    if re.match(r'^\d{1,9}$', sid or ''):
        return int(sid)
    m = re.match(r'^c(\d{1,6})$', sid or '')
    if m:
        return 1000000 + int(m.group(1))
    return 2000000 + (binascii.crc32((sid or '').encode('utf-8')) % 1000000)


def parse_loginctl_list(text):
    ids = []
    for line in (text or '').splitlines():
        t = line.split()
        if t and re.match(r'^[A-Za-z0-9_.-]+$', t[0]) and t[0] != 'SESSION':
            ids.append(t[0])
    return ids


def parse_loginctl_show(text):
    blocks = []
    cur = {}
    for line in (text or '').splitlines() + ['']:
        if not line.strip():
            if cur:
                blocks.append(cur)
            cur = {}
        elif '=' in line:
            k, v = line.split('=', 1)
            cur[k] = v
    return blocks


def logind_sessions(blocks, now=None, mono_now=None):
    """Normalised user sessions from "loginctl show-session" blocks (greeter, cron and manager sessions dropped)."""
    now = time.time() if now is None else now
    mono_now = time.monotonic() if mono_now is None else mono_now
    out = []
    for b in blocks:
        cls = b.get('Class') or 'user'
        user = b.get('Name')
        if not b.get('Id') or not user or not cls.startswith('user') or b.get('Service') in SKIP_SERVICES:
            continue

        def mono(k):
            v = to_int(b.get(k))
            return now - (mono_now - v / 1e6) if v and v > 0 else None
        out.append({'sid': b['Id'], 'session_id': session_number(b['Id']), 'user': user, 'uid': to_int(b.get('User')),
                    'logon_ts': mono('TimestampMonotonic'), 'seat': b.get('Seat') or None,
                    'tty': b.get('TTY') or None, 'display': b.get('Display') or None,
                    'remote': b.get('Remote') == 'yes', 'remote_host': b.get('RemoteHost') or None,
                    'service': b.get('Service') or None, 'type': b.get('Type') or None, 'class': cls,
                    'active': b.get('Active') == 'yes', 'state': b.get('State') or None,
                    'idle_hint': to_bool(b.get('IdleHint')), 'idle_since_ts': mono('IdleSinceHintMonotonic'),
                    'leader': to_int(b.get('Leader'))})
    return out


UTMP_FMT = '<hxxi32s4s32s256shhiII16s20s'
UTMP_SIZE = struct.calcsize(UTMP_FMT)   # 384 bytes on x86-64 and ARM64 glibc


def _cstr(b):
    return b.split(b'\0', 1)[0].decode('utf-8', 'replace').strip()


def _utmp_addr(b):
    if not b or not any(b):
        return None
    try:
        if not any(b[4:]):
            return socket.inet_ntoa(b[:4])
        return str(ipaddress.IPv6Address(b))
    except (ValueError, OSError):
        return None


def parse_utmp(data):
    """utmp / wtmp / btmp records: [{type, pid, line, id, user, host, ts, addr}]."""
    recs = []
    if not data:
        return recs
    for off in range(0, len(data) - UTMP_SIZE + 1, UTMP_SIZE):
        try:
            t, pid, line, uid_, user, host, _e1, _e2, _sess, sec, usec, addr, _r = struct.unpack_from(UTMP_FMT, data, off)
        except struct.error:
            break
        recs.append({'type': t, 'pid': pid, 'line': _cstr(line), 'id': _cstr(uid_), 'user': _cstr(user),
                     'host': _cstr(host), 'ts': sec + usec / 1e6, 'addr': _utmp_addr(addr)})
    return recs


def utmp_sessions(recs):
    """Fallback without logind: the logged-in users from /run/utmp."""
    out = []
    for r in recs:
        if r['type'] != 7 or not r['user'] or not r['line']:
            continue
        rh = remote_host(r['host'])
        if r['line'].startswith('pts/') and rh is None:
            continue   # a terminal window of a desktop session, not a logon
        out.append({'sid': str(r['pid']), 'session_id': r['pid'], 'user': r['user'], 'uid': None,
                    'logon_ts': r['ts'], 'seat': 'seat0' if r['line'].startswith('tty') or r['line'].startswith(':') else None,
                    'tty': r['line'] if not r['line'].startswith(':') else None,
                    'display': r['line'] if r['line'].startswith(':') else None,
                    'remote': rh is not None, 'remote_host': rh,
                    'service': None, 'type': 'x11' if r['line'].startswith(':') else 'tty', 'class': 'user',
                    'active': True, 'state': 'active', 'idle_hint': None, 'idle_since_ts': None, 'leader': r['pid']})
    if pwd is not None:
        for s in out:
            try:
                s['uid'] = pwd.getpwnam(s['user']).pw_uid
            except KeyError:
                pass
    return out


def list_sessions():
    """(user sessions, source): logind first ("loginctl", as any user), else /run/utmp."""
    rc, out = run(['loginctl', 'list-sessions', '--no-legend', '--no-pager'], 5)
    if rc == 0:
        ids = parse_loginctl_list(out)
        if not ids:
            return [], 'logind'
        args = ['loginctl', 'show-session', '--no-pager'] + ids
        for p in LOGIND_PROPS:
            args += ['-p', p]
        _, show = run(args, 5)
        return logind_sessions(parse_loginctl_show(show)), 'logind'
    data = read_bytes('/run/utmp') or read_bytes('/var/run/utmp') or b''
    return utmp_sessions(parse_utmp(data)), 'utmp'


def tty_idle(tty, now):
    try:
        return max(0, int(now - os.stat('/dev/' + tty).st_atime))
    except (OSError, TypeError):
        return None


def session_idle(s, now, tty_idle_fn=tty_idle):
    """Idle seconds: graphical sessions from logind's idle hint (the desktop reports it), text sessions (ssh, tty)
    from the last input time of their terminal; None when unknown."""
    if (s.get('type') or '') in GRAPHICAL:
        if s.get('idle_hint') is True and s.get('idle_since_ts'):
            return max(0, int(now - s['idle_since_ts']))
        if s.get('idle_hint') is False:
            return 0
        return None
    if s.get('tty'):
        return tty_idle_fn(s['tty'], now)
    return None


def session_state(s, idle):
    if s.get('state') == 'closing':
        return 'disconnected'
    if idle is not None and idle > IDLE_THRESHOLD_S:
        return 'idle'
    return 'active'


SESSION_SCOPE_RE = re.compile(r'/session-([^/]+)\.scope')
USER_SLICE_RE = re.compile(r'/user-(\d+)\.slice')


def parse_proc_stat(text):
    """(name, utime + stime ticks, start ticks, rss pages) from /proc/<pid>/stat."""
    i, j = text.find('('), text.rfind(')')
    if i < 0 or j < 0:
        return None
    rest = text[j + 2:].split()
    if len(rest) < 22:
        return None
    return text[i + 1:j], int(rest[11]) + int(rest[12]), int(rest[19]), int(rest[21])


def scan_processes():
    procs = []
    try:
        pids = [p for p in os.listdir('/proc') if p.isdigit()]
    except OSError:
        return procs
    for pid in pids:
        base = '/proc/' + pid
        try:
            st = os.stat(base)
            stat = read_text(base + '/stat', 4096)
            parsed = parse_proc_stat(stat or '')
            if not parsed:
                continue
            procs.append({'pid': int(pid), 'uid': st.st_uid, 'name': parsed[0], 'ticks': parsed[1],
                          'start': parsed[2], 'rss_pages': parsed[3], 'cgroup': read_text(base + '/cgroup', 8192) or ''})
        except OSError:
            continue
    return procs


def assign_processes(sessions, procs):
    """{sid: [process]}: by the logind session scope in the process's cgroup; processes of the user's own systemd
    service and app scopes go to the user's main session (graphical first). Without systemd cgroups (utmp mode)
    a user's processes go to their first session by user id (root's never)."""
    by_sid = dict((s['sid'], []) for s in sessions)
    main = {}
    for s in sorted(sessions, key=lambda s: (0 if (s.get('type') in GRAPHICAL and s.get('active')) else
                                              (1 if s.get('active') else 2), s['session_id'])):
        if s.get('uid') is not None:
            main.setdefault(s['uid'], s['sid'])
    for p in procs:
        cg = p.get('cgroup') or ''
        sid = None
        m = SESSION_SCOPE_RE.search(cg)
        if m and m.group(1) in by_sid:
            sid = m.group(1)
        elif USER_SLICE_RE.search(cg):
            sid = main.get(int(USER_SLICE_RE.search(cg).group(1)))
        elif 'user.slice' not in cg and 'system.slice' not in cg and p.get('uid'):
            sid = main.get(p['uid'])
        if sid is not None:
            by_sid[sid].append(p)
    return by_sid


NOISE_PROCS = {'systemd', '(sd-pam)', 'sd-pam', 'dbus-daemon', 'dbus-broker', 'dbus-broker-lau', 'pipewire',
               'pipewire-pulse', 'wireplumber', 'pulseaudio', 'at-spi-bus-laun', 'at-spi2-registr', 'gvfsd',
               'gvfsd-fuse', 'gvfsd-metadata', 'gvfs-udisks2-vo', 'gvfs-afc-volume', 'gvfs-goa-volume',
               'gvfs-gphoto2-vo', 'gvfs-mtp-volume', 'xdg-desktop-por', 'xdg-document-po', 'xdg-permission-',
               'gnome-keyring-d', 'ibus-daemon', 'ibus-dconf', 'ibus-extension-', 'ibus-portal', 'ibus-engine-sim',
               'ibus-x11', 'dconf-service', 'evolution-sourc', 'evolution-calen', 'evolution-addre',
               'tracker-miner-f', 'tracker-extract', 'goa-daemon', 'goa-identity-se', 'sshd', 'login',
               'gnome-session-b', 'gnome-session-c', 'gsd-a11y-settin', 'gsd-color', 'gsd-datetime',
               'gsd-housekeepin', 'gsd-keyboard', 'gsd-media-keys', 'gsd-power', 'gsd-print-notif',
               'gsd-rfkill', 'gsd-screensaver', 'gsd-sharing', 'gsd-smartcard', 'gsd-sound', 'gsd-wacom',
               'gsd-xsettings', 'gsd-disk-utilit', 'xdg-dbus-proxy', 'snapd-desktop-i', 'update-notifier',
               'xrdp-chansrv', 'sh', 'bash', 'zsh', 'sleep'}


def cpu_window(prev, now, procs, clk, btime):
    """(per-pid CPU ticks in the window, window seconds, note) from the previous run's sample, or None when it
    cannot be used (then the caller samples twice in this run)."""
    if not isinstance(prev, dict):
        return None, 'no sample from a previous run'
    try:
        at = float(prev.get('at'))
        old = prev.get('p') or {}
    except (TypeError, ValueError):
        return None, 'previous sample unreadable'
    age = now - at
    if age < 5 or age > 900:
        return None, 'previous sample %d s old' % int(age)
    delta = {}
    for p in procs:
        o = old.get(str(p['pid']))
        if isinstance(o, list) and len(o) == 2 and o[0] == p['start']:
            delta[p['pid']] = max(0, p['ticks'] - o[1])
        elif btime and btime + p['start'] / float(clk) > at:
            delta[p['pid']] = p['ticks']   # started after the previous run
    return (delta, age), None


def is_loopback_hex(h):
    """An address of /proc/net/tcp{,6} (hex, IPv4 little-endian) on the loopback network."""
    h = (h or '').upper()
    if len(h) == 8:
        return h[6:8] == '7F'                                   # 127.x.x.x
    if len(h) == 32:
        return h == '00000000000000000000000001000000' or \
            (h.startswith('0000000000000000FFFF0000') and h[30:32] == '7F')   # ::1, ::ffff:127.x.x.x
    return False


def tcp_established_by_uid(texts):
    """Established TCP connections per user id from /proc/net/tcp and tcp6 (loopback left out). Like Windows this
    is an activity hint, not bytes: Linux has no per-user byte counter either."""
    counts = {}
    for text in texts:
        for line in (text or '').splitlines()[1:]:
            p = line.split()
            if len(p) < 8 or p[3] != '01':
                continue
            if is_loopback_hex(p[1].split(':')[0]) or is_loopback_hex(p[2].split(':')[0]):
                continue
            uid = to_int(p[7])
            if uid is not None:
                counts[uid] = counts.get(uid, 0) + 1
    return counts


def build_users(sessions, by_sid, cpu, now, cpu_count, mem_total_mb, conns, hostname, idle_fn=None,
                cpu_window_s=None, cpu_note=None, page_size=4096, clk=100):
    """orbit.users (Windows shape): machine totals plus one entry per user session."""
    idle_fn = idle_fn or (lambda s: session_idle(s, now))
    entries = []
    conn_done = set()
    for s in sorted(sessions, key=lambda x: x['session_id']):
        idle = idle_fn(s)
        rows = by_sid.get(s['sid']) or []

        def pct(pid):
            if cpu is None or pid not in cpu or not cpu_window_s or not cpu_count:
                return None
            return cpu[pid] / float(clk) / cpu_window_s / cpu_count * 100.0
        groups = {}
        for p in rows:
            g = groups.setdefault(p['name'], {'name': p['name'], 'count': 0, 'cpu': None, 'mem': 0.0})
            g['count'] += 1
            g['mem'] += p['rss_pages'] * page_size
            c = pct(p['pid'])
            if c is not None:
                g['cpu'] = (g['cpu'] or 0.0) + c
        top = sorted(groups.values(), key=lambda g: (-(g['cpu'] if g['cpu'] is not None else -1), -g['mem']))[:8]
        apps = sorted((g for g in groups.values() if g['name'] not in NOISE_PROCS), key=lambda g: -g['mem'])
        cpu_vals = [pct(p['pid']) for p in rows]
        cpu_vals = [c for c in cpu_vals if c is not None]
        mem = sum(p['rss_pages'] * page_size for p in rows)
        n_conn = None
        if conns is not None:
            n_conn = 0
            if s.get('uid') is not None and s['uid'] not in conn_done:
                n_conn = conns.get(s['uid'], 0)
                conn_done.add(s['uid'])
        last_input = (now - idle) if idle is not None else None
        rh = s.get('remote_host')
        rh_is_ip = False
        if rh:
            try:
                ipaddress.ip_address(rh)
                rh_is_ip = True
            except ValueError:
                pass
        entries.append({
            'session_id': s['session_id'],
            'username': s['user'],
            'domain': hostname,
            'state': session_state(s, idle),
            'winstation': s.get('tty') or s.get('display') or s.get('service'),
            'client_name': rh if rh and not rh_is_ip else None,
            'client_ip': rh if rh_is_ip else None,
            'logon_at': iso_or_none(s.get('logon_ts')),
            'connect_at': iso_or_none(s.get('logon_ts')),
            'disconnect_at': None,
            'last_input_at': iso_or_none(last_input),
            'idle_seconds': idle,
            'cpu_pct': round(sum(cpu_vals), 1) if cpu_vals else None,
            'mem_mb': round(mem / 1048576.0, 1),
            'process_count': len(rows),
            'disk_read_bps': None,
            'disk_write_bps': None,
            'gpu_pct': None,
            'connections': n_conn,
            'top_apps': [{'name': g['name'], 'count': g['count'],
                          'cpu_pct': round(g['cpu'], 1) if g['cpu'] is not None else None,
                          'mem_mb': round(g['mem'] / 1048576.0, 1)} for g in top],
            'foreground': None,
            'processes': [{'name': g['name'], 'title': None,
                           'cpu_pct': round(g['cpu'], 1) if g['cpu'] is not None else None,
                           'mem_mb': round(g['mem'] / 1048576.0, 1), 'count': g['count']} for g in apps],
            'session_name': s['sid'],
            'session_type': s.get('type'),
            'service': s.get('service'),
        })
    doc = {'v': 1, 'collected_at': now_iso(now), 'cpu_count': cpu_count, 'mem_total_mb': mem_total_mb, 'gpu': False,
           'cpu_window_s': round(cpu_window_s, 1) if cpu_window_s else None, 'cpu_note': cpu_note,
           'platform': 'linux', 'users': entries}
    return size_guard_users(doc)


def size_guard_users(doc, limit=MAX_JSON):
    steps = (lambda u: u.update(processes=u['processes'][:8]), lambda u: u.update(processes=[]),
             lambda u: u.update(top_apps=u['top_apps'][:3]), lambda u: u.update(top_apps=[]))
    for step in steps:
        if json_size(doc) <= limit:
            break
        for u in doc['users']:
            step(u)
    return doc


def collect_users(reuse_max_s=10):
    if reuse_max_s:
        o = load_state_json('users-last.json', reuse_max_s)
        if isinstance(o, dict) and isinstance(o.get('users'), list):
            return o
    now = time.time()
    sessions, _src = list_sessions()
    clk = os.sysconf('SC_CLK_TCK')
    page = os.sysconf('SC_PAGE_SIZE')
    btime = boot_time()
    procs = scan_processes()
    by_sid = assign_processes(sessions, procs)
    wanted = [p for rows in by_sid.values() for p in rows]
    res, note = cpu_window(load_state_json('users-cpu.json'), now, wanted, clk, btime)
    if res:
        cpu, window = res
    else:
        time.sleep(1.5)   # no usable earlier sample: two samples 1.5 s apart in this run (as on Windows)
        cpu = {}
        t0 = now
        now = time.time()
        for p in wanted:
            parsed = parse_proc_stat(read_text('/proc/%d/stat' % p['pid'], 4096) or '')
            if parsed and parsed[2] == p['start']:
                cpu[p['pid']] = max(0, parsed[1] - p['ticks'])
                p['ticks'] = parsed[1]
        window = now - t0
    try:
        write_state('users-cpu.json', to_json({'at': now, 'p': dict((str(p['pid']), [p['start'], p['ticks']])
                                                                    for p in wanted)}))
    except (OSError, IOError) as e:
        note = '; '.join(x for x in (note, 'sample not saved: %s' % short_error(e)) if x)
    mem = parse_meminfo(read_text('/proc/meminfo'))
    conns = tcp_established_by_uid([read_text('/proc/net/tcp'), read_text('/proc/net/tcp6')])
    doc = build_users(sessions, by_sid, cpu, now, os.cpu_count(), int(mem.get('MemTotal', 0) / 1024) or None, conns,
                      short_hostname(), cpu_window_s=window, cpu_note=note, page_size=page, clk=clk)
    try:
        write_state('users-last.json', to_json(doc))
    except (OSError, IOError):
        pass
    return doc


def collect_users_item():
    return collect_users(reuse_max_s=10)


def collect_sessions():
    return collect_users(reuse_max_s=90)['users']


def collect_users_count():
    sessions, _ = list_sessions()
    return str(len(sessions))


def build_idle(sessions, now, idle_fn=None):
    """orbit.idle: only desktop (graphical) sessions, like the Windows session helper; [] on servers."""
    idle_fn = idle_fn or (lambda s: session_idle(s, now))
    out = []
    for s in sorted(sessions, key=lambda x: x['session_id']):
        if (s.get('type') or '') not in GRAPHICAL:
            continue
        idle = idle_fn(s)
        if idle is None:
            continue
        out.append({'user': s['user'], 'session_id': s['session_id'], 'last_input_at': iso_or_none(now - idle),
                    'idle_seconds': idle})
    return out


def collect_idle():
    return build_idle(list_sessions()[0], time.time())


# ================================================================ logons

LOCAL_NAMES = ('', '-', '::1', '127.0.0.1', '0.0.0.0')


def remote_host(host):
    """The remote side of a wtmp / btmp record, or None for a local one: an empty host, a display (":0") or a
    terminal name (GDM writes "tty2" as the host of a desktop logon)."""
    h = (host or '').strip()
    if not h or h in LOCAL_NAMES or h.startswith(':') or re.match(r'^(tty\d*|pts/\d+|console|seat\d+)$', h):
        return None
    return h


def classify_logon(line, host):
    """(logon_type, method): 2 (console) for a tty or local display, 10 (remote) for ssh / remote desktop."""
    remote = remote_host(host) is not None
    if line.startswith('ssh') or (line.startswith('pts/') and remote):
        return 10, 'ssh'
    if line.startswith(':') or line.startswith('tty') or line == 'console':
        if remote:
            return 10, 'remote_desktop'
        return 2, 'graphical' if line.startswith(':') else 'console'
    return (10 if remote else 2), 'other'


def _source(host, addr):
    ip = addr if addr and addr not in LOCAL_NAMES else None
    name = None
    h = remote_host(host)
    if h:
        try:
            ipaddress.ip_address(h)
            ip = ip or h
        except ValueError:
            name = h[:128]
    return ip, name


def wtmp_events(recs, hostname):
    """Logon and logoff events from wtmp records (login, ssh, display managers); a logoff takes the user and id of
    the logon on the same line. Sessions cut by a crash get no logoff (as on Windows)."""
    events = []
    open_ = {}
    for r in recs:
        t = r['type']
        if t == 7 and r['user'] and r['line']:
            if r['user'] in ('LOGIN', 'reboot', 'shutdown', 'runlevel'):
                continue
            host = r['host']
            if r['line'].startswith('pts/') and remote_host(host) is None:
                continue   # a terminal window inside a desktop session
            lt, method = classify_logon(r['line'], host)
            ip, name = _source(host, r['addr'])
            ev = {'ts': r['ts'], 'event': 'logon', 'user': r['user'][:64], 'domain': hostname, 'logon_type': lt,
                  'source_ip': ip, 'source_host': name, 'logon_id': '0x%x' % r['pid'] if r['pid'] else None,
                  'method': method, 'line': r['line']}
            open_[r['line']] = ev
            events.append(ev)
        elif t == 8 and r['line']:
            ev = open_.pop(r['line'], None)
            if ev:
                off = dict(ev, ts=r['ts'], event='logoff')
                events.append(off)
        elif t == 2:
            open_.clear()
        elif t == 1 and r['user'] == 'shutdown':
            for ev in list(open_.values()):
                events.append(dict(ev, ts=r['ts'], event='logoff'))
            open_.clear()
    return events


def btmp_events(recs, hostname):
    """Failed logons from btmp (what "lastb" shows; root only)."""
    out = []
    for r in recs:
        if not r['user'] or r['type'] not in (6, 7):
            continue
        lt, method = classify_logon(r['line'] or 'ssh:notty', r['host'])
        ip, name = _source(r['host'], r['addr'])
        out.append({'ts': r['ts'], 'event': 'failed', 'user': r['user'][:64], 'domain': hostname, 'logon_type': lt,
                    'source_ip': ip, 'source_host': name, 'logon_id': None, 'method': method, 'line': r['line']})
    return out


SSH_FAIL_RE = re.compile(r'^Failed (?:password|publickey|keyboard-interactive/pam|none) for (?:invalid user )?'
                         r'(?P<user>\S+) from (?P<ip>\S+) port \d+')
PAM_FAIL_RE = re.compile(r'pam_unix\((?P<svc>[\w-]+):auth\): authentication failure;.*?\buser=(?P<user>\S+)')
PAM_CONSOLE_SERVICES = ('login', 'gdm-password', 'lightdm', 'sddm', 'xrdp-sesman', 'gdm-autologin')


def journal_failed_events(lines, hostname):
    """Failed logons from the journal (JSON lines) when there is no btmp: sshd and the console / desktop logins."""
    out = []
    for line in lines:
        try:
            j = json.loads(line)
        except ValueError:
            continue
        msg = j.get('MESSAGE')
        if isinstance(msg, list):
            msg = bytes(msg).decode('utf-8', 'replace')
        ts = to_int(j.get('__REALTIME_TIMESTAMP'))
        if not isinstance(msg, str) or not ts:
            continue
        m = SSH_FAIL_RE.match(msg)
        if m:
            ip, name = _source(m.group('ip'), None)
            out.append({'ts': ts / 1e6, 'event': 'failed', 'user': m.group('user')[:64], 'domain': hostname,
                        'logon_type': 10, 'source_ip': ip, 'source_host': name, 'logon_id': None, 'method': 'ssh',
                        'line': 'ssh'})
            continue
        m = PAM_FAIL_RE.search(msg)
        if m and m.group('svc') in PAM_CONSOLE_SERVICES:
            out.append({'ts': ts / 1e6, 'event': 'failed', 'user': m.group('user')[:64], 'domain': hostname,
                        'logon_type': 2, 'source_ip': None, 'source_host': None, 'logon_id': None,
                        'method': 'console', 'line': m.group('svc')})
    return out


def event_key(e):
    return '%s|%.3f|%s|%s|%s' % (e['event'], e['ts'], e['user'], e.get('logon_id') or '', e.get('line') or '')


def select_new_events(sources, cursor, now, max_events=200, first_hours=24):
    """New events of each source since that source's own cursor, oldest first, at most max_events in total.
    Returns (events, new cursor). A cursor older than 7 days is ignored (first run: the last 24 h)."""
    cands = []
    for name, events in sources.items():
        c = cursor.get(name) if isinstance(cursor.get(name), dict) else {}
        at = c.get('at')
        keys = set(c.get('keys') or [])
        if not isinstance(at, (int, float)) or at < now - 7 * 86400 or at > now + 300:
            at, keys = now - first_hours * 3600, set()
        for e in events:
            if e['ts'] > at or (e['ts'] == at and event_key(e) not in keys):
                cands.append((e['ts'], name, e))
    cands.sort(key=lambda x: (x[0], x[1]))
    chosen = cands[:max_events]
    new_cursor = dict((k, v) for k, v in cursor.items() if k in sources)
    for ts, name, e in chosen:
        c = new_cursor.get(name) if isinstance(new_cursor.get(name), dict) else {}
        if c.get('at') != ts:
            c = {'at': ts, 'keys': []}
        c['keys'] = (list(c.get('keys') or []) + [event_key(e)])[-50:]
        new_cursor[name] = c
    return [e for _, _, e in chosen], new_cursor


def logon_out(e):
    return {'at': now_iso(e['ts']), 'event': e['event'], 'user': e['user'], 'domain': e['domain'],
            'logon_type': e['logon_type'], 'source_ip': e['source_ip'], 'source_host': e['source_host'],
            'logon_id': e['logon_id'], 'method': e.get('method')}


def read_tail(path, max_bytes, rec=UTMP_SIZE):
    """The last records of a wtmp-style file (whole records only)."""
    try:
        size = os.path.getsize(path)
        with open(path, 'rb') as f:
            start = 0
            if size > max_bytes:
                start = ((size - max_bytes) // rec + 1) * rec
            f.seek(start)
            return f.read(max_bytes)
    except (OSError, IOError):
        return None


def failed_logons_now(hostname, since):
    """(source, events) of failed logons: btmp (root), else the journal."""
    if os.path.exists('/var/log/btmp'):
        data = read_tail('/var/log/btmp', 4 * 1024 * 1024)
        if data is None:
            return 'none', []
        return 'btmp', [e for e in btmp_events(parse_utmp(data), hostname) if e['ts'] >= since]
    rc, out = run(['journalctl', '-q', '--no-pager', '-o', 'json', '--since', '@%d' % int(since),
                   '--output-fields=MESSAGE,__REALTIME_TIMESTAMP', 'SYSLOG_FACILITY=4', 'SYSLOG_FACILITY=10'], 10)
    if rc != 0:
        return 'none', []
    return 'journal', journal_failed_events(out.splitlines(), hostname)


def collect_logons():
    now = time.time()
    host = short_hostname()
    cursor = load_state_json('logons-cursor.json')   # none as root: a test by hand never moves the agent's cursor
    cursor = cursor if isinstance(cursor, dict) else {}
    sources = {}
    data = read_tail('/var/log/wtmp', 8 * 1024 * 1024)
    if data is not None:
        sources['wtmp'] = wtmp_events(parse_utmp(data), host)
    if is_root():
        sources['failed'] = failed_logons_now(host, now - 7 * 86400)[1]
    else:
        part = read_root_part('failed')
        if part and isinstance(part.get('events'), list):
            sources['failed'] = [e for e in part['events'] if isinstance(e, dict) and isinstance(e.get('ts'), (int, float))]
    events, new_cursor = select_new_events(sources, cursor, now)
    try:
        write_state('logons-cursor.json', to_json(new_cursor))
    except (OSError, IOError):
        pass
    return [logon_out(e) for e in events]


# ================================================================ security

def parse_apt_upgradable(text):
    """(pending, security) from "apt list --upgradable"."""
    pending = security = 0
    for line in (text or '').splitlines():
        if '/' not in line or 'upgradable from' not in line:
            continue
        pending += 1
        suites = line.split('/', 1)[1].split(' ', 1)[0]
        if '-security' in suites:
            security += 1
    return pending, security


def parse_dnf_check_update(text):
    n = 0
    for line in (text or '').splitlines():
        if line.startswith('Obsoleting Packages'):
            break
        p = line.split()
        if len(p) == 3 and '.' in p[0] and not line.startswith((' ', 'Last metadata', 'Security:')):
            n += 1
    return n


def parse_dnf_updateinfo(text):
    pkgs = set()
    for line in (text or '').splitlines():
        p = line.split()
        if len(p) >= 3 and re.match(r'^[A-Z]+-\d{4}[:-]', p[0]) and ('Sec' in p[1] or 'security' in p[1].lower()):
            pkgs.add(p[-1])
    return len(pkgs)


def parse_dpkg_log_last(text):
    """Time (local) of the newest "install" or "upgrade" line of /var/log/dpkg.log."""
    last = None
    for line in (text or '').splitlines():
        m = re.match(r'^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2}) (install|upgrade) ', line)
        if m:
            last = m.groups()[:6]
    if not last:
        return None
    try:
        return time.mktime(tuple(int(x) for x in last) + (0, 0, -1))
    except (ValueError, OverflowError):
        return None


def parse_ufw_status(text):
    if not text or 'Status:' not in text:
        return None
    active = bool(re.search(r'^Status:\s*active\b', text, re.M))
    rules = 0
    started = False
    for line in text.splitlines():
        if line.startswith('--'):
            started = True
            continue
        if started and line.strip():
            rules += 1
    return {'tool': 'ufw', 'enabled': active, 'rules': rules if active else 0}


def parse_nft_ruleset(text):
    """(rules in input-hook chains, input policy) from "nft list ruleset"."""
    rules = 0
    policy = None
    in_chain = False
    is_input = False
    chain_rules = 0
    for raw in (text or '').splitlines():
        line = raw.strip()
        if line.startswith('chain '):
            in_chain, is_input, chain_rules = True, False, 0
            continue
        if not in_chain:
            continue
        if line == '}':
            if is_input:
                rules += chain_rules
            in_chain = False
            continue
        if line.startswith('type ') and 'hook input' in line:
            is_input = True
            m = re.search(r'policy (\w+);', line)
            if m and (policy is None or m.group(1) != 'accept'):
                policy = m.group(1)
            continue
        if line and not line.startswith(('#', 'type ', 'policy ', 'comment ')):
            chain_rules += 1
    return rules, policy


def parse_iptables_s(text):
    rules = 0
    policy = None
    for line in (text or '').splitlines():
        if line.startswith('-A INPUT '):
            rules += 1
        m = re.match(r'^-P INPUT (\w+)', line)
        if m:
            policy = m.group(1).lower()
    return rules, policy


def firewall_summary(ufw_text=None, firewalld_active=False, nft_text=None, ipt_text=None):
    """{tool, enabled, rules, input_policy}: ufw, then firewalld, then raw nftables / iptables rules on the input
    path (a drop policy or at least one rule = filtering)."""
    ufw = parse_ufw_status(ufw_text)
    if ufw and ufw['enabled']:
        ufw['input_policy'] = None
        return ufw
    if firewalld_active:
        return {'tool': 'firewalld', 'enabled': True, 'rules': None, 'input_policy': None}
    for tool, text, parser in (('nftables', nft_text, parse_nft_ruleset), ('iptables', ipt_text, parse_iptables_s)):
        if text:
            rules, policy = parser(text)
            if rules or (policy and policy not in ('accept',)):
                return {'tool': tool, 'enabled': True, 'rules': rules, 'input_policy': policy}
    if ufw:
        return {'tool': 'ufw', 'enabled': False, 'rules': 0, 'input_policy': None}
    if nft_text is None and ipt_text is None:
        return {'tool': 'unknown', 'enabled': None, 'rules': None, 'input_policy': None}
    return {'tool': 'none', 'enabled': False, 'rules': 0, 'input_policy': 'accept'}


def firewall_from_config():
    """Without root data: what the configuration says (ufw.conf is readable by everyone)."""
    ufw = read_text('/etc/ufw/ufw.conf', 65536)
    if ufw is not None and re.search(r'^\s*ENABLED\s*=\s*yes', ufw, re.M):
        return {'tool': 'ufw', 'enabled': True, 'rules': None, 'input_policy': None}
    rc, out = run(['systemctl', 'is-active', 'firewalld'], 3)
    if out.strip() == 'active':
        return {'tool': 'firewalld', 'enabled': True, 'rules': None, 'input_policy': None}
    return {'tool': 'unknown', 'enabled': None, 'rules': None, 'input_policy': None}


def parse_group(text):
    out = {}
    for line in (text or '').splitlines():
        p = line.split(':')
        if len(p) >= 4 and p[0]:
            out[p[0]] = (to_int(p[2]), [m for m in p[3].split(',') if m])
    return out


def parse_passwd(text):
    out = {}
    for line in (text or '').splitlines():
        p = line.split(':')
        if len(p) >= 7 and p[0]:
            out[p[0]] = (to_int(p[2]), to_int(p[3]), p[6])
    return out


def parse_sudoers(texts):
    """{users, groups} that may run every command (ALL) according to sudoers files (root only)."""
    users = set()
    groups = set()
    for text in texts:
        joined = re.sub(r'\\\n', ' ', text or '')
        for raw in joined.splitlines():
            line = raw.strip()
            if not line or line.startswith('#') or line.startswith('@'):
                continue
            first = line.split()[0]
            if first.startswith('Defaults') or first.endswith('_Alias'):
                continue
            m = re.match(r'^(?P<who>(?:\\ |[^\s=])+(?:\s*,\s*(?:\\ |[^\s=])+)*)\s+\S+\s*=\s*(?P<rest>.*)$', line)
            if not m or not re.search(r'(^|[\s:,)])ALL\s*$', m.group('rest')):
                continue
            for who in re.split(r'\s*,\s*', m.group('who')):
                who = who.replace('\\ ', ' ').strip()
                if not who or who == 'root':
                    continue
                if who.startswith('%'):
                    groups.add(who[1:].lstrip(':'))
                elif not who.startswith(('+', '#')) and re.match(r'^[^%#!]', who):
                    users.add(who)
    return {'users': sorted(users), 'groups': sorted(groups)}


ADMIN_GROUPS = ('sudo', 'admin', 'wheel')


def build_local_admins(group_text, passwd_text, sudoers=None, root_password=None):
    """Accounts with full admin rights (the Linux "local Administrators"): members of the groups sudoers gives ALL
    (without the root data: the usual sudo / admin / wheel), users sudoers gives ALL, and root when its password
    can be used. Windows shape {name, kind, source, sid} plus uid and via (why the account counts)."""
    groups = parse_group(group_text)
    users = parse_passwd(passwd_text)
    sudoers = sudoers if isinstance(sudoers, dict) else {}
    checked = bool(sudoers.get('checked'))
    admin_groups = list(sudoers.get('groups') or []) if checked else list(ADMIN_GROUPS)
    found = {}
    extra_groups = []
    for g in admin_groups:
        if g not in groups:
            if checked and g not in ADMIN_GROUPS:
                extra_groups.append(g)   # e.g. a domain group from SSSD: listed as a group
            continue
        gid, members = groups[g]
        for n in set(members) | set(n for n, u in users.items() if u[1] == gid):
            found.setdefault(n, set()).add(g)
    for u in sudoers.get('users') or []:
        found.setdefault(u, set()).add('sudoers')
    if root_password in ('set', 'empty'):
        found.setdefault('root', set()).add('root password %s' % root_password)
    out = []
    for n in sorted(found):
        if n in users:
            source = 'local'
        elif '@' in n or '\\' in n:
            source = 'domain'
        else:
            source = 'unknown'
        out.append({'name': n, 'kind': 'user', 'source': source, 'sid': None,
                    'uid': users[n][0] if n in users else None, 'via': sorted(found[n])})
    for g in sorted(set(extra_groups)):
        out.append({'name': g, 'kind': 'group', 'source': 'domain' if ('@' in g or '\\' in g) else 'unknown',
                    'sid': None, 'uid': None, 'via': ['sudoers']})
    return out


def disk_encryption(tree):
    """LUKS / dm-crypt from the lsblk tree: system_drive on / off / unknown, plus each encrypted volume."""
    if not tree:
        return {'system_drive': 'unknown', 'volumes': [], 'reason': 'no_lsblk'}
    vols = []
    root_on = False

    def walk(n, crypt_parent):
        nonlocal root_on
        here = crypt_parent
        if n.get('type') == 'crypt':
            here = n
            vols.append({'name': n['name'], 'device': n['kname'], 'mountpoints': [], 'protection': 'on'})
        if n.get('mountpoint') and here is not None:
            for v in vols:
                if v['name'] == here['name']:
                    v['mountpoints'].append(n['mountpoint'])
            if n['mountpoint'] == '/':
                root_on = True
        for c in n['children']:
            walk(c, here)
    for d in tree:
        walk(d, None)
    has_root = any(n.get('mountpoint') == '/' for n, _ in walk_tree(tree))
    state = 'on' if root_on else ('off' if has_root else 'unknown')
    return {'system_drive': state, 'volumes': vols, 'reason': None if has_root or root_on else 'root_not_found'}


def parse_dconf_lock(texts):
    """Screen lock enforced for every desktop user by the system dconf database (/etc/dconf/db/*.d)."""
    section = None
    vals = {}
    for text in texts:
        for raw in (text or '').splitlines():
            line = raw.strip()
            m = re.match(r'^\[(.+)\]$', line)
            if m:
                section = m.group(1).strip('/')
                continue
            if '=' in line and section:
                k, v = [x.strip() for x in line.split('=', 1)]
                vals['%s/%s' % (section, k)] = v
    lock = vals.get('org/gnome/desktop/screensaver/lock-enabled')
    idle = vals.get('org/gnome/desktop/session/idle-delay')
    delay = vals.get('org/gnome/desktop/screensaver/lock-delay')

    def num(v):
        m = re.search(r'(\d+)\s*$', v or '')
        return int(m.group(1)) if m else None
    out = {'enabled': None, 'timeout_seconds': None, 'source': 'unknown', 'users_checked': 0, 'users_without_lock': 0}
    if lock == 'false' or (idle is not None and num(idle) == 0):
        out.update(enabled=False, source='policy')
    elif lock == 'true' and num(idle):
        out.update(enabled=True, timeout_seconds=num(idle) + (num(delay) or 0), source='policy')
    return out


AV_PROCS = (('clamd', 'ClamAV'), ('wdavdaemon', 'Microsoft Defender for Endpoint'),
            ('falcon-sensor', 'CrowdStrike Falcon'), ('sophos_threat_d', 'Sophos Protection for Linux'),
            ('savd', 'Sophos Anti-Virus'), ('ds_agent', 'Trend Micro Deep Security'), ('esets_daemon', 'ESET'),
            ('esets', 'ESET'), ('kesl', 'Kaspersky Endpoint Security'), ('cbagentd', 'Carbon Black'),
            ('sentinelone', 'SentinelOne'), ('s1-agent', 'SentinelOne'), ('bdsecd', 'Bitdefender'),
            ('wazuh-agentd', 'Wazuh agent'))


def antivirus_from(proc_names, clamav_db_age_days=None, clamav_installed=False):
    found = []
    for comm, name in AV_PROCS:
        if comm in proc_names and name not in [f['name'] for f in found]:
            up = None
            if name == 'ClamAV' and clamav_db_age_days is not None:
                up = clamav_db_age_days <= 3
            found.append({'name': name, 'enabled': True, 'up_to_date': up})
    if not found and clamav_installed:
        found.append({'name': 'ClamAV', 'enabled': False, 'up_to_date': None if clamav_db_age_days is None
                      else clamav_db_age_days <= 3})
    if not found:
        return None
    av = dict(found[0])
    av['all'] = found
    return av


def build_security(raw):
    """orbit.security for Linux. Windows-only parts are null (windows_update, bitlocker); the Linux ones are
    updates (apt / dnf), disk_encryption (LUKS) and firewall {tool, enabled, rules}."""
    return {
        'platform': 'linux',
        'antivirus': raw.get('antivirus'),
        'windows_update': None,
        'updates': raw.get('updates'),
        'bitlocker': None,
        'disk_encryption': disk_encryption(parse_lsblk(raw.get('lsblk'))),
        'local_admins': raw.get('local_admins'),
        'screen_lock': raw.get('screen_lock') or parse_dconf_lock([]),
        'firewall': raw.get('firewall') or {'tool': 'unknown', 'enabled': None, 'rules': None, 'input_policy': None},
        'root_data_age_s': raw.get('root_data_age_s'),
        'collected_at': now_iso(raw.get('now')),
    }


def apt_updates_now():
    rc, out = run(['apt', 'list', '--upgradable'], 30)
    if rc is None:
        return None
    pending, sec = parse_apt_upgradable(out)
    lists = [os.stat(p).st_mtime for p in glob.glob('/var/lib/apt/lists/*Release') if os.path.exists(p)]
    return {'manager': 'apt', 'pending_count': pending, 'security_count': sec,
            'reboot_required': os.path.exists('/run/reboot-required') or os.path.exists('/var/run/reboot-required'),
            'last_installed_at': iso_or_none(parse_dpkg_log_last(read_text('/var/log/dpkg.log'))),
            'lists_updated_at': iso_or_none(max(lists) if lists else None), 'scanned_at': now_iso(), 'error': None}


def dnf_updates_now():
    tool = 'dnf' if which('dnf') else ('yum' if which('yum') else None)
    if not tool:
        return None
    rc, out = run([tool, '-q', '-C', 'check-update'], 300)
    err = None if rc in (0, 100) else 'check-update failed (no package cache yet?)'
    pending = parse_dnf_check_update(out) if rc in (0, 100) else None
    rc2, out2 = run([tool, '-q', '-C', 'updateinfo', 'list', '--security'], 300)
    sec = parse_dnf_updateinfo(out2) if rc2 == 0 else None
    reboot = None
    if which('needs-restarting'):
        rc3, _ = run(['needs-restarting', '-r'], 60)
        reboot = True if rc3 == 1 else (False if rc3 == 0 else None)
    rc4, out4 = run(['rpm', '-qa', '--qf', '%{INSTALLTIME}\\n'], 30)
    times = [to_int(x) for x in out4.split()] if rc4 == 0 else []
    times = [t for t in times if t]
    return {'manager': tool, 'pending_count': pending, 'security_count': sec, 'reboot_required': reboot,
            'last_installed_at': iso_or_none(max(times) if times else None), 'lists_updated_at': None,
            'scanned_at': now_iso(), 'error': err}


def proc_names():
    names = set()
    for p in glob.glob('/proc/[0-9]*/comm'):
        n = read_line(p)
        if n:
            names.add(n)
    return names


def collect_security():
    g = Gather()
    fw_part = read_root_part('firewall')
    upd_part = read_root_part('updates')
    adm_part = read_root_part('admins')
    clam_db = [os.stat(p).st_mtime for p in glob.glob('/var/lib/clamav/daily.c[lv]d') if os.path.exists(p)]
    raw = {
        'now': time.time(),
        'antivirus': g.get('antivirus', lambda: antivirus_from(
            proc_names(), (time.time() - max(clam_db)) / 86400.0 if clam_db else None,
            bool(which('clamscan') or which('clamd')))),
        'updates': (upd_part or {}).get('updates') if upd_part and upd_part.get('updates') else
        g.get('updates', lambda: apt_updates_now() if which('apt') else None),
        'lsblk': g.get('lsblk', lsblk_text, ''),
        'local_admins': g.get('admins', lambda: build_local_admins(
            read_text('/etc/group'), read_text('/etc/passwd'), (adm_part or {}).get('sudoers'),
            (adm_part or {}).get('root_password'))),
        'screen_lock': g.get('screen lock', lambda: parse_dconf_lock(
            [read_text(p) for p in sorted(glob.glob('/etc/dconf/db/*.d/*')) if os.path.isfile(p)])),
        'firewall': (fw_part or {}).get('firewall') if fw_part and fw_part.get('firewall') else
        g.get('firewall', firewall_from_config),
        'root_data_age_s': part_age(fw_part),
    }
    out = build_security(raw)
    if g.warnings:
        out['warnings'] = g.warnings[:10]
    return out


# ================================================================ root data (systemd timer, root only)

MESH_PATHS = ('/usr/local/mesh_services/*/meshagent', '/usr/local/mesh_services/*/*/meshagent',
              '/usr/local/mesh/meshagent', '/opt/meshagent/meshagent')


def find_meshagent():
    for pattern in MESH_PATHS:
        for p in sorted(glob.glob(pattern)):
            if os.path.isfile(p) and os.access(p, os.X_OK):
                return p
    return None


def mesh_node_id_from(text):
    """The MeshCentral node id "node//<base64 with @ and $>" from "meshagent -nodeid" (hex of the 48-byte agent
    key hash) or from a base64 form; same format as the Windows agent's mesh_node_id."""
    for tok in (text or '').split():
        t = tok.strip().strip('"\'')
        if re.match(r'^[0-9a-fA-F]{96}$', t):
            b = base64.b64encode(binascii.unhexlify(t)).decode('ascii').rstrip('=')
            return 'node//' + b.replace('+', '@').replace('/', '$')
        if t.startswith('node//') and re.match(r'^node//[A-Za-z0-9@$]{40,100}$', t):
            return t
        if re.match(r'^[A-Za-z0-9+/@$]{64}$', t):
            return 'node//' + t.replace('+', '@').replace('/', '$')
    return None


def root_part_ports():
    return {'ports': parse_ss(ss_text())}


def root_part_failed():
    source, events = failed_logons_now(short_hostname(), time.time() - 7 * 86400)
    events = sorted(events, key=lambda e: e['ts'])[-500:]
    return {'source': source, 'events': events}


def root_part_firewall():
    ufw = run(['ufw', 'status'], 10)[1] if which('ufw') else None
    fwd = run(['systemctl', 'is-active', 'firewalld'], 5)[1].strip() == 'active'
    nft = None
    if which('nft'):
        rc, out = run(['nft', 'list', 'ruleset'], 10)
        nft = out if rc == 0 else None
    ipt = None
    if not nft and which('iptables'):
        rc, out = run(['iptables', '-S'], 10)
        ipt = out if rc == 0 else None
    return {'firewall': firewall_summary(ufw, fwd, nft, ipt)}


def root_part_admins():
    texts = [read_text('/etc/sudoers') or '']
    for p in sorted(glob.glob('/etc/sudoers.d/*')):
        base = os.path.basename(p)
        if base.endswith('~') or '.' in base or not os.path.isfile(p):
            continue   # sudo itself skips these files
        texts.append(read_text(p) or '')
    sud = parse_sudoers(texts)
    sud['checked'] = True
    root_pw = 'unknown'
    for line in (read_text('/etc/shadow') or '').splitlines():
        p = line.split(':')
        if len(p) > 1 and p[0] == 'root':
            root_pw = 'empty' if p[1] == '' else ('locked' if p[1].startswith(('!', '*')) else 'set')
            break
    return {'sudoers': sud, 'root_password': root_pw}


def root_part_hw():
    dmi = read_dmi_private()
    rc, out = run(['dmidecode', '-t', '17'], 10)
    inst = install_date_guess()
    if which('rpm'):
        rc2, o2 = run(['rpm', '-q', '--qf', '%{INSTALLTIME}', 'basesystem'], 10)
        if rc2 == 0 and to_int(o2):
            inst = min(x for x in (inst, float(to_int(o2))) if x)
    return {'dmi': dmi, 'memory_modules': parse_dmidecode_memory(out) if rc == 0 else [], 'install_date': inst}


def root_part_mesh():
    agent = find_meshagent()
    if not agent:
        return {'installed': False, 'mesh_node_id': None}
    rc, out = run([agent, '-nodeid'], 15, cwd=os.path.dirname(agent))
    return {'installed': True, 'path': agent, 'mesh_node_id': mesh_node_id_from(out)}


def root_part_smart():
    if not which('smartctl'):
        return {'available': False, 'disks': {}}
    disks = {}
    for d in parse_lsblk(lsblk_text()):
        name = d['kname']
        if d['type'] != 'disk' or re.match(r'^(loop|ram|zram|sr|fd|nbd|md)', name):
            continue
        rc, out = run(['smartctl', '-j', '-H', '-A', '-i', '/dev/' + name], 20)
        if not out.strip().startswith('{'):
            rc, out = run(['smartctl', '-H', '/dev/' + name], 20)
        disks[name] = parse_smartctl(out)
    return {'available': True, 'disks': disks}


def root_part_updates():
    if which('apt'):
        return {'updates': apt_updates_now()}
    if which('dnf') or which('yum'):
        return {'updates': dnf_updates_now()}
    return {'updates': None}


def _mesh_age(old):
    return 300 if (old or {}).get('installed') and not (old or {}).get('mesh_node_id') else 3600


def root_part_usbklog():
    """The USB lines of the kernel log of the last 2 hours with their wall-clock times (the zabbix user usually may not
    read the journal). orbit.usb reads them for the exact time of a plug or unplug."""
    lines = usb_klog_lines(2 * 3600)
    return {'lines': lines[-600:]}


ROOT_PARTS = (('ports', 0, root_part_ports), ('failed', 0, root_part_failed), ('firewall', 0, root_part_firewall),
              ('admins', 0, root_part_admins), ('hw', 3600, root_part_hw), ('mesh', _mesh_age, root_part_mesh),
              ('smart', 3600, root_part_smart), ('updates', 6 * 3600, root_part_updates),
              ('usbklog', 0, root_part_usbklog))
SLOW_PARTS = ('smart', 'updates')


def root_only_dir(path):
    """True for a real folder (not a link) owned by root that neither its group nor others can write."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return statmod.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022


def root_refresh(force=False, skip_slow=False, only=None):
    """Runs as root from orbit-root-collect.service: refreshes each part of the root data whose file is older than
    its period, fast parts first. Each file is written atomically, mode 0640, group zabbix."""
    if not is_root():
        sys.stderr.write('orbit_collect.py --root-refresh must run as root (it is started by orbit-root-collect.timer)\n')
        return 2
    gid = zabbix_gid()
    if not os.path.isdir(ROOT_DIR):
        os.makedirs(ROOT_DIR, 0o750)
    for d in (DATA_DIR, ROOT_DIR):
        if not root_only_dir(d):   # root writes here: only into real folders nobody else can change
            sys.stderr.write('%s must be a folder owned by root that only root can write (run the installer again)\n' % d)
            return 2
    os.chmod(ROOT_DIR, 0o750)
    if gid is not None:
        os.chown(ROOT_DIR, 0, gid)
    rc = 0
    for name, period, fn in ROOT_PARTS:
        if only and name not in only:
            continue
        if skip_slow and name in SLOW_PARTS:
            continue
        old = read_root_part(name)
        max_age = period(old) if callable(period) else period
        age = part_age(old)
        if not force and old is not None and age is not None and age < max_age:
            continue
        t0 = time.time()
        try:
            data = fn()
        except Exception as e:
            data = {'error': short_error(e)}
            rc = 1
        data['at'] = time.time()
        data['collected_at'] = now_iso()
        data['took_ms'] = int((time.time() - t0) * 1000)
        write_file_atomic(os.path.join(ROOT_DIR, name + '.json'), to_json(data), 0o640, gid)
    return rc


# ================================================================ main

# ================================================================ USB and peripheral events (orbit.usb)
# Same events, kinds and detail as the Windows collector (usb.ps1, docs/usb-events.md): usb_connected, usb_removed,
# usb_at_boot (plugged in while the PC was off: the time is a window), usb_unseen (plugged in and removed while nobody looked).
# Sources: /sys/bus/usb/devices (what is plugged in), lsblk (disk size, mount point, label), the kernel log through the root
# part "usbklog" (exact plug / unplug times) and a state file (the set seen last time, the boot id).

USB_STATE_FILE = 'usb-state.json'
USB_KINDS = ('usb_connected', 'usb_removed', 'usb_at_boot', 'usb_unseen')
USB_PORT_RE = re.compile(r'^\d+-\d+(\.\d+)*$')
USB_BLOCK_PORT_RE = re.compile(r'/(\d+-\d+(?:\.\d+)*)/\d+-\d+(?:\.\d+)*:\d+\.\d+/')
USB_KLOG_RE = re.compile(r'^(\d{9,}(?:\.\d+)?)\s+\S+\s+kernel:\s+(?:\[\s*[\d.]+\]\s*)?usb (\d+-\d+(?:\.\d+)*): (.*)$')
USB_VENDORS = {
    '046d': 'Logitech', '0781': 'SanDisk', '058f': 'Alcor', '090c': 'Silicon Motion', '0951': 'Kingston', '13fe': 'Kingston',
    '0930': 'Toshiba', '054c': 'Sony', '18d1': 'Google', '04e8': 'Samsung', '05ac': 'Apple', '0bda': 'Realtek',
    '04f2': 'Chicony', '413c': 'Dell', '03f0': 'HP', '17ef': 'Lenovo', '045e': 'Microsoft', '04b8': 'Epson',
    '04a9': 'Canon', '04f9': 'Brother', '152d': 'JMicron', '174c': 'ASMedia', '1058': 'Western Digital',
    '0bc2': 'Seagate', '12d1': 'Huawei', '2717': 'Xiaomi', '22b8': 'Motorola', '0b05': 'ASUS', '1532': 'Razer',
}
USB_BIG_DISK = 128e9


def usb_read_sysfs(base='/sys/bus/usb/devices'):
    """The USB devices plugged in now (root hubs and interfaces left out), from sysfs."""
    out = []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for n in names:
        if not USB_PORT_RE.match(n):
            continue
        d = os.path.join(base, n)
        ifaces = []
        for i in sorted(glob.glob(os.path.join(d, n + ':*'))):
            ifaces.append({'class': (read_line(os.path.join(i, 'bInterfaceClass')) or '').lower(),
                           'subclass': (read_line(os.path.join(i, 'bInterfaceSubClass')) or '').lower(),
                           'protocol': (read_line(os.path.join(i, 'bInterfaceProtocol')) or '').lower()})
        out.append({'port': n, 'vid': (read_line(os.path.join(d, 'idVendor')) or '').lower(),
                    'pid': (read_line(os.path.join(d, 'idProduct')) or '').lower(),
                    'manufacturer': read_line(os.path.join(d, 'manufacturer')), 'product': read_line(os.path.join(d, 'product')),
                    'serial': read_line(os.path.join(d, 'serial')), 'dev_class': (read_line(os.path.join(d, 'bDeviceClass')) or '').lower(),
                    'removable': read_line(os.path.join(d, 'removable')), 'ifaces': ifaces})
    return out


def usb_classify(dev):
    """storage | phone | keyboard | mouse | printer | camera | audio | network | hub | bluetooth | other."""
    cl = [i['class'] for i in dev.get('ifaces') or []] + [dev.get('dev_class') or '']
    name = ' '.join(str(dev.get(k) or '') for k in ('manufacturer', 'product'))
    protos = [(i['class'], i['protocol']) for i in dev.get('ifaces') or []]
    ifc = [i for i in dev.get('ifaces') or []]
    if '08' in cl:
        return 'storage'
    if any(i['class'] == '06' and i['subclass'] == '01' for i in ifc) or re.search(r'(?i)\bMTP\b|iPhone|Android|Portable Device', name):
        return 'phone'
    if ('03', '01') in protos or re.search(r'(?i)\bkeyboard\b', name):
        return 'keyboard'
    if ('03', '02') in protos or re.search(r'(?i)\bmouse\b', name):
        return 'mouse'
    if '07' in cl:
        return 'printer'
    if '0e' in cl:
        return 'camera'
    if '01' in cl and '03' not in cl:
        return 'audio'
    if any(i['class'] in ('02', '0a') and i['subclass'] == '06' for i in ifc) or re.search(r'(?i)ethernet|lan adapter', name):
        return 'network'
    if 'e0' in cl:
        return 'bluetooth'
    if '09' in cl:
        return 'hub'
    return 'other'


def usb_block_port(name, realpath=os.path.realpath):
    """The USB port ("1-2") a block device hangs under, from its sysfs path."""
    m = USB_BLOCK_PORT_RE.search(realpath('/sys/block/' + name) + '/')
    return m.group(1) if m else None


def usb_parse_lsblk(text, port_of=usb_block_port):
    """port -> {size, vendor, model, mount, label, fs} for the USB disks in `lsblk -J -b` output."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return {}
    out = {}
    for d in (data.get('blockdevices') if isinstance(data, dict) else None) or []:
        if not isinstance(d, dict) or (d.get('tran') or '') != 'usb':
            continue
        port = port_of(d.get('name') or '')
        if not port:
            continue
        mount = label = fs = None
        for x in [d] + [c for c in d.get('children') or [] if isinstance(c, dict)]:
            mount = mount or clean_text(x.get('mountpoint'), 200)
            label = label or clean_text(x.get('label'), 64)
            fs = fs or clean_text(x.get('fstype'), 16)
        size = to_int(d.get('size'))
        cur = out.get(port)
        if cur is None or (size or 0) > (cur['size'] or 0):
            out[port] = {'size': size, 'vendor': clean_text(d.get('vendor'), 64), 'model': clean_text(d.get('model'), 128),
                         'mount': mount, 'label': label, 'fs': fs}
    return out


def usb_entries(devs, disks):
    """The devices the dashboard cares about: one dict per physical device, built-in ones (fixed ports, radios, hubs) dropped."""
    out = []
    for d in devs:
        cls = usb_classify(d)
        removable = d.get('removable')
        if removable == 'fixed' or cls == 'bluetooth' or (cls == 'hub' and removable != 'removable'):
            continue
        disk = disks.get(d['port']) or {}
        vendor = disk.get('vendor') or d.get('manufacturer') or USB_VENDORS.get(d['vid'])
        product = disk.get('model') or d.get('product')
        name = ' '.join(x for x in (vendor, product) if x)
        if vendor and product and product.lower().startswith(vendor.lower()):
            name = product
        serial = d.get('serial')
        out.append({
            'devid': '%s:%s:%s' % (d['vid'], d['pid'], serial.lower() if serial else 'port' + d['port']),
            'class': cls, 'name': (name or 'USB device %s:%s' % (d['vid'], d['pid']))[:128], 'vendor': clean_text(vendor, 64),
            'product': clean_text(product, 128), 'vid': d['vid'], 'pid': d['pid'], 'serial': clean_text(serial, 128),
            'unique_serial': bool(serial), 'size_bytes': disk.get('size'), 'drive': disk.get('mount'),
            'label': disk.get('label'), 'fs': disk.get('fs'), 'port': d['port']})
    return out


def usb_parse_klog(lines):
    """Plug sessions from kernel log lines (journalctl -k -o short-unix): [{port, vid, pid, product, manufacturer, serial,
    start, end}], oldest first. `end` is None while the device is plugged in."""
    sessions, cur = [], {}
    for line in lines or []:
        m = USB_KLOG_RE.match(line)
        if not m:
            continue
        ts, port, msg = float(m.group(1)), m.group(2), m.group(3)
        if re.match(r'new (low|full|high|super)[-\w]* USB device number', msg):
            s = {'port': port, 'vid': None, 'pid': None, 'product': None, 'manufacturer': None, 'serial': None, 'start': ts, 'end': None}
            cur[port] = s
            sessions.append(s)
            continue
        s = cur.get(port)
        if s is None:
            continue
        mm = re.match(r'New USB device found, idVendor=([0-9a-fA-F]{4}), idProduct=([0-9a-fA-F]{4})', msg)
        if mm:
            s['vid'], s['pid'] = mm.group(1).lower(), mm.group(2).lower()
        elif msg.startswith('Product: '):
            s['product'] = clean_text(msg[9:], 128)
        elif msg.startswith('Manufacturer: '):
            s['manufacturer'] = clean_text(msg[14:], 64)
        elif msg.startswith('SerialNumber: '):
            s['serial'] = clean_text(msg[14:], 128)
        elif msg.startswith('USB disconnect'):
            s['end'] = ts
            cur.pop(port, None)
    return sessions


def usb_klog_lines(since_s, max_lines=2000):
    """USB lines of the kernel log of the last `since_s` seconds (needs journal access: root, or the adm / systemd-journal group)."""
    rc, out = run(['journalctl', '-k', '-o', 'short-unix', '--no-pager', '-q', '--since', '@%d' % int(time.time() - since_s)], 6)
    if rc != 0:
        return []
    return [l for l in out.splitlines() if ' kernel: ' in l and ' usb ' in l][-max_lines:]


def _usb_match(entry, sess):
    if not sess.get('vid') or entry['vid'] != sess['vid'] or entry['pid'] != sess['pid']:
        return False
    if entry['serial'] or sess.get('serial'):
        return (entry['serial'] or '').lower() == (sess.get('serial') or '').lower()
    return entry['port'] == sess['port']


def usb_label(e):
    cls = e['class']
    if cls == 'storage':
        return 'USB disk' if (e.get('size_bytes') or 0) > USB_BIG_DISK else 'Pen drive'
    return {'phone': 'Phone', 'keyboard': 'Keyboard', 'mouse': 'Mouse', 'printer': 'Printer', 'camera': 'Camera',
            'audio': 'Audio device', 'network': 'USB network adapter', 'hub': 'USB hub'}.get(cls, 'USB device')


def usb_event(kind, e, at, source, w_from, w_to, user):
    import hashlib
    size = e.get('size_bytes')
    gb = ' %g GB' % round(size / 1e9, 1) if size else ''
    what = '%s %s%s' % (usb_label(e), e['name'], gb)
    title = {'usb_connected': what + ' plugged in', 'usb_removed': what + ' unplugged',
             'usb_at_boot': what + ' was plugged in while the PC was off (seen at boot)'}.get(
        kind, what + ' was plugged in and removed while Orbit was not watching')
    if user and kind in ('usb_connected', 'usb_removed'):
        title += ' (user %s)' % user
    digest = hashlib.sha1(e['devid'].encode('utf-8')).hexdigest()[:12]
    detail = {'class': e['class'], 'name': e['name'], 'vendor': e['vendor'], 'product': e['product'], 'vid': e['vid'],
              'pid': e['pid'], 'serial': e['serial'], 'unique_serial': e['unique_serial'], 'size_bytes': e['size_bytes'],
              'drive': e['drive'], 'label': e['label'], 'fs': e['fs'], 'user': user, 'source': source,
              'window_from': iso_or_none(w_from), 'window_to': iso_or_none(w_to)}
    return {'kind': kind, 'at': iso_or_none(at), 'title': title, 'detail': detail,
            'key': 'usb:%s:%s%s:%s:%d' % (kind[4:], e['vid'], e['pid'], digest, int(at // 60))}


def usb_reconcile(state, entries, sessions, now, boot_id, boot_ts, user=None, gap_s=300, grace_s=120):
    """State of the previous run (None = first run) + what is plugged in + kernel-log sessions -> (events, new state).
    state = {'snapshot_at', 'boot_id', 'present': {devid: entry}, 'seen': {key: ts}}."""
    first = state is None
    prev = {} if first else dict(state.get('present') or {})
    snap = None if first else float(state.get('snapshot_at') or 0)
    rebooted = (not first and bool(state.get('boot_id')) and bool(boot_id) and state['boot_id'] != boot_id)
    gap = not first and not rebooted and now - snap > gap_s
    seen = {} if first else dict(state.get('seen') or {})
    present = {e['devid']: e for e in entries}
    events = []

    def recent(t):
        return user if -120 <= now - t <= 600 else None

    for devid, e in present.items():
        if devid in prev or first:
            continue
        sess = None
        for s in sessions:
            if _usb_match(e, s) and s['start'] > snap - 2:
                sess = s
        if rebooted and (sess is None or sess['start'] <= boot_ts + grace_s):
            events.append(usb_event('usb_at_boot', e, boot_ts, 'boot', snap, boot_ts, None))
        elif sess is not None:
            events.append(usb_event('usb_connected', e, sess['start'], 'log', snap, now, recent(sess['start'])))
        else:
            events.append(usb_event('usb_connected', e, now, 'live', snap, now, user))
    for devid, e in prev.items():
        if devid in present or first:
            continue
        sess = None
        for s in sessions:
            if _usb_match(e, s) and s['end'] and s['end'] > snap:
                sess = s
        if sess is not None and not rebooted:
            events.append(usb_event('usb_removed', e, sess['end'], 'log', snap, now, recent(sess['end'])))
        elif rebooted:
            events.append(usb_event('usb_removed', e, boot_ts, 'boot', snap, boot_ts, None))
        else:
            events.append(usb_event('usb_removed', e, now, 'live', snap, now, user))
    if not first:
        known = list(present.values()) + list(prev.values())
        for s in sessions:
            if not s.get('vid') or s['start'] <= snap + 1 or any(_usb_match(e, s) for e in known):
                continue
            sk = '%s:%s:%s:%d' % (s['vid'], s['pid'], s.get('serial') or s['port'], int(s['start']))
            if sk in seen:
                continue
            seen[sk] = now
            vendor = s.get('manufacturer') or USB_VENDORS.get(s['vid'])
            name = ' '.join(x for x in (vendor, s.get('product')) if x) or 'USB device %s:%s' % (s['vid'], s['pid'])
            e = {'devid': '%s:%s:%s' % (s['vid'], s['pid'], (s.get('serial') or 'port' + s['port']).lower()), 'class': 'other',
                 'name': name[:128], 'vendor': vendor, 'product': s.get('product'), 'vid': s['vid'], 'pid': s['pid'],
                 'serial': s.get('serial'), 'unique_serial': bool(s.get('serial')), 'size_bytes': None, 'drive': None,
                 'label': None, 'fs': None, 'port': s['port']}
            if not rebooted and not gap:
                events.append(usb_event('usb_connected', e, s['start'], 'log', snap, now, recent(s['start'])))
                events.append(usb_event('usb_removed', e, s['end'] or now, 'log', snap, now, recent(s['end'] or now)))
            else:
                events.append(usb_event('usb_unseen', e, s['start'], 'log', s['start'], s['end'], None))
    seen = {k: v for k, v in seen.items() if now - v < 3 * 86400}
    events.sort(key=lambda x: x['at'])
    return events, {'snapshot_at': now, 'boot_id': boot_id, 'present': present, 'seen': seen}


USB_KEEP_PENDING = False   # "orbit.usb --keep-pending": the live service's run (agent/linux/updater/orbit_live.py)
USB_LOCK_WAIT_S = 5


def usb_state_lock(wait_s=USB_LOCK_WAIT_S):
    """One run at a time on the USB state (the Zabbix item and the live service's run can meet): an open lock file
    (flock), None without fcntl or as root (no state then), False when another run held it for wait_s."""
    try:
        import fcntl
    except ImportError:
        return None
    if is_root():
        return None
    flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0)
    try:
        fd = os.open(os.path.join(STATE_DIR, 'usb-state.lock'), flags, 0o600)
    except OSError:
        return None
    until = time.time() + wait_s
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except OSError:
            if time.time() >= until:
                os.close(fd)
                return False
            time.sleep(0.1)


def split_usb_pending(pending, events, keep_pending=False, max_events=50):
    """(what this run prints, what stays pending). A normal (Zabbix) run prints up to max_events and keeps the rest;
    --keep-pending (the live service's run) prints them too but keeps them all pending, so the next Zabbix run reports
    them again (the server stores each key once) and a push that gets lost loses nothing."""
    allev = list(pending) + list(events)
    if keep_pending:
        return allev[-max_events:], allev[-500:]
    return allev[:max_events], allev[max_events:][-500:]


def collect_usb():
    lock = usb_state_lock()
    if lock is False:
        return {'v': 1, 'events': [], 'present': None, 'logs': None,
                'error': 'busy: another run is reading the USB devices'}
    try:
        return _collect_usb()
    finally:
        if lock:
            os.close(lock)


def _collect_usb():
    now = time.time()
    out = {'v': 1, 'events': [], 'present': None, 'logs': None, 'error': None}
    raw = load_state_json(USB_STATE_FILE)
    state = raw if isinstance(raw, dict) and raw.get('snapshot_at') else None
    boot_id = (read_line('/proc/sys/kernel/random/boot_id') or '')
    boot_ts = boot_time()
    devs = usb_read_sysfs()
    rc, lsb = run(['lsblk', '-J', '-b', '-o', 'NAME,SIZE,SERIAL,VENDOR,MODEL,TRAN,MOUNTPOINT,LABEL,FSTYPE'], 8)
    entries = usb_entries(devs, usb_parse_lsblk(lsb) if rc == 0 else {})
    part = read_root_part('usbklog')
    lines = (part or {}).get('lines')
    out['logs'] = 'root part' if lines is not None else 'journal'
    if lines is None:
        lines = usb_klog_lines(max(3600, now - (state['snapshot_at'] if state else now) + 120))
        if not lines:
            out['logs'] = 'unavailable'
    sessions = usb_parse_klog(lines)
    user = None
    try:
        for s in list_sessions()[0]:
            if s.get('active') and not s.get('remote'):
                user = s.get('user')
                break
    except Exception:
        pass
    events, new_state = usb_reconcile(state, entries, sessions, now, boot_id, boot_ts or now, user)
    pending = list((state or {}).get('pending') or [])
    out['events'], new_state['pending'] = split_usb_pending(pending, events, USB_KEEP_PENDING)
    try:
        write_state(USB_STATE_FILE, to_json(new_state))
    except Exception as e:
        out['error'] = short_error(e)
    out['present'] = len(entries)
    if out['events']:
        out['collected_at'] = now_iso()
    return out


ITEMS = {
    'orbit.usb': collect_usb,
    'orbit.inventory': collect_inventory,
    'orbit.ips': collect_ips,
    'orbit.software': collect_software,
    'orbit.ports': collect_ports,
    'orbit.internet': collect_internet,
    'orbit.internet.detail': collect_internet_detail,
    'orbit.users': collect_users_item,
    'orbit.users.count': collect_users_count,
    'orbit.sessions': collect_sessions,
    'orbit.idle': collect_idle,
    'orbit.logons': collect_logons,
    'orbit.security': collect_security,
    'orbit.neighbors': collect_neighbors,
}
ARRAY_ITEMS = ('orbit.ips', 'orbit.software', 'orbit.ports', 'orbit.sessions', 'orbit.idle', 'orbit.logons')
ITEM_BUDGETS = {'orbit.internet': 6, 'orbit.internet.detail': 6}


def fallback_value(key, err):
    if key in ARRAY_ITEMS:
        return '[]'
    if key == 'orbit.internet':
        return 'offline'
    if key == 'orbit.users.count':
        return '0'
    return to_json({'error': err, 'platform': 'linux', 'agent_version': agent_version(), 'collected_at': now_iso()})


def log_error(key, err):
    """Keeps the reason of a failed item in /var/lib/orbit/agent/errors.log (about the last 256 KB)."""
    path = os.path.join(STATE_DIR, 'errors.log')
    if is_root():
        return   # a run by hand as root shows the error with --debug; the file belongs to the zabbix user
    try:
        if os.path.exists(path) and os.path.getsize(path) > 256 * 1024:
            os.replace(path, path + '.1')
        with open(path, 'a') as f:
            f.write('%s %s %s\n' % (now_iso(), key, err))
    except (OSError, IOError):
        pass


def _alarm(signum, frame):
    raise ItemTimeout('item took longer than its time budget')


def run_item(key, debug=False):
    if not debug:
        warnings.simplefilter('ignore')
        try:
            sys.stderr = open(os.devnull, 'w')
        except (OSError, IOError):
            pass
    has_alarm = hasattr(signal, 'SIGALRM')
    if has_alarm:
        signal.signal(signal.SIGALRM, _alarm)
        signal.alarm(ITEM_BUDGETS.get(key, ITEM_BUDGET_S))
    try:
        result = ITEMS[key]()
        text = result if isinstance(result, str) else to_json(result)
    except Exception as e:
        if debug:
            traceback.print_exc()
        log_error(key, short_error(e))
        text = fallback_value(key, short_error(e))
    finally:
        if has_alarm:
            signal.alarm(0)
    write_out(text)
    return 0


def main(argv):
    global USB_KEEP_PENDING
    args = list(argv[1:])
    debug = '--debug' in args
    if '--keep-pending' in args:   # orbit.usb run by the live service (orbit_live.py): its events stay pending too
        USB_KEEP_PENDING = True
    args = [a for a in args if a not in ('--debug', '--keep-pending')]
    if not args or args[0] in ('-h', '--help'):
        sys.stdout.write(__doc__ + '\n')
        return 0
    cmd = args[0]
    if cmd in ITEMS:
        rc = run_item(cmd, debug)
        try:
            sys.stdout.flush()
        finally:
            os._exit(rc)   # never wait for a check thread that is still blocked (DNS)
    if cmd == '--root-refresh':
        only = None
        if '--only' in args:
            i = args.index('--only')
            only = set((args[i + 1] if i + 1 < len(args) else '').split(','))
        return root_refresh('--force' in args, '--skip-slow' in args, only)
    if cmd == '--device-key':
        key, source = device_key_now()
        sys.stdout.write('%s\n%s\n' % (key or '', source or ''))
        return 0 if key else 1
    if cmd == '--copy-check':
        # L10, for the installer (root): the key installed.json has when it is another machine's (a copied disk image).
        ident = identity_inputs()
        nics = list_physical_nics()
        key, source = device_key_now(ident, nics)
        old = copied_from_key(installed_state().get('device_key'), ident, nics, key if source != 'installed' else None,
                              devicetree_serial())
        sys.stdout.write((old or '') + '\n')
        return 0
    if cmd == '--role':
        dmi = parse_dmi_public()
        types = [int(dmi['chassis_type'])] if (dmi.get('chassis_type') or '').isdigit() else []
        virt = run(['systemd-detect-virt', '--vm'], 3)[1].strip()
        chassis = chassis_name(types, '%s %s' % (dmi.get('sys_vendor') or '', dmi.get('product_name') or ''), virt)
        sys.stdout.write(detect_role(chassis, has_display_manager()) + '\n')
        return 0
    if cmd == '--version':
        sys.stdout.write(agent_version() + '\n')
        return 0
    if cmd == '--list':
        sys.stdout.write('\n'.join(sorted(ITEMS)) + '\n')
        return 0
    sys.stderr.write('Unknown item or command: %s (try --help)\n' % cmd)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv))
