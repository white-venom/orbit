# -*- coding: utf-8 -*-
"""Unit tests of the Linux collectors (agent/linux/collectors/orbit_collect.py).

Run from any OS (no Linux needed):  python -m unittest discover -s agent/linux/tests -v
The parsers get the sample command outputs in tests/samples/<distro>/ (Ubuntu 22.04 / 24.04, RHEL 9 / 8); every
item's JSON is checked against the field names of the Windows agent in docs/zabbix-items.md.
"""

import ast
import base64
import binascii
import io
import json
import os
import re
import socket
import struct
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
LINUX = os.path.dirname(HERE)
REPO = os.path.dirname(os.path.dirname(LINUX))
SAMPLES = os.path.join(HERE, 'samples')
sys.path.insert(0, os.path.join(LINUX, 'collectors'))

import orbit_collect as oc  # noqa: E402


def sample(distro, name, binary=False):
    with open(os.path.join(SAMPLES, distro, name), 'rb') as f:
        data = f.read()
    return data if binary else data.decode('utf-8')


def utmp_record(rtype, pid, line, user, host='', ts=0, addr=None, rid=''):
    """One record in the real 384-byte glibc struct utmp layout (x86-64 / ARM64)."""
    a = b'\0' * 16
    if addr:
        a = socket.inet_aton(addr) + b'\0' * 12
    return struct.pack(oc.UTMP_FMT, rtype, pid, line.encode(), rid.encode(), user.encode(), host.encode(), 0, 0, 0,
                       int(ts), int(round((ts - int(ts)) * 1e6)), a, b'\0' * 20)


def doc_example(key):
    """The first JSON example under "## <key> (" in docs/zabbix-items.md (the Windows agent's shape)."""
    with open(os.path.join(REPO, 'docs', 'zabbix-items.md'), encoding='utf-8') as f:
        text = f.read()
    m = re.search(r'^## ' + re.escape(key) + r' \(.*?\n```json\n(.*?)\n```', text, re.M | re.S)
    if not m:
        raise AssertionError('no example for %s in docs/zabbix-items.md' % key)
    return json.loads(m.group(1))


def ubuntu_inventory_raw(**over):
    tree = oc.parse_lsblk(sample('ubuntu2204', 'lsblk.json'))
    mounts = oc.select_mounts(sample('ubuntu2204', 'mounts'))
    raw = {
        'now': 1759640000.0,
        'hostname': 'br1-r2-pc05',
        'fqdn': None,
        'domain': None,
        'os_release': sample('ubuntu2204', 'os-release'),
        'dmi': {'sys_vendor': 'Gigabyte Technology Co., Ltd.', 'product_name': 'B760M H', 'bios_version': 'F7',
                'chassis_type': '3'},
        'identity': {'bios_serial': 'Default string', 'system_uuid': '03ff0210-04e0-0506-9e06-850700080009',
                     'baseboard_serial': 'Default string', 'source': 'root_data'},
        'installed_key': None,
        'nics': [{'name': 'enp3s0', 'mac': '10:FF:E0:06:9E:85', 'ifindex': 2, 'wireless': False, 'assign_type': '0'}],
        'devicetree_serial': None,
        'virt': 'none',
        'display_manager': True,
        'cpuinfo': sample('ubuntu2204', 'cpuinfo'),
        'cpu_count': 4,
        'meminfo': sample('ubuntu2204', 'meminfo'),
        'memory_modules': oc.parse_dmidecode_memory(sample('ubuntu2204', 'dmidecode17.txt')),
        'lsblk': sample('ubuntu2204', 'lsblk.json'),
        'mounts': mounts,
        'fs_sizes': {'/': (499 * oc.GIB, 401.25 * oc.GIB), '/boot': (1.9 * oc.GIB, 1.5 * oc.GIB),
                     '/data': (1834 * oc.GIB, 900 * oc.GIB)},
        'dev_knames': {'/dev/mapper/ubuntu--vg-ubuntu--lv': 'dm-1', '/dev/nvme0n1p2': 'nvme0n1p2', '/dev/sda1': 'sda1'},
        'smart': {'available': True, 'disks': {'nvme0n1': oc.parse_smartctl(sample('ubuntu2204', 'smartctl_nvme.json')),
                                               'sda': oc.parse_smartctl(sample('ubuntu2204', 'smartctl_sata.json'))}},
        'sessions': oc.logind_sessions(oc.parse_loginctl_show(sample('ubuntu2204', 'loginctl_show.txt')),
                                       now=1759640000.0, mono_now=4000.0),
        'btime': 1759550000.0,
        'uptime': '90000.52',
        'kernel': '6.5.0-28-generic',
        'machine': 'x86_64',
        'install_date': 1700000000.0,
        'edids': [],
        'input_devices': sample('ubuntu2204', 'input_devices'),
        'lpstat_v': sample('ubuntu2204', 'lpstat_v.txt'),
        'lpstat_d': sample('ubuntu2204', 'lpstat_d.txt'),
        'link_kinds': {'ethernet', 'wifi'},
        'iw_link': sample('ubuntu2204', 'iw_link.txt'),
        'mesh_node_id': 'node//' + 'A' * 64,
        'agent_version': '0.1.0',
        'root_data_age_s': 120,
    }
    del tree
    raw.update(over)
    return raw


def make_edid(maker='DEL', model='DELL P2419H', serial='CN0ABC12', year=2021):
    v = ((ord(maker[0]) - 64) << 10) | ((ord(maker[1]) - 64) << 5) | (ord(maker[2]) - 64)
    d = bytearray(128)
    d[0:8] = b'\x00\xff\xff\xff\xff\xff\xff\x00'
    d[8], d[9] = v >> 8, v & 0xFF
    d[16], d[17] = 10, year - 1990

    def desc(tag, text):
        b = bytearray(18)
        b[3] = tag
        t = (text.encode('ascii') + b'\n').ljust(13, b' ')
        b[5:18] = t[:13]
        return b
    d[54:72] = desc(0xFC, model)
    d[72:90] = desc(0xFF, serial)
    return bytes(d)


# ================================================================ identity

class IdentityTests(unittest.TestCase):
    def test_placeholder_serials_are_not_real(self):
        for v in (None, '', 'Default string', 'To be filled by O.E.M.', 'System Serial Number', '0', '0000000',
                  'None', 'N/A', 'Not Specified', 'xxxx', '...', '1234567890', '  default STRING  '):
            self.assertFalse(oc.is_real_id(v), v)
        for v in ('PF3ABCDE', '5CD1234XYZ', 'J0123456'):
            self.assertTrue(oc.is_real_id(v), v)

    def test_uuid_cleanup(self):
        self.assertEqual(oc.clean_uuid('03ff0210-04e0-0506-9e06-850700080009'), '03FF0210-04E0-0506-9E06-850700080009')
        for v in ('00000000-0000-0000-0000-000000000000', 'FFFFFFFF-FFFF-FFFF-FFFF-FFFFFFFFFFFF',
                  '03000200-0400-0500-0006-000700080009', '', None):
            self.assertIsNone(oc.clean_uuid(v), v)

    def test_device_key_order_like_windows(self):
        mac = '10:FF:E0:06:9E:85'
        self.assertEqual(oc.pick_device_key('PF3ABCDE', 'U-1', 'B-1', mac), ('PF3ABCDE', 'bios_serial'))
        self.assertEqual(oc.pick_device_key('Default string', 'U-1', 'B-1', mac), ('U-1', 'system_uuid'))
        self.assertEqual(oc.pick_device_key('0', None, 'MB123', mac), ('MB123', 'baseboard_serial'))
        self.assertEqual(oc.pick_device_key('0', None, 'Default string', mac, '10000000abcdef12'),
                         ('10000000abcdef12', 'devicetree_serial'))
        self.assertEqual(oc.pick_device_key(None, None, None, mac), (mac, 'mac'))
        self.assertEqual(oc.pick_device_key(None, None, None, None), (None, None))

    def test_first_physical_mac(self):
        nics = [{'name': 'wlp2s0', 'mac': 'a4:bb:6d:00:00:01', 'ifindex': 2, 'wireless': True, 'assign_type': '0'},
                {'name': 'enp4s0', 'mac': '10:ff:e0:06:9e:86', 'ifindex': 4, 'wireless': False, 'assign_type': '0'},
                {'name': 'enp3s0', 'mac': '10:ff:e0:06:9e:85', 'ifindex': 3, 'wireless': False, 'assign_type': '3'},
                {'name': 'bad', 'mac': '00:00:00:00:00:00', 'ifindex': 1, 'wireless': False, 'assign_type': '0'}]
        self.assertEqual(oc.pick_first_mac(nics), '10:FF:E0:06:9E:86')   # cable first; user-set MAC only last
        self.assertEqual(oc.pick_first_mac(nics[2:]), '10:FF:E0:06:9E:85')
        self.assertIsNone(oc.pick_first_mac([]))

    def test_chassis_and_role(self):
        self.assertEqual(oc.chassis_name([3], 'Gigabyte B760M H'), 'desktop')
        self.assertEqual(oc.chassis_name([23], 'Dell Inc. PowerEdge R650'), 'rack')
        self.assertEqual(oc.chassis_name([17], 'HPE ProLiant ML30'), 'server')
        self.assertEqual(oc.chassis_name([10], 'LENOVO 20XW'), 'laptop')
        self.assertEqual(oc.chassis_name([1], 'QEMU Standard PC (Q35 + ICH9, 2009)'), 'vm')
        self.assertEqual(oc.chassis_name([3], 'innotek GmbH VirtualBox'), 'vm')
        self.assertEqual(oc.chassis_name([1], 'Amazon EC2 t3.micro', 'amazon'), 'vm')
        self.assertEqual(oc.chassis_name([2], 'x'), 'unknown')
        self.assertEqual(oc.chassis_name([], 'x'), 'unknown')
        self.assertEqual(oc.chassis_name([12], 'x'), 'other')
        self.assertEqual(oc.detect_role('desktop', True), 'pc')
        self.assertEqual(oc.detect_role('desktop', False), 'server')
        self.assertEqual(oc.detect_role('laptop', False), 'pc')
        self.assertEqual(oc.detect_role('rack', True), 'server')
        self.assertEqual(oc.detect_role('vm', False), 'server')

    def test_installed_key_is_used_without_root_data(self):
        raw = ubuntu_inventory_raw(identity={'source': None}, installed_key='03FF0210-04E0-0506-9E06-850700080009')
        inv = oc.build_inventory(raw)
        self.assertEqual(inv['device_key'], '03FF0210-04E0-0506-9E06-850700080009')
        self.assertEqual(inv['device_key_source'], 'installed')
        self.assertIsNone(inv['copied_from'])   # without the serials no copy decision

    def test_copied_disk_image(self):
        """Lab bug L10: installed with another machine's key = a copy of that machine's disk image."""
        own = '03FF0210-04E0-0506-9E06-850700080009'
        other = 'A1B2C3D4-0000-1111-2222-333344445555'
        ident = {'bios_serial': 'Default string', 'system_uuid': own.lower(), 'baseboard_serial': 'MB-77',
                 'source': 'dmi'}
        nics = [{'name': 'enp3s0', 'mac': '10:FF:E0:06:9E:85'}, {'name': 'enp4s0', 'mac': '10:FF:E0:06:9E:86'}]
        self.assertEqual(oc.copied_from_key(other, ident, nics, own), other)
        self.assertIsNone(oc.copied_from_key(own, ident, nics, own))
        self.assertIsNone(oc.copied_from_key(own.lower() + ' ', ident, nics, own))   # another spelling
        self.assertIsNone(oc.copied_from_key('MB-77', ident, nics, own))             # another source of this machine
        self.assertIsNone(oc.copied_from_key('10:ff:e0:06:9e:86', ident, nics, own))  # MAC of a second card
        self.assertEqual(oc.copied_from_key('10:FF:E0:00:00:01', ident, nics, own), '10:FF:E0:00:00:01')
        self.assertIsNone(oc.copied_from_key('Default string', ident, nics, own))     # a placeholder decides nothing
        self.assertIsNone(oc.copied_from_key(other, {'source': None}, nics, own))     # serials not readable
        self.assertIsNone(oc.copied_from_key(None, ident, nics, own))

        inv = oc.build_inventory(ubuntu_inventory_raw(installed_key=other))
        self.assertEqual((inv['copied_from'], inv['identity_renewed']), (other, False))
        inv = oc.build_inventory(ubuntu_inventory_raw(installed_key=own, installed_copied_from=other))
        self.assertEqual((inv['copied_from'], inv['identity_renewed']), (other, True))   # repaired by the installer
        inv = oc.build_inventory(ubuntu_inventory_raw(installed_key=own))
        self.assertEqual((inv['copied_from'], inv['identity_renewed']), (None, False))


# ================================================================ inventory

class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.inv = oc.build_inventory(ubuntu_inventory_raw())

    def test_shape_matches_windows(self):
        win = doc_example('orbit.inventory')
        windows_only = {'windows_activation'}
        missing = set(win) - set(self.inv) - windows_only
        self.assertEqual(missing, set(), 'fields of the Windows inventory missing on Linux')
        self.assertEqual(set(win['os']) - set(self.inv['os']), set())
        self.assertEqual(set(win['disks'][0]) - set(self.inv['disks'][0]), set())
        self.assertEqual(set(win['memory_modules'][0]) - set(self.inv['memory_modules'][0]), set())
        self.assertEqual(set(win['physical_disks'][0]) - set(self.inv['physical_disks'][0]), set())
        self.assertNotIn('windows_activation', self.inv)
        json.dumps(self.inv)

    def test_values(self):
        inv = self.inv
        self.assertEqual(inv['device_key'], '03FF0210-04E0-0506-9E06-850700080009')
        self.assertEqual(inv['device_key_source'], 'system_uuid')
        self.assertTrue(inv['bios_serial_is_placeholder'])
        self.assertEqual(inv['chassis'], 'desktop')
        self.assertEqual(inv['chassis_types'], [3])
        self.assertEqual(inv['cpu'], '13th Gen Intel(R) Core(TM) i5-13400')
        self.assertEqual((inv['cpu_cores'], inv['cpu_threads']), (2, 4))
        self.assertEqual(inv['ram_gb'], 32.0)
        self.assertEqual(len(inv['memory_modules']), 2)
        self.assertEqual(inv['memory_modules'][0], {'slot': 'DIMM 0', 'size_gb': 16.0, 'speed_mhz': 4800,
                                                    'manufacturer': 'Corsair', 'serial': '00000000'})
        self.assertEqual(inv['os']['name'], 'Ubuntu 22.04.4 LTS')
        self.assertEqual(inv['os']['version'], '22.04')
        self.assertEqual(inv['os']['build'], '6.5.0-28-generic')
        self.assertEqual(inv['os']['family'], 'linux')
        self.assertEqual(inv['os']['architecture'], '64-bit')
        self.assertEqual(inv['os']['product_type'], 'workstation')
        self.assertEqual(inv['os']['last_boot_at'], oc.now_iso(1759550000.0))
        self.assertEqual(inv['uptime_seconds'], 90000)
        self.assertEqual(inv['logged_in_user'], 'sujeet')
        self.assertEqual(inv['role'], 'pc')
        self.assertEqual(inv['platform'], 'linux')

    def test_disks(self):
        d = dict((x['name'], x) for x in self.inv['disks'])
        self.assertEqual(sorted(d), ['/', '/boot', '/data'])
        self.assertEqual(self.inv['disks'][0]['name'], '/')
        self.assertEqual(d['/']['media'], 'nvme')
        self.assertEqual(d['/data']['media'], 'hdd')
        self.assertEqual((d['/']['size_gb'], d['/']['free_gb']), (499.0, 401.2))
        p = dict((x['name'], x) for x in self.inv['physical_disks'])
        self.assertEqual(sorted(p), ['nvme0n1', 'sda'])   # loop and DVD left out
        self.assertEqual(p['nvme0n1']['health'], 'healthy')
        self.assertEqual(p['nvme0n1']['wear_pct'], 6)
        self.assertEqual(p['nvme0n1']['temperature_c'], 41)
        self.assertEqual(p['sda']['health'], 'unhealthy')
        self.assertTrue(p['sda']['predict_failure'])
        self.assertEqual(p['sda']['read_errors'], 3)
        self.assertEqual(p['sda']['power_on_hours'], 32700)

    def test_peripherals_printers_network(self):
        self.assertEqual(self.inv['peripherals']['keyboards'], [{'name': 'Logitech USB Keyboard'}])
        self.assertEqual(self.inv['peripherals']['mice'], [{'name': 'Logitech USB Optical Mouse'}])
        names = [p['name'] for p in self.inv['printers']]
        self.assertEqual(names, ['HP_LaserJet_M404', 'Accounts_Canon', 'Epson_L3150'])
        self.assertTrue(self.inv['printers'][0]['default'] and self.inv['printers'][0]['network'])
        self.assertFalse(self.inv['printers'][2]['network'])
        self.assertNotIn('S3cretPass', json.dumps(self.inv))   # printer passwords never leave the PC
        self.assertEqual(self.inv['network_link']['kind'], 'both')
        self.assertEqual(self.inv['network_link']['wifi'], {'ssid': 'Office-5G', 'signal_pct': 72, 'band': '5 GHz',
                                                            'rx_mbps': 866.7, 'tx_mbps': 720.0})

    def test_monitor_from_edid(self):
        m = oc.parse_edid(make_edid())
        self.assertEqual(m, {'manufacturer': 'Dell', 'model': 'DELL P2419H', 'serial': 'CN0ABC12', 'year': 2021})
        self.assertIsNone(oc.parse_edid(b'\x00' * 128))
        inv = oc.build_inventory(ubuntu_inventory_raw(edids=[make_edid('GSM', 'LG FHD', '0000')]))
        self.assertEqual(inv['monitors'][0]['manufacturer'], 'LG')
        self.assertIsNone(inv['monitors'][0]['serial'])

    def test_server_vm_and_arm(self):
        raw = ubuntu_inventory_raw(dmi={'sys_vendor': 'QEMU', 'product_name': 'Standard PC (Q35 + ICH9, 2009)',
                                        'chassis_type': '1'}, display_manager=False, memory_modules=[],
                                   identity={'bios_serial': '', 'system_uuid': '', 'baseboard_serial': '',
                                             'source': 'root_data'})
        inv = oc.build_inventory(raw)
        self.assertEqual(inv['chassis'], 'vm')
        self.assertEqual(inv['role'], 'server')
        self.assertEqual(inv['os']['product_type'], 'server')
        self.assertEqual(inv['device_key'], '10:FF:E0:06:9E:85')
        self.assertEqual(inv['ram_gb'], 31.1)   # MemTotal when no module list
        arm = oc.build_inventory(ubuntu_inventory_raw(
            cpuinfo='processor\t: 0\nBogoMIPS\t: 108.00\nCPU part\t: 0xd08\n\nprocessor\t: 1\n',
            lscpu='Architecture: aarch64\nVendor ID: ARM\nModel name: Cortex-A72\n', machine='aarch64'))
        self.assertEqual(arm['cpu'], 'ARM Cortex-A72')
        self.assertEqual(arm['cpu_threads'], 2)

    def test_rhel_layout(self):
        tree = oc.parse_lsblk(sample('rhel9', 'lsblk.json'))
        mounts = oc.select_mounts(sample('rhel9', 'mounts'))
        self.assertEqual([m[1] for m in mounts], ['/', '/boot', '/home'])
        disks = oc.build_disks(mounts, tree, {'/': (70 * oc.GIB, 50 * oc.GIB), '/boot': (1 * oc.GIB, 0.7 * oc.GIB),
                                              '/home': (367 * oc.GIB, 300 * oc.GIB)},
                               {'/dev/mapper/rl-root': 'dm-0', '/dev/sda2': 'sda2', '/dev/mapper/rl-home': 'dm-2'})
        self.assertEqual([d['media'] for d in disks], ['ssd', 'ssd', 'ssd'])
        osr = oc.parse_os_release(sample('rhel9', 'os-release'))
        self.assertEqual((osr['ID'], osr['VERSION_ID'], osr['PRETTY_NAME']), ('rocky', '9.4', 'Rocky Linux 9.4 (Blue Onyx)'))

    def test_lsblk_old_util_linux(self):
        tree = oc.parse_lsblk(sample('rhel8', 'lsblk.json'))
        self.assertEqual(tree[0]['size'], 500107862016)
        self.assertIs(tree[0]['rota'], True)
        self.assertEqual(oc.media_of(tree[0]), 'hdd')
        self.assertEqual(oc.media_of(tree[1]), 'usb')
        self.assertEqual(oc.media_of(oc.parse_lsblk(sample('ubuntu2404', 'lsblk.json'))[0]), 'virtual')
        self.assertEqual(oc.parse_lsblk('not json'), [])

    def test_mounts_skip_noise(self):
        m = oc.select_mounts(sample('ubuntu2204', 'mounts'))
        self.assertEqual(m, [('/dev/mapper/ubuntu--vg-ubuntu--lv', '/', 'ext4'), ('/dev/nvme0n1p2', '/boot', 'ext4'),
                             ('/dev/sda1', '/data', 'ext4')])
        self.assertEqual([x[1] for x in oc.select_mounts(sample('ubuntu2404', 'mounts'))], ['/', '/boot'])


# ================================================================ network

class IpsTests(unittest.TestCase):
    def setUp(self):
        self.links = oc.parse_ip_addr(sample('ubuntu2204', 'ip_addr.json'))
        self.gw4, self.gw = oc.parse_proc_route(sample('ubuntu2204', 'proc_net_route'))
        self.gw6 = oc.parse_ipv6_route(sample('ubuntu2204', 'proc_ipv6_route'))
        info = {'enp3s0': {'model': 'Realtek Semiconductor Co., Ltd. RTL8111/8168/8411 PCI Express Gigabit Ethernet Controller',
                           'speed': 1000}}
        self.rows = oc.build_ips(self.links, self.gw4, self.gw6, info)

    def test_routes(self):
        self.assertEqual(self.gw4, {'enp3s0': '192.168.5.1'})
        self.assertEqual(self.gw, '192.168.5.1')
        self.assertEqual(self.gw6, {'enp3s0': 'fe80::1'})

    def test_rows(self):
        r = self.rows
        self.assertEqual(r[0]['ip'], '192.168.5.70')
        self.assertEqual(r[0]['gateway'], '192.168.5.1')
        self.assertEqual(r[0]['mac'], '10:FF:E0:06:9E:85')
        self.assertTrue(r[0]['dhcp'])
        self.assertEqual(r[0]['speed_mbps'], 1000)
        ips = [x['ip'] for x in r]
        self.assertEqual(ips, ['192.168.5.70', '10.8.0.2', '2401:4900:1c2a:7b1::70'])   # docker0 down, lo, fe80 out
        wg = r[1]
        self.assertIn('VPN', wg['description'])
        self.assertIsNone(wg['gateway'])
        self.assertEqual(r[2]['gateway'], 'fe80::1')

    def test_shape_matches_windows(self):
        win = doc_example('orbit.ips')[0]
        self.assertEqual(set(win) - set(self.rows[0]), set())

    def test_virtual_adapter_words_match_backend_filter(self):
        backend_re = re.compile(
            r"\b(vpn|tap|tun|wireguard|wg\d*|openvpn|forti\w*|sophos|anyconnect|globalprotect|pangp|zerotier|tailscale|"
            r"hamachi|nordlynx|ppp|wan miniport|host-only|default switch|wsl|vmnet\d*|vmware network adapter|npcap|"
            r"bluetooth)\b", re.I)   # copy of backend/app/agent_networks.py VIRTUAL_ADAPTER_RE
        for name in ('tun0', 'wg0', 'docker0', 'br-0a1b2c3d4e5f', 'virbr0', 'vboxnet0', 'tailscale0', 'ppp0'):
            text = '%s %s' % (name, oc.iface_description(name))
            self.assertTrue(backend_re.search(text), name)
        self.assertFalse(backend_re.search('enp3s0 ' + oc.iface_description('enp3s0', 'Intel Ethernet I219-LM')))

    def test_text_fallback(self):
        addr = ('1: lo    inet 127.0.0.1/8 scope host lo\\       valid_lft forever preferred_lft forever\n'
                '2: enp3s0    inet 192.168.5.70/24 brd 192.168.5.255 scope global dynamic noprefixroute enp3s0\\       '
                'valid_lft 86234sec preferred_lft 86234sec\n')
        link = ('1: lo: <LOOPBACK,UP,LOWER_UP> mtu 65536 qdisc noqueue state UNKNOWN mode DEFAULT group default qlen 1000\\'
                '    link/loopback 00:00:00:00:00:00 brd 00:00:00:00:00:00\n'
                '2: enp3s0: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 qdisc fq_codel state UP mode DEFAULT group default '
                'qlen 1000\\    link/ether 10:ff:e0:06:9e:85 brd ff:ff:ff:ff:ff:ff\n')
        links = oc.parse_ip_addr(addr, link)
        rows = oc.build_ips(links, {'enp3s0': '192.168.5.1'}, {})
        self.assertEqual([(x['ip'], x['mac'], x['dhcp']) for x in rows], [('192.168.5.70', '10:FF:E0:06:9E:85', True)])


class NeighborTests(unittest.TestCase):
    def test_filters_like_windows(self):
        links = oc.parse_ip_addr(sample('ubuntu2204', 'ip_addr.json'))
        rows = oc.parse_ip_neigh(sample('ubuntu2204', 'ip_neigh.json'))
        out = oc.build_neighbors(rows, links, 'ip', now=1759640000)
        got = [(n['ip'], n['state']) for n in out['neighbors']]
        self.assertEqual(got, [('192.168.5.1', 'reachable'), ('192.168.5.4', 'stale'), ('192.168.5.120', 'stale'),
                               ('192.168.5.2', 'permanent')])
        self.assertEqual(out['neighbors'][0], {'ip': '192.168.5.1', 'mac': '68:CC:AE:C4:26:D2', 'state': 'reachable',
                                               'interface': 'enp3s0'})
        win = doc_example('orbit.neighbors')
        self.assertEqual(set(win) - set(out), set())
        self.assertEqual(set(win['neighbors'][0]) - set(out['neighbors'][0]), set())

    def test_text_and_proc_fallbacks(self):
        txt = ('192.168.5.1 dev enp3s0 lladdr 68:cc:ae:c4:26:d2 REACHABLE\n'
               '192.168.5.7 dev enp3s0 lladdr 70:85:c2:aa:bb:cd router STALE\n'
               '192.168.5.99 dev enp3s0 FAILED\n')
        self.assertEqual(oc.parse_ip_neigh(txt), [('192.168.5.1', '68:CC:AE:C4:26:D2', 'reachable', 'enp3s0'),
                                                  ('192.168.5.7', '70:85:C2:AA:BB:CD', 'stale', 'enp3s0')])
        arp = ('IP address       HW type     Flags       HW address            Mask     Device\n'
               '192.168.5.1      0x1         0x2         68:cc:ae:c4:26:d2     *        enp3s0\n'
               '192.168.5.9      0x1         0x0         00:00:00:00:00:00     *        enp3s0\n'
               '192.168.5.2      0x1         0x6         70:85:c2:aa:bb:cc     *        enp3s0\n')
        self.assertEqual(oc.parse_proc_arp(arp), [('192.168.5.1', '68:CC:AE:C4:26:D2', 'stale', 'enp3s0'),
                                                  ('192.168.5.2', '70:85:C2:AA:BB:CC', 'permanent', 'enp3s0')])


class InternetTests(unittest.TestCase):
    def test_rule_same_as_windows(self):
        s = oc.internet_state
        self.assertEqual(s({'tcp_1_1_1_1': True, 'tcp_8_8_8_8': True}), 'internet_ok')
        self.assertEqual(s({'tcp_1_1_1_1': True, 'http_msft': True}), 'internet_ok')
        self.assertEqual(s({'tcp_8_8_8_8': True}), 'lan_only')
        self.assertEqual(s({'gateway_ping': True}), 'lan_only')
        self.assertEqual(s({'gateway_arp': True}), 'lan_only')
        self.assertEqual(s({}), 'offline')
        self.assertEqual(s({'tcp_1_1_1_1': True, 'tcp_8_8_8_8': True}, has_ip=False), 'offline')

    def test_detail_shape(self):
        with open(os.path.join(REPO, 'docs', 'zabbix-items.md'), encoding='utf-8') as f:
            m = re.search(r'^(\{"ip":.*"state":.*\})$', f.read(), re.M)
        win = json.loads(m.group(1))
        self.assertEqual(set(win['checks']), set(oc.INTERNET_CHECKS))
        self.assertEqual(set(win), {'ip', 'gateway', 'checks', 'state'})   # check_internet's info + state


class PortsTests(unittest.TestCase):
    def test_root_output(self):
        rows = oc.parse_ss(sample('ubuntu2204', 'ss.txt'))
        got = [(r['proto'], r['port'], r['address'], r['process']) for r in rows]
        self.assertEqual(got, [('tcp', 22, '0.0.0.0', 'sshd'), ('tcp', 22, '::', 'sshd'),
                               ('tcp', 53, '127.0.0.53', 'systemd-resolve'), ('tcp', 80, '0.0.0.0', 'apache2'),
                               ('tcp', 631, '127.0.0.1', 'cupsd'), ('udp', 53, '127.0.0.53', 'systemd-resolve'),
                               ('udp', 5353, '0.0.0.0', 'avahi-daemon'), ('udp', 5353, '::', 'avahi-daemon')])
        self.assertEqual(rows[0]['pid'], 1001)
        self.assertEqual(set(doc_example('orbit.ports')[0]) - set(rows[0]), set())

    def test_zabbix_user_output_gets_names_from_root_data(self):
        own = oc.parse_ss(sample('ubuntu2204', 'ss_zabbix_user.txt'))
        self.assertTrue(all(r['process'] is None for r in own))
        merged = oc.merge_ports(own, oc.parse_ss(sample('ubuntu2204', 'ss.txt')))
        by = dict(((r['proto'], r['port'], r['address']), r) for r in merged)
        self.assertEqual(by[('tcp', 22, '0.0.0.0')]['process'], 'sshd')
        self.assertIsNone(by[('tcp', 9000, '0.0.0.0')]['process'])   # opened after root's last list

    def test_ubuntu2404(self):
        rows = oc.parse_ss(sample('ubuntu2404', 'ss.txt'))
        self.assertIn(('udp', 68, '10.0.2.15'), [(r['proto'], r['port'], r['address']) for r in rows])
        self.assertIn(('tcp', 631, '::1'), [(r['proto'], r['port'], r['address']) for r in rows])


# ================================================================ software

class SoftwareTests(unittest.TestCase):
    def test_dpkg_and_snap(self):
        items = oc.build_software({'dpkg': sample('ubuntu2204', 'dpkg.txt'),
                                   'extended_states': sample('ubuntu2204', 'extended_states'),
                                   'dpkg_dates': {'anydesk': '2026-09-30'},
                                   'snap': sample('ubuntu2204', 'snap.txt')})
        names = [i['name'] for i in items]
        self.assertEqual(names, ['anydesk', 'apt', 'firefox', 'gnome-42-2204', 'google-chrome-stable',
                                 'libreoffice-writer', 'openssh-server', 'qbittorrent', 'teamviewer', 'zabbix-agent2',
                                 'zoom-client'])
        by = dict((i['name'], i) for i in items)
        self.assertEqual(by['anydesk']['publisher'], 'philandro Software GmbH')
        self.assertEqual(by['anydesk']['installed_on'], '2026-09-30')
        self.assertEqual(by['apt']['publisher'], 'Ubuntu')
        self.assertEqual(by['qbittorrent']['publisher'], 'Debian')
        self.assertEqual(by['zoom-client']['publisher'], 'zoom')
        self.assertEqual(by['firefox']['publisher'], 'mozilla')
        self.assertEqual(by['teamviewer']['scope'], 'machine')
        self.assertEqual(set(doc_example('orbit.software')[0]) - set(items[0]), set())

    def test_rpm(self):
        items = oc.build_software({'rpm': sample('rhel9', 'rpm.txt')})
        names = [i['name'] for i in items]
        self.assertNotIn('gpg-pubkey', names)
        self.assertIn('kernel-core', names)
        by = dict((i['name'], i) for i in items)
        self.assertEqual(by['google-chrome-stable']['publisher'], 'Google LLC')
        self.assertEqual(by['zabbix-agent2']['version'], '7.0.31-release1.el9')
        self.assertRegex(by['bash']['installed_on'], r'^2024-05-2\d$')

    def test_size_guard_keeps_third_party(self):
        lines = ['lib%04d-%s\t1.%d-1ubuntu1\tUbuntu Developers <x@ubuntu.com>\tii \tamd64' % (i, 'x' * 20, i)
                 for i in range(1500)]
        lines += ['tool%04d\t2.%d-1\tUbuntu Developers <x@ubuntu.com>\tii \tamd64' % (i, i) for i in range(1200)]
        lines += ['anydesk\t6.3.2\tphilandro Software GmbH <info@anydesk.com>\tii \tamd64']
        items = oc.build_software({'dpkg': '\n'.join(lines), 'dpkg_dates': dict(('tool%04d' % i, '2026-01-01')
                                                                                for i in range(1200))})
        self.assertLessEqual(oc.json_size(items), oc.MAX_JSON)
        names = set(i['name'] for i in items)
        self.assertIn('anydesk', names)
        self.assertFalse(any(n.startswith('lib') for n in names))
        self.assertEqual([i for i in items if i['name'] == 'anydesk'][0]['publisher'], 'philandro Software GmbH')

    def test_noise_filter_keeps_apps(self):
        for keep in ('libreoffice-writer', 'anydesk', 'teamviewer', 'google-chrome-stable', 'linux-image-generic',
                     'openssh-server', 'qbittorrent'):
            self.assertIsNone(oc.NOISE_PKG_RE.match(keep), keep)
        for drop in ('libc6', 'python3-apt', 'fonts-dejavu-core', 'linux-modules-6.5.0-28-generic', 'kernel-modules',
                     'gir1.2-gtk-3.0', 'perl-Carp', 'gnome-control-center-data', 'iwlwifi-firmware'):
            self.assertIsNotNone(oc.NOISE_PKG_RE.match(drop), drop)


# ================================================================ sessions / users / idle

class SessionTests(unittest.TestCase):
    NOW = 1759640000.0
    MONO = 4000.0

    def sessions(self, distro='ubuntu2204'):
        return oc.logind_sessions(oc.parse_loginctl_show(sample(distro, 'loginctl_show.txt')), now=self.NOW,
                                  mono_now=self.MONO)

    def test_logind_filter(self):
        self.assertEqual(oc.parse_loginctl_list(sample('ubuntu2204', 'loginctl_list.txt')), ['2', '14', 'c1', '31'])
        self.assertEqual(oc.parse_loginctl_list(sample('ubuntu2404', 'loginctl_list.txt')), ['3', '5', '6'])
        s = self.sessions()
        self.assertEqual([x['sid'] for x in s], ['2', '14'])   # greeter and cron session left out
        self.assertEqual(s[1]['remote_host'], '192.168.5.101')
        self.assertAlmostEqual(s[1]['logon_ts'], self.NOW - (self.MONO - 3601.234567), places=3)
        s2 = self.sessions('ubuntu2404')
        self.assertEqual([x['sid'] for x in s2], ['3', '5'])   # the systemd 256 "manager" session left out

    def test_session_numbers(self):
        self.assertEqual(oc.session_number('14'), 14)
        self.assertEqual(oc.session_number('c2'), 1000002)
        self.assertTrue(2000000 <= oc.session_number('weird-id') < 3000000)
        self.assertEqual(oc.session_number('weird-id'), oc.session_number('weird-id'))

    def test_users_document(self):
        s = self.sessions()
        procs = [
            {'pid': 1890, 'uid': 1000, 'name': 'gnome-shell', 'ticks': 5000, 'start': 100, 'rss_pages': 100000,
             'cgroup': '0::/user.slice/user-1000.slice/session-2.scope\n'},
            {'pid': 2500, 'uid': 1000, 'name': 'chrome', 'ticks': 9000, 'start': 200, 'rss_pages': 200000,
             'cgroup': '0::/user.slice/user-1000.slice/user@1000.service/app.slice/app-gnome-google-chrome-2500.scope\n'},
            {'pid': 2501, 'uid': 1000, 'name': 'chrome', 'ticks': 1000, 'start': 210, 'rss_pages': 50000,
             'cgroup': '0::/user.slice/user-1000.slice/user@1000.service/app.slice/app-gnome-google-chrome-2500.scope\n'},
            {'pid': 40211, 'uid': 0, 'name': 'sshd', 'ticks': 10, 'start': 300, 'rss_pages': 2000,
             'cgroup': '0::/user.slice/user-1001.slice/session-14.scope\n'},
            {'pid': 40300, 'uid': 1001, 'name': 'bash', 'ticks': 5, 'start': 310, 'rss_pages': 1000,
             'cgroup': '0::/user.slice/user-1001.slice/session-14.scope\n'},
            {'pid': 40400, 'uid': 1001, 'name': 'python3', 'ticks': 700, 'start': 320, 'rss_pages': 30000,
             'cgroup': '0::/user.slice/user-1001.slice/session-14.scope\n'},
            {'pid': 900, 'uid': 0, 'name': 'cron', 'ticks': 50, 'start': 10, 'rss_pages': 500,
             'cgroup': '0::/system.slice/cron.service\n'},
            {'pid': 2, 'uid': 0, 'name': 'kthreadd', 'ticks': 0, 'start': 0, 'rss_pages': 0, 'cgroup': '0::/\n'},
        ]
        by_sid = oc.assign_processes(s, procs)
        self.assertEqual(sorted(p['pid'] for p in by_sid['2']), [1890, 2500, 2501])
        self.assertEqual(sorted(p['pid'] for p in by_sid['14']), [40211, 40300, 40400])
        cpu = {1890: 600, 2500: 1200, 2501: 0, 40211: 0, 40300: 0, 40400: 3000}   # ticks in a 60 s window
        conns = oc.tcp_established_by_uid([sample('ubuntu2204', 'proc_net_tcp')])
        self.assertEqual(conns, {0: 1, 1000: 2})
        idle = {'2': 0, '14': 1200}
        doc = oc.build_users(s, by_sid, cpu, self.NOW, 4, 31853, conns, 'br1-r2-pc05',
                             idle_fn=lambda x: idle[x['sid']], cpu_window_s=60.0, cpu_note=None, page_size=4096, clk=100)
        win = doc_example('orbit.users')
        self.assertEqual(set(win) - set(doc), set())
        self.assertEqual(set(win['users'][0]) - set(doc['users'][0]), set())
        u = dict((x['username'], x) for x in doc['users'])
        self.assertEqual(u['sujeet']['state'], 'active')
        self.assertEqual(u['pankaj']['state'], 'idle')                 # 20 min without input
        self.assertEqual(u['pankaj']['client_ip'], '192.168.5.101')
        self.assertEqual(u['pankaj']['winstation'], 'pts/0')
        self.assertEqual(u['sujeet']['process_count'], 3)
        self.assertAlmostEqual(u['sujeet']['cpu_pct'], 7.5)            # (600 + 1200) / 100 / 60 / 4 * 100
        self.assertAlmostEqual(u['pankaj']['cpu_pct'], 12.5)
        self.assertEqual(u['sujeet']['connections'], 2)
        self.assertEqual(u['sujeet']['top_apps'][0]['name'], 'chrome')
        self.assertEqual(u['sujeet']['top_apps'][0]['count'], 2)
        self.assertEqual([p['name'] for p in u['pankaj']['processes']], ['python3'])   # sshd, bash = noise
        self.assertIsNone(u['sujeet']['gpu_pct'])
        self.assertEqual(doc['cpu_window_s'], 60.0)
        sessions_win = doc_example('orbit.sessions')[0]
        self.assertEqual(set(sessions_win) - set(doc['users'][0]), set())

    def test_closing_session_is_disconnected(self):
        s = self.sessions('ubuntu2404')
        ravi = [x for x in s if x['user'] == 'ravi'][0]
        self.assertEqual(oc.session_state(ravi, 30), 'disconnected')
        doc = oc.build_users(s, {}, None, self.NOW, 2, 4000, None, 'orbit-lab', idle_fn=lambda x: 30)
        r = [x for x in doc['users'] if x['username'] == 'ravi'][0]
        self.assertEqual(r['client_name'], 'br1-r2-pc05.office.lan')
        self.assertIsNone(r['client_ip'])
        self.assertIsNone(r['connections'])

    def test_idle_only_for_desktop_sessions(self):
        s = self.sessions()
        out = oc.build_idle(s, self.NOW, idle_fn=lambda x: 42)
        self.assertEqual(out, [{'user': 'sujeet', 'session_id': 2, 'last_input_at': oc.now_iso(self.NOW - 42),
                                'idle_seconds': 42}])
        self.assertEqual(set(doc_example('orbit.idle')[0]) - set(out[0]), set())
        self.assertEqual(oc.build_idle(self.sessions('ubuntu2404'), self.NOW, idle_fn=lambda x: 42), [])   # server

    def test_session_idle_sources(self):
        g = {'type': 'wayland', 'idle_hint': True, 'idle_since_ts': self.NOW - 300}
        self.assertEqual(oc.session_idle(g, self.NOW), 300)
        self.assertEqual(oc.session_idle({'type': 'x11', 'idle_hint': False}, self.NOW), 0)
        self.assertEqual(oc.session_idle({'type': 'tty', 'tty': 'pts/0'}, self.NOW, tty_idle_fn=lambda t, n: 77), 77)
        self.assertIsNone(oc.session_idle({'type': 'unspecified'}, self.NOW))

    def test_cpu_window_from_previous_sample(self):
        # boot 20000 s ago; pid 11 started 19950 s after boot (50 s ago), pid 12 long ago but missing from the sample
        procs = [{'pid': 10, 'ticks': 500, 'start': 1000}, {'pid': 11, 'ticks': 40, 'start': 1995000},
                 {'pid': 12, 'ticks': 900, 'start': 2000}]
        prev = {'at': self.NOW - 60, 'p': {'10': [1000, 200]}}
        (delta, window), note = oc.cpu_window(prev, self.NOW, procs, 100, self.NOW - 20000)
        self.assertEqual(delta, {10: 300, 11: 40})   # pid 11 started after the previous run; 12 unknown
        self.assertEqual((window, note), (60, None))
        self.assertEqual(oc.cpu_window(None, self.NOW, procs, 100, 0), (None, 'no sample from a previous run'))
        self.assertEqual(oc.cpu_window({'at': self.NOW - 2000, 'p': {}}, self.NOW, procs, 100, 0)[1],
                         'previous sample 2000 s old')

    def test_proc_stat(self):
        line = '4521 (Web Content) S 4400 4400 4400 0 -1 4194560 1 0 0 0 1500 300 0 0 20 0 30 0 123456 0 25600 ' \
               '18446744073709551615 1 1 0 0 0 0 0 0 0 0 0 0 17 3 0 0 0 0 0\n'
        self.assertEqual(oc.parse_proc_stat(line), ('Web Content', 1800, 123456, 25600))
        self.assertIsNone(oc.parse_proc_stat('garbage'))

    def test_utmp_fallback(self):
        data = utmp_record(7, 501, 'tty1', 'sujeet', '', 1759600000) + \
            utmp_record(7, 502, 'pts/3', 'pankaj', '192.168.5.101', 1759600100, '192.168.5.101') + \
            utmp_record(7, 503, 'pts/4', 'sujeet', ':0', 1759600200) + \
            utmp_record(8, 400, 'tty2', '', '', 1759600300)
        s = oc.utmp_sessions(oc.parse_utmp(data))
        self.assertEqual([(x['user'], x['tty'], x['remote']) for x in s], [('sujeet', 'tty1', False),
                                                                          ('pankaj', 'pts/3', True)])
        self.assertEqual(s[0]['seat'], 'seat0')

    def test_users_size_guard(self):
        procs = [{'name': 'p%03d' % i, 'title': None, 'cpu_pct': 0.1, 'mem_mb': 1.0, 'count': 1} for i in range(300)]
        doc = {'v': 1, 'users': [{'processes': list(procs), 'top_apps': list(procs[:8])} for _ in range(5)]}
        out = oc.size_guard_users(doc, limit=20000)
        self.assertLessEqual(oc.json_size(out), 20000)


# ================================================================ logons

class LogonTests(unittest.TestCase):
    def wtmp(self):
        return (utmp_record(2, 0, '~', 'reboot', '6.5.0-28-generic', 1759600000) +
                utmp_record(1, 51, '~', 'runlevel', '6.5.0-28-generic', 1759600005) +
                utmp_record(6, 900, 'tty1', 'LOGIN', '', 1759600010) +
                utmp_record(7, 1890, 'tty2', 'sujeet', 'tty2', 1759600100) +
                utmp_record(7, 40211, 'pts/0', 'pankaj', '192.168.5.101', 1759600200, '192.168.5.101') +
                utmp_record(7, 40500, 'pts/1', 'sujeet', ':0', 1759600250) +
                utmp_record(8, 40211, 'pts/0', '', '', 1759603800) +
                utmp_record(7, 41000, 'pts/0', 'ravi', 'br1-r2-pc05', 1759604000) +
                utmp_record(2, 0, '~', 'reboot', '6.5.0-28-generic', 1759610000) +
                utmp_record(7, 1900, 'tty2', 'sujeet', 'tty2', 1759610100) +
                utmp_record(1, 0, '~~', 'shutdown', '6.5.0-28-generic', 1759620000))

    def test_wtmp_events(self):
        ev = oc.wtmp_events(oc.parse_utmp(self.wtmp()), 'br1-r2-pc05')
        got = [(e['event'], e['user'], e['logon_type'], e['method'], int(e['ts'])) for e in ev]
        self.assertEqual(got, [('logon', 'sujeet', 2, 'console', 1759600100),
                               ('logon', 'pankaj', 10, 'ssh', 1759600200),
                               ('logoff', 'pankaj', 10, 'ssh', 1759603800),
                               ('logon', 'ravi', 10, 'ssh', 1759604000),
                               ('logon', 'sujeet', 2, 'console', 1759610100),
                               ('logoff', 'sujeet', 2, 'console', 1759620000)])
        pank = ev[1]
        self.assertEqual((pank['source_ip'], pank['source_host'], pank['logon_id']), ('192.168.5.101', None, '0x9d13'))
        self.assertEqual(ev[2]['logon_id'], '0x9d13')        # the logoff carries the logon's id
        self.assertEqual(ev[3]['source_host'], 'br1-r2-pc05')
        out = oc.logon_out(pank)
        self.assertEqual(set(doc_example('orbit.logons')[0]) - set(out), set())
        self.assertEqual(out['at'], oc.now_iso(1759600200))

    def test_btmp_and_journal(self):
        data = utmp_record(6, 0, 'ssh:notty', 'admin', '203.0.113.50', 1759641001, '203.0.113.50') + \
            utmp_record(6, 0, 'tty1', 'sujeet', '', 1759641300)
        ev = oc.btmp_events(oc.parse_utmp(data), 'h')
        self.assertEqual([(e['event'], e['user'], e['logon_type'], e['source_ip']) for e in ev],
                         [('failed', 'admin', 10, '203.0.113.50'), ('failed', 'sujeet', 2, None)])
        j = oc.journal_failed_events(sample('ubuntu2204', 'journal_auth.jsonl').splitlines(), 'h')
        self.assertEqual([(e['user'], e['logon_type'], e['source_ip'], e['method']) for e in j],
                         [('admin', 10, '203.0.113.50', 'ssh'), ('pankaj', 10, '192.168.5.101', 'ssh'),
                          ('sujeet', 2, None, 'console'), ('root', 10, '198.51.100.9', 'ssh')])   # sudo is not a logon

    def test_cursor_per_source(self):
        now = 1759620100.0
        ev = oc.wtmp_events(oc.parse_utmp(self.wtmp()), 'h')
        failed = [{'ts': 1759604100.0, 'event': 'failed', 'user': 'x', 'domain': 'h', 'logon_type': 10,
                   'source_ip': '203.0.113.9', 'source_host': None, 'logon_id': None, 'method': 'ssh', 'line': 'ssh:notty'}]
        first, cur = oc.select_new_events({'wtmp': ev}, {}, now)
        self.assertEqual(len(first), 6)
        again, cur2 = oc.select_new_events({'wtmp': ev}, cur, now)
        self.assertEqual(again, [])                                       # nothing twice
        # failed logons arrive later (root data every 5 min) with an older time: still sent once
        late, cur3 = oc.select_new_events({'wtmp': ev, 'failed': failed}, cur2, now)
        self.assertEqual([e['user'] for e in late], ['x'])
        self.assertEqual(oc.select_new_events({'wtmp': ev, 'failed': failed}, cur3, now)[0], [])
        capped, c4 = oc.select_new_events({'wtmp': ev}, {}, now, max_events=2)
        self.assertEqual(len(capped), 2)
        rest, _ = oc.select_new_events({'wtmp': ev}, c4, now)
        self.assertEqual(len(rest), 4)
        old = {'wtmp': {'at': now - 30 * 86400, 'keys': []}}
        self.assertEqual(len(oc.select_new_events({'wtmp': ev}, old, now)[0]), 6)   # stale cursor: last 24 h


# ================================================================ security

class SecurityTests(unittest.TestCase):
    def test_updates(self):
        self.assertEqual(oc.parse_apt_upgradable(sample('ubuntu2204', 'apt_upgradable.txt')), (4, 2))
        self.assertEqual(oc.parse_dnf_check_update(sample('rhel9', 'dnf_check_update.txt')), 5)
        self.assertEqual(oc.parse_dnf_updateinfo(sample('rhel9', 'dnf_updateinfo.txt')), 4)
        t = oc.parse_dpkg_log_last('2026-09-24 09:58:23 startup archives unpack\n'
                                   '2026-09-24 09:58:23 upgrade openssl:amd64 3.0.2-0ubuntu1.17 3.0.2-0ubuntu1.18\n'
                                   '2026-09-24 09:58:30 status installed openssl:amd64 3.0.2-0ubuntu1.18\n')
        self.assertEqual(time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t)), '2026-09-24 09:58:23')

    def test_firewall(self):
        fw = oc.firewall_summary(ufw_text=sample('ubuntu2204', 'ufw_status.txt'))
        self.assertEqual((fw['tool'], fw['enabled'], fw['rules']), ('ufw', True, 3))
        nft = oc.firewall_summary(nft_text=sample('rhel9', 'nft_ruleset.txt'))
        self.assertEqual((nft['tool'], nft['enabled'], nft['rules']), ('nftables', True, 6))
        self.assertEqual(oc.firewall_summary(firewalld_active=True)['tool'], 'firewalld')
        off = oc.firewall_summary(ufw_text='Status: inactive\n', ipt_text='-P INPUT ACCEPT\n-P FORWARD DROP\n'
                                                                          '-A FORWARD -j DOCKER-USER\n')
        self.assertEqual((off['tool'], off['enabled']), ('ufw', False))
        ipt = oc.firewall_summary(ipt_text='-P INPUT DROP\n-A INPUT -i lo -j ACCEPT\n')
        self.assertEqual((ipt['tool'], ipt['enabled'], ipt['rules'], ipt['input_policy']), ('iptables', True, 1, 'drop'))
        self.assertEqual(oc.firewall_summary(nft_text='table inet x {\n}\n')['tool'], 'none')
        self.assertEqual(oc.firewall_summary()['tool'], 'unknown')

    def test_admins(self):
        texts = [sample('ubuntu2204', 'sudoers'), sample('ubuntu2204', 'sudoers.d-90-orbit-test')]
        sud = oc.parse_sudoers(texts)
        self.assertEqual(sud, {'users': ['deploy'], 'groups': ['admin', 'domain admins@corp.local', 'sudo']})
        sud['checked'] = True
        admins = oc.build_local_admins(sample('ubuntu2204', 'group'), sample('ubuntu2204', 'passwd'), sud, 'locked')
        got = [(a['name'], a['kind'], a['source']) for a in admins]
        self.assertEqual(got, [('backup2', 'user', 'local'), ('deploy', 'user', 'unknown'),
                               ('pankaj', 'user', 'local'), ('sujeet', 'user', 'local'),
                               ('domain admins@corp.local', 'group', 'domain')])
        self.assertEqual(admins[3]['uid'], 1000)
        # without root data: the usual groups, and root when its password is usable
        plain = oc.build_local_admins(sample('ubuntu2204', 'group'), sample('ubuntu2204', 'passwd'), None, 'set')
        self.assertEqual([a['name'] for a in plain], ['backup2', 'pankaj', 'root', 'sujeet'])
        win = doc_example('orbit.security')
        self.assertTrue(set(win).issubset({'antivirus', 'windows_update', 'collected_at'}))

    def test_disk_encryption(self):
        on = oc.disk_encryption(oc.parse_lsblk(sample('ubuntu2204', 'lsblk.json')))
        self.assertEqual(on['system_drive'], 'on')
        self.assertEqual(on['volumes'], [{'name': 'dm_crypt-0', 'device': 'dm-0', 'mountpoints': ['/'], 'protection': 'on'}])
        self.assertEqual(oc.disk_encryption(oc.parse_lsblk(sample('rhel8', 'lsblk.json')))['system_drive'], 'on')
        self.assertEqual(oc.disk_encryption(oc.parse_lsblk(sample('rhel9', 'lsblk.json')))['system_drive'], 'off')
        self.assertEqual(oc.disk_encryption([])['system_drive'], 'unknown')

    def test_screen_lock_policy(self):
        on = oc.parse_dconf_lock(['[org/gnome/desktop/session]\nidle-delay=uint32 300\n',
                                  '[org/gnome/desktop/screensaver]\nlock-enabled=true\nlock-delay=uint32 30\n'])
        self.assertEqual((on['enabled'], on['timeout_seconds'], on['source']), (True, 330, 'policy'))
        off = oc.parse_dconf_lock(['[org/gnome/desktop/screensaver]\nlock-enabled=false\n'])
        self.assertEqual((off['enabled'], off['source']), (False, 'policy'))
        self.assertEqual(oc.parse_dconf_lock([])['source'], 'unknown')

    def test_antivirus(self):
        self.assertIsNone(oc.antivirus_from({'bash', 'sshd'}))
        av = oc.antivirus_from({'clamd', 'falcon-sensor'}, clamav_db_age_days=1.0)
        self.assertEqual((av['name'], av['enabled'], av['up_to_date']), ('ClamAV', True, True))
        self.assertEqual(len(av['all']), 2)
        self.assertEqual(oc.antivirus_from(set(), 10, True)['enabled'], False)

    def test_shape(self):
        sec = oc.build_security({'now': 1759640000, 'lsblk': sample('ubuntu2204', 'lsblk.json'),
                                 'firewall': oc.firewall_summary(ufw_text=sample('ubuntu2204', 'ufw_status.txt'))})
        for k in ('antivirus', 'windows_update', 'bitlocker', 'local_admins', 'screen_lock', 'firewall', 'updates',
                  'disk_encryption', 'collected_at', 'platform'):
            self.assertIn(k, sec)
        self.assertIsNone(sec['windows_update'])
        self.assertIsNone(sec['bitlocker'])
        self.assertEqual(sec['platform'], 'linux')
        self.assertEqual(set(doc_example('orbit.security')) - set(sec), set())


# ================================================================ root data and helpers

class RootDataTests(unittest.TestCase):
    def test_mesh_node_id(self):
        raw = bytes(range(48))
        hexid = binascii.hexlify(raw).decode()
        want = 'node//' + base64.b64encode(raw).decode().replace('+', '@').replace('/', '$')
        self.assertEqual(oc.mesh_node_id_from(hexid.upper() + '\n'), want)
        self.assertTrue(re.match(r'^node//[A-Za-z0-9@$]{40,100}$', want))   # the Windows agent's check
        self.assertEqual(oc.mesh_node_id_from('node//' + 'a' * 64), 'node//' + 'a' * 64)
        self.assertIsNone(oc.mesh_node_id_from('Could not open database'))
        self.assertIsNone(oc.mesh_node_id_from(''))

    def test_smartctl_text_fallback(self):
        self.assertEqual(oc.parse_smartctl('SMART overall-health self-assessment test result: PASSED\n')['health'], 'healthy')
        self.assertEqual(oc.parse_smartctl('SMART Health Status: OK\n')['health'], 'healthy')
        self.assertEqual(oc.parse_smartctl('SMART overall-health self-assessment test result: FAILED!\n')['health'],
                         'unhealthy')
        self.assertEqual(oc.parse_smartctl('SMART support is: Unavailable\n')['health'], 'unknown')

    def test_dmidecode_sizes(self):
        self.assertEqual(oc.parse_size_gb('16384 MB'), 16.0)
        self.assertEqual(oc.parse_size_gb('8 GB'), 8.0)
        self.assertIsNone(oc.parse_size_gb('No Module Installed'))

    def test_parsers_survive_garbage(self):
        for fn in (oc.parse_cpuinfo, oc.parse_meminfo, oc.parse_dmidecode_memory, oc.parse_lsblk, oc.parse_ip_addr,
                   oc.parse_ip_neigh, oc.parse_proc_arp, oc.parse_ss, oc.parse_loginctl_show, oc.parse_utmp,
                   oc.parse_apt_upgradable, oc.parse_dnf_check_update, oc.parse_sudoers, oc.parse_input_devices,
                   oc.parse_iw_link, oc.parse_smartctl, oc.parse_os_release):
            for junk in ('', None if fn is not oc.parse_sudoers else [], '\x00\xff garbage ]] {{'):
                try:
                    fn(junk if fn is not oc.parse_utmp else (b'' if junk in ('', None) else b'x' * 500))
                except Exception as e:   # pragma: no cover
                    self.fail('%s crashed on junk: %r' % (fn.__name__, e))
        self.assertEqual(oc.parse_proc_route('Iface\tDestination\nbad line\n'), ({}, None))


class ItemRulesTests(unittest.TestCase):
    def test_fallback_values(self):
        for key in oc.ARRAY_ITEMS:
            self.assertEqual(oc.fallback_value(key, 'boom'), '[]')
        self.assertEqual(oc.fallback_value('orbit.internet', 'boom'), 'offline')
        self.assertEqual(oc.fallback_value('orbit.users.count', 'boom'), '0')
        o = json.loads(oc.fallback_value('orbit.inventory', 'boom'))
        self.assertEqual((o['error'], o['platform']), ('boom', 'linux'))

    def test_run_item_never_crashes_or_writes_stderr(self):
        class Out(object):
            def __init__(self):
                self.buffer = io.BytesIO()

            def write(self, s):
                self.buffer.write(s.encode())

            def flush(self):
                pass
        saved = (sys.stdout, sys.stderr, dict(oc.ITEMS))
        try:
            def broken():
                raise RuntimeError('no such file')
            oc.ITEMS['orbit.ips'] = broken
            oc.ITEMS['orbit.security'] = broken
            sys.stdout = Out()
            self.assertEqual(oc.run_item('orbit.ips'), 0)
            self.assertEqual(sys.stdout.buffer.getvalue(), b'[]')
            sys.stdout = Out()
            oc.run_item('orbit.security')
            self.assertEqual(json.loads(sys.stdout.buffer.getvalue().decode())['error'], 'RuntimeError: no such file')
        finally:
            sys.stdout, sys.stderr = saved[0], saved[1]
            oc.ITEMS.clear()
            oc.ITEMS.update(saved[2])

    def test_every_item_has_a_user_parameter(self):
        with open(os.path.join(LINUX, 'zabbix', 'zabbix_agent2.d', 'orbit-linux.conf'), encoding='utf-8') as f:
            keys = re.findall(r'^UserParameter=([^,]+),\{\{PYTHON\}\} -I /opt/orbit/collectors/orbit_collect\.py (\S+)$',
                              f.read(), re.M)
        self.assertEqual(sorted(k for k, _ in keys), sorted(oc.ITEMS))
        self.assertTrue(all(k == arg for k, arg in keys))

    def test_python36_grammar_and_english(self):
        for rel in ('collectors/orbit_collect.py', 'orbit_setup.py'):
            with open(os.path.join(LINUX, rel), encoding='utf-8') as f:
                src = f.read()
            ast.parse(src, feature_version=(3, 6))
            self.assertNotRegex(src, r'(?i)\bclaude\b')
            self.assertNotIn('dataclass', src)
            self.assertNotIn('capture_output', src)        # Python 3.7+
            self.assertNotRegex(src, r'\btext=True')        # Python 3.7+
            self.assertNotIn(':=', src)                     # Python 3.8+

    def test_builders_are_fast(self):
        t0 = time.time()
        for _ in range(20):
            oc.build_inventory(ubuntu_inventory_raw())
            oc.build_software({'dpkg': sample('ubuntu2204', 'dpkg.txt')})
        self.assertLess(time.time() - t0, 5)


if __name__ == '__main__':
    unittest.main()
