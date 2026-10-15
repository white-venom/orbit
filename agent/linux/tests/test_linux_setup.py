"""Orbit Linux Setup (agent/linux/orbit-linux-setup.py): the options, where it looks for Orbit, the pinned HTTPS, the
calls to /api/setup/* against a local test HTTPS server, the package checks, the work folder (always deleted: it
holds the Zabbix key) and --quiet.

    python -m unittest discover -s agent/linux/tests -v

The HTTPS tests need test certificates, made here for the run (a test CA, another CA, server certificates for the
name "orbit"), with the "cryptography" package (backend/.venv has it) or the openssl command (any Linux). Without
either they are skipped; everything else runs on any OS with the standard library only.
"""

import ast
import contextlib
import datetime
import hashlib
import importlib.util
import io
import json
import os
import shutil
import socketserver
import ssl
import subprocess
import tarfile
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qsl

HERE = os.path.dirname(os.path.abspath(__file__))
LINUX = os.path.dirname(HERE)
SCRIPT = os.path.join(LINUX, 'orbit-linux-setup.py')


def load_setup():
    spec = importlib.util.spec_from_file_location('orbit_linux_setup', SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


S = load_setup()

CODE = 'K7P4QXM2'
MESH_ID = 'mesh//Ab1$Cd2@Ef3Gh4Ij5Kl6Mn7Op8Qr9St0Uv1Wx2Yz3'
IDENTITY = 'ab' * 32
PSK = 'cd' * 32


@contextlib.contextmanager
def patched(**values):
    """Module attributes of the setup script, set for one test and put back afterwards."""
    old = dict((k, getattr(S, k)) for k in values)
    for k, v in values.items():
        setattr(S, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(S, k, v)


def console(quiet=True, answers=None):
    out = io.StringIO()
    feed = list(answers or [])

    def read(prompt):
        out.write(prompt + '\n')
        if not feed:
            raise EOFError
        return feed.pop(0)

    return S.Console(quiet=quiet, read=read, out=out, err=out), out


def tarball(version='0.1.0', top=None, extra=(), with_script=True):
    """A fake Orbit-Agent-Linux-<version>.tar.gz (the real layout: one folder, install script, bin/ with the key)."""
    top = top or 'Orbit-Agent-Linux-%s' % version
    buf = io.BytesIO()

    def add(name, data=None, mode=0o644, kind=tarfile.REGTYPE, link=''):
        ti = tarfile.TarInfo(name)
        ti.type, ti.mode, ti.linkname = kind, mode, link
        ti.size = len(data) if data is not None else 0
        tar.addfile(ti, io.BytesIO(data) if data is not None else None)

    with tarfile.open(fileobj=buf, mode='w:gz') as tar:
        add(top, mode=0o755, kind=tarfile.DIRTYPE)
        if with_script:
            add(top + '/install-orbit-linux.sh', b'#!/usr/bin/env bash\necho "=== Orbit install finished OK ==="\n',
                0o755)
        add(top + '/VERSION', version.encode() + b'\n')
        add(top + '/bin', mode=0o755, kind=tarfile.DIRTYPE)
        add(top + '/bin/orbit-zabbix.psk', PSK.encode(), 0o600)
        for e in extra:
            add(*e)
    return buf.getvalue()


def setup_info(package):
    return {
        'orbit': {'version': '0.2.7'},
        'code': {'label': 'Linux lab', 'expires_at': '2026-10-06T10:00:00Z', 'uses_left': 4},
        'branches': [
            {'id': 1, 'name': 'Head office', 'code': 'HO',
             'rooms': [{'id': 11, 'name': 'Dealing room', 'code': 'R2'}, {'id': 12, 'name': 'Server room',
                                                                         'code': 'SR'}]},
            {'id': 2, 'name': 'Branch 1', 'code': 'BR1', 'rooms': [{'id': 21, 'name': 'Front', 'code': 'R1'}]},
        ],
        'defaults': {'branch_id': 1, 'room_id': None},
        'consent': {'version': '2026-09-30', 'title': 'Before Orbit is installed on this PC',
                    'sections': [{'title': 'What IT can do on this PC', 'items': ['Connect to this PC to help you.']}],
                    'text': ['Connect to this PC to help you.'], 'agree': 'I have read this, and I agree.'},
        'package': None,
        'mesh_id': MESH_ID,
        'package_linux': {'version': '0.1.0', 'sha256': hashlib.sha256(package).hexdigest(),
                          'size_bytes': len(package), 'filename': 'Orbit-Agent-Linux-0.1.0.tar.gz'},
        'limits': {'alias': 64, 'assigned_user': 120, 'department': 80, 'asset_tag': 64, 'notes': 2000,
                   'consent_name': 120},
    }


# ---------------------------------------------------------------------------------------------- test certificates

def _certs_cryptography(folder):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = datetime.datetime.now(datetime.timezone.utc)

    def name(cn):
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])

    def builder(subject, issuer, public_key):
        return (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer).public_key(public_key)
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=30)))

    def ca(cn):
        key = ec.generate_private_key(ec.SECP256R1())
        cert = (builder(name(cn), name(cn), key.public_key())
                .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
                .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                             data_encipherment=False, key_agreement=False, key_cert_sign=True,
                                             crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                .sign(key, hashes.SHA256()))
        return key, cert

    def leaf(ca_key, ca_cert, dns):
        key = ec.generate_private_key(ec.SECP256R1())
        cert = (builder(name(dns), ca_cert.subject, key.public_key())
                .add_extension(x509.SubjectAlternativeName([x509.DNSName(dns)]), critical=False)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
                .sign(ca_key, hashes.SHA256()))
        return key, cert

    def write(base, key, cert):
        with open(os.path.join(folder, base + '.crt'), 'wb') as f:
            f.write(cert.public_bytes(serialization.Encoding.PEM))
        if key is not None:
            with open(os.path.join(folder, base + '.key'), 'wb') as f:
                f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))

    ca_key, ca_cert = ca('Orbit Test Root CA')
    other_key, other_cert = ca('Some Other CA')
    write('ca', None, ca_cert)
    write('other-ca', None, other_cert)
    write('server', *leaf(ca_key, ca_cert, 'orbit'))
    write('wrong-name', *leaf(ca_key, ca_cert, 'not-orbit'))
    write('foreign', *leaf(other_key, other_cert, 'orbit'))
    return folder


def _certs_openssl(folder):
    def run(*args):
        subprocess.check_call(['openssl'] + list(args), cwd=folder, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL)

    for ca in ('ca', 'other-ca'):
        run('req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes', '-keyout',
            ca + '.key', '-out', ca + '.crt', '-days', '30', '-subj', '/CN=' + ca, '-addext',
            'basicConstraints=critical,CA:TRUE', '-addext', 'keyUsage=critical,keyCertSign,cRLSign')
    for base, ca, dns in (('server', 'ca', 'orbit'), ('wrong-name', 'ca', 'not-orbit'), ('foreign', 'other-ca', 'orbit')):
        with open(os.path.join(folder, base + '.ext'), 'w') as f:
            f.write('subjectAltName=DNS:%s\nbasicConstraints=critical,CA:FALSE\nextendedKeyUsage=serverAuth\n' % dns)
        run('req', '-new', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes', '-keyout',
            base + '.key', '-out', base + '.csr', '-subj', '/CN=' + dns)
        run('x509', '-req', '-in', base + '.csr', '-CA', ca + '.crt', '-CAkey', ca + '.key', '-CAcreateserial',
            '-out', base + '.crt', '-days', '30', '-extfile', base + '.ext')
    return folder


CERTS = None
CERT_DIR = tempfile.mkdtemp(prefix='orbit-linux-setup-certs-')
try:
    CERTS = _certs_cryptography(CERT_DIR)
except ImportError:
    if shutil.which('openssl'):
        try:
            CERTS = _certs_openssl(CERT_DIR)
        except (OSError, subprocess.CalledProcessError):
            CERTS = None
NO_CERTS = 'needs test certificates: the "cryptography" package or the openssl command'


def cert(name):
    return os.path.join(CERT_DIR, name)


def tearDownModule():
    shutil.rmtree(CERT_DIR, ignore_errors=True)


# ---------------------------------------------------------------------------------------------- local Orbit server

class _Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def _send(self, status, data, ctype='application/json', headers=None):
        self.send_response(status)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _json(self, status, obj, headers=None):
        self._send(status, json.dumps(obj).encode(), headers=headers)

    def do_GET(self):
        orbit = self.server.orbit
        path, _, query = self.path.partition('?')
        q = dict(parse_qsl(query))
        orbit.calls.append(('GET', path, q, dict(self.headers)))
        if path == '/api/health':
            return self._json(200, {'status': 'ok', 'version': '0.2.7', 'db': 'ok'})
        if path in ('/api/setup/info', '/api/setup/package'):
            if orbit.limited:
                return self._json(429, {'code': 'too_many_requests', 'detail': 'Too many tries with install codes '
                                        'just now.'}, {'Retry-After': '3600'})
            code = q.get('code') or None
            if code is None and orbit.code_mode == 'old':  # before the switch: code was a required field
                return self._json(422, {'detail': [{'msg': 'Field required', 'loc': ['query', 'code']}]})
            if code is None and orbit.code_mode == 'on':
                return self._json(403, {'code': 'code_required', 'detail': 'This Orbit server asks for an install '
                                        'code. Type the code IT gave you, or ask IT for one.'})
            if code is not None and code != CODE:
                if orbit.code_mode != 'off':
                    return self._json(403, {'code': 'code_unknown', 'detail': 'This install code is not right. '
                                            'Check it, or ask IT for a new code.'})
                code = None  # switch off: a wrong code is ignored
            if path == '/api/setup/info':
                info = dict(orbit.info, code_required=orbit.code_mode != 'off')
                if orbit.code_mode == 'old':
                    del info['code_required']
                if code is None:
                    info['code'] = None
                return self._json(200, info)
            if q.get('os') != 'linux':
                return self._json(422, {'detail': 'os: windows or linux'})
            return self._send(200, orbit.package, 'application/gzip')
        self._json(404, {'detail': 'Not Found'})

    def do_POST(self):
        orbit = self.server.orbit
        body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        orbit.calls.append(('POST', self.path, {}, dict(self.headers)))
        orbit.enrolls.append((json.loads(body.decode()), self.headers.get('Authorization')))
        self._json(orbit.enroll_status, orbit.enroll_answer)


class _Server(HTTPServer):
    def server_bind(self):  # no reverse name lookup (slow on some PCs)
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = '127.0.0.1', self.server_address[1]


class FakeOrbit(object):
    """The Orbit server's /api/health and /api/setup/* on 127.0.0.1 over HTTPS with the given certificate."""

    def __init__(self, base='server', package=None, info=None):
        self.package = package if package is not None else tarball()
        self.info = info or setup_info(self.package)
        self.code_mode = 'on'  # the install code switch: on, off, or 'old' (a server from before the switch)
        self.limited = False
        self.enroll_status = 200
        self.enroll_answer = {'enrollment_id': 1, 'device_id': None, 'state': 'waiting', 'counted': True,
                              'uses_left': 3, 'message': 'Done. This PC appears on the Orbit dashboard under Pending.'}
        self.calls, self.enrolls = [], []
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert(base + '.crt'), cert(base + '.key'))
        self.httpd = _Server(('127.0.0.1', 0), _Handler)
        self.httpd.orbit = self
        self.httpd.socket = ctx.wrap_socket(self.httpd.socket, server_side=True)
        self.server = S.Server('127.0.0.1', self.httpd.server_address[1])
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={'poll_interval': 0.05})
        self.thread.daemon = True
        self.thread.start()

    def paths(self):
        return [c[1] for c in self.calls]

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def context():
    return S.load_context(cert('ca.crt'))


# ---------------------------------------------------------------------------------------------- tests

class ArgumentTests(unittest.TestCase):
    def test_options(self):
        o = S.parse_args(['--server', '192.168.5.67', '--code', 'k7p-4qx-m2', '--branch', 'HO', '--room', 'R2',
                          '--alias', 'Build box', '--user', 'Neha', '--department', 'IT', '--asset-tag', 'AT-1',
                          '--notes', 'rack 2', '--agree-name', 'Neha', '--quiet', '--dry-run', '--ca', 'ca.crt'])
        self.assertEqual((o.server, o.code, o.branch, o.room, o.alias), ('192.168.5.67', 'k7p-4qx-m2', 'HO', 'R2',
                                                                         'Build box'))
        self.assertEqual((o.assigned_user, o.department, o.asset_tag, o.notes, o.agree_name, o.ca),
                         ('Neha', 'IT', 'AT-1', 'rack 2', 'Neha', 'ca.crt'))
        self.assertTrue(o.quiet and o.dry_run)
        d = S.parse_args([])
        self.assertFalse(d.quiet or d.dry_run)
        self.assertIsNone(d.code)

    def test_quiet_needs_its_options_before_anything_else(self):
        # --code only when the Orbit server asks for one (known after the first call; see PinnedHttpsTests).
        self.assertEqual(S.quiet_missing(S.parse_args(['--quiet'])), ['--branch', '--room', '--agree-name'])
        full = ['--quiet', '--branch', 'HO', '--room', 'R2', '--agree-name', 'Neha']
        self.assertEqual(S.quiet_missing(S.parse_args(full)), [])
        con, out = console()
        with patched(is_root=lambda: (_ for _ in ()).throw(AssertionError('root checked before the options'))):
            self.assertEqual(S.main(['--quiet', '--code', CODE, '--agree-name', ' '], con), S.EXIT_BAD_ARGS)
        self.assertIn('--quiet needs --branch, --room, --agree-name', out.getvalue())

    def test_refuses_without_root(self):
        con, out = console()
        with patched(is_root=lambda: False):
            self.assertEqual(S.main(['--quiet', '--code', CODE, '--branch', 'HO', '--room', 'R2', '--agree-name',
                                     'Neha'], con), S.EXIT_NOT_ROOT)
        self.assertIn('Run Orbit Linux Setup as root:  sudo python3', out.getvalue())

    def test_server_addresses(self):
        self.assertEqual(S.parse_server('192.168.5.67'), ('192.168.5.67', 8443))
        self.assertEqual(S.parse_server('orbit:9443'), ('orbit', 9443))
        self.assertEqual(S.parse_server(' https://10.1.2.3:8443/get '), ('10.1.2.3', 8443))
        for bad, words in (('10.1.2.3:80', '8443'), ('10.1.2.3:x', 'number'), ('orbit server', 'not an address'),
                           ('', 'for example')):
            with self.assertRaises(S.SetupError) as e:
                S.parse_server(bad)
            self.assertIn(words, e.exception.message)
            self.assertEqual(e.exception.exit_code, S.EXIT_BAD_ARGS)

    def test_install_codes(self):
        self.assertEqual(S.normalize_code('k7p-4qx-m2'), 'K7P4QXM2')
        self.assertEqual(S.normalize_code(' K7P 4QX M2 '), 'K7P4QXM2')
        self.assertEqual(S.normalize_code('O1L-ABC-DE'), '011ABCDE')  # O reads as 0, I and L as 1
        self.assertIsNone(S.normalize_code('K7P-4QX'))
        self.assertIsNone(S.normalize_code('K7P-4QX-MU'))  # U is not in the alphabet
        self.assertEqual(S.mask_code('K7P4QXM2'), 'K7P-***')
        self.assertEqual(S.format_code('K7P4QXM2'), 'K7P-4QX-M2')

    def test_places_by_id_code_or_name(self):
        rooms = setup_info(b'x')['branches'][0]['rooms']
        self.assertEqual(S.match_place(rooms, '12')['code'], 'SR')
        self.assertEqual(S.match_place(rooms, 'r2')['id'], 11)
        self.assertEqual(S.match_place(rooms, 'server ROOM')['id'], 12)
        self.assertIsNone(S.match_place(rooms, 'Kitchen'))
        con, _ = console()
        with self.assertRaises(S.SetupError) as e:
            S.choose_place(con, 'room', rooms, 'Kitchen', None)
        self.assertIn('Dealing room (R2)', e.exception.message)

    def test_text_fields(self):
        self.assertIsNone(S.clean_text('   ', 'department', 80))
        self.assertEqual(S.clean_text(' IT ', 'department', 80), 'IT')
        with self.assertRaises(S.SetupError):
            S.clean_text('a\x07b', 'alias', 64)
        with self.assertRaises(S.SetupError):
            S.clean_text('x' * 65, 'alias', 64)
        self.assertEqual(S.clean_text('line 1\nline 2', 'notes', 2000, multiline=True), 'line 1\nline 2')

    def test_waits_and_times(self):
        self.assertEqual(S.human_wait(3600), 'an hour')
        self.assertEqual(S.human_wait(300), '5 minutes')
        self.assertEqual(S.human_wait(30), '30 seconds')
        self.assertRegex(S.local_time('2026-10-06T10:00:00Z'), r'^\d\d [A-Z][a-z]{2} 2026 \d\d:\d\d$')


class DiscoveryTests(unittest.TestCase):
    def resolver(self, table):
        return lambda host: table.get(host, [])

    def test_order_name_then_own_network_first(self):
        import ipaddress
        nets = [ipaddress.IPv4Network('192.168.72.0/24')]
        c = S.candidates(None, nets, self.resolver({'orbit': ['10.9.9.9']}))
        self.assertEqual([s.display for s in c], ['10.9.9.9:8443', '192.168.72.67:8443', '192.168.5.67:8443'])
        c = S.candidates(None, [], self.resolver({}))
        self.assertEqual([s.ip for s in c], ['192.168.5.67', '192.168.72.67'])

    def test_name_not_used_for_loopback_and_no_duplicates(self):
        c = S.candidates(None, [], self.resolver({'orbit': ['127.0.1.1']}))
        self.assertEqual([s.ip for s in c], ['192.168.5.67', '192.168.72.67'])
        c = S.candidates(None, [], self.resolver({'orbit': ['192.168.5.67']}))
        self.assertEqual([(s.ip, s.label) for s in c], [('192.168.5.67', 'orbit'), ('192.168.72.67', '192.168.72.67')])

    def test_server_option_is_the_only_one_tried(self):
        c = S.candidates('orbit-test:9443', [], self.resolver({'orbit-test': ['10.0.0.5']}))
        self.assertEqual([s.display for s in c], ['10.0.0.5:9443'])
        self.assertTrue(c[0].alt)
        with self.assertRaises(S.SetupError) as e:
            S.candidates('nowhere', [], self.resolver({}))
        self.assertIn("'nowhere' is not known", e.exception.message)


class CaTests(unittest.TestCase):
    def test_repo_copy_has_the_placeholder_and_asks_for_ca(self):
        with open(SCRIPT, encoding='utf-8') as f:
            src = f.read()
        self.assertEqual(src.count('{{ORBIT_ROOT_CA}}'), 1)
        with self.assertRaises(S.SetupError) as e:
            S.ca_text()
        self.assertIn('--ca FILE', e.exception.message)

    def test_ca_must_be_one_certificate_without_a_key(self):
        pem = '-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----'
        folder = tempfile.mkdtemp()
        try:
            for name, text, words in (('key.pem', pem + '\n-----BEGIN PRIVATE KEY-----\nAA\n-----END PRIVATE KEY-----',
                                       'private key'), ('two.pem', pem + '\n' + pem, 'exactly one'),
                                      ('none.pem', 'hello', 'not a PEM certificate')):
                p = os.path.join(folder, name)
                with open(p, 'w') as f:
                    f.write(text)
                with self.assertRaises(S.SetupError) as e:
                    S.ca_text(p)
                self.assertIn(words, e.exception.message)
            with patched(ORBIT_ROOT_CA=pem):
                self.assertEqual(S.ca_text(), pem + '\n')  # what the publish step fills in
        finally:
            shutil.rmtree(folder)

    def test_python36_grammar_and_no_secrets(self):
        with open(SCRIPT, encoding='utf-8') as f:
            src = f.read()
        tree = ast.parse(src, feature_version=(3, 6))
        # No f-strings: on Python 3.5 the script must get as far as its "needs Python 3.6" message.
        self.assertFalse([n for n in ast.walk(tree) if isinstance(n, ast.JoinedStr)])
        for newer in ('capture_output', 'text=True', ':=', 'dataclass', 'fromisoformat'):
            self.assertNotIn(newer, src)
        self.assertNotRegex(src, r'-----BEGIN [A-Z ]*PRIVATE KEY-----')
        self.assertNotRegex(src, r'(?<![0-9a-fA-F])[0-9a-fA-F]{64}(?![0-9a-fA-F])')  # no PSK-like hex
        self.assertTrue(all(ord(ch) < 128 for ch in src))


class UnpackTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.tar = os.path.join(self.dir, 'p.tar.gz')
        self.dest = os.path.join(self.dir, 'pkg')

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, data):
        with open(self.tar, 'wb') as f:
            f.write(data)

    def test_good_package(self):
        self.write(tarball())
        self.assertEqual(S.unpack(self.tar, self.dest, 'Orbit-Agent-Linux-0.1.0'), 3)
        self.assertTrue(os.path.isfile(os.path.join(self.dest, 'Orbit-Agent-Linux-0.1.0', 'install-orbit-linux.sh')))

    def test_unsafe_packages_write_nothing(self):
        cases = [
            tarball(extra=[('Orbit-Agent-Linux-0.1.0/bin/link', None, 0o777, tarfile.SYMTYPE, '/etc/shadow')]),
            tarball(extra=[('Orbit-Agent-Linux-0.1.0/../evil.sh', b'x')]),
            tarball(extra=[('/etc/cron.d/evil', b'x')]),
            tarball(extra=[('Orbit-Agent-Linux-0.1.0/dev', None, 0o600, tarfile.CHRTYPE)]),
            tarball(extra=[('Orbit-Agent-Linux-0.1.0/VERSION', b'again')]),
            tarball(top='Something-Else'),
        ]
        for data in cases:
            self.write(data)
            with self.assertRaises(S.SetupError) as e:
                S.unpack(self.tar, self.dest, 'Orbit-Agent-Linux-0.1.0')
            self.assertEqual(e.exception.exit_code, S.EXIT_INSTALL_FAILED)
            self.assertIn('not safe to unpack', e.exception.message)
            self.assertFalse(os.path.exists(self.dest))

    def test_not_an_installer(self):
        self.write(tarball(with_script=False))
        with self.assertRaises(S.SetupError) as e:
            S.unpack(self.tar, self.dest, 'Orbit-Agent-Linux-0.1.0')
        self.assertIn('not an Orbit Linux installer', e.exception.message)
        self.write(b'not a tarball at all')
        with self.assertRaises(S.SetupError) as e:
            S.unpack(self.tar, self.dest, 'Orbit-Agent-Linux-0.1.0')
        self.assertIn('not a valid archive', e.exception.message)

    def test_package_description_is_checked(self):
        info = setup_info(b'pkg')
        self.assertEqual(S.linux_package(info)['filename'], 'Orbit-Agent-Linux-0.1.0.tar.gz')
        for change, words in (({'package_linux': None}, 'no Linux installer yet'),
                              ({'package_linux': dict(info['package_linux'], filename='evil.tar.gz')},
                               "doesn't understand"),
                              ({'package_linux': dict(info['package_linux'], sha256='zz')}, "doesn't understand")):
            with self.assertRaises(S.SetupError) as e:
                S.linux_package(dict(info, **change))
            self.assertIn(words, e.exception.message)
        old = dict(info)
        del old['package_linux']
        with self.assertRaises(S.SetupError) as e:
            S.linux_package(old)
        self.assertIn('Ask IT to update Orbit', e.exception.message)


class WorkFolderTests(unittest.TestCase):
    """The work folder holds the Zabbix key: it is deleted whatever happens."""

    def test_deleted_when_the_download_fails(self):
        base = tempfile.mkdtemp()
        try:
            def broken(*args):
                raise S.SetupError('The download is damaged.', S.EXIT_INSTALL_FAILED)

            con, _ = console()
            pkg = S.linux_package(setup_info(b'pkg'))
            with patched(WORK_BASE=base, download_package=broken):
                with self.assertRaises(S.SetupError):
                    S.install(S.Server('127.0.0.1'), None, CODE, pkg, None, con, S.Log())
            self.assertEqual(os.listdir(base), [])
        finally:
            shutil.rmtree(base, ignore_errors=True)


@unittest.skipIf(CERTS is None, NO_CERTS)
class PinnedHttpsTests(unittest.TestCase):
    def test_finds_orbit_with_the_right_ca_and_name(self):
        orbit = FakeOrbit()
        try:
            found, version, tries, tls_bad = S.find_orbit([orbit.server], context())
            self.assertIs(found, orbit.server)
            self.assertEqual(version, '0.2.7')
            self.assertIsNone(tls_bad)
            headers = orbit.calls[0][3]
            self.assertEqual(headers.get('Host'), 'orbit:%d' % orbit.server.port)
            self.assertTrue(headers.get('User-Agent', '').startswith('OrbitLinuxSetup/'))
        finally:
            orbit.close()

    def test_refuses_another_ca_or_another_name(self):
        for base in ('foreign', 'wrong-name'):
            orbit = FakeOrbit(base)
            try:
                found, _, tries, tls_bad = S.find_orbit([orbit.server], context())
                self.assertIsNone(found, base)
                self.assertEqual(tls_bad, orbit.server.display, base)
                self.assertIn('certificate is not the Orbit one', tries[0])
                self.assertEqual(orbit.calls, [])  # nothing was sent to it
            finally:
                orbit.close()
        # The other way round: Setup that pins another CA doesn't trust the real server either.
        orbit = FakeOrbit()
        try:
            found, _, _, tls_bad = S.find_orbit([orbit.server], S.load_context(cert('other-ca.crt')))
            self.assertIsNone(found)
            self.assertIsNotNone(tls_bad)
        finally:
            orbit.close()

    def test_nothing_answers(self):
        free = S.Server('127.0.0.1', 1)  # port 1: nothing listens there
        found, _, tries, tls_bad = S.find_orbit([free], context(), timeout=2)
        self.assertIsNone(found)
        self.assertIsNone(tls_bad)
        self.assertIn('127.0.0.1:1', tries[0])

    def test_info_and_its_errors(self):
        orbit = FakeOrbit()
        try:
            info = S.get_info(orbit.server, context(), CODE)
            self.assertEqual(info['code']['label'], 'Linux lab')
            with self.assertRaises(S.SetupError) as e:
                S.get_info(orbit.server, context(), 'ZZZZZZZZ')
            self.assertEqual((e.exception.exit_code, e.exception.code), (S.EXIT_CODE_REFUSED, 'code_unknown'))
            self.assertIn('This install code is not right', e.exception.message)
            orbit.limited = True
            with self.assertRaises(S.SetupError) as e:
                S.get_info(orbit.server, context(), CODE)
            self.assertIn('Try again in about an hour', e.exception.message)
        finally:
            orbit.close()

    def run_setup(self, orbit, argv, answers=None, installer_rc=0):
        """main() against the local server as root, with a fake install-orbit-linux.sh (it writes installed.json and
        the update identity like the real one). Returns (exit code, output, what the installer saw, work base)."""
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        work = os.path.join(tmp, 'work')
        os.mkdir(work)
        seen = {}

        def fake_installer(script, server, con, log, mesh_id=None):
            top = os.path.dirname(script)
            seen['server'] = server.ip
            seen['mesh_id'] = mesh_id
            seen['psk_in_package'] = os.path.isfile(os.path.join(top, 'bin', 'orbit-zabbix.psk'))
            seen['work_folders'] = os.listdir(work)
            with open(S.STATE_FILE, 'w') as f:
                json.dump({'device_key': 'LNX-KEY-0001', 'hostname': 'lab-lnx', 'version': '0.1.0'}, f)
            with open(S.UPDATE_ID_FILE, 'w') as f:
                f.write(IDENTITY + '\n')
            if installer_rc:
                return installer_rc, False, 'Zabbix Agent 2 is still missing after the package install', False
            return 0, True, None, False

        con, out = console(quiet='--quiet' in argv, answers=answers)
        with patched(is_root=lambda: True, candidates=lambda *a, **k: [orbit.server], run_installer=fake_installer,
                     WORK_BASE=work, STATE_FILE=os.path.join(tmp, 'installed.json'),
                     UPDATE_ID_FILE=os.path.join(tmp, 'update-id'), LOG_FILE=os.path.join(tmp, 'setup.log'),
                     LOCK_FILE=os.path.join(tmp, 'setup.lock'), short_hostname=lambda: 'lab-lnx'):
            code = S.main(['--ca', cert('ca.crt')] + argv, con)
            seen['log'] = None  # a dry run writes no log
            if os.path.exists(S.LOG_FILE):
                with open(S.LOG_FILE, encoding='utf-8') as f:
                    seen['log'] = f.read()
        seen['work_left'] = os.listdir(work)
        return code, out.getvalue(), seen

    QUIET = ['--quiet', '--code', 'k7p-4qx-m2', '--branch', 'HO', '--room', 'Dealing room', '--agree-name',
             'Neha Verma', '--user', 'Neha Verma']

    def test_quiet_install_end_to_end(self):
        orbit = FakeOrbit()
        try:
            code, out, seen = self.run_setup(orbit, self.QUIET)
            self.assertEqual(code, S.EXIT_OK, out)
            self.assertIn('This PC now waits on Pending in Orbit; IT approves it there.', out)
            self.assertEqual(orbit.paths(), ['/api/health', '/api/setup/info', '/api/setup/package', '/api/setup/enroll'])
            self.assertEqual(orbit.calls[2][2].get('os'), 'linux')
            self.assertTrue(seen['psk_in_package'])
            self.assertEqual(seen['server'], '127.0.0.1')
            self.assertEqual(seen['mesh_id'], MESH_ID)  # install-orbit-linux.sh --mesh-id <the server's group>
            self.assertNotIn('no MeshCentral device group', out)
            self.assertEqual(seen['work_left'], [])  # the folder with the key is gone
            body, auth = orbit.enrolls[0]
            self.assertEqual(auth, 'Orbit-Agent ' + IDENTITY)
            self.assertEqual((body['code'], body['device_key'], body['hostname'], body['alias']),
                             (CODE, 'LNX-KEY-0001', 'lab-lnx', 'lab-lnx'))
            self.assertEqual((body['branch_id'], body['room_id'], body['assigned_user'], body['department']),
                             (1, 11, 'Neha Verma', None))
            self.assertEqual(body['consent'], {'accepted': True, 'name': 'Neha Verma', 'version': '2026-09-30'})
            # For the server's access history: the installed agent's version and Setup's own.
            self.assertEqual((body['agent_version'], body['setup_version']), ('0.1.0', S.SETUP_VERSION))
            # The log keeps the code masked and never the identity.
            self.assertIn('K7P-***', seen['log'])
            self.assertNotIn(CODE, seen['log'])
            self.assertNotIn(IDENTITY, seen['log'])
        finally:
            orbit.close()

    def test_interactive_menus_and_consent(self):
        orbit = FakeOrbit()
        try:
            answers = ['wrong', 'ZZZ-ZZZ-ZZ', 'k7p 4qx m2',  # a typo, a wrong code, then the right one
                       '',  # branch: Enter keeps the suggested one (Head office)
                       '2',  # room: Server room
                       'Build server', '', 'IT',  # name, user (empty), department
                       'Neha Verma',  # agrees
                       'y']
            code, out, _ = self.run_setup(orbit, [], answers)
            self.assertEqual(code, S.EXIT_OK, out)
            self.assertIn('1) Head office (HO)   (suggested)', out)
            self.assertIn('2) Server room (SR)', out)
            self.assertIn('What IT can do on this PC:', out)
            self.assertIn('This install code is not right', out)
            body, _ = orbit.enrolls[0]
            self.assertEqual((body['room_id'], body['alias'], body['assigned_user'], body['department']),
                             (12, 'Build server', None, 'IT'))
        finally:
            orbit.close()

    def test_no_consent_installs_nothing(self):
        orbit = FakeOrbit()
        try:
            code, out, seen = self.run_setup(orbit, [], [CODE, '1', '1', '', '', '', ''])
            self.assertEqual(code, S.EXIT_FAILED)
            self.assertIn('the permissions were not accepted. Nothing was installed.', out)
            self.assertNotIn('/api/setup/package', orbit.paths())
        finally:
            orbit.close()

    def test_sha256_mismatch_is_refused_and_the_folder_deleted(self):
        orbit = FakeOrbit(info=setup_info(tarball()))
        orbit.package = tarball(extra=[('Orbit-Agent-Linux-0.1.0/extra.txt', b'changed')])
        orbit.info['package_linux']['size_bytes'] = len(orbit.package)  # same size, other bytes
        try:
            code, out, seen = self.run_setup(orbit, self.QUIET)
            self.assertEqual(code, S.EXIT_INSTALL_FAILED)
            self.assertIn('The download is damaged', out)
            self.assertNotIn('server', seen)  # the installer never ran
            self.assertEqual(seen['work_left'], [])
            self.assertEqual(orbit.enrolls, [])
        finally:
            orbit.close()

    def test_failed_install_sends_nothing_and_deletes_the_folder(self):
        orbit = FakeOrbit()
        try:
            code, out, seen = self.run_setup(orbit, self.QUIET, installer_rc=1)
            self.assertEqual(code, S.EXIT_INSTALL_FAILED)
            self.assertIn('Orbit could not be installed: Zabbix Agent 2 is still missing', out)
            self.assertEqual(seen['work_left'], [])
            self.assertEqual(orbit.enrolls, [])
        finally:
            orbit.close()

    def test_enroll_refused(self):
        orbit = FakeOrbit()
        orbit.enroll_status = 403
        orbit.enroll_answer = {'code': 'agent_identity_mismatch', 'detail': "This PC's Orbit identity does not match "
                               'the one Orbit already has for it.'}
        try:
            code, out, _ = self.run_setup(orbit, self.QUIET)
            self.assertEqual(code, S.EXIT_ENROLL_FAILED)
            self.assertIn("Orbit is installed, but this computer's details could not be sent: This PC's Orbit "
                          'identity does not match', out)
        finally:
            orbit.close()

    def test_dry_run_changes_nothing(self):
        orbit = FakeOrbit()
        try:
            code, out, seen = self.run_setup(orbit, ['--dry-run'] + self.QUIET)
            self.assertEqual(code, S.EXIT_OK, out)
            self.assertIn('Dry run: nothing was downloaded, installed or sent.', out)
            self.assertIn('--mesh-id ' + MESH_ID, out)
            self.assertEqual(orbit.paths(), ['/api/health', '/api/setup/info'])
            self.assertIsNone(seen['log'])
            self.assertEqual(seen['work_left'], [])
        finally:
            orbit.close()

    def test_no_mesh_group_warns_and_passes_no_id(self):
        orbit = FakeOrbit()
        orbit.info['mesh_id'] = None
        try:
            code, out, seen = self.run_setup(orbit, self.QUIET)
            self.assertEqual(code, S.EXIT_OK, out)
            self.assertIn('no MeshCentral device group', out)
            self.assertIsNone(seen['mesh_id'])
            code, out, _ = self.run_setup(orbit, ['--dry-run'] + self.QUIET)
            self.assertIn('no --mesh-id', out)
        finally:
            orbit.close()

    def test_odd_mesh_id_is_not_passed_to_the_installer(self):
        for bad in ('--evil', 'a b', 'x;rm -rf /', 5, ''):
            self.assertIsNone(S.mesh_id_of({'mesh_id': bad}), bad)
        self.assertEqual(S.mesh_id_of({'mesh_id': MESH_ID}), MESH_ID)

    def test_wrong_branch_in_quiet_mode(self):
        orbit = FakeOrbit()
        try:
            argv = list(self.QUIET)
            argv[argv.index('HO')] = 'Mars'
            code, out, _ = self.run_setup(orbit, argv)
            self.assertEqual(code, S.EXIT_BAD_ARGS)
            self.assertIn("The branch 'Mars' is not offered here", out)
        finally:
            orbit.close()

    NO_CODE = ['--quiet', '--branch', 'HO', '--room', 'R2', '--agree-name', 'Neha Verma']

    def test_code_switch_off_asks_no_code(self):
        orbit = FakeOrbit()
        orbit.code_mode = 'off'
        try:
            code, out, seen = self.run_setup(orbit, self.NO_CODE)
            self.assertEqual(code, S.EXIT_OK, out)
            self.assertNotIn('Install code', out)
            self.assertEqual(orbit.paths(), ['/api/health', '/api/setup/info', '/api/setup/package', '/api/setup/enroll'])
            self.assertEqual(orbit.calls[1][2], {})  # info asked without a code
            self.assertEqual(orbit.calls[2][2], {'os': 'linux'})  # the package too
            body, auth = orbit.enrolls[0]
            self.assertNotIn('code', body)
            self.assertEqual(auth, 'Orbit-Agent ' + IDENTITY)
            self.assertEqual(seen['work_left'], [])
            # Interactive: no code question either.
            orbit.calls, orbit.enrolls = [], []
            code, out, _ = self.run_setup(orbit, [], ['', '1', '', '', '', 'Neha Verma', 'y'])
            self.assertEqual(code, S.EXIT_OK, out)
            self.assertNotIn('Install code from IT', out)
        finally:
            orbit.close()

    def test_code_switch_on_quiet_without_code(self):
        orbit = FakeOrbit()
        try:
            code, out, _ = self.run_setup(orbit, self.NO_CODE)
            self.assertEqual(code, S.EXIT_BAD_ARGS)
            self.assertIn('This Orbit server asks for an install code: add --code', out)
            self.assertEqual(orbit.paths(), ['/api/health', '/api/setup/info'])
        finally:
            orbit.close()

    def test_server_from_before_the_switch_gets_the_code(self):
        orbit = FakeOrbit()
        orbit.code_mode = 'old'  # no code_required field; info without a code is a 422
        try:
            answers = [CODE, '', '1', '', '', '', 'Neha Verma', 'y']
            code, out, _ = self.run_setup(orbit, [], answers)
            self.assertEqual(code, S.EXIT_OK, out)
            self.assertIn('Install code from IT', out)
            self.assertEqual(orbit.enrolls[0][0]['code'], CODE)
        finally:
            orbit.close()

    def test_code_required_missing_means_required(self):
        self.assertTrue(S.code_required({}))
        self.assertTrue(S.code_required({'code_required': True}))
        self.assertFalse(S.code_required({'code_required': False}))


if __name__ == '__main__':
    unittest.main()
