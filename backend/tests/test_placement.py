"""PC placement: room IP ranges (overlap refused), room kind, every signal (range, network, switch port, monitor
anchor, gateway, neighbours), the 2-checks rule, offline PCs keep their status, wrong role, snooze, the actions and
the router's rights."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

import pytest
from conftest import staff_client
from control_helpers import step_up
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import placement as pl
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.models import (
    Alert,
    AppUsageDay,
    AuditLog,
    Branch,
    Device,
    DevicePlacement,
    Network,
    PlacementHistory,
    Room,
    RoomIpRange,
)
from app.timeutil import utcnow

PROVIDER = object()  # any non-None provider: the tests replace the switch / neighbour readers


def _db(c: TestClient) -> Any:
    return c.app.state.sessionmaker()  # type: ignore[attr-defined]


@pytest.fixture
def site(admin: TestClient) -> dict[str, int]:
    """Branch PT with rooms A (office), B (office), T (trading), S (server)."""
    with _db(admin) as db:
        b = Branch(name="Placement test", code="PT")
        db.add(b)
        db.flush()
        rooms = {}
        for code, kind in (("A", "office"), ("B", "office"), ("T", "trading"), ("S", "server")):
            r = Room(branch_id=b.id, name=f"Room {code}", code=code, kind=kind)
            db.add(r)
            db.flush()
            rooms[code] = r.id
        db.commit()
        return {"branch": b.id, **rooms}


def _pc(db: Any, name: str, room_id: int, ip: str, mac: str, **kw: Any) -> Device:
    gw = kw.pop("gateway", "172.30.0.1")
    d = Device(
        device_key=f"KEY-{name}",
        serial=f"KEY-{name}",
        hostname=name,
        type=kw.pop("type", "pc"),
        state="approved",
        room_id=room_id,
        discovered_by="agent",
        primary_ip=ip,
        ips=[{"interface": "Ethernet", "ip": ip, "prefix": 16, "mac": mac, "gateway": gw}],
        hardware=kw.pop("hardware", None),
        last_seen_at=utcnow(),
        last_online_state="online",
        **kw,
    )
    db.add(d)
    db.flush()
    return d


def _range(db: Any, room_id: int, first: str, last: str) -> None:
    db.add(RoomIpRange(room_id=room_id, start_ip=first, end_ip=last, label=""))
    db.flush()


class Clock:
    """Check times. Starts 2 hours back by default, so checks never sort after the real-time actions of the API."""

    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or utcnow() - timedelta(hours=2)

    def tick(self) -> datetime:
        self.now += timedelta(minutes=5)
        return self.now


def check(db: Any, d: Device, clock: Clock, provider: Any = None, online: bool = True) -> DevicePlacement | None:
    """One background check of `d` at the next 5-minute tick, with new data from the PC (unless offline)."""
    now = clock.tick()
    if online:
        d.last_seen_at, d.last_online_state = now, "online"
    else:
        d.last_online_state = "offline"
    db.flush()
    ctx = pl.build_context(db, provider, now)
    row = pl.evaluate_device(db, provider, d, ctx=ctx)
    db.flush()
    return row


def _open_alert(db: Any, key: str) -> Alert | None:
    return db.scalars(select(Alert).where(Alert.key == key, Alert.status.in_(("open", "acked")))).first()


# ---- ranges and room kind -------------------------------------------------------------------------------------------


def test_parse_range() -> None:
    assert pl.parse_range("172.30.1.0/26") == ("172.30.1.0", "172.30.1.63")
    assert pl.parse_range("172.30.1.5") == ("172.30.1.5", "172.30.1.5")
    assert pl.parse_range(" 172.30.1.5 ", "172.30.1.9") == ("172.30.1.5", "172.30.1.9")
    for bad in (("172.30.1.9", "172.30.1.5"), ("nope", None), ("10.0.0.0/8", None), ("172.30.1.0/24", "172.30.1.9")):
        with pytest.raises(ValueError):
            pl.parse_range(*bad)


def test_ip_ranges_api_refuses_overlap(admin: TestClient, site: dict[str, int]) -> None:
    a, b = site["A"], site["B"]
    r = admin.post(f"/api/rooms/{a}/ip-ranges", json={"start_ip": "172.30.1.0/26", "label": "Desks"})
    assert r.status_code == 201, r.text
    assert r.json()["start_ip"] == "172.30.1.0" and r.json()["end_ip"] == "172.30.1.63" and r.json()["size"] == 64
    r = admin.post(f"/api/rooms/{b}/ip-ranges", json={"start_ip": "172.30.1.60", "end_ip": "172.30.1.80"})
    assert r.status_code == 409 and r.json()["code"] == "range_overlap" and "Room A" in r.json()["detail"]
    r = admin.post(f"/api/rooms/{b}/ip-ranges", json={"start_ip": "172.30.1.64", "end_ip": "172.30.1.80"})
    assert r.status_code == 201
    assert admin.post(f"/api/rooms/{b}/ip-ranges", json={"start_ip": "172.30.1.90", "end_ip": "x"}).status_code == 422
    items = admin.get(f"/api/rooms/{b}/ip-ranges").json()["items"]
    assert [i["start_ip"] for i in items] == ["172.30.1.64"]
    tree_rooms = {r["id"]: r for br in admin.get("/api/tree").json() for r in br["rooms"]}
    assert tree_rooms[a]["ip_ranges"] == 1 and tree_rooms[site["T"]]["kind"] == "trading"
    assert admin.delete(f"/api/rooms/{b}/ip-ranges/{items[0]['id']}").status_code == 204
    assert admin.get(f"/api/rooms/{b}/ip-ranges").json()["items"] == []
    with _db(admin) as db:
        actions = set(db.scalars(select(AuditLog.action).where(AuditLog.target_id == b)).all())
    assert {"room.ip_range_add", "room.ip_range_delete"} <= actions


def test_room_kind_on_create_and_edit(admin: TestClient, site: dict[str, int]) -> None:
    r = admin.post("/api/rooms", json={"branch_id": site["branch"], "name": "Dealing", "code": "D", "kind": "trading"})
    assert r.status_code == 201 and r.json()["kind"] == "trading"
    r = admin.patch(f"/api/rooms/{r.json()['id']}", json={"kind": "server"})
    assert r.status_code == 200 and r.json()["kind"] == "server"
    assert admin.patch(f"/api/rooms/{site['A']}", json={"kind": "kitchen"}).status_code == 422


def test_room_delete_takes_its_ranges(admin: TestClient, site: dict[str, int]) -> None:
    assert admin.post(f"/api/rooms/{site['B']}/ip-ranges", json={"start_ip": "172.30.9.1"}).status_code == 201
    assert admin.delete(f"/api/rooms/{site['B']}").status_code == 204
    with _db(admin) as db:
        assert db.scalars(select(RoomIpRange).where(RoomIpRange.room_id == site["B"])).first() is None


# ---- signals, the 2-checks rule, offline -------------------------------------------------------------------------


def test_range_signal_two_checks_offline_and_back(admin: TestClient, site: dict[str, int]) -> None:
    clock = Clock()
    with _db(admin) as db:
        _range(db, site["A"], "172.30.1.0", "172.30.1.63")
        _range(db, site["B"], "172.30.2.0", "172.30.2.63")
        d = _pc(db, "PT-A-PC01", site["A"], "172.30.1.10", "AA:00:00:00:01:01")
        row = check(db, d, clock)
        assert row is not None and row.status == "ok" and row.baseline is not None
        assert any(e["signal"] == "range" and not e["against"] for e in row.evidence)

        # The PC shows up with an address in Room B's range: first a possible move, on the 2nd check "moved".
        d.ips = [{"interface": "Ethernet", "ip": "172.30.2.20", "prefix": 16, "mac": "AA:00:00:00:01:01"}]
        d.primary_ip = "172.30.2.20"
        row = check(db, d, clock)
        assert row.status == "possible_move" and row.mismatch_streak == 1 and row.observed_room_id == site["B"]
        assert "IP 172.30.2.20 is in Room B's IP range" in [e["text"] for e in row.evidence]
        alert = _open_alert(db, f"placement:{d.id}")
        assert alert is not None and alert.rule == "placement.possible_move"
        row = check(db, d, clock)
        assert row.status == "moved" and row.confidence >= pl.MOVED_CONFIDENCE
        alert = _open_alert(db, f"placement:{d.id}")
        assert alert is not None and alert.rule == "placement.moved" and alert.severity == "warning"
        assert "belongs to Room A but is now in Room B" in alert.title
        ctx = pl.build_context(db, None, clock.now)
        assert pl.headline(ctx, d, row).startswith("Belongs to Room A but is now in Room B")
        kinds = [h.kind for h in db.scalars(select(PlacementHistory).where(PlacementHistory.device_id == d.id))]
        assert kinds == ["detected"]

        # Offline: the status stays, nothing is re-checked.
        last = row.last_checked_at
        d.ips = [{"interface": "Ethernet", "ip": "172.30.1.10", "prefix": 16, "mac": "AA:00:00:00:01:01"}]
        d.primary_ip = "172.30.1.10"
        row = check(db, d, clock, online=False)
        assert row.status == "moved" and row.last_checked_at == last

        # Back online in its own room: in place, the alert closes, history says so.
        row = check(db, d, clock)
        assert row.status == "ok" and row.mismatch_streak == 0 and row.first_mismatch_at is None
        assert _open_alert(db, f"placement:{d.id}") is None
        kinds = [h.kind for h in db.scalars(select(PlacementHistory).where(PlacementHistory.device_id == d.id))]
        assert kinds == ["detected", "resolved"]
        db.commit()


def test_network_signals(admin: TestClient, site: dict[str, int]) -> None:
    clock = Clock()
    with _db(admin) as db:
        other = Branch(name="Other branch", code="OB")
        db.add(other)
        db.flush()
        db.add(Network(cidr="172.31.1.0/24", name="Room B LAN", room_id=site["B"], purpose="office"))
        db.add(Network(cidr="172.31.2.0/24", name="OB LAN", branch_id=other.id, purpose="branch"))
        d = _pc(db, "PT-A-PC02", site["A"], "172.31.1.5", "AA:00:00:00:02:01")
        row = check(db, d, clock)
        e = next(e for e in row.evidence if e["signal"] == "network_room")
        assert e["room_id"] == site["B"] and e["text"] == "IP 172.31.1.5 is on Room B LAN, the network of Room B"
        assert row.status == "possible_move" and row.observed_room_id == site["B"]
        d.ips = [{"interface": "Ethernet", "ip": "172.31.2.5", "prefix": 24, "mac": "AA:00:00:00:02:01"}]
        d.primary_ip = "172.31.2.5"
        row = check(db, d, clock)
        e = next(e for e in row.evidence if e["signal"] == "network_branch")
        assert e["room_id"] is None and "a network of Other branch" in e["text"]
        assert row.status == "possible_move" and row.observed_room_id is None  # moved, but no room is named
        db.rollback()


def test_switch_port_signal(admin: TestClient, site: dict[str, int], monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock()
    ports: dict[int, dict[str, Any]] = {}
    monkeypatch.setattr(pl, "fetch_ports", lambda provider, devices: ports)
    monkeypatch.setattr(pl, "fetch_neighbours", lambda provider, devices, now: {})
    with _db(admin) as db:
        a = _pc(db, "PT-A-PC03", site["A"], "172.30.3.10", "AA:00:00:00:03:01")
        b = _pc(db, "PT-B-PC03", site["B"], "172.30.3.11", "AA:00:00:00:03:02")
        ports[a.id] = {"switch_id": 9001, "switch": "SW-A", "port": "Gi1/0/1"}
        ports[b.id] = {"switch_id": 9001, "switch": "SW-A", "port": "Gi1/0/24"}
        assert check(db, a, clock, PROVIDER).status == "ok"
        assert check(db, b, clock, PROVIDER).status == "ok"
        row = check(db, a, clock, PROVIDER)
        assert any(
            e["signal"] == "switch_same" and e["text"] == "Still on switch SW-A port Gi1/0/1" for e in row.evidence
        )
        # A's PC now sits on B's desk port: that port belongs to Room B (70) -> strong evidence.
        ports[a.id] = {"switch_id": 9001, "switch": "SW-A", "port": "Gi1/0/24"}
        row = check(db, a, clock, PROVIDER)
        e = next(e for e in row.evidence if e["signal"] == "switch_room")
        assert e["room_id"] == site["B"] and "which was PT-B-PC03's port in Room B" in e["text"]
        assert row.status == "possible_move"
        assert check(db, a, clock, PROVIDER).status == "moved"
        # A port nobody had before: moved, no room named.
        ports[b.id] = {"switch_id": 9001, "switch": "SW-A", "port": "Gi1/0/40"}
        row = check(db, b, clock, PROVIDER)
        e = next(e for e in row.evidence if e["signal"] == "switch_changed")
        assert e["text"] == "Now on switch SW-A port Gi1/0/40 (was switch SW-A port Gi1/0/24)"
        assert row.status == "possible_move" and row.observed_room_id is None
        db.rollback()


def _monitors(*serials: str) -> dict[str, Any]:
    return {"monitors": [{"manufacturer": "DEL", "model": "P2219H", "serial": s, "year": 2021} for s in serials]}


def test_monitor_anchor_signal(admin: TestClient, site: dict[str, int]) -> None:
    clock = Clock()
    with _db(admin) as db:
        b = _pc(db, "DESK-05", site["B"], "172.30.4.11", "AA:00:00:00:04:02", hardware=_monitors("ABC123"))
        a = _pc(db, "PT-A-PC04", site["A"], "172.30.4.10", "AA:00:00:00:04:01", hardware=_monitors("OWN777"))
        assert check(db, b, clock).baseline["monitors"] == ["ABC123"]
        assert check(db, a, clock).status == "ok"
        assert any(e["signal"] == "monitor_same" for e in check(db, a, clock).evidence)
        # A's PC now drives the monitor of DESK-05 (Room B), and its own monitor is gone.
        a.hardware = _monitors("ABC123")
        row = check(db, a, clock)
        texts = [e["text"] for e in row.evidence]
        assert "Monitor serial ABC123 was on DESK-05 in Room B" in texts
        assert any(t.startswith("None of its monitors is connected any more") for t in texts)
        assert row.confidence == 75 and row.status == "possible_move" and row.observed_room_id == site["B"]
        assert check(db, a, clock).status == "moved"
        # Junk serials never count.
        # (no usable serial at all = no data, not "monitors gone")
        assert pl.monitor_serials(_monitors("0", "Default string", "", "0000000000")) is None
        assert pl.monitor_serials({"monitors": []}) is None
        assert pl.monitor_serials({"cpu": "x"}) is None
        db.rollback()


def test_own_monitors_travelling_with_the_pc_do_not_hide_a_move(admin: TestClient, site: dict[str, int]) -> None:
    """The core case: IP now in Room B's range, its own monitors moved along, no managed switch -> moved after 2
    checks; back in Room A -> resolved."""
    clock = Clock()
    with _db(admin) as db:
        _range(db, site["A"], "172.30.5.0", "172.30.5.63")
        _range(db, site["B"], "172.30.6.0", "172.30.6.63")
        d = _pc(db, "PT-A-PC05", site["A"], "172.30.5.10", "AA:00:00:00:05:01", hardware=_monitors("OWN555", "OWN556"))
        row = check(db, d, clock)
        assert row.status == "ok" and row.baseline["monitors"] == ["OWN555", "OWN556"]
        d.ips = [{"interface": "Ethernet", "ip": "172.30.6.20", "prefix": 16, "mac": "AA:00:00:00:05:01"}]
        d.primary_ip = "172.30.6.20"
        row = check(db, d, clock)  # monitors are still its own
        assert row.status == "possible_move" and row.confidence == 60 and row.observed_room_id == site["B"]
        row = check(db, d, clock)
        assert row.status == "moved" and row.observed_room_id == site["B"]
        ctx = pl.build_context(db, None, clock.now)
        assert pl.headline(ctx, d, row) == "Belongs to Room A but is now in Room B. Move it back or change its room."
        alert = _open_alert(db, f"placement:{d.id}")
        assert alert is not None and alert.rule == "placement.moved"
        # An empty monitor list (monitor off) is no data: nothing is added against the PC.
        d.hardware = {"monitors": []}
        row = check(db, d, clock)
        assert not any(e["signal"] == "monitors_gone" for e in row.evidence)
        # Back in Room A with its monitors: resolved.
        d.hardware = _monitors("OWN555", "OWN556")
        d.ips = [{"interface": "Ethernet", "ip": "172.30.5.10", "prefix": 16, "mac": "AA:00:00:00:05:01"}]
        d.primary_ip = "172.30.5.10"
        row = check(db, d, clock)
        assert row.status == "ok" and row.mismatch_streak == 0
        assert _open_alert(db, f"placement:{d.id}") is None
        kinds = [h.kind for h in db.scalars(select(PlacementHistory).where(PlacementHistory.device_id == d.id))]
        assert kinds == ["detected", "resolved"]
        db.rollback()


def test_network_of_a_room_moves_a_pc_with_its_monitors(admin: TestClient, site: dict[str, int]) -> None:
    clock = Clock()
    with _db(admin) as db:
        db.add(Network(name="Room B LAN", cidr="172.30.8.0/24", room_id=site["B"], purpose="office"))
        db.flush()
        d = _pc(db, "PT-A-PC08", site["A"], "172.30.7.10", "AA:00:00:00:08:01", hardware=_monitors("OWN808"))
        assert check(db, d, clock).status == "ok"
        d.ips = [{"interface": "Ethernet", "ip": "172.30.8.20", "prefix": 24, "mac": "AA:00:00:00:08:01"}]
        d.primary_ip = "172.30.8.20"
        assert check(db, d, clock).status == "possible_move"
        row = check(db, d, clock)
        assert row.status == "moved" and row.observed_room_id == site["B"]
        db.rollback()


def test_get_routes_do_not_run_checks(admin: TestClient, site: dict[str, int]) -> None:
    with _db(admin) as db:
        d = _pc(db, "PT-A-PC11", site["A"], "172.30.11.10", "AA:00:00:00:11:01")
        did = d.id
        db.commit()
    s = admin.get("/api/placement/summary").json()
    assert s["last_checked_at"] is None
    chip = admin.get(f"/api/devices/{did}/placement/chip")
    assert chip.status_code == 200 and chip.json()["status"] == "unknown" and chip.json()["last_checked_at"] is None
    assert "evidence" not in chip.json()
    assert admin.get(f"/api/devices/{did}/placement").status_code == 200
    with _db(admin) as db:
        assert db.get(DevicePlacement, did) is None
    s = admin.post("/api/placement/evaluate").json()
    assert s["last_checked_at"] is not None
    assert admin.get(f"/api/devices/{did}/placement/chip").json()["status"] == "ok"


def test_overlap_message_is_plain_ascii(admin: TestClient, site: dict[str, int]) -> None:
    admin.post(f"/api/rooms/{site['A']}/ip-ranges", json={"start_ip": "172.30.12.0/26"})
    r = admin.post(f"/api/rooms/{site['B']}/ip-ranges", json={"start_ip": "172.30.12.10"})
    assert r.status_code == 409 and "172.30.12.0 to 172.30.12.63" in r.json()["detail"]
    assert r.json()["detail"].isascii()


def test_gateway_and_neighbour_signals(
    admin: TestClient, site: dict[str, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    neigh: dict[int, list[tuple[str, str, str]]] = {}
    monkeypatch.setattr(pl, "fetch_ports", lambda provider, devices: {})
    monkeypatch.setattr(pl, "fetch_neighbours", lambda provider, devices, now: neigh)
    with _db(admin) as db:
        peers = [_pc(db, f"PT-B-N{i}", site["B"], f"172.30.5.{20 + i}", f"AA:00:00:00:05:2{i}") for i in range(3)]
        a = _pc(db, "PT-A-PC05", site["A"], "172.30.5.10", "AA:00:00:00:05:01")
        neigh[a.id] = [("172.30.0.1", "BB:00:00:00:00:01", "reachable")]
        assert check(db, a, clock, PROVIDER).baseline["gateways"] == [{"ip": "172.30.0.1", "mac": "BB:00:00:00:00:01"}]
        # The gateway answers from another box now: segment changed (30, no room).
        neigh[a.id] = [("172.30.0.1", "BB:00:00:00:00:99", "reachable")]
        row = check(db, a, clock, PROVIDER)
        e = next(e for e in row.evidence if e["signal"] == "gateway_changed")
        assert "answers from another device now" in e["text"] and e["room_id"] is None
        assert row.status == "possible_move" and row.confidence == 30
        # Three known neighbours, all in Room B: a weak vote (15) on top.
        neigh[a.id] += [(p.primary_ip, p.ips[0]["mac"], "reachable") for p in peers]
        row = check(db, a, clock, PROVIDER)
        e = next(e for e in row.evidence if e["signal"] == "neighbours")
        assert e["room_id"] == site["B"] and e["text"] == "3 of 3 known neighbours are in Room B"
        assert row.confidence == 45 and row.status == "possible_move"
        # The vote alone is noise: with the old gateway back, the PC is in place.
        neigh[a.id][0] = ("172.30.0.1", "BB:00:00:00:00:01", "reachable")
        assert check(db, a, clock, PROVIDER).status == "ok"
        db.rollback()


# ---- wrong role ----------------------------------------------------------------------------------------------------


def test_trading_app_names() -> None:
    assert pl.matches_trading_app("ODIN", "odin.exe", None)
    assert pl.matches_trading_app("ODIN", "odindiet", None)
    assert pl.matches_trading_app("NEST", "nesttrader", "NEST Trader")
    assert pl.matches_trading_app("NOW", "now", None)
    assert not pl.matches_trading_app("NOW", "nowhere", "Nowhere app")
    assert pl.matches_trading_app("TradeX", "tx", "TradeX Terminal")
    assert not pl.matches_trading_app("ODIN", "excel", "Microsoft Excel")


def test_role_misuse(admin: TestClient, site: dict[str, int], monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock()
    neigh: dict[int, list[tuple[str, str, str]]] = {}
    monkeypatch.setattr(pl, "fetch_ports", lambda provider, devices: {})
    monkeypatch.setattr(pl, "fetch_neighbours", lambda provider, devices, now: neigh)
    with _db(admin) as db:
        db.add(Network(cidr="172.29.72.0/24", name="Trading LAN", purpose="trading"))
        office = _pc(db, "PT-A-PC06", site["A"], "172.29.72.50", "AA:00:00:00:06:01")
        row = check(db, office, clock, PROVIDER)
        assert row.status == "role_misuse"
        assert [e["text"] for e in row.observed["role"]] == ["IP 172.29.72.50 is on the trading network Trading LAN"]
        alert = _open_alert(db, f"role:{office.id}")
        assert alert is not None and alert.severity == "critical" and alert.rule == "placement.role_misuse"
        assert "Used as a trading PC" in alert.title
        assert [
            h.kind for h in db.scalars(select(PlacementHistory).where(PlacementHistory.device_id == office.id))
        ] == ["role_misuse"]
        # Marked as a trading PC: fine (only noted, because its room is not a trading room).
        office.trading_pc = True
        row = check(db, office, clock, PROVIDER)
        assert row.status == "ok" and _open_alert(db, f"role:{office.id}") is None
        assert row.observed["role"][0]["signal"] == "role.trading_pc_outside"
        # A PC in a trading room is where trading belongs.
        trader = _pc(db, "PT-T-PC01", site["T"], "172.29.72.51", "AA:00:00:00:06:02")
        assert check(db, trader, clock, PROVIDER).status == "ok"
        # Server room: an exchange-line gateway in its ARP table and ODIN used today -> server-room text.
        from app.models import Line

        db.add(Line(name="PT NSE Airtel", kind="exchange", isp="Airtel", gateway_ip="192.168.222.1"))
        srv = _pc(db, "PT-S-PC01", site["S"], "172.30.6.10", "AA:00:00:00:06:03")
        neigh[srv.id] = [("192.168.222.1", "CC:00:00:00:00:01", "reachable")]
        db.add(AppUsageDay(device_id=srv.id, day=date.today(), username="u", app="ODIN", app_title="ODIN", seconds=60))
        row = check(db, srv, clock, PROVIDER)
        texts = [e["text"] for e in row.observed["role"]]
        assert "It reaches the exchange line gateway 192.168.222.1 (PT NSE Airtel)" in texts
        assert "Trading app ODIN was used on it today or yesterday" in texts
        assert row.status == "role_misuse" and row.observed["role_text"] == "Server-room PC used as a trading PC"
        db.rollback()


def test_office_rooms_wait_for_a_trading_room(admin: TestClient, site: dict[str, int]) -> None:
    """Until some room is a trading room Orbit doesn't know where trading belongs: office PCs aren't flagged."""
    clock = Clock()
    with _db(admin) as db:
        db.get(Room, site["T"]).kind = "office"
        for r in db.scalars(select(Room).where(Room.kind == "trading")):
            r.kind = "office"
        db.add(Network(cidr="172.29.73.0/24", name="Trading LAN 2", purpose="trading"))
        d = _pc(db, "PT-A-PC07", site["A"], "172.29.73.50", "AA:00:00:00:07:01")
        row = check(db, d, clock)
        assert row.status == "ok" and row.observed["role"]  # the signal is shown, not flagged
        db.rollback()


# ---- actions and the router ---------------------------------------------------------------------------------------


def _moved_pc(admin: TestClient, site: dict[str, int], name: str, n: int) -> int:
    clock = Clock()
    with _db(admin) as db:
        _range(db, site["A"], f"172.28.{n}.0", f"172.28.{n}.63")
        _range(db, site["B"], f"172.28.{n}.64", f"172.28.{n}.127")
        d = _pc(db, name, site["A"], f"172.28.{n}.70", f"AA:00:00:00:{n:02d}:01")
        check(db, d, clock)
        check(db, d, clock)
        assert db.get(DevicePlacement, d.id).status == "moved"
        db.commit()
        return d.id


def test_actions_snooze_move_back_change_room(admin: TestClient, site: dict[str, int]) -> None:
    did = _moved_pc(admin, site, "PT-A-PC08", 8)
    r = admin.get(f"/api/devices/{did}/placement")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "moved" and body["seen_room"] == "Placement test → Room B" and body["can_manage"]
    assert body["headline"].startswith("Belongs to Room A but is now in Room B")
    assert any(e["signal"] == "range" and e["against"] for e in body["evidence"])

    rows = admin.get("/api/placement/devices").json()["items"]
    assert any(x["device_id"] == did and x["status"] == "moved" for x in rows)

    # Move it back: noted, status stays until a check sees it home.
    r = admin.post(f"/api/devices/{did}/placement/move-back", json={"note": "Ravi will move it"})
    assert r.status_code == 200 and r.json()["move_back_requested_by"] == "admin"

    # Allow for a while: needs a reason; alerts close; the PC moves to the "Snoozed" chip.
    assert admin.post(f"/api/devices/{did}/placement/snooze", json={"hours": 4}).status_code == 422
    r = admin.post(f"/api/devices/{did}/placement/snooze", json={"hours": 4, "reason": "Audit week"})
    assert r.status_code == 200 and r.json()["snoozed"] and r.json()["snooze_reason"] == "Audit week"
    with _db(admin) as db:
        assert _open_alert(db, f"placement:{did}") is None
        # A check while snoozed (new data from the PC) raises nothing again.
        d = db.get(Device, did)
        assert check(db, d, Clock(utcnow() - timedelta(hours=1))).last_checked_at > utcnow() - timedelta(hours=1)
        assert _open_alert(db, f"placement:{did}") is None
        db.commit()
    snoozed = admin.get("/api/placement/devices", params={"status": "snoozed"}).json()["items"]
    assert [x["device_id"] for x in snoozed if x["device_id"] == did] == [did]
    assert did not in [x["device_id"] for x in admin.get("/api/placement/devices").json()["items"]]
    assert admin.get("/api/placement/summary").json()["counts"]["snoozed"] >= 1

    # Change its room: the PC now belongs to Room B, in place.
    r = admin.post(f"/api/devices/{did}/placement/change-room", json={"room_id": site["B"]})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ok" and r.json()["assigned_room_id"] == site["B"]
    with _db(admin) as db:
        assert db.get(Device, did).room_id == site["B"]
        kinds = [h.kind for h in db.scalars(select(PlacementHistory).where(PlacementHistory.device_id == did))]
        assert {"detected", "move_back_requested", "snoozed", "room_changed"} <= set(kinds)
        actions = set(db.scalars(select(AuditLog.action).where(AuditLog.target_id == did)).all())
        assert {"placement.move_back", "placement.snooze", "placement.change_room"} <= actions
    assert r.json()["history"][0]["kind"] == "room_changed"
    # Nothing to move back any more.
    assert admin.post(f"/api/devices/{did}/placement/move-back", json={}).status_code == 409


def test_accept_new_position(admin: TestClient, site: dict[str, int]) -> None:
    clock = Clock()
    with _db(admin) as db:
        d = _pc(db, "PT-A-PC09", site["A"], "172.30.9.10", "AA:00:00:00:09:01", hardware=_monitors("OLD999"))
        check(db, d, clock)
        d.hardware = _monitors("NEW111")
        row = check(db, d, clock)
        assert row.status == "possible_move"
        did = d.id
        db.commit()
    r = admin.post(f"/api/devices/{did}/placement/rebaseline", json={})
    assert r.status_code == 200 and r.json()["status"] == "ok"
    with _db(admin) as db:
        row = db.get(DevicePlacement, did)
        assert row.baseline["monitors"] == ["NEW111"]
        row = check(db, db.get(Device, did), Clock(utcnow()))
        assert row.status == "ok" and any(e["signal"] == "monitor_same" for e in row.evidence)
        db.rollback()


def test_evaluate_and_summary(admin: TestClient, site: dict[str, int]) -> None:
    did = _moved_pc(admin, site, "PT-A-PC10", 10)
    r = admin.post(f"/api/devices/{did}/placement/evaluate")
    assert r.status_code == 200 and r.json()["status"] == "moved"
    s = admin.get("/api/placement/summary").json()
    assert s["counts"]["moved"] >= 1 and s["trading_rooms"] >= 1 and s["server_rooms"] >= 1
    assert s["rooms_with_ranges"] >= 2 and s["total"] >= 1
    assert admin.get("/api/placement/devices", params={"status": "nope"}).status_code == 422


def test_router_rights(admin: TestClient, site: dict[str, int]) -> None:
    did = _moved_pc(admin, site, "PT-A-PC11", 11)
    nobody = staff_client(admin, "noplace", ["devices.view"], {"all": True})
    assert nobody.get("/api/placement/summary").status_code == 403
    assert nobody.get(f"/api/devices/{did}/placement").status_code == 403
    assert nobody.get(f"/api/rooms/{site['A']}/ip-ranges").status_code == 403
    viewer = staff_client(admin, "placeview", ["placement.view"], {"all": True})
    assert viewer.get(f"/api/devices/{did}/placement").json()["can_manage"] is False
    for path, body in (
        ("move-back", {}),
        ("snooze", {"hours": 1, "reason": "x"}),
        ("change-room", {"room_id": site["B"]}),
        ("rebaseline", {}),
    ):
        assert viewer.post(f"/api/devices/{did}/placement/{path}", json=body).status_code == 403
    assert viewer.post(f"/api/rooms/{site['A']}/ip-ranges", json={"start_ip": "172.27.0.1"}).status_code == 403
    # Out of scope: a branch the user doesn't have.
    other = staff_client(
        admin, "placeother", ["placement.view", "placement.manage"], {"all": False, "branch_ids": [], "room_ids": []}
    )
    assert other.get(f"/api/devices/{did}/placement").status_code == 404
    assert other.post(f"/api/devices/{did}/placement/move-back", json={}).status_code == 404
    assert other.get(f"/api/rooms/{site['A']}/ip-ranges").status_code == 404
    # Room-scoped manager: may act on the PC but not set the branch-wide IP ranges.
    room_mgr = staff_client(
        admin,
        "placeroom",
        ["placement.view", "placement.manage"],
        {"all": False, "branch_ids": [], "room_ids": [site["A"]]},
    )
    assert room_mgr.post(f"/api/devices/{did}/placement/move-back", json={}).status_code == 200
    assert room_mgr.post(f"/api/rooms/{site['A']}/ip-ranges", json={"start_ip": "172.27.0.1"}).status_code == 403
    # Change its room to a room outside the scope: refused.
    assert room_mgr.post(f"/api/devices/{did}/placement/change-room", json={"room_id": site["B"]}).status_code == 404


def test_retired_pc_alert_closes(admin: TestClient, site: dict[str, int]) -> None:
    did = _moved_pc(admin, site, "PT-A-PC12", 12)
    with _db(admin) as db:
        assert _open_alert(db, f"placement:{did}") is not None
        db.get(Device, did).state = "retired"
        db.flush()
        pl.evaluate_all(db, None)
        assert _open_alert(db, f"placement:{did}") is None
        db.rollback()


# ---- request 101: the IP-range switch, request 102: keep in this room -----------------------------------------------


def _flagged_pc(db: Any, site: dict[str, int], clock: Clock, name: str = "PT-K-PC01") -> Device:
    """A PC of Room A whose address is in Room B's range, checked twice: flagged as moved."""
    d = _pc(db, name, site["A"], "172.30.1.10", "AA:00:00:00:09:01")
    check(db, d, clock)
    d.ips = [{"interface": "Ethernet", "ip": "172.30.2.20", "prefix": 16, "mac": "AA:00:00:00:09:01"}]
    d.primary_ip = "172.30.2.20"
    check(db, d, clock)
    row = check(db, d, clock)
    assert row is not None and row.status == "moved"
    return d


def _ranges(db: Any, site: dict[str, int]) -> None:
    _range(db, site["A"], "172.30.1.0", "172.30.1.63")
    _range(db, site["B"], "172.30.2.0", "172.30.2.63")


def test_ip_range_switch_off_resolves_and_raises_nothing(admin: TestClient, site: dict[str, int]) -> None:
    clock = Clock()
    with _db(admin) as db:
        _ranges(db, site)
        d = _flagged_pc(db, site, clock)
        db.commit()
        did = d.id
        assert _open_alert(db, f"placement:{did}") is not None
    assert admin.get("/api/placement/settings").json() == {"use_ip_ranges": True}
    step_up(admin, DEV_ADMIN_PASSWORD)
    r = admin.patch("/api/placement/settings", json={"use_ip_ranges": False})
    assert r.status_code == 200 and r.json() == {"use_ip_ranges": False}
    clock = Clock(utcnow() + timedelta(hours=1))  # the API stamps real time: checks after it need a later clock
    with _db(admin) as db:
        assert _open_alert(db, f"placement:{did}") is None
        row = db.get(DevicePlacement, did)
        assert row is not None and row.status == "ok"
        d = db.get(Device, did)
        for _ in range(3):  # later checks stay quiet
            row = check(db, d, clock)
        assert row is not None and row.status == "ok" and not any(e["signal"] == "range" for e in row.evidence)
        assert _open_alert(db, f"placement:{did}") is None
        entry = db.scalars(select(AuditLog).where(AuditLog.action == "placement.settings")).first()
        assert entry is not None and entry.detail["use_ip_ranges"] == {"from": True, "to": False}
    assert admin.patch("/api/placement/settings", json={"use_ip_ranges": True}).json() == {"use_ip_ranges": True}
    with _db(admin) as db:
        d = db.get(Device, did)
        check(db, d, clock)
        row = check(db, d, clock)
        assert row is not None and row.status == "moved"


def test_ip_range_switch_needs_super_admin(admin: TestClient, site: dict[str, int]) -> None:
    staff = staff_client(admin, "ph1", ["placement.view", "placement.manage"], {"all": True})
    assert staff.get("/api/placement/settings").status_code == 200
    assert staff.patch("/api/placement/settings", json={"use_ip_ranges": False}).status_code == 403


def test_keep_in_room_never_wrong_room(admin: TestClient, site: dict[str, int]) -> None:
    clock = Clock()
    with _db(admin) as db:
        _ranges(db, site)
        d = _flagged_pc(db, site, clock)
        db.commit()
        did = d.id
    r = admin.post(f"/api/devices/{did}/placement/keep-in-room", json={"on": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["keep_in_room"] is True and body["status"] == "ok" and body["keep_in_room_by"]
    chip = admin.get(f"/api/devices/{did}/placement/chip").json()
    assert chip["keep_in_room"] is True
    clock = Clock(utcnow() + timedelta(hours=1))
    with _db(admin) as db:
        assert _open_alert(db, f"placement:{did}") is None
        d = db.get(Device, did)
        for _ in range(3):
            row = check(db, d, clock)
        assert row is not None and row.status == "ok" and row.observed_room_id == site["A"]
        assert db.get(Device, did).room_id == site["A"]
        assert _open_alert(db, f"placement:{did}") is None
        entry = db.scalars(select(AuditLog).where(AuditLog.action == "placement.keep_in_room")).first()
        assert entry is not None and entry.detail["on"] is True
    rows = admin.get("/api/placement/devices?status=all").json()["items"]
    assert [i["keep_in_room"] for i in rows if i["device_id"] == did] == [True]
    r = admin.post(f"/api/devices/{did}/placement/keep-in-room", json={"on": False})
    clock = Clock(utcnow() + timedelta(hours=2))
    assert r.json()["keep_in_room"] is False and r.json()["keep_in_room_by"] is None
    with _db(admin) as db:
        d = db.get(Device, did)
        check(db, d, clock)
        row = check(db, d, clock)
        assert row is not None and row.status == "moved"


def test_keep_in_room_needs_manage_right(admin: TestClient, site: dict[str, int]) -> None:
    with _db(admin) as db:
        d = _pc(db, "PT-K-PC02", site["A"], "172.30.1.11", "AA:00:00:00:09:02")
        db.commit()
        did = d.id
    staff = staff_client(admin, "ph2", ["placement.view"], {"all": True})
    assert staff.post(f"/api/devices/{did}/placement/keep-in-room", json={"on": True}).status_code == 403
