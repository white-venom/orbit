#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
orbit_setup.py - helpers for install-orbit-linux.sh (run as root by the installer; standard library only,
Python 3.6+). The logic lives here instead of in bash so the unit tests can check it on any PC.

    select-server --candidates IP,IP --port N [--timeout S]   print "<server IP> <this PC's IP towards it>"
    hosts --set IP | --remove [--file F] [--dry-run]         the one "orbit mesh.orbit ..." line in /etc/hosts
    render --template T --out O [--comment-if-empty KEY] [--dry-run] KEY=VALUE ...
                                                             fill {{KEY}} placeholders; prints changed / unchanged
    psk-check FILE                                           exit 0 when FILE holds a valid Zabbix PSK (never prints it)
    metadata --role pc|server --key KEY                      print HostMetadata "orbit;linux;<role>;key=<key>"
    hostname-clean NAME                                      print a name Zabbix accepts as Hostname
    state-get KEY [--file F]                                 print one value of installed.json
    state-write --file F [--dry-run] KEY=VALUE ...           write installed.json (true/false become booleans)
    update-id --file F [--dry-run]                           create the random update identity once (64 hex)
    download --url U --out O [--ca F] [--timeout S]          HTTPS download (with --ca: only that CA is trusted)
    cloud-hosts-managed                                      exit 0 when cloud-init rewrites /etc/hosts at boot
"""

import glob
import ipaddress
import json
import os
import re
import secrets
import socket
import ssl
import sys
import urllib.request

ORBIT_NAMES = ('orbit', 'mesh.orbit', 'zabbix.orbit', 'n8n.orbit')
HOSTS_TAG = '# orbit-agent'
PLACEHOLDER_RE = re.compile(r'\{\{([A-Z_]+)\}\}')


def die(msg, code=1):
    sys.stderr.write('orbit_setup: %s\n' % msg)
    sys.exit(code)


def opt(args, name, default=None):
    if name in args:
        i = args.index(name)
        if i + 1 < len(args):
            return args[i + 1]
        die('%s needs a value' % name)
    return default


def flag(args, name):
    return name in args


def positional(args, skip_with_value=()):
    out = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in skip_with_value:
            i += 2
            continue
        if not a.startswith('--'):
            out.append(a)
        i += 1
    return out


# ---------------------------------------------------------------- server choice

def local_ipv4_networks():
    """This PC's IPv4 networks (up cards, no loopback / link-local) from "ip -j -4 addr"."""
    import subprocess
    try:
        out = subprocess.check_output(['/usr/sbin/ip' if os.path.exists('/usr/sbin/ip') else '/sbin/ip', '-j', '-4', 'addr'],
                                      stderr=subprocess.DEVNULL, timeout=5).decode('utf-8', 'replace')
        data = json.loads(out)
    except Exception:
        return []
    nets = []
    for link in data if isinstance(data, list) else []:
        if not isinstance(link, dict) or 'UP' not in (link.get('flags') or []):
            continue
        for a in link.get('addr_info') or []:
            ip = a.get('local')
            if not ip or ip.startswith('127.') or ip.startswith('169.254.'):
                continue
            try:
                nets.append(ipaddress.IPv4Network('%s/%s' % (ip, a.get('prefixlen')), strict=False))
            except ValueError:
                continue
    return nets


def order_candidates(candidates, local_nets):
    """Candidates on one of this PC's own networks first (a PC on 192.168.72.x has no route to 192.168.5.67), then
    the others in the given order. Same rule as Install-Orbit.ps1."""
    near = []
    for c in candidates:
        try:
            a = ipaddress.IPv4Address(c)
        except ValueError:
            continue
        if any(a in n for n in local_nets):
            near.append(c)
    return near + [c for c in candidates if c not in near]


def tcp_ok(ip, port, timeout):
    try:
        s = socket.create_connection((ip, port), timeout)
        s.close()
        return True
    except (OSError, socket.timeout):
        return False


def source_ip_for(target, port):
    """The local IPv4 this PC uses towards target (a UDP "connect" only looks up the route; nothing is sent).
    Zabbix needs it as HostInterface: behind the VM's NAT the server sees every agent as the NAT gateway."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((target, port))
        ip = s.getsockname()[0]
        if ip and ip != '0.0.0.0' and not ip.startswith('127.'):
            return ip
    except OSError:
        pass
    finally:
        s.close()
    return None


def select_server(candidates, port, timeout=1.5, local_nets=None, tester=tcp_ok):
    ordered = order_candidates(candidates, local_nets if local_nets is not None else local_ipv4_networks())
    if not ordered:
        return None, []
    log = []
    for c in ordered:
        if tester(c, port, timeout):
            log.append('Orbit server reachable: %s:%d' % (c, port))
            return c, log
        log.append('Orbit server not reachable on TCP %d: %s' % (port, c))
    log.append('No candidate answered now; using %s. The agent keeps retrying on its own.' % ordered[0])
    return ordered[0], log


# ---------------------------------------------------------------- hosts file

def hosts_lines(text, ip):
    """The hosts file with exactly one Orbit line (ip=None: none). Lines with our tag go, and so do untagged lines
    that map only Orbit names (added by hand from a setup guide). Everything else stays as it is."""
    keep = []
    for line in (text or '').splitlines():
        if HOSTS_TAG in line:
            continue
        body = line.split('#', 1)[0].strip()
        tok = body.split()
        if len(tok) >= 2 and all(t.lower() in ORBIT_NAMES for t in tok[1:]):
            continue
        keep.append(line)
    while keep and not keep[-1].strip():
        keep.pop()
    if ip:
        keep.append('%s\t%s\t%s (added by the Orbit installer)' % (ip, ' '.join(ORBIT_NAMES), HOSTS_TAG))
    return '\n'.join(keep) + '\n'


def cmd_hosts(args):
    path = opt(args, '--file', '/etc/hosts')
    ip = opt(args, '--set')
    if ip is None and not flag(args, '--remove'):
        die('hosts needs --set IP or --remove')
    if ip is not None:
        try:
            ipaddress.IPv4Address(ip)
        except ValueError:
            die('not an IPv4 address: %s' % ip)
    old = ''
    if os.path.exists(path):
        with open(path, 'r', encoding='utf-8', errors='surrogateescape') as f:
            old = f.read()
    new = hosts_lines(old, ip)
    if new == old:
        print('unchanged')
        return 0
    if flag(args, '--dry-run'):
        print('would change')
        return 0
    # Written in place (same file, same owner and mode): /etc/hosts can be a bind mount or a link.
    with open(path, 'w', encoding='utf-8', errors='surrogateescape') as f:
        f.write(new)
    print('changed')
    return 0


# ---------------------------------------------------------------- templates

def render_text(template, values, comment_if_empty=()):
    """{{KEY}} -> value. A line holding a placeholder listed in comment_if_empty whose value is empty becomes a
    comment (e.g. "# HostInterface= (not detected by the installer)"). Unknown placeholders are an error."""
    lines = []
    for line in template.splitlines(True):
        keys = PLACEHOLDER_RE.findall(line)
        if any(k in comment_if_empty and not values.get(k) for k in keys):
            stripped = PLACEHOLDER_RE.sub('', line).rstrip('\r\n')
            lines.append('# %s (not detected by the installer)\n' % stripped.strip())
            continue
        lines.append(line)
    out = ''.join(lines)
    for k, v in values.items():
        out = out.replace('{{%s}}' % k, v)
    left = PLACEHOLDER_RE.search(out)
    if left:
        raise ValueError('unknown placeholder in the template: %s' % left.group(0))
    return out


def parse_assignments(items):
    out = {}
    for it in items:
        if '=' not in it:
            die('expected KEY=VALUE, got %r' % it)
        k, v = it.split('=', 1)
        if not re.match(r'^[A-Z_]+$', k):
            die('bad key %r' % k)
        out[k] = v
    return out


def cmd_render(args):
    tpl = opt(args, '--template')
    out = opt(args, '--out')
    if not tpl or not out:
        die('render needs --template and --out')
    empties = set()
    i = 0
    while i < len(args):
        if args[i] == '--comment-if-empty' and i + 1 < len(args):
            empties.add(args[i + 1])
        i += 1
    values = parse_assignments(positional(args, ('--template', '--out', '--comment-if-empty')))
    with open(tpl, 'r', encoding='utf-8') as f:
        text = render_text(f.read(), values, empties)
    old = None
    if os.path.exists(out):
        with open(out, 'r', encoding='utf-8', errors='replace') as f:
            old = f.read()
    if old == text:
        print('unchanged')
        return 0
    if flag(args, '--dry-run'):
        print('would change')
        return 0
    tmp = out + '.orbit-new'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(text)
    os.replace(tmp, out)
    print('changed')
    return 0


# ---------------------------------------------------------------- values

def psk_valid(text):
    t = (text or '').strip()
    return bool(re.match(r'^[0-9a-fA-F]{32,512}$', t)) and len(t) % 2 == 0


def clean_key(key):
    """Only characters that are safe inside HostMetadata (";" separates its fields), like Install-Orbit.ps1."""
    return re.sub(r'[^A-Za-z0-9._:-]', '', key or '')


def metadata(role, key):
    if role not in ('pc', 'server'):
        raise ValueError('role must be pc or server')
    k = clean_key(key)
    return 'orbit;linux;%s' % role + (';key=%s' % k if k else '')


def clean_hostname(name):
    t = re.sub(r'[^A-Za-z0-9._ -]', '', (name or '').strip())[:128].strip()
    return t or 'linux-host'


def state_value(v):
    if v == 'true':
        return True
    if v == 'false':
        return False
    return v


def cmd_state_get(args):
    path = opt(args, '--file', '/var/lib/orbit/installed.json')
    key = positional(args, ('--file',))
    if not key:
        die('state-get needs a key')
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return 1
    v = data.get(key[0]) if isinstance(data, dict) else None
    if v is None:
        return 1
    print(('true' if v else 'false') if isinstance(v, bool) else v)
    return 0


def cmd_state_write(args):
    path = opt(args, '--file')
    if not path:
        die('state-write needs --file')
    values = {}
    for it in positional(args, ('--file',)):
        if '=' not in it:
            die('expected key=value, got %r' % it)
        k, v = it.split('=', 1)
        values[k] = state_value(v)
    text = json.dumps(values, separators=(',', ':'), sort_keys=True)
    if flag(args, '--dry-run'):
        print(text)
        return 0
    tmp = path + '.new'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
    with os.fdopen(fd, 'w') as f:
        f.write(text)
    os.replace(tmp, path)
    return 0


def cmd_update_id(args):
    path = opt(args, '--file')
    if not path:
        die('update-id needs --file')
    try:
        with open(path, 'r') as f:
            if re.match(r'^[0-9a-f]{64}$', f.read().strip()):
                print('kept')
                return 0
    except OSError:
        pass
    if flag(args, '--dry-run'):
        print('would create')
        return 0
    tmp = path + '.new'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as f:
        f.write(secrets.token_hex(32))
    os.replace(tmp, path)
    print('created')
    return 0


def cmd_download(args):
    url = opt(args, '--url')
    out = opt(args, '--out')
    ca = opt(args, '--ca')
    timeout = float(opt(args, '--timeout', '60'))
    if not url or not out or not url.startswith('https://'):
        die('download needs --url https://... and --out')
    ctx = ssl.create_default_context(cafile=ca) if ca else ssl.create_default_context()
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx), urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, headers={'User-Agent': 'OrbitLinuxInstaller'})
    try:
        resp = opener.open(req, timeout=timeout)
        data = resp.read(200 * 1024 * 1024)
    except Exception as e:
        die('download failed: %s (%s)' % (url, e))
    if not data:
        die('download is empty: %s' % url)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'wb') as f:
        f.write(data)
    print('%d bytes' % len(data))
    return 0


def cloud_hosts_managed(files=None):
    """True when cloud-init has manage_etc_hosts on: it rewrites /etc/hosts at boot and the Orbit line would go."""
    files = files if files is not None else ['/etc/cloud/cloud.cfg'] + sorted(glob.glob('/etc/cloud/cloud.cfg.d/*.cfg'))
    managed = False
    for p in files:
        try:
            with open(p, 'r', encoding='utf-8', errors='replace') as f:
                for line in f:
                    m = re.match(r'^\s*manage_etc_hosts\s*:\s*(\S+)', line)
                    if m:
                        managed = m.group(1).strip('"\'').lower() in ('true', 'yes', 'localhost', 'template')
        except OSError:
            continue
    return managed


def main(argv):
    if len(argv) < 2 or argv[1] in ('-h', '--help'):
        print(__doc__)
        return 0
    cmd, args = argv[1], argv[2:]
    if cmd == 'select-server':
        cands = [c.strip() for c in re.split(r'[,;\s]+', opt(args, '--candidates', '')) if c.strip()]
        for c in cands:
            try:
                ipaddress.IPv4Address(c)
            except ValueError:
                die('server candidates must be IPv4 addresses: %r' % c)
        port = int(opt(args, '--port', '10051'))
        picked, log = select_server(cands, port, float(opt(args, '--timeout', '1.5')))
        for l in log:
            sys.stderr.write(l + '\n')
        if not picked:
            die('no server candidates')
        print('%s %s' % (picked, source_ip_for(picked, port) or '-'))
        return 0
    if cmd == 'hosts':
        return cmd_hosts(args)
    if cmd == 'render':
        try:
            return cmd_render(args)
        except ValueError as e:
            die(str(e))
    if cmd == 'psk-check':
        p = positional(args)
        try:
            with open(p[0], 'r') as f:
                ok = psk_valid(f.read())
        except (OSError, IndexError):
            ok = False
        print('ok' if ok else 'invalid')
        return 0 if ok else 1
    if cmd == 'metadata':
        try:
            print(metadata(opt(args, '--role'), opt(args, '--key', '')))
        except ValueError as e:
            die(str(e))
        return 0
    if cmd == 'hostname-clean':
        print(clean_hostname(' '.join(positional(args))))
        return 0
    if cmd == 'state-get':
        return cmd_state_get(args)
    if cmd == 'state-write':
        return cmd_state_write(args)
    if cmd == 'update-id':
        return cmd_update_id(args)
    if cmd == 'download':
        return cmd_download(args)
    if cmd == 'cloud-hosts-managed':
        return 0 if cloud_hosts_managed() else 1
    die('unknown command %s (try --help)' % cmd, 2)


if __name__ == '__main__':
    sys.exit(main(sys.argv))
