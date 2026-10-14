#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
orbit_live.py - Orbit Live for Linux: tells the Orbit server at once when something changes on this computer.

Run as root by orbit-live.service (at boot; systemd starts it again when it stops). The Linux twin of
agent/updater/OrbitLive.ps1 (docs/live-updates.md). Standard library only, Python 3.6+.

What it watches (every 2 seconds it compares a few small files and folders; nothing heavy runs unless they changed):
  - sign-in / sign-out: the session files of systemd-logind (/run/systemd/sessions) and /run/utmp      -> "sessions"
  - USB devices: /sys/bus/usb/devices. On a change the orbit.usb collector runs at once, as the zabbix user, with
    --keep-pending (its events stay pending for the Zabbix item too: a lost push loses nothing), and its new
    events go in the push                                                                                -> "usb"
  - in use / away: logind's idle hint of the desktop sessions, read every 15 s while one is open           -> "idle"
  - the computer's details: after the install or an update, and right after Orbit Linux Setup has sent this
    computer's details (it touches /var/lib/orbit/enrolled-at), the collectors orbit.inventory and orbit.ips run
    (as the zabbix user) and their JSON goes to Orbit, so a new computer is on Pending with its details at once
                                                                                                      -> "details"
  - copies in X11 desktop sessions: the per-session recorder (agent/linux/clip/orbit_clip.py) hands each copy
    over on the local socket /run/orbit/clip.sock. The user is the one the kernel names for the connecting process
    (SO_PEERCRED), never one written in the line; the session comes from that process's cgroup. Records wait in
    /var/lib/orbit/clip-spool.jsonl (root only, appended to, at most 8 MB) and go out every 30 s      -> "clipboard"
    What may be recorded (Orbit's restriction setting clipboard_log: off | metadata | preview) is asked every 10
    minutes (GET /api/agent/live-settings) and written to /run/orbit/clipboard-log for the recorders.

A push is POST <dashboard>/api/agent/push over the updater's channel (orbit_updater.PinnedHttps: TLS that trusts only
the pinned Orbit root CA, the host name checked, no proxy, no redirects) with the header
"Authorization: Orbit-Agent <update identity>" (/var/lib/orbit/update-id, the same per-machine identity as the
updater; Orbit checks it exactly like a Windows PC's). 3 s timeout (10 s for the details). At most one push per kind
every 5 s (changes in between go together). A failed push is not repeated (the data still comes through Zabbix):
after a refusal (401 / 403 / 404 / 409) it waits 10 minutes, after 429 the server's Retry-After, after a network
error 30 s. Copy records are the exception: they are kept and sent again (they have no other way to Orbit).
It ends after 12 hours or when its own file changed (an update); systemd starts it again. One copy at a time
(/run/orbit/live.lock). Log: /var/log/orbit/live.log (512 KB, one old copy).

    orbit_live.py            run (as root, from orbit-live.service)
    orbit_live.py --once     one look at everything, then exit (troubleshooting)
"""

import json
import os
import re
import select
import socket
import struct
import subprocess
import sys
import time

try:
    import fcntl
except ImportError:  # not Linux (the unit tests run anywhere)
    fcntl = None
try:
    import pwd
except ImportError:
    pwd = None

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)  # orbit_updater.py next to this file (root-owned /opt/orbit/updater)

import orbit_updater as ou  # noqa: E402  (its pinned HTTPS client: one copy of the TLS code)

PREFIX = '/opt/orbit'
DATA_DIR = '/var/lib/orbit'
RUN_DIR = '/run/orbit'
LOG_FILE = '/var/log/orbit/live.log'
SESSIONS_DIR = '/run/systemd/sessions'
UTMP_FILES = ('/run/utmp', '/var/run/utmp')
USB_DIR = '/sys/bus/usb/devices'
CLIP_SOCKET = RUN_DIR + '/clip.sock'
CLIP_LEVEL_FILE = RUN_DIR + '/clipboard-log'
STATE_FILE = DATA_DIR + '/live-state.json'
CLIP_SPOOL = DATA_DIR + '/clip-spool.jsonl'
ENROLLED_FILE = DATA_DIR + '/enrolled-at'

PUSH_PATH = '/api/agent/push'
SETTINGS_PATH = '/api/agent/live-settings'
PUSH_KINDS = ('usb', 'sessions', 'idle')
TICK_S = 2
MIN_GAP_S = 5
IDLE_CHECK_S = 15
AWAY_S = 300  # "away" after 5 minutes without input, like Windows
PUSH_TIMEOUT_S = 3
DETAILS_TIMEOUT_S = 10
REFUSED_WAIT_S = 600
FAIL_WAIT_S = 30
MAX_PUSH_BYTES = 60 * 1024  # the server takes 64 KB
MAX_PUSH_EVENTS = 25
COLLECTOR_TIMEOUT_S = 60
DETAILS_RETRY_S = (15, 30, 60, 120, 300)  # after "not known yet" (404): Orbit Linux Setup enrolls after the install
DETAILS_GIVE_UP_S = 1800
DETAILS_WAITING_TRIES = 5
LEVEL_EVERY_S = 600
LEVELS = ('off', 'metadata', 'preview')
DEFAULT_LEVEL = 'metadata'  # what the recorder records while Orbit's answer is not known (like the Windows tray)
CLIP_PUSH_EVERY_S = 30
CLIP_MAX_PER_PUSH = 200
CLIP_SPOOL_BYTES = 8 * 1024 * 1024  # the spool file: one cap for writing and reading; a record past it is not kept
CLIP_KINDS = ('text', 'files', 'image', 'other', 'excluded', 'unsupported')
UNSUPPORTED_REASONS = ('wayland', 'no_x11')
CLIP_HOUR_CAP = 300  # copies per user and hour, like the Windows tray; then one "throttled" record
CLIP_MAX_LINE = 16 * 1024
CLIP_MAX_CLIENTS = 64
CLIP_MAX_PER_UID = 8  # open recorder connections per user (one per desktop session, plus reconnects)
CLIP_LINES_PER_READ = 50
MAX_RUN_S = 12 * 3600
LOG_MAX = 512 * 1024
HEX64_RE = re.compile(r'^[0-9a-f]{64}$')
USB_PORT_RE = re.compile(r'^\d+-\d+(\.\d+)*$')
SESSION_SCOPE_RE = re.compile(r'/session-(\d{1,5})\.scope')
SAFE_PATH = ('/usr/sbin', '/usr/bin', '/sbin', '/bin')
_CONTROL = re.compile(r'[\x00-\x1f\x7f]+')


# ---------------------------------------------------------------- small helpers
def utc_iso(ts=None):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() if ts is None else ts))


def which(name):
    for d in SAFE_PATH:
        p = os.path.join(d, name)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def read_text(path, limit=1024 * 1024):
    try:
        with open(path, 'rb') as f:
            return f.read(limit).decode('utf-8', 'replace')
    except (OSError, IOError):
        return None


def write_atomic(path, text, mode=0o600):
    """A file of root's own (DATA_DIR / RUN_DIR): through a new temporary file (O_EXCL | O_NOFOLLOW), then renamed."""
    d = os.path.dirname(path)
    tmp = os.path.join(d, '.%s.%d.tmp' % (os.path.basename(path), os.getpid()))
    try:
        os.unlink(tmp)
    except OSError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0),
                 mode)
    try:
        with os.fdopen(fd, 'wb') as f:
            if hasattr(os, 'fchmod'):
                os.fchmod(f.fileno(), mode)
            f.write(text.encode('utf-8'))
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def clean(value, limit):
    """A display string from a recorder's line: str only, control characters as spaces, at most `limit` characters."""
    if not isinstance(value, str):
        return None
    t = _CONTROL.sub(' ', value).strip()
    return t[:limit] or None


def whole(value, low=0, high=2 ** 53 - 1):
    if isinstance(value, bool) or not isinstance(value, int) or value < low:
        return None
    return min(value, high)


class Log(object):
    def __init__(self, path=LOG_FILE, echo=False):
        self.path, self.echo, self.last = path, echo, {}

    def __call__(self, message, level='INFO'):
        line = '%s [%s] %s' % (time.strftime('%Y-%m-%d %H:%M:%S'), level, message)
        if self.echo:
            print(line)
        try:
            d = os.path.dirname(self.path)
            if not os.path.isdir(d):
                os.makedirs(d, 0o700)
            if os.path.isfile(self.path) and os.path.getsize(self.path) > LOG_MAX:
                os.replace(self.path, self.path + '.1')
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, 'O_NOFOLLOW', 0), 0o600)
            with os.fdopen(fd, 'a') as f:
                f.write(line + '\n')
        except (OSError, IOError):
            pass

    def once(self, key, message, level='WARN', minutes=60, now=None):
        """The same problem is logged once per `minutes` (a machine that can't reach Orbit for a day writes a few lines)."""
        now = time.time() if now is None else now
        if key in self.last and now - self.last[key] < minutes * 60:
            return
        self.last[key] = now
        self(message, level)


# ---------------------------------------------------------------- the channel (installed.json, pinned CA, identity)
def load_channel(data_dir=DATA_DIR, prefix=PREFIX):
    """installed.json + the pinned CA + the update identity -> {ok, base, key, auth, ca, python, version, error}. Read
    for every push (a few small files): a new identity (copied machine repair) or address is used at once."""
    try:
        with open(os.path.join(data_dir, 'installed.json'), 'r') as f:
            inst = json.load(f)
    except (OSError, IOError, ValueError):
        return {'ok': False, 'error': 'no readable installed.json'}
    if not isinstance(inst, dict):
        return {'ok': False, 'error': 'installed.json is not an object'}
    key = str(inst.get('device_key') or '')
    if not key:
        return {'ok': False, 'error': 'installed.json has no device_key'}
    base = str(inst.get('dashboard') or '')
    if not ou.DASHBOARD_RE.match(base):
        return {'ok': False, 'error': "installed.json: bad dashboard address '%s'" % base}
    ca = os.path.join(prefix, 'orbit-root-ca.crt')
    if not os.path.isfile(ca):
        return {'ok': False, 'error': 'no pinned Orbit root CA (%s)' % ca}
    identity = (read_text(os.path.join(data_dir, 'update-id'), 4096) or '').strip()
    if not HEX64_RE.match(identity):
        return {'ok': False, 'error': 'no update identity yet (%s/update-id)' % data_dir}
    py = str(inst.get('python') or '')
    if not (py.startswith('/') and os.path.basename(py).startswith(('python3', 'platform-python'))):
        py = '/usr/bin/python3'
    version = (read_text(os.path.join(prefix, 'version.txt'), 64) or str(inst.get('version') or '')).strip()
    return {'ok': True, 'base': base, 'key': key, 'auth': 'Orbit-Agent ' + identity, 'ca': ca, 'python': py,
            'version': version if ou.parse_version(version) else '0.0.0', 'error': None}


# ---------------------------------------------------------------- what changed (pure)
def session_fingerprint(sessions_dir=SESSIONS_DIR, utmp_files=UTMP_FILES):
    """Changes when a session starts or ends: logind's session files (their names; *.ref are the session's pipes) and
    the time /run/utmp was written (systems without logind)."""
    try:
        names = tuple(sorted(n for n in os.listdir(sessions_dir) if not n.endswith('.ref') and not n.startswith('.')))
    except OSError:
        names = None
    stamp = None
    for p in utmp_files:
        try:
            stamp = os.stat(p).st_mtime_ns
            break
        except (OSError, AttributeError):
            continue
    return names, stamp


def usb_fingerprint(usb_dir=USB_DIR):
    """The USB devices plugged in now (their ports, like the collector reads them), or None when it can't be read."""
    try:
        return tuple(sorted(n for n in os.listdir(usb_dir) if USB_PORT_RE.match(n)))
    except OSError:
        return None


def ready_kinds(dirty, last_sent, now, gap=MIN_GAP_S):
    """(the changed kinds whose last push is at least `gap` s old, seconds until the next waiting one may go)."""
    ready, wait = [], 0
    for k in PUSH_KINDS:
        if not dirty.get(k):
            continue
        left = gap - (now - last_sent[k]) if k in last_sent else 0
        if left <= 0:
            ready.append(k)
        else:
            s = int(left) + (1 if left > int(left) else 0)
            if wait == 0 or s < wait:
                wait = s
    return ready, wait


def idle_states(sessions, now, idle_fn, away_s=AWAY_S):
    """Desktop sessions -> {"<session id>": "<user>|in_use" or "<user>|away"} (logind's idle hint, like the Windows
    session helper's files); sessions whose idle time is unknown count as in use."""
    out = {}
    for s in sessions:
        if (s.get('type') or '') not in ('x11', 'wayland', 'mir'):
            continue
        idle = idle_fn(s, now)
        state = 'away' if idle is not None and idle >= away_s else 'in_use'
        out[str(s.get('session_id'))] = '%s|%s' % (str(s.get('user') or '').lower(), state)
    return out


def idle_changed(before, after):
    """True when a desktop session appeared or went, or crossed in use <-> away. The first look only remembers."""
    if before is None:
        return False
    return before != after


def usb_events_from(text):
    """The orbit.usb collector's JSON -> its USB events (with a key); [] for an error, "busy" or anything odd."""
    try:
        j = json.loads(text or '')
    except ValueError:
        return []
    events = j.get('events') if isinstance(j, dict) else None
    if not isinstance(events, list):
        return []
    return [e for e in events if isinstance(e, dict) and str(e.get('kind') or '').startswith('usb_') and e.get('key')]


def push_body(device_key, kinds, usb_events=None, now=None):
    """UTF-8 JSON {device_key, kinds, at, usb?: {events}}: at most MAX_PUSH_EVENTS events (the newest) and
    MAX_PUSH_BYTES; what does not fit still comes through Zabbix."""
    kinds = [k for i, k in enumerate(kinds) if k in PUSH_KINDS and k not in kinds[:i]]
    events = [e for e in (usb_events or []) if e is not None][-MAX_PUSH_EVENTS:]
    while True:
        body = {'device_key': device_key, 'kinds': kinds, 'at': utc_iso(now)}
        if 'usb' in kinds and events:
            body['usb'] = {'events': events}
        data = json.dumps(body, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
        if len(data) <= MAX_PUSH_BYTES or not events:
            return data
        events = events[-(len(events) // 2):] if len(events) > 1 else []


def details_body(device_key, inventory_text, ips_text, now=None):
    """UTF-8 JSON {device_key, kinds: ["details"], at, details: {inventory, ips}}, with the collectors' JSON as they
    printed it; None when the inventory is not a JSON object with a device_key. Without the ips part when both would
    not fit in MAX_PUSH_BYTES; None when the inventory alone doesn't."""
    inv = (inventory_text or '').strip()
    ips = (ips_text or '').strip()
    try:
        o = json.loads(inv)
    except ValueError:
        return None
    if not isinstance(o, dict) or not o.get('device_key'):
        return None
    try:
        ips_ok = isinstance(json.loads(ips), list)
    except ValueError:
        ips_ok = False
    head = '{"device_key":%s,"kinds":["details"],"at":"%s","details":{"inventory":%s' % (
        json.dumps(device_key, ensure_ascii=False), utc_iso(now), inv)
    data = (head + (',"ips":' + ips if ips_ok else '') + '}}').encode('utf-8')
    if len(data) > MAX_PUSH_BYTES and ips_ok:
        data = (head + '}}').encode('utf-8')
    return data if len(data) <= MAX_PUSH_BYTES else None


def answer_word(body, field):
    try:
        j = json.loads(body.decode('utf-8'))
    except (ValueError, UnicodeDecodeError, AttributeError):
        return ''
    return str(j.get(field) or '') if isinstance(j, dict) else ''


def retry_after(headers, default=60):
    try:
        return min(max(int(headers.get('retry-after') or default), 1), 3600)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- copy records (pure)
def peer_session(pid, proc='/proc'):
    """The logind session of a process (its cgroup "session-<n>.scope"), as orbit.users numbers it; None if unknown."""
    text = read_text('%s/%d/cgroup' % (proc, pid), 64 * 1024) if isinstance(pid, int) and pid > 0 else None
    m = SESSION_SCOPE_RE.search(text or '')
    return int(m.group(1)) if m else None


def clip_record(obj, user, session_id, level, now=None):
    """One recorder line (a dict) -> an orbit.clipboard record, checked and clipped like the server does, with the user
    and session the kernel gave (never the line's own); None for a line that is not a record. No preview unless the
    level is "preview"; nothing at all while it is "off"."""
    if level == 'off' or not isinstance(obj, dict) or not user:
        return None
    kind = obj.get('kind')
    if kind not in CLIP_KINDS:
        return None
    at = obj.get('at') if isinstance(obj.get('at'), str) and ou.parse_utc(obj.get('at')) else utc_iso(now)
    rec = {'at': at, 'user': user, 'session_id': session_id if isinstance(session_id, int) else None, 'kind': kind,
           'app': clean(obj.get('app'), 128), 'title': clean(obj.get('title'), 160)}
    if kind == 'text':
        rec['len'] = whole(obj.get('len'))
        sha = obj.get('sha256')
        rec['sha256'] = sha if isinstance(sha, str) and HEX64_RE.match(sha) else None
        if level == 'preview':
            preview = clean(obj.get('preview'), 100)
            if preview:
                rec['preview'] = preview
    elif kind == 'files':
        files = []
        for f in obj.get('files') if isinstance(obj.get('files'), list) else []:
            if isinstance(f, dict) and clean(f.get('n'), 255):
                files.append({'n': clean(f.get('n'), 255), 's': whole(f.get('s'))})
            if len(files) >= 50:
                break
        rec['files'] = files
        rec['count'] = whole(obj.get('count'), high=2 ** 31 - 1) if obj.get('count') is not None else len(files)
        rec['bytes'] = whole(obj.get('bytes'))
    elif kind == 'image':
        rec['w'], rec['h'] = whole(obj.get('w'), 1, 100000), whole(obj.get('h'), 1, 100000)
    elif kind == 'other':
        rec['fmt'] = clean(obj.get('fmt'), 64)
    elif kind == 'unsupported':
        rec['fmt'] = obj.get('fmt') if obj.get('fmt') in UNSUPPORTED_REASONS else 'wayland'
    return rec


class HourCap(object):
    """At most CLIP_HOUR_CAP records per user and clock hour; the first one over the cap becomes one "throttled"
    record (like the Windows tray), the rest of that hour is dropped."""

    def __init__(self, cap=CLIP_HOUR_CAP):
        self.cap, self.counts = cap, {}

    def admit(self, rec, now=None):
        hour = int((time.time() if now is None else now) // 3600)
        key = (rec['user'], hour)
        n = self.counts.get(key, 0) + 1
        if len(self.counts) > 1000:
            self.counts = dict((k, v) for k, v in self.counts.items() if k[1] == hour)
        self.counts[key] = n
        if n <= self.cap:
            return rec
        if n == self.cap + 1:
            return {'at': rec['at'], 'user': rec['user'], 'session_id': rec.get('session_id'), 'kind': 'throttled',
                    'app': None, 'title': None}
        return None


# ---------------------------------------------------------------- the service
class Live(object):
    def __init__(self, data_dir=DATA_DIR, prefix=PREFIX, run_dir=RUN_DIR, http_factory=None, runner=None,
                 log=None, clock=None, proc='/proc'):
        self.data_dir, self.prefix, self.run_dir, self.proc = data_dir, prefix, run_dir, proc
        self.http_factory = http_factory or ou.PinnedHttps
        self.runner = runner or self._run
        self.log = log or Log()
        self.clock = clock or time.time
        self.state_file = os.path.join(data_dir, 'live-state.json')
        self.spool_file = os.path.join(data_dir, 'clip-spool.jsonl')
        self.enrolled_file = os.path.join(data_dir, 'enrolled-at')
        self.level_file = os.path.join(run_dir, 'clipboard-log')
        self.socket_path = os.path.join(run_dir, 'clip.sock')
        self.blocked_until = 0.0
        self.dirty = dict((k, False) for k in PUSH_KINDS)
        self.last_sent = {}
        self.wait_s = 0
        self.sessions_fp = None
        self.usb_fp = None
        self.graphical = False
        self.idle_prev = None
        self.idle_at = 0.0
        self.details = {'done': False, 'next_at': 0.0, 'tries': 0, 'waiting': 0, 'body': None, 'body_at': 0.0,
                        'started_at': None, 'stamp': None}
        self.level = DEFAULT_LEVEL
        self.level_at = 0.0
        self.clip_next = 0.0
        self.clip_blocked_until = 0.0
        self.spool_bytes = 0
        self.spool = self._load_spool()
        self.cap = HourCap()
        self.server = None
        self.clients = {}
        self.unsupported = set()
        self.collector = None

    # ---- files
    def read_state(self):
        try:
            with open(self.state_file, 'r') as f:
                s = json.load(f)
            return s if isinstance(s, dict) else {}
        except (OSError, IOError, ValueError):
            return {}

    def save_state(self, state):
        try:
            write_atomic(self.state_file, json.dumps(state, separators=(',', ':')))
        except (OSError, IOError) as exc:
            self.log.once('state', 'could not save %s: %s' % (self.state_file, exc))

    @staticmethod
    def _spool_line(rec):
        return (json.dumps(rec, separators=(',', ':'), ensure_ascii=False) + '\n').encode('utf-8')

    def _load_spool(self):
        """The records still waiting (read up to CLIP_SPOOL_BYTES: the same cap as for writing, so nothing written is
        cut off when it is read back)."""
        out = []
        for line in (read_text(self.spool_file, CLIP_SPOOL_BYTES) or '').splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict) and rec.get('kind') in CLIP_KINDS + ('throttled',):
                out.append(rec)
        self.spool_bytes = sum(len(self._spool_line(r)) for r in out)
        return out

    def _append_spool(self, rec):
        """One record more: appended to the spool file (root only, never through a link). False when the file would
        grow past CLIP_SPOOL_BYTES (the record is not kept) or can't be written."""
        line = self._spool_line(rec)
        if self.spool_bytes + len(line) > CLIP_SPOOL_BYTES:
            self.log.once('spool-full', 'copy records: %s is full (%d bytes); new records wait for Orbit to take the '
                                        'older ones' % (self.spool_file, CLIP_SPOOL_BYTES))
            return False
        try:
            fd = os.open(self.spool_file, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, 'O_NOFOLLOW', 0) |
                         getattr(os, 'O_BINARY', 0), 0o600)
            with os.fdopen(fd, 'ab') as f:
                f.write(line)
        except (OSError, IOError) as exc:
            self.log.once('spool', 'could not write %s: %s' % (self.spool_file, exc))
            return False
        self.spool_bytes += len(line)
        return True

    def _save_spool(self):
        """The whole spool again (after Orbit took some records, or "off" emptied it)."""
        lines = [self._spool_line(r) for r in self.spool]
        try:
            write_atomic(self.spool_file, b''.join(lines).decode('utf-8'))
            self.spool_bytes = sum(len(x) for x in lines)
        except (OSError, IOError) as exc:
            self.log.once('spool', 'could not save %s: %s' % (self.spool_file, exc))

    # ---- commands
    @staticmethod
    def _run(argv, timeout):
        """(exit code, stdout text); never raises (124 timed out, 127 not found)."""
        try:
            p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                 close_fds=True, env={'PATH': ':'.join(SAFE_PATH), 'LC_ALL': 'C', 'LANG': 'C'})
        except OSError as exc:
            return 127, str(exc)
        try:
            out, _ = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
            return 124, ''
        return p.returncode, (out or b'').decode('utf-8', 'replace')

    def collect(self, channel, key, *extra):
        """One Orbit collector item, run as the zabbix user exactly like Zabbix runs it -> its JSON text ('' on error)."""
        runuser = which('runuser')
        collect = os.path.join(self.prefix, 'collectors', 'orbit_collect.py')
        if not runuser or not os.path.isfile(collect):
            self.log.once('runuser', 'cannot run the collectors (runuser or %s missing)' % collect)
            return ''
        rc, out = self.runner([runuser, '-u', 'zabbix', '--', channel['python'], '-I', collect, key] + list(extra),
                              COLLECTOR_TIMEOUT_S)
        if rc != 0:
            self.log.once('collect-' + key, '%s did not run (exit %s)' % (key, rc))
            return ''
        return out

    def _collector_module(self):
        """orbit_collect.py itself (its logind reading), for the idle hint. None when it can't be loaded."""
        if self.collector is None:
            d = os.path.join(self.prefix, 'collectors')
            if d not in sys.path:
                sys.path.insert(0, d)
            try:
                import orbit_collect
                self.collector = orbit_collect
            except Exception as exc:  # never stop the service for it
                self.log.once('collector', 'cannot load the collector for idle times: %s' % exc)
                self.collector = False
        return self.collector or None

    # ---- the push
    def send(self, channel, path, body, timeout, method='POST'):
        """(status, headers, body); status 0 with the error text as body on a network or TLS error."""
        try:
            http = self.http_factory(channel['base'], channel['ca'], channel['auth'], timeout=timeout)
            return http.request(method, path, body, max_bytes=64 * 1024, timeout=timeout)
        except ou.UpdateError as exc:
            return 0, {}, str(exc).encode('utf-8')

    def push(self, kinds, usb_events=None, now=None):
        """One push. Never raises, never retries. sent | blocked | no_channel | throttled | refused | failed."""
        now = self.clock() if now is None else now
        if now < self.blocked_until:
            return 'blocked'
        ch = load_channel(self.data_dir, self.prefix)
        if not ch['ok']:
            self.log.once('channel', 'push skipped: %s' % ch['error'])
            self.blocked_until = now + REFUSED_WAIT_S
            return 'no_channel'
        st, headers, _body = self.send(ch, PUSH_PATH, push_body(ch['key'], kinds, usb_events, now), PUSH_TIMEOUT_S)
        if st == 200:
            return 'sent'
        if st == 429:
            wait = retry_after(headers)
            self.blocked_until = now + wait
            self.log.once('throttled', 'the server asks to wait %d s (too many pushes)' % wait)
            return 'throttled'
        if st in (401, 403, 404, 409):
            self.blocked_until = now + REFUSED_WAIT_S
            self.log.once('refused', 'the server refused the push (HTTP %s); trying again in 10 minutes' % st)
            return 'refused'
        self.blocked_until = now + FAIL_WAIT_S
        self.log.once('failed', 'push failed: %s (the data still comes through Zabbix)'
                      % (('HTTP %s' % st) if st else _body.decode('utf-8', 'replace')))
        return 'failed'

    # ---- one look at sessions, USB and idle
    def look(self, now=None):
        """Compares the session files and the USB devices with the last look; reads the idle hint when due. Marks what
        changed (the first look only remembers)."""
        now = self.clock() if now is None else now
        sfp = session_fingerprint()
        if self.sessions_fp is not None and sfp != self.sessions_fp:
            self.dirty['sessions'] = True
            self.idle_at = 0.0  # a session came or went: look at the idle states now
        first = self.sessions_fp is None
        self.sessions_fp = sfp
        ufp = usb_fingerprint()
        if self.usb_fp is not None and ufp is not None and ufp != self.usb_fp:
            self.dirty['usb'] = True
        if ufp is not None:
            self.usb_fp = ufp
        if (first or self.dirty['sessions'] or self.graphical) and now - self.idle_at >= IDLE_CHECK_S:
            self.idle_at = now
            oc = self._collector_module()
            if oc is not None:
                try:
                    sessions, _src = oc.list_sessions()
                    cur = idle_states(sessions, now, oc.session_idle)
                    self.graphical = bool(cur)
                    if idle_changed(self.idle_prev, cur):
                        self.dirty['idle'] = True
                    self.idle_prev = cur
                except Exception as exc:
                    self.log.once('idle', 'idle times not read: %s' % exc)

    def step(self, now=None, settle=True):
        """At most one push of what changed. Returns the push result, or None when nothing was sent."""
        now = self.clock() if now is None else now
        ready, self.wait_s = ready_kinds(self.dirty, self.last_sent, now)
        if not ready:
            return None
        for k in ready:
            self.dirty[k] = False
            self.last_sent[k] = now
        events = []
        if 'usb' in ready:
            ch = load_channel(self.data_dir, self.prefix)
            if ch['ok']:
                if settle:
                    time.sleep(1.5)  # one plug changes several things, and the mount point comes a moment later
                events = usb_events_from(self.collect(ch, 'orbit.usb', '--keep-pending'))
            if not events:
                ready = [k for k in ready if k != 'usb']
        if not ready:
            return None
        return self.push(ready, events, now)

    # ---- the computer's details
    def details_step(self, now=None):
        """Sends the details when due. None (nothing to do now) or created | updated | known | waiting |
        not_enrolled | refused | throttled | failed | no_channel | no_inventory | gave_up."""
        now = self.clock() if now is None else now
        d = self.details
        try:
            stamp = os.stat(self.enrolled_file).st_mtime
        except OSError:
            stamp = None
        if d['started_at'] is None:
            d['started_at'], d['stamp'] = now, stamp
        elif stamp is not None and stamp != d['stamp']:
            # Orbit Linux Setup has just sent this computer's details: Orbit knows it now.
            d.update(stamp=stamp, done=False, tries=0, waiting=0, started_at=now, next_at=now)
        if d['done'] or now < d['next_at']:
            return None
        if now - d['started_at'] >= DETAILS_GIVE_UP_S:
            d['done'] = True
            self.log('details: not sent (Orbit did not take them within 30 minutes); they come through Zabbix')
            return 'gave_up'
        ch = load_channel(self.data_dir, self.prefix)
        if not ch['ok']:
            d['next_at'] = now + 60
            return 'no_channel'
        marker = self.read_state().get('details') or {}
        if marker.get('device_key') == ch['key'] and marker.get('version') == ch['version']:
            d['done'] = True
            return 'known'
        if d['body'] is None or now - d['body_at'] >= 600:
            d['body'] = details_body(ch['key'], self.collect(ch, 'orbit.inventory'), self.collect(ch, 'orbit.ips'), now)
            d['body_at'] = now
        if d['body'] is None:
            d['done'] = True
            self.log.once('details-inventory', 'details: the inventory collector gave no usable JSON; they come '
                                               'through Zabbix')
            return 'no_inventory'
        st, headers, body = self.send(ch, PUSH_PATH, d['body'], DETAILS_TIMEOUT_S)
        if st == 200:
            outcome = answer_word(body, 'details')
            if outcome in ('created', 'updated', 'known'):
                d['done'] = True
                state = self.read_state()
                state['details'] = {'device_key': ch['key'], 'version': ch['version'], 'outcome': outcome,
                                    'sent_at': utc_iso(now)}
                self.save_state(state)
                if outcome != 'known':
                    self.log('details: sent to Orbit (%s)' % outcome)
                return outcome
            d['waiting'] += 1
            if d['waiting'] >= DETAILS_WAITING_TRIES:
                d['done'] = True
            else:
                d['next_at'] = now + 60
            return 'waiting'
        if st == 404:
            d['tries'] += 1
            d['next_at'] = now + DETAILS_RETRY_S[d['tries'] - 1] if d['tries'] <= len(DETAILS_RETRY_S) else float('inf')
            return 'not_enrolled'
        if st == 429:
            d['next_at'] = now + retry_after(headers)
            return 'throttled'
        if st in (401, 403, 409, 413, 422):
            d['next_at'] = float('inf')  # until Orbit Linux Setup sends the details again, or the next start
            self.log.once('details-refused', 'details: Orbit refused them (HTTP %s); they come through Zabbix' % st)
            return 'refused'
        d['next_at'] = now + 60
        self.log.once('details-failed', 'details: push failed (%s); tried again in a minute'
                      % (('HTTP %s' % st) if st else body.decode('utf-8', 'replace')))
        return 'failed'

    # ---- copy records
    def fetch_level(self, now=None, force=False):
        """GET /api/agent/live-settings every 10 minutes -> self.level, written to /run/orbit/clipboard-log for the
        recorders (0644). On any error the last level stays (at first: metadata)."""
        now = self.clock() if now is None else now
        if not force and now - self.level_at < LEVEL_EVERY_S:
            return self.level
        self.level_at = now
        ch = load_channel(self.data_dir, self.prefix)
        if ch['ok']:
            try:
                from urllib.parse import urlencode
            except ImportError:  # pragma: no cover
                from urllib import urlencode
            st, _h, body = self.send(ch, SETTINGS_PATH + '?' + urlencode({'device_key': ch['key']}), None,
                                     PUSH_TIMEOUT_S, method='GET')
            level = answer_word(body, 'clipboard_log') if st == 200 else ''
            if level in LEVELS:
                if level != self.level:
                    self.log('copy report: Orbit says "%s"' % level)
                self.level = level
            elif st not in (0, 200):
                self.log.once('level', 'copy report setting not read (HTTP %s); keeping "%s"' % (st, self.level))
        try:
            write_atomic(self.level_file, self.level + '\n', 0o644)
        except (OSError, IOError) as exc:
            self.log.once('level-file', 'could not write %s: %s' % (self.level_file, exc))
        if self.level == 'off' and self.spool:
            self.spool = []  # "not recorded": what waits is not sent either
            self._save_spool()
        return self.level

    def take_line(self, line, uid, pid, now=None):
        """One line from a recorder (uid / pid from the kernel). Queues the record; returns it or None."""
        now = self.clock() if now is None else now
        if len(line) > CLIP_MAX_LINE:
            return None
        try:
            obj = json.loads(line.decode('utf-8') if isinstance(line, bytes) else line)
        except (ValueError, UnicodeDecodeError):
            return None
        try:
            user = pwd.getpwuid(uid).pw_name if pwd is not None else None
        except KeyError:
            user = None
        if not user or uid == 0:
            return None  # root's own sessions are not recorded (nor can root speak for a user here)
        session = peer_session(pid, self.proc)
        if session is None and isinstance(obj, dict):
            # A recorder that runs outside its session's scope (a desktop started by systemd --user): the session it
            # names for itself. The user stays the kernel's, so this can only label the user's own records.
            session = whole(obj.get('session_id'), 0, 65535)
        rec = clip_record(obj, user, session, self.level, now)
        if rec is None:
            return None
        if rec['kind'] == 'unsupported':
            boot = (read_text('/proc/sys/kernel/random/boot_id', 64) or '').strip()
            mark = '%s:%s:%s:%s' % (boot, uid, session, rec['fmt'])
            state = self.read_state()
            seen = state.get('unsupported') if isinstance(state.get('unsupported'), list) else []
            if mark in seen or mark in self.unsupported:
                return None  # once per session
            self.unsupported.add(mark)
            state['unsupported'] = (seen + [mark])[-200:]
            self.save_state(state)
        rec = self.cap.admit(rec, now)
        if rec is None or not self._append_spool(rec):
            return None
        self.spool.append(rec)
        return rec

    def push_clipboard(self, now=None):
        """Sends what waits (at most CLIP_MAX_PER_PUSH records), every CLIP_PUSH_EVERY_S. Records that Orbit took are
        removed; on an error they stay and go again later. None when nothing was due."""
        now = self.clock() if now is None else now
        if not self.spool or now < self.clip_next or now < self.clip_blocked_until:
            return None
        self.clip_next = now + CLIP_PUSH_EVERY_S
        if self.level == 'off':
            self.spool = []
            self._save_spool()
            return None
        ch = load_channel(self.data_dir, self.prefix)
        if not ch['ok']:
            self.clip_blocked_until = now + REFUSED_WAIT_S
            return 'no_channel'
        n = len(self.spool)
        batch = self.spool[:CLIP_MAX_PER_PUSH]
        while True:
            body = json.dumps({'device_key': ch['key'], 'kinds': ['clipboard'], 'at': utc_iso(now),
                               'clipboard': {'records': batch}}, separators=(',', ':'), ensure_ascii=False)
            data = body.encode('utf-8')
            if len(data) <= MAX_PUSH_BYTES or len(batch) <= 1:
                break
            batch = batch[:len(batch) // 2]
        st, headers, _b = self.send(ch, PUSH_PATH, data, DETAILS_TIMEOUT_S)
        if st == 200 or (st == 413 and len(batch) <= 1):
            self.spool = self.spool[len(batch):]
            self._save_spool()
            if len(self.spool) and n > len(batch):
                self.clip_next = now + MIN_GAP_S  # more waiting: the next batch soon
            return 'sent'
        if st == 429:
            self.clip_blocked_until = now + retry_after(headers)
            return 'throttled'
        if st in (401, 403, 404, 409):
            self.clip_blocked_until = now + REFUSED_WAIT_S
            self.log.once('clip-refused', 'copy records refused (HTTP %s); kept, sent again in 10 minutes' % st)
            return 'refused'
        self.log.once('clip-failed', 'copy records not sent (%s); kept, sent again later' % (st or 'network error'))
        return 'failed'

    # ---- the local socket of the recorders
    def open_socket(self):
        """/run/orbit/clip.sock: any local user may connect (0666; /run/orbit itself is root's, 0755)."""
        if not hasattr(socket, 'AF_UNIX') or not hasattr(socket, 'SO_PEERCRED'):
            return None
        try:
            if os.path.lexists(self.socket_path):
                os.unlink(self.socket_path)
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.bind(self.socket_path)
            os.chmod(self.socket_path, 0o666)
            s.listen(16)
            s.setblocking(False)
            self.server = s
            return s
        except (OSError, socket.error) as exc:
            self.log.once('socket', 'copy records: cannot open %s: %s' % (self.socket_path, exc))
            return None

    def accept(self):
        try:
            conn, _addr = self.server.accept()
        except (OSError, socket.error):
            return
        if len(self.clients) >= CLIP_MAX_CLIENTS:
            conn.close()
            return
        try:
            pid, uid, _gid = struct.unpack('3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                                                                struct.calcsize('3i')))
        except (OSError, socket.error, struct.error):
            conn.close()
            return
        if sum(1 for c in self.clients.values() if c['uid'] == uid) >= CLIP_MAX_PER_UID:
            conn.close()  # one user can't take the places of the others
            return
        conn.setblocking(False)
        self.clients[conn] = {'uid': uid, 'pid': pid, 'buf': b''}

    def read_client(self, conn):
        c = self.clients.get(conn)
        try:
            data = conn.recv(65536)
        except (OSError, socket.error):
            data = b''
        if not data or c is None:
            self.clients.pop(conn, None)
            conn.close()
            return
        c['buf'] += data
        lines = c['buf'].split(b'\n')
        c['buf'] = lines.pop()
        if len(c['buf']) > CLIP_MAX_LINE:  # a line that never ends: the connection goes
            self.clients.pop(conn, None)
            conn.close()
            return
        for line in lines[:CLIP_LINES_PER_READ]:
            if line.strip():
                self.take_line(line, c['uid'], c['pid'])

    # ---- the loop
    def once(self, now=None):
        self.look(now)
        self.step(now)
        self.details_step(now)
        self.fetch_level(now)
        self.push_clipboard(now)

    def run(self):
        if not os.path.isdir(self.data_dir):
            print('No Orbit data folder (%s); nothing to do.' % self.data_dir)
            return 0
        if not os.path.isdir(self.run_dir):
            os.makedirs(self.run_dir, 0o755)
        lock = None
        if fcntl is not None:
            lock = open(os.path.join(self.run_dir, 'live.lock'), 'a')
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except (OSError, IOError):
                lock.close()
                return 0
        me = os.path.abspath(__file__)
        stamp = os.stat(me).st_mtime
        started = self.clock()
        self.log('Orbit Live %s started' % (load_channel(self.data_dir, self.prefix).get('version') or '?'))
        self.open_socket()
        next_watchdog = 0.0
        try:
            while True:
                now = self.clock()
                if now >= next_watchdog:
                    next_watchdog = now + 60
                    try:
                        if os.stat(me).st_mtime != stamp:
                            self.log('updated: this copy ends, systemd starts the new one')
                            return 0
                    except OSError:
                        pass
                    if now - started >= MAX_RUN_S:
                        self.log('restarting (every 12 hours)')
                        return 0
                    if self.server is None:
                        self.open_socket()
                waits = [self.server] if self.server is not None else []
                waits += list(self.clients)
                timeout = TICK_S if not self.wait_s else max(1, min(TICK_S, self.wait_s))
                try:
                    readable, _w, _x = select.select(waits, [], [], timeout) if waits else ([], [], [])
                    if not waits:
                        time.sleep(timeout)
                except (OSError, select.error, ValueError):
                    readable = []
                    time.sleep(timeout)
                for s in readable:
                    if s is self.server:
                        self.accept()
                    else:
                        self.read_client(s)
                try:
                    self.once()
                except Exception as exc:  # one bad round never ends the service
                    self.log.once('step', 'step failed: %s' % exc, 'ERROR')
        finally:
            for c in list(self.clients):
                try:
                    c.close()
                except (OSError, socket.error):
                    pass
            if self.server is not None:
                try:
                    self.server.close()
                    os.unlink(self.socket_path)
                except (OSError, socket.error):
                    pass
            if lock is not None:
                lock.close()


def main(argv):
    if '-h' in argv or '--help' in argv:
        print(__doc__)
        return 0
    if hasattr(os, 'geteuid') and os.geteuid() != 0:
        sys.stderr.write('orbit_live.py must run as root (it is started by orbit-live.service)\n')
        return 2
    os.umask(0o077)
    live = Live(log=Log(echo='--once' in argv))
    if '--once' in argv:
        live.once()
        return 0
    return live.run()


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
