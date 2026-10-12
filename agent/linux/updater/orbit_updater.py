#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
orbit_updater.py - the Orbit Linux agent's signed updater (standard library only, Python 3.6+).

Run as root by orbit-agent-update.service, which orbit-agent-update.timer starts 5 minutes after boot and then every
15 minutes (systemd adds a random wait of up to 5 minutes, so 150 machines don't ask at the same second). It is the
Linux twin of agent/updater/updater.ps1 and trusts the same things:

  1. Asks <dashboard>/api/agent/update-check?device_key=..&version=..&platform=linux (dashboard and device_key from
     /var/lib/orbit/installed.json) with its random update identity (/var/lib/orbit/update-id, root 0600).
     TLS: only the Orbit root CA pinned at install time (/opt/orbit/orbit-root-ca.crt) is trusted for this channel,
     the host name must match, no proxy, no redirects.
  2. Downloads manifest.json + manifest.sig and checks the RSA-3072 PKCS#1 v1.5 / SHA-256 signature with the pinned
     public key /opt/orbit/update-pubkey.txt (the same key and file format as Windows). Then the package size and
     SHA-256 and every file hash. Files that are not in the signed manifest, links, special files and unsafe paths are
     refused. A lower version than the installed one needs a signed rollback authorization that has not expired.
  3. Unpacks the package into /var/lib/orbit/update/<version>/ (root only), keeps a copy of the running agent
     (/opt/orbit) as /var/lib/orbit/update/previous/ and runs the package's own install-orbit-linux.sh --upgrade
     (keeps role, server, port set, Zabbix key and MeshCentral agent).
  4. First run of the new version: version.txt says it, the root collector runs, the zabbix user reads the same
     device key with the new collector, and zabbix-agent2 is running. When any of this fails, the previous agent is
     put back (its own install-orbit-linux.sh --upgrade) and the update counts as failed.
  5. Reports started / updated / failed / rejected to <dashboard>/api/agent/report.
  On failure the old version stays and the same version is tried again after 15 min, 30 min, ... up to 24 h.
  Log: /var/log/orbit/update.log (root only) and the journal (journalctl -u orbit-agent-update).

    orbit_updater.py                 check, and install when Orbit offers a version
    orbit_updater.py --verify-only   check, download and verify, never install (safe to run by hand)

The Linux agent has no per-user session helper (idle time comes from loginctl), so there is nothing to restart in
user sessions: the collectors run as new processes for every Zabbix item and pick up the new files at once.
"""

import base64
import hashlib
import hmac
import http.client
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tarfile
import time
import urllib.parse
from datetime import datetime, timedelta

try:
    import fcntl
except ImportError:  # not on Linux (the unit tests run anywhere)
    fcntl = None

PREFIX = '/opt/orbit'
DATA_DIR = '/var/lib/orbit'
LOG_FILE = '/var/log/orbit/update.log'
SIG_ALG = 'RSA-PKCS1-SHA256'
PRODUCT = 'orbit-agent-linux'
REQUIRED_FILES = ('install-orbit-linux.sh', 'updater/orbit_updater.py', 'VERSION')
MIN_KEY_BITS = 3072
MAX_MANIFEST = 1024 * 1024
MAX_SIG = 16 * 1024
MAX_PACKAGE = 100 * 1024 * 1024
MAX_UNPACKED = 300 * 1024 * 1024
INSTALL_TIMEOUT = 25 * 60
VERSION_RE = re.compile(r'^\d{1,4}\.\d{1,4}\.\d{1,6}$')
PATH_RE = re.compile(r'^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*$')
HEX64_RE = re.compile(r'^[0-9a-f]{64}$')
DASHBOARD_RE = re.compile(r'^https://[A-Za-z0-9.-]+(:\d{1,5})?$')
O_BINARY = getattr(os, 'O_BINARY', 0)  # Windows only (the tests); 0 on Linux
# DER prefix of DigestInfo(SHA-256) for EMSA-PKCS1-v1_5 (RFC 8017, section 9.2, note 1).
SHA256_DIGEST_INFO = bytes.fromhex('3031300d060960864801650304020105000420')


class UpdateError(Exception):
    """An update that must not go on. status: failed (try again later) or rejected (a check failed: tampering?)."""

    def __init__(self, message, status='failed'):
        Exception.__init__(self, message)
        self.status = status


# ---------------------------------------------------------------- versions, times
def parse_version(text):
    m = VERSION_RE.match(text or '')
    return tuple(int(x) for x in text.split('.')) if m else None


def compare_versions(a, b):
    pa, pb = parse_version(a) or (-1, -1, -1), parse_version(b) or (-1, -1, -1)
    return (pa > pb) - (pa < pb)


def utcnow():
    return datetime.utcnow().replace(microsecond=0)


def iso(dt):
    return dt.strftime('%Y-%m-%dT%H:%M:%SZ') if dt else None


def parse_utc(text):
    """'2026-10-12T09:00:00Z' (also with +00:00 or fractions) -> naive UTC datetime, else None."""
    if not isinstance(text, str):
        return None
    t = text.strip()
    m = re.match(r'^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)?$', t)
    if not m:
        return None
    try:
        dt = datetime.strptime(m.group(1), '%Y-%m-%dT%H:%M:%S')
    except ValueError:
        return None
    tz = m.group(3)
    if tz and tz != 'Z':
        sign = 1 if tz[0] == '+' else -1
        dt -= sign * timedelta(hours=int(tz[1:3]), minutes=int(tz[4:6]))
    return dt


def sha256_hex(data):
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------- RSA PKCS#1 v1.5 / SHA-256 (verification only)
class PublicKey(object):
    def __init__(self, key_id, n, e):
        self.key_id, self.n, self.e = key_id, n, e


def load_public_key(text):
    """update-pubkey.txt: {"alg":"RSA-PKCS1-SHA256","key_id":"..","n":"<base64>","e":"<base64>"} (as on Windows)."""
    try:
        d = json.loads(text.lstrip('\ufeff'))
        n_bytes = base64.b64decode(d['n'], validate=True)
        e_bytes = base64.b64decode(d['e'], validate=True)
    except (ValueError, KeyError, TypeError) as exc:
        raise UpdateError('the update public key is not valid (%s)' % exc) from exc
    if not isinstance(d, dict) or d.get('alg') != SIG_ALG:
        raise UpdateError('the update public key is not %s' % SIG_ALG)
    n_bytes = n_bytes.lstrip(b'\x00')
    n, e = int.from_bytes(n_bytes, 'big'), int.from_bytes(e_bytes, 'big')
    if n.bit_length() < MIN_KEY_BITS or e < 3 or e % 2 == 0:
        raise UpdateError('the update public key must be RSA with at least %d bits' % MIN_KEY_BITS)
    key_id = sha256_hex(n_bytes)[:16]
    if d.get('key_id') and d['key_id'] != key_id:
        raise UpdateError("the update public key's key_id does not match the key")
    return PublicKey(key_id, n, e)


def verify_rsa_sha256(data, signature, key):
    """RSASSA-PKCS1-v1_5 with SHA-256: the whole encoded block is rebuilt and compared (no parsing of the
    decrypted block, so no signature forgery through loose parsing)."""
    k = (key.n.bit_length() + 7) // 8
    if len(signature) != k:
        return False
    s = int.from_bytes(signature, 'big')
    if s >= key.n:
        return False
    em = pow(s, key.e, key.n).to_bytes(k, 'big')
    t = SHA256_DIGEST_INFO + hashlib.sha256(data).digest()
    if k < len(t) + 11:
        return False
    expected = b'\x00\x01' + b'\xff' * (k - len(t) - 3) + b'\x00' + t
    return hmac.compare_digest(em, expected)


def check_signature(data, sig_bytes, key):
    """True when sig_bytes (manifest.sig / rollback.sig: {"alg","key_id","sig"}) is a valid signature of data."""
    try:
        s = json.loads(sig_bytes.decode('utf-8-sig'))
        raw = base64.b64decode(s.get('sig', ''), validate=True)
    except (ValueError, UnicodeDecodeError, AttributeError, TypeError):
        return False
    if not isinstance(s, dict) or s.get('alg') != SIG_ALG or s.get('key_id') != key.key_id:
        return False
    return verify_rsa_sha256(data, raw, key)


# ---------------------------------------------------------------- manifest, rollback, package
def check_manifest(m, version, current):
    """A signature-checked manifest object -> {path.lower(): (path, sha256)}. Raises UpdateError (rejected)."""
    if not isinstance(m, dict) or m.get('format') != 1 or m.get('product') != PRODUCT:
        raise UpdateError('the manifest is not an %s format 1 manifest' % PRODUCT, 'rejected')
    if m.get('version') != version:
        raise UpdateError('the manifest is for version %r, not %s' % (m.get('version'), version), 'rejected')
    if m.get('package') != 'orbit-agent-linux-%s.tar.gz' % version:
        raise UpdateError('the manifest names another package file', 'rejected')
    if not HEX64_RE.match(str(m.get('package_sha256') or '')):
        raise UpdateError('the manifest has no package SHA-256', 'rejected')
    if not isinstance(m.get('package_size'), int) or not 0 < m['package_size'] <= MAX_PACKAGE:
        raise UpdateError('the manifest has no valid package size', 'rejected')
    low = str(m.get('min_installer_version') or '')
    if low:
        if parse_version(low) is None:
            raise UpdateError('bad min_installer_version %r' % low, 'rejected')
        if compare_versions(current, low) < 0:
            raise UpdateError('this package needs agent %s or newer to update itself (installed %s); run a newer '
                              'install-orbit-linux.sh by hand' % (low, current))
    files = m.get('files')
    if not isinstance(files, list) or not files:
        raise UpdateError('the manifest lists no files', 'rejected')
    out = {}
    for f in files:
        p, h = (f.get('path'), f.get('sha256')) if isinstance(f, dict) else (None, None)
        if not isinstance(p, str) or not PATH_RE.match(p) or '..' in p.split('/'):
            raise UpdateError('unsafe path in the manifest: %r' % p, 'rejected')
        if not isinstance(h, str) or not HEX64_RE.match(h):
            raise UpdateError('bad SHA-256 for %s' % p, 'rejected')
        if p.lower() in out:
            raise UpdateError('file listed twice: %s' % p, 'rejected')
        out[p.lower()] = (p, h)
    for r in REQUIRED_FILES:
        if r.lower() not in out:
            raise UpdateError('the package misses %s' % r, 'rejected')
    return out


def check_rollback(doc, version, manifest_sha256, now):
    """A signed authorization to install `version` over a newer one. Raises UpdateError (rejected)."""
    if not isinstance(doc, dict) or doc.get('kind') != 'rollback' or doc.get('product') != PRODUCT:
        raise UpdateError('rollback.json is not a rollback authorization', 'rejected')
    if doc.get('version') != version:
        raise UpdateError('rollback.json is for another version', 'rejected')
    if doc.get('manifest_sha256') != manifest_sha256:
        raise UpdateError('rollback.json is for another package', 'rejected')
    issued, expires = parse_utc(doc.get('issued_at')), parse_utc(doc.get('expires_at'))
    if issued is None or expires is None or expires <= issued:
        raise UpdateError('rollback.json has bad dates', 'rejected')
    if expires - issued > timedelta(days=31):
        raise UpdateError('rollback.json is valid for more than 31 days', 'rejected')
    if now >= expires:
        raise UpdateError('the rollback authorization expired at %s' % iso(expires), 'rejected')
    if issued > now + timedelta(days=1):
        raise UpdateError('rollback.json is issued in the future (check the clock)', 'rejected')


def extract_package(tar_path, dest, file_map):
    """Unpacks only the regular files the signed manifest lists into the empty folder dest and checks every hash.
    Links, devices, unlisted files, unsafe paths and too much data are refused (rejected)."""
    if os.path.lexists(dest):
        shutil.rmtree(dest)
    os.makedirs(dest, 0o700)
    root = os.path.realpath(dest) + os.sep
    seen, total = set(), 0
    try:
        with tarfile.open(tar_path, 'r:gz') as tar:
            for m in tar:
                name = m.name[2:] if m.name.startswith('./') else m.name
                name = name.rstrip('/')
                if m.isdir() and (name == '' or PATH_RE.match(name)):
                    continue
                if not m.isreg():
                    raise UpdateError('the package holds a link or special file: %r' % m.name, 'rejected')
                key = name.lower()
                if key not in file_map:
                    raise UpdateError('the package holds a file the manifest does not list: %r' % m.name, 'rejected')
                if key in seen:
                    raise UpdateError('the package holds %r twice' % m.name, 'rejected')
                seen.add(key)
                total += m.size
                if total > MAX_UNPACKED:
                    raise UpdateError('the package unpacks to more than the allowed size', 'rejected')
                path, want = file_map[key]
                target = os.path.realpath(os.path.join(dest, *path.split('/')))
                if not target.startswith(root):
                    raise UpdateError('unsafe path %r' % m.name, 'rejected')
                os.makedirs(os.path.dirname(target), 0o755, exist_ok=True)
                h = hashlib.sha256()
                src = tar.extractfile(m)
                fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0) | O_BINARY,
                             0o755 if m.mode & 0o111 else 0o644)
                with os.fdopen(fd, 'wb') as out:
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        h.update(chunk)
                        out.write(chunk)
                if h.hexdigest() != want:
                    raise UpdateError('hash mismatch for %s' % path, 'rejected')
    except (tarfile.TarError, EOFError, OSError, ValueError) as exc:
        raise UpdateError('the package is damaged (%s)' % exc, 'rejected') from exc
    missing = [file_map[k][0] for k in file_map if k not in seen]
    if missing:
        raise UpdateError('the package misses %s' % ', '.join(missing[:5]), 'rejected')


def files_url_ok(url, version):
    return bool(re.match(r'^/api/agent/files/linux/' + re.escape(version) + r'/[A-Za-z0-9_-][A-Za-z0-9._-]*$',
                         url or ''))


# ---------------------------------------------------------------- HTTPS, pinned
class PinnedHttps(object):
    """GET/POST to the dashboard over TLS that trusts only the pinned Orbit root CA. No proxy, no redirects."""

    def __init__(self, base, ca_file, auth, timeout=30):
        u = urllib.parse.urlsplit(base)
        self.host, self.port, self.auth, self.timeout = u.hostname, u.port or 443, auth, timeout
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)   # verify_mode CERT_REQUIRED, check_hostname on
        ctx.options |= getattr(ssl, 'OP_NO_TLSv1', 0) | getattr(ssl, 'OP_NO_TLSv1_1', 0)
        ctx.load_verify_locations(cafile=ca_file)      # the ONLY trust anchor (no system store)
        self.ctx = ctx

    def request(self, method, path, body=None, max_bytes=MAX_MANIFEST, timeout=None):
        """(status, headers dict, body bytes). Raises UpdateError on a network or TLS error."""
        headers = {'User-Agent': 'OrbitLinuxUpdater', 'Authorization': self.auth, 'Connection': 'close'}
        if body is not None:
            headers['Content-Type'] = 'application/json'
        conn = http.client.HTTPSConnection(self.host, self.port, timeout=timeout or self.timeout, context=self.ctx)
        try:
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise UpdateError('the answer to %s is larger than %d bytes' % (path.split('?')[0], max_bytes))
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
        except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
            raise UpdateError('%s %s failed: %s' % (method, path.split('?')[0], exc)) from exc
        finally:
            conn.close()


def run_command(argv, timeout):
    """(exit code, output text). Never raises; 124 = timed out, 127 = not found."""
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    except OSError as exc:
        return 127, str(exc)
    try:
        out, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        out, _ = p.communicate()
        return 124, (out or b'').decode('utf-8', 'replace') + '\n(timed out)'
    return p.returncode, (out or b'').decode('utf-8', 'replace')


# ---------------------------------------------------------------- the updater
class Updater(object):
    def __init__(self, prefix=PREFIX, data_dir=DATA_DIR, log_file=LOG_FILE, http_factory=None, runner=None,
                 now=None, as_root=True):
        self.prefix, self.data_dir, self.log_file = prefix, data_dir, log_file
        self.state_file = os.path.join(data_dir, 'update-state.json')
        self.stage_root = os.path.join(data_dir, 'update')
        self.http_factory = http_factory or PinnedHttps
        self.run_cmd = runner or run_command
        self.now = now or utcnow
        self.as_root = as_root
        self.http = None
        self.device_key = None

    # ---- small helpers
    def log(self, message, level='INFO'):
        line = '%s [%s] %s' % (time.strftime('%Y-%m-%d %H:%M:%S'), level, message)
        print(line)
        try:
            d = os.path.dirname(self.log_file)
            if not os.path.isdir(d):
                os.makedirs(d, 0o700)
            if os.path.isfile(self.log_file) and os.path.getsize(self.log_file) > 1024 * 1024:
                os.replace(self.log_file, self.log_file + '.1')
            fd = os.open(self.log_file, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, 'O_NOFOLLOW', 0), 0o600)
            with os.fdopen(fd, 'a') as f:
                f.write(line + '\n')
        except OSError:
            pass

    def read_state(self):
        try:
            with open(self.state_file, 'r') as f:
                s = json.load(f)
            return s if isinstance(s, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_state(self, state):
        try:
            tmp = self.state_file + '.new'
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, 'w') as f:
                json.dump(state, f, separators=(',', ':'))
            os.replace(tmp, self.state_file)
        except OSError as exc:
            self.log('could not save %s: %s' % (self.state_file, exc), 'WARN')

    def installed_version(self, installed=None):
        for path in (os.path.join(self.prefix, 'version.txt'), os.path.join(self.prefix, 'VERSION')):
            try:
                with open(path, 'r') as f:
                    t = f.read().strip()
                if parse_version(t):
                    return t
            except OSError:
                continue
        v = str((installed or {}).get('version') or '')
        return v if parse_version(v) else '0.0.0'

    def report(self, version, target, status, error=None):
        body = {'device_key': self.device_key, 'version': version, 'target_version': target, 'status': status}
        if error:
            body['error'] = str(error)[:1000]
        try:
            st, _h, _b = self.http.request('POST', '/api/agent/report', json.dumps(body).encode('utf-8'), timeout=20)
            if st != 204:
                self.log("report '%s' not accepted: HTTP %s" % (status, st), 'WARN')
        except UpdateError as exc:
            self.log("report '%s' failed: %s" % (status, exc), 'WARN')

    def download(self, url, max_bytes, timeout=60):
        st, _h, data = self.http.request('GET', url, max_bytes=max_bytes, timeout=timeout)
        if st != 200:
            raise UpdateError('download %s failed: HTTP %s' % (url, st))
        return data

    # ---- install, first run, rollback
    def python(self, installed):
        p = str(installed.get('python') or '')
        ok = p.startswith('/') and os.path.basename(p).startswith(('python3', 'platform-python'))
        return p if ok else '/usr/bin/python3'

    def backup_current(self):
        """A copy of the running agent (/opt/orbit holds a complete package: install-orbit-linux.sh, orbit_setup.py,
        collectors/, zabbix/, systemd/, updater/). Its own installer puts it back if the new version fails."""
        prev = os.path.join(self.stage_root, 'previous')
        if os.path.lexists(prev):
            shutil.rmtree(prev)
        shutil.copytree(self.prefix, prev, symlinks=True)
        os.chmod(prev, 0o700)
        return prev

    def run_installer(self, folder):
        script = os.path.join(folder, 'install-orbit-linux.sh')
        if not os.path.isfile(script):
            return 127, 'no install-orbit-linux.sh in %s' % folder
        return self.run_cmd(['/bin/bash', script, '--upgrade'], INSTALL_TIMEOUT)

    def first_run_problem(self, target, installed):
        """None when the new version works, else what failed (the reason for the rollback)."""
        now = self.installed_version(installed)
        if now != target:
            return 'the installed version is %s, not %s' % (now, target)
        py = self.python(installed)
        collect = os.path.join(self.prefix, 'collectors', 'orbit_collect.py')
        rc, out = self.run_cmd([py, '-I', collect, '--root-refresh', '--force', '--skip-slow'], 600)
        if rc != 0:
            return 'the root collector failed (exit %s): %s' % (rc, out.strip()[-300:])
        rc, out = self.run_cmd(['/usr/sbin/runuser', '-u', 'zabbix', '--', py, '-I', collect, 'orbit.inventory'], 120)
        key = None
        try:
            key = json.loads(out).get('device_key') if rc == 0 else None
        except (ValueError, AttributeError):
            key = None
        if not key:
            return 'the new collector gave no inventory as the zabbix user (exit %s)' % rc
        rc, _out = self.run_cmd(['/usr/bin/systemctl', 'is-active', '--quiet', 'zabbix-agent2'], 30)
        if rc != 0:
            return 'zabbix-agent2 is not running after the update'
        return None

    def roll_back(self, previous, installed, why):
        """Puts the agent that ran before back. Returns the text for the report."""
        if not previous or not os.path.isdir(previous):
            self.log('no copy of the previous agent to roll back to', 'ERROR')
            return '%s; no copy of the previous agent to put back' % why
        old = self.installed_version_of(previous)
        self.log('rolling back to %s: %s' % (old, why), 'WARN')
        rc, out = self.run_installer(previous)
        if rc == 0 and self.installed_version(installed) == old:
            self.log('rolled back to %s' % old)
            return '%s; rolled back to %s' % (why, old)
        self.log('rollback to %s failed (exit %s): %s' % (old, rc, out.strip()[-500:]), 'ERROR')
        return '%s; rollback to %s FAILED (exit %s): run install-orbit-linux.sh by hand' % (why, old, rc)

    @staticmethod
    def installed_version_of(folder):
        try:
            with open(os.path.join(folder, 'version.txt' if os.path.isfile(os.path.join(folder, 'version.txt'))
                                   else 'VERSION'), 'r') as f:
                return f.read().strip()
        except OSError:
            return '?'

    def clean_stage(self, keep=()):
        if not os.path.isdir(self.stage_root):
            return
        for name in os.listdir(self.stage_root):
            if name in keep:
                continue
            p = os.path.join(self.stage_root, name)
            try:
                if os.path.isdir(p) and not os.path.islink(p):
                    shutil.rmtree(p)
                else:
                    os.unlink(p)
            except OSError:
                pass

    # ---- main
    def run(self, verify_only=False):
        if not os.path.isdir(self.data_dir):
            print('No Orbit data folder (%s); nothing to do.' % self.data_dir)
            return 0
        lock = None
        if fcntl is not None:
            lock = open(os.path.join(self.data_dir, 'update.lock'), 'a')
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                self.log('another update run is in progress; skipped')
                lock.close()
                return 0
        try:
            return self._run(verify_only)
        except UpdateError as exc:
            self.log('updater error: %s' % exc, 'ERROR')
            return 1
        finally:
            if lock is not None:
                lock.close()

    def _run(self, verify_only):
        try:
            with open(os.path.join(self.data_dir, 'installed.json'), 'r') as f:
                installed = json.load(f)
        except (OSError, ValueError):
            self.log('no readable installed.json; auto-update is off', 'WARN')
            return 0
        self.device_key = str(installed.get('device_key') or '')
        base = str(installed.get('dashboard') or '')
        if not DASHBOARD_RE.match(base):
            self.log("installed.json: bad dashboard address '%s'" % base, 'ERROR')
            return 1
        if not self.device_key:
            self.log('installed.json has no device_key; auto-update is off', 'WARN')
            return 0
        ca = os.path.join(self.prefix, 'orbit-root-ca.crt')
        pub = os.path.join(self.prefix, 'update-pubkey.txt')
        for path, what in ((ca, 'pinned Orbit root CA'), (pub, 'update public key')):
            if not os.path.isfile(path):
                self.log('no %s (%s); auto-update is off' % (what, path), 'WARN')
                return 0
        with open(pub, 'r') as f:
            key = load_public_key(f.read())
        try:
            with open(os.path.join(self.data_dir, 'update-id'), 'r') as f:
                identity = f.read().strip()
        except OSError:
            identity = ''
        if not re.match(r'^[0-9a-f]{64}$', identity):
            self.log('the update identity (%s/update-id) is missing or damaged; run install-orbit-linux.sh --upgrade'
                     % self.data_dir, 'ERROR')
            return 1
        self.http = self.http_factory(base, ca, 'Orbit-Agent ' + identity)

        state = self.read_state()
        now = self.now()
        current = self.installed_version(installed)

        pending = state.get('pending')
        if isinstance(pending, dict):
            pv = str(pending.get('version') or '')
            started = parse_utc(pending.get('started_at'))
            if started and now - started < timedelta(minutes=40):
                self.log('install of %s started at %s is still recent; skipped' % (pv, iso(started)))
                return 0
            if pv == current:
                self.report(current, pv, 'updated')
            else:
                why = self.roll_back(os.path.join(self.stage_root, 'previous'), installed,
                                     'the install of %s was interrupted' % pv)
                self.report(self.installed_version(installed), pv, 'failed', why)
            state.pop('pending', None)
            self.save_state(state)
            current = self.installed_version(installed)
        retry = parse_utc(state.get('server_retry_at'))
        if retry and now < retry:
            self.log('the server asked to wait until %s' % iso(retry))
            return 0

        q = '/api/agent/update-check?' + urllib.parse.urlencode(
            {'device_key': self.device_key, 'version': current, 'platform': 'linux'})
        st, headers, body = self.http.request('GET', q, timeout=30)
        if st == 429:
            try:
                wait = int(headers.get('retry-after') or 600)
            except ValueError:
                wait = 600
            state['server_retry_at'] = iso(self.now() + timedelta(seconds=min(max(wait, 60), 86400)))
            self.save_state(state)
            self.log('the server is busy (429); next check after %d s' % wait, 'WARN')
            return 0
        if st == 403:
            self.log("the server refused this machine's update identity; a super admin can reset it on the Agent "
                     'updates page', 'ERROR')
            return 1
        if st == 409:
            self.log("the server says this machine's update identity belongs to another machine (a copied disk "
                     'image): run install-orbit-linux.sh --upgrade once, it makes a new identity', 'ERROR')
            return 1
        if st != 200:
            self.log('update check failed: HTTP %s' % st, 'WARN')
            return 1
        try:
            offer = json.loads(body.decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            raise UpdateError('the update check answer is not JSON') from None
        state['last_check_at'] = iso(now)
        state.pop('server_retry_at', None)
        if not offer.get('update'):
            self.log('no update (installed %s, %s)' % (current, offer.get('reason')))
            self.save_state(state)
            return 0

        target, kind = str(offer.get('version') or ''), str(offer.get('kind') or '')
        if not parse_version(target):
            raise UpdateError('the server offered a bad version %r' % target)
        cmp = compare_versions(target, current)
        if cmp == 0:
            self.log('the server offered the installed version %s; nothing to do' % target)
            self.save_state(state)
            return 0
        if cmp < 0 and kind != 'rollback':
            self.log('refused: %s is older than %s and the offer is not a rollback' % (target, current), 'WARN')
            self.save_state(state)
            return 0
        if state.get('failed_version') == target:
            nxt = parse_utc(state.get('next_try_at'))
            if nxt and now < nxt:
                self.log('%s failed before; next try after %s' % (target, iso(nxt)))
                self.save_state(state)
                return 0
        urls = {}
        for n in ('manifest_url', 'signature_url', 'package_url', 'rollback_url', 'rollback_signature_url'):
            u = offer.get(n)
            if u and not files_url_ok(u, target):
                raise UpdateError('the server gave an unexpected download address: %s' % u)
            urls[n] = u
        for n in ('manifest_url', 'signature_url', 'package_url'):
            if not urls[n]:
                raise UpdateError('the offer has no %s' % n)
        return self._update(state, installed, key, current, target, cmp, urls, verify_only)

    def _update(self, state, installed, key, current, target, cmp, urls, verify_only):
        stage = os.path.join(self.stage_root, target)
        previous = None
        keep = ()
        try:
            self.log('update offered: %s -> %s (%s)' % (current, target, 'rollback' if cmp < 0 else 'upgrade'))
            manifest_raw = self.download(urls['manifest_url'], MAX_MANIFEST)
            sig = self.download(urls['signature_url'], MAX_SIG)
            if not check_signature(manifest_raw, sig, key):
                raise UpdateError('the manifest signature is not valid for the Orbit update key', 'rejected')
            try:
                manifest = json.loads(manifest_raw.decode('utf-8-sig'))
            except (ValueError, UnicodeDecodeError):
                raise UpdateError('the manifest is not JSON', 'rejected') from None
            file_map = check_manifest(manifest, target, current)
            if cmp < 0:
                if not urls['rollback_url'] or not urls['rollback_signature_url']:
                    raise UpdateError('a rollback offer without a rollback authorization', 'rejected')
                rb = self.download(urls['rollback_url'], 64 * 1024)
                rb_sig = self.download(urls['rollback_signature_url'], MAX_SIG)
                if not check_signature(rb, rb_sig, key):
                    raise UpdateError('the rollback signature is not valid for the Orbit update key', 'rejected')
                try:
                    rb_doc = json.loads(rb.decode('utf-8-sig'))
                except (ValueError, UnicodeDecodeError):
                    raise UpdateError('rollback.json is not JSON', 'rejected') from None
                check_rollback(rb_doc, target, sha256_hex(manifest_raw), self.now())
            pkg = self.download(urls['package_url'], MAX_PACKAGE, timeout=300)
            if len(pkg) != manifest['package_size']:
                raise UpdateError('the package size does not match the signed manifest', 'rejected')
            if sha256_hex(pkg) != manifest['package_sha256']:
                raise UpdateError('the package SHA-256 does not match the signed manifest', 'rejected')
            if not os.path.isdir(self.stage_root):
                os.makedirs(self.stage_root, 0o700)
            os.chmod(self.stage_root, 0o700)
            tar_path = os.path.join(self.stage_root, 'orbit-agent-linux-%s.tar.gz' % target)
            fd = os.open(tar_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, 'O_NOFOLLOW', 0) | O_BINARY, 0o600)
            with os.fdopen(fd, 'wb') as f:
                f.write(pkg)
            extract_package(tar_path, stage, file_map)
            os.unlink(tar_path)
            with open(os.path.join(stage, 'VERSION'), 'r') as f:
                v_text = f.read().strip()
            if v_text != target:
                raise UpdateError('VERSION in the package says %r, not %s' % (v_text, target), 'rejected')
            self.log('verified %s (signature key %s, %d files)' % (target, key.key_id, len(file_map)))
            if verify_only:
                self.log('--verify-only: %s verified and staged in %s; not installed' % (target, stage))
                keep = (target,)
                self.save_state(state)
                return 0

            previous = self.backup_current()
            keep = ('previous',)
            state['pending'] = {'version': target, 'from': current, 'started_at': iso(self.now())}
            self.save_state(state)
            self.report(current, target, 'started')
            rc, out = self.run_installer(stage)
            if rc != 0:
                last = (out.strip().splitlines() or [''])[-1][-300:]
                why = 'install-orbit-linux.sh --upgrade exited with %s: %s' % (rc, last)
                raise UpdateError(self.roll_back(previous, installed, why))
            problem = self.first_run_problem(target, installed)
            if problem:
                why = 'the new version failed its first run: ' + problem
                raise UpdateError(self.roll_back(previous, installed, why))
            state.pop('pending', None)
            self.log('updated %s -> %s' % (current, target))
            self.report(target, target, 'updated')
            for k in ('failed_version', 'failures', 'next_try_at'):
                state.pop(k, None)
            state['last_update_at'] = iso(self.now())
            self.save_state(state)
            keep = ()
            return 0
        except UpdateError as exc:
            failures = int(state.get('failures') or 0) + 1 if state.get('failed_version') == target else 1
            wait = min(1440, 15 * 2 ** min(10, failures - 1))
            state.pop('pending', None)
            state.update({'failed_version': target, 'failures': failures,
                          'next_try_at': iso(self.now() + timedelta(minutes=wait))})
            self.save_state(state)
            self.log('%s %s: %s (try %d; next after %d min)' % ('REJECTED' if exc.status == 'rejected' else 'failed',
                                                               target, exc, failures, wait), 'ERROR')
            self.report(self.installed_version(installed), target, exc.status, str(exc))
            return 1
        finally:
            self.clean_stage(keep)


def main(argv):
    if '-h' in argv or '--help' in argv:
        print(__doc__)
        return 0
    if hasattr(os, 'geteuid') and os.geteuid() != 0:
        sys.stderr.write('orbit_updater.py must run as root (it is started by orbit-agent-update.service)\n')
        return 2
    os.umask(0o077)
    return Updater().run(verify_only='--verify-only' in argv)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
