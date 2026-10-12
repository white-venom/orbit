"""A FortiGate that is set up correctly connects first time, and every way it can fail says what is wrong.

- A fake FortiGate: a real HTTPS server on 127.0.0.1 with a self-signed certificate (so certificate pinning,
  the TLS handshake and the HTTP answers are the real code paths), plus mocked network errors (no route,
  refused, reset) that can't be made on the loopback address.
- A fake Zabbix (JSON-RPC mock): Orbit creates the firewall's SNMPv3 host itself, maps SHA-256 / AES to
  Zabbix's protocol codes, and turns Zabbix's interface error into one plain line.
Every login value here is made up for the test."""

from __future__ import annotations

import datetime as dt
import errno
import hashlib
import json
import socket
import ssl
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

from app.firewalls import ApiCredentials, probe_api
from app.firewalls import credentials as fwcreds
from app.firewalls import snmp as fwsnmp
from app.firewalls.base import classify_network_error
from app.models import Firewall
from app.providers import zabbix_firewall as fwmap
from app.providers.base import FirewallTest
from app.providers.demo import DemoProvider
from app.providers.zabbix import (
    ZabbixClient,
    ZabbixError,
    ZabbixProvider,
    ensure_firewall_host,
    firewall_host_name,
    remove_firewall_host,
    snmp_details,
)

SOURCE = "192.168.5.67"
TOKEN = "test-token-not-real"
SNMP = {
    "version": "3",
    "security_name": "orbit",
    "auth_protocol": "sha256",
    "auth_passphrase": "test-auth-pass",
    "priv_protocol": "aes128",
    "priv_passphrase": "test-priv-pass",
}


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)


# ---- the fake FortiGate ----------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def cert(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path, str]:
    """A self-signed certificate like a FortiGate's factory one: (cert file, key file, SHA-256 of the DER)."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "FGT60FTK0000TEST")])
    now = dt.datetime.now(dt.UTC)
    c = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    d = tmp_path_factory.mktemp("fgt")
    (d / "cert.pem").write_bytes(c.public_bytes(serialization.Encoding.PEM))
    (d / "key.pem").write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return d / "cert.pem", d / "key.pem", hashlib.sha256(c.public_bytes(serialization.Encoding.DER)).hexdigest()


STATUS = {
    "results": {"model_name": "FortiGate", "model_number": "60F", "model": "FGT60F", "hostname": "HO-FGT-60F"},
    "serial": "FGT60FTK0000TEST",
    "version": "v7.2.8",
    "build": 1639,
    "status": "success",
}


class FakeFortiGate:
    """FortiOS REST API answers per `mode`: ok, 401, 403, 429, 500, redirect, html, notfound, vpn403."""

    def __init__(self, cert: tuple[Path, Path, str], mode: str = "ok") -> None:
        self.mode = mode
        self.requests: list[dict[str, str]] = []
        gate = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _send(self, code: int, body: bytes, ctype: str = "application/json", **headers: str) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                gate.requests.append({"path": self.path, "auth": self.headers.get("Authorization", "")})
                mode, path = gate.mode, self.path.split("?")[0]
                if mode in ("401", "403", "429", "500"):
                    return self._send(int(mode), b'{"status":"error"}')
                if mode == "redirect":
                    return self._send(302, b"", "text/html", Location="/remote/login?lang=en")
                if mode == "html":
                    return self._send(200, b"<html><body>SSL-VPN login</body></html>", "text/html")
                if mode == "notfound":
                    return self._send(404, b"<html>Not Found</html>", "text/html")
                if path == "/api/v2/monitor/system/status":
                    return self._send(200, json.dumps(STATUS).encode())
                if path == "/api/v2/monitor/system/resource/usage":
                    usage = {
                        "results": {"cpu": [{"current": 4}], "mem": [{"current": 38}], "session": [{"current": 9}]}
                    }
                    return self._send(200, json.dumps(usage).encode())
                if path == "/api/v2/monitor/vpn/ipsec":
                    if mode == "vpn403":
                        return self._send(403, b'{"status":"error"}')
                    return self._send(200, b'{"results": [{"name": "HO-BR1", "proxyid": [{"status": "up"}]}]}')
                if path == "/api/v2/monitor/system/interface":
                    return self._send(200, b'{"results": {"wan1": {"name": "wan1", "link": true}}}')
                return self._send(404, b"{}")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(cert[0]), str(cert[1]))
        self.httpd.socket = ctx.wrap_socket(self.httpd.socket, server_side=True)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def fortigate(cert: tuple[Path, Path, str]) -> Iterator[FakeFortiGate]:
    gate = FakeFortiGate(cert)
    yield gate
    gate.close()


def probe(gate: FakeFortiGate, pin: str | None = None, **kwargs: Any) -> Any:
    creds = ApiCredentials(secret=TOKEN, port=gate.port, cert_sha256=pin)
    return probe_api("fortigate", "127.0.0.1", creds, source_ip=SOURCE, **kwargs)


def test_success_with_the_pinned_certificate(fortigate: FakeFortiGate, cert: tuple[Path, Path, str]) -> None:
    # Pasted the way the Windows certificate dialog copies it: invisible mark, spaces, upper case.
    pasted = "\u200e" + " ".join(cert[2][i : i + 2].upper() for i in range(0, 64, 2))
    pin = fwcreds.normalize_fingerprint(pasted)
    r = probe(fortigate, pin)
    assert r.ok, r.message
    assert (r.model, r.firmware, r.hostname) == ("FortiGate 60F", "v7.2.8 build1639", "HO-FGT-60F")
    assert "1/1 IPsec tunnels up" in r.message
    assert {q["auth"] for q in fortigate.requests} == {f"Bearer {TOKEN}"}
    assert all(q["path"].startswith("/api/v2/monitor/") for q in fortigate.requests)


def test_optional_permission_missing_is_not_a_failed_login(fortigate: FakeFortiGate, cert: Any) -> None:
    fortigate.mode = "vpn403"
    r = probe(fortigate, cert[2])
    assert r.ok and "IPsec status not readable (no read permission" in r.message


def test_fingerprint_mismatch_sends_nothing(fortigate: FakeFortiGate, cert: Any) -> None:
    r = probe(fortigate, "ab" * 32)
    assert not r.ok and r.kind == "cert_mismatch"
    assert fwcreds.pretty_fingerprint(cert[2]) in r.message and "AB:AB:AB" in r.message
    assert "Nothing was sent" in r.message
    assert fortigate.requests == []  # the token never left Orbit


def test_self_signed_without_pin_shows_its_fingerprint(fortigate: FakeFortiGate, cert: Any) -> None:
    r = probe(fortigate)
    assert not r.ok and r.kind == "cert_untrusted"
    assert fwcreds.pretty_fingerprint(cert[2]) in r.message and "Certificate SHA-256" in r.message
    assert fortigate.requests == []


@pytest.mark.parametrize(
    ("mode", "kind", "words"),
    [
        ("401", "auth", ["HTTP 401", "REST API admin's key", f"trusted hosts include {SOURCE}"]),
        ("403", "forbidden", ["HTTP 403", f"trusted hosts must include {SOURCE}", "read access"]),
        ("429", "locked", ["HTTP 429", f"locked out {SOURCE}"]),
        ("500", "http", ["HTTP 500"]),
        ("redirect", "wrong_port", ["redirects to /remote/login", "SSL-VPN", "admin-sport"]),
        ("notfound", "wrong_port", ["HTTP 404", "HTTPS admin port"]),
        ("html", "wrong_port", ["web page", "HTTPS admin port"]),
    ],
)
def test_http_answers(fortigate: FakeFortiGate, cert: Any, mode: str, kind: str, words: list[str]) -> None:
    fortigate.mode = mode
    r = probe(fortigate, cert[2])
    assert not r.ok and r.kind == kind, r.message
    for w in words:
        assert w in r.message, (w, r.message)
    assert TOKEN not in r.message


@pytest.fixture
def silent_port() -> Iterator[int]:
    """A port that accepts TCP but never answers TLS: what a filtered or half-open admin port looks like."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    s.listen(4)
    yield s.getsockname()[1]
    s.close()


@pytest.mark.parametrize("pinned", [True, False])
def test_timeout(silent_port: int, pinned: bool) -> None:
    creds = ApiCredentials(secret=TOKEN, port=silent_port, cert_sha256="ab" * 32 if pinned else None)
    r = probe_api("fortigate", "127.0.0.1", creds, timeout=0.5, source_ip=SOURCE)
    assert not r.ok and r.kind == "timeout", r.message
    assert "within 0.5 s (timeout)" in r.message
    assert f"allow HTTPS admin access from {SOURCE}" in r.message and f"TCP {silent_port} from {SOURCE}" in r.message


def _connect_error(err: OSError) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        try:
            raise err
        except OSError as exc:
            raise httpx.ConnectError(str(exc), request=request) from exc

    return httpx.MockTransport(handler)


@pytest.mark.parametrize(
    ("err", "kind", "words"),
    [
        (OSError(errno.EHOSTUNREACH, "No route to host"), "no_route", ["No network route", "route and an allow rule"]),
        (OSError(errno.ENETUNREACH, "Network is unreachable"), "no_route", ["No network route"]),
        (OSError(10065, "A socket operation was attempted to an unreachable host"), "no_route", ["No network route"]),
        (ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused"), "refused", ["refused TCP 443"]),
        (ConnectionResetError(errno.ECONNRESET, "Connection reset by peer"), "reset", ["closed the connection"]),
    ],
)
def test_network_errors(err: OSError, kind: str, words: list[str]) -> None:
    creds = ApiCredentials(secret=TOKEN)
    r = probe_api("fortigate", "10.22.0.200", creds, transport=_connect_error(err), source_ip=SOURCE)
    assert not r.ok and r.kind == kind, r.message
    for w in words:
        assert w in r.message
    assert SOURCE in r.message

    # The same failure in the pin check (the first handshake, before any token is sent).
    def fetcher(host: str, port: int, timeout: float) -> str:
        raise err

    pinned = ApiCredentials(secret=TOKEN, cert_sha256="ab" * 32)
    r = probe_api("fortigate", "10.22.0.200", pinned, cert_fetcher=fetcher, source_ip=SOURCE)
    assert not r.ok and r.kind == kind


def test_classify_by_text_when_no_errno() -> None:
    assert classify_network_error(httpx.ConnectError("[Errno 113] No route to host")) == "no_route"
    assert classify_network_error(httpx.ConnectTimeout("timed out")) == "timeout"
    assert classify_network_error(httpx.ConnectError("something odd")) == "other"


# ---- fingerprint formats ------------------------------------------------------------------------------------


def test_fingerprint_formats() -> None:
    hexv = "0123456789abcdef" * 4
    colons = ":".join(hexv[i : i + 2] for i in range(0, 64, 2))
    for text in [
        hexv,
        hexv.upper(),
        colons.upper(),  # Firefox, FortiOS
        colons.replace(":", " "),  # Chrome, Windows
        f"SHA256 Fingerprint={colons.upper()}",  # openssl x509 -fingerprint -sha256
        f"sha256 Fingerprint={colons}",
        f"SHA-256: {colons.upper()}",
        f"SHA-256 Fingerprint {colons}",
        f"sha256/{hexv}",
        f"\u200e{hexv}\u200e",
        f"\ufeff {colons.upper()} ",
    ]:
        assert fwcreds.normalize_fingerprint(text) == hexv, text
    with pytest.raises(ValueError, match="SHA-1"):
        fwcreds.normalize_fingerprint("ab" * 20)
    with pytest.raises(ValueError, match="64 hex"):
        fwcreds.normalize_fingerprint("not a fingerprint")
    assert fwcreds.pretty_fingerprint("ab12" * 16).startswith("AB:12:AB:12")


# ---- SNMPv3 settings and Zabbix codes --------------------------------------------------------------------------


def test_snmp_names_firewalls_use_are_accepted() -> None:
    cleaned = fwsnmp.clean_settings(
        {
            "version": "v3",
            "username": " orbit ",
            "auth_protocol": "SHA-256",
            "auth_password": "test-auth-pass",
            "priv_protocol": "AES",
            "priv_password": "test-priv-pass",
            "port": "161",
        }
    )
    assert cleaned == {
        "version": "3",
        "security_name": "orbit",
        "auth_protocol": "sha256",
        "auth_passphrase": "test-auth-pass",
        "priv_protocol": "aes128",
        "priv_passphrase": "test-priv-pass",
        "port": 161,
    }
    assert fwsnmp.normalize_priv("AES256") == "aes256"
    assert fwsnmp.normalize_priv("aes256cisco") == "aes256c"
    assert fwsnmp.normalize_priv("AES-128") == "aes128"
    assert fwsnmp.normalize_auth("SHA") == "sha1"
    # Empty values stay (an edit keeps the saved ones).
    assert fwsnmp.clean_settings({"auth_passphrase": "", "priv_protocol": None}) == {
        "auth_passphrase": "",
        "priv_protocol": None,
    }
    for bad, field in [
        ({"priv_protocol": "blowfish"}, "priv_protocol"),
        ({"auth_protocol": "sha3"}, "auth_protocol"),
        ({"port": 70000}, "port"),
        ({"version": "1"}, "version"),
        ({"privacy": "x"}, "unknown field privacy"),
    ]:
        with pytest.raises(ValueError, match=field):
            fwsnmp.clean_settings(bad)


@pytest.mark.parametrize(
    ("auth", "priv", "auth_code", "priv_code"),
    [
        ("sha256", "aes128", 3, 1),  # FortiGate "SHA256" + "AES"
        ("sha256", "aes256", 3, 3),  # FortiGate "AES256"
        ("sha256", "aes256c", 3, 5),  # FortiGate "AES256 Cisco"
        ("sha1", "des", 1, 0),
        ("sha512", "aes192", 5, 2),
        ("md5", "aes", 0, 1),  # an alias that reached the mapping unnormalised
    ],
)
def test_snmpv3_maps_to_zabbix_codes(auth: str, priv: str, auth_code: int, priv_code: int) -> None:
    details, macros = snmp_details({**SNMP, "auth_protocol": auth, "priv_protocol": priv}, default_version="3")
    assert details["version"] == 3 and details["securitylevel"] == 2  # authPriv
    assert (details["authprotocol"], details["privprotocol"]) == (auth_code, priv_code)
    assert details["securityname"] == "{$ORBIT.SNMPV3.USER}"
    assert details["authpassphrase"] == "{$ORBIT.SNMPV3.AUTH}" and details["privpassphrase"] == "{$ORBIT.SNMPV3.PRIV}"
    by_name = {m["macro"]: m for m in macros}
    assert by_name["{$ORBIT.SNMPV3.USER}"] == {"macro": "{$ORBIT.SNMPV3.USER}", "value": "orbit", "type": 0}
    assert by_name["{$ORBIT.SNMPV3.AUTH}"]["type"] == 1 and by_name["{$ORBIT.SNMPV3.PRIV}"]["type"] == 1  # secret


def test_snmpv3_security_levels() -> None:
    auth_only, _ = snmp_details({**SNMP, "priv_passphrase": ""}, default_version="3")
    assert auth_only["securitylevel"] == 1 and "privprotocol" not in auth_only
    none, _ = snmp_details({"security_name": "orbit"}, default_version="3")
    assert none["securitylevel"] == 0 and "authprotocol" not in none


# ---- the fake Zabbix -----------------------------------------------------------------------------------------


class FakeZabbix:
    def __init__(self, templates: tuple[str, ...] = ("FortiGate by SNMP", "Orbit Sophos SFOS by SNMP")) -> None:
        self.calls: list[dict[str, Any]] = []
        self.hosts: dict[str, dict[str, Any]] = {}
        self.templates = {name: str(100 + i) for i, name in enumerate(templates)}
        self.groups = {"Orbit/Firewalls": "50"}
        self._next = 30000

    def _id(self) -> str:
        self._next += 1
        return str(self._next)

    def add_host(
        self, host: str, ip: str, *, tags: list[dict[str, str]] | None = None, available: str = "1", error: str = ""
    ) -> str:
        hid = self._id()
        self.hosts[hid] = {
            "hostid": hid,
            "host": host,
            "name": host,
            "status": "0",
            "tags": tags or [],
            "macros": [],
            "interfaces": [
                {
                    "interfaceid": self._id(),
                    "type": "2",
                    "main": "1",
                    "useip": "1",
                    "ip": ip,
                    "dns": "",
                    "port": "161",
                    "details": {},
                    "available": available,
                    "error": error,
                }
            ],
        }
        return hid

    def methods(self, name: str) -> list[dict[str, Any]]:
        return [c for c in self.calls if c["method"] == name]

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.calls.append(body)
        m, p = body["method"], body["params"]
        result: Any = []
        if m == "host.get":
            if "hostids" in p:
                rows = [self.hosts[h] for h in p["hostids"] if h in self.hosts]
            else:
                names = (p.get("filter") or {}).get("host") or []
                rows = [h for h in self.hosts.values() if h["host"] in names]
            result = [json.loads(json.dumps(h)) for h in rows]
        elif m == "hostinterface.get":
            ips = p["filter"]["ip"]
            result = [
                {"hostid": h["hostid"], "ip": i["ip"]}
                for h in self.hosts.values()
                for i in h["interfaces"]
                if i["ip"] in ips and str(i["type"]) == str(p["filter"]["type"])
            ]
        elif m == "template.get":
            result = [{"templateid": self.templates[n], "host": n} for n in p["filter"]["host"] if n in self.templates]
        elif m == "hostgroup.get":
            result = [{"groupid": self.groups[n], "name": n} for n in p["filter"]["name"] if n in self.groups]
        elif m == "hostgroup.create":
            self.groups[p["name"]] = self._id()
            result = {"groupids": [self.groups[p["name"]]]}
        elif m == "host.create":
            hid = self._id()
            ifaces = [
                {**i, "interfaceid": self._id(), "available": "0", "error": "", "type": str(i["type"])}
                for i in p["interfaces"]
            ]
            self.hosts[hid] = {**p, "hostid": hid, "status": "0", "interfaces": ifaces}
            result = {"hostids": [hid]}
        elif m == "host.update":
            self.hosts[p["hostid"]].update({k: v for k, v in p.items() if k != "hostid"})
            result = {"hostids": [p["hostid"]]}
        elif m == "hostinterface.update":
            for h in self.hosts.values():
                for i in h["interfaces"]:
                    if i["interfaceid"] == p["interfaceid"]:
                        i.update({k: v for k, v in p.items() if k != "interfaceid"})
            result = {"interfaceids": [p["interfaceid"]]}
        elif m == "host.delete":
            for hid in p:
                self.hosts.pop(hid, None)
            result = {"hostids": p}
        return httpx.Response(200, json={"jsonrpc": "2.0", "result": result, "id": body["id"]})


def fgt(**over: Any) -> Firewall:
    values: dict[str, Any] = {"id": 7, "name": "HO-FGT-60F", "brand": "fortigate", "mgmt_ip": "10.22.0.200"}
    values.update(over)
    return Firewall(**values)


def provider_for(fake: FakeZabbix, **kwargs: Any) -> ZabbixProvider:
    client = ZabbixClient("http://zabbix.test/api_jsonrpc.php", "t", transport=fake.transport())
    return ZabbixProvider(client, cache_seconds=0, firewall_source_ip=SOURCE, **kwargs)


ORBIT_TAG = [{"tag": "orbit", "value": "firewall"}]


def test_orbit_creates_the_firewall_snmp_host() -> None:
    fake = FakeZabbix()
    hostid = ensure_firewall_host(ZabbixClient("http://z", "t", transport=fake.transport()), fgt(), SNMP)
    assert hostid is not None
    h = fake.hosts[hostid]
    assert h["host"] == firewall_host_name(fgt()) == "orbit-fw-7" and h["name"] == "Firewall HO-FGT-60F"
    assert h["templates"] == [{"templateid": fake.templates["FortiGate by SNMP"]}]
    assert h["groups"] == [{"groupid": "50"}]
    assert {"tag": "orbit", "value": "firewall"} in h["tags"]
    iface = h["interfaces"][0]
    assert (iface["type"], iface["ip"], iface["port"], iface["useip"]) == ("2", "10.22.0.200", "161", 1)
    d = iface["details"]
    assert (d["version"], d["securitylevel"], d["authprotocol"], d["privprotocol"]) == (3, 2, 3, 1)
    assert {m["macro"]: m["value"] for m in h["macros"]}["{$ORBIT.SNMPV3.PRIV}"] == "test-priv-pass"

    sophos = ensure_firewall_host(
        ZabbixClient("http://z", "t", transport=fake.transport()), fgt(id=8, brand="sophos", mgmt_ip="10.0.9.1"), SNMP
    )
    assert fake.hosts[str(sophos)]["templates"] == [{"templateid": fake.templates["Orbit Sophos SFOS by SNMP"]}]


def test_missing_template_is_a_clear_error() -> None:
    fake = FakeZabbix(templates=())
    with pytest.raises(ZabbixError, match='Template "FortiGate by SNMP" not found'):
        ensure_firewall_host(ZabbixClient("http://z", "t", transport=fake.transport()), fgt(), SNMP)


def test_a_host_made_by_hand_is_left_alone() -> None:
    fake = FakeZabbix()
    hid = fake.add_host("HO-FGT", "10.22.0.200")
    client = ZabbixClient("http://z", "t", transport=fake.transport())
    assert ensure_firewall_host(client, fgt(), SNMP) is None
    assert not fake.methods("host.create") and not fake.methods("host.update")
    assert remove_firewall_host(client, fgt(zabbix_host_id=hid)) is False and hid in fake.hosts


def test_orbit_updates_and_removes_only_its_own_host() -> None:
    fake = FakeZabbix()
    client = ZabbixClient("http://z", "t", transport=fake.transport())
    hid = ensure_firewall_host(client, fgt(), SNMP)
    fake.calls.clear()
    # Same settings: macros refreshed, the unchanged interface is not rewritten (no availability restart).
    assert ensure_firewall_host(client, fgt(zabbix_host_id=hid), SNMP) == hid
    assert fake.methods("host.update") and not fake.methods("hostinterface.update")
    # New address and privacy protocol: the interface follows.
    moved = fgt(zabbix_host_id=hid, mgmt_ip="10.22.0.201")
    assert ensure_firewall_host(client, moved, {**SNMP, "priv_protocol": "aes256"}) == hid
    iface = fake.hosts[str(hid)]["interfaces"][0]
    assert iface["ip"] == "10.22.0.201" and iface["details"]["privprotocol"] == 3
    assert remove_firewall_host(client, moved) is True and str(hid) not in fake.hosts


# ---- SNMP errors in plain words ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "kind", "words"),
    [
        ('Timeout while connecting to "10.22.0.200:161".', "timeout", ["No SNMP answer", f"from {SOURCE}", "UDP 161"]),
        ('Cannot connect to "10.22.0.200:161": Unknown user name.', "unknown_user", ['user "orbit"', "username"]),
        (
            'Cannot connect to "10.22.0.200:161": Authentication failure (incorrect password, community or key).',
            "auth",
            ["wrong digest", "auth protocol", "auth password"],
        ),
        ('Cannot connect to "10.22.0.200:161": Decryption error.', "priv", ['"AES" is AES-128', "privacy password"]),
        ('Cannot connect to "10.22.0.200:161": Unsupported security level.', "level", ["security level"]),
        ('Cannot connect to "10.22.0.200:161": Not in time window.', "engine", ["clock"]),
        ("SNMP error: authorizationError", "no_access", ["no read access"]),
        ('Cannot connect to "10.22.0.200:161": No route to host.', "no_route", ["No network route", "UDP 161"]),
        ("Something new", "other", ["Zabbix reports: Something new"]),
    ],
)
def test_snmp_errors_in_plain_words(error: str, kind: str, words: list[str]) -> None:
    assert fwmap.snmp_error_kind(error) == kind
    line = fwmap.explain_snmp_error(error, "10.22.0.200", 161, SOURCE, "orbit")
    for w in words:
        assert w in line, (w, line)
    assert "\n" not in line


def test_snmp_problem_states() -> None:
    f = fgt()
    assert fwmap.snmp_problem(f, None, SOURCE, snmp_saved=True) == fwmap.NO_HOST
    assert fwmap.snmp_problem(f, None, SOURCE, snmp_saved=False) is None
    up = {"name": "x", "interfaces": [{"type": "2", "available": "1", "error": ""}]}
    assert fwmap.snmp_problem(f, up, SOURCE, snmp_saved=True) is None
    first = {"name": "x", "interfaces": [{"type": "2", "available": "0", "error": "", "ip": "10.22.0.200"}]}
    assert "first SNMP poll of 10.22.0.200:161" in str(fwmap.snmp_problem(f, first, SOURCE, snmp_saved=True))
    off = {"name": "x", "status": "1", "interfaces": []}
    assert "disabled" in str(fwmap.snmp_problem(f, off, SOURCE, snmp_saved=True))
    agent_only = {"name": "x", "interfaces": [{"type": "1", "available": "1"}]}
    assert "no SNMP interface" in str(fwmap.snmp_problem(f, agent_only, SOURCE, snmp_saved=True))


# ---- Test connection and the card, through the Zabbix provider ---------------------------------------------


def test_test_connection_adds_the_host_then_reports_the_snmp_timeout() -> None:
    fake = FakeZabbix()
    provider = provider_for(fake)
    t = provider.test_firewall(fgt(), SNMP, None)
    assert not t.snmp_ok and t.linked_host_id
    assert t.snmp_message and "Orbit added this firewall to Zabbix (host orbit-fw-7" in t.snmp_message
    assert t.api_message == "API not set up (optional: SNMP alone gives the stats)."

    # Zabbix polled and got no answer: the test and the card both say what to ask for.
    iface = fake.hosts[str(t.linked_host_id)]["interfaces"][0]
    iface.update(available="2", error='Timeout while connecting to "10.22.0.200:161".')
    saved = fgt(zabbix_host_id=t.linked_host_id, snmp_secret="saved")
    t2 = provider.test_firewall(saved, SNMP, None)
    assert not t2.snmp_ok and t2.linked_host_id is None
    assert t2.snmp_message and t2.snmp_message.startswith("No SNMP answer from 10.22.0.200:161 (timeout)")
    live = provider.firewall_live([saved], [])[7]
    assert live.online == "offline" and live.snmp_error == t2.snmp_message

    iface.update(available="2", error='Cannot connect to "10.22.0.200:161": Unknown user name.')
    assert 'does not know the SNMPv3 user "orbit"' in str(provider.test_firewall(saved, SNMP, None).snmp_message)

    iface.update(available="1", error="")
    ok = provider.test_firewall(saved, SNMP, None)
    assert ok.snmp_ok and ok.snmp_message == "SNMP OK."
    assert provider.firewall_live([saved], [])[7].snmp_error is None


def test_card_says_when_no_zabbix_host_exists_yet() -> None:
    provider = provider_for(FakeZabbix())
    live = provider.firewall_live([fgt(snmp_secret="saved")], [])[7]
    assert live.snmp_error == fwmap.NO_HOST and live.online == "unknown"
    assert provider.firewall_live([fgt()], [])[7].snmp_error is None  # not set up: nothing to explain


def test_hand_made_host_errors_say_where_to_fix_them() -> None:
    fake = FakeZabbix()
    fake.add_host("HO-FGT", "10.22.0.200", available="2", error='Cannot connect to "x": Decryption error.')
    t = provider_for(fake).test_firewall(fgt(), SNMP, None)
    assert not t.snmp_ok and not fake.methods("host.create")
    assert t.snmp_message and "made by hand" in t.snmp_message and "AES-128" in t.snmp_message


def test_test_connection_reports_zabbix_refusing() -> None:
    t = provider_for(FakeZabbix(templates=())).test_firewall(fgt(), SNMP, None)
    assert not t.snmp_ok and 'Template "FortiGate by SNMP" not found' in str(t.snmp_message)


def test_api_failure_is_kept_for_the_card(cert: tuple[Path, Path, str]) -> None:
    gate = FakeFortiGate(cert, mode="403")
    try:
        provider = provider_for(FakeZabbix())
        api = ApiCredentials(secret=TOKEN, port=gate.port, cert_sha256=cert[2])
        f = Firewall(id=9, name="FGT", brand="fortigate", mgmt_ip="127.0.0.1", api_token_secret="saved")
        t = provider.test_firewall(f, None, api)
        assert not t.api_ok and t.api_message and f"trusted hosts must include {SOURCE}" in t.api_message
        assert t.message == f"{t.snmp_message} {t.api_message}"
        live = provider.firewall_live([f], [])[9]
        assert live.api_error == t.api_message and not live.api_connected
        gate.mode = "ok"
        t = provider.test_firewall(f, None, api)
        assert t.api_ok and t.model == "FortiGate 60F"
        live = provider.firewall_live([f], [])[9]
        assert live.api_connected and live.api_error is None
    finally:
        gate.close()


# ---- the API: SNMP settings are checked, Orbit's Zabbix host follows them ------------------------------------


class SpyProvider(DemoProvider):
    def __init__(self, fail: bool = False) -> None:
        super().__init__()
        self.fail = fail
        self.linked: list[tuple[int, str, dict[str, Any]]] = []
        self.unlinked: list[int] = []
        self.next_test: FirewallTest | None = None

    def link_firewall(self, firewall: Firewall, snmp: dict[str, Any]) -> str | None:
        if self.fail:
            raise ZabbixError('Template "FortiGate by SNMP" not found in Zabbix.')
        self.linked.append((firewall.id, firewall.mgmt_ip, dict(snmp)))
        return f"9{firewall.id}"

    def unlink_firewall(self, firewall: Firewall) -> bool:
        self.unlinked.append(firewall.id)
        return True

    def test_firewall(self, firewall: Firewall, snmp: dict[str, Any] | None, api: Any) -> FirewallTest:
        return self.next_test or super().test_firewall(firewall, snmp, api)


def _row(admin: TestClient, fw_id: int) -> Firewall:
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.get(Firewall, fw_id)
        assert row is not None
        db.expunge(row)
        return row


def test_api_links_updates_and_removes_the_zabbix_host(admin: TestClient) -> None:
    spy = SpyProvider()
    admin.app.state.provider = spy  # type: ignore[attr-defined]
    body = {
        "name": "HO-FGT-60F",
        "brand": "fortigate",
        "mgmt_ip": "10.22.0.200",
        "snmp": {**SNMP, "auth_protocol": "SHA-256", "priv_protocol": "AES"},
        "api_token": TOKEN,
        "api_cert_sha256": "SHA256 Fingerprint=" + ":".join(["AB"] * 32),
    }
    r = admin.post("/api/firewalls", json=body)
    assert r.status_code == 201, r.text
    fw_id = r.json()["id"]
    assert spy.linked == [(fw_id, "10.22.0.200", {**SNMP, "auth_protocol": "sha256", "priv_protocol": "aes128"})]
    row = _row(admin, fw_id)
    assert row.zabbix_host_id == f"9{fw_id}"
    box = admin.app.state.secret_box  # type: ignore[attr-defined]
    assert box.decrypt_json(row.snmp_secret)["priv_protocol"] == "aes128"
    audit = admin.get("/api/audit", params={"action": "firewall.create"}).json()["items"][0]["detail"]
    assert audit["zabbix_host_created"] is True and "test-auth-pass" not in json.dumps(audit)

    # Only a new privacy password: the full saved settings go to Zabbix.
    spy.linked.clear()
    assert admin.patch(f"/api/firewalls/{fw_id}", json={"snmp": {"priv_passphrase": "test-priv-2"}}).status_code == 200
    assert (
        spy.linked[0][2]["priv_passphrase"] == "test-priv-2" and spy.linked[0][2]["auth_passphrase"] == "test-auth-pass"
    )

    # A name-only edit doesn't touch Zabbix.
    spy.linked.clear()
    assert admin.patch(f"/api/firewalls/{fw_id}", json={"model": "60F"}).status_code == 200
    assert spy.linked == []

    # A new address without SNMP settings drops them, and Orbit's host goes with them.
    assert admin.patch(f"/api/firewalls/{fw_id}", json={"mgmt_ip": "10.22.0.201"}).json()["snmp_saved"] is False
    assert spy.unlinked == [fw_id] and _row(admin, fw_id).zabbix_host_id is None

    assert admin.delete(f"/api/firewalls/{fw_id}").status_code == 204
    assert spy.unlinked == [fw_id, fw_id]


def test_api_refuses_settings_zabbix_cannot_use(admin: TestClient) -> None:
    base = {"name": "BR1-FGT", "brand": "fortigate", "mgmt_ip": "10.22.1.1"}
    r = admin.post("/api/firewalls", json={**base, "snmp": {**SNMP, "priv_protocol": "blowfish"}})
    assert r.status_code == 422 and "priv_protocol" in r.text
    r = admin.post("/api/firewalls", json={**base, "api_token": TOKEN, "api_cert_sha256": "ab" * 20})
    assert r.status_code == 422 and "SHA-1" in r.text


def test_api_zabbix_refusing_saves_nothing(admin: TestClient) -> None:
    admin.app.state.provider = SpyProvider(fail=True)  # type: ignore[attr-defined]
    before = len(admin.get("/api/firewalls").json()["items"])
    r = admin.post("/api/firewalls", json={"name": "X", "brand": "fortigate", "mgmt_ip": "10.22.2.1", "snmp": SNMP})
    assert r.status_code == 502 and 'Template \\"FortiGate by SNMP\\" not found' in r.text
    assert len(admin.get("/api/firewalls").json()["items"]) == before


def test_api_test_remembers_the_host_it_created(admin: TestClient) -> None:
    spy = SpyProvider()
    admin.app.state.provider = spy  # type: ignore[attr-defined]
    fw_id = admin.post("/api/firewalls", json={"name": "T", "brand": "fortigate", "mgmt_ip": "10.22.3.1"}).json()["id"]
    spy.next_test = FirewallTest(
        snmp_ok=False,
        api_ok=False,
        message="a b",
        snmp_message="a",
        api_message="b",
        linked_host_id="4242",
    )
    t = admin.post(f"/api/firewalls/{fw_id}/test").json()
    assert (t["snmp_message"], t["api_message"]) == ("a", "b")
    assert _row(admin, fw_id).zabbix_host_id == "4242"
    detail = admin.get("/api/audit", params={"action": "firewall.test"}).json()["items"][0]["detail"]
    assert detail["zabbix_host_linked"] is True
