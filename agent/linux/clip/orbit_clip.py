#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
orbit_clip.py - the Orbit copy recorder of one Linux desktop session (X11 only).

Started in every desktop session by /etc/xdg/autostart/orbit-clip.desktop (installed by install-orbit-linux.sh), as the
signed-in user. The Linux twin of the Windows tray's copy report (docs/clipboard-report.md). Standard library only
(ctypes with the system's libX11 and libXfixes, libXRes when it is there), Python 3.6+.

- X11: the XFixes extension tells it when a program takes the CLIPBOARD selection (a copy); nothing is polled. It then
  asks the owner which formats it offers (TARGETS) and records metadata only, the same fields as on Windows:
    text      the number of characters and the SHA-256 of the text (UTF-8); the first 100 characters only where
              Orbit's restriction setting clipboard_log is "preview"
    files     how many, the names and sizes of the first 50 (copied in a file manager: text/uri-list)
    image     a picture (its size is not read: that would mean pulling the whole picture over X)
    other     the format's name
    excluded  a password manager's copy (it offers "x-kde-passwordManagerHint", e.g. KeePassXC): nothing is read
  plus the program (its process name, through the XRes extension, else the window in front) and the title of the
  window in front (at most 120 characters). The same thing copied again within 2 seconds counts once; more than 300
  copies an hour: one "throttled" record, then nothing more that hour.
- Wayland: no program may watch another program's clipboard there, so nothing can be recorded. It sends one record
  "unsupported" (reason "wayland") for the session, which the report shows as "Not supported", and ends.
- What may be recorded: /run/orbit/clipboard-log (off | metadata | preview), which Orbit Live (root) keeps from the
  server; read every minute. "off": it stops watching. Without the file: metadata.
Records go to Orbit Live over the local socket /run/orbit/clip.sock, one JSON line each; Orbit Live takes the user
name from the kernel (never from the line) and sends the records to Orbit. While the socket is not there, at most 1000
records wait in memory.
"""

import codecs
import ctypes
import ctypes.util
import hashlib
import json
import os
import re
import select
import socket
import sys
import time

try:
    from urllib.parse import unquote, urlsplit
except ImportError:  # pragma: no cover (Python 2 is not supported)
    unquote = urlsplit = None

SOCKET_PATH = '/run/orbit/clip.sock'
LEVEL_FILE = '/run/orbit/clipboard-log'
LEVELS = ('off', 'metadata', 'preview')
DEFAULT_LEVEL = 'metadata'
LEVEL_EVERY_S = 60
PREVIEW_MAX = 100
TITLE_MAX = 120
MAX_FILES = 50
MAX_LIST_BYTES = 1024 * 1024  # a file list (text/uri-list) read at most
MAX_TEXT_BYTES = 64 * 1024 * 1024  # longer text: the length and hash are not known (the transfer is not finished)
SAME_COPY_S = 2
HOUR_CAP = 300
QUEUE_MAX = 1000
RETRY_S = 30
CONVERT_TIMEOUT_S = 1.5
TEXT_TARGETS = ('UTF8_STRING', 'text/plain;charset=utf-8', 'text/plain;charset=UTF-8', 'STRING', 'TEXT',
                'text/plain')
NOT_FORMATS = ('TARGETS', 'TIMESTAMP', 'MULTIPLE', 'SAVE_TARGETS', 'DELETE', 'INSERT_SELECTION', 'INSERT_PROPERTY',
               'COMPOUND_TEXT', 'text/x-moz-url-priv', 'chromium/x-source-url')
_CONTROL = re.compile(r'[\x00-\x1f\x7f]+')


# ---------------------------------------------------------------- what kind of session, what kind of copy (pure)
def session_kind(env):
    """'x11', 'wayland' or None (no desktop: nothing to record)."""
    t = (env.get('XDG_SESSION_TYPE') or '').strip().lower()
    if t == 'wayland' or (not t and env.get('WAYLAND_DISPLAY')):
        return 'wayland'
    if env.get('DISPLAY') and t in ('', 'x11'):
        return 'x11'
    return None


def session_number(env):
    """The logind session of this process (XDG_SESSION_ID) as orbit.users numbers it, when it is a small number."""
    s = (env.get('XDG_SESSION_ID') or '').strip()
    return int(s) if s.isdigit() and int(s) <= 65535 else None


def read_level(path=LEVEL_FILE):
    try:
        with open(path, 'r') as f:
            v = f.read(32).strip()
    except (OSError, IOError):
        return DEFAULT_LEVEL
    return v if v in LEVELS else DEFAULT_LEVEL


FILE_MANAGER_HINTS = ('application/x-kde-cutselection', 'application/x-kde4-urilist', 'x-special/nautilus-clipboard')


def classify(targets):
    """The formats a copy offers -> (kind, the format to read, or the name for "other"). Password managers first
    (nothing read), then files (a file manager's list), text, a picture, anything else. A browser's link offers
    text/uri-list next to the text: that is text."""
    names = [t for t in targets if t]
    lower = [t.lower() for t in names]
    if any('passwordmanagerhint' in t for t in lower):
        return 'excluded', None
    text = next((t for t in TEXT_TARGETS if t in names), None)
    if 'x-special/gnome-copied-files' in names:
        return 'files', 'x-special/gnome-copied-files'
    if 'text/uri-list' in names and (text is None or any(h in lower for h in FILE_MANAGER_HINTS)):
        return 'files', 'text/uri-list'
    if text:
        return 'text', text
    if any(t.startswith('image/') for t in lower):
        return 'image', None
    other = next((t for t in names if t not in NOT_FORMATS and not t.isupper()), None) or (names[0] if names else None)
    return 'other', other


def parse_uri_list(data):
    """text/uri-list or x-special/gnome-copied-files ("copy\\nfile:///...") -> local file paths (others left out)."""
    try:
        text = data.decode('utf-8', 'replace')
    except AttributeError:
        text = str(data or '')
    out = []
    for line in text.replace('\r', '\n').split('\n'):
        line = line.strip()
        if not line or line.startswith('#') or line in ('copy', 'cut'):
            continue
        u = urlsplit(line)
        if u.scheme == 'file' and u.path and u.netloc in ('', 'localhost'):
            out.append(unquote(u.path))
    return out


def files_fields(paths, stat_fn=os.stat):
    """{files: [{n, s}] (the first 50), count, bytes (of the files whose size is known)}."""
    files, total = [], 0
    for p in paths:
        size = None
        try:
            st = stat_fn(p)
            if (st.st_mode & 0o170000) == 0o100000:  # a plain file (a folder has no size here)
                size = int(st.st_size)
                total += size
        except (OSError, ValueError):
            pass
        if len(files) < MAX_FILES:
            files.append({'n': os.path.basename(p.rstrip('/')) or p, 's': size})
    return {'files': files, 'count': len(paths), 'bytes': total}


def one_line(text, limit=PREVIEW_MAX):
    return _CONTROL.sub(' ', text[:limit * 2]).strip()[:limit]


class TextMeter(object):
    """Counts (in UTF-16 units, like Windows' string length) and hashes copied text chunk by chunk, keeping only the
    start for a preview: a long text never sits in memory."""

    def __init__(self, encoding='utf-8'):
        self.encoding = 'latin-1' if encoding in ('STRING',) else 'utf-8'
        self.decoder = codecs.getincrementaldecoder(self.encoding)('replace')
        self.sha = hashlib.sha256()
        self.length = 0
        self.head = ''
        self.too_long = False

    def feed(self, chunk, final=False):
        text = self.decoder.decode(chunk or b'', final)
        self.sha.update(text.encode('utf-8') if self.encoding != 'utf-8' else (chunk or b''))
        self.length += len(text) + sum(1 for c in text if ord(c) > 0xFFFF)
        if len(self.head) < PREVIEW_MAX * 2:
            self.head += text[:PREVIEW_MAX * 2]

    def fields(self, level):
        if self.too_long:
            return {'len': None, 'sha256': None}
        out = {'len': self.length, 'sha256': self.sha.hexdigest()}
        if level == 'preview' and self.head:
            out['preview'] = one_line(self.head)
        return out


def copy_key(rec):
    """What makes two copies "the same thing" (the 2-second rule)."""
    return json.dumps([rec.get(k) for k in ('kind', 'app', 'len', 'sha256', 'count', 'bytes', 'fmt')] +
                      [[f.get('n') for f in rec.get('files') or []]])


class Recorder(object):
    """Hands records to Orbit Live: the 2-second rule, the hourly cap, a small queue while the socket is not there."""

    def __init__(self, path=SOCKET_PATH, connect=None, clock=None, session_id=None):
        self.path = path
        self.connect = connect or self._connect
        self.clock = clock or time.time
        self.session_id = session_id
        self.sock = None
        self.queue = []
        self.last = (None, 0.0)
        self.hour = None
        self.count = 0
        self.next_try = 0.0

    def _connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(2)
        s.connect(self.path)
        return s

    def add(self, rec):
        """Queues one record (the 2-second rule and the hourly cap applied) and sends what waits. True when queued."""
        now = self.clock()
        if rec.get('kind') not in ('unsupported', 'throttled'):
            key = copy_key(rec)
            if key == self.last[0] and now - self.last[1] < SAME_COPY_S:
                self.last = (key, now)
                return False
            self.last = (key, now)
            hour = int(now // 3600)
            if hour != self.hour:
                self.hour, self.count = hour, 0
            self.count += 1
            if self.count > HOUR_CAP + 1:
                return False
            if self.count == HOUR_CAP + 1:
                rec = {'kind': 'throttled', 'at': rec.get('at')}
        rec = dict(rec)
        if self.session_id is not None:
            rec['session_id'] = self.session_id
        self.queue.append(rec)
        self.queue = self.queue[-QUEUE_MAX:]
        self.flush(force=True)
        return True

    def flush(self, force=False):
        """Sends what waits; on an error the records stay and go again after RETRY_S."""
        now = self.clock()
        if not self.queue or (not force and now < self.next_try):
            return
        try:
            if self.sock is None:
                self.sock = self.connect()
            while self.queue:
                line = (json.dumps(self.queue[0], separators=(',', ':'), ensure_ascii=False) + '\n').encode('utf-8')
                self.sock.sendall(line)
                self.queue.pop(0)
        except (OSError, socket.error):
            try:
                if self.sock is not None:
                    self.sock.close()
            except (OSError, socket.error):
                pass
            self.sock = None
            self.next_try = now + RETRY_S


def now_iso(ts=None):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() if ts is None else ts))


def process_name(pid, proc='/proc'):
    try:
        with open('%s/%d/comm' % (proc, pid), 'r') as f:
            return f.read(64).strip() or None
    except (OSError, IOError, TypeError):
        return None


# ---------------------------------------------------------------- X11 (ctypes)
c_ulong, c_long, c_int, c_uint, c_void_p = ctypes.c_ulong, ctypes.c_long, ctypes.c_int, ctypes.c_uint, ctypes.c_void_p


class XSelectionEvent(ctypes.Structure):
    _fields_ = [('type', c_int), ('serial', c_ulong), ('send_event', c_int), ('display', c_void_p),
                ('requestor', c_ulong), ('selection', c_ulong), ('target', c_ulong), ('property', c_ulong),
                ('time', c_ulong)]


class XPropertyEvent(ctypes.Structure):
    _fields_ = [('type', c_int), ('serial', c_ulong), ('send_event', c_int), ('display', c_void_p),
                ('window', c_ulong), ('atom', c_ulong), ('time', c_ulong), ('state', c_int)]


class XFixesSelectionNotifyEvent(ctypes.Structure):
    _fields_ = [('type', c_int), ('serial', c_ulong), ('send_event', c_int), ('display', c_void_p),
                ('window', c_ulong), ('subtype', c_int), ('owner', c_ulong), ('selection', c_ulong),
                ('timestamp', c_ulong), ('selection_timestamp', c_ulong)]


class XEvent(ctypes.Union):
    _fields_ = [('type', c_int), ('xselection', XSelectionEvent), ('xproperty', XPropertyEvent),
                ('xfixes', XFixesSelectionNotifyEvent), ('pad', c_long * 24)]


class XResClientIdSpec(ctypes.Structure):
    _fields_ = [('client', c_ulong), ('mask', c_uint)]


class XResClientIdValue(ctypes.Structure):
    _fields_ = [('spec', XResClientIdSpec), ('length', c_long), ('value', c_void_p)]


ERROR_HANDLER = ctypes.CFUNCTYPE(c_int, c_void_p, c_void_p)


class X11(object):
    """The few Xlib / XFixes / XRes calls the recorder needs. Raises OSError when X11 can't be used."""

    SELECTION_NOTIFY = 31
    PROPERTY_NOTIFY = 28
    PROPERTY_CHANGE_MASK = 1 << 22
    OWNER_NOTIFY_MASK = 1  # XFixesSetSelectionOwnerNotifyMask
    PROPERTY_NEW_VALUE = 0
    PID_MASK = 2  # XRES_CLIENT_ID_PID_MASK

    def __init__(self):
        names = [ctypes.util.find_library(n) for n in ('X11', 'Xfixes', 'XRes')]
        if not names[0] or not names[1]:
            raise OSError('libX11 or libXfixes is not installed')
        self.x, self.xf = ctypes.CDLL(names[0]), ctypes.CDLL(names[1])
        self.xres = ctypes.CDLL(names[2]) if names[2] else None
        self._types()
        self._on_error = ERROR_HANDLER(lambda _d, _e: 0)  # a window that went away is not a reason to stop
        self.x.XSetErrorHandler(self._on_error)
        self.dpy = self.x.XOpenDisplay(None)
        if not self.dpy:
            raise OSError('cannot open the X display')
        base, err = c_int(), c_int()
        if not self.xf.XFixesQueryExtension(self.dpy, ctypes.byref(base), ctypes.byref(err)):
            raise OSError('the X server has no XFixes extension')
        self.fixes_event = base.value  # + XFixesSelectionNotify (0)
        self.root = self.x.XDefaultRootWindow(self.dpy)
        self.win = self.x.XCreateSimpleWindow(self.dpy, self.root, 0, 0, 1, 1, 0, 0, 0)
        self.x.XSelectInput(self.dpy, self.win, self.PROPERTY_CHANGE_MASK)
        self.CLIPBOARD = self.atom('CLIPBOARD')
        self.TARGETS = self.atom('TARGETS')
        self.INCR = self.atom('INCR')
        self.PROP = self.atom('ORBIT_CLIP')
        self.fd = self.x.XConnectionNumber(self.dpy)

    def _types(self):
        x, xf = self.x, self.xf
        x.XOpenDisplay.restype, x.XOpenDisplay.argtypes = c_void_p, [ctypes.c_char_p]
        x.XSetErrorHandler.argtypes = [ERROR_HANDLER]
        x.XDefaultRootWindow.restype, x.XDefaultRootWindow.argtypes = c_ulong, [c_void_p]
        x.XCreateSimpleWindow.restype = c_ulong
        x.XCreateSimpleWindow.argtypes = [c_void_p, c_ulong, c_int, c_int, c_uint, c_uint, c_uint, c_ulong, c_ulong]
        x.XSelectInput.argtypes = [c_void_p, c_ulong, c_long]
        x.XInternAtom.restype, x.XInternAtom.argtypes = c_ulong, [c_void_p, ctypes.c_char_p, c_int]
        x.XGetAtomName.restype, x.XGetAtomName.argtypes = c_void_p, [c_void_p, c_ulong]
        x.XConvertSelection.argtypes = [c_void_p, c_ulong, c_ulong, c_ulong, c_ulong, c_ulong]
        x.XGetWindowProperty.restype = c_int
        x.XGetWindowProperty.argtypes = [c_void_p, c_ulong, c_ulong, c_long, c_long, c_int, c_ulong,
                                         ctypes.POINTER(c_ulong), ctypes.POINTER(c_int), ctypes.POINTER(c_ulong),
                                         ctypes.POINTER(c_ulong), ctypes.POINTER(c_void_p)]
        x.XFree.argtypes = [c_void_p]
        x.XFlush.argtypes = [c_void_p]
        x.XPending.restype, x.XPending.argtypes = c_int, [c_void_p]
        x.XNextEvent.argtypes = [c_void_p, ctypes.POINTER(XEvent)]
        x.XCheckTypedWindowEvent.restype = c_int
        x.XCheckTypedWindowEvent.argtypes = [c_void_p, c_ulong, c_int, ctypes.POINTER(XEvent)]
        x.XConnectionNumber.restype, x.XConnectionNumber.argtypes = c_int, [c_void_p]
        xf.XFixesQueryExtension.restype = c_int
        xf.XFixesQueryExtension.argtypes = [c_void_p, ctypes.POINTER(c_int), ctypes.POINTER(c_int)]
        xf.XFixesSelectSelectionInput.argtypes = [c_void_p, c_ulong, c_ulong, c_ulong]
        if self.xres is not None:
            r = self.xres
            r.XResQueryClientIds.restype = c_int
            r.XResQueryClientIds.argtypes = [c_void_p, c_long, ctypes.POINTER(XResClientIdSpec),
                                             ctypes.POINTER(c_long), ctypes.POINTER(ctypes.POINTER(XResClientIdValue))]
            r.XResGetClientPid.restype, r.XResGetClientPid.argtypes = c_int, [ctypes.POINTER(XResClientIdValue)]
            r.XResClientIdsDestroy.argtypes = [c_long, ctypes.POINTER(XResClientIdValue)]

    def atom(self, name):
        return self.x.XInternAtom(self.dpy, name.encode('utf-8'), 0)

    def atom_name(self, a):
        p = self.x.XGetAtomName(self.dpy, a)
        if not p:
            return None
        try:
            return ctypes.string_at(p).decode('utf-8', 'replace')
        finally:
            self.x.XFree(p)

    def watch(self, on):
        self.xf.XFixesSelectSelectionInput(self.dpy, self.root, self.CLIPBOARD, self.OWNER_NOTIFY_MASK if on else 0)
        self.x.XFlush(self.dpy)

    def copies(self, timeout):
        """Waits up to `timeout` s -> the owners of the copies that happened (newest last)."""
        if not self.x.XPending(self.dpy):
            select.select([self.fd], [], [], timeout)
        owners, ev = [], XEvent()
        while self.x.XPending(self.dpy):
            self.x.XNextEvent(self.dpy, ctypes.byref(ev))
            if ev.type == self.fixes_event and ev.xfixes.selection == self.CLIPBOARD and ev.xfixes.owner:
                owners.append(int(ev.xfixes.owner))
        return owners

    def prop(self, win, prop, delete, max_bytes=MAX_LIST_BYTES):
        """(type atom, format, data bytes) of a window property, or (0, 0, b'')."""
        typ, fmt, n, after, data = c_ulong(), c_int(), c_ulong(), c_ulong(), c_void_p()
        st = self.x.XGetWindowProperty(self.dpy, win, prop, 0, max_bytes // 4 + 1, 1 if delete else 0, 0,
                                       ctypes.byref(typ), ctypes.byref(fmt), ctypes.byref(n), ctypes.byref(after),
                                       ctypes.byref(data))
        if st != 0 or not data.value:
            return 0, 0, b''
        try:
            size = {8: 1, 16: ctypes.sizeof(ctypes.c_short), 32: ctypes.sizeof(c_long)}.get(fmt.value, 1) * n.value
            return typ.value, fmt.value, ctypes.string_at(data.value, size)
        finally:
            self.x.XFree(data)

    def _wait(self, event_type, timeout, match):
        ev, until = XEvent(), time.time() + timeout
        while True:
            if self.x.XCheckTypedWindowEvent(self.dpy, self.win, event_type, ctypes.byref(ev)):
                if match(ev):
                    return ev
                continue
            left = until - time.time()
            if left <= 0:
                return None
            select.select([self.fd], [], [], min(left, 0.05))

    def convert(self, target, consume, max_bytes):
        """Asks the copy's owner for one format; its data goes to consume(chunk) (several chunks for a large one, the
        INCR protocol). False when the owner gave nothing or took too long."""
        ev = XEvent()
        while self.x.XCheckTypedWindowEvent(self.dpy, self.win, self.PROPERTY_NOTIFY, ctypes.byref(ev)):
            pass  # notices of an earlier transfer must not be taken for this one's chunks
        self.x.XConvertSelection(self.dpy, self.CLIPBOARD, self.atom(target), self.PROP, self.win, 0)
        self.x.XFlush(self.dpy)
        ev = self._wait(self.SELECTION_NOTIFY, CONVERT_TIMEOUT_S, lambda e: True)
        if ev is None or not ev.xselection.property:
            return False
        typ, fmt, data = self.prop(self.win, self.PROP, True, max_bytes)
        self.x.XFlush(self.dpy)
        if typ != self.INCR:
            consume(data)
            return True
        total = 0
        while True:  # INCR: the owner writes chunks, each read and deleted, until an empty one
            ev = self._wait(self.PROPERTY_NOTIFY, 5, lambda e: e.xproperty.atom == self.PROP and
                            e.xproperty.state == self.PROPERTY_NEW_VALUE)
            if ev is None:
                return False
            typ, fmt, data = self.prop(self.win, self.PROP, True, 4 * 1024 * 1024)
            self.x.XFlush(self.dpy)
            if not data:
                return True
            total += len(data)
            if total > max_bytes:
                return False
            consume(data)

    def targets(self):
        chunks = []
        if not self.convert('TARGETS', chunks.append, 64 * 1024):
            return []
        data = b''.join(chunks)
        width = ctypes.sizeof(c_long)
        atoms = [int.from_bytes(data[i:i + width], sys.byteorder) for i in range(0, len(data) - width + 1, width)]
        return [n for n in (self.atom_name(a) for a in atoms[:200] if a) if n]

    def owner_pid(self, owner):
        """The process that owns a window (XRes; local programs only)."""
        if self.xres is None or not owner:
            return None
        spec = XResClientIdSpec(owner, self.PID_MASK)
        n, ids = c_long(0), ctypes.POINTER(XResClientIdValue)()
        try:
            self.xres.XResQueryClientIds(self.dpy, 1, ctypes.byref(spec), ctypes.byref(n), ctypes.byref(ids))
            for i in range(max(0, n.value)):
                pid = self.xres.XResGetClientPid(ctypes.byref(ids[i]))
                if pid > 0:
                    return pid
            return None
        finally:
            if n.value > 0 and ids:
                self.xres.XResClientIdsDestroy(n, ids)

    def _window_prop_32(self, win, name):
        typ, fmt, data = self.prop(win, self.atom(name), False, 64)
        if fmt != 32 or len(data) < ctypes.sizeof(c_long):
            return None
        return int.from_bytes(data[:ctypes.sizeof(c_long)], sys.byteorder)

    def front(self):
        """(the window in front, its pid, its title)."""
        win = self._window_prop_32(self.root, '_NET_ACTIVE_WINDOW')
        if not win:
            return None, None, None
        pid = self._window_prop_32(win, '_NET_WM_PID')
        title = None
        for name in ('_NET_WM_NAME', 'WM_NAME'):
            _t, fmt, data = self.prop(win, self.atom(name), False, 4096)
            if fmt == 8 and data:
                title = data.decode('utf-8' if name == '_NET_WM_NAME' else 'latin-1', 'replace')
                break
        return win, pid, title


def build_record(x, owner, level, proc='/proc'):
    """One copy -> its record (metadata only), or None when the owner answered nothing."""
    targets = x.targets()
    if not targets:
        return None
    kind, target = classify(targets)
    _win, front_pid, title = x.front()
    pid = x.owner_pid(owner) or front_pid
    rec = {'at': now_iso(), 'kind': kind, 'app': process_name(pid, proc) if pid else None,
           'title': one_line(title, TITLE_MAX) if title else None}
    if kind == 'text':
        meter = TextMeter(target)
        if not x.convert(target, meter.feed, MAX_TEXT_BYTES):
            meter.too_long = True
        else:
            meter.feed(b'', final=True)
        rec.update(meter.fields(level))
    elif kind == 'files':
        chunks = []
        paths = parse_uri_list(b''.join(chunks)) if x.convert(target, chunks.append, MAX_LIST_BYTES) else []
        if paths:
            rec.update(files_fields(paths))
        else:  # links, not files on this computer
            rec.update({'kind': 'other', 'fmt': target})
    elif kind == 'other':
        rec['fmt'] = target
    return rec


def main(argv):
    env = os.environ
    rec = Recorder(session_id=session_number(env))
    kind = session_kind(env)
    if kind == 'wayland':
        rec.add({'kind': 'unsupported', 'fmt': 'wayland', 'at': now_iso()})
        return 0
    if kind != 'x11':
        return 0
    try:
        x = X11()
    except OSError as exc:
        sys.stderr.write('orbit_clip: copies are not recorded in this session: %s\n' % exc)
        rec.add({'kind': 'unsupported', 'fmt': 'no_x11', 'at': now_iso()})
        return 0
    level = read_level()
    x.watch(level != 'off')
    next_level = time.time() + LEVEL_EVERY_S
    while True:
        owners = x.copies(min(RETRY_S, LEVEL_EVERY_S))
        if time.time() >= next_level:
            new = read_level()
            if (new == 'off') != (level == 'off'):
                x.watch(new != 'off')
            level, next_level = new, time.time() + LEVEL_EVERY_S
        rec.flush()
        if owners and level != 'off':
            try:
                r = build_record(x, owners[-1], level)  # several in a moment: one copy
            except Exception as exc:  # a strange owner never stops the recorder
                sys.stderr.write('orbit_clip: a copy was not recorded: %s\n' % exc)
                r = None
            if r is not None:
                rec.add(r)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
