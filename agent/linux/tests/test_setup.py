# -*- coding: utf-8 -*-
"""Unit tests of the installer helper (agent/linux/orbit_setup.py) and of the files the installer renders
(zabbix_agent2.conf, the UserParameters, the systemd units). Run from any OS:
    python -m unittest discover -s agent/linux/tests -v
"""

import contextlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
import ipaddress

HERE = os.path.dirname(os.path.abspath(__file__))
LINUX = os.path.dirname(HERE)
REPO = os.path.dirname(os.path.dirname(LINUX))
sys.path.insert(0, LINUX)

import orbit_setup as st  # noqa: E402


def read(*parts):
    with open(os.path.join(*parts), encoding='utf-8') as f:
        return f.read()


def run_main(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        try:
            rc = st.main(['orbit_setup.py'] + list(args))
        except SystemExit as e:
            rc = e.code
    return rc, out.getvalue()


class HostsTests(unittest.TestCase):
    BASE = '127.0.0.1\tlocalhost\n127.0.1.1\tbr1-r2-pc05\n\n# IPv6\n::1\tip6-localhost ip6-loopback\n'

    def test_add_replace_remove(self):
        one = st.hosts_lines(self.BASE, '192.168.5.67')
        self.assertTrue(one.startswith(self.BASE.rstrip('\n')))
        self.assertEqual(one.count('# orbit-agent'), 1)
        self.assertIn('192.168.5.67\torbit mesh.orbit zabbix.orbit n8n.orbit\t# orbit-agent', one)
        self.assertEqual(st.hosts_lines(one, '192.168.5.67'), one)                      # idempotent
        moved = st.hosts_lines(one, '192.168.72.67')
        self.assertNotIn('192.168.5.67', moved)
        self.assertEqual(moved.count('# orbit-agent'), 1)
        self.assertEqual(st.hosts_lines(moved, None), self.BASE.rstrip('\n') + '\n')

    def test_old_hand_made_lines(self):
        text = self.BASE + '192.168.5.67  orbit mesh.orbit\n192.168.5.10 fileserver orbit\n'
        out = st.hosts_lines(text, '192.168.5.67')
        self.assertNotIn('192.168.5.67  orbit mesh.orbit\n', out)   # only Orbit names: replaced
        self.assertIn('192.168.5.10 fileserver orbit', out)        # mixed line: left alone

    def test_file_through_main(self):
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, 'hosts')
            with open(p, 'w') as f:
                f.write(self.BASE)
            self.assertEqual(run_main('hosts', '--set', '192.168.72.67', '--file', p, '--dry-run'), (0, 'would change\n'))
            self.assertEqual(read(p), self.BASE)
            self.assertEqual(run_main('hosts', '--set', '192.168.72.67', '--file', p), (0, 'changed\n'))
            self.assertEqual(run_main('hosts', '--set', '192.168.72.67', '--file', p), (0, 'unchanged\n'))
            self.assertEqual(run_main('hosts', '--remove', '--file', p), (0, 'changed\n'))
            self.assertEqual(read(p), self.BASE)
            self.assertEqual(run_main('hosts', '--set', 'orbit.example', '--file', p)[0], 1)   # IPs only
        finally:
            shutil.rmtree(d)


class RenderTests(unittest.TestCase):
    VALUES = {'SERVER_ACTIVE': 'orbit:10051', 'HOSTNAME': 'br1-r2-pc05',
              'HOST_METADATA': 'orbit;linux;pc;key=03FF0210-04E0-0506-9E06-850700080009',
              'HOST_INTERFACE': '192.168.5.70', 'DATA_DIR': '/var/lib/orbit',
              'TLS_SETTINGS': '### Encryption\nTLSConnect=psk\nTLSAccept=psk\nTLSPSKIdentity=orbit-agents\n'
                              'TLSPSKFile=/etc/zabbix/orbit-zabbix.psk',
              'PLUGINS_INCLUDE': 'Include=/etc/zabbix/zabbix_agent2.d/plugins.d/*.conf'}

    def conf(self, **over):
        v = dict(self.VALUES)
        v.update(over)
        return st.render_text(read(LINUX, 'zabbix', 'zabbix_agent2.conf.template'), v, {'HOST_INTERFACE'})

    def test_basic(self):
        self.assertEqual(st.render_text('a={{A}}\nb={{B}}\n', {'A': '1', 'B': 'x;y=z'}), 'a=1\nb=x;y=z\n')
        self.assertEqual(st.render_text('X={{X}}\n', {'X': ''}, {'X'}), '# X= (not detected by the installer)\n')
        with self.assertRaises(ValueError):
            st.render_text('a={{A}} {{NOPE}}\n', {'A': '1'})

    def test_agent_conf(self):
        c = self.conf()
        self.assertNotIn('{{', c)
        lines = [l for l in c.splitlines() if l and not l.startswith('#')]
        self.assertIn('Server=', lines)                          # passive checks off, no listening port
        self.assertIn('ServerActive=orbit:10051', lines)
        self.assertIn('Hostname=br1-r2-pc05', lines)
        self.assertIn('HostMetadata=orbit;linux;pc;key=03FF0210-04E0-0506-9E06-850700080009', lines)
        self.assertIn('HostInterface=192.168.5.70', lines)
        self.assertIn('TLSPSKFile=/etc/zabbix/orbit-zabbix.psk', lines)
        self.assertIn('PersistentBufferFile=/var/lib/orbit/agent/zabbix_agent2.buffer.db', lines)
        self.assertNotIn('HostnameItem', c.replace('# ', ''))
        self.assertIn('Orbit-Linux-Agent-Config', c)             # the installer's marker
        rules = [l for l in lines if l.startswith(('AllowKey=', 'DenyKey='))]
        self.assertEqual(rules[0], 'DenyKey=system.run[*]')
        self.assertEqual(rules[-1], 'DenyKey=*')
        allowed = [r.split('=', 1)[1] for r in rules if r.startswith('AllowKey=')]
        self.assertIn('orbit.*', allowed)
        for bad in ('vfs.file', 'system.run', 'proc.', 'web.page', 'vfs.dir', 'system.hw', 'system.sw.', 'log', 'eventlog'):
            self.assertFalse(any(a.startswith(bad) for a in allowed), bad)
        self.assertFalse(any(l.startswith('Include=./') for l in lines))

    def test_agent_conf_without_interface_and_psk(self):
        c = self.conf(HOST_INTERFACE='', TLS_SETTINGS='# TLS: off.')
        self.assertIn('# HostInterface= (not detected by the installer)', c)
        self.assertNotRegex(c, r'(?m)^HostInterface=')
        self.assertNotRegex(c, r'(?m)^TLS')

    def test_same_settings_as_windows(self):
        """The Linux template keeps the Windows hardening (Server empty, allow-list, persistent buffer, Timeout)."""
        win = read(REPO, 'agent', 'zabbix', 'zabbix_agent2.conf.template')
        lin = read(LINUX, 'zabbix', 'zabbix_agent2.conf.template')
        for setting in ('Server=', 'RefreshActiveChecks=60', 'BufferSend=5', 'BufferSize=1000',
                        'EnablePersistentBuffer=1', 'PersistentBufferPeriod=24h', 'DenyKey=system.run[*]',
                        'AllowKey=orbit.*', 'AllowKey=orbit.*[*]', 'DenyKey=*'):
            self.assertRegex(win, r'(?m)^' + re.escape(setting) + '$', setting)
            self.assertRegex(lin, r'(?m)^' + re.escape(setting) + '$', setting)
        # Timeout: Windows uses 30 s (the highest Agent 2 accepts) since 14 Oct, for orbit.users on big RDP servers;
        # the Linux collectors finish in seconds (watchdog 18 s), so 10 s is enough there.
        self.assertRegex(win, r'(?m)^Timeout=30$')
        self.assertRegex(lin, r'(?m)^Timeout=10$')
        win_allowed = set(re.findall(r'(?m)^AllowKey=(.+)$', win))
        lin_allowed = set(re.findall(r'(?m)^AllowKey=(.+)$', lin))
        self.assertEqual(win_allowed - lin_allowed, set())   # every Windows built-in key works on Linux too

    def test_user_parameters_and_units(self):
        up = st.render_text(read(LINUX, 'zabbix', 'zabbix_agent2.d', 'orbit-linux.conf'), {'PYTHON': '/usr/bin/python3'})
        self.assertNotIn('{{', up)
        for line in up.splitlines():
            if line.startswith('UserParameter='):
                self.assertRegex(line, r'^UserParameter=orbit\.[a-z.]+,/usr/bin/python3 -I /opt/orbit/collectors/'
                                       r'orbit_collect\.py orbit\.[a-z.]+$')
        for unit in ('orbit-root-collect.service', 'orbit-root-collect.timer'):
            text = read(LINUX, 'systemd', unit)
            self.assertEqual(set(st.PLACEHOLDER_RE.findall(text)) - {'PYTHON'}, set(), unit)
            self.assertNotIn('{{', st.render_text(text, {'PYTHON': '/usr/libexec/platform-python'}))
        svc = read(LINUX, 'systemd', 'orbit-root-collect.service')
        self.assertIn('ExecStart={{PYTHON}} -I /opt/orbit/collectors/orbit_collect.py --root-refresh', svc)
        self.assertIn('Type=oneshot', svc)
        self.assertIn('OnUnitActiveSec=5min', read(LINUX, 'systemd', 'orbit-root-collect.timer'))

    def test_render_file_through_main(self):
        d = tempfile.mkdtemp()
        try:
            tpl = os.path.join(d, 't')
            out = os.path.join(d, 'o')
            with open(tpl, 'w') as f:
                f.write('A={{A}}\nI={{I}}\n')
            self.assertEqual(run_main('render', '--template', tpl, '--out', out, '--comment-if-empty', 'I', 'A=1', 'I='),
                             (0, 'changed\n'))
            self.assertEqual(read(out), 'A=1\n# I= (not detected by the installer)\n')
            self.assertEqual(run_main('render', '--template', tpl, '--out', out, '--comment-if-empty', 'I', 'A=1', 'I='),
                             (0, 'unchanged\n'))
            self.assertEqual(run_main('render', '--template', tpl, '--out', out, '--dry-run', 'A=2', 'I=x'),
                             (0, 'would change\n'))
            self.assertEqual(run_main('render', '--template', tpl, '--out', out, 'A=1')[0], 1)   # I missing
        finally:
            shutil.rmtree(d)


class ValueTests(unittest.TestCase):
    def test_psk(self):
        self.assertTrue(st.psk_valid('ab' * 16))
        self.assertTrue(st.psk_valid(('0123456789abcdef' * 4) + '\n'))
        for bad in ('', 'ab' * 15, 'abc' * 11, 'zz' * 16, 'ab' * 257):
            self.assertFalse(st.psk_valid(bad), bad)
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, 'k')
            with open(p, 'w') as f:
                f.write('ab' * 32)
            rc, out = run_main('psk-check', p)
            self.assertEqual((rc, out), (0, 'ok\n'))
            self.assertNotIn('abab', out)        # the key itself is never printed
        finally:
            shutil.rmtree(d)

    def test_metadata_and_hostname(self):
        self.assertEqual(st.metadata('pc', 'ABC-123'), 'orbit;linux;pc;key=ABC-123')
        self.assertEqual(st.metadata('server', '10:FF:E0:06:9E:85'), 'orbit;linux;server;key=10:FF:E0:06:9E:85')
        self.assertEqual(st.metadata('server', 'a;b c=d'), 'orbit;linux;server;key=abcd')
        self.assertEqual(st.metadata('pc', ''), 'orbit;linux;pc')
        with self.assertRaises(ValueError):
            st.metadata('rdp_server', 'x')
        # the Windows auto-registration actions ("contains orbit;pc" / "orbit;server") must not catch Linux hosts
        for role in ('pc', 'server'):
            m = st.metadata(role, 'K')
            self.assertNotIn('orbit;pc', m)
            self.assertNotIn('orbit;server', m)
            self.assertIn('orbit;linux', m)
        self.assertEqual(st.clean_hostname('br1-r2-pc05'), 'br1-r2-pc05')
        self.assertEqual(st.clean_hostname('pc$;evil'), 'pcevil')
        self.assertEqual(st.clean_hostname(''), 'linux-host')

    def test_server_choice(self):
        nets = [ipaddress.IPv4Network('192.168.72.0/24')]
        self.assertEqual(st.order_candidates(['192.168.5.67', '192.168.72.67'], nets), ['192.168.72.67', '192.168.5.67'])
        self.assertEqual(st.order_candidates(['192.168.5.67', '192.168.72.67'], []), ['192.168.5.67', '192.168.72.67'])
        up = {'192.168.5.67'}
        picked, log = st.select_server(['192.168.5.67', '192.168.72.67'], 10051, local_nets=nets,
                                       tester=lambda ip, port, t: ip in up)
        self.assertEqual(picked, '192.168.5.67')
        self.assertIn('not reachable', log[0])
        picked, log = st.select_server(['192.168.5.67', '192.168.72.67'], 10051, local_nets=nets,
                                       tester=lambda ip, port, t: False)
        self.assertEqual(picked, '192.168.72.67')   # nobody answers: the nearest one, the agent retries
        self.assertEqual(run_main('select-server', '--candidates', 'orbit.local')[0], 1)

    def test_state_and_update_id(self):
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, 'installed.json')
            self.assertEqual(run_main('state-write', '--file', p, 'role=pc', 'host_metadata=orbit;linux;pc;key=A=B',
                                      'zabbix_installed_by_orbit=true', 'mesh_installed_by_orbit=false')[0], 0)
            data = json.loads(read(p))
            self.assertEqual(data['host_metadata'], 'orbit;linux;pc;key=A=B')
            self.assertIs(data['zabbix_installed_by_orbit'], True)
            self.assertEqual(run_main('state-get', '--file', p, 'zabbix_installed_by_orbit'), (0, 'true\n'))
            self.assertEqual(run_main('state-get', '--file', p, 'role'), (0, 'pc\n'))
            self.assertEqual(run_main('state-get', '--file', p, 'missing')[0], 1)
            u = os.path.join(d, 'update-id')
            self.assertEqual(run_main('update-id', '--file', u, '--dry-run'), (0, 'would create\n'))
            self.assertEqual(run_main('update-id', '--file', u), (0, 'created\n'))
            first = read(u)
            self.assertRegex(first, r'^[0-9a-f]{64}$')
            self.assertEqual(run_main('update-id', '--file', u), (0, 'kept\n'))
            self.assertEqual(read(u), first)
            # A copied disk image (lab bug L10): --renew makes a new identity.
            self.assertEqual(run_main('update-id', '--file', u, '--renew', '--dry-run'), (0, 'would renew\n'))
            self.assertEqual(read(u), first)
            self.assertEqual(run_main('update-id', '--file', u, '--renew'), (0, 'renewed\n'))
            self.assertRegex(read(u), r'^[0-9a-f]{64}$')
            self.assertNotEqual(read(u), first)
        finally:
            shutil.rmtree(d)

    def test_cloud_init_hosts(self):
        d = tempfile.mkdtemp()
        try:
            a = os.path.join(d, 'cloud.cfg')
            b = os.path.join(d, '90-hosts.cfg')
            with open(a, 'w') as f:
                f.write('preserve_hostname: false\nmanage_etc_hosts: false\n')
            self.assertFalse(st.cloud_hosts_managed([a]))
            with open(b, 'w') as f:
                f.write('manage_etc_hosts: true\n')
            self.assertTrue(st.cloud_hosts_managed([a, b]))
            self.assertFalse(st.cloud_hosts_managed([os.path.join(d, 'missing')]))
        finally:
            shutil.rmtree(d)


class InstallerScriptTests(unittest.TestCase):
    """Static checks of install-orbit-linux.sh (no bash on the build PC; ShellCheck is run separately)."""

    def setUp(self):
        self.sh = read(LINUX, 'install-orbit-linux.sh')

    def test_safety_basics(self):
        self.assertTrue(self.sh.startswith('#!/usr/bin/env bash\n'))
        self.assertIn('set -Eeuo pipefail', self.sh)
        self.assertIn('if [ "$(id -u)" -ne 0 ]; then', self.sh)
        for opt in ('--upgrade', '--uninstall', '--dry-run', '--server', '--port-set', '--role', '--mesh-id',
                    '--skip-mesh', '--force-mesh', '--psk-identity'):
            self.assertIn(opt + ')', self.sh, opt)
        self.assertNotIn('\r', self.sh)                       # LF line endings, or bash fails on Linux
        self.assertNotRegex(self.sh, r'(?i)\bclaude\b')
        self.assertNotIn('set -x', self.sh)                   # would print the PSK
        self.assertNotRegex(self.sh, r'(?m)^[^#]*\bcat\b[^\n]*orbit-zabbix\.psk')
        self.assertNotRegex(self.sh, r'(?m)^[^#]*\becho\b[^\n]*\$psk')

    def test_same_defaults_as_windows(self):
        ps = read(REPO, 'agent', 'installer', 'Install-Orbit.ps1')
        win_servers = re.search(r"\$DefaultServers\s*=\s*@\(([^)]*)\)", ps).group(1).replace("'", '').replace(' ', '')
        self.assertIn('DEFAULT_SERVERS=%s\n' % win_servers, self.sh)
        win_names = re.search(r"\$OrbitHostNames\s*=\s*@\(([^)]*)\)", ps).group(1).replace("'", '').split(',')
        self.assertEqual(st.ORBIT_NAMES, tuple(n.strip() for n in win_names))
        self.assertIn('ORBIT_NAMES="%s"' % ' '.join(st.ORBIT_NAMES), self.sh)
        self.assertIn('main) ZPORT=10051; HPORT=8443 ;;', self.sh)
        self.assertIn('alt) ZPORT=20051; HPORT=9443 ;;', self.sh)
        self.assertIn('Main = @{ Zabbix = 10051; Https = 8443 }', ps)
        self.assertIn('Alt  = @{ Zabbix = 20051; Https = 9443 }', ps)

    def test_copied_machine_gets_its_own_identity(self):
        # Lab bug L10: the copy check runs after the device key and before HostMetadata, the Mesh step after install_mesh,
        # and installed.json keeps copied_from.
        main = self.sh[self.sh.index('\nmain() {'):]
        self.assertLess(main.index('DEVICE_KEY=$('), main.index('    check_copy'))
        self.assertLess(main.index('    check_copy'), main.index('HOST_METADATA=$('))
        self.assertLess(main.index('    install_mesh'), main.index('    reset_mesh_identity'))
        self.assertLess(main.index('    reset_mesh_identity'), main.index('    write_state'))
        self.assertIn('collect_py --copy-check', self.sh)
        self.assertIn('update-id --renew --file "$DATA_DIR/update-id"', self.sh)
        self.assertIn('"copied_from=$COPIED_FROM"', self.sh)

    def test_every_file_it_needs_exists(self):
        for rel in re.findall(r'"\$SCRIPT_DIR/([A-Za-z0-9_./-]+)"', self.sh):
            if rel.startswith('bin/') or rel.endswith('.settings'):
                continue   # optional package content
            self.assertTrue(os.path.exists(os.path.join(LINUX, rel)), rel)
        self.assertRegex(read(LINUX, 'VERSION').strip(), r'^\d+\.\d+\.\d+$')

    def test_no_crlf_in_linux_files(self):
        for root, _dirs, files in os.walk(LINUX):
            if 'samples' in root or '__pycache__' in root:
                continue
            for name in files:
                if name.endswith(('.py', '.sh', '.conf', '.template', '.service', '.timer')) or name == 'VERSION':
                    with open(os.path.join(root, name), 'rb') as f:
                        self.assertNotIn(b'\r\n', f.read(), name)


if __name__ == '__main__':
    unittest.main()
