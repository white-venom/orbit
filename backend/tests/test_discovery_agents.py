"""Network discovery from the agents' neighbour (ARP) tables (item orbit.neighbors), with fake Zabbix item values."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import db_url_for, make_settings
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app import discovery
from app.config import Settings
from app.db import Base, make_engine, make_sessionmaker
from app.discovery import (
    AGENT_NOTE,
    FIRST_SEEN_KEY,
    KEY_NEIGHBORS,
    MAX_NEW_PER_AGENT,
    MAX_NEW_PER_RUN,
    PRIVATE_MAC,
    DiscoveryRunner,
    HostFind,
    ProbeOptions,
    ProbeResult,
    load_first_seen,
    mac_vendor,
    normalize_mac,
    parse_neighbors,
    parse_sources,
)
from app.models import AppSetting, AuditLog, Device, Event, Firewall
from app.timeutil import iso, utcnow

HP_MAC = "3C:52:82:1A:7F:02"  # HP
CAM_MAC = "44:19:B6:00:00:07"  # Hikvision
PLAIN_MAC = "12:34:56:00:00:01"  # locally administered (a phone's private Wi-Fi MAC)


class FakeZabbix:
    """item.get for orbit.neighbors: {hostid: (clock, value)}; records the calls."""

    def __init__(self) -> None:
        self.values: dict[str, tuple[int, Any]] = {}
        self.calls: list[dict[str, Any]] = []

    def set(self, hostid: str, at: datetime, neighbors: list[dict[str, Any]] | str) -> None:
        value = neighbors if isinstance(neighbors, str) else json.dumps({"collected_at": "x", "neighbors": neighbors})
        self.values[hostid] = (int(at.timestamp()), value)

    def item_get(self, **params: Any) -> list[dict[str, Any]]:
        self.calls.append(params)
        assert params["filter"] == {"key_": [KEY_NEIGHBORS]}
        return [
            {"itemid": f"9{h}", "hostid": h, "key_": KEY_NEIGHBORS, "lastclock": str(clock), "lastvalue": value}
            for h, (clock, value) in self.values.items()
            if h in params["hostids"]
        ]


def nb(ip: str, mac: str, state: str = "reachable") -> dict[str, Any]:
    return {"ip": ip, "mac": mac, "state": state, "interface": "Ethernet"}


@pytest.fixture
def factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = make_engine(db_url_for(tmp_path, "agents.db"))
    Base.metadata.create_all(engine)
    yield make_sessionmaker(engine)
    engine.dispose()


def settings_for(tmp_path: Path, **kw: Any) -> Settings:
    values: dict[str, Any] = {"discovery_enabled": True}
    values.update(kw)
    return make_settings(tmp_path, **values)


def no_probe(ips: list[str], opts: ProbeOptions) -> ProbeResult:
    raise AssertionError("the VM's own probe must not run with the default sources")


def add_agent(db: Session, n: int, ip: str, mac: str, state: str = "approved", host: str | None = None) -> Device:
    d = Device(
        device_key=f"AGENT-{n}",
        serial=f"AGENT-{n}",
        hostname=f"HO-R1-PC{n:02d}",
        type="pc",
        state=state,
        discovered_by="agent",
        zabbix_host_id=host or str(100 + n),
        primary_ip=ip,
        ips=[{"interface": "Ethernet", "ip": ip, "prefix": 24, "mac": mac, "gateway": "192.168.5.1"}],
        last_seen_at=utcnow() - timedelta(hours=1),
    )
    db.add(d)
    db.flush()
    return d


def scan_rows(db: Session) -> list[Device]:
    return list(db.scalars(select(Device).where(Device.discovered_by == "scan").order_by(Device.id)).all())


def runner(tmp_path: Path, factory: sessionmaker[Session], zbx: Any, **kw: Any) -> DiscoveryRunner:
    return DiscoveryRunner(settings_for(tmp_path, **kw), factory, prober=no_probe, zabbix_client=zbx)


@pytest.fixture
def office(factory: sessionmaker[Session]) -> dict[str, Device]:
    with factory() as db:
        out = {
            "pc1": add_agent(db, 1, "192.168.5.11", "10:FF:E0:00:00:11"),
            "pc2": add_agent(db, 2, "192.168.5.12", "10:FF:E0:00:00:12"),
            "pending": add_agent(db, 3, "192.168.5.13", "10:FF:E0:00:00:13", state="pending"),
        }
        db.commit()
        return {k: v for k, v in out.items()}


# ---- Pure helpers --------------------------------------------------------------------------------------------


def test_default_source_is_agents_and_parse_sources() -> None:
    assert Settings(_env_file=None).discovery_sources == "agents"  # type: ignore[call-arg]
    assert Settings(_env_file=None).discovery_enabled is False  # type: ignore[call-arg]
    assert parse_sources("agents") == ({"agents"}, [])
    assert parse_sources("") == ({"agents"}, [])
    assert parse_sources("agents, active") == ({"agents", "active"}, [])
    assert parse_sources("Probe;neighbours") == ({"active", "agents"}, [])
    assert parse_sources("none") == (set(), [])
    assert parse_sources("agents,bogus") == ({"agents"}, ["bogus"])


def test_normalize_mac_and_vendor() -> None:
    assert normalize_mac("3c-52-82-1a-7f-02") == HP_MAC
    assert normalize_mac("3c52821a7f02") == HP_MAC
    for bad in (
        "",
        "00:00:00:00:00:00",
        "FF:FF:FF:FF:FF:FF",
        "01:00:5E:00:00:FB",
        "3c:52-82:1a:7f:02",
        "zz:11:22:33:44:55",
        None,
        5,
    ):
        assert normalize_mac(bad) is None, bad
    assert mac_vendor(HP_MAC) == ("HP", None)
    assert mac_vendor(CAM_MAC) == ("Hikvision", "camera")
    assert mac_vendor("00:26:AB:00:00:01") == ("Epson", "printer")
    assert mac_vendor(PLAIN_MAC) == (PRIVATE_MAC, None)
    assert mac_vendor("52:54:00:12:34:56") == ("QEMU / KVM VM", None)  # listed, although locally administered
    assert mac_vendor("00:11:22:33:44:55") == (None, None)


def test_parse_neighbors_filters() -> None:
    value = {
        "collected_at": "2026-09-30T10:00:00Z",
        "neighbors": [
            nb("192.168.5.40", "3c-52-82-1a-7f-02"),
            nb("192.168.5.40", HP_MAC),  # duplicate
            nb("192.168.5.41", HP_MAC, "STALE"),
            nb("192.168.5.42", "00:11:22:33:44:55", "permanent"),
            nb("192.168.5.43", "00:11:22:33:44:56", "unreachable"),
            nb("192.168.5.44", "00:11:22:33:44:57", "incomplete"),
            nb("192.168.5.255", "FF:FF:FF:FF:FF:FF"),
            nb("224.0.0.22", "01:00:5E:00:00:16", "permanent"),
            nb("8.8.8.8", "00:11:22:33:44:58"),  # public: not a LAN device
            nb("169.254.1.2", "00:11:22:33:44:59"),
            nb("0.0.0.0", "00:11:22:33:44:5A"),
            nb("not-an-ip", "00:11:22:33:44:5B"),
            nb("192.168.5.45", "00:00:00:00:00:00"),
            "junk",
        ],
    }
    assert parse_neighbors(json.dumps(value)) == [
        ("192.168.5.40", HP_MAC, "reachable"),
        ("192.168.5.41", HP_MAC, "stale"),
        ("192.168.5.42", "00:11:22:33:44:55", "permanent"),
    ]
    assert parse_neighbors("not json") is None
    assert parse_neighbors(json.dumps([1, 2])) is None
    assert parse_neighbors(json.dumps({"neighbors": []})) == []
    many = {
        "neighbors": [
            nb(f"10.1.{i // 250}.{i % 250 + 1}", f"00:11:22:33:{i // 256:02X}:{i % 256:02X}") for i in range(1500)
        ]
    }
    assert len(parse_neighbors(many) or []) == 1024


# ---- Runs ------------------------------------------------------------------------------------------------------------


def test_one_find_per_mac_across_agents(
    tmp_path: Path, factory: sessionmaker[Session], office: dict[str, Device]
) -> None:
    now = utcnow()
    zbx = FakeZabbix()
    zbx.set("101", now - timedelta(minutes=3), [nb("192.168.5.40", HP_MAC), nb("192.168.5.50", CAM_MAC, "stale")])
    zbx.set("102", now - timedelta(minutes=9), [nb("192.168.5.40", HP_MAC, "stale"), nb("192.168.5.60", PLAIN_MAC)])
    zbx.set("103", now, [nb("192.168.5.99", "00:11:22:33:44:99")])  # a pending PC: not read
    r = runner(tmp_path, factory, zbx)
    assert r.sources == ["agents"]
    stats = r.run()
    assert stats is not None and stats.sources == ["agents"] and stats.hosts_probed == 0
    assert set(zbx.calls[0]["hostids"]) == {"101", "102"}  # approved agents only
    # Both PCs list the printer: listed now. The camera and the phone (one PC each) wait for a second sighting.
    assert (stats.agents, stats.found, stats.new, stats.known, stats.waiting) == (2, 3, 1, 0, 2)
    assert any("New devices seen once" in e and e.endswith(": 2") for e in stats.errors)
    with factory() as db:
        assert [d.primary_ip for d in scan_rows(db)] == ["192.168.5.40"]
    # The PCs' next tables list them again.
    zbx.set("101", now - timedelta(minutes=1), [nb("192.168.5.40", HP_MAC), nb("192.168.5.50", CAM_MAC, "stale")])
    zbx.set("102", now - timedelta(minutes=2), [nb("192.168.5.40", HP_MAC, "stale"), nb("192.168.5.60", PLAIN_MAC)])
    stats = r.run()
    assert stats is not None and (stats.found, stats.new, stats.waiting) == (3, 2, 0)
    with factory() as db:
        rows = {d.primary_ip: d for d in scan_rows(db)}
        assert set(rows) == {"192.168.5.40", "192.168.5.50", "192.168.5.60"}
        prn = rows["192.168.5.40"]
        info = prn.hardware["discovery"]
        assert (prn.device_key, prn.hostname, prn.type, prn.state) == (
            f"SCAN-{HP_MAC}",
            "192.168.5.40",
            "unknown",
            "pending",
        )
        assert (info["mac"], info["vendor"], info["neighbor_state"], info["reporters"]) == (
            HP_MAC,
            "HP",
            "reachable",
            2,
        )
        assert info["seen_by"] == ["HO-R1-PC01", "HO-R1-PC02"] and info["sources"] == ["agents"]
        assert info["kind"] == "unknown" and info["first_run_id"] != stats.id  # made by the first run
        assert rows["192.168.5.50"].hardware["discovery"]["first_run_id"] == stats.id
        # last seen = the newest table in which it was reachable (PC01, 1 minute ago), not the run time
        assert prn.last_seen_at == (now - timedelta(minutes=1)).replace(microsecond=0)
        assert prn.ips == [
            {"interface": "scan", "ip": "192.168.5.40", "prefix": 32, "mac": HP_MAC, "gateway": None, "dhcp": False}
        ]
        assert prn.notes == f"{AGENT_NOTE}. Maker (from the MAC): HP"
        cam = rows["192.168.5.50"].hardware["discovery"]
        assert (cam["kind"], cam["vendor"], cam["neighbor_state"]) == ("camera", "Hikvision", "stale")
        assert "last_confirmed_at" not in cam
        assert rows["192.168.5.60"].hardware["discovery"]["vendor"] == PRIVATE_MAC
        titles = sorted(e.title for e in db.scalars(select(Event).where(Event.kind == "new_device")).all())
        assert titles[0] == "Unknown device found on the network: 192.168.5.40 (HP)"
        assert len(titles) == 3
    # The same tables again: nothing new.
    again = r.run()
    assert again is not None and again.new == 0 and again.found == 3


def test_known_devices_by_mac_or_ip_and_firewalls_are_not_listed(
    tmp_path: Path, factory: sessionmaker[Session], office: dict[str, Device]
) -> None:
    now = utcnow()
    with factory() as db:
        db.add(
            Device(
                device_key="MANUAL-1",
                serial="MANUAL-1",
                hostname="HO-SW01",
                type="switch",
                state="approved",
                discovered_by="manual",
                primary_ip="192.168.5.2",
            )
        )
        # An unknown device an admin approved as a printer: discovery's own find, so its "last seen" does move.
        db.add(
            Device(
                device_key=f"SCAN-{HP_MAC}",
                serial=f"SCAN-{HP_MAC}",
                hostname="HO-PRN01",
                type="printer",
                state="approved",
                discovered_by="scan",
                primary_ip="192.168.5.40",
                hardware={"discovery": {"mac": HP_MAC}},
                last_seen_at=now - timedelta(days=1),
            )
        )
        db.add(Firewall(name="HO FortiGate", brand="fortigate", mgmt_ip="192.168.5.1"))
        db.commit()
    zbx = FakeZabbix()
    zbx.set(
        "101",
        now,
        [
            nb("192.168.5.1", "00:09:0F:AA:BB:CC"),  # the firewall
            nb("192.168.5.2", "00:11:22:33:44:02"),  # a manual device, by IP
            nb("192.168.5.77", "10:FF:E0:00:00:12"),  # PC02's MAC at another IP (e.g. its second address)
            nb("192.168.5.12", "10:FF:E0:00:00:12", "stale"),
            nb("192.168.5.40", HP_MAC),  # the approved printer
        ],
    )
    with factory() as db:
        pc2_seen = db.scalar(select(Device.last_seen_at).where(Device.device_key == "AGENT-2"))
    stats = runner(tmp_path, factory, zbx).run()
    assert stats is not None and (stats.found, stats.known, stats.new) == (4, 4, 0)
    with factory() as db:
        assert [d.state for d in scan_rows(db)] == ["approved"]
        pc2 = db.scalar(select(Device).where(Device.device_key == "AGENT-2"))
        # Reachable in PC01's table, but an agent PC has its own data: one PC's table never moves its "last seen".
        assert pc2 is not None and pc2.last_seen_at == pc2_seen and pc2_seen is not None and pc2_seen < now
        sw = db.scalar(select(Device).where(Device.device_key == "MANUAL-1"))
        assert sw is not None and sw.last_seen_at is None  # nor that of a device added by hand
        prn = db.scalar(select(Device).where(Device.device_key == f"SCAN-{HP_MAC}"))
        assert prn is not None and prn.last_seen_at == now


def test_old_tables_and_bad_values_are_skipped(
    tmp_path: Path, factory: sessionmaker[Session], office: dict[str, Device]
) -> None:
    now = utcnow()
    zbx = FakeZabbix()
    zbx.set("101", now - timedelta(days=8), [nb("192.168.5.40", HP_MAC)])  # older than the max age (7 days)
    zbx.set("102", now, "{broken")
    stats = runner(tmp_path, factory, zbx).run()
    assert stats is not None and (stats.agents, stats.found) == (0, 0)
    assert any("No PC has sent a neighbour table yet" in e for e in stats.errors)
    stats = runner(tmp_path, factory, zbx, discovery_max_age_days=10).run()
    assert stats is not None and (stats.agents, stats.new, stats.waiting) == (1, 0, 1)  # read (first sighting)


def test_stale_only_device_is_listed_but_never_revived_by_stale_entries(
    tmp_path: Path, factory: sessionmaker[Session], office: dict[str, Device]
) -> None:
    now = utcnow()
    zbx = FakeZabbix()
    zbx.set("101", now - timedelta(minutes=10), [nb("192.168.5.40", HP_MAC, "stale")])
    r = runner(tmp_path, factory, zbx)
    r.run()  # first sighting
    zbx.set("101", now - timedelta(minutes=5), [nb("192.168.5.40", HP_MAC, "stale")])
    r.run()
    with factory() as db:
        d = scan_rows(db)[0]
        first_seen = d.last_seen_at
        assert first_seen == now - timedelta(minutes=5)
    zbx.set("101", now, [nb("192.168.5.40", HP_MAC, "stale")])
    r.run()
    with factory() as db:
        assert scan_rows(db)[0].last_seen_at == first_seen  # a stale entry is not proof it is there now
        scan_rows(db)[0].last_seen_at = now - timedelta(days=8)
        db.commit()
    stats = r.run()
    assert stats is not None and stats.retired == 1
    stats = r.run()  # still only stale: stays retired, no new event
    assert stats is not None and stats.new == 0
    with factory() as db:
        assert scan_rows(db)[0].state == "retired"
    zbx.set("101", now, [nb("192.168.5.40", HP_MAC, "reachable")])
    stats = r.run()
    assert stats is not None and stats.new == 1
    with factory() as db:
        d = scan_rows(db)[0]
        assert d.state == "pending" and d.last_seen_at == now
        assert len(db.scalars(select(Event).where(Event.device_id == d.id)).all()) == 2


def test_ignored_ip_or_mac_stays_hidden(
    tmp_path: Path, factory: sessionmaker[Session], office: dict[str, Device]
) -> None:
    now = utcnow()
    with factory() as db:
        for key, ip, mac in (("SCAN-192.168.5.40", "192.168.5.40", None), (f"SCAN-{CAM_MAC}", "192.168.5.50", CAM_MAC)):
            info: dict[str, Any] = {"ignored": True, "ignored_by": "admin"}
            if mac:
                info["mac"] = mac
            db.add(
                Device(
                    device_key=key,
                    serial=key,
                    hostname=ip,
                    type="unknown",
                    state="retired",
                    discovered_by="scan",
                    primary_ip=ip,
                    hardware={"discovery": info},
                    retired_at=now - timedelta(days=1),
                )
            )
        db.commit()
    zbx = FakeZabbix()
    zbx.set("101", now, [nb("192.168.5.40", HP_MAC), nb("192.168.5.51", CAM_MAC)])  # the camera moved to .51
    stats = runner(tmp_path, factory, zbx).run()
    assert stats is not None and stats.new == 0
    with factory() as db:
        rows = scan_rows(db)
        assert [d.state for d in rows] == ["retired", "retired"]
        assert all(d.last_seen_at == now for d in rows)  # the Ignored list still shows when it was last seen


def test_probe_row_gets_the_mac_and_a_moved_device_follows_its_ip(
    tmp_path: Path, factory: sessionmaker[Session], office: dict[str, Device]
) -> None:
    now = utcnow()
    with factory() as db:
        db.add(
            Device(
                device_key="SCAN-192.168.5.40",
                serial="SCAN-192.168.5.40",
                hostname="192.168.5.40",
                type="unknown",
                state="pending",
                discovered_by="scan",
                primary_ip="192.168.5.40",
                hardware={"discovery": {"kind": "printer", "ports": [9100], "icmp": True, "sources": ["probe"]}},
                open_ports=[{"proto": "tcp", "port": 9100, "address": "192.168.5.40", "process": ""}],
                last_seen_at=now - timedelta(days=1),
            )
        )
        db.commit()
    zbx = FakeZabbix()
    zbx.set("101", now, [nb("192.168.5.40", HP_MAC)])
    r = runner(tmp_path, factory, zbx)
    stats = r.run()
    assert stats is not None and stats.new == 0
    with factory() as db:
        [d] = scan_rows(db)
        info = d.hardware["discovery"]
        assert d.device_key == "SCAN-192.168.5.40" and info["mac"] == HP_MAC
        assert info["ports"] == [9100] and info["kind"] == "printer" and len(d.open_ports) == 1  # probe data kept
    zbx.set("101", now, [nb("192.168.5.41", HP_MAC)])  # DHCP gave it another address
    stats = r.run()
    assert stats is not None and stats.new == 0
    with factory() as db:
        [d] = scan_rows(db)
        assert (d.primary_ip, d.hostname) == ("192.168.5.41", "192.168.5.41")


def test_agents_and_probe_together(tmp_path: Path, factory: sessionmaker[Session], office: dict[str, Device]) -> None:
    now = utcnow()

    class ZabbixNoRules(FakeZabbix):
        def call(self, method: str, params: Any) -> Any:
            assert method == "drule.get"
            return []

    def prober(ips: list[str], opts: ProbeOptions) -> ProbeResult:
        assert ips == [f"192.168.9.{i}" for i in range(41, 47)]
        return ProbeResult(finds=[HostFind(ip="192.168.9.41", ports={9100}, icmp=True, sources={"probe"})])

    zbx = ZabbixNoRules()
    zbx.set("101", now - timedelta(minutes=5), [nb("192.168.9.41", HP_MAC), nb("192.168.9.42", "00:11:22:33:44:42")])
    r = DiscoveryRunner(
        settings_for(tmp_path, discovery_sources="agents,active", discovery_subnets="192.168.9.40/29"),
        factory,
        prober=prober,
        zabbix_client=zbx,
    )
    assert r.sources == ["agents", "probe", "zabbix"]
    stats = r.run()
    # A MAC only one PC reported waits for a second sighting, even when the probe answered at its address.
    assert stats is not None and (stats.found, stats.new, stats.waiting) == (2, 0, 2)
    zbx.set("101", now, [nb("192.168.9.41", HP_MAC), nb("192.168.9.42", "00:11:22:33:44:42")])
    stats = r.run()
    assert stats is not None and (stats.found, stats.new) == (2, 2)
    with factory() as db:
        prn = db.scalar(select(Device).where(Device.device_key == f"SCAN-{HP_MAC}"))
        assert prn is not None
        info = prn.hardware["discovery"]
        assert (info["ports"], info["kind"], info["sources"]) == ([9100], "printer", ["agents", "probe"])


def test_open_unknown_superseded_when_an_agent_reports_its_mac(
    tmp_path: Path, factory: sessionmaker[Session], office: dict[str, Device]
) -> None:
    now = utcnow()
    zbx = FakeZabbix()
    zbx.set("101", now - timedelta(minutes=5), [nb("192.168.5.40", "00:11:22:33:44:40")])
    r = runner(tmp_path, factory, zbx)
    r.run()
    zbx.set("101", now, [nb("192.168.5.40", "00:11:22:33:44:40")])
    listed = r.run()
    assert listed is not None and listed.new == 1
    with factory() as db:
        # The agent gets installed on that PC; it reports the same MAC on a new address.
        add_agent(db, 7, "192.168.5.47", "00:11:22:33:44:40")
        db.commit()
    stats = r.run()
    assert stats is not None and stats.retired == 1
    with factory() as db:
        [d] = scan_rows(db)
        assert d.state == "retired" and d.hardware["discovery"]["superseded_by"]


def test_run_history_survives_a_restart(
    tmp_path: Path, factory: sessionmaker[Session], office: dict[str, Device]
) -> None:
    zbx = FakeZabbix()
    zbx.set("101", utcnow(), [nb("192.168.5.40", HP_MAC), nb("192.168.5.41", CAM_MAC)])
    zbx.set("102", utcnow(), [nb("192.168.5.40", HP_MAC)])
    first = runner(tmp_path, factory, zbx)
    stats = first.run()
    assert stats is not None
    later = runner(tmp_path, factory, zbx)  # a new process: nothing in memory
    last = later.status()["last_run"]
    assert last is not None and last.id == stats.id and last.new == 1 and last.sources == ["agents"]
    assert last.waiting == 1 and last.finished_at == stats.finished_at


def test_notes_without_zabbix_and_unknown_source_words(tmp_path: Path, factory: sessionmaker[Session]) -> None:
    r = DiscoveryRunner(settings_for(tmp_path, discovery_sources="agents,bogus"), factory, prober=no_probe)
    assert r.sources == []
    stats = r.run()
    assert stats is not None and stats.found == 0
    assert any("'bogus' is not a source" in e for e in stats.errors)
    assert any("needs the Zabbix data source" in e for e in stats.errors)
    none = DiscoveryRunner(settings_for(tmp_path, discovery_sources="none"), factory, prober=no_probe).run()
    assert none is not None and any("No discovery source is on" in e for e in none.errors)


def test_zabbix_error_is_reported_by_type(
    tmp_path: Path, factory: sessionmaker[Session], office: dict[str, Device]
) -> None:
    class Down:
        def item_get(self, **params: Any) -> list[dict[str, Any]]:
            raise RuntimeError("secret detail")

    stats = runner(tmp_path, factory, Down()).run()
    assert stats is not None
    assert any("Agent neighbour tables not read (RuntimeError)" in e for e in stats.errors)
    assert not any("secret detail" in e for e in stats.errors)


def test_too_many_neighbours_are_capped(
    tmp_path: Path, factory: sessionmaker[Session], office: dict[str, Device]
) -> None:
    zbx = FakeZabbix()
    table = [nb(f"10.2.0.{i}", f"00:11:22:33:55:{i:02X}") for i in range(1, 31)]
    zbx.set("101", utcnow() - timedelta(minutes=5), table)
    r = runner(tmp_path, factory, zbx, discovery_max_hosts=10)
    stats = r.run()
    assert stats is not None and (stats.new, stats.waiting) == (0, 10)
    assert any("only the 10 seen last are used" in e for e in stats.errors)
    zbx.set("101", utcnow(), table)
    stats = r.run()
    assert stats is not None and stats.new == 10


# ---- Flood guard (security review B9) --------------------------------------------------------------------------------


def unique_table(agent: int, n: int) -> list[dict[str, Any]]:
    """n neighbours only this PC lists."""
    return [
        nb(f"10.{agent}.{i // 250}.{i % 250 + 1}", f"00:11:22:{agent:02X}:{i // 256:02X}:{i % 256:02X}")
        for i in range(n)
    ]


def test_new_mac_needs_a_second_sighting_that_survives_a_restart(
    tmp_path: Path, factory: sessionmaker[Session], office: dict[str, Device]
) -> None:
    now = utcnow()
    zbx = FakeZabbix()
    zbx.set("101", now - timedelta(minutes=20), [nb("192.168.5.40", HP_MAC)])
    stats = runner(tmp_path, factory, zbx).run()
    assert stats is not None and (stats.found, stats.new, stats.waiting) == (1, 0, 1)
    with factory() as db:
        assert scan_rows(db) == [] and db.scalars(select(Event)).all() == []
        assert load_first_seen(db, utcnow()) == {HP_MAC: now - timedelta(minutes=20)}
    # The same table read again (the PC has sent nothing new since) is not a second sighting.
    stats = runner(tmp_path, factory, zbx).run()
    assert stats is not None and (stats.new, stats.waiting) == (0, 1)
    # The PC's next table is, also for a new process (the first sighting is in the database).
    zbx.set("101", now, [nb("192.168.5.40", HP_MAC)])
    stats = runner(tmp_path, factory, zbx).run()
    assert stats is not None and (stats.new, stats.waiting) == (1, 0)
    with factory() as db:
        assert [d.device_key for d in scan_rows(db)] == [f"SCAN-{HP_MAC}"]
        assert load_first_seen(db, utcnow()) == {}  # listed: not kept any more


def test_first_sightings_expire_after_two_days(
    tmp_path: Path, factory: sessionmaker[Session], office: dict[str, Device]
) -> None:
    now = utcnow()
    with factory() as db:
        db.add(
            AppSetting(
                key=FIRST_SEEN_KEY,
                value={
                    HP_MAC: iso(now - timedelta(days=3)),  # too old: this table is a first sighting again
                    CAM_MAC: iso(now - timedelta(days=1)),
                    "junk": iso(now),
                    PLAIN_MAC: 5,
                },
            )
        )
        db.commit()
    zbx = FakeZabbix()
    zbx.set("101", now, [nb("192.168.5.40", HP_MAC), nb("192.168.5.50", CAM_MAC)])
    stats = runner(tmp_path, factory, zbx).run()
    assert stats is not None and (stats.new, stats.waiting) == (1, 1)
    with factory() as db:
        assert [d.device_key for d in scan_rows(db)] == [f"SCAN-{CAM_MAC}"]
        assert load_first_seen(db, utcnow()) == {HP_MAC: now}


def test_first_sightings_per_pc_and_run_are_limited(
    tmp_path: Path, factory: sessionmaker[Session], office: dict[str, Device], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(discovery, "FIRST_SEEN_PER_AGENT", 5)
    monkeypatch.setattr(discovery, "FIRST_SEEN_PER_RUN", 8)
    monkeypatch.setattr(discovery, "FIRST_SEEN_MAX", 6)
    zbx = FakeZabbix()
    zbx.set("101", utcnow(), unique_table(1, 10))
    zbx.set("102", utcnow(), unique_table(2, 10))
    stats = runner(tmp_path, factory, zbx).run()
    assert stats is not None and (stats.found, stats.new, stats.waiting) == (20, 0, 8)  # 5 of PC01, 3 of PC02
    assert any("New devices not noted this run (at most 5 per reporting PC and 8 per run)" in e for e in stats.errors)
    with factory() as db:
        assert len(load_first_seen(db, utcnow())) == 6  # the store keeps at most FIRST_SEEN_MAX


def test_new_devices_are_limited_per_pc_and_per_run(
    tmp_path: Path, factory: sessionmaker[Session], office: dict[str, Device]
) -> None:
    assert (MAX_NEW_PER_AGENT, MAX_NEW_PER_RUN) == (32, 128)
    now = utcnow()
    with factory() as db:
        for n in (4, 5, 6):
            add_agent(db, n, f"192.168.5.{10 + n}", f"10:FF:E0:00:00:{10 + n:02X}")
        db.commit()
    zbx = FakeZabbix()
    sizes = {1: 40, 2: 30, 4: 30, 5: 30, 6: 30}  # 160 devices each only one PC lists

    def tables(at: datetime) -> None:
        for agent, n in sizes.items():
            rows = unique_table(agent, n)
            if agent in (1, 2):
                rows.append(nb("192.168.5.40", HP_MAC))  # both list the printer
            zbx.set(str(100 + agent), at, rows)

    tables(now - timedelta(minutes=10))
    r = runner(tmp_path, factory, zbx)
    stats = r.run()
    assert stats is not None and (stats.found, stats.new, stats.waiting, stats.deferred) == (161, 1, 160, 0)
    tables(now - timedelta(minutes=5))
    stats = r.run()
    # PC01: 32 of its 40; PC02, PC04, PC05: 30 each; PC06: the 6 left of the 128.
    assert stats is not None and (stats.new, stats.deferred, stats.waiting) == (128, 32, 0)
    assert any(
        e
        == "New devices over this run's limit (at most 32 per reporting PC and 128 per run), listed in a later run: 32"
        for e in stats.errors
    )
    with factory() as db:
        assert len(scan_rows(db)) == 129
        assert len(db.scalars(select(Event).where(Event.kind == "new_device")).all()) == 129
        per_pc = {a: sum(1 for d in scan_rows(db) if d.primary_ip.startswith(f"10.{a}.")) for a in sizes}
        assert per_pc == {1: 32, 2: 30, 4: 30, 5: 30, 6: 6}
    # The rest come in the next run (seen twice already: same tables).
    stats = r.run()
    assert stats is not None and (stats.new, stats.deferred) == (32, 0)
    with factory() as db:
        assert len(scan_rows(db)) == 161


def scan_row(key: str, ip: str, mac: str | None, retired_days: float | None, **kw: Any) -> Device:
    info: dict[str, Any] = {"kind": "unknown", "sources": ["agents"], "auto_retired": True}
    if mac:
        info["mac"] = mac
    info.update(kw.pop("info", {}))
    now = utcnow()
    values: dict[str, Any] = {
        "device_key": key,
        "serial": key,
        "hostname": ip,
        "type": "unknown",
        "state": "retired" if retired_days is not None else "pending",
        "discovered_by": "scan",
        "primary_ip": ip,
        "notes": f"{AGENT_NOTE}. Maker (from the MAC): HP",
        "hardware": {"discovery": info},
        "created_at": now - timedelta(days=60),
        "last_seen_at": now - timedelta(days=45),
        "retired_at": now - timedelta(days=retired_days) if retired_days is not None else None,
    }
    values.update(kw)
    return Device(**values)


def test_untouched_unknowns_retired_30_days_ago_are_deleted(
    tmp_path: Path, factory: sessionmaker[Session], office: dict[str, Device]
) -> None:
    with factory() as db:
        rows = {
            "old": scan_row("SCAN-00:11:22:00:00:01", "192.168.5.101", "00:11:22:00:00:01", 31),
            "old_probe": scan_row("SCAN-192.168.5.102", "192.168.5.102", None, 40, notes="Found by network scan"),
            "recent": scan_row("SCAN-00:11:22:00:00:03", "192.168.5.103", "00:11:22:00:00:03", 10),
            "audited": scan_row("SCAN-00:11:22:00:00:04", "192.168.5.104", "00:11:22:00:00:04", 31),
            "ignored": scan_row(
                "SCAN-192.168.5.105", "192.168.5.105", None, 60, info={"auto_retired": False, "ignored": True}
            ),
            "removed": scan_row("SCAN-192.168.5.106", "192.168.5.106", None, 60, info={"auto_retired": False}),
            "alias": scan_row("SCAN-00:11:22:00:00:07", "192.168.5.107", "00:11:22:00:00:07", 31, alias="Old printer"),
            "notes": scan_row("SCAN-00:11:22:00:00:08", "192.168.5.108", "00:11:22:00:00:08", 31, notes="Lab printer"),
            "event": scan_row("SCAN-00:11:22:00:00:09", "192.168.5.109", "00:11:22:00:00:09", 31),
            "listed": scan_row(f"SCAN-{CAM_MAC}", "192.168.5.110", CAM_MAC, 31),
            "pending": scan_row("SCAN-00:11:22:00:00:0B", "192.168.5.111", "00:11:22:00:00:0B", None),
        }
        db.add_all(rows.values())
        db.flush()
        for d in rows.values():
            db.add(
                Event(kind="new_device", title=f"Unknown device found on the network: {d.primary_ip}", device_id=d.id)
            )
        db.add(Event(kind="device_offline", title="offline", device_id=rows["event"].id))
        db.add(AuditLog(action="device.update", target_type="device", target_id=rows["audited"].id, username="admin"))
        db.commit()
        ids = {k: d.id for k, d in rows.items()}
    zbx = FakeZabbix()
    # PC01 still lists the camera (stale: it stays retired, and is not deleted while a PC lists it).
    zbx.set("101", utcnow(), [nb("192.168.5.110", CAM_MAC, "stale"), nb("192.168.5.12", "10:FF:E0:00:00:12")])
    stats = runner(tmp_path, factory, zbx).run()
    assert stats is not None and stats.deleted == 2 and stats.new == 0
    assert "Unknown devices retired automatically over 30 days ago and never touched, deleted: 2" in stats.errors
    with factory() as db:
        left = {d.id for d in scan_rows(db)}
        assert left == {ids[k] for k in rows if k not in ("old", "old_probe")}
        gone = {ids["old"], ids["old_probe"]}
        assert db.scalars(select(Event).where(Event.device_id.in_(gone))).all() == []
        assert len(db.scalars(select(Event).where(Event.device_id.in_(left))).all()) == len(left) + 1
        assert db.get(Device, ids["listed"]).state == "retired"  # type: ignore[union-attr]
    # Nothing more to delete in the next run.
    stats = runner(tmp_path, factory, zbx).run()
    assert stats is not None and stats.deleted == 0
    assert not any("deleted" in e for e in stats.errors)


# ---- QA 2026-10-04 -------------------------------------------------------------------------------------------------


def nat_agent(db: Session, n: int) -> Device:
    """A lab VM behind VirtualBox NAT: 10.0.2.15/24 with the gateway 10.0.2.2."""
    d = add_agent(db, n, "10.0.2.15", f"08:00:27:00:00:{n:02X}")
    d.ips = [{"interface": "Ethernet", "ip": "10.0.2.15", "prefix": 24, "mac": d.ips[0]["mac"], "gateway": "10.0.2.2"}]
    db.flush()
    return d


def test_virtualbox_nat_neighbours_and_networks_are_ignored(tmp_path: Path, factory: sessionmaker[Session]) -> None:
    """B7: two lab VMs behind VirtualBox NAT listed the NAT engine (10.0.2.2, 10.0.2.3) as unknown devices."""
    from app.agent_networks import is_vbox_nat, subnet_of

    with factory() as db:
        nat_agent(db, 1)
        nat_agent(db, 2)
        db.commit()
    now = utcnow()
    zbx = FakeZabbix()
    table = [nb("10.0.2.2", "52:54:00:12:35:02"), nb("10.0.2.3", "52:54:00:12:35:03")]
    zbx.set("101", now, table)
    zbx.set("102", now, table)
    stats = runner(tmp_path, factory, zbx).run()
    assert stats is not None and stats.agents == 2 and stats.found == 0 and stats.new == 0
    with factory() as db:
        assert scan_rows(db) == []

    # No "10.0.2.0/24" network either; the same range with another gateway is an office network as usual.
    nat = {"interface": "Ethernet", "ip": "10.0.2.15", "prefix": 24, "gateway": "10.0.2.2"}
    assert is_vbox_nat(nat) and subnet_of(nat) is None
    office_net = {**nat, "gateway": "10.0.2.1"}
    assert not is_vbox_nat(office_net) and str(subnet_of(office_net)) == "10.0.2.0/24"


def test_listed_at_shows_an_old_entry_the_scan_still_finds(
    tmp_path: Path, factory: sessionmaker[Session], office: dict[str, Device]
) -> None:
    """B9: "Last seen" 2-3 days old while "Last scan: 20m ago, 68 found": the PCs list the device only as an old
    (stale) entry. last_seen_at stays at the last confirmation; discovery_listed_at says the scan still found it."""
    from app.views import _listed_at

    now = utcnow()
    zbx = FakeZabbix()
    zbx.set("101", now - timedelta(minutes=10), [nb("192.168.5.40", HP_MAC)])
    zbx.set("102", now - timedelta(minutes=10), [nb("192.168.5.40", HP_MAC)])
    r = runner(tmp_path, factory, zbx)
    r.run()
    with factory() as db:
        d = scan_rows(db)[0]
        d.last_seen_at = now - timedelta(days=3)  # confirmed three days ago
        db.commit()
    zbx.set("101", now, [nb("192.168.5.40", HP_MAC, "stale")])
    zbx.set("102", now, [nb("192.168.5.40", HP_MAC, "stale")])
    r.run()
    with factory() as db:
        d = scan_rows(db)[0]
        listed = _listed_at(d)
        assert d.last_seen_at is not None and d.last_seen_at < now - timedelta(days=2)
        assert listed is not None and listed > now - timedelta(minutes=5)
