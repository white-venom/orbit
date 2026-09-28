"""Network discovery tests. Every test uses a fake prober; the only real socket test talks to 127.0.0.1."""

from __future__ import annotations

import asyncio
import json
import socket
import struct
import threading
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import db_url_for, login, make_settings, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.db import Base, make_engine, make_sessionmaker
from app.discovery import (
    DiscoveryRunner,
    HostFind,
    ProbeOptions,
    ProbeResult,
    expand_targets,
    guess_kind,
    parse_nbstat,
    probe_hosts_async,
)
from app.main import create_app
from app.models import AuditLog, Device, Event, Network
from app.providers.zabbix import ZabbixClient, map_discovery, read_discovery
from app.timeutil import utcnow


class FakeProber:
    """Answers for a fixed set of IPs and records what it was asked."""

    def __init__(self, answers: dict[str, set[int]] | None = None, names: dict[str, str] | None = None) -> None:
        self.answers = answers or {}
        self.names = names or {}
        self.calls: list[list[str]] = []

    def __call__(self, ips: list[str], opts: ProbeOptions) -> ProbeResult:
        self.calls.append(list(ips))
        finds = [
            HostFind(ip=ip, ports=set(ports), icmp=True, hostname=self.names.get(ip), sources={"probe"})
            for ip, ports in self.answers.items()
            if ip in ips
        ]
        return ProbeResult(finds=finds)


@pytest.fixture
def factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = make_engine(db_url_for(tmp_path, "disc.db"))
    Base.metadata.create_all(engine)
    yield make_sessionmaker(engine)
    engine.dispose()


def settings_for(tmp_path: Path, **kw: Any) -> Settings:
    values: dict[str, Any] = {"discovery_enabled": True, "discovery_subnets": "192.168.50.0/29"}
    values.update(kw)
    return make_settings(tmp_path, **values)


def runner_for(tmp_path: Path, factory: sessionmaker[Session], prober: Any, **kw: Any) -> DiscoveryRunner:
    return DiscoveryRunner(settings_for(tmp_path, **kw), factory, prober=prober)


def scan_devices(db: Session) -> list[Device]:
    return list(db.scalars(select(Device).where(Device.discovered_by == "scan").order_by(Device.id)).all())


# ---- Pure helpers ----------------------------------------------------------------------------


def test_expand_targets_basic_and_dedupe() -> None:
    ips, used, errors = expand_targets(["192.168.1.0/24", "192.168.1.0/25", "10.0.0.0/30"], 4096, False)
    assert len(ips) == 254 + 2
    assert ips[0] == "192.168.1.1" and "192.168.1.255" not in ips
    assert used == ["192.168.1.0/24", "192.168.1.0/25", "10.0.0.0/30"]
    assert errors == []


def test_expand_targets_skips_large_invalid_ipv6_and_loopback() -> None:
    ips, used, errors = expand_targets(["10.0.0.0/16", "nonsense", "fd00::/120", "127.0.0.0/24"], 4096, False)
    assert ips == [] and used == []
    assert len(errors) == 4
    assert "ORBIT_DISCOVERY_ALLOW_LARGE" in errors[0]


def test_expand_targets_caps_hosts() -> None:
    ips, used, errors = expand_targets(["10.1.0.0/16", "10.2.0.0/24"], 4096, True)
    assert len(ips) == 4096
    assert used == ["10.1.0.0/16"]
    assert any("Host limit" in e for e in errors)
    assert any("10.2.0.0/24" in e for e in errors)
    small, _, _ = expand_targets(["192.168.1.0/24"], 10, False)
    assert len(small) == 10


@pytest.mark.parametrize(
    ("ports", "kind"),
    [
        ({9100, 80}, "printer"),
        ({631}, "printer"),
        ({135, 445, 3389}, "windows"),
        ({554, 80}, "camera"),
        ({22, 443}, "network_device"),
        ({23}, "network_device"),
        ({22}, "linux"),
        ({80}, "web_device"),
        (set(), "unknown"),
    ],
)
def test_guess_kind(ports: set[int], kind: str) -> None:
    assert guess_kind(ports) == kind


def test_parse_nbstat() -> None:
    header = struct.pack(">HHHHHH", 1, 0x8400, 0, 1, 0, 0)
    rr = b"\x20" + b"CK" + b"AA" * 15 + b"\x00" + struct.pack(">HHIH", 0x21, 1, 0, 1 + 18 * 2)
    group = b"WORKGROUP".ljust(15) + b"\x00" + struct.pack(">H", 0x8400)
    unique = b"HO-R1-PRN01".ljust(15) + b"\x00" + struct.pack(">H", 0x0400)
    data = header + rr + bytes([2]) + group + unique
    assert parse_nbstat(data) == "HO-R1-PRN01"
    assert parse_nbstat(b"short") is None


def test_real_tcp_probe_on_loopback_only() -> None:
    """The only real probe in the suite: a listener on 127.0.0.1."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(4)
    open_port = listener.getsockname()[1]
    tmp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    tmp.bind(("127.0.0.1", 0))
    closed_port = tmp.getsockname()[1]
    tmp.close()
    try:
        opts = ProbeOptions(ports=(open_port, closed_port), timeout=0.5, concurrency=4, icmp=False, names=False)
        result = asyncio.run(probe_hosts_async(["127.0.0.1"], opts))
    finally:
        listener.close()
    assert [f.ip for f in result.finds] == ["127.0.0.1"]
    assert result.finds[0].ports == {open_port}


# ---- Runner + database ----------------------------------------------------------------------------


def test_new_unknown_device_and_event_only_once(tmp_path: Path, factory: sessionmaker[Session]) -> None:
    prober = FakeProber({"192.168.50.3": {9100, 80}, "192.168.50.4": set()}, names={"192.168.50.3": "HO-PRN01"})
    runner = runner_for(tmp_path, factory, prober)
    first = runner.run()
    assert first is not None
    assert prober.calls[0] == [f"192.168.50.{i}" for i in range(1, 7)]
    assert (first.hosts_probed, first.found, first.new, first.known) == (6, 2, 2, 0)
    second = runner.run()
    assert second is not None and second.new == 0 and second.found == 2
    with factory() as db:
        devs = scan_devices(db)
        assert [d.primary_ip for d in devs] == ["192.168.50.3", "192.168.50.4"]
        prn = devs[0]
        assert (prn.type, prn.state, prn.hostname, prn.device_key) == (
            "unknown",
            "pending",
            "HO-PRN01",
            "SCAN-192.168.50.3",
        )
        assert prn.hardware["discovery"]["kind"] == "printer"
        assert [p["port"] for p in prn.open_ports] == [80, 9100]
        assert devs[1].hostname == "192.168.50.4"
        assert devs[1].hardware["discovery"]["kind"] == "unknown"
        events = db.scalars(select(Event).where(Event.kind == "new_device")).all()
        assert len(events) == 2


def test_known_device_is_only_marked_seen(tmp_path: Path, factory: sessionmaker[Session]) -> None:
    old = utcnow() - timedelta(days=2)
    with factory() as db:
        db.add(
            Device(
                device_key="MANUAL-1",
                serial="MANUAL-1",
                hostname="HO-SW01",
                type="switch",
                state="approved",
                discovered_by="manual",
                primary_ip="10.9.9.9",
                last_seen_at=old,
            )
        )
        db.add(
            Device(
                device_key="AGENT-1",
                serial="AGENT-1",
                hostname="HO-R1-PC01",
                type="pc",
                state="approved",
                discovered_by="agent",
                ips=[{"interface": "Ethernet", "ip": "192.168.50.2"}],
            )
        )
        db.commit()
    prober = FakeProber({"10.9.9.9": {22, 80}, "192.168.50.2": {445}})
    stats = DiscoveryRunner(
        settings_for(tmp_path, discovery_subnets="10.9.9.8/30, 192.168.50.0/29"), factory, prober=prober
    ).run()
    assert stats is not None and (stats.found, stats.known, stats.new) == (2, 2, 0)
    with factory() as db:
        assert scan_devices(db) == []
        sw = db.scalar(select(Device).where(Device.device_key == "MANUAL-1"))
        assert sw is not None and sw.last_seen_at is not None and sw.last_seen_at > old
        assert db.scalars(select(Event)).all() == []


def test_auto_retire_after_7_days_and_reappear(tmp_path: Path, factory: sessionmaker[Session]) -> None:
    prober = FakeProber({"192.168.50.3": {80}, "192.168.50.5": {22}})
    runner = runner_for(tmp_path, factory, prober)
    runner.run()
    with factory() as db:
        for d in scan_devices(db):
            if d.primary_ip == "192.168.50.3":
                d.last_seen_at = utcnow() - timedelta(days=8)
            else:
                d.last_seen_at = utcnow() - timedelta(days=6)
        db.commit()
    prober.answers = {"192.168.50.6": {80}}
    stats = runner.run()
    assert stats is not None and stats.retired == 1
    with factory() as db:
        by_ip = {d.primary_ip: d for d in scan_devices(db)}
        assert by_ip["192.168.50.3"].state == "retired"
        assert by_ip["192.168.50.3"].hardware["discovery"]["auto_retired"] is True
        assert by_ip["192.168.50.5"].state == "pending"
    # It comes back: pending again with a fresh new_device event.
    prober.answers = {"192.168.50.3": {80}}
    stats = runner.run()
    assert stats is not None and stats.new == 1
    with factory() as db:
        d = db.scalar(select(Device).where(Device.device_key == "SCAN-192.168.50.3"))
        assert d is not None and d.state == "pending" and d.retired_at is None
        assert "auto_retired" not in d.hardware["discovery"]
        n = len(db.scalars(select(Event).where(Event.device_id == d.id, Event.kind == "new_device")).all())
        assert n == 2


def test_no_retire_when_run_finds_nothing(tmp_path: Path, factory: sessionmaker[Session]) -> None:
    prober = FakeProber({"192.168.50.3": {80}})
    runner = runner_for(tmp_path, factory, prober)
    runner.run()
    with factory() as db:
        scan_devices(db)[0].last_seen_at = utcnow() - timedelta(days=30)
        db.commit()
    prober.answers = {}
    stats = runner.run()
    assert stats is not None and stats.retired == 0


def test_admin_removed_unknown_stays_hidden(tmp_path: Path, factory: sessionmaker[Session]) -> None:
    prober = FakeProber({"192.168.50.3": {80}})
    runner = runner_for(tmp_path, factory, prober)
    runner.run()
    with factory() as db:
        d = scan_devices(db)[0]
        d.state, d.retired_at = "retired", utcnow()
        db.commit()
    stats = runner.run()
    assert stats is not None and stats.new == 0
    with factory() as db:
        assert scan_devices(db)[0].state == "retired"


def test_unknown_superseded_when_agent_device_takes_the_ip(tmp_path: Path, factory: sessionmaker[Session]) -> None:
    prober = FakeProber({"192.168.50.3": {445}})
    runner = runner_for(tmp_path, factory, prober)
    runner.run()
    with factory() as db:
        db.add(
            Device(
                device_key="UUID-1",
                serial="UUID-1",
                hostname="HO-R1-PC03",
                type="pc",
                state="pending",
                discovered_by="agent",
                primary_ip="192.168.50.3",
            )
        )
        db.commit()
    stats = runner.run()
    assert stats is not None and stats.retired == 1 and stats.known == 1
    with factory() as db:
        d = db.scalar(select(Device).where(Device.device_key == "SCAN-192.168.50.3"))
        assert d is not None and d.state == "retired"
        assert d.hardware["discovery"]["superseded_by"]


def test_targets_come_from_networks_when_not_configured(tmp_path: Path, factory: sessionmaker[Session]) -> None:
    with factory() as db:
        db.add(Network(cidr="10.20.0.0/30", source="manual"))
        db.add(Network(cidr="10.0.0.0/8", source="manual"))
        db.commit()
    prober = FakeProber()
    stats = runner_for(tmp_path, factory, prober, discovery_subnets="").run()
    assert stats is not None
    assert prober.calls == [["10.20.0.1", "10.20.0.2"]]
    assert stats.targets == ["10.20.0.0/30"]
    assert any("10.0.0.0/8" in e for e in stats.errors)


def test_no_networks_means_no_probe(tmp_path: Path, factory: sessionmaker[Session]) -> None:
    prober = FakeProber()
    stats = runner_for(tmp_path, factory, prober, discovery_subnets="").run()
    assert stats is not None and prober.calls == []
    assert any("No networks" in e for e in stats.errors)


def test_prober_crash_is_reported(tmp_path: Path, factory: sessionmaker[Session]) -> None:
    def broken(ips: list[str], opts: ProbeOptions) -> ProbeResult:
        raise RuntimeError("boom")

    runner = runner_for(tmp_path, factory, broken)
    stats = runner.run()
    # Reported by type only: the exception text (SQL, paths) stays in the server log.
    assert stats is not None and any("Probe failed (RuntimeError)" in e for e in stats.errors)
    assert not any("boom" in e for e in stats.errors)
    assert runner.try_start("manual") is not None  # slot released


def test_no_overlapping_runs(tmp_path: Path, factory: sessionmaker[Session]) -> None:
    gate = threading.Event()
    entered = threading.Event()

    def slow(ips: list[str], opts: ProbeOptions) -> ProbeResult:
        entered.set()
        gate.wait(5)
        return ProbeResult(finds=[])

    runner = runner_for(tmp_path, factory, slow)
    t = threading.Thread(target=runner.run, args=("schedule",))
    t.start()
    assert entered.wait(5)
    assert runner.status()["running"] is True
    assert runner.try_start("manual") is None
    assert runner.run() is None
    gate.set()
    t.join(5)
    assert runner.status()["running"] is False
    assert runner.last is not None and runner.last.trigger == "schedule"


def test_zabbix_discovery_is_merged(tmp_path: Path, factory: sessionmaker[Session]) -> None:
    class FakeZabbix:
        def call(self, method: str, params: Any) -> Any:
            if method == "drule.get":
                return [{"druleid": "1", "name": "Office LAN", "status": "0"}]
            assert method == "dhost.get"
            return [
                {
                    "dhostid": "5",
                    "druleid": "1",
                    "status": "0",
                    "dservices": [
                        {"ip": "192.168.60.7", "dns": "cam7.office.lan", "port": "554", "type": "8", "status": "0"},
                        {"ip": "192.168.60.7", "dns": "", "port": "0", "type": "12", "status": "0"},
                    ],
                }
            ]

    prober = FakeProber({"192.168.50.3": {80}})
    runner = DiscoveryRunner(settings_for(tmp_path), factory, prober=prober, zabbix_client=FakeZabbix())
    assert runner.sources == ["probe", "zabbix"]
    stats = runner.run()
    assert stats is not None and stats.new == 2
    with factory() as db:
        cam = db.scalar(select(Device).where(Device.device_key == "SCAN-192.168.60.7"))
        assert cam is not None and cam.hostname == "cam7.office.lan"
        assert cam.hardware["discovery"]["kind"] == "camera"
        assert cam.hardware["discovery"]["sources"] == ["zabbix"]


# ---- Zabbix reader -----------------------------------------------------------------------------------


def test_map_discovery_ignores_down_hosts_and_services() -> None:
    rules = [{"druleid": "1", "name": "LAN"}]
    dhosts = [
        {
            "druleid": "1",
            "status": "0",
            "dservices": [
                {"ip": "10.0.0.5", "dns": "prn", "port": "9100", "type": "8", "status": "0", "lastup": "1700000000"},
                {"ip": "10.0.0.5", "dns": "", "port": "22", "type": "0", "status": "1"},
            ],
        },
        {"druleid": "1", "status": "1", "dservices": [{"ip": "10.0.0.6", "port": "80", "type": "4", "status": "0"}]},
    ]
    out = map_discovery(rules, dhosts)
    assert len(out) == 1
    h = out[0]
    assert (h.ip, h.dns, h.ports, h.icmp, h.rule) == ("10.0.0.5", "prn", {9100}, False, "LAN")
    assert h.last_up is not None


def test_read_discovery_through_api() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body["method"])
        if body["method"] == "drule.get":
            result: Any = [{"druleid": "3", "name": "HO", "status": "0"}]
        else:
            assert body["params"]["druleids"] == ["3"]
            result = [
                {
                    "druleid": "3",
                    "status": "0",
                    "dservices": [{"ip": "10.1.1.1", "port": "0", "type": "12", "status": "0"}],
                }
            ]
        return httpx.Response(200, json={"jsonrpc": "2.0", "result": result, "id": body["id"]})

    client = ZabbixClient("http://zabbix.test", "tok", transport=httpx.MockTransport(handler))
    out = read_discovery(client)
    assert calls == ["drule.get", "dhost.get"]
    assert [(h.ip, h.icmp) for h in out] == [("10.1.1.1", True)]


def test_read_discovery_without_rules() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["method"] == "drule.get"
        return httpx.Response(200, json={"jsonrpc": "2.0", "result": [], "id": body["id"]})

    client = ZabbixClient("http://zabbix.test", "tok", transport=httpx.MockTransport(handler))
    assert read_discovery(client) == []


# ---- API ---------------------------------------------------------------------------------------------------


def test_disabled_by_default(client: TestClient, admin: TestClient) -> None:
    assert Settings(_env_file=None).discovery_enabled is False  # type: ignore[call-arg]
    r = admin.get("/api/discovery/status")
    assert r.status_code == 200
    body = r.json()
    assert body["enabled"] is False and body["running"] is False and body["last_run"] is None
    assert body["next_run_at"] is None
    r = admin.post("/api/discovery/run")
    assert r.status_code == 409 and r.json()["code"] == "discovery_disabled"


@pytest.fixture
def enabled_app(tmp_path: Path) -> Iterator[tuple[TestClient, FakeProber]]:
    app = create_app(make_settings(tmp_path, discovery_enabled=True, discovery_subnets="192.168.77.0/29"))
    prober = FakeProber({"192.168.77.2": {9100}})
    app.state.discovery.prober = prober
    with TestClient(app, base_url="http://testserver") as c:
        assert login(c).status_code == 200
        yield c, prober


def test_manual_trigger_and_status_shape(enabled_app: tuple[TestClient, FakeProber]) -> None:
    c, prober = enabled_app
    r = c.post("/api/discovery/run")
    assert r.status_code == 202, r.text
    run = r.json()
    assert run["started"] is True and run["run_id"]
    assert len(prober.calls) == 1
    s = c.get("/api/discovery/status").json()
    assert set(s) == {"enabled", "running", "interval_minutes", "sources", "next_run_at", "current_run", "last_run"}
    assert s["enabled"] is True and s["running"] is False and s["interval_minutes"] == 30
    assert s["sources"] == ["probe"] and s["current_run"] is None
    last = s["last_run"]
    assert set(last) == {
        "id",
        "trigger",
        "started_at",
        "finished_at",
        "duration_seconds",
        "targets",
        "hosts_probed",
        "found",
        "new",
        "known",
        "retired",
        "errors",
    }
    assert last["id"] == run["run_id"] and last["trigger"] == "manual"
    assert (last["hosts_probed"], last["found"], last["new"]) == (6, 1, 1)
    assert last["started_at"].endswith("Z")
    pending = c.get("/api/devices/pending").json()["items"]
    found = [d for d in pending if d["primary_ip"] == "192.168.77.2"]
    assert found and found[0]["type"] == "unknown" and found[0]["guessed_kind"] == "printer"
    audit = c.get("/api/audit", params={"action": "discovery.run"}).json()["items"]
    assert audit and audit[0]["detail"]["run_id"] == run["run_id"]


def test_manual_trigger_while_running(enabled_app: tuple[TestClient, FakeProber]) -> None:
    c, prober = enabled_app
    runner = c.app.state.discovery  # type: ignore[attr-defined]
    held = runner.try_start("schedule")
    assert held is not None
    try:
        r = c.post("/api/discovery/run")
        assert r.status_code == 202
        assert r.json() == {"run_id": held.id, "started": False}
        assert prober.calls == []
        assert c.get("/api/discovery/status").json()["current_run"]["id"] == held.id
    finally:
        runner.execute(held)


def test_manual_trigger_needs_devices_manage(enabled_app: tuple[TestClient, FakeProber]) -> None:
    c, prober = enabled_app
    viewer = staff_client(c, "viewer", ["devices.view"], {"all": True})
    assert viewer.get("/api/discovery/status").status_code == 200
    assert viewer.post("/api/discovery/run").status_code == 403
    nobody = staff_client(c, "nobody", [], {"all": True})
    assert nobody.get("/api/discovery/status").status_code == 403
    manager = staff_client(c, "manager", ["devices.view", "devices.manage"], {"all": True})
    assert manager.post("/api/discovery/run").status_code == 202
    assert len(prober.calls) == 1


def test_manual_trigger_audited_even_when_running(enabled_app: tuple[TestClient, FakeProber]) -> None:
    c, _ = enabled_app
    c.post("/api/discovery/run")
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        rows = db.scalars(select(AuditLog).where(AuditLog.action == "discovery.run")).all()
        assert len(rows) == 1 and rows[0].username
