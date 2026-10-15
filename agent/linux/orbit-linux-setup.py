#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Orbit Linux Setup - installs Orbit, the office IT tool, on a Linux PC or server.

    sudo python3 orbit-linux-setup.py

The Linux counterpart of Orbit Setup.exe, for Ubuntu 20.04+, Debian 11+ and RHEL / Rocky / AlmaLinux 8+. One file,
Python 3.6 or newer, standard library only (RHEL 8's /usr/libexec/platform-python works too).

This file holds no secrets: only the Orbit root CA certificate, which is public. Everything else comes from the Orbit
server on the office network, so it works only there:
  1. Finds the Orbit server (the name "orbit", 192.168.5.67, 192.168.72.67, or --server) over HTTPS. Only a server
     whose certificate is for the name "orbit" and comes from the Orbit root CA is trusted. No proxy, no redirects.
  2. Asks for the install code from IT, when the Orbit server asks for one (its install code switch), and shows
     what it is for.
  3. Asks for the branch, the room, a name for this computer and (optionally) its user and department.
  4. Shows what Orbit may do on this computer and asks the user's name to agree.
  5. Downloads the Orbit Linux agent from the Orbit server, checks its SHA-256, unpacks it into a folder only root
     can open and runs its install-orbit-linux.sh. That folder is always deleted afterwards (it holds the Zabbix key).
  6. Sends this computer's details to Orbit with its Orbit identity (/var/lib/orbit/update-id). The computer then
     waits on Pending in Orbit until IT approves it.

Options:
  --server ADDRESS     the Orbit server: an IP or a name, optionally with :8443 (or :9443 for the test server).
                       Only this address is tried.
  --code CODE          the install code (otherwise Setup asks for it, when the Orbit server needs one)
  --branch BRANCH      the branch: its number (id), code or name
  --room ROOM          the room in that branch: its number (id), code or name
  --alias NAME         this computer's name in Orbit (default: its host name)
  --user NAME          the person who uses this computer (optional)
  --department NAME    optional
  --asset-tag TAG      optional
  --notes TEXT         optional
  --agree-name NAME    the name of the person who agrees to the permissions
  --quiet              ask nothing (needs --branch, --room and --agree-name, plus --code when the Orbit server
                       asks for a code)
  --dry-run            check everything and show what would happen; downloads, installs and sends nothing
                       (runs without root too)
  --ca FILE            trust this Orbit root CA certificate (PEM) instead of the one inside this file
  --version, -h / --help

Exit codes: 0 done, 1 failed, 2 bad arguments, 3 Orbit not found, 4 code refused, 5 not root, 6 install failed,
7 installed but the details were not sent, 8 another Orbit Linux Setup is running.
Log: /var/log/orbit-setup.log (root only; the install code is written as "K7P-***", the Orbit identity never).
"""

import sys

if sys.version_info < (3, 6):
    sys.stderr.write('Orbit Linux Setup needs Python 3.6 or newer (check with: python3 --version).\n')
    sys.exit(1)

import argparse  # noqa: E402
import calendar  # noqa: E402
import errno  # noqa: E402
import hashlib  # noqa: E402
import http.client  # noqa: E402
import ipaddress  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import signal  # noqa: E402
import socket  # noqa: E402
import ssl  # noqa: E402
import subprocess  # noqa: E402
import tarfile  # noqa: E402
import tempfile  # noqa: E402
import textwrap  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import zlib  # noqa: E402
from urllib.parse import quote  # noqa: E402

SETUP_VERSION = '0.1.0'
USER_AGENT = 'OrbitLinuxSetup/' + SETUP_VERSION

# The Orbit root CA: the public certificate (PEM) of the CA behind the Orbit server's HTTPS certificate, the same one
# Orbit Setup.exe has built in. The publish step (infra/tools/Publish-OrbitSetupSite.ps1) and the Orbit server
# (GET /api/setup/orbit-linux-setup.py) write it in place of the placeholder below. A copy taken straight from the
# repo has none: give the CA with --ca FILE. Never a private key.
ORBIT_ROOT_CA = """{{ORBIT_ROOT_CA}}"""

TLS_NAME = 'orbit'  # the name Caddy's certificate is made for; sent as the TLS name even when connecting to an IP
MAIN_PORT = 8443
ALT_PORT = 9443  # the test server's port set
DEFAULT_CANDIDATES = ('192.168.5.67', '192.168.72.67')

DATA_DIR = '/var/lib/orbit'
STATE_FILE = DATA_DIR + '/installed.json'  # written by install-orbit-linux.sh: device_key, hostname, ...
UPDATE_ID_FILE = DATA_DIR + '/update-id'  # this computer's Orbit identity (64 hex digits, root only)
# Touched once the details were sent: Orbit Live (orbit-live.service) then sends this computer's hardware details at
# once, so it is on Pending with them in seconds (agent/linux/updater/orbit_live.py).
ENROLLED_FILE = DATA_DIR + '/enrolled-at'
LOG_FILE = '/var/log/orbit-setup.log'
LOCK_FILE = '/run/orbit-linux-setup.lock'
WORK_BASE = None  # where the root-only work folder is made (None: the system's temp folder)

INSTALL_OK_LINE = '=== Orbit install finished OK ==='
INSTALL_TIMEOUT_S = 30 * 60
MAX_PACKAGE_BYTES = 200 * 1024 * 1024  # the Orbit server's own limit for installer files
MAX_UNPACKED_BYTES = 400 * 1024 * 1024
MAX_MEMBERS = 5000
MAX_JSON_BYTES = 1024 * 1024

CODE_ALPHABET = '0123456789ABCDEFGHJKMNPQRSTVWXYZ'  # Crockford base 32, like the Orbit server
CODE_LENGTH = 8

DEFAULT_LIMITS = {'alias': 64, 'assigned_user': 120, 'department': 80, 'asset_tag': 64, 'notes': 2000,
                  'consent_name': 120}
FIELD_LABELS = {'alias': 'Name', 'assigned_user': 'User', 'department': 'Department', 'asset_tag': 'Asset tag',
                'notes': 'Notes', 'consent_name': 'Your name'}

EXIT_OK, EXIT_FAILED, EXIT_BAD_ARGS, EXIT_NOT_FOUND, EXIT_CODE_REFUSED, EXIT_NOT_ROOT = 0, 1, 2, 3, 4, 5
EXIT_INSTALL_FAILED, EXIT_ENROLL_FAILED, EXIT_BUSY = 6, 7, 8

VERSION_RE = re.compile(r'^\d{1,4}\.\d{1,4}\.\d{1,6}$')
HEX64_RE = re.compile(r'^[0-9a-f]{64}$')
_CONTROL = re.compile(r'[\x00-\x1f\x7f]')
_CONTROL_MULTILINE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')


class SetupError(Exception):
    """A stop with a plain-English message for the person at the computer; `detail` goes to the log."""

    def __init__(self, message, exit_code=EXIT_FAILED, detail=None, code=None):
        Exception.__init__(self, message)
        self.message = message
        self.exit_code = exit_code
        self.detail = detail
        self.code = code  # the Orbit server's error code, when it sent one


# ---------------------------------------------------------------------------------------------- output and log

class Console(object):
    """Questions and answers. quiet: never asks (every answer comes from the options)."""

    def __init__(self, quiet=False, read=None, out=None, err=None):
        self.quiet = quiet
        self._read = read or input
        self.out = out
        self.err = err

    def _write(self, stream, text):
        try:
            stream.write(text + '\n')
        except UnicodeEncodeError:
            stream.write(text.encode('ascii', 'replace').decode('ascii') + '\n')
        stream.flush()

    def say(self, text=''):
        self._write(self.out or sys.stdout, text)

    def error(self, text):
        self._write(self.err or self.out or sys.stderr, text)

    def ask(self, prompt):
        if self.quiet:
            raise SetupError('Setup needs an answer it was not given (%s). Add that option, or run without --quiet.'
                             % prompt.strip().rstrip(':'), EXIT_BAD_ARGS)
        try:
            return self._read(prompt).strip()
        except EOFError:
            raise SetupError('No answer: the input is closed. Run Orbit Linux Setup in a terminal, or use --quiet '
                             'with the options it needs (see --help).', EXIT_BAD_ARGS)


class Log(object):
    """/var/log/orbit-setup.log, root only. Never the Orbit identity; the install code only as "K7P-***"."""

    def __init__(self, path=None):
        self.path = path
        self.lines = []

    def write(self, level, msg):
        line = '%s [%s] %s' % (time.strftime('%Y-%m-%d %H:%M:%S'), level, msg)
        self.lines.append(line)
        if not self.path:
            return
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
            with os.fdopen(fd, 'a', encoding='utf-8', errors='replace') as f:
                f.write(line + '\n')
        except (OSError, ValueError):
            self.path = None  # the log must never stop Setup

    def info(self, msg):
        self.write('INFO', msg)

    def warn(self, msg):
        self.write('WARN', msg)

    def error(self, msg):
        self.write('ERROR', msg)


# ---------------------------------------------------------------------------------------------- install codes

def normalize_code(raw):
    """'k7p-4qx-m2' -> 'K7P4QXM2': case, spaces and dashes don't matter, O reads as 0, I and L as 1 (the Orbit
    server's rule). None when it can't be a code."""
    if not raw:
        return None
    value = re.sub(r'[\s\-_.]+', '', raw).upper().replace('O', '0').replace('I', '1').replace('L', '1')
    if len(value) != CODE_LENGTH or any(c not in CODE_ALPHABET for c in value):
        return None
    return value


def format_code(normalized):
    return '%s-%s-%s' % (normalized[:3], normalized[3:6], normalized[6:])


def mask_code(normalized):
    return (normalized or '')[:3] + '-***'


# ---------------------------------------------------------------------------------------------- the Orbit server

class Server(object):
    def __init__(self, ip, port=MAIN_PORT, label=None):
        self.ip = ip
        self.port = port
        self.label = label or ip

    @property
    def display(self):
        return '%s:%d' % (self.ip, self.port)

    @property
    def alt(self):
        return self.port == ALT_PORT

    def __repr__(self):
        return 'Server(%s)' % self.display


def parse_server(text):
    """'192.168.5.67', 'orbit:9443', 'https://10.1.2.3:8443/get' -> (host, port). SetupError when not usable."""
    t = (text or '').strip()
    if not t:
        raise SetupError('Give the Orbit address, for example 192.168.5.67.', EXIT_BAD_ARGS)
    low = t.lower()
    for prefix in ('https://', 'http://'):
        if low.startswith(prefix):
            t = t[len(prefix):]
            break
    t = t.split('/', 1)[0]
    port = MAIN_PORT
    if ':' in t:
        t, p = t.rsplit(':', 1)
        if not p.isdigit():
            raise SetupError("The port after ':' must be a number.", EXIT_BAD_ARGS)
        port = int(p)
        if port not in (MAIN_PORT, ALT_PORT):
            raise SetupError('Orbit answers on port 8443 (or 9443 for the test server), not %d.' % port, EXIT_BAD_ARGS)
    if not t or len(t) > 253 or not re.match(r'^[A-Za-z0-9.-]+$', t):
        raise SetupError('That is not an address. Give it like 192.168.5.67.', EXIT_BAD_ARGS)
    return t, port


def resolve_ipv4(host):
    """IPv4 addresses for an IP or a name (hosts file or DNS), at most 4; [] when unknown."""
    try:
        return [str(ipaddress.IPv4Address(host))]
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return []
    out = []
    for info in infos:
        ip = info[4][0]
        if ip not in out:
            out.append(ip)
    return out[:4]


def _add_net(nets, ip, prefix):
    if not ip or ip.startswith('127.') or ip.startswith('169.254.'):
        return
    try:
        nets.append(ipaddress.IPv4Network('%s/%s' % (ip, prefix), strict=False))
    except ValueError:
        pass


def local_ipv4_networks():
    """This computer's IPv4 networks (cards that are up; no loopback or link-local), from "ip -j -4 addr", or the
    plain "ip -o -4 addr" of an older iproute2. [] when neither works."""
    ip_cmd = next((p for p in ('/usr/sbin/ip', '/sbin/ip', '/usr/bin/ip', '/bin/ip') if os.path.exists(p)), None)
    if ip_cmd is None:
        return []
    nets = []
    try:
        out = subprocess.check_output([ip_cmd, '-j', '-4', 'addr'], stderr=subprocess.DEVNULL, timeout=5)
        data = json.loads(out.decode('utf-8', 'replace'))
        for link in data if isinstance(data, list) else []:
            if not isinstance(link, dict) or 'UP' not in (link.get('flags') or []):
                continue
            for a in link.get('addr_info') or []:
                if isinstance(a, dict):
                    _add_net(nets, a.get('local'), a.get('prefixlen'))
        return nets
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    try:
        out = subprocess.check_output([ip_cmd, '-o', '-4', 'addr', 'show', 'up'], stderr=subprocess.DEVNULL, timeout=5)
        for m in re.finditer(r'\binet (\d+\.\d+\.\d+\.\d+)/(\d+)', out.decode('utf-8', 'replace')):
            _add_net(nets, m.group(1), m.group(2))
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return nets


def order_defaults(candidates, local_nets):
    """The default addresses, the ones on this computer's own networks first (a computer on 192.168.72.x has no
    route to 192.168.5.67). Same rule as Orbit Setup.exe and install-orbit-linux.sh."""
    near = []
    for c in candidates:
        a = ipaddress.IPv4Address(c)
        if any(a in n for n in local_nets):
            near.append(c)
    return near + [c for c in candidates if c not in near]


def candidates(server_arg=None, local_nets=None, resolve=None):
    """Where to look for Orbit, in order. --server: only that address. Otherwise the name "orbit" (when this
    computer knows it, e.g. from an earlier install), then 192.168.5.67 and 192.168.72.67, own networks first."""
    resolve = resolve or resolve_ipv4
    out = []

    def add(ip, port, label):
        if not any(s.ip == ip and s.port == port for s in out):
            out.append(Server(ip, port, label))

    if server_arg:
        host, port = parse_server(server_arg)
        ips = resolve(host)
        if not ips:
            raise SetupError("The address '%s' is not known on this network. Check it, or give the IP address."
                             % host, EXIT_BAD_ARGS)
        for ip in ips:
            add(ip, port, server_arg.strip())
        return out
    for ip in resolve(TLS_NAME):
        if not ip.startswith('127.'):  # a computer that is itself called "orbit" maps the name to 127.0.1.1
            add(ip, MAIN_PORT, TLS_NAME)
    nets = local_nets if local_nets is not None else local_ipv4_networks()
    for ip in order_defaults(DEFAULT_CANDIDATES, nets):
        add(ip, MAIN_PORT, ip)
    return out


# ---------------------------------------------------------------------------------------------- pinned HTTPS

def ca_text(path=None):
    """The Orbit root CA (PEM) from --ca FILE, else the one inside this file. Exactly one certificate, no key."""
    if path:
        try:
            with open(path, 'r', encoding='ascii', errors='replace') as f:
                text = f.read(64 * 1024)
        except OSError as e:
            raise SetupError('The Orbit root CA file %s cannot be read (%s).' % (path, e.strerror or e), EXIT_BAD_ARGS)
    else:
        text = ORBIT_ROOT_CA
    text = text.strip()
    if '-----BEGIN CERTIFICATE-----' not in text:
        if path:
            raise SetupError('%s is not a PEM certificate (-----BEGIN CERTIFICATE-----).' % path, EXIT_BAD_ARGS)
        raise SetupError('This copy of Orbit Linux Setup has no Orbit root CA inside. Download it again from the '
                         'Orbit download page, or give the CA with --ca FILE.', EXIT_BAD_ARGS)
    if 'PRIVATE KEY' in text:
        raise SetupError('The Orbit root CA must be the certificate only; this one also holds a private key. Never '
                         'copy a private key to a computer.', EXIT_BAD_ARGS)
    if text.count('-----BEGIN CERTIFICATE-----') != 1:
        raise SetupError('Give exactly one Orbit root CA certificate.', EXIT_BAD_ARGS)
    return text + '\n'


def make_context(ca_pem):
    """TLS 1.2+, the server certificate must be for the name "orbit" and chain to this CA. No other CA is trusted
    (not even the system's), and certificate errors are never skipped."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.check_hostname = True
    if hasattr(ssl, 'TLSVersion'):
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    else:  # Python 3.6
        ctx.options |= getattr(ssl, 'OP_NO_TLSv1', 0) | getattr(ssl, 'OP_NO_TLSv1_1', 0)
    ctx.load_verify_locations(cadata=ca_pem)
    return ctx


def load_context(path=None):
    pem = ca_text(path)
    try:
        return make_context(pem)
    except (ssl.SSLError, ValueError) as e:
        raise SetupError('The Orbit root CA is not a valid certificate (%s).' % e, EXIT_BAD_ARGS)


class Result(object):
    """One HTTP answer, or `error` (network / TLS problem, no answer). tls_rejected: a server answered, but its
    certificate is not the Orbit one."""

    def __init__(self, status=0, headers=None, body=b'', error=None, tls_rejected=False, length=0):
        self.status = status
        self.headers = headers or {}
        self.body = body
        self.error = error
        self.tls_rejected = tls_rejected
        self.length = length

    @property
    def ok(self):
        return self.error is None and 200 <= self.status < 300

    @property
    def text(self):
        return (self.body or b'').decode('utf-8', 'replace')

    def json(self):
        try:
            return json.loads(self.text)
        except ValueError:
            return None

    def api_code(self):
        j = self.json()
        code = j.get('code') if isinstance(j, dict) else None
        return code if isinstance(code, str) else None

    def api_detail(self):
        j = self.json()
        if not isinstance(j, dict):
            return None
        d = j.get('detail')
        if isinstance(d, str):
            return d
        if isinstance(d, list):  # FastAPI validation errors: [{"msg": ...}]
            for item in d:
                if isinstance(item, dict) and isinstance(item.get('msg'), str):
                    return item['msg']
        return None


class _BadAnswer(Exception):
    pass


class _PinnedConnection(http.client.HTTPConnection):
    """HTTPS to an IP address with the TLS name "orbit", checked against the Orbit root CA only."""

    def __init__(self, server, context, timeout):
        http.client.HTTPConnection.__init__(self, server.ip, server.port, timeout=timeout)
        self._orbit_context = context

    def connect(self):
        sock = socket.create_connection((self.host, self.port), self.timeout)
        try:
            self.sock = self._orbit_context.wrap_socket(sock, server_hostname=TLS_NAME)
        except BaseException:
            sock.close()
            raise


def _tls_refused(e):
    if isinstance(e, ssl.CertificateError):  # Python 3.6: the name check; 3.7+: every certificate check
        return True
    if isinstance(e, ssl.SSLError):
        s = str(e)
        return 'CERTIFICATE_VERIFY_FAILED' in s or 'certificate verify failed' in s
    return False


def describe(e, server):
    if _tls_refused(e):
        return 'secure connection to %s refused: its certificate is not the Orbit one (%s)' % (server.display, e)
    if isinstance(e, socket.timeout):
        return 'no answer from %s (timed out)' % server.display
    if isinstance(e, ConnectionRefusedError):
        return 'no Orbit server at %s (connection refused)' % server.display
    if isinstance(e, ssl.SSLError):
        return 'secure connection to %s failed (%s)' % (server.display, e)
    if isinstance(e, OSError) and e.errno in (errno.EHOSTUNREACH, errno.ENETUNREACH):
        return "%s can't be reached from this computer (no route)" % server.display
    if isinstance(e, http.client.HTTPException):
        return 'the answer from %s broke off or was not HTTP (%s)' % (server.display, e.__class__.__name__)
    if isinstance(e, _BadAnswer):
        return '%s: %s' % (server.display, e)
    return 'network error with %s: %s' % (server.display, e)


def _read(resp, sink, max_bytes, progress):
    status = resp.status
    headers = dict((k.lower(), v) for k, v in resp.getheaders())
    to_sink = sink is not None and 200 <= status < 300
    limit = max_bytes if to_sink else min(max_bytes, 4 * 1024 * 1024)  # error answers are small JSON
    total = None
    if headers.get('content-length') is not None:
        try:
            total = int(headers['content-length'])
        except ValueError:
            raise _BadAnswer('bad Content-Length in the answer')
        if total > limit:
            raise _BadAnswer('the answer is larger than expected (%d bytes)' % total)
    parts = []
    done = 0
    while True:
        chunk = resp.read(65536)
        if not chunk:
            break
        done += len(chunk)
        if done > limit:
            raise _BadAnswer('the answer is larger than expected')
        if to_sink:
            sink.write(chunk)
            if progress is not None:
                progress(done, total)
        else:
            parts.append(chunk)
    if total is not None and done != total:
        raise _BadAnswer('the connection ended before the whole answer arrived')
    return Result(status=status, headers=headers, body=b''.join(parts), length=done)


def request(server, ctx, method, path, body=None, auth=None, sink=None, max_bytes=MAX_JSON_BYTES, timeout=30.0,
            progress=None):
    """One HTTPS request to the Orbit server (Connection: close). A 2xx body goes to `sink` when given."""
    conn = _PinnedConnection(server, ctx, timeout)
    headers = {'Host': '%s:%d' % (TLS_NAME, server.port), 'User-Agent': USER_AGENT,
               'Accept': 'application/json, application/octet-stream', 'Connection': 'close'}
    data = None
    if body is not None:
        data = json.dumps(body).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    elif method == 'POST':
        data = b''
    if auth:
        headers['Authorization'] = auth
    try:
        conn.request(method, path, body=data, headers=headers)
        return _read(conn.getresponse(), sink, max_bytes, progress)
    except (OSError, ValueError, http.client.HTTPException, _BadAnswer) as e:
        return Result(error=describe(e, server), tls_rejected=_tls_refused(e))
    finally:
        conn.close()


CODE_FALLBACKS = {
    'code_unknown': 'This install code is not right. Check it, or ask IT for a new code.',
    'code_expired': 'This install code has expired. Ask IT for a new code.',
    'code_used_up': 'This install code has been used on as many computers as it allows. Ask IT for a new code.',
    'code_revoked': 'IT cancelled this install code. Ask IT for a new code.',
}


def retry_after(r):
    try:
        return max(0, int((r.headers or {}).get('retry-after', '')))
    except ValueError:
        return 0


def human_wait(seconds):
    if seconds < 90:
        return '%d seconds' % max(1, seconds)
    if seconds < 3600:
        return '%d minutes' % ((seconds + 59) // 60)
    hours = (seconds + 3599) // 3600
    return 'an hour' if hours == 1 else '%d hours' % hours


def api_error(r, what):
    """Plain English for an answer of /api/setup/*. The server's own words are written for the person at the
    computer; ours are the fallback."""
    if r.error is not None:
        return SetupError('The connection to the Orbit server was lost (%s). Check the network, then try again.'
                          % r.error, EXIT_NOT_FOUND, 'could not %s: %s' % (what, r.error))
    code, detail = r.api_code(), r.api_detail()
    tech = 'could not %s: HTTP %d %s %s' % (what, r.status, code or '', detail or '')
    if code in CODE_FALLBACKS:
        return SetupError(detail or CODE_FALLBACKS[code], EXIT_CODE_REFUSED, tech, code)
    if code == 'code_required':  # IT turned the install code switch on while Setup was running
        return SetupError((detail or 'This Orbit server asks for an install code.') + ' Run Orbit Linux Setup again '
                          'and type the code IT gave you.', EXIT_CODE_REFUSED, tech, code)
    if code == 'no_installer':
        return SetupError(detail or 'The Orbit server has no Linux installer yet. Ask IT to upload it.', EXIT_FAILED,
                          tech, code)
    if code == 'agent_identity_mismatch':
        return SetupError(detail or "This computer's Orbit identity does not match the one Orbit has for it. A super "
                          'admin can reset it on the dashboard (Admin > Agent updates); then run Setup again.',
                          EXIT_ENROLL_FAILED, tech, code)
    if code == 'agent_auth_required':
        return SetupError("This computer's Orbit identity could not be sent correctly. Run Orbit Linux Setup again; if "
                          'it happens again, tell IT.', EXIT_ENROLL_FAILED, tech, code)
    if code == 'consent_required':
        return SetupError((detail or 'The permissions were not accepted.') + ' Run Orbit Linux Setup again.',
                          EXIT_FAILED, tech, code)
    if code == 'invalid_room':
        return SetupError(detail or 'Choose a branch and a room from the list.', EXIT_BAD_ARGS, tech, code)
    if r.status == 426:
        return SetupError(detail or 'This setup script is too old for this Orbit server. Download the newest one, '
                          'then run it again.', EXIT_FAILED, tech, code)
    if r.status == 429:
        wait = retry_after(r)
        msg = detail or 'Too many tries in a short time.'
        if wait:
            msg += ' Try again in about %s.' % human_wait(wait)
        return SetupError(msg, EXIT_FAILED, tech, code or 'too_many_requests')
    if r.status in (401, 403):
        return SetupError('This code was not accepted%s. Ask IT for a new one.' % (' (%s)' % detail if detail else ''),
                          EXIT_CODE_REFUSED, tech, code)
    if r.status == 404 and what == 'check the install code':
        return SetupError(CODE_FALLBACKS['code_unknown'], EXIT_CODE_REFUSED, tech, code)
    if r.status == 422:
        return SetupError('The Orbit server did not accept the details%s.' % (': ' + detail if detail else ''),
                          EXIT_BAD_ARGS, tech, code)
    if r.status >= 500:
        return SetupError('The Orbit server has a problem right now (error %d). Try again in a few minutes, or tell IT.'
                          % r.status, EXIT_FAILED, tech, code)
    if 300 <= r.status < 400:
        return SetupError('The Orbit server answered with a redirect (%d), which Setup never follows. Tell IT.'
                          % r.status, EXIT_FAILED, tech, code)
    return SetupError('The Orbit server answered with an error (%d%s).' % (r.status, ': ' + detail if detail else ''),
                      EXIT_FAILED, tech, code)


def find_orbit(cands, ctx, timeout=5.0):
    """Asks every candidate at once (GET /api/health); the first in the list that answers like Orbit wins.
    Returns (server or None, Orbit's version, one line per try, the first address whose certificate was wrong)."""
    results = [None] * len(cands)

    def probe(i, s):
        results[i] = request(s, ctx, 'GET', '/api/health', max_bytes=64 * 1024, timeout=timeout)

    threads = [threading.Thread(target=probe, args=(i, s)) for i, s in enumerate(cands)]
    for t in threads:
        t.daemon = True
        t.start()
    for t in threads:
        t.join(timeout * 3)
    found, version, tries, tls_bad = None, None, [], None
    for i, s in enumerate(cands):
        r = results[i] or Result(error='no answer from %s (timed out)' % s.display)
        if r.error is not None:
            line = '%s: %s' % (s.display, r.error)
            if r.tls_rejected and tls_bad is None:
                tls_bad = s.display
        elif r.status != 200:
            line = '%s: answered HTTP %d (not Orbit)' % (s.display, r.status)
        else:
            j = r.json()
            if not isinstance(j, dict) or 'status' not in j:
                line = '%s: answered, but not like Orbit' % s.display
            else:
                line = '%s: Orbit %s (%s)' % (s.display, j.get('version') or '?', j.get('status'))
                if found is None:
                    found, version = s, j.get('version')
        tries.append(line)
    return found, version, tries, tls_bad


def parse_info(r):
    info = r.json()
    if (not isinstance(info, dict) or not isinstance(info.get('branches'), list)
            or not isinstance(info.get('consent'), dict) or not isinstance(info.get('code'), (dict, type(None)))):
        raise SetupError("The Orbit server sent an answer this setup script doesn't understand. Tell IT (a newer "
                         'setup script may be needed).', EXIT_FAILED, 'setup info: unexpected shape')
    return info


def get_info(server, ctx, code):
    """GET /api/setup/info[?code=]: the code's label (null without a code), whether a code is needed, the branches
    and rooms offered, the consent text, limits and the packages."""
    path = '/api/setup/info' + ('?code=' + quote(code, safe='') if code else '')
    r = request(server, ctx, 'GET', path, timeout=30)
    if not r.ok:
        raise api_error(r, 'check the install code')
    return parse_info(r)


def code_required(info):
    """The Orbit server's install code switch (SetupInfo.code_required). Missing (an older server): a code is needed."""
    return info.get('code_required') is not False


def linux_package(info):
    """The Linux agent package the server offers (package_linux), checked. SetupError when there is none."""
    if 'package_linux' not in info:
        raise SetupError('This Orbit server does not offer the Linux agent yet (it is older than Orbit Linux Setup). '
                         'Ask IT to update Orbit.', EXIT_FAILED, 'setup info: no package_linux key')
    pkg = info.get('package_linux')
    if pkg is None:
        raise SetupError('The Orbit server has no Linux installer yet. Ask IT to upload it '
                         '(New-OrbitLinuxInstaller.ps1 -Upload).', EXIT_FAILED, 'setup info: package_linux is null')
    version = pkg.get('version') if isinstance(pkg, dict) else None
    ok = (isinstance(version, str) and VERSION_RE.match(version)
          and isinstance(pkg.get('sha256'), str) and HEX64_RE.match(pkg['sha256'].lower())
          and isinstance(pkg.get('size_bytes'), int) and 0 < pkg['size_bytes'] <= MAX_PACKAGE_BYTES
          and pkg.get('filename') == 'Orbit-Agent-Linux-%s.tar.gz' % version)
    if not ok:
        raise SetupError("The Orbit server describes its Linux package in a way this setup script doesn't "
                         'understand. Tell IT.', EXIT_FAILED, 'setup info: bad package_linux %r' % (pkg,))
    return {'version': version, 'sha256': pkg['sha256'].lower(), 'size_bytes': pkg['size_bytes'],
            'filename': pkg['filename']}


# ---------------------------------------------------------------------------------------------- questions

def place_label(item):
    name, code = str(item.get('name') or ''), str(item.get('code') or '')
    if not code or code.lower() == name.lower():
        return name
    return '%s (%s)' % (name, code)


def match_place(items, wanted):
    """A branch or room by its id, code or name (case doesn't matter)."""
    w = (wanted or '').strip()
    if not w:
        return None
    if w.isdigit():
        for it in items:
            if str(it.get('id')) == w:
                return it
    lw = w.lower()
    for key in ('code', 'name'):
        for it in items:
            if str(it.get(key) or '').strip().lower() == lw:
                return it
    return None


def choose_place(con, kind, items, given, default_id):
    """A numbered menu (or --branch / --room). One choice only: taken without asking."""
    if given:
        it = match_place(items, given)
        if it is None:
            raise SetupError("The %s '%s' is not offered here. Choose one of: %s."
                             % (kind, given, ', '.join(place_label(i) for i in items)), EXIT_BAD_ARGS)
        return it
    if len(items) == 1:
        return items[0]
    default = next((i for i in items if i.get('id') == default_id), None)
    con.say('')
    con.say('Choose the %s of this computer:' % kind)
    for n, it in enumerate(items, 1):
        con.say('  %2d) %s%s' % (n, place_label(it), '   (suggested)' if it is default else ''))
    while True:
        hint = ' [Enter = %d]' % (items.index(default) + 1) if default is not None else ''
        ans = con.ask('%s number%s: ' % (kind.capitalize(), hint))
        if not ans and default is not None:
            return default
        if ans.isdigit() and 1 <= int(ans) <= len(items):
            return items[int(ans) - 1]
        it = None if ans.isdigit() else match_place(items, ans)
        if it is not None:
            return it
        con.say('Type a number from 1 to %d.' % len(items))


def clean_text(value, field, limit, multiline=False):
    """Trimmed text, None when empty. Control characters (other than line breaks and tabs in notes) are refused."""
    t = (value or '').strip()
    if not t:
        return None
    if (_CONTROL_MULTILINE if multiline else _CONTROL).search(t):
        raise SetupError('%s: remove the special characters.' % FIELD_LABELS.get(field, field), EXIT_BAD_ARGS)
    if len(t) > limit:
        raise SetupError('%s: at most %d characters.' % (FIELD_LABELS.get(field, field), limit), EXIT_BAD_ARGS)
    return t


def ask_text(con, field, prompt, given, limit, default=None, required=False, multiline=False):
    """An option's value, else (quiet) the default, else a question. Required fields never stay empty."""
    if given is not None or con.quiet:
        value = clean_text(given if given is not None else default, field, limit, multiline)
        if value is None and required:
            raise SetupError('%s must not be empty.' % FIELD_LABELS.get(field, field), EXIT_BAD_ARGS)
        return value
    while True:
        shown = ' [%s]' % default if default else ''
        ans = con.ask('%s%s: ' % (prompt, shown)) or (default or '')
        try:
            value = clean_text(ans, field, limit, multiline)
        except SetupError as e:
            con.say(e.message)
            continue
        if value is None and required:
            con.say('%s is needed.' % FIELD_LABELS.get(field, field))
            continue
        return value


def show_consent(con, consent):
    title = str(consent.get('title') or 'Before Orbit is installed on this computer')
    wrap = textwrap.TextWrapper(width=96, initial_indent='  - ', subsequent_indent='    ')
    con.say('')
    con.say(title)
    con.say('=' * len(title))
    sections = consent.get('sections') if isinstance(consent.get('sections'), list) else []
    if sections:
        for s in sections:
            if not isinstance(s, dict):
                continue
            con.say('')
            con.say('%s:' % s.get('title', ''))
            for item in s.get('items') or []:
                con.say(wrap.fill(str(item)))
    else:
        for item in consent.get('text') or []:
            con.say(wrap.fill(str(item)))
    con.say('')
    con.say(str(consent.get('agree') or 'I have read this, and I agree.'))


def ask_consent_name(con, given, limit):
    if given is not None or con.quiet:
        name = clean_text(given, 'consent_name', limit)
        if name is None:
            raise SetupError('--agree-name must not be empty: the name of the person who agrees.', EXIT_BAD_ARGS)
        return name
    while True:
        ans = con.ask('Type your name to agree (or press Enter to stop): ')
        if not ans:
            raise SetupError('Setup stopped: the permissions were not accepted. Nothing was installed.', EXIT_FAILED)
        try:
            return clean_text(ans, 'consent_name', limit)
        except SetupError as e:
            con.say(e.message)


def ask_code(con, given, server, ctx, log):
    """-> (normalized install code or None, setup info). With --code: that code. Without: Setup first asks the
    Orbit server without a code; it asks the person for one only when the server needs it (code_required true or
    missing, a 403 code_required, or the 422 of an older server where the code is a required field). A mistyped
    code may be typed again (3 tries in all) when Setup asks for it."""
    if given is None:
        log.info('Asking %s whether an install code is needed' % server.display)
        r = request(server, ctx, 'GET', '/api/setup/info', timeout=30)
        if r.ok:
            info = parse_info(r)
            if not code_required(info):
                log.info('No install code needed (the Orbit server has the code switch off)')
                return None, info
        elif not (r.api_code() == 'code_required' or (r.error is None and r.status == 422)):
            raise api_error(r, 'check the install code')
        if con.quiet:
            raise SetupError('This Orbit server asks for an install code: add --code with the code IT gave you.',
                             EXIT_BAD_ARGS, 'install code needed, none given', 'code_required')
    for _ in range(3):
        raw = given if given is not None else con.ask('Install code from IT (like K7P-4QX-M2): ')
        norm = normalize_code(raw)
        if norm is None:
            msg = 'An install code has 8 letters and digits, like K7P-4QX-M2.'
            if given is not None or con.quiet:
                raise SetupError(msg, EXIT_BAD_ARGS)
            con.say(msg)
            continue
        log.info('Checking install code %s with %s' % (mask_code(norm), server.display))
        try:
            return norm, get_info(server, ctx, norm)
        except SetupError as e:
            if e.code != 'code_unknown' or given is not None or con.quiet:
                raise
            con.say(e.message)
    raise SetupError('The install code was not accepted. Ask IT for a new code.', EXIT_CODE_REFUSED)


def local_time(iso):
    """'2026-10-06T09:53:00Z' -> '06 Oct 2026 15:23' in this computer's time zone."""
    m = re.match(r'^(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d)(?::(\d\d))?(?:\.\d+)?(Z|[+-]\d\d:?\d\d)?$', iso or '')
    if not m:
        return str(iso or '?')
    secs = calendar.timegm((int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)), int(m.group(5)),
                            int(m.group(6) or 0), 0, 0, 0))
    tz = m.group(7)
    if tz and tz != 'Z':
        sign = -1 if tz[0] == '-' else 1
        digits = tz[1:].replace(':', '')
        secs -= sign * (int(digits[:2]) * 3600 + int(digits[2:]) * 60)
    return time.strftime('%d %b %Y %H:%M', time.localtime(secs))


def short_hostname():
    return (socket.gethostname() or 'linux').split('.')[0]


def this_hostname():
    """This computer's name: the agent's (installed.json, as Zabbix knows it) on a re-run, else the short host
    name."""
    name = read_state().get('hostname')
    if not isinstance(name, str) or not name.strip() or _CONTROL.search(name.strip()):
        name = short_hostname()
    return name.strip()[:128] or 'linux'


def mb(n):
    return '%.1f MB' % (n / 1048576.0)


# ---------------------------------------------------------------------------------------------- install

def read_state(path=None):
    """installed.json of the Orbit Linux agent ({} when missing or unreadable)."""
    try:
        with open(path or STATE_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def read_identity(path=None):
    """This computer's Orbit identity (64 hex digits) or None. Never logged or printed."""
    try:
        with open(path or UPDATE_ID_FILE, 'r', encoding='ascii', errors='replace') as f:
            text = f.read(256).strip()
    except OSError:
        return None
    return text if HEX64_RE.match(text) else None


def make_work_dir():
    """A new folder only root can open (mode 0700, made by root): the package holds the Zabbix key."""
    path = tempfile.mkdtemp(prefix='orbit-linux-setup-', dir=WORK_BASE)
    os.chmod(path, 0o700)
    return path


def remove_work_dir(path, con, log):
    if not path:
        return
    shutil.rmtree(path, ignore_errors=True)
    if os.path.exists(path):
        msg = "Could not delete %s. Delete it now (it holds Orbit's Zabbix key): sudo rm -rf '%s'" % (path, path)
        log.error(msg)
        con.error('WARNING: ' + msg)
    else:
        log.info('Work folder deleted')


def download_package(server, ctx, code, pkg, path, device_key, con):
    """GET /api/setup/package?code=&os=linux into `path` (a new file); its size and SHA-256 must be what
    /api/setup/info named. Returns the SHA-256."""
    query = 'os=linux'
    if code:
        query = 'code=%s&%s' % (quote(code, safe=''), query)
    if device_key:
        query += '&device_key=' + quote(device_key, safe='')
    tty = hasattr(sys.stdout, 'isatty') and sys.stdout.isatty() and con.out is None
    shown = [-1]

    def progress(done, total):
        pct = int(done * 100 / (total or pkg['size_bytes'] or 1))
        if tty and pct != shown[0]:
            shown[0] = pct
            sys.stdout.write('\r  Downloading: %d %%' % min(pct, 100))
            sys.stdout.flush()

    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o600)
    with os.fdopen(fd, 'wb') as f:
        r = request(server, ctx, 'GET', '/api/setup/package?' + query, sink=f, max_bytes=pkg['size_bytes'],
                    timeout=60, progress=progress)
    if tty and shown[0] >= 0:
        sys.stdout.write('\n')
    if not r.ok:
        raise api_error(r, 'download the Orbit Linux agent')
    h = hashlib.sha256()
    size = 0
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
            size += len(chunk)
    sha = h.hexdigest()
    if size != pkg['size_bytes'] or sha != pkg['sha256']:
        raise SetupError('The download is damaged (its size or checksum does not match). Run Orbit Linux Setup '
                         'again; if it happens again, tell IT.', EXIT_INSTALL_FAILED,
                         'package %d bytes / expected %d, SHA-256 %s / expected %s'
                         % (size, pkg['size_bytes'], sha, pkg['sha256']))
    return sha


class _Unsafe(Exception):
    pass


def _member_parts(name, top):
    n = name
    while n.startswith('./'):
        n = n[2:]
    n = n.rstrip('/')
    if not n or n.startswith('/') or '\\' in n or '\x00' in n:
        return None
    parts = n.split('/')
    if any(p in ('', '.', '..') for p in parts) or parts[0] != top:
        return None
    return parts


def unpack(tar_path, dest, top):
    """Unpacks the Linux agent package into `dest` (made here, mode 0700). Every entry is checked first: only the
    folder <top>/ and what is in it, no absolute paths or "..", only plain files and folders (no links or devices),
    no duplicates, at most MAX_MEMBERS entries and MAX_UNPACKED_BYTES. Nothing is written when one entry is bad.
    Returns the number of files."""
    unsafe = 'The package from the Orbit server is not safe to unpack. Tell IT.'
    try:
        tar = tarfile.open(tar_path, 'r:gz')
    except (tarfile.TarError, OSError, EOFError, zlib.error) as e:
        raise SetupError('The package from the Orbit server is not a valid archive. Tell IT.', EXIT_INSTALL_FAILED,
                         str(e))
    with tar:
        plan, seen, total = [], set(), 0
        try:
            for m in tar:
                if len(plan) >= MAX_MEMBERS:
                    raise _Unsafe('more than %d entries' % MAX_MEMBERS)
                parts = _member_parts(m.name, top)
                if parts is None:
                    raise _Unsafe('an entry outside %s/: %r' % (top, m.name))
                if not (m.isdir() or m.isreg()):
                    raise _Unsafe('not a plain file or folder: %r' % m.name)
                key = '/'.join(parts)
                if key in seen:
                    raise _Unsafe('a duplicate entry: %r' % m.name)
                seen.add(key)
                total += max(0, m.size)
                if total > MAX_UNPACKED_BYTES:
                    raise _Unsafe('more than %d MB unpacked' % (MAX_UNPACKED_BYTES // 1048576))
                plan.append((m, parts))
        except _Unsafe as e:
            raise SetupError(unsafe, EXIT_INSTALL_FAILED, str(e))
        except (tarfile.TarError, OSError, EOFError, zlib.error) as e:
            raise SetupError('The package from the Orbit server is not a valid archive. Tell IT.',
                             EXIT_INSTALL_FAILED, str(e))
        if top + '/install-orbit-linux.sh' not in seen:
            raise SetupError('The package from the Orbit server is not an Orbit Linux installer. Tell IT.',
                             EXIT_INSTALL_FAILED, 'no %s/install-orbit-linux.sh in the package' % top)
        os.mkdir(dest, 0o700)
        files = 0
        for m, parts in plan:
            target = os.path.join(dest, *parts)
            if m.isdir():
                if not os.path.isdir(target):
                    os.makedirs(target, 0o700)
                continue
            parent = os.path.dirname(target)
            if not os.path.isdir(parent):
                os.makedirs(parent, 0o700)
            src = tar.extractfile(m)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
            with os.fdopen(os.open(target, flags, 0o600), 'wb') as out:
                shutil.copyfileobj(src, out, 1024 * 1024)
            os.chmod(target, 0o700 if m.mode & 0o111 else 0o600)
            files += 1
    return files


MESH_ID_RE = re.compile(r'^[A-Za-z0-9@$_/-]{16,140}$')


def mesh_id_of(info):
    """The MeshCentral device group id the server sent in /setup/info (mesh_id), or None when it sent none or
    something odd (it goes to a shell script as an argument: only a plain id is passed on)."""
    mid = info.get('mesh_id') if isinstance(info, dict) else None
    if isinstance(mid, str) and MESH_ID_RE.match(mid.strip()):
        return mid.strip()
    return None


def run_installer(script, server, con, log, mesh_id=None):
    """bash install-orbit-linux.sh --server <the Orbit IP> [--port-set alt] [--mesh-id <id>], its output shown as it
    comes. Returns (exit code, finished-OK line seen, the last error line, timed out)."""
    bash = '/bin/bash' if os.path.exists('/bin/bash') else 'bash'
    cmd = [bash, script, '--server', server.ip]
    if server.alt:
        cmd += ['--port-set', 'alt']
    if mesh_id:
        cmd += ['--mesh-id', mesh_id]
    log.info('Running install-orbit-linux.sh --server %s%s%s' % (server.ip, ' --port-set alt' if server.alt else '',
                                                                 ' --mesh-id ' + mesh_id if mesh_id else ''))
    p = subprocess.Popen(cmd, cwd=os.path.dirname(script), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT)
    timed_out = []

    def stop():
        timed_out.append(True)
        p.kill()

    timer = threading.Timer(INSTALL_TIMEOUT_S, stop)
    timer.daemon = True
    timer.start()
    ok, last_error = False, None
    try:
        for raw in iter(p.stdout.readline, b''):
            line = raw.decode('utf-8', 'replace').rstrip()
            con.say('  | ' + line)
            log.info('installer: ' + line)
            if INSTALL_OK_LINE in line:
                ok = True
            if '[ERROR]' in line:
                text = line.split('[ERROR]', 1)[1].strip()
                if not text.startswith('==='):
                    last_error = text
        rc = p.wait()
    finally:
        timer.cancel()
        if p.poll() is None:
            p.kill()
            p.wait()
        p.stdout.close()
    return rc, ok, last_error, bool(timed_out)


def install(server, ctx, code, pkg, device_key, con, log, mesh_id=None):
    """Download, check, unpack into a root-only folder, run the installer; the folder is always deleted."""
    work = make_work_dir()
    log.info('Work folder %s (root only)' % work)
    try:
        tar_path = os.path.join(work, 'package.tar.gz')
        con.say('Downloading %s (%s) from %s...' % (pkg['filename'], mb(pkg['size_bytes']), server.display))
        sha = download_package(server, ctx, code, pkg, tar_path, device_key, con)
        con.say('  Download checked (SHA-256 %s...).' % sha[:16])
        log.info('Package %s, SHA-256 %s' % (pkg['filename'], sha))
        top = 'Orbit-Agent-Linux-%s' % pkg['version']
        pkg_dir = os.path.join(work, 'pkg')
        files = unpack(tar_path, pkg_dir, top)
        os.unlink(tar_path)
        log.info('Unpacked %d files' % files)
        con.say('Installing Orbit (this takes a few minutes)...')
        rc, ok, last_error, timed_out = run_installer(os.path.join(pkg_dir, top, 'install-orbit-linux.sh'), server,
                                                      con, log, mesh_id)
        log.info('Installer exit code %s, finished OK line %s' % (rc, 'seen' if ok else 'not seen'))
        if timed_out:
            raise SetupError('The installation took too long and was stopped. Run Orbit Linux Setup again; if it '
                             'happens again, tell IT (log: /var/log/orbit-install.log).', EXIT_INSTALL_FAILED,
                             'install-orbit-linux.sh timed out')
        if rc != 0 or not ok:
            why = last_error or 'the installer stopped with code %s' % rc
            raise SetupError('Orbit could not be installed: %s. The full log is /var/log/orbit-install.log.' % why,
                             EXIT_INSTALL_FAILED, why)
    finally:
        # The package holds the Zabbix key: never leave it behind.
        remove_work_dir(work, con, log)


def send_enroll(server, ctx, code, details, consent, con, log):
    """POST /api/setup/enroll with "Authorization: Orbit-Agent <identity>". Returns (state, message)."""
    pending = ' It still appears in Orbit under Pending; IT can fill in the details there.'
    state = read_state()
    key = state.get('device_key') if isinstance(state.get('device_key'), str) else None
    if not key or len(key) > 128:
        raise SetupError("Orbit is installed, but this computer's Orbit ID could not be read." + pending,
                         EXIT_ENROLL_FAILED, '%s has no device_key' % STATE_FILE)
    identity = read_identity()
    if not identity:
        raise SetupError("Orbit is installed, but this computer's Orbit identity could not be read, so its details "
                         'were not sent.' + pending, EXIT_ENROLL_FAILED, 'no valid identity in %s' % UPDATE_ID_FILE)
    hostname = this_hostname()
    body = {
        'device_key': key,
        'hostname': hostname,
        'alias': details['alias'],
        'branch_id': details['branch_id'],
        'room_id': details['room_id'],
        'assigned_user': details.get('assigned_user'),
        'department': details.get('department'),
        'asset_tag': details.get('asset_tag'),
        'notes': details.get('notes'),
        'consent': {'accepted': True, 'name': consent['name'], 'version': consent['version']},
    }
    if code:  # no code: the Orbit server has the install code switch off
        body['code'] = code
    # The server's access history shows which agent and which Setup sent the request (an older server ignores both).
    body['setup_version'] = SETUP_VERSION
    agent_version = state.get('version')
    if isinstance(agent_version, str) and VERSION_RE.match(agent_version):
        body['agent_version'] = agent_version
    log.info("Sending this computer's details with its Orbit identity: alias '%s', branch %s, room %s, consent by "
             "'%s'" % (details['alias'], details['branch_id'], details['room_id'], consent['name']))
    r = request(server, ctx, 'POST', '/api/setup/enroll', body=body, auth='Orbit-Agent ' + identity, timeout=30)
    if not r.ok:
        e = api_error(r, 'send the details')
        raise SetupError("Orbit is installed, but this computer's details could not be sent: " + e.message + pending,
                         EXIT_ENROLL_FAILED, e.detail, e.code)
    j = r.json() if isinstance(r.json(), dict) else {}
    log.info('Details sent (state %s)' % j.get('state'))
    mark_enrolled(log)
    return j.get('state'), j.get('message')


def mark_enrolled(log, path=None):
    """Tells Orbit Live that Orbit has this computer's details now (it then sends the hardware details at once).
    Best effort: without it they come a few seconds or minutes later."""
    path = path or ENROLLED_FILE
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        with os.fdopen(fd, 'w') as f:
            f.write(time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()) + '\n')
    except OSError as exc:
        log.info('Could not tell Orbit Live (%s): %s' % (path, exc))


# ---------------------------------------------------------------------------------------------- the steps

def run(opts, con, log):
    ctx = load_context(opts.ca)

    # 1. The Orbit server
    con.say('Looking for the Orbit server on the office network...')
    cands = candidates(opts.server)
    log.info('Looking for Orbit at ' + ', '.join(s.display for s in cands))
    server, version, tries, tls_bad = find_orbit(cands, ctx)
    for t in tries:
        log.info('  ' + t)
    if server is None:
        for t in tries:
            con.say('  ' + t)
        if tls_bad:
            raise SetupError('A server answered at %s, but it is not the Orbit server this setup script belongs to '
                             '(its certificate is not from the Orbit root CA). Download the setup script again, or '
                             'tell IT.' % tls_bad, EXIT_NOT_FOUND, 'TLS refused at ' + tls_bad)
        raise SetupError('Orbit was not found. Connect this computer to the office network, then run Orbit Linux '
                         'Setup again.', EXIT_NOT_FOUND, 'no candidate answered')
    con.say('  Found Orbit %s at %s.' % (version or '', server.display))

    # 2. The install code (only when the Orbit server asks for one)
    con.say('')
    code, info = ask_code(con, opts.code, server, ctx, log)
    c = info.get('code')
    if code and isinstance(c, dict):
        left = c.get('uses_left')
        con.say('  Code accepted: "%s", valid until %s%s.' % (c.get('label', ''), local_time(c.get('expires_at')),
                                                             ', %s more computers' % left if left is not None else ''))
    elif code:
        con.say('  This code is not valid, but this Orbit server needs none right now: going on without it.')
        log.info('Install code ignored by the Orbit server (switch off)')
        code = None
    pkg = linux_package(info)
    mesh_id = mesh_id_of(info)
    if mesh_id is None:
        con.say('  Warning: this Orbit server has no MeshCentral device group, so remote control will not be set up '
                'on this PC. Tell IT (they can add it later with install-orbit-linux.sh --mesh-id).')
        log.warn('Server sent no usable mesh_id: the Mesh agent will be skipped')
    log.info('Code accepted; Orbit %s, Linux package %s' % ((info.get('orbit') or {}).get('version'), pkg['version']))
    limits = dict(DEFAULT_LIMITS)
    for k, v in (info.get('limits') or {}).items():
        if isinstance(v, int) and v > 0:
            limits[k] = v

    # 3. Branch, room and details
    branches = [b for b in info['branches'] if isinstance(b, dict) and b.get('rooms')]
    if not branches:
        raise SetupError('This install code allows no branch. Ask IT for another code.', EXIT_CODE_REFUSED)
    defaults = info.get('defaults') or {}
    branch = choose_place(con, 'branch', branches, opts.branch, defaults.get('branch_id'))
    room = choose_place(con, 'room', branch['rooms'], opts.room, defaults.get('room_id'))
    con.say('  Branch and room: %s -> %s' % (place_label(branch), place_label(room)))
    hostname = this_hostname()
    if not con.quiet:
        con.say('')
        con.say('Details of this computer (press Enter to keep what is in [brackets], or to leave a detail empty):')
    alias = ask_text(con, 'alias', 'Name in Orbit', opts.alias, limits['alias'], default=hostname[:limits['alias']],
                     required=True)
    user = ask_text(con, 'assigned_user', 'Who uses it (optional)', opts.assigned_user, limits['assigned_user'])
    dept = ask_text(con, 'department', 'Department (optional)', opts.department, limits['department'])
    asset = clean_text(opts.asset_tag, 'asset_tag', limits['asset_tag'])
    notes = clean_text(opts.notes, 'notes', limits['notes'], multiline=True)

    # 4. The permissions
    consent = info['consent']
    consent_version = consent.get('version')
    if not isinstance(consent_version, str) or not consent_version:
        raise SetupError("The Orbit server sent no permissions text. Tell IT.", EXIT_FAILED, 'consent without version')
    if not con.quiet:
        show_consent(con, consent)
    agreed_by = ask_consent_name(con, opts.agree_name, limits['consent_name'])
    log.info("Consent version %s accepted by '%s'" % (consent_version, agreed_by))

    con.say('')
    con.say('Ready to install Orbit on this computer:')
    con.say('  Orbit server:     %s (Orbit %s)' % (server.display, version or '?'))
    con.say('  Branch and room:  %s -> %s' % (place_label(branch), place_label(room)))
    con.say('  Name:             %s' % alias)
    con.say('  User:             %s' % (user or '-'))
    con.say('  Department:       %s' % (dept or '-'))
    con.say('  Agreed by:        %s' % agreed_by)
    con.say('  Package:          %s (%s)' % (pkg['filename'], mb(pkg['size_bytes'])))
    if not con.quiet and not opts.dry_run:
        ans = con.ask('Install Orbit now? [Y/n]: ').lower()
        if ans in ('n', 'no'):
            raise SetupError('Setup stopped. Nothing was installed.', EXIT_FAILED)

    details = {'alias': alias, 'branch_id': branch['id'], 'room_id': room['id'], 'assigned_user': user,
               'department': dept, 'asset_tag': asset, 'notes': notes}
    if opts.dry_run:
        con.say('')
        con.say('Dry run: nothing was downloaded, installed or sent. A real run would:')
        con.say('  - download %s from %s and check its SHA-256 (%s...)' % (pkg['filename'], server.display,
                                                                           pkg['sha256'][:16]))
        con.say('  - unpack it into a folder only root can open and run: bash install-orbit-linux.sh --server %s%s%s'
                % (server.ip, ' --port-set alt' if server.alt else '',
                   ' --mesh-id ' + mesh_id if mesh_id else ' (no --mesh-id: the server has no MeshCentral group)'))
        con.say('  - delete that folder, then send these details to Orbit with this computer\'s Orbit identity')
        return EXIT_OK

    # 5. Install
    con.say('')
    install(server, ctx, code, pkg, read_state().get('device_key'), con, log, mesh_id)
    con.say('Orbit is installed.')

    # 6. The details and the consent
    state, message = send_enroll(server, ctx, code, details, {'name': agreed_by, 'version': consent_version}, con,
                                 log)
    con.say('')
    if state in ('waiting', 'pending', None):
        con.say('Done. This PC now waits on Pending in Orbit; IT approves it there.')
    else:
        con.say(message or 'Done.')
    return EXIT_OK


# ---------------------------------------------------------------------------------------------- start

def parse_args(argv):
    p = argparse.ArgumentParser(
        prog='orbit-linux-setup.py',
        description='Installs Orbit, the office IT tool, on this Linux computer. Works only on the office network.',
        epilog='Run it as root: sudo python3 orbit-linux-setup.py')
    p.add_argument('--server', help='the Orbit server address (IP or name, optional :8443 or :9443)')
    p.add_argument('--code', help='the install code from IT')
    p.add_argument('--branch', help='the branch: id, code or name')
    p.add_argument('--room', help='the room: id, code or name')
    p.add_argument('--alias', help="this computer's name in Orbit (default: its host name)")
    p.add_argument('--user', dest='assigned_user', help='the person who uses this computer')
    p.add_argument('--department')
    p.add_argument('--asset-tag', dest='asset_tag')
    p.add_argument('--notes')
    p.add_argument('--agree-name', dest='agree_name', help='the name of the person who agrees to the permissions')
    p.add_argument('--quiet', action='store_true', help='ask nothing (needs --branch, --room, --agree-name, and '
                   '--code when the Orbit server asks for a code)')
    p.add_argument('--dry-run', dest='dry_run', action='store_true', help='check everything, change nothing')
    p.add_argument('--ca', help='the Orbit root CA certificate (PEM) to trust instead of the built-in one')
    p.add_argument('--version', action='version', version='Orbit Linux Setup ' + SETUP_VERSION)
    return p.parse_args(argv)


def quiet_missing(opts):
    """The options --quiet always needs that are missing (--code only when the Orbit server asks for a code: that
    is known after the first call)."""
    pairs = (('--branch', opts.branch), ('--room', opts.room), ('--agree-name', opts.agree_name))
    return [flag for flag, value in pairs if not (value or '').strip()]


def is_root():
    return hasattr(os, 'geteuid') and os.geteuid() == 0


def take_lock(path=None):
    """One Orbit Linux Setup at a time. Returns the open lock (or None where locking isn't possible)."""
    try:
        import fcntl
    except ImportError:
        return None
    try:
        fd = os.open(path or LOCK_FILE, os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise SetupError('Another Orbit Linux Setup is running on this computer. Wait until it has finished.',
                         EXIT_BUSY)
    return fd


def _stop_on_signal(signum, frame):
    raise SystemExit(EXIT_FAILED)  # runs every "finally": the work folder is deleted


def main(argv=None, con=None):
    opts = parse_args(sys.argv[1:] if argv is None else argv)
    con = con or Console(quiet=opts.quiet)
    con.say('Orbit Linux Setup %s' % SETUP_VERSION)
    if opts.quiet:
        missing = quiet_missing(opts)
        if missing:
            con.error('--quiet needs %s (see --help).' % ', '.join(missing))
            return EXIT_BAD_ARGS
    if not opts.dry_run and not is_root():
        con.error('Run Orbit Linux Setup as root:  sudo python3 %s' % os.path.basename(sys.argv[0] or
                                                                                      'orbit-linux-setup.py'))
        return EXIT_NOT_ROOT
    log = Log(None if opts.dry_run else LOG_FILE)
    log.info('=== Orbit Linux Setup %s started%s ===' % (SETUP_VERSION, ' (dry run)' if opts.dry_run else ''))
    old_handlers = {}
    if threading.current_thread() is threading.main_thread():
        for name in ('SIGTERM', 'SIGHUP'):
            if hasattr(signal, name):
                old_handlers[name] = signal.signal(getattr(signal, name), _stop_on_signal)
    lock = None
    try:
        if not opts.dry_run:
            lock = take_lock()
        code = run(opts, con, log)
        log.info('=== Orbit Linux Setup finished OK ===')
        return code
    except SetupError as e:
        con.error('')
        con.error(e.message)
        log.error(e.detail or e.message)
        log.info('=== Orbit Linux Setup stopped (exit code %d) ===' % e.exit_code)
        return e.exit_code
    except KeyboardInterrupt:
        con.error('')
        con.error('Setup stopped.')
        log.info('=== Orbit Linux Setup stopped by the user ===')
        return EXIT_FAILED
    finally:
        if lock is not None:
            os.close(lock)
        for name, handler in old_handlers.items():
            signal.signal(getattr(signal, name), handler if handler is not None else signal.SIG_DFL)


if __name__ == '__main__':
    sys.exit(main())
