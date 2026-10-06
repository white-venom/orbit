# -*- coding: utf-8 -*-
"""Tests of the Linux agent fixes from docs/security-review.md section 6:
- C12: Zabbix packages are verified (pinned repository key, SHA256SUMS, https-only downloads);
- C13: root never follows links in the zabbix user's state folder (O_NOFOLLOW / O_EXCL, fchmod / fchown);
- C20: PSK removed after the install, root-only staging copy, safe install log, .gitignore, systemd hardening,
  uninstall keeps a Mesh agent Orbit didn't install.
Run from any OS:  python -m unittest discover -s agent/linux/tests -v   (or python -m pytest agent/linux/tests -q)
The parts that need POSIX links, FIFOs or file modes are skipped on Windows.
"""

import contextlib
import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
LINUX = os.path.dirname(HERE)
REPO = os.path.dirname(os.path.dirname(LINUX))
sys.path.insert(0, LINUX)
sys.path.insert(0, os.path.join(LINUX, 'collectors'))

import orbit_collect as oc  # noqa: E402
import orbit_setup as st  # noqa: E402

POSIX = os.name == 'posix'
KEY_FILE = os.path.join(LINUX, 'zabbix', 'zabbix-repo-key-B5333005.asc')
ZABBIX_FPR = '4C3D6F2CC75F5146754FC374D913219AB5333005'      # "Zabbix LLC (Apr 2024) <packager@zabbix.com>"
ZABBIX_SUBKEY = 'A0EB744BA39F62BD1DA13D3D942D85F987AC46E0'
# SHA-256 of https://repo.zabbix.com/RPM-GPG-KEY-ZABBIX-B5333005 as fetched on 2026-10-05 (the shipped file).
ZABBIX_KEY_SHA256 = '501e584b5c868c3230538197ada3e1204cd7c91e899cc8af2db5ef6445399fc1'


def read(*parts):
    with open(os.path.join(*parts), encoding='utf-8') as f:
        return f.read()


def can_symlink(d):
    try:
        os.symlink(os.path.join(d, 'nowhere'), os.path.join(d, '.probe'))
        os.unlink(os.path.join(d, '.probe'))
        return True
    except (OSError, NotImplementedError, AttributeError):
        return False


def run_setup(*args):
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = st.main(['orbit_setup.py'] + list(args))
        except SystemExit as e:
            rc = e.code
    return rc, out.getvalue(), err.getvalue()


def function_body(text, name):
    """The text of a bash function "name() {" up to its closing "}" at the start of a line."""
    m = re.search(r'(?ms)^%s\(\) \{\n(.*?)^\}' % re.escape(name), text)
    return m.group(1) if m else ''


class TempDir(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)


# ================================================================ C13: the zabbix user's state folder

class WriteFileAtomicTests(TempDir):
    def test_writes_and_replaces(self):
        p = os.path.join(self.dir, 'a.json')
        oc.write_file_atomic(p, '{"x":1}', 0o600)
        oc.write_file_atomic(p, '{"x":2}', 0o600)
        self.assertEqual(read(p), '{"x":2}')
        self.assertEqual(sorted(os.listdir(self.dir)), ['a.json'])     # no temporary file left
        if POSIX:
            self.assertEqual(os.stat(p).st_mode & 0o777, 0o600)

    def test_planted_file_at_the_temporary_name_is_never_written_through(self):
        """O_EXCL: something already at the temporary name (here kept there by skipping the clean-up unlink) makes
        the open fail; it is not opened, truncated or written."""
        p = os.path.join(self.dir, 'b.json')
        tmp = os.path.join(self.dir, '.b.json.%d.tmp' % os.getpid())
        with open(tmp, 'w') as f:
            f.write('victim')
        with mock.patch.object(oc.os, 'unlink', lambda path: None):
            with self.assertRaises(OSError):
                oc.write_file_atomic(p, 'new', 0o600)
        self.assertEqual(read(tmp), 'victim')
        self.assertFalse(os.path.exists(p))

    @unittest.skipUnless(POSIX, 'needs POSIX links')
    def test_planted_link_at_the_temporary_name_is_not_followed(self):
        victim = os.path.join(self.dir, 'victim')
        with open(victim, 'w') as f:
            f.write('secret')
        os.chmod(victim, 0o600)
        p = os.path.join(self.dir, 'c.json')
        os.symlink(victim, os.path.join(self.dir, '.c.json.%d.tmp' % os.getpid()))
        with mock.patch.object(oc.os, 'unlink', lambda path: None):
            with self.assertRaises(OSError):
                oc.write_file_atomic(p, 'new', 0o644)
        self.assertEqual(read(victim), 'secret')
        self.assertEqual(os.stat(victim).st_mode & 0o777, 0o600)

    def test_link_at_the_target_is_replaced_not_followed(self):
        if not can_symlink(self.dir):
            self.skipTest('no symlinks here')
        victim = os.path.join(self.dir, 'victim')
        with open(victim, 'w') as f:
            f.write('secret')
        p = os.path.join(self.dir, 'd.json')
        os.symlink(victim, p)
        oc.write_file_atomic(p, 'new', 0o600)
        self.assertFalse(os.path.islink(p))
        self.assertEqual(read(p), 'new')
        self.assertEqual(read(victim), 'secret')

    def test_mode_and_owner_are_set_on_the_open_file_never_by_path(self):
        calls = []

        def no_path_change(*a, **k):
            raise AssertionError('mode or owner changed by path: %r' % (a,))

        with mock.patch.object(oc.os, 'fchmod', lambda fd, mode: calls.append(('fchmod', type(fd), mode)), create=True), \
                mock.patch.object(oc.os, 'fchown', lambda fd, u, g: calls.append(('fchown', type(fd), u, g)), create=True), \
                mock.patch.object(oc.os, 'chmod', no_path_change), \
                mock.patch.object(oc.os, 'chown', no_path_change, create=True):
            oc.write_file_atomic(os.path.join(self.dir, 'e.json'), 'x', 0o640, gid=4321, uid=0)
        self.assertEqual(calls, [('fchmod', int, 0o640), ('fchown', int, 0, 4321)])

    def test_open_flags(self):
        src = read(LINUX, 'collectors', 'orbit_collect.py')
        body = src[src.index('def write_file_atomic'):src.index('def write_state')]
        self.assertIn('os.O_EXCL', body)
        self.assertIn("getattr(os, 'O_NOFOLLOW', 0)", body)
        self.assertIn('os.fchmod(f.fileno()', body)
        self.assertIn('os.fchown(f.fileno()', body)
        self.assertNotIn('os.chown(', body)


class StateFolderTests(TempDir):
    def setUp(self):
        TempDir.setUp(self)
        p = mock.patch.object(oc, 'STATE_DIR', self.dir)
        p.start()
        self.addCleanup(p.stop)
        self.me = os.lstat(self.dir).st_uid

    def test_root_never_writes_the_state_folder(self):
        with mock.patch.object(oc, 'is_root', lambda: True):
            oc.write_state('users-cpu.json', '{"at":1}')
        self.assertEqual(os.listdir(self.dir), [])

    def test_root_never_reads_the_state_folder(self):
        with open(os.path.join(self.dir, 'logons-cursor.json'), 'w') as f:
            f.write('{"wtmp":5}')
        with mock.patch.object(oc, 'is_root', lambda: True):
            self.assertEqual(oc.read_state('logons-cursor.json'), (None, None))
            self.assertIsNone(oc.load_state_json('logons-cursor.json'))

    def test_owner_writes_and_reads_its_own_files(self):
        with mock.patch.object(oc, 'is_root', lambda: False), mock.patch.object(oc, 'euid', lambda: self.me):
            oc.write_state('users-last.json', '{"users":[]}')
            text, mtime = oc.read_state('users-last.json')
            self.assertEqual(text, '{"users":[]}')
            self.assertEqual(oc.load_state_json('users-last.json', 60), {'users': []})
            self.assertIsNone(oc.load_state_json('users-last.json', 0))          # too old
        self.assertAlmostEqual(mtime, time.time(), delta=60)

    def test_folder_of_another_user_is_refused(self):
        with mock.patch.object(oc, 'is_root', lambda: False), mock.patch.object(oc, 'euid', lambda: self.me + 1):
            with self.assertRaises(OSError):
                oc.write_state('users-cpu.json', '{}')
        self.assertEqual(os.listdir(self.dir), [])

    def test_file_of_another_user_is_not_used(self):
        with open(os.path.join(self.dir, 'users-cpu.json'), 'w') as f:
            f.write('{"at":1}')
        with mock.patch.object(oc, 'is_root', lambda: False), mock.patch.object(oc, 'euid', lambda: self.me + 1):
            self.assertEqual(oc.read_state('users-cpu.json'), (None, None))

    def test_missing_or_bad_files(self):
        with mock.patch.object(oc, 'is_root', lambda: False), mock.patch.object(oc, 'euid', lambda: self.me):
            self.assertEqual(oc.read_state('nope.json'), (None, None))
            with open(os.path.join(self.dir, 'bad.json'), 'w') as f:
                f.write('not json')
            self.assertIsNone(oc.load_state_json('bad.json'))

    @unittest.skipUnless(POSIX, 'needs POSIX links')
    def test_link_in_the_state_folder_is_not_followed(self):
        outside = os.path.join(tempfile.mkdtemp(), 'shadow')
        self.addCleanup(shutil.rmtree, os.path.dirname(outside), True)
        with open(outside, 'w') as f:
            f.write('{"users":["root:secret"]}')
        os.symlink(outside, os.path.join(self.dir, 'users-last.json'))
        with mock.patch.object(oc, 'is_root', lambda: False):
            self.assertEqual(oc.read_state('users-last.json'), (None, None))

    @unittest.skipUnless(POSIX and hasattr(os, 'mkfifo'), 'needs a FIFO')
    def test_fifo_in_the_state_folder_does_not_hang(self):
        os.mkfifo(os.path.join(self.dir, 'logons-cursor.json'))
        t0 = time.time()
        with mock.patch.object(oc, 'is_root', lambda: False):
            self.assertEqual(oc.read_state('logons-cursor.json'), (None, None))
        self.assertLess(time.time() - t0, 2)

    @unittest.skipUnless(POSIX, 'needs POSIX links')
    def test_state_folder_that_is_a_link_is_refused(self):
        real = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, real, True)
        link = os.path.join(self.dir, 'agent')
        os.symlink(real, link)
        with mock.patch.object(oc, 'STATE_DIR', link), mock.patch.object(oc, 'is_root', lambda: False):
            with self.assertRaises(OSError):
                oc.write_state('users-cpu.json', '{}')
        self.assertEqual(os.listdir(real), [])

    def test_callers_use_the_checked_helpers(self):
        src = read(LINUX, 'collectors', 'orbit_collect.py')
        self.assertNotRegex(src, r"load_json\([^)]*(STATE_DIR|cursor_file|cache_file|last)\b")
        self.assertNotIn("os.stat(last)", src)
        for name in ('users-last.json', 'users-cpu.json', 'logons-cursor.json'):
            self.assertIn("load_state_json('%s'" % name, src)


class RootOnlyDirTests(unittest.TestCase):
    @staticmethod
    def fake(mode, uid):
        return lambda path: os.stat_result((mode, 0, 0, 2, uid, 0, 4096, 0, 0, 0))

    def test_rules(self):
        cases = [(0o040750, 0, True), (0o040755, 0, True), (0o040770, 0, False), (0o040757, 0, False),
                 (0o040750, 1000, False), (0o120777, 0, False), (0o100640, 0, False)]
        for mode, uid, want in cases:
            with mock.patch.object(oc.os, 'lstat', self.fake(mode, uid)):
                self.assertIs(oc.root_only_dir('/var/lib/orbit/root'), want, oct(mode))
        with mock.patch.object(oc.os, 'lstat', mock.Mock(side_effect=OSError())):
            self.assertFalse(oc.root_only_dir('/missing'))


# ================================================================ C12: downloads, key, package lists

class HttpsOnlyTests(TempDir):
    def test_is_https_url(self):
        self.assertTrue(st.is_https_url('https://repo.zabbix.com/x'))
        self.assertTrue(st.is_https_url('HTTPS://mesh.orbit:8443/meshagents?id=6'))
        for bad in ('http://repo.zabbix.com/x', 'ftp://x', 'https://', '', None, 'file:///etc/shadow'):
            self.assertFalse(st.is_https_url(bad), bad)

    def test_redirect_to_http_is_refused(self):
        h = st.HttpsOnlyRedirect()
        req = urllib.request.Request('https://repo.zabbix.com/a')
        with self.assertRaises(urllib.error.URLError):
            h.redirect_request(req, None, 302, 'Found', {}, 'http://repo.zabbix.com/a')
        new = h.redirect_request(req, None, 302, 'Found', {}, 'https://cdn.zabbix.com/a')
        self.assertEqual(new.full_url, 'https://cdn.zabbix.com/a')

    def test_opener_uses_the_https_only_redirect(self):
        opener = st.https_opener()
        kinds = [type(h) for h in opener.handlers]
        self.assertIn(st.HttpsOnlyRedirect, kinds)
        self.assertNotIn(urllib.request.HTTPRedirectHandler, kinds)

    def test_download_refuses_http(self):
        out = os.path.join(self.dir, 'f')
        rc, _, err = run_setup('download', '--url', 'http://repo.zabbix.com/x', '--out', out)
        self.assertEqual(rc, 1)
        self.assertFalse(os.path.exists(out))

    def fake_opener(self, final_url, body=b'data'):
        class Resp(object):
            def geturl(self):
                return final_url

            def read(self, n=-1):
                return body

        class Opener(object):
            def open(self, req, timeout=None):
                return Resp()

        return lambda ca=None: Opener()

    def test_download_refuses_a_final_address_that_is_not_https(self):
        out = os.path.join(self.dir, 'f')
        with mock.patch.object(st, 'https_opener', self.fake_opener('http://evil.example/f')):
            rc, _, err = run_setup('download', '--url', 'https://mesh.orbit:8443/meshagents?id=6', '--out', out)
        self.assertEqual(rc, 1)
        self.assertIn('not https', err)
        self.assertFalse(os.path.exists(out))
        with mock.patch.object(st, 'https_opener', self.fake_opener('https://mesh.orbit:8443/meshagents?id=6')):
            rc, text, _ = run_setup('download', '--url', 'https://mesh.orbit:8443/meshagents?id=6', '--out', out)
        self.assertEqual((rc, text), (0, '4 bytes\n'))
        with open(out, 'rb') as f:
            self.assertEqual(f.read(), b'data')


class ZabbixKeyTests(TempDir):
    def setUp(self):
        TempDir.setUp(self)
        with open(KEY_FILE, 'rb') as f:
            self.armored = f.read()

    def test_shipped_key_is_the_published_zabbix_key(self):
        self.assertEqual(hashlib.sha256(self.armored).hexdigest(), ZABBIX_KEY_SHA256)
        primaries, subkeys = st.pgp_key_ids(st.pgp_dearmor(self.armored))
        self.assertEqual((primaries, subkeys), ([ZABBIX_FPR], [ZABBIX_SUBKEY]))

    def test_installer_pins_the_same_key(self):
        sh = read(LINUX, 'install-orbit-linux.sh')
        self.assertIn('ZBX_KEY_FPR=%s\n' % ZABBIX_FPR, sh)
        self.assertIn('ZBX_KEY_SUBKEYS=%s\n' % ZABBIX_SUBKEY, sh)
        rel = re.search(r'(?m)^ZBX_KEY_FILE=(\S+)$', sh).group(1)
        self.assertTrue(os.path.isfile(os.path.join(LINUX, rel)), rel)
        self.assertEqual(os.path.normcase(os.path.join(LINUX, rel)), os.path.normcase(KEY_FILE))

    def test_pinned_key_accepted_armored_binary_and_crlf(self):
        binary = st.check_pinned_key(self.armored, ZABBIX_FPR, [ZABBIX_SUBKEY])
        self.assertEqual(binary, st.pgp_dearmor(self.armored))
        self.assertEqual(st.check_pinned_key(binary, ZABBIX_FPR.lower(), [ZABBIX_SUBKEY]), binary)
        crlf = self.armored.replace(b'\n', b'\r\n')
        self.assertEqual(st.check_pinned_key(crlf, ' '.join(re.findall('.{4}', ZABBIX_FPR)), [ZABBIX_SUBKEY]), binary)

    def test_wrong_fingerprint_refused(self):
        with self.assertRaises(ValueError):
            st.check_pinned_key(self.armored, 'A1848F5352D022B9471D83D0082AB56BA14FE591', [ZABBIX_SUBKEY])
        with self.assertRaises(ValueError):
            st.check_pinned_key(self.armored, 'not a fingerprint', [ZABBIX_SUBKEY])

    def test_unpinned_subkey_refused(self):
        with self.assertRaises(ValueError):
            st.check_pinned_key(self.armored, ZABBIX_FPR, [])

    @staticmethod
    def packet(tag, body):
        return bytes([0xC0 | tag, len(body)]) + body     # new-format header, one-byte length

    def test_extra_key_or_subkey_in_the_file_refused(self):
        binary = st.pgp_dearmor(self.armored)
        fake_key = b'\x04' + b'\x66\x30\x8c\x87' + b'\x01' + b'\x00\x08\xff' + b'\x00\x02\x01'
        with self.assertRaises(ValueError) as cm:
            st.check_pinned_key(binary + self.packet(6, fake_key), ZABBIX_FPR, [ZABBIX_SUBKEY])
        self.assertIn('not only the pinned key', str(cm.exception))
        with self.assertRaises(ValueError) as cm:
            st.check_pinned_key(binary + self.packet(14, fake_key), ZABBIX_FPR, [ZABBIX_SUBKEY])
        self.assertIn('subkey', str(cm.exception))
        with self.assertRaises(ValueError):      # an old version 3 key
            st.check_pinned_key(self.packet(6, b'\x03' + fake_key[1:]), ZABBIX_FPR, [])

    def test_damaged_files_refused(self):
        lines = self.armored.decode('ascii').split('\n')
        i = next(n for n, l in enumerate(lines) if l.startswith('='))
        bad_sum = '\n'.join(lines[:i] + ['=AAAA'] + lines[i + 1:]).encode('ascii')
        with self.assertRaises(ValueError):
            st.check_pinned_key(bad_sum, ZABBIX_FPR, [ZABBIX_SUBKEY])
        with self.assertRaises(ValueError):
            st.check_pinned_key(self.armored + self.armored, ZABBIX_FPR, [ZABBIX_SUBKEY])   # two blocks
        with self.assertRaises(ValueError):
            st.check_pinned_key(st.pgp_dearmor(self.armored)[:500], ZABBIX_FPR, [ZABBIX_SUBKEY])  # cut short

    def test_command_writes_the_apt_keyring(self):
        out = os.path.join(self.dir, 'orbit-zabbix.gpg')
        rc, text, _ = run_setup('pgp-key', '--file', KEY_FILE, '--fingerprint', ZABBIX_FPR, '--subkeys', ZABBIX_SUBKEY,
                                '--keyring-out', out)
        self.assertEqual((rc, text), (0, 'ok %s\n' % ZABBIX_FPR))
        with open(out, 'rb') as f:
            self.assertEqual(f.read(), st.pgp_dearmor(self.armored))
        if POSIX:
            self.assertEqual(os.stat(out).st_mode & 0o777, 0o644)
        rc, _, err = run_setup('pgp-key', '--file', KEY_FILE, '--fingerprint', 'A1848F5352D022B9471D83D0082AB56BA14FE591',
                               '--subkeys', ZABBIX_SUBKEY)
        self.assertEqual(rc, 1)
        self.assertIn('not the pinned Zabbix key', err)


class Sha256SumsTests(TempDir):
    def setUp(self):
        TempDir.setUp(self)
        self.pkg = os.path.join(self.dir, 'zabbix-agent2_7.0.31-1+ubuntu22.04_amd64.deb')
        with open(self.pkg, 'wb') as f:
            f.write(b'package bytes')
        self.sha = hashlib.sha256(b'package bytes').hexdigest()
        self.sums = os.path.join(self.dir, 'SHA256SUMS')

    def write_sums(self, text):
        with open(self.sums, 'w', newline='\n') as f:
            f.write(text)

    def test_lookup(self):
        name = os.path.basename(self.pkg)
        self.assertEqual(st.sums_lookup('%s  %s\n' % (self.sha, name), name), self.sha)
        self.assertEqual(st.sums_lookup('%s *%s\r\n' % (self.sha.upper(), name), name), self.sha)
        self.assertIsNone(st.sums_lookup('%s  other.deb\n' % self.sha, name))
        self.assertIsNone(st.sums_lookup('%s  %s\n%s  %s\n' % (self.sha, name, '0' * 64, name), name))   # two hashes
        self.assertIsNone(st.sums_lookup('', name))

    def test_command(self):
        name = os.path.basename(self.pkg)
        self.write_sums('%s  %s\n' % (self.sha, name))
        rc, text, _ = run_setup('sha256-check', '--sums', self.sums, '--file', self.pkg)
        self.assertEqual((rc, text), (0, 'ok %s\n' % self.sha))
        with open(self.pkg, 'ab') as f:
            f.write(b'tampered')
        rc, _, err = run_setup('sha256-check', '--sums', self.sums, '--file', self.pkg)
        self.assertEqual(rc, 1)
        self.assertIn('changed or damaged', err)
        self.write_sums('%s  other.deb\n' % self.sha)
        self.assertEqual(run_setup('sha256-check', '--sums', self.sums, '--file', self.pkg)[0], 1)
        os.unlink(self.sums)
        rc, _, err = run_setup('sha256-check', '--sums', self.sums, '--file', self.pkg)
        self.assertEqual(rc, 1)
        self.assertIn('missing', err)

    def test_builder_writes_the_list(self):
        ps = read(REPO, 'infra', 'tools', 'New-OrbitLinuxInstaller.ps1')
        self.assertIn("'bin\\packages'", ps)
        self.assertIn("'SHA256SUMS'", ps)
        self.assertIn('zabbix/zabbix-repo-key-B5333005.asc', ps)   # a tarball without the key is refused


# ================================================================ the installer script (static checks)

class InstallerHardeningTests(unittest.TestCase):
    def setUp(self):
        self.sh = read(LINUX, 'install-orbit-linux.sh')
        self.code = '\n'.join(l for l in self.sh.splitlines() if not l.lstrip().startswith('#'))

    def test_no_unverified_zabbix_install(self):
        self.assertNotIn('zabbix-release', self.code)      # no downloaded release package
        self.assertNotRegex(self.code, r'\bdpkg -i\b')
        self.assertNotRegex(self.code, r'\brpm -U')
        self.assertNotRegex(self.code, r'setup_py download --url "\$url"')
        self.assertIn('[signed-by=$APT_KEYRING]', self.code)
        self.assertIn('"gpgcheck=1"', self.code)
        self.assertIn('"repo_gpgcheck=0"', self.code)        # Zabbix doesn't sign repomd.xml (checked 2026-10-05)
        self.assertIn('ZBX_REPO_URL=https://repo.zabbix.com/zabbix/7.0\n', self.sh)
        add = function_body(self.sh, 'add_zabbix_repo')
        self.assertLess(add.index('zabbix_key_ok ||'), add.index('install -m 0644 -o root -g root "$tmp"'))

    def test_bundled_packages_are_checked_first(self):
        inst = function_body(self.sh, 'install_zabbix')
        self.assertLess(inst.index('check_bundled_package "$pkg"'), inst.index('apt-get install -y -q'))
        check = function_body(self.sh, 'check_bundled_package')
        self.assertIn('sha256-check --sums "$SCRIPT_DIR/bin/packages/SHA256SUMS"', check)
        self.assertIn('rpm_signed_by_zabbix "$pkg" || die', check)
        sig = function_body(self.sh, 'rpm_signed_by_zabbix')
        self.assertIn('--dbpath "$db"', sig)                # a database holding only the pinned key
        self.assertIn('--import "$SCRIPT_DIR/$ZBX_KEY_FILE"', sig)
        self.assertIn('*": digests signatures OK"*) return 0', sig)

    def test_runs_from_a_root_only_copy(self):
        self.assertIn('STAGE_PREFIX=/var/tmp/orbit-install.\n', self.sh)
        stage = function_body(self.sh, 'stage_package')
        self.assertIn('untrusted_reason "$SCRIPT_DIR"', stage)
        self.assertIn('mktemp -d "${STAGE_PREFIX}XXXXXX"', stage)
        self.assertIn('chmod 0700 "$stage"', stage)
        self.assertIn('cp -R -P --', stage)
        self.assertIn('! -type f ! -type d', stage)          # no links or special files in the copy
        self.assertIn('exec "$BASH" "$stage/install-orbit-linux.sh" --staged-from "$SCRIPT_DIR" "$@"', stage)
        enter = function_body(self.sh, 'enter_stage')
        self.assertIn('"0 700"', enter)
        self.assertIn("trap 'cd /; rm -rf -- \"$SCRIPT_DIR\"' EXIT", enter)
        main = function_body(self.sh, 'main')
        self.assertLess(main.index('stage_package "$@"'), main.index('enter_stage'))
        self.assertLess(main.index('enter_stage'), main.index('start_log'))
        self.assertLess(main.index('start_log'), main.index('detect_os'))
        self.assertIn('--staged-from) need_value', self.sh)
        trust = function_body(self.sh, 'untrusted_reason')
        for check in ('-perm -0002', '-perm -0020', 'SUDO_UID', '8#1000', 'gid_trusted'):
            self.assertIn(check, trust)

    def test_psk_and_mesh_settings_removed_after_a_good_install(self):
        rm = function_body(self.sh, 'remove_package_secrets')
        self.assertIn('orbit-zabbix.psk meshagent.msh', rm)
        self.assertIn('runuser -u "$SUDO_USER" -- rm -f', rm)      # as the folder's owner
        self.assertIn('[ "$DRY" -eq 0 ]', rm)
        main = function_body(self.sh, 'main')
        self.assertLess(main.index('self_check'), main.index('remove_package_secrets'))
        self.assertLess(main.index('remove_package_secrets'), main.index('=== Orbit install finished OK ==='))

    def test_install_log_is_opened_safely(self):
        self.assertIn('LOG_DIR=/var/log/orbit\n', self.sh)
        self.assertIn('LOG_FILE=$LOG_DIR/install.log\n', self.sh)
        log = function_body(self.sh, 'start_log')
        self.assertNotIn('touch', log)
        self.assertIn('mkdir -m 0700 "$LOG_DIR"', log)
        self.assertIn('cd -P -- "$LOG_DIR"', log)
        self.assertIn('stat -c %u .', log)
        self.assertIn('exec > >(tee -a install.log) 2>&1', log)
        self.assertLess(log.index('chmod 0700 .'), log.index(': >> install.log'))

    def test_uninstall_keeps_a_mesh_agent_orbit_did_not_install(self):
        un = function_body(self.sh, 'uninstall_mesh')
        self.assertLess(un.index('"$MESH_BY_ORBIT" -ne 1'), un.index('-fulluninstall)'))
        self.assertIn('mesh_installed_by_orbit', function_body(self.sh, 'load_previous_state'))
        self.assertIn('"mesh_installed_by_orbit=', function_body(self.sh, 'write_state'))

    def test_self_check_runs_as_the_zabbix_user(self):
        chk = function_body(self.sh, 'self_check')
        self.assertIn('runuser -u zabbix -- "$zbx" -c "$ZBX_CONF" -t orbit.inventory', chk)
        self.assertNotRegex(chk, r'timeout 60 "\$zbx"')

    def test_bash_syntax(self):
        bash = find_bash()
        if not bash:
            self.skipTest('no bash here')
        path = os.path.join(LINUX, 'install-orbit-linux.sh')
        if os.name == 'nt':
            path = path.replace('\\', '/')
        p = subprocess.run([bash, '+o', 'posix', '-n', path], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr.decode('utf-8', 'replace'))


def find_bash():
    """A real bash: $ORBIT_TEST_BASH, bash on PATH (not the Windows WSL stub), or Git for Windows' own."""
    env = os.environ.get('ORBIT_TEST_BASH')
    if env and os.path.isfile(env):
        return env
    if os.name != 'nt':
        return shutil.which('bash')
    git = shutil.which('git')
    roots = [os.path.dirname(os.path.dirname(git))] if git else []
    roots.append(os.path.join(os.path.expanduser('~'), 'tools', 'git'))
    for root in roots:
        for rel in (('usr', 'bin', 'bash.exe'), ('bin', 'bash.exe'), ('usr', 'bin', 'sh.exe')):
            p = os.path.join(root, *rel)
            if os.path.isfile(p):
                return p
    return None


# ================================================================ repo files

class RepoFilesTests(unittest.TestCase):
    def test_gitignore(self):
        lines = read(REPO, '.gitignore').splitlines()
        self.assertIn('agent/linux/bin/', lines)
        self.assertIn('agent/linux/install-orbit-linux.settings', lines)

    def test_key_file_not_ignored_by_the_key_rule(self):
        self.assertFalse(KEY_FILE.endswith('.key'))   # "*.key" is git-ignored; the key must ship in the tarball

    def test_systemd_hardening(self):
        unit = read(LINUX, 'systemd', 'orbit-root-collect.service')
        lines = [l.strip() for l in unit.splitlines() if l.strip() and not l.lstrip().startswith('#')]
        for want in ('NoNewPrivileges=yes', 'ProtectSystem=full', 'PrivateTmp=yes', 'ProtectHome=read-only',
                     'ProtectKernelModules=yes', 'ProtectKernelTunables=yes', 'ProtectKernelLogs=yes',
                     'ProtectControlGroups=yes', 'RestrictNamespaces=yes', 'RestrictSUIDSGID=yes',
                     'LockPersonality=yes', 'RestrictRealtime=yes', 'SystemCallArchitectures=native',
                     'ReadWritePaths=-/usr/local/mesh_services -/usr/local/mesh'):
            self.assertIn(want, lines, want)
        keys = [l.split('=', 1)[0] for l in lines if '=' in l]
        for never in ('PrivateDevices', 'DevicePolicy', 'DeviceAllow', 'ProtectClock', 'PrivateNetwork', 'ProtectProc'):
            self.assertNotIn(never, keys, never)       # would break smartctl, dmidecode or ss -p
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(set(st.PLACEHOLDER_RE.findall(unit)), {'PYTHON'})

    def test_guide_tests_items_as_the_zabbix_user(self):
        guide = read(REPO, 'docs', 'setup', '08-linux-agent.md')
        self.assertNotRegex(guide, r'sudo zabbix_agent2 ')
        self.assertIn('sudo runuser -u zabbix -- zabbix_agent2 -c /etc/zabbix/zabbix_agent2.conf -t', guide)
        self.assertNotIn('/var/log/orbit-install.log', guide)

    def test_no_word_from_the_tool_vendor(self):
        for rel in ('install-orbit-linux.sh', 'orbit_setup.py', os.path.join('collectors', 'orbit_collect.py'),
                    os.path.join('systemd', 'orbit-root-collect.service'), os.path.join('tests', 'test_hardening.py')):
            self.assertNotRegex(read(LINUX, rel), r'(?i)\bcl' + r'aude\b', rel)


if __name__ == '__main__':
    unittest.main()
