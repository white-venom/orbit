# -*- coding: utf-8 -*-
"""Tests of Orbit Live for Linux (agent/linux/updater/orbit_live.py), the X11 copy recorder (agent/linux/clip/
orbit_clip.py) and their installer, unit and Setup pieces, on any OS: what changed, the push bodies, the details at
registration (the triggers and every answer of the server), the copy records (the user from the kernel, the level,
the hourly cap, the spool), with a fake Orbit server and fake commands. The local socket test needs Linux.
Run:  python -m unittest discover -s agent/linux/tests -p "test_live.py" -v
"""

import ast
import hashlib
import importlib.util
import json
import os
import shutil
import socket
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
LINUX = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(LINUX, 'updater'))
sys.path.insert(0, os.path.join(LINUX, 'clip'))
sys.path.insert(0, os.path.join(LINUX, 'collectors'))
sys.path.insert(0, LINUX)

import orbit_clip as oclip  # noqa: E402
import orbit_collect as oc  # noqa: E402
import orbit_live as ol  # noqa: E402
import orbit_setup as st  # noqa: E402

NOW = 1790000000.0
IDENTITY = 'ab' * 32


def read(*parts):
    with open(os.path.join(LINUX, *parts), encoding='utf-8') as f:
        return f.read()


class FakeHttp(object):
    """The Orbit server: answers[path] = (status, headers, body) or a list of them (one per call)."""

    calls = []
    answers = {}

    def __init__(self, base, ca, auth, timeout=30):
        self.base, self.ca, self.auth = base, ca, auth

    def request(self, method, path, body=None, max_bytes=0, timeout=None):
        FakeHttp.calls.append({'method': method, 'path': path, 'auth': self.auth, 'timeout': timeout,
                               'body': json.loads(body.decode('utf-8')) if body else None})
        a = FakeHttp.answers.get(path.split('?')[0], (200, {}, b'{"stored":0}'))
        if isinstance(a, list):
            a = a.pop(0) if len(a) > 1 else a[0]
        if isinstance(a, Exception):
            raise a
        return a


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='orbit-live-test-')
        self.data = os.path.join(self.tmp, 'data')
        self.prefix = os.path.join(self.tmp, 'opt')
        self.run_dir = os.path.join(self.tmp, 'run')
        for d in (self.data, self.prefix, self.run_dir, os.path.join(self.prefix, 'collectors')):
            os.makedirs(d)
        with open(os.path.join(self.prefix, 'orbit-root-ca.crt'), 'w') as f:
            f.write('-----BEGIN CERTIFICATE-----\n')
        with open(os.path.join(self.prefix, 'collectors', 'orbit_collect.py'), 'w') as f:
            f.write('# collector\n')
        with open(os.path.join(self.prefix, 'version.txt'), 'w') as f:
            f.write('0.1.2')
        self.install()
        self.which = mock.patch.object(ol, 'which', lambda name: '/usr/sbin/' + name)
        self.which.start()
        self.addCleanup(self.which.stop)
        FakeHttp.calls, FakeHttp.answers = [], {}
        self.ran = []
        self.outputs = {}
        self.clock = [NOW]
        self.live = ol.Live(data_dir=self.data, prefix=self.prefix, run_dir=self.run_dir, http_factory=FakeHttp,
                            runner=self.runner, log=ol.Log(os.path.join(self.tmp, 'live.log')),
                            clock=lambda: self.clock[0], proc=os.path.join(self.tmp, 'proc'))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def install(self, key='LNX-KEY-0001', identity=IDENTITY, dashboard='https://orbit:8443', python='/usr/bin/python3'):
        with open(os.path.join(self.data, 'installed.json'), 'w') as f:
            json.dump({'device_key': key, 'dashboard': dashboard, 'python': python, 'version': '0.1.2',
                       'hostname': 'lnx-pc'}, f)
        with open(os.path.join(self.data, 'update-id'), 'w') as f:
            f.write(identity)

    def runner(self, argv, timeout):
        self.ran.append(argv)
        key = argv[argv.index('-I') + 2] if '-I' in argv else ''
        return 0, self.outputs.get(key, '')


# ---------------------------------------------------------------- the channel and what changed
class ChannelTests(Base):
    def test_channel_from_installed_json_ca_and_identity(self):
        ch = ol.load_channel(self.data, self.prefix)
        self.assertTrue(ch['ok'], ch)
        self.assertEqual((ch['key'], ch['base'], ch['auth']), ('LNX-KEY-0001', 'https://orbit:8443', 'Orbit-Agent ' + IDENTITY))
        self.assertEqual((ch['python'], ch['version']), ('/usr/bin/python3', '0.1.2'))

    def test_channel_refuses_what_is_missing_or_odd(self):
        self.install(dashboard='http://orbit:8443')
        self.assertIn('dashboard', ol.load_channel(self.data, self.prefix)['error'])
        self.install(identity='not-hex')
        self.assertIn('update identity', ol.load_channel(self.data, self.prefix)['error'])
        self.install(python='/tmp/evil')
        self.assertEqual(ol.load_channel(self.data, self.prefix)['python'], '/usr/bin/python3')
        os.unlink(os.path.join(self.prefix, 'orbit-root-ca.crt'))
        self.install()
        self.assertIn('root CA', ol.load_channel(self.data, self.prefix)['error'])
        os.unlink(os.path.join(self.data, 'installed.json'))
        self.assertFalse(ol.load_channel(self.data, self.prefix)['ok'])


class ChangeTests(unittest.TestCase):
    def test_session_and_usb_fingerprints(self):
        tmp = tempfile.mkdtemp()
        try:
            sd, utmp = os.path.join(tmp, 'sessions'), os.path.join(tmp, 'utmp')
            os.makedirs(sd)
            for n in ('2', '2.ref', 'c1'):
                open(os.path.join(sd, n), 'w').close()
            open(utmp, 'w').close()
            names, stamp = ol.session_fingerprint(sd, (utmp,))
            self.assertEqual(names, ('2', 'c1'))  # the session's pipe (*.ref) is not a session
            self.assertIsNotNone(stamp)
            open(os.path.join(sd, '5'), 'w').close()
            self.assertNotEqual(ol.session_fingerprint(sd, (utmp,))[0], names)
            self.assertEqual(ol.session_fingerprint(os.path.join(tmp, 'none'), ())[0], None)
            with mock.patch.object(ol.os, 'listdir', lambda d: ['2-1.4', '1-2:1.0', 'usb1', '1-2']):
                self.assertEqual(ol.usb_fingerprint('/sys/bus/usb/devices'), ('1-2', '2-1.4'))  # no hubs, interfaces
            self.assertIsNone(ol.usb_fingerprint(os.path.join(tmp, 'none')))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_one_push_per_kind_every_5_seconds(self):
        ready, wait = ol.ready_kinds({'usb': True, 'sessions': True, 'idle': False}, {'usb': NOW - 2}, NOW)
        self.assertEqual((ready, wait), (['sessions'], 3))
        self.assertEqual(ol.ready_kinds({'usb': False, 'sessions': False, 'idle': False}, {}, NOW), ([], 0))

    def test_idle_states_like_the_windows_helper(self):
        sessions = [{'session_id': 2, 'user': 'Ravi', 'type': 'x11', 'idle': 10},
                    {'session_id': 3, 'user': 'amit', 'type': 'wayland', 'idle': 400},
                    {'session_id': 4, 'user': 'neha', 'type': 'tty', 'idle': 9999},
                    {'session_id': 5, 'user': 'om', 'type': 'x11', 'idle': None}]
        cur = ol.idle_states(sessions, NOW, lambda s, now: s['idle'])
        self.assertEqual(cur, {'2': 'ravi|in_use', '3': 'amit|away', '5': 'om|in_use'})  # desktops only
        self.assertFalse(ol.idle_changed(None, cur))  # the first look only remembers
        self.assertFalse(ol.idle_changed(cur, dict(cur)))
        self.assertTrue(ol.idle_changed(cur, dict(cur, **{'2': 'ravi|away'})))
        self.assertTrue(ol.idle_changed(cur, {'2': 'ravi|in_use'}))

    def test_usb_events_from_the_collector(self):
        text = json.dumps({'v': 1, 'events': [{'kind': 'usb_connected', 'key': 'k1'}, {'kind': 'bsod', 'key': 'k2'},
                                              {'kind': 'usb_removed'}]})
        self.assertEqual([e['key'] for e in ol.usb_events_from(text)], ['k1'])
        self.assertEqual(ol.usb_events_from('{"v":1,"events":[],"error":"busy: x"}'), [])
        self.assertEqual(ol.usb_events_from('junk'), [])

    def test_push_body(self):
        b = json.loads(ol.push_body('K 1', ['usb', 'idle', 'usb', 'shell'], [{'kind': 'usb_connected', 'key': 'k1'}], NOW))
        self.assertEqual((b['device_key'], b['kinds'], b['usb']['events'][0]['key']), ('K 1', ['usb', 'idle'], 'k1'))
        self.assertEqual(b['at'], time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(NOW)))
        b = json.loads(ol.push_body('K', ['sessions'], None, NOW))
        self.assertNotIn('usb', b)
        many = [{'kind': 'usb_connected', 'key': 'k%d' % i} for i in range(40)]
        b = json.loads(ol.push_body('K', ['usb'], many, NOW))
        self.assertEqual((len(b['usb']['events']), b['usb']['events'][-1]['key']), (25, 'k39'))
        big = [{'kind': 'usb_connected', 'key': 'k%d' % i, 'title': 'x' * 4000} for i in range(25)]
        data = ol.push_body('K', ['usb'], big, NOW)
        self.assertLessEqual(len(data), ol.MAX_PUSH_BYTES)
        self.assertGreaterEqual(len(json.loads(data)['usb']['events']), 1)

    def test_details_body_keeps_the_collectors_json(self):
        inv = '{"hostname":"lnx-pc","device_key":"LNX-KEY-0001","os":{"family":"linux","name":"Ubuntu 24.04"}}'
        ips = '[{"interface":"eth0","ip":"192.168.5.150","prefix":24}]'
        raw = ol.details_body('LNX-KEY-0001', '  %s\n' % inv, ips, NOW).decode('utf-8')
        self.assertIn('"inventory":%s,"ips":%s}}' % (inv, ips), raw)
        b = json.loads(raw)
        self.assertEqual((b['kinds'], b['details']['inventory']['os']['family']), (['details'], 'linux'))
        self.assertNotIn('ips', json.loads(ol.details_body('K', inv, 'error', NOW))['details'])
        big = '[' + ','.join('{"interface":"veth%d","ip":"10.0.%d.%d","x":"%s"}' % (i, i // 250, i % 250, 'y' * 100)
                             for i in range(600)) + ']'
        data = ol.details_body('K', inv, big, NOW)
        self.assertTrue(data and len(data) <= ol.MAX_PUSH_BYTES and 'ips' not in json.loads(data)['details'])
        self.assertIsNone(ol.details_body('K', '{"device_key":"K","pad":"%s"}' % ('z' * 70000), ips, NOW))
        for bad in ('', '{broken', '{"cpu":"x"}', '[1]'):
            self.assertIsNone(ol.details_body('K', bad, ips, NOW), bad)


# ---------------------------------------------------------------- pushes (fake server)
class PushTests(Base):
    def test_push_results(self):
        self.assertEqual(self.live.push(['sessions'], now=NOW), 'sent')
        c = FakeHttp.calls[-1]
        self.assertEqual((c['method'], c['path'], c['auth'], c['timeout']), ('POST', '/api/agent/push',
                                                                             'Orbit-Agent ' + IDENTITY, 3))
        self.assertEqual((c['body']['device_key'], c['body']['kinds']), ('LNX-KEY-0001', ['sessions']))
        FakeHttp.answers['/api/agent/push'] = (429, {'retry-after': '120'}, b'')
        self.assertEqual(self.live.push(['idle'], now=NOW), 'throttled')
        self.assertEqual(self.live.blocked_until, NOW + 120)
        n = len(FakeHttp.calls)
        self.assertEqual(self.live.push(['idle'], now=NOW + 60), 'blocked')
        self.assertEqual(len(FakeHttp.calls), n)
        self.live.blocked_until = 0
        FakeHttp.answers['/api/agent/push'] = (403, {}, b'{"code":"agent_identity_mismatch"}')
        self.assertEqual(self.live.push(['idle'], now=NOW), 'refused')
        self.assertEqual(self.live.blocked_until, NOW + 600)
        self.live.blocked_until = 0
        FakeHttp.answers['/api/agent/push'] = ol.ou.UpdateError('connection refused')
        self.assertEqual(self.live.push(['idle'], now=NOW), 'failed')
        self.assertEqual(self.live.blocked_until, NOW + 30)
        self.live.blocked_until = 0
        os.unlink(os.path.join(self.data, 'update-id'))
        self.assertEqual(self.live.push(['idle'], now=NOW), 'no_channel')

    def test_sign_ins_and_usb_changes_are_pushed(self):
        fps = {'s': (('2',), 1), 'u': ('1-1',)}
        with mock.patch.object(ol, 'session_fingerprint', lambda: fps['s']), \
                mock.patch.object(ol, 'usb_fingerprint', lambda: fps['u']), \
                mock.patch.object(self.live, '_collector_module', lambda: None):
            self.live.look(NOW)
            self.assertIsNone(self.live.step(NOW, settle=False))  # the first look only remembers
            fps['s'] = (('2', '3'), 2)
            self.live.look(NOW + 2)
            self.assertEqual(self.live.step(NOW + 2, settle=False), 'sent')
            self.assertEqual(FakeHttp.calls[-1]['body']['kinds'], ['sessions'])
            self.outputs['orbit.usb'] = json.dumps({'v': 1, 'events': [{'kind': 'usb_connected', 'key': 'usb:k1'}]})
            fps['u'] = ('1-1', '1-2')
            self.live.look(NOW + 4)
            self.assertEqual(self.live.step(NOW + 4, settle=False), 'sent')
            body = FakeHttp.calls[-1]['body']
            self.assertEqual((body['kinds'], body['usb']['events'][0]['key']), (['usb'], 'usb:k1'))
            argv = self.ran[-1]
            self.assertEqual(argv[1:4], ['-u', 'zabbix', '--'])  # as the zabbix user, like Zabbix runs it
            self.assertEqual(argv[-2:], ['orbit.usb', '--keep-pending'])
            self.assertTrue(argv[0].endswith('runuser') or argv[0] is None)
            self.outputs['orbit.usb'] = '{"v":1,"events":[],"error":null}'
            n = len(FakeHttp.calls)
            fps['u'] = ('1-1',)
            self.live.look(NOW + 20)
            self.assertIsNone(self.live.step(NOW + 20, settle=False))  # a change without a new USB event: nothing
            self.assertEqual(len(FakeHttp.calls), n)


class DetailsTests(Base):
    def setUp(self):
        Base.setUp(self)
        self.outputs['orbit.inventory'] = '{"hostname":"lnx-pc","device_key":"LNX-KEY-0001","os":{"family":"linux"}}'
        self.outputs['orbit.ips'] = '[{"interface":"eth0","ip":"192.168.5.150","prefix":24}]'
        self.enrolled = os.path.join(self.data, 'enrolled-at')

    def touch(self, at):
        with open(self.enrolled, 'w') as f:
            f.write('x')
        os.utime(self.enrolled, (at, at))

    def answer(self, status, text='', headers=None):
        FakeHttp.answers['/api/agent/push'] = (status, headers or {}, text.encode('utf-8'))

    def test_details_after_the_install_and_after_orbit_linux_setup(self):
        self.answer(404, '{"code":"unknown_device"}')
        self.assertEqual(self.live.details_step(NOW), 'not_enrolled')
        c = FakeHttp.calls[0]
        self.assertEqual((c['path'], c['body']['kinds'], c['timeout']), ('/api/agent/push', ['details'], 10))
        self.assertEqual(c['body']['details']['inventory']['device_key'], 'LNX-KEY-0001')
        self.assertEqual(self.live.details['next_at'], NOW + 15)
        self.assertIsNone(self.live.details_step(NOW + 5))
        # Orbit Linux Setup sends the details (it touches enrolled-at): pushed at once.
        self.touch(NOW + 8)
        self.answer(200, '{"stored":0,"details":"created"}')
        self.assertEqual(self.live.details_step(NOW + 9), 'created')
        self.assertEqual(len(FakeHttp.calls), 2)
        self.assertEqual([r[-1] for r in self.ran], ['orbit.inventory', 'orbit.ips'])  # collected once
        marker = self.live.read_state()['details']
        self.assertEqual((marker['device_key'], marker['version'], marker['outcome']), ('LNX-KEY-0001', '0.1.2', 'created'))
        self.assertIsNone(self.live.details_step(NOW + 60))
        # The next start: the marker says Orbit has them.
        again = ol.Live(data_dir=self.data, prefix=self.prefix, run_dir=self.run_dir, http_factory=FakeHttp,
                        runner=self.runner, log=self.live.log)
        self.assertEqual(again.details_step(NOW + 3600), 'known')
        self.assertEqual(len(FakeHttp.calls), 2)
        # An update (another version): once more.
        with open(os.path.join(self.prefix, 'version.txt'), 'w') as f:
            f.write('0.1.3')
        self.answer(200, '{"stored":0,"details":"known"}')
        third = ol.Live(data_dir=self.data, prefix=self.prefix, run_dir=self.run_dir, http_factory=FakeHttp,
                        runner=self.runner, log=self.live.log)
        self.assertEqual(third.details_step(NOW + 7200), 'known')
        self.assertEqual(len(FakeHttp.calls), 3)

    def test_details_stop_asking_after_a_few_404s(self):
        self.answer(404)
        t = NOW
        for _ in range(len(ol.DETAILS_RETRY_S) + 1):
            self.live.details_step(t)
            t = min(self.live.details['next_at'], t + 10 ** 6) + 1
        self.assertEqual(len(FakeHttp.calls), len(ol.DETAILS_RETRY_S) + 1)  # under the server's 8 failures / 10 min
        self.assertEqual(self.live.details['next_at'], float('inf'))

    def test_details_other_answers(self):
        self.answer(200, '{"stored":0,"details":"waiting"}')
        results = [self.live.details_step(NOW + i * 61) for i in range(6)]
        self.assertEqual(results.count('waiting'), ol.DETAILS_WAITING_TRIES)
        self.assertTrue(self.live.details['done'])
        live = ol.Live(data_dir=self.data, prefix=self.prefix, run_dir=self.run_dir, http_factory=FakeHttp,
                       runner=self.runner, log=self.live.log)
        self.answer(429, '', {'retry-after': '90'})
        self.assertEqual(live.details_step(NOW), 'throttled')
        self.assertEqual(live.details['next_at'], NOW + 90)
        self.answer(403)
        self.assertEqual(live.details_step(NOW + 91), 'refused')
        self.assertEqual(live.details['next_at'], float('inf'))
        self.assertEqual(live.details_step(NOW + 2000), None)
        self.assertEqual(live.details_step(NOW + 2000 + ol.DETAILS_GIVE_UP_S), None)
        live.details['next_at'] = 0
        self.assertEqual(live.details_step(NOW + ol.DETAILS_GIVE_UP_S), 'gave_up')
        empty = ol.Live(data_dir=self.data, prefix=self.prefix, run_dir=self.run_dir, http_factory=FakeHttp,
                        runner=lambda argv, t: (0, 'not json'), log=self.live.log)
        n = len(FakeHttp.calls)
        self.assertEqual(empty.details_step(NOW), 'no_inventory')
        self.assertEqual(len(FakeHttp.calls), n)


# ---------------------------------------------------------------- copy records
class FakePwd(object):
    class Entry(object):
        def __init__(self, name):
            self.pw_name = name

    def getpwuid(self, uid):
        if uid == 4242:
            raise KeyError(uid)
        return self.Entry({1000: 'ravi', 1001: 'amit', 0: 'root'}.get(uid, 'user%d' % uid))


class ClipRecordTests(unittest.TestCase):
    def test_the_user_and_session_are_the_kernels_never_the_lines(self):
        line = {'kind': 'text', 'user': 'boss', 'session_id': 9, 'at': '2026-10-13T09:00:00Z', 'app': 'gedit',
                'title': 'notes\x07.txt', 'len': 12, 'sha256': 'ab' * 32, 'preview': 'hello\nworld', 'evil': 1}
        r = ol.clip_record(line, 'ravi', 3, 'metadata')
        self.assertEqual((r['user'], r['session_id'], r['kind'], r['app'], r['title']), ('ravi', 3, 'text', 'gedit',
                                                                                         'notes .txt'))
        self.assertEqual((r['len'], r['sha256'], r['at']), (12, 'ab' * 32, '2026-10-13T09:00:00Z'))
        self.assertNotIn('preview', r)  # metadata: no preview
        self.assertNotIn('evil', r)
        self.assertEqual(ol.clip_record(line, 'ravi', 3, 'preview')['preview'], 'hello world')
        self.assertIsNone(ol.clip_record(line, 'ravi', 3, 'off'))
        self.assertIsNone(ol.clip_record(dict(line, kind='shell'), 'ravi', 3, 'metadata'))
        self.assertIsNone(ol.clip_record(line, None, 3, 'metadata'))
        self.assertEqual(ol.clip_record(dict(line, sha256='nope', len=-1), 'ravi', 3, 'metadata')['sha256'], None)

    def test_files_pictures_other_and_unsupported(self):
        files = ol.clip_record({'kind': 'files', 'files': [{'n': 'a%d.xlsx' % i, 's': i} for i in range(80)],
                                'count': 80, 'bytes': 3160}, 'ravi', None, 'metadata')
        self.assertEqual((len(files['files']), files['count'], files['bytes']), (50, 80, 3160))
        img = ol.clip_record({'kind': 'image', 'w': 1920, 'h': True}, 'ravi', None, 'metadata')
        self.assertEqual((img['w'], img['h']), (1920, None))
        self.assertEqual(ol.clip_record({'kind': 'other', 'fmt': 'text/html'}, 'ravi', 1, 'metadata')['fmt'], 'text/html')
        self.assertEqual(ol.clip_record({'kind': 'unsupported', 'fmt': 'wayland'}, 'ravi', 1, 'metadata')['fmt'], 'wayland')
        self.assertEqual(ol.clip_record({'kind': 'unsupported', 'fmt': 'x'}, 'ravi', 1, 'metadata')['fmt'], 'wayland')
        bad_time = ol.clip_record({'kind': 'excluded', 'at': 'yesterday'}, 'ravi', 1, 'metadata', NOW)
        self.assertEqual(bad_time['at'], ol.utc_iso(NOW))

    def test_hourly_cap(self):
        cap = ol.HourCap(cap=3)
        recs = [cap.admit({'at': 'x', 'user': 'ravi', 'kind': 'text'}, NOW) for _ in range(5)]
        self.assertEqual([r and r['kind'] for r in recs], ['text', 'text', 'text', 'throttled', None])
        self.assertEqual(cap.admit({'at': 'x', 'user': 'amit', 'kind': 'text'}, NOW)['kind'], 'text')  # per user
        self.assertEqual(cap.admit({'at': 'x', 'user': 'ravi', 'kind': 'text'}, NOW + 3600)['kind'], 'text')

    def test_peer_session_from_the_cgroup(self):
        tmp = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(tmp, '77'))
            with open(os.path.join(tmp, '77', 'cgroup'), 'w') as f:
                f.write('0::/user.slice/user-1000.slice/session-4.scope\n')
            self.assertEqual(ol.peer_session(77, tmp), 4)
            self.assertIsNone(ol.peer_session(78, tmp))
            self.assertIsNone(ol.peer_session(-1, tmp))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ClipServiceTests(Base):
    def setUp(self):
        Base.setUp(self)
        self.pwd = mock.patch.object(ol, 'pwd', FakePwd())
        self.pwd.start()
        os.makedirs(os.path.join(self.tmp, 'proc', '500'))
        with open(os.path.join(self.tmp, 'proc', '500', 'cgroup'), 'w') as f:
            f.write('0::/user.slice/user-1000.slice/session-3.scope\n')

    def tearDown(self):
        self.pwd.stop()
        Base.tearDown(self)

    def line(self, **kw):
        rec = {'kind': 'text', 'at': '2026-10-13T09:00:00Z', 'app': 'gedit', 'len': 5, 'sha256': 'cd' * 32}
        rec.update(kw)
        return json.dumps(rec).encode('utf-8')

    def test_lines_are_queued_spooled_and_pushed(self):
        r = self.live.take_line(self.line(user='boss'), 1000, 500, NOW)
        self.assertEqual((r['user'], r['session_id']), ('ravi', 3))
        self.assertIsNone(self.live.take_line(b'not json', 1000, 500, NOW))
        self.assertIsNone(self.live.take_line(self.line(), 0, 500, NOW))  # root: not recorded
        self.assertIsNone(self.live.take_line(self.line(), 4242, 500, NOW))  # no such user
        self.assertIsNone(self.live.take_line(b'x' * (ol.CLIP_MAX_LINE + 1), 1000, 500, NOW))
        r = self.live.take_line(self.line(session_id=7), 1001, 999, NOW)  # no session scope: the line's own number
        self.assertEqual((r['user'], r['session_id']), ('amit', 7))
        # Kept in the spool (root only) until Orbit took them: a restart loses nothing.
        again = ol.Live(data_dir=self.data, prefix=self.prefix, run_dir=self.run_dir, http_factory=FakeHttp,
                        runner=self.runner, log=self.live.log)
        self.assertEqual([x['user'] for x in again.spool], ['ravi', 'amit'])
        FakeHttp.answers['/api/agent/push'] = (500, {}, b'')
        self.assertEqual(self.live.push_clipboard(NOW), 'failed')
        self.assertEqual(len(self.live.spool), 2)
        self.assertIsNone(self.live.push_clipboard(NOW + 10))  # every 30 s
        FakeHttp.answers['/api/agent/push'] = (200, {}, b'{"stored":0}')
        self.assertEqual(self.live.push_clipboard(NOW + 31), 'sent')
        body = FakeHttp.calls[-1]['body']
        self.assertEqual((body['kinds'], [x['user'] for x in body['clipboard']['records']]), (['clipboard'], ['ravi', 'amit']))
        self.assertEqual(self.live.spool, [])
        self.assertEqual(ol.Live(data_dir=self.data, prefix=self.prefix, run_dir=self.run_dir).spool, [])

    def test_the_spool_is_appended_to_and_has_one_cap(self):
        spool = os.path.join(self.data, 'clip-spool.jsonl')
        self.live.take_line(self.line(len=1), 1000, 500, NOW)
        with open(spool, 'rb') as f:
            first = f.read()
        self.live.take_line(self.line(len=2), 1000, 500, NOW + 3)
        with open(spool, 'rb') as f:
            both = f.read()
        self.assertTrue(both.startswith(first) and both.count(b'\n') == 2)  # appended, not rewritten
        self.assertEqual(self.live.spool_bytes, len(both))
        # The same cap for writing and for reading back: a record that doesn't fit is not kept at all.
        with mock.patch.object(ol, 'CLIP_SPOOL_BYTES', len(both) + 10):
            self.assertIsNone(self.live.take_line(self.line(len=3), 1000, 500, NOW + 6))
            self.assertEqual(len(self.live.spool), 2)
            with open(spool, 'rb') as f:
                self.assertEqual(f.read(), both)
            again = ol.Live(data_dir=self.data, prefix=self.prefix, run_dir=self.run_dir, http_factory=FakeHttp,
                            runner=self.runner, log=self.live.log)
            self.assertEqual([x['len'] for x in again.spool], [1, 2])
        # After a push the rest is written once (the records Orbit took are gone).
        self.assertEqual(self.live.push_clipboard(NOW + 40), 'sent')
        self.assertEqual((self.live.spool, self.live.spool_bytes, os.path.getsize(spool)), ([], 0, 0))

    def test_a_wayland_session_is_reported_once(self):
        self.assertIsNotNone(self.live.take_line(self.line(kind='unsupported', fmt='wayland'), 1000, 500, NOW))
        self.assertIsNone(self.live.take_line(self.line(kind='unsupported', fmt='wayland'), 1000, 500, NOW + 5))
        again = ol.Live(data_dir=self.data, prefix=self.prefix, run_dir=self.run_dir, http_factory=FakeHttp,
                        runner=self.runner, log=self.live.log, proc=os.path.join(self.tmp, 'proc'))
        self.assertIsNone(again.take_line(self.line(kind='unsupported', fmt='wayland'), 1000, 500, NOW + 9))
        self.assertIsNotNone(again.take_line(self.line(kind='unsupported', fmt='wayland'), 1001, 500, NOW + 9))

    def test_the_level_comes_from_orbit_and_off_drops_everything(self):
        FakeHttp.answers['/api/agent/live-settings'] = (200, {}, b'{"clipboard_log":"preview"}')
        self.assertEqual(self.live.fetch_level(NOW), 'preview')
        c = FakeHttp.calls[-1]
        self.assertEqual((c['method'], c['path']), ('GET', '/api/agent/live-settings?device_key=LNX-KEY-0001'))
        with open(os.path.join(self.run_dir, 'clipboard-log')) as f:
            self.assertEqual(f.read().strip(), 'preview')
        r = self.live.take_line(self.line(preview='secret text'), 1000, 500, NOW)
        self.assertEqual(r['preview'], 'secret text')
        n = len(FakeHttp.calls)
        self.assertEqual(self.live.fetch_level(NOW + 30), 'preview')  # every 10 minutes
        self.assertEqual(len(FakeHttp.calls), n)
        FakeHttp.answers['/api/agent/live-settings'] = (200, {}, b'{"clipboard_log":"off"}')
        self.assertEqual(self.live.fetch_level(NOW + 700), 'off')
        self.assertEqual(self.live.spool, [])  # what waited is not sent either
        self.assertIsNone(self.live.take_line(self.line(), 1000, 500, NOW + 701))
        FakeHttp.answers['/api/agent/live-settings'] = (503, {}, b'')
        self.assertEqual(self.live.fetch_level(NOW + 1400), 'off')  # an error keeps the last answer

    def test_a_big_batch_is_split(self):
        for i in range(300):
            self.live.spool.append({'at': 'x', 'user': 'ravi', 'kind': 'files',
                                    'files': [{'n': 'f%d-%s' % (i, 'y' * 200), 's': 1}] * 5})
        self.assertEqual(self.live.push_clipboard(NOW), 'sent')
        sent = FakeHttp.calls[-1]['body']['clipboard']['records']
        self.assertLess(len(sent), ol.CLIP_MAX_PER_PUSH)
        self.assertEqual(len(self.live.spool), 300 - len(sent))
        self.assertEqual(self.live.clip_next, NOW + ol.MIN_GAP_S)  # the rest soon

    @unittest.skipUnless(hasattr(socket, 'AF_UNIX') and hasattr(socket, 'SO_PEERCRED'), 'needs Linux')
    def test_the_local_socket_takes_the_user_from_the_kernel(self):
        self.live.socket_path = os.path.join(self.run_dir, 'clip.sock')
        self.assertIsNotNone(self.live.open_socket())
        self.assertEqual(os.stat(self.live.socket_path).st_mode & 0o777, 0o666)
        c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        c.connect(self.live.socket_path)
        c.sendall(self.line(user='boss') + b'\n')
        time.sleep(0.1)
        self.live.accept()
        conn = list(self.live.clients)[0]
        self.assertEqual(self.live.clients[conn]['uid'], os.getuid())
        time.sleep(0.1)
        self.live.read_client(conn)
        self.assertEqual(self.live.spool[-1]['user'], FakePwd().getpwuid(os.getuid()).pw_name)
        c.close()
        self.live.server.close()


# ---------------------------------------------------------------- the X11 recorder (pure parts and a fake X)
class RecorderPureTests(unittest.TestCase):
    def test_session_kind(self):
        self.assertEqual(oclip.session_kind({'XDG_SESSION_TYPE': 'wayland', 'DISPLAY': ':0'}), 'wayland')
        self.assertEqual(oclip.session_kind({'WAYLAND_DISPLAY': 'wayland-0'}), 'wayland')
        self.assertEqual(oclip.session_kind({'XDG_SESSION_TYPE': 'x11', 'DISPLAY': ':0'}), 'x11')
        self.assertEqual(oclip.session_kind({'DISPLAY': ':1'}), 'x11')
        self.assertIsNone(oclip.session_kind({'XDG_SESSION_TYPE': 'tty'}))
        self.assertEqual(oclip.session_number({'XDG_SESSION_ID': '4'}), 4)
        self.assertIsNone(oclip.session_number({'XDG_SESSION_ID': 'c2'}))

    def test_read_level(self):
        tmp = tempfile.mkdtemp()
        try:
            p = os.path.join(tmp, 'clipboard-log')
            self.assertEqual(oclip.read_level(p), 'metadata')  # no file: metadata, like the Windows tray
            for v in ('off', 'preview', 'nonsense'):
                with open(p, 'w') as f:
                    f.write(v + '\n')
                self.assertEqual(oclip.read_level(p), v if v != 'nonsense' else 'metadata')
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_classify(self):
        self.assertEqual(oclip.classify(['TARGETS', 'UTF8_STRING', 'x-kde-passwordManagerHint']), ('excluded', None))
        nautilus = ['TARGETS', 'x-special/gnome-copied-files', 'text/uri-list', 'UTF8_STRING', 'text/plain']
        self.assertEqual(oclip.classify(nautilus), ('files', 'x-special/gnome-copied-files'))
        dolphin = ['text/uri-list', 'application/x-kde4-urilist', 'text/plain;charset=utf-8', 'UTF8_STRING']
        self.assertEqual(oclip.classify(dolphin), ('files', 'text/uri-list'))
        firefox_link = ['TARGETS', 'text/x-moz-url', 'text/uri-list', 'UTF8_STRING', 'text/plain']
        self.assertEqual(oclip.classify(firefox_link), ('text', 'UTF8_STRING'))
        calc = ['TARGETS', 'UTF8_STRING', 'text/html', 'image/png', 'application/x-openoffice-embed-source-xml']
        self.assertEqual(oclip.classify(calc), ('text', 'UTF8_STRING'))
        self.assertEqual(oclip.classify(['TARGETS', 'TIMESTAMP', 'image/png']), ('image', None))
        self.assertEqual(oclip.classify(['TARGETS', 'TIMESTAMP', 'application/vnd.oasis.opendocument.graphics']),
                         ('other', 'application/vnd.oasis.opendocument.graphics'))
        self.assertEqual(oclip.classify(['STRING']), ('text', 'STRING'))

    def test_uri_lists_and_files(self):
        data = b'copy\nfile:///home/ravi/Report%20Q3.xlsx\nfile:///home/ravi/dir/\nhttps://example.com/x\r\n# c\n'
        self.assertEqual(oclip.parse_uri_list(data), ['/home/ravi/Report Q3.xlsx', '/home/ravi/dir/'])
        tmp = tempfile.mkdtemp()
        try:
            paths = []
            for i in range(60):
                p = os.path.join(tmp, 'f%02d.txt' % i)
                with open(p, 'wb') as f:
                    f.write(b'x' * i)
                paths.append(p)
            paths.append(tmp + '/')
            out = oclip.files_fields(paths)
            self.assertEqual((out['count'], len(out['files']), out['bytes']), (61, 50, sum(range(60))))
            self.assertEqual(out['files'][0], {'n': 'f00.txt', 's': 0})
            self.assertEqual(oclip.files_fields([tmp + '/'])['files'][0]['s'], None)  # a folder: no size
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_text_meter_counts_hashes_and_previews(self):
        text = 'Rs. 1,00,000 \u20b9 paid \U0001f600\n' * 3
        data = text.encode('utf-8')
        m = oclip.TextMeter('UTF8_STRING')
        for i in range(0, len(data), 7):  # chunks cut through multi-byte characters
            m.feed(data[i:i + 7])
        m.feed(b'', final=True)
        f = m.fields('metadata')
        self.assertEqual(f['sha256'], hashlib.sha256(data).hexdigest())
        self.assertEqual(f['len'], len(text) + text.count('\U0001f600'))  # UTF-16 units, like Windows
        self.assertNotIn('preview', f)
        self.assertEqual(m.fields('preview')['preview'], ('Rs. 1,00,000 \u20b9 paid \U0001f600 ' * 3).strip()[:100])
        latin = oclip.TextMeter('STRING')
        latin.feed('caf\xe9'.encode('latin-1'), final=True)
        self.assertEqual((latin.fields('metadata')['len'], latin.fields('metadata')['sha256']),
                         (4, hashlib.sha256('caf\xe9'.encode('utf-8')).hexdigest()))
        long_one = oclip.TextMeter()
        long_one.too_long = True
        self.assertEqual(long_one.fields('preview'), {'len': None, 'sha256': None})


class FakeSock(object):
    def __init__(self, sent):
        self.sent = sent

    def sendall(self, data):
        self.sent.append(json.loads(data.decode('utf-8')))

    def close(self):
        pass


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.sent, self.clock, self.up = [], [NOW], [True]

        def connect():
            if not self.up[0]:
                raise OSError('no socket')
            return FakeSock(self.sent)
        self.rec = oclip.Recorder(connect=connect, clock=lambda: self.clock[0], session_id=4)

    def test_same_copy_within_2_seconds_counts_once(self):
        r = {'kind': 'text', 'app': 'gedit', 'len': 5, 'sha256': 'ab' * 32, 'at': 'x'}
        self.assertTrue(self.rec.add(r))
        self.clock[0] += 1
        self.assertFalse(self.rec.add(dict(r)))  # a clipboard manager taking it over, or Ctrl+C twice
        self.clock[0] += 3
        self.assertTrue(self.rec.add(dict(r)))
        self.assertEqual([x['session_id'] for x in self.sent], [4, 4])

    def test_hourly_cap_and_queue(self):
        for i in range(oclip.HOUR_CAP + 3):
            self.clock[0] += 3
            self.rec.add({'kind': 'text', 'len': i, 'at': 'x'})
        kinds = [x['kind'] for x in self.sent]
        self.assertEqual((kinds.count('text'), kinds.count('throttled')), (oclip.HOUR_CAP, 1))
        self.up[0] = False
        self.rec.sock = None  # Orbit Live restarted (an update): the connection is gone
        self.clock[0] += 3600
        self.rec.add({'kind': 'files', 'count': 1, 'at': 'y'})
        self.assertEqual(len(self.rec.queue), 1)  # no socket: kept
        self.up[0] = True
        self.rec.flush()  # before RETRY_S: not yet
        self.assertEqual(len(self.rec.queue), 1)
        self.clock[0] += oclip.RETRY_S
        self.rec.flush()
        self.assertEqual((self.rec.queue, self.sent[-1]['kind']), ([], 'files'))


class FakeX(object):
    """The X11 calls build_record makes."""

    def __init__(self, targets, data=None, front=(1, 4321, 'Report - LibreOffice Calc'), owner_pid=None):
        self._targets, self.data, self._front, self._owner_pid = targets, data or {}, front, owner_pid
        self.converted = []

    def targets(self):
        return list(self._targets)

    def convert(self, target, consume, max_bytes):
        self.converted.append(target)
        if target not in self.data:
            return False
        for i in range(0, len(self.data[target]), 5):
            consume(self.data[target][i:i + 5])
        return True

    def front(self):
        return self._front

    def owner_pid(self, owner):
        return self._owner_pid


class BuildRecordTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.tmp, '4321'))
        with open(os.path.join(self.tmp, '4321', 'comm'), 'w') as f:
            f.write('soffice.bin\n')
        os.makedirs(os.path.join(self.tmp, '99'))
        with open(os.path.join(self.tmp, '99', 'comm'), 'w') as f:
            f.write('keepassxc\n')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_text(self):
        x = FakeX(['TARGETS', 'UTF8_STRING'], {'UTF8_STRING': 'hello world'.encode('utf-8')})
        r = oclip.build_record(x, 7, 'metadata', self.tmp)
        self.assertEqual((r['kind'], r['app'], r['title'], r['len']), ('text', 'soffice.bin', 'Report - LibreOffice Calc', 11))
        self.assertEqual(r['sha256'], hashlib.sha256(b'hello world').hexdigest())
        self.assertNotIn('preview', r)
        self.assertEqual(oclip.build_record(x, 7, 'preview', self.tmp)['preview'], 'hello world')

    def test_a_password_managers_copy_is_never_read(self):
        x = FakeX(['TARGETS', 'UTF8_STRING', 'x-kde-passwordManagerHint'], {'UTF8_STRING': b'hunter2'}, owner_pid=99)
        r = oclip.build_record(x, 7, 'preview', self.tmp)
        self.assertEqual((r['kind'], r['app']), ('excluded', 'keepassxc'))
        self.assertEqual(x.converted, [])
        self.assertNotIn('len', r)

    def test_files_links_pictures(self):
        p = os.path.join(self.tmp, 'a.xlsx')
        with open(p, 'wb') as f:
            f.write(b'12345')
        x = FakeX(['x-special/gnome-copied-files', 'UTF8_STRING'],
                  {'x-special/gnome-copied-files': ('copy\nfile://' + p.replace(os.sep, '/')).encode('utf-8')})
        r = oclip.build_record(x, 7, 'metadata', self.tmp)
        if os.sep == '/':
            self.assertEqual((r['kind'], r['count'], r['files'][0], r['bytes']), ('files', 1, {'n': 'a.xlsx', 's': 5}, 5))
        links = FakeX(['text/uri-list'], {'text/uri-list': b'https://example.com/a\n'})
        self.assertEqual(oclip.build_record(links, 7, 'metadata', self.tmp)['kind'], 'other')
        pic = FakeX(['TARGETS', 'image/png'], {'image/png': b'\x89PNG'})
        r = oclip.build_record(pic, 7, 'metadata', self.tmp)
        self.assertEqual(r['kind'], 'image')
        self.assertEqual(pic.converted, [])  # the picture is not pulled over X
        self.assertIsNone(oclip.build_record(FakeX([]), 7, 'metadata', self.tmp))

    def test_wayland_and_no_x11_say_not_supported_once(self):
        sent = []

        class Rec(object):
            def __init__(self, session_id=None):
                pass

            def add(self, r):
                sent.append(r)

        with mock.patch.object(oclip, 'Recorder', Rec), \
                mock.patch.dict(os.environ, {'XDG_SESSION_TYPE': 'wayland', 'WAYLAND_DISPLAY': 'wayland-0'}):
            self.assertEqual(oclip.main([]), 0)
        self.assertEqual([(r['kind'], r['fmt']) for r in sent], [('unsupported', 'wayland')])

        def no_x():
            raise OSError('libX11 or libXfixes is not installed')

        with mock.patch.object(oclip, 'Recorder', Rec), mock.patch.object(oclip, 'X11', no_x), \
                mock.patch.dict(os.environ, {'XDG_SESSION_TYPE': 'x11', 'DISPLAY': ':0'}), \
                mock.patch.object(sys, 'stderr'):
            self.assertEqual(oclip.main([]), 0)
        self.assertEqual(sent[-1]['fmt'], 'no_x11')


# ---------------------------------------------------------------- the collector, the installer, the unit, Setup
class CollectorTests(unittest.TestCase):
    def test_keep_pending(self):
        out, pending = oc.split_usb_pending([{'key': 'a'}], [{'key': 'b'}, {'key': 'c'}], max_events=2)
        self.assertEqual(([e['key'] for e in out], [e['key'] for e in pending]), (['a', 'b'], ['c']))
        out, pending = oc.split_usb_pending([{'key': 'a'}], [{'key': 'b'}], keep_pending=True)
        self.assertEqual(([e['key'] for e in out], [e['key'] for e in pending]), (['a', 'b'], ['a', 'b']))
        src = read('collectors', 'orbit_collect.py')
        self.assertIn("if '--keep-pending' in args:", src)
        self.assertIn('lock = usb_state_lock()', src)


class PackagingTests(unittest.TestCase):
    def test_python36_grammar_english_standard_library(self):
        for parts in (('updater', 'orbit_live.py'), ('clip', 'orbit_clip.py')):
            src = read(*parts)
            ast.parse(src, feature_version=(3, 6))
            self.assertNotRegex(src, r'(?i)\bclaude\b')
            for later in ('dataclass', 'capture_output', ':=', 'fromisoformat', 'TLSVersion', 'import requests'):
                self.assertNotIn(later, src, parts)
            self.assertNotRegex(src, r'\btext=True')

    def test_unit(self):
        unit = read('systemd', 'orbit-live.service')
        self.assertEqual(set(st.PLACEHOLDER_RE.findall(unit)), {'PYTHON'})
        rendered = st.render_text(unit, {'PYTHON': '/usr/bin/python3'})
        self.assertIn('ExecStart=/usr/bin/python3 -I /opt/orbit/updater/orbit_live.py', rendered)
        for line in ('Type=simple', 'Restart=always', 'RuntimeDirectory=orbit', 'RuntimeDirectoryMode=0755',
                     'NoNewPrivileges=yes', 'ProtectSystem=strict', 'ProtectHome=read-only', 'PrivateTmp=yes',
                     'WantedBy=multi-user.target'):
            self.assertRegex(unit, r'(?m)^%s$' % line)
        # Writable: only Orbit's own folders and the recorders' /run/orbit (the socket path stays usable).
        rw = [l.split('=', 1)[1].split() for l in unit.splitlines() if l.startswith('ReadWritePaths=')]
        self.assertEqual(rw, [['/var/lib/orbit', '-/var/log/orbit', '-/run/orbit']])
        caps = [l.split('=', 1)[1].split() for l in unit.splitlines() if l.startswith('CapabilityBoundingSet=')]
        self.assertEqual(caps, [['CAP_SETUID', 'CAP_SETGID', 'CAP_AUDIT_WRITE', 'CAP_KILL']])
        self.assertNotRegex(unit, r'(?m)^ProtectSystem=full$')
        self.assertEqual(os.path.dirname(ol.CLIP_SOCKET), '/run/orbit')
        self.assertTrue(ol.STATE_FILE.startswith('/var/lib/orbit/') and ol.CLIP_SPOOL.startswith('/var/lib/orbit/'))
        self.assertTrue(ol.LOG_FILE.startswith('/var/log/orbit/'))
        desktop = read('clip', 'orbit-clip.desktop')
        self.assertEqual(set(st.PLACEHOLDER_RE.findall(desktop)), {'PYTHON'})
        self.assertIn('Exec={{PYTHON}} -I /opt/orbit/clip/orbit_clip.py', desktop)
        self.assertRegex(desktop, r'(?m)^NoDisplay=true$')

    def test_installer_installs_starts_and_removes_it(self):
        sh = read('install-orbit-linux.sh')
        self.assertIn('"$SCRIPT_DIR/updater/orbit_live.py" "$PREFIX/updater/orbit_live.py"', sh)
        self.assertIn('for f in orbit_clip.py orbit-clip.desktop; do', sh)
        self.assertIn('do_run systemctl enable "$LIVE_UNIT"', sh)
        self.assertIn('do_run systemctl restart "$LIVE_UNIT"', sh)  # an update runs the new files at once
        self.assertIn('CLIP_AUTOSTART=/etc/xdg/autostart/orbit-clip.desktop', sh)
        self.assertRegex(sh, r'remove_live_service\n\s+do_run systemctl daemon-reload')  # -> uninstall
        self.assertIn('do_run systemctl disable --now "$LIVE_UNIT"', sh)
        self.assertRegex(sh, r'write_state\n\s+setup_update_timer\n\s+setup_live_service\n\s+self_check')

    def test_orbit_linux_setup_tells_orbit_live(self):
        spec = importlib.util.spec_from_file_location('orbit_linux_setup_live', os.path.join(LINUX, 'orbit-linux-setup.py'))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        src = read('orbit-linux-setup.py')
        self.assertRegex(src, r"log\.info\('Details sent \(state %s\)' % j\.get\('state'\)\)\n\s+mark_enrolled\(log\)")
        tmp = tempfile.mkdtemp()
        try:
            msgs = []

            class L(object):
                def info(self, m):
                    msgs.append(m)
            p = os.path.join(tmp, 'enrolled-at')
            mod.mark_enrolled(L(), p)
            with open(p) as f:
                self.assertRegex(f.read(), r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\n$')
            mod.mark_enrolled(L(), os.path.join(tmp, 'no', 'such', 'dir'))  # best effort
            self.assertTrue(msgs and 'Could not tell Orbit Live' in msgs[-1])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
