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

from app.config import Settings
from app.db import Base, make_engine, make_sessionmaker
from app.discovery import (
    AGENT_NOTE,
    KEY_NEIGHBORS,
    PRIVATE_MAC,
    DiscoveryRunner,
    HostFind,
    ProbeOptions,
    ProbeResult,
    mac_vendor,
    normalize_mac,
    parse_neighbors,
    parse_sources,
)
from app.models import Device, Event, Firewall
from app.timeutil import utcnow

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
    assert (stats.agents, stats.found, stats.new, stats.known) == (2, 3, 3, 0)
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
        assert info["kind"] == "unknown" and info["first_run_id"] == stats.id
        # last seen = the newest table in which it was reachable (PC01, 3 minutes ago), not the run time
        assert prn.last_seen_at == (now - timedelta(minutes=3)).replace(microsecond=0)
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
        ],
    )
    stats = runner(tmp_path, factory, zbx).run()
    assert stats is not None and (stats.found, stats.known, stats.new) == (3, 3, 0)
    with factory() as db:
        assert scan_rows(db) == []
        pc2 = db.scalar(select(Device).where(Device.device_key == "AGENT-2"))
        assert pc2 is not None and pc2.last_seen_at == now  # reachable in PC01's table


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
    assert stats is not None and (stats.agents, stats.new) == (1, 1)


def test_stale_only_device_is_listed_but_never_revived_by_stale_entries(
    tmp_path: Path, factory: sessionmaker[Session], office: dict[str, Device]
) -> None:
    now = utcnow()
    zbx = FakeZabbix()
    zbx.set("101", now - timedelta(minutes=5), [nb("192.168.5.40", HP_MAC, "stale")])
    r = runner(tmp_path, factory, zbx)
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
    zbx.set("101", now, [nb("192.168.9.41", HP_MAC), nb("192.168.9.42", "00:11:22:33:44:42")])
    r = DiscoveryRunner(
        settings_for(tmp_path, discovery_sources="agents,active", discovery_subnets="192.168.9.40/29"),
        factory,
        prober=prober,
        zabbix_client=zbx,
    )
    assert r.sources == ["agents", "probe", "zabbix"]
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
    zbx.set("101", now, [nb("192.168.5.40", "00:11:22:33:44:40")])
    r = runner(tmp_path, factory, zbx)
    r.run()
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
    zbx.set("101", utcnow(), [nb("192.168.5.40", HP_MAC)])
    first = runner(tmp_path, factory, zbx)
    stats = first.run()
    assert stats is not None
    later = runner(tmp_path, factory, zbx)  # a new process: nothing in memory
    last = later.status()["last_run"]
    assert last is not None and last.id == stats.id and last.new == 1 and last.sources == ["agents"]
    assert last.finished_at == stats.finished_at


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
    zbx.set("101", utcnow(), [nb(f"10.2.0.{i}", f"00:11:22:33:55:{i:02X}") for i in range(1, 31)])
    stats = runner(tmp_path, factory, zbx, discovery_max_hosts=10).run()
    assert stats is not None and stats.new == 10
    assert any("only the 10 seen last are used" in e for e in stats.errors)
