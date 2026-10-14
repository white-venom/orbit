# -*- coding: utf-8 -*-
"""Tests of the Linux agent's signed updater (agent/linux/updater/orbit_updater.py), on any OS:
signature checks (pure-Python RSA PKCS#1 v1.5 / SHA-256), manifest and rollback rules, safe unpacking, and the whole
check -> verify -> install -> first run -> report flow with a fake Orbit server and fake commands (nothing is installed,
no root needed), including the rollback when the new version fails its first run.
Signing needs the "cryptography" package (the backend's virtual environment has it); without it those tests are skipped.
Run:  python -m unittest discover -s agent/linux/tests -v
"""

import ast
import base64
import hashlib
import io
import json
import os
import re
import shutil
import ssl
import sys
import tarfile
import tempfile
import unittest
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
LINUX = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(LINUX, 'updater'))
sys.path.insert(0, LINUX)

import orbit_setup as st  # noqa: E402
import orbit_updater as ou  # noqa: E402

try:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    from cryptography.x509.oid import NameOID
    HAVE_CRYPTO = True
except ImportError:  # pragma: no cover
    HAVE_CRYPTO = False

_KEYS = {}


def key(name='orbit', bits=3072):
    if (name, bits) not in _KEYS:
        _KEYS[(name, bits)] = rsa.generate_private_key(public_exponent=65537, key_size=bits)
    return _KEYS[(name, bits)]


def pubkey_text(priv):
    nums = priv.public_key().public_numbers()
    n_bytes = nums.n.to_bytes((nums.n.bit_length() + 7) // 8, 'big')
    e_bytes = nums.e.to_bytes((nums.e.bit_length() + 7) // 8, 'big')
    return json.dumps({'alg': ou.SIG_ALG, 'key_id': hashlib.sha256(n_bytes).hexdigest()[:16],
                       'n': base64.b64encode(n_bytes).decode(), 'e': base64.b64encode(e_bytes).decode()})


def sign(priv, data, key_id=None):
    raw = priv.sign(data, padding.PKCS1v15(), hashes.SHA256())
    kid = key_id or json.loads(pubkey_text(priv))['key_id']
    return json.dumps({'alg': ou.SIG_ALG, 'key_id': kid, 'sig': base64.b64encode(raw).decode()}).encode()


def make_tar(files, extra=None):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz') as tar:
        for path, data in files.items():
            ti = tarfile.TarInfo(path)
            ti.size, ti.mode = len(data), 0o755 if path.endswith('.sh') else 0o644
            tar.addfile(ti, io.BytesIO(data))
        for ti in extra or []:
            tar.addfile(ti, io.BytesIO(b'x' * ti.size) if ti.isreg() else None)
    return buf.getvalue()


def package(version, files=None, manifest_patch=None):
    """(manifest bytes, package bytes) like New-OrbitRelease.ps1 -Linux builds them."""
    files = files or {
        'VERSION': (version + '\n').encode(),
        'install-orbit-linux.sh': b'#!/bin/bash\necho install\n',
        'updater/orbit_updater.py': b'# updater\n',
        'collectors/orbit_collect.py': b'# collector\n',
    }
    blob = make_tar(files)
    m = {'format': 1, 'product': ou.PRODUCT, 'version': version, 'created_at': '2026-10-12T09:00:00Z',
         'min_installer_version': '0.1.0', 'notes': 'test', 'package': 'orbit-agent-linux-%s.tar.gz' % version,
         'package_sha256': hashlib.sha256(blob).hexdigest(), 'package_size': len(blob),
         'files': [{'path': p, 'sha256': hashlib.sha256(d).hexdigest(), 'size': len(d)} for p, d in files.items()]}
    m.update(manifest_patch or {})
    return json.dumps(m, indent=1).encode(), blob


# ---------------------------------------------------------------- fakes
class FakeServer(object):
    """The Orbit server's agent routes, in memory."""

    def __init__(self):
        self.offer = {'update': False, 'reason': 'no_rollout'}
        self.files = {}
        self.reports = []
        self.calls = []
        self.check_status = 200

    def factory(self, base, ca, auth):
        self.base, self.ca, self.auth = base, ca, auth
        return self

    def request(self, method, path, body=None, max_bytes=ou.MAX_MANIFEST, timeout=None):
        self.calls.append((method, path))
        if path.startswith('/api/agent/update-check?'):
            return self.check_status, {'retry-after': '120'}, json.dumps(self.offer).encode()
        if path == '/api/agent/report':
            self.reports.append(json.loads(body.decode()))
            return 204, {}, b''
        if path in self.files:
            return 200, {}, self.files[path]
        return 404, {}, b'{}'

    def publish(self, version, manifest, sig, blob, rollback=None, rollback_sig=None):
        base = '/api/agent/files/linux/%s/' % version
        self.files[base + 'manifest.json'] = manifest
        self.files[base + 'manifest.sig'] = sig
        self.files[base + 'orbit-agent-linux-%s.tar.gz' % version] = blob
        offer = {'update': True, 'reason': None, 'version': version, 'kind': 'rollback' if rollback else 'upgrade',
                 'manifest_url': base + 'manifest.json', 'signature_url': base + 'manifest.sig',
                 'package_url': base + 'orbit-agent-linux-%s.tar.gz' % version,
                 'rollback_url': None, 'rollback_signature_url': None}
        if rollback is not None:
            self.files[base + 'rollback.json'] = rollback
            self.files[base + 'rollback.sig'] = rollback_sig
            offer['rollback_url'], offer['rollback_signature_url'] = base + 'rollback.json', base + 'rollback.sig'
        self.offer = offer


class FakeCommands(object):
    """install-orbit-linux.sh --upgrade (writes version.txt like the real one), the collector runs, systemctl."""

    def __init__(self, prefix):
        self.prefix = prefix
        self.ran = []
        self.install_rc = {}      # folder name -> exit code
        self.collector_rc = 0
        self.inventory = {'device_key': 'KEY-1'}

    def __call__(self, argv, timeout):
        self.ran.append(argv)
        if argv[0] == '/bin/bash' and argv[1].endswith('install-orbit-linux.sh'):
            folder = os.path.dirname(argv[1])
            rc = self.install_rc.get(os.path.basename(folder), 0)
            if rc == 0:
                src = os.path.join(folder, 'version.txt')
                if not os.path.isfile(src):
                    src = os.path.join(folder, 'VERSION')
                with open(src) as f:
                    v = f.read().strip()
                with open(os.path.join(self.prefix, 'version.txt'), 'w') as f:
                    f.write(v)
            return rc, 'installer output\nlast line %d' % rc
        if '--root-refresh' in argv:
            return self.collector_rc, '' if self.collector_rc == 0 else 'Traceback: boom'
        if 'orbit.inventory' in argv:
            return 0, json.dumps(self.inventory)
        if 'is-active' in argv:
            return 0, ''
        return 127, 'unexpected command'

    def installs(self):
        return [os.path.basename(os.path.dirname(a[1])) for a in self.ran if a[0] == '/bin/bash']


@unittest.skipUnless(HAVE_CRYPTO, 'needs the cryptography package to sign test packages')
class SignatureTests(unittest.TestCase):
    def test_round_trip_and_tampering(self):
        pub = ou.load_public_key(pubkey_text(key()))
        data = b'{"version": "0.1.2"}'
        self.assertTrue(ou.check_signature(data, sign(key(), data), pub))
        self.assertFalse(ou.check_signature(data + b' ', sign(key(), data), pub))            # one byte changed
        self.assertFalse(ou.check_signature(data, sign(key('attacker'), data), pub))          # another key
        relabelled = sign(key('attacker'), data, key_id=pub.key_id)                           # ... with our key id
        self.assertFalse(ou.check_signature(data, relabelled, pub))
        s = json.loads(sign(key(), data).decode())
        for patch in ({'alg': 'none'}, {'key_id': '0' * 16}, {'sig': '!!'}, {'sig': base64.b64encode(b'x').decode()}):
            self.assertFalse(ou.check_signature(data, json.dumps(dict(s, **patch)).encode(), pub), patch)
        self.assertFalse(ou.check_signature(data, b'not json', pub))
        self.assertFalse(ou.check_signature(data, b'[]', pub))

    def test_same_verdict_as_the_cryptography_package(self):
        pub = ou.load_public_key(pubkey_text(key()))
        for i in range(5):
            data = os.urandom(50 + i)
            raw = key().sign(data, padding.PKCS1v15(), hashes.SHA256())
            self.assertTrue(ou.verify_rsa_sha256(data, raw, pub))
            bad = bytearray(raw)
            bad[-1] ^= 1
            self.assertFalse(ou.verify_rsa_sha256(data, bytes(bad), pub))
            # PKCS#1 v1.5 with SHA-1 is another DigestInfo: refused.
            self.assertFalse(ou.verify_rsa_sha256(data, key().sign(data, padding.PKCS1v15(), hashes.SHA1()), pub))

    def test_public_key_rules(self):
        with self.assertRaisesRegex(ou.UpdateError, '3072'):
            ou.load_public_key(pubkey_text(key('small', 2048)))
        doc = json.loads(pubkey_text(key()))
        with self.assertRaisesRegex(ou.UpdateError, 'key_id'):
            ou.load_public_key(json.dumps(dict(doc, key_id='ffffffffffffffff')))
        with self.assertRaises(ou.UpdateError):
            ou.load_public_key('{"alg": "ed25519", "n": "AA==", "e": "AQAB"}')
        with self.assertRaises(ou.UpdateError):
            ou.load_public_key('not json')
        self.assertEqual(ou.load_public_key('﻿' + pubkey_text(key())).key_id, doc['key_id'])  # BOM is fine

    def test_same_key_file_as_windows(self):
        repo_key = os.path.join(os.path.dirname(LINUX), 'installer', 'update-pubkey.txt')
        if not os.path.isfile(repo_key):
            self.skipTest('no agent/installer/update-pubkey.txt in this checkout')
        with open(repo_key, encoding='utf-8-sig') as f:
            self.assertGreaterEqual(ou.load_public_key(f.read()).n.bit_length(), 3072)


class ManifestTests(unittest.TestCase):
    def manifest(self, **patch):
        m = {'format': 1, 'product': ou.PRODUCT, 'version': '0.1.2', 'package': 'orbit-agent-linux-0.1.2.tar.gz',
             'package_sha256': 'a' * 64, 'package_size': 100, 'min_installer_version': '0.1.0',
             'files': [{'path': p, 'sha256': 'b' * 64} for p in ou.REQUIRED_FILES]}
        m.update(patch)
        return m

    def test_good(self):
        self.assertEqual(len(ou.check_manifest(self.manifest(), '0.1.2', '0.1.1')), 3)

    def test_refused(self):
        req = [{'path': p, 'sha256': 'b' * 64} for p in ou.REQUIRED_FILES]
        for patch, msg in (
            ({'product': 'orbit-agent'}, 'manifest'),                         # a Windows package
            ({'version': '0.1.3'}, 'version'),
            ({'package': 'orbit-agent-0.1.2.zip'}, 'package'),
            ({'package_sha256': 'x'}, 'SHA-256'),
            ({'files': req + [{'path': '../etc/passwd', 'sha256': 'c' * 64}]}, 'unsafe'),
            ({'files': req + [{'path': '/etc/passwd', 'sha256': 'c' * 64}]}, 'unsafe'),
            ({'files': req + [{'path': 'a/../../b', 'sha256': 'c' * 64}]}, 'unsafe'),
            ({'files': req[:2]}, 'misses'),
            ({'files': req + [req[0]]}, 'twice'),
            ({'min_installer_version': '0.9.0'}, 'needs agent 0.9.0'),
        ):
            with self.assertRaisesRegex(ou.UpdateError, msg):
                ou.check_manifest(self.manifest(**patch), '0.1.2', '0.1.1')

    def test_rollback_rules(self):
        now = datetime(2026, 10, 12, 9, 0, 0)
        doc = {'kind': 'rollback', 'product': ou.PRODUCT, 'version': '0.1.0', 'manifest_sha256': 'a' * 64,
               'issued_at': '2026-10-12T08:00:00Z', 'expires_at': '2026-10-15T08:00:00Z'}
        ou.check_rollback(doc, '0.1.0', 'a' * 64, now)
        for patch, msg in (({'product': 'orbit-agent'}, 'not a rollback'), ({'version': '0.1.1'}, 'another version'),
                           ({'manifest_sha256': 'b' * 64}, 'another package'),
                           ({'expires_at': '2026-12-15T08:00:00Z'}, '31 days'),
                           ({'issued_at': '2026-10-01T08:00:00Z', 'expires_at': '2026-10-10T08:00:00Z'}, 'expired'),
                           ({'issued_at': '2026-10-20T08:00:00Z', 'expires_at': '2026-10-25T08:00:00Z'}, 'future')):
            with self.assertRaisesRegex(ou.UpdateError, msg):
                ou.check_rollback(dict(doc, **patch), '0.1.0', 'a' * 64, now)

    def test_versions_and_times(self):
        self.assertEqual(ou.compare_versions('0.10.0', '0.9.9'), 1)
        self.assertIsNone(ou.parse_version('0.1'))
        self.assertEqual(ou.parse_utc('2026-10-12T09:00:00+05:30'), datetime(2026, 10, 12, 3, 30))
        self.assertIsNone(ou.parse_utc('yesterday'))
        self.assertTrue(ou.files_url_ok('/api/agent/files/linux/0.1.2/manifest.json', '0.1.2'))
        for bad in ('/api/agent/files/0.1.2/manifest.json', 'https://evil/x', '/api/agent/files/linux/0.1.2/../x',
                    '/api/agent/files/linux/0.1.3/manifest.json'):
            self.assertFalse(ou.files_url_ok(bad, '0.1.2'), bad)


class ExtractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_extract(self, files, listed=None, extra=None):
        tar = os.path.join(self.tmp, 'p.tar.gz')
        with open(tar, 'wb') as f:
            f.write(make_tar(files, extra))
        listed = files if listed is None else listed
        fmap = {p.lower(): (p, hashlib.sha256(d).hexdigest()) for p, d in listed.items()}
        dest = os.path.join(self.tmp, 'out')
        ou.extract_package(tar, dest, fmap)
        return dest

    def test_good(self):
        dest = self.run_extract({'VERSION': b'0.1.2\n', 'collectors/a.py': b'x'})
        with open(os.path.join(dest, 'collectors', 'a.py'), 'rb') as f:
            self.assertEqual(f.read(), b'x')

    def test_refused(self):
        good = {'VERSION': b'0.1.2\n'}
        link = tarfile.TarInfo('evil')
        link.type, link.linkname = tarfile.SYMTYPE, '/etc/shadow'
        dev = tarfile.TarInfo('dev')
        dev.type = tarfile.CHRTYPE
        cases = (
            (dict(good, extra=b'y'), good, None, 'does not list'),                 # a file the manifest doesn't list
            (good, dict(good, missing=b'z'), None, 'misses'),                      # a listed file is not there
            ({'VERSION': b'evil'}, good, None, 'hash mismatch'),
            (good, good, [link], 'link or special'),
            (good, good, [dev], 'link or special'),
        )
        for files, listed, extra, msg in cases:
            with self.assertRaisesRegex(ou.UpdateError, msg):
                self.run_extract(files, listed, extra)
        trav = tarfile.TarInfo('../escape')
        trav.size = 1
        with self.assertRaisesRegex(ou.UpdateError, 'does not list'):
            self.run_extract(good, dict(good), [trav])
        with open(os.path.join(self.tmp, 'bad.tar.gz'), 'wb') as f:
            f.write(b'not a tarball')
        with self.assertRaisesRegex(ou.UpdateError, 'damaged'):
            ou.extract_package(os.path.join(self.tmp, 'bad.tar.gz'), os.path.join(self.tmp, 'o2'), {})


@unittest.skipUnless(HAVE_CRYPTO, 'needs the cryptography package to sign test packages')
class FlowTests(unittest.TestCase):
    """The whole run against a fake server, with fake commands, in a temp folder (no root, nothing installed)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.prefix = os.path.join(self.tmp, 'opt-orbit')
        self.data = os.path.join(self.tmp, 'var-lib-orbit')
        os.makedirs(self.prefix)
        os.makedirs(self.data)
        for name, text in (('version.txt', '0.1.1'), ('VERSION', '0.1.1\n'), ('install-orbit-linux.sh', '#!/bin/bash\n'),
                           ('orbit-root-ca.crt', 'pinned'), ('update-pubkey.txt', pubkey_text(key()))):
            with open(os.path.join(self.prefix, name), 'w') as f:
                f.write(text)
        with open(os.path.join(self.data, 'installed.json'), 'w') as f:
            json.dump({'device_key': 'KEY-1', 'dashboard': 'https://orbit:8443', 'python': '/usr/bin/python3',
                       'version': '0.1.1', 'platform': 'linux'}, f)
        with open(os.path.join(self.data, 'update-id'), 'w') as f:
            f.write('ab' * 32)
        self.server = FakeServer()
        self.cmds = FakeCommands(self.prefix)
        self.now = datetime(2026, 10, 12, 9, 0, 0)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def updater(self):
        return ou.Updater(prefix=self.prefix, data_dir=self.data, log_file=os.path.join(self.tmp, 'log', 'update.log'),
                          http_factory=self.server.factory, runner=self.cmds, now=lambda: self.now)

    def installed(self):
        with open(os.path.join(self.prefix, 'version.txt')) as f:
            return f.read().strip()

    def state(self):
        with open(os.path.join(self.data, 'update-state.json')) as f:
            return json.load(f)

    def statuses(self):
        return [r['status'] for r in self.server.reports]

    def test_no_update_and_the_check_itself(self):
        self.assertEqual(self.updater().run(), 0)
        method, path = self.server.calls[0]
        self.assertEqual(method, 'GET')
        self.assertIn('platform=linux', path)
        self.assertIn('device_key=KEY-1', path)
        self.assertIn('version=0.1.1', path)
        self.assertEqual(self.server.auth, 'Orbit-Agent ' + 'ab' * 32)
        self.assertEqual(self.server.ca, os.path.join(self.prefix, 'orbit-root-ca.crt'))
        self.assertEqual(self.cmds.ran, [])

    def test_verify_good_install_and_report(self):
        m, blob = package('0.1.2')
        self.server.publish('0.1.2', m, sign(key(), m), blob)
        self.assertEqual(self.updater().run(), 0)
        self.assertEqual(self.installed(), '0.1.2')
        self.assertEqual(self.statuses(), ['started', 'updated'])
        self.assertEqual(self.server.reports[-1]['version'], '0.1.2')
        self.assertEqual(self.cmds.installs(), ['0.1.2'])                 # the package's own installer, --upgrade
        self.assertIn('--upgrade', self.cmds.ran[0])
        self.assertNotIn('pending', self.state())
        self.assertFalse(os.path.exists(os.path.join(self.data, 'update', 'previous')))   # cleaned after success

    def test_verify_only_installs_nothing(self):
        m, blob = package('0.1.2')
        self.server.publish('0.1.2', m, sign(key(), m), blob)
        self.assertEqual(self.updater().run(verify_only=True), 0)
        self.assertEqual(self.installed(), '0.1.1')
        self.assertEqual(self.cmds.ran, [])
        self.assertTrue(os.path.isfile(os.path.join(self.data, 'update', '0.1.2', 'VERSION')))

    def test_reject_bad_signature(self):
        m, blob = package('0.1.2')
        self.server.publish('0.1.2', m, sign(key('attacker'), m), blob)
        self.assertEqual(self.updater().run(), 1)
        self.assertEqual(self.installed(), '0.1.1')
        self.assertEqual(self.cmds.ran, [])                                 # nothing ran
        self.assertEqual(self.statuses(), ['rejected'])
        self.assertIn('signature', self.server.reports[0]['error'])
        self.assertEqual(self.state()['failed_version'], '0.1.2')

    def test_reject_tampered_package(self):
        m, blob = package('0.1.2')
        _m2, other = package('0.1.2', files={'VERSION': b'0.1.2\n', 'install-orbit-linux.sh': b'evil',
                                              'updater/orbit_updater.py': b'u'})
        self.server.publish('0.1.2', m, sign(key(), m), other)
        self.assertEqual(self.updater().run(), 1)
        self.assertEqual(self.statuses(), ['rejected'])
        self.assertEqual(self.cmds.ran, [])

    def test_reject_a_windows_package(self):
        m, blob = package('0.1.2', manifest_patch={'product': 'orbit-agent'})
        self.server.publish('0.1.2', m, sign(key(), m), blob)
        self.assertEqual(self.updater().run(), 1)
        self.assertEqual(self.statuses(), ['rejected'])

    def test_reject_downgrade_without_authorization(self):
        m, blob = package('0.1.0')
        self.server.publish('0.1.0', m, sign(key(), m), blob)
        self.server.offer['kind'] = 'upgrade'                              # an older version offered as an upgrade
        self.assertEqual(self.updater().run(), 0)
        self.assertEqual(self.installed(), '0.1.1')
        self.assertEqual([c for c in self.server.calls if '/files/' in c[1]], [])   # not even downloaded
        self.server.offer['kind'] = 'rollback'                             # a rollback offer without the signed paper
        self.assertEqual(self.updater().run(), 1)
        self.assertEqual(self.statuses(), ['rejected'])
        self.assertEqual(self.cmds.ran, [])

    def rollback_doc(self, manifest, priv=None, **patch):
        doc = {'format': 1, 'kind': 'rollback', 'product': ou.PRODUCT, 'version': '0.1.0',
               'manifest_sha256': hashlib.sha256(manifest).hexdigest(),
               'issued_at': ou.iso(self.now - timedelta(hours=1)), 'expires_at': ou.iso(self.now + timedelta(days=3))}
        doc.update(patch)
        raw = json.dumps(doc).encode()
        return raw, sign(priv or key(), raw)

    def test_signed_rollback_is_installed(self):
        m, blob = package('0.1.0')
        rb, rb_sig = self.rollback_doc(m)
        self.server.publish('0.1.0', m, sign(key(), m), blob, rb, rb_sig)
        self.assertEqual(self.updater().run(), 0)
        self.assertEqual(self.installed(), '0.1.0')
        self.assertEqual(self.statuses(), ['started', 'updated'])

    def test_rollback_authorization_forged_or_expired(self):
        m, blob = package('0.1.0')
        for kwargs in ({'priv': key('attacker')}, {'expires_at': '2026-10-11T00:00:00Z',
                                                   'issued_at': '2026-10-10T00:00:00Z'}):
            self.server.reports = []
            rb, rb_sig = self.rollback_doc(m, **kwargs)
            self.server.publish('0.1.0', m, sign(key(), m), blob, rb, rb_sig)
            state = os.path.join(self.data, 'update-state.json')
            if os.path.exists(state):
                os.unlink(state)
            self.assertEqual(self.updater().run(), 1)
            self.assertEqual(self.statuses(), ['rejected'], kwargs)
        self.assertEqual(self.installed(), '0.1.1')
        self.assertEqual(self.cmds.ran, [])

    def test_rollback_when_the_first_run_fails(self):
        m, blob = package('0.1.2')
        self.server.publish('0.1.2', m, sign(key(), m), blob)
        self.cmds.collector_rc = 1                                          # the new collector crashes
        self.assertEqual(self.updater().run(), 1)
        self.assertEqual(self.cmds.installs(), ['0.1.2', 'previous'])      # new, then the copy of the old one
        self.assertEqual(self.installed(), '0.1.1')
        self.assertEqual(self.statuses(), ['started', 'failed'])
        err = self.server.reports[-1]['error']
        self.assertIn('first run', err)
        self.assertIn('rolled back to 0.1.1', err)
        self.assertEqual(self.server.reports[-1]['version'], '0.1.1')
        st_ = self.state()
        self.assertEqual((st_['failed_version'], st_['failures']), ('0.1.2', 1))
        self.assertNotIn('pending', st_)
        # Tried again only after the wait (15 minutes), not at the next run.
        self.server.reports, self.cmds.ran = [], []
        self.now += timedelta(minutes=5)
        self.assertEqual(self.updater().run(), 0)
        self.assertEqual(self.cmds.ran, [])

    def test_rollback_when_the_installer_fails(self):
        m, blob = package('0.1.2')
        self.server.publish('0.1.2', m, sign(key(), m), blob)
        self.cmds.install_rc['0.1.2'] = 3
        self.assertEqual(self.updater().run(), 1)
        self.assertEqual(self.cmds.installs(), ['0.1.2', 'previous'])
        self.assertIn('exited with 3', self.server.reports[-1]['error'])
        self.assertEqual(self.installed(), '0.1.1')

    def test_wrong_device_key_after_the_update_is_a_failed_first_run(self):
        m, blob = package('0.1.2')
        self.server.publish('0.1.2', m, sign(key(), m), blob)
        self.cmds.inventory = {'error': 'no key'}
        self.assertEqual(self.updater().run(), 1)
        self.assertIn('no inventory', self.server.reports[-1]['error'])
        self.assertEqual(self.installed(), '0.1.1')

    def test_unexpected_download_address_refused(self):
        m, blob = package('0.1.2')
        self.server.publish('0.1.2', m, sign(key(), m), blob)
        self.server.offer['package_url'] = 'https://evil.example/x.tar.gz'
        self.assertEqual(self.updater().run(), 1)
        self.assertEqual([c for c in self.server.calls if '/files/' in c[1]], [])

    def test_busy_server_and_missing_trust(self):
        self.server.check_status = 429
        self.assertEqual(self.updater().run(), 0)
        self.assertIn('server_retry_at', self.state())
        os.unlink(os.path.join(self.prefix, 'update-pubkey.txt'))
        self.server.calls = []
        self.assertEqual(self.updater().run(), 0)                          # no key: off, nothing asked
        self.assertEqual(self.server.calls, [])

    def test_interrupted_install_is_settled_next_time(self):
        m, blob = package('0.1.2')
        self.server.publish('0.1.2', m, sign(key(), m), blob)
        prev = os.path.join(self.data, 'update', 'previous')
        shutil.copytree(self.prefix, prev)
        with open(os.path.join(self.data, 'update-state.json'), 'w') as f:
            json.dump({'pending': {'version': '0.1.2', 'from': '0.1.1', 'started_at': '2026-10-12T07:00:00Z'}}, f)
        self.server.offer = {'update': False, 'reason': 'paused'}
        self.assertEqual(self.updater().run(), 0)
        self.assertEqual(self.cmds.installs(), ['previous'])               # the old agent put back
        self.assertEqual(self.statuses(), ['failed'])
        self.assertIn('interrupted', self.server.reports[0]['error'])


@unittest.skipUnless(HAVE_CRYPTO, 'needs the cryptography package for a test CA')
class TlsTests(unittest.TestCase):
    def test_only_the_pinned_ca_is_trusted(self):
        k = key('ca', 2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Orbit Test Root CA')])
        now = datetime.utcnow()
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key())
                .serial_number(1).not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=30))
                .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True).sign(k, hashes.SHA256()))
        tmp = tempfile.mkdtemp()
        try:
            ca = os.path.join(tmp, 'ca.crt')
            with open(ca, 'wb') as f:
                f.write(cert.public_bytes(serialization.Encoding.PEM))
            h = ou.PinnedHttps('https://orbit:8443', ca, 'Orbit-Agent x')
            self.assertEqual((h.host, h.port), ('orbit', 8443))
            self.assertTrue(h.ctx.check_hostname)
            self.assertEqual(h.ctx.verify_mode, ssl.CERT_REQUIRED)
            cas = h.ctx.get_ca_certs()
            self.assertEqual(len(cas), 1)                                    # no system CA store
            self.assertEqual(dict(x[0] for x in cas[0]['subject'])['commonName'], 'Orbit Test Root CA')
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class PackagingTests(unittest.TestCase):
    def read(self, *parts):
        with open(os.path.join(LINUX, *parts), encoding='utf-8') as f:
            return f.read()

    def test_python36_grammar_and_english(self):
        src = self.read('updater', 'orbit_updater.py')
        ast.parse(src, feature_version=(3, 6))
        self.assertNotRegex(src, r'(?i)\bclaude\b')
        for later in ('dataclass', 'capture_output', ':=', 'fromisoformat', 'TLSVersion'):
            self.assertNotIn(later, src)
        self.assertNotRegex(src, r'\btext=True')
        self.assertNotIn('import requests', src)                        # standard library only

    def test_units(self):
        svc = self.read('systemd', 'orbit-agent-update.service')
        timer = self.read('systemd', 'orbit-agent-update.timer')
        self.assertEqual(set(st.PLACEHOLDER_RE.findall(svc)), {'PYTHON'})
        rendered = st.render_text(svc, {'PYTHON': '/usr/libexec/platform-python'})
        self.assertIn('ExecStart=/usr/libexec/platform-python -I /opt/orbit/updater/orbit_updater.py', rendered)
        self.assertIn('Type=oneshot', svc)
        self.assertRegex(svc, r'(?m)^TimeoutStartSec=90min$')  # install 25 + first run 12 + rollback 25 min
        self.assertRegex(timer, r'(?m)^OnUnitActiveSec=15min$')
        self.assertRegex(timer, r'(?m)^RandomizedDelaySec=5min$')
        self.assertRegex(timer, r'(?m)^OnBootSec=5min$')

    def test_installer_installs_and_removes_the_updater(self):
        sh = self.read('install-orbit-linux.sh')
        self.assertIn('"$SCRIPT_DIR/updater/orbit_updater.py" "$PREFIX/updater/orbit_updater.py"', sh)
        self.assertIn('"$key" "$PREFIX/update-pubkey.txt"', sh)
        self.assertIn('systemctl enable --now orbit-agent-update.timer', sh)
        self.assertIn('systemctl disable --now orbit-agent-update.timer', sh)
        self.assertRegex(sh, r'write_state\n\s+setup_update_timer\n\s+setup_live_service\n\s+self_check')  # after installed.json
        self.assertNotRegex(sh, r'systemctl (re)?start[^\n]*orbit-agent-update\.service')  # never restarts its caller


if __name__ == '__main__':
    unittest.main()
