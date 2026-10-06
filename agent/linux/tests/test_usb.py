# -*- coding: utf-8 -*-
"""Unit tests of the Linux USB events (orbit.usb in agent/linux/collectors/orbit_collect.py): sysfs classification,
lsblk, the kernel log parser, and the reconciliation (plug, unplug, plugged in while off, plugged in and removed unseen).

Run:  python -m unittest discover -s agent/linux/tests -p "test_usb.py" -v
"""

import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'collectors'))

import orbit_collect as oc  # noqa: E402

NOW = 1790000000.0
SNAP = NOW - 60


def dev(port='1-2', vid='0781', pid='5567', serial='4C53', ifaces=None, removable='removable', product='Cruzer Blade',
        manufacturer='SanDisk', dev_class='00'):
    return {'port': port, 'vid': vid, 'pid': pid, 'serial': serial, 'removable': removable, 'product': product,
            'manufacturer': manufacturer, 'dev_class': dev_class,
            'ifaces': ifaces if ifaces is not None else [{'class': '08', 'subclass': '06', 'protocol': '50'}]}


def klog(ts, msg, port='1-2'):
    return '%.6f host kernel: usb %s: %s' % (ts, port, msg)


def plug_lines(ts, port='1-2', vid='0781', pid='5567', serial='4C53', product='Cruzer Blade', gone=None):
    out = [klog(ts, 'new high-speed USB device number 5 using xhci_hcd', port),
           klog(ts + .1, 'New USB device found, idVendor=%s, idProduct=%s, bcdDevice= 1.00' % (vid, pid), port),
           klog(ts + .1, 'Product: ' + product, port), klog(ts + .1, 'Manufacturer: SanDisk', port),
           klog(ts + .1, 'SerialNumber: ' + serial, port)]
    if gone:
        out.append(klog(gone, 'USB disconnect, device number 5', port))
    return out


class UsbTests(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(oc.usb_classify(dev()), 'storage')
        kb = dev(ifaces=[{'class': '03', 'subclass': '01', 'protocol': '01'}, {'class': '03', 'subclass': '00', 'protocol': '00'}])
        self.assertEqual(oc.usb_classify(kb), 'keyboard')
        self.assertEqual(oc.usb_classify(dev(ifaces=[{'class': '03', 'subclass': '01', 'protocol': '02'}])), 'mouse')
        self.assertEqual(oc.usb_classify(dev(ifaces=[{'class': '07', 'subclass': '01', 'protocol': '02'}])), 'printer')
        self.assertEqual(oc.usb_classify(dev(ifaces=[{'class': '06', 'subclass': '01', 'protocol': '01'}])), 'phone')
        self.assertEqual(oc.usb_classify(dev(ifaces=[{'class': '0e', 'subclass': '01', 'protocol': '00'}])), 'camera')
        self.assertEqual(oc.usb_classify(dev(ifaces=[{'class': '01', 'subclass': '01', 'protocol': '00'}])), 'audio')
        self.assertEqual(oc.usb_classify(dev(ifaces=[{'class': 'e0', 'subclass': '01', 'protocol': '01'}])), 'bluetooth')
        self.assertEqual(oc.usb_classify(dev(ifaces=[{'class': '09', 'subclass': '00', 'protocol': '00'}])), 'hub')

    def test_built_in_devices_are_left_out(self):
        entries = oc.usb_entries([dev(), dev(port='1-5', vid='04f2', pid='b6d0', serial=None, removable='fixed',
                                             ifaces=[{'class': '0e', 'subclass': '01', 'protocol': '00'}]),
                                  dev(port='1-6', vid='8087', pid='0a2b', ifaces=[{'class': 'e0', 'subclass': '01', 'protocol': '01'}]),
                                  dev(port='1-7', vid='05e3', pid='0608', ifaces=[{'class': '09', 'subclass': '00', 'protocol': '00'}],
                                      removable='unknown')], {})
        self.assertEqual([e['port'] for e in entries], ['1-2'])

    def test_entry_has_disk_details_and_unique_serial(self):
        lsblk = json.dumps({'blockdevices': [{'name': 'sdb', 'size': 32010928128, 'serial': None, 'vendor': 'SanDisk ', 'model': 'Cruzer Blade',
                                              'tran': 'usb', 'mountpoint': None, 'label': None, 'fstype': None,
                                              'children': [{'name': 'sdb1', 'mountpoint': '/media/ravi/PEN', 'label': 'PEN', 'fstype': 'vfat'}]},
                                             {'name': 'sda', 'size': 500107862016, 'tran': 'sata'}]})
        disks = oc.usb_parse_lsblk(lsblk, port_of=lambda name: '1-2' if name == 'sdb' else None)
        e = oc.usb_entries([dev()], disks)[0]
        self.assertEqual((e['size_bytes'], e['drive'], e['label'], e['fs'], e['unique_serial']),
                         (32010928128, '/media/ravi/PEN', 'PEN', 'vfat', True))
        self.assertEqual(e['name'], 'SanDisk Cruzer Blade')
        self.assertFalse(oc.usb_entries([dev(serial=None)], {})[0]['unique_serial'])

    def test_block_port_from_sysfs_path(self):
        p = '/sys/devices/pci0000:00/0000:00:14.0/usb1/1-2/1-2:1.0/host6/target6:0:0/6:0:0:0/block/sdb'
        self.assertEqual(oc.usb_block_port('sdb', realpath=lambda x: p), '1-2')
        self.assertIsNone(oc.usb_block_port('sda', realpath=lambda x: '/sys/devices/pci0000:00/0000:00:17.0/ata1/host0/block/sda'))

    def test_kernel_log_sessions(self):
        lines = plug_lines(NOW - 500, gone=NOW - 400) + plug_lines(NOW - 30, port='1-3', serial='XYZ', product='Other')
        s = oc.usb_parse_klog(lines)
        self.assertEqual(len(s), 2)
        self.assertEqual((s[0]['vid'], s[0]['pid'], s[0]['serial'], s[0]['product']), ('0781', '5567', '4C53', 'Cruzer Blade'))
        self.assertAlmostEqual(s[0]['end'], NOW - 400, places=3)
        self.assertIsNone(s[1]['end'])
        self.assertEqual(oc.usb_parse_klog(['garbage', '']), [])

    def run_rec(self, state, entries, sessions, now=NOW, boot_id='b1', boot_ts=NOW - 7200, user='ravi'):
        return oc.usb_reconcile(state, entries, sessions, now, boot_id, boot_ts, user)

    def base_state(self, entries, boot_id='b1', snap=SNAP):
        return {'snapshot_at': snap, 'boot_id': boot_id, 'present': {e['devid']: e for e in entries}, 'seen': {}}

    def test_first_run_is_a_baseline(self):
        e = oc.usb_entries([dev()], {})
        ev, st = self.run_rec(None, e, [])
        self.assertEqual(ev, [])
        self.assertIn(e[0]['devid'], st['present'])

    def test_plug_with_log_time_then_unplug(self):
        e = oc.usb_entries([dev()], {})
        sess = oc.usb_parse_klog(plug_lines(NOW - 20))
        ev, st = self.run_rec(self.base_state([]), e, sess)
        self.assertEqual([x['kind'] for x in ev], ['usb_connected'])
        self.assertEqual((ev[0]['detail']['source'], ev[0]['detail']['user'], ev[0]['detail']['serial']), ('log', 'ravi', '4C53'))
        self.assertTrue(ev[0]['title'].startswith('Pen drive SanDisk Cruzer Blade plugged in'))
        ev2, _ = self.run_rec(st, e, sess, now=NOW + 60)
        self.assertEqual(ev2, [])
        sess2 = oc.usb_parse_klog(plug_lines(NOW - 20, gone=NOW + 30))
        ev3, st3 = self.run_rec(dict(st, snapshot_at=NOW), [], sess2, now=NOW + 60)
        self.assertEqual([x['kind'] for x in ev3], ['usb_removed'])
        self.assertEqual(ev3[0]['detail']['source'], 'log')
        self.assertEqual(st3['present'], {})

    def test_plug_without_log_is_live(self):
        e = oc.usb_entries([dev()], {})
        ev, _ = self.run_rec(self.base_state([]), e, [])
        self.assertEqual((ev[0]['kind'], ev[0]['detail']['source']), ('usb_connected', 'live'))

    def test_plugged_while_off_is_at_boot_with_a_window(self):
        old = oc.usb_entries([dev(port='1-4', vid='046d', pid='c31c', serial=None,
                                  ifaces=[{'class': '03', 'subclass': '01', 'protocol': '01'}])], {})
        new = oc.usb_entries([dev()], {})
        boot = NOW - 100
        ev, _ = self.run_rec(self.base_state(old, boot_id='b0', snap=NOW - 30000), old + new,
                             oc.usb_parse_klog(plug_lines(boot + 5)), boot_id='b1', boot_ts=boot)
        self.assertEqual([x['kind'] for x in ev], ['usb_at_boot'])
        d = ev[0]['detail']
        self.assertEqual((d['source'], d['user']), ('boot', None))
        self.assertEqual(d['window_from'], oc.iso_or_none(NOW - 30000))
        self.assertEqual(d['window_to'], oc.iso_or_none(boot))

    def test_plugged_after_boot_grace_is_a_normal_connect(self):
        new = oc.usb_entries([dev()], {})
        boot = NOW - 600
        ev, _ = self.run_rec(self.base_state([], boot_id='b0', snap=NOW - 30000), new,
                             oc.usb_parse_klog(plug_lines(boot + 400)), boot_id='b1', boot_ts=boot)
        self.assertEqual((ev[0]['kind'], ev[0]['detail']['source']), ('usb_connected', 'log'))

    def test_removed_while_off(self):
        old = oc.usb_entries([dev()], {})
        ev, _ = self.run_rec(self.base_state(old, boot_id='b0', snap=NOW - 30000), [], [], boot_id='b1', boot_ts=NOW - 100)
        self.assertEqual((ev[0]['kind'], ev[0]['detail']['source']), ('usb_removed', 'boot'))

    def test_unseen_and_not_repeated(self):
        sess = oc.usb_parse_klog(plug_lines(NOW - 50, serial='Q1', product='Quick', gone=NOW - 40))
        ev, st = self.run_rec(self.base_state([]), [], sess)   # one minute: we were watching
        self.assertEqual([x['kind'] for x in ev], ['usb_connected', 'usb_removed'])
        ev2, _ = self.run_rec(dict(self.base_state([]), seen=st['seen']), [], sess)
        self.assertEqual(ev2, [])
        ev3, _ = self.run_rec(self.base_state([], snap=NOW - 3000), [], sess)   # the agent had been stopped: unseen
        self.assertEqual([x['kind'] for x in ev3], ['usb_unseen'])
        self.assertEqual(ev3[0]['detail']['window_to'], oc.iso_or_none(NOW - 40))

    def test_event_keys_are_stable_and_short(self):
        e = oc.usb_entries([dev()], {})
        a, _ = self.run_rec(self.base_state([]), e, [])
        b, _ = self.run_rec(self.base_state([]), e, [])
        self.assertEqual(a[0]['key'], b[0]['key'])
        self.assertRegex(a[0]['key'], r'^usb:connected:07815567:[0-9a-f]{12}:\d+$')

    def test_collect_usb_runs_without_linux(self):
        with tempfile.TemporaryDirectory() as d:
            old = (oc.STATE_DIR, oc.ROOT_DIR, oc.usb_read_sysfs, oc.run)
            try:
                oc.STATE_DIR = oc.ROOT_DIR = d
                oc.usb_read_sysfs = lambda base='': [dev()]
                oc.run = lambda args, timeout=5.0, cwd=None: (None, '')
                out = oc.collect_usb()
            finally:
                oc.STATE_DIR, oc.ROOT_DIR, oc.usb_read_sysfs, oc.run = old
        self.assertEqual((out['v'], out['present'], out['events']), (1, 1, []))


if __name__ == '__main__':
    unittest.main()
