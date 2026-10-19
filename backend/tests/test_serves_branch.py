"""RDP server serves a branch: PATCH fields, read-only scope for the served branch, placement rules, re-apply."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import branch_id, login, make_settings, room_id, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import make_sessionmaker
from app.main import create_app
from app.models import AuditLog, Device, Event, RdpSession
from app.providers.base import LiveSession
from app.providers.demo import DemoProvider
from app.rdp_clients import PENDING_NOTE, decide_placement
from app.timeutil import utcnow


class PinnedSessions(DemoProvider):
    """Demo provider plus extra live sessions pinned to named servers."""

    def __init__(self) -> None:
        super().__init__()
        self.extra: dict[str, list[tuple[str, str | None]]] = {}
        self.ids: dict[tuple[str, str], int] = {}
        self.logon = utcnow().replace(microsecond=0) - timedelta(minutes=30)

    def sessions(self, servers: list[Device]) -> dict[int, list[LiveSession]]:
        out = super().sessions(servers)
        by_name = {s.hostname: s for s in servers}
        for host, clients in self.extra.items():
            srv = by_name.get(host)
            if srv is None:
                continue
            for name, ip in clients:
                out.setdefault(srv.id, []).append(
                    LiveSession(
                        session_id=self.ids.setdefault((host, name), 900 + len(self.ids)),
                        username=f"u.{name.lower()}",
                        state="active",
                        logon_at=self.logon,
                        client_name=name,
                        client_ip=ip,
                        idle_seconds=10,
                    )
                )
        return out


Env = tuple[TestClient, PinnedSessions, Any]


@pytest.fixture
def env(tmp_path: Path) -> Iterator[Env]:
    app = create_app(make_settings(tmp_path))
    with TestClient(app, base_url="http://testserver") as c:
        provider = PinnedSessions()
        app.state.provider = provider
        assert login(c).status_code == 200
        yield c, provider, make_sessionmaker(app.state.engine)


def _dev(c: TestClient, hostname: str) -> dict[str, Any]:
    items = c.get("/api/devices", params={"q": hostname, "state": "approved"}).json()["items"]
    return next(d for d in items if d["hostname"] == hostname)


def _by_name(db: Session, name: str) -> Device | None:
    return db.scalar(select(Device).where(Device.hostname == name, Device.state != "retired"))


def _history(db: Session, server: str, client: str, n: int, days_ago: float) -> None:
    sid = db.scalar(select(Device.id).where(Device.hostname == server))
    assert sid is not None
    for i in range(n):
        logon = utcnow() - timedelta(days=days_ago, hours=i)
        db.add(
            RdpSession(
                server_id=sid,
                session_id=700 + i,
                username="old",
                state="disconnected",
                client_name=client,
                client_ip="10.20.0.9",
                logon_at=logon,
                ended_at=logon + timedelta(minutes=30),
            )
        )
    db.commit()


# ---- Data + PATCH ---------------------------------------------------------------------------------


def test_demo_serving_and_detail_fields(admin: TestClient) -> None:
    br1, br2, br3 = (branch_id(admin, c) for c in ("BR1", "BR2", "BR3"))
    # /rdp/servers lists every RDP host (the demo shared PC too); the 20 rack RDP servers are the ones serving branches.
    servers = {s["hostname"]: s for s in admin.get("/api/rdp/servers").json()["items"] if s["type"] == "rdp_server"}
    assert len(servers) == 20
    for n in range(1, 21):
        s = servers[f"HO-SR-RDP{n:02d}"]
        want = br1 if n <= 5 else br2 if n <= 10 else br3 if n <= 13 else None
        assert s["serves_branch_id"] == want
        assert s["serves_branch_name"] == (
            {br1: "Branch 1", br2: "Branch 2", br3: "Branch 3"}.get(want) if want else None
        )
        assert s["serves_room_id"] is None and s["branch_name"] == "Head Office"
    detail = admin.get(f"/api/devices/{servers['HO-SR-RDP01']['id']}").json()
    assert detail["serves_branch_name"] == "Branch 1" and detail["view_only"] is False


def test_patch_serves_branch_and_room(admin: TestClient) -> None:
    br3 = branch_id(admin, "BR3")
    r_br3 = room_id(admin, "BR3", "R1")
    r_br1 = room_id(admin, "BR1", "R1")
    srv = _dev(admin, "HO-SR-RDP14")
    r = admin.patch(f"/api/devices/{srv['id']}", json={"serves_branch_id": br3, "serves_room_id": r_br3})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["serves_branch_id"] == br3 and body["serves_branch_name"] == "Branch 3"
    assert body["serves_room_id"] == r_br3 and body["serves_room_name"] == "Office"
    audit = admin.get("/api/audit", params={"action": "device.update"}).json()["items"][0]
    assert audit["target_id"] == srv["id"] and audit["detail"]["serves_branch_id"] == br3
    assert audit["detail"]["serves_from"] == {"branch_id": None, "room_id": None}

    # Room in another branch -> 422; room without a branch -> 422.
    r = admin.patch(f"/api/devices/{srv['id']}", json={"serves_room_id": r_br1})
    assert r.status_code == 422 and r.json()["code"] == "room_not_in_branch"
    r = admin.patch(f"/api/devices/{srv['id']}", json={"serves_branch_id": None, "serves_room_id": r_br3})
    assert r.status_code == 422
    # A new branch without a room clears the old default room.
    br1 = branch_id(admin, "BR1")
    body = admin.patch(f"/api/devices/{srv['id']}", json={"serves_branch_id": br1}).json()
    assert body["serves_branch_id"] == br1 and body["serves_room_id"] is None
    # null clears.
    body = admin.patch(f"/api/devices/{srv['id']}", json={"serves_branch_id": None}).json()
    assert body["serves_branch_id"] is None and body["serves_branch_name"] is None
    # Unknown branch -> 404; a PC can't serve a branch -> 422.
    assert admin.patch(f"/api/devices/{srv['id']}", json={"serves_branch_id": 99999}).status_code == 404
    pc = _dev(admin, "HO-R1-PC01")
    r = admin.patch(f"/api/devices/{pc['id']}", json={"serves_branch_id": br1})
    assert r.status_code == 422 and r.json()["code"] == "not_a_server"
    # Changing a serving server's type to pc clears the fields.
    admin.patch(f"/api/devices/{srv['id']}", json={"serves_branch_id": br1})
    body = admin.patch(f"/api/devices/{srv['id']}", json={"type": "pc"}).json()
    assert body["type"] == "pc" and body["serves_branch_id"] is None


def test_room_and_branch_delete_clear_serves(admin: TestClient) -> None:
    br3 = branch_id(admin, "BR3")
    new_room = admin.post("/api/rooms", json={"branch_id": br3, "name": "General", "code": "GEN"}).json()
    srv = _dev(admin, "HO-SR-RDP11")
    admin.patch(f"/api/devices/{srv['id']}", json={"serves_room_id": new_room["id"]})
    assert admin.get(f"/api/devices/{srv['id']}").json()["serves_room_id"] == new_room["id"]
    # Moving the room to another branch clears it as a default room.
    br2 = branch_id(admin, "BR2")
    assert admin.patch(f"/api/rooms/{new_room['id']}", json={"branch_id": br2}).status_code == 200
    d = admin.get(f"/api/devices/{srv['id']}").json()
    assert d["serves_room_id"] is None and d["serves_branch_id"] == br3
    # Deleting a default room clears it.
    admin.patch(f"/api/rooms/{new_room['id']}", json={"branch_id": br3})
    admin.patch(f"/api/devices/{srv['id']}", json={"serves_room_id": new_room["id"]})
    assert admin.delete(f"/api/rooms/{new_room['id']}").status_code == 204
    assert admin.get(f"/api/devices/{srv['id']}").json()["serves_room_id"] is None
    # Deleting a branch: its servers stop serving it.
    b = admin.post("/api/branches", json={"name": "Branch 9", "code": "BR9"}).json()
    admin.patch(f"/api/devices/{srv['id']}", json={"serves_branch_id": b["id"]})
    assert admin.delete(f"/api/branches/{b['id']}").status_code == 204
    assert admin.get(f"/api/devices/{srv['id']}").json()["serves_branch_id"] is None


# ---- Scope ----------------------------------------------------------------------------------------


def test_branch_staff_see_serving_servers_read_only(admin: TestClient) -> None:
    br1 = branch_id(admin, "BR1")
    c = staff_client(
        admin,
        "br1admin",
        ["devices.view", "devices.manage", "rdp.view"],
        {"all": False, "branch_ids": [br1], "room_ids": []},
    )
    rdp01, rdp06, rdp20 = (_dev(admin, f"HO-SR-RDP{n}") for n in ("01", "06", "20"))

    # Detail: visible, read-only. Other branches' and head-office servers: 404.
    d = c.get(f"/api/devices/{rdp01['id']}").json()
    assert d["view_only"] is True and d["serves_branch_name"] == "Branch 1"
    assert c.get(f"/api/devices/{rdp06['id']}").status_code == 404
    assert c.get(f"/api/devices/{rdp20['id']}").status_code == 404
    assert c.get(f"/api/devices/{rdp01['id']}/metrics").status_code == 200
    own_pc = _dev(c, "BR1-R1-PC01")
    assert c.get(f"/api/devices/{own_pc['id']}").json()["view_only"] is False

    # Writes on a server seen only through its branch: 403.
    for method, path, body in (
        ("patch", f"/api/devices/{rdp01['id']}", {"notes": "x"}),
        ("patch", f"/api/devices/{rdp01['id']}", {"serves_branch_id": None}),
        ("delete", f"/api/devices/{rdp01['id']}", None),
        ("post", f"/api/devices/{rdp01['id']}/serves-rule", {"dry_run": True}),
    ):
        r = c.request(method.upper(), path, json=body)
        assert r.status_code == 403, (method, path, r.text)
    r = c.post("/api/devices/bulk-update", json={"ids": [rdp01["id"]], "type": "server"})
    assert r.json()["skipped"] == [{"id": rdp01["id"], "reason": "not_found"}]
    moves = c.post("/api/devices/place-by-name", json={"dry_run": True}).json()
    assert rdp01["id"] not in {m["id"] for m in moves["moves"]} | {u["id"] for u in moves["unmatched"]}
    assert "HO-SR-RDP01" not in c.get("/api/devices/export-layout").text

    # Lists and counts.
    # /rdp/servers lists every RDP host; a branch PC hosting a demo session at this moment may join the RDP servers.
    servers = [s for s in c.get("/api/rdp/servers").json()["items"] if s["type"] == "rdp_server"]
    assert sorted(s["hostname"] for s in servers) == [f"HO-SR-RDP0{n}" for n in range(1, 6)]
    rdp_list = c.get("/api/devices", params={"type": "rdp_server"}).json()
    assert rdp_list["total"] == 5
    ov = c.get("/api/overview").json()
    # The tile counts every RDP host; a branch PC hosting a demo session at this moment adds to it.
    assert ov["rdp_servers"]["hosts_by_type"].get("rdp_server") == 5
    assert [b["code"] for b in ov["branches"]] == ["BR1"]  # the head office itself stays hidden
    assert c.get("/api/tree").json()[0]["code"] == "BR1"

    # Sessions: every session on RDP01..05, whatever branch the client is in. A Branch 1 PC that hosts a demo session
    # at this moment is an RDP host of the staff's own branch: its sessions count too (the demo data depends on the
    # time of day, so the test must not).
    # Each request may also sync new demo sessions (they follow the clock), and a slow run (pytest -n 8) can cross
    # that moment between two requests: the staff's answer is compared with the admin's answers just before and just
    # after it. A session in both admin answers must be in the staff's; the staff's must be in one of them.
    served_ids = {s["id"] for s in servers}
    own_hosts = {s["id"] for s in c.get("/api/rdp/servers").json()["items"]}

    def mine(items: list[dict[str, Any]]) -> set[int]:
        return {s["id"] for s in items if s["server_id"] in own_hosts or s["client_branch_name"] == "Branch 1"}

    before = admin.get("/api/rdp/sessions").json()["items"]
    got = {s["id"] for s in c.get("/api/rdp/sessions").json()["items"]}
    after = admin.get("/api/rdp/sessions").json()["items"]
    assert mine(before) & mine(after) <= got <= mine(before) | mine(after), (got, mine(before), mine(after))
    assert any(s["server_id"] in served_ids for s in before)

    def on_rdp01(items: list[dict[str, Any]]) -> int:
        return sum(1 for s in items if s["server_id"] == rdp01["id"])

    before = admin.get("/api/rdp/sessions").json()["items"]
    total = c.get(f"/api/rdp/sessions?server_id={rdp01['id']}").json()["total"]
    after = admin.get("/api/rdp/sessions").json()["items"]
    assert min(on_rdp01(before), on_rdp01(after)) <= total <= max(on_rdp01(before), on_rdp01(after))

    def hist_total(client: TestClient) -> int:
        return int(client.get("/api/rdp/history", params={"server_id": rdp01["id"], "limit": 500}).json()["total"])

    h1, staff_hist, h2 = hist_total(admin), hist_total(c), hist_total(admin)
    assert h1 <= staff_hist <= h2  # ended sessions only ever grow

    # Branch 2 staff don't see Branch 1's servers.
    br2 = branch_id(admin, "BR2")
    c2 = staff_client(
        admin, "br2view", ["devices.view", "rdp.view"], {"all": False, "branch_ids": [br2], "room_ids": []}
    )
    assert c2.get(f"/api/devices/{rdp01['id']}").status_code == 404
    assert sorted(s["hostname"] for s in c2.get("/api/rdp/servers").json()["items"]) == [
        f"HO-SR-RDP{n:02d}" for n in range(6, 11)
    ]


def test_room_scope_sees_server_through_default_room(admin: TestClient) -> None:
    br1 = branch_id(admin, "BR1")
    r_br1 = room_id(admin, "BR1", "R2")
    srv = _dev(admin, "HO-SR-RDP02")
    admin.patch(f"/api/devices/{srv['id']}", json={"serves_room_id": r_br1})
    c = staff_client(
        admin, "roomonly", ["devices.view", "rdp.view"], {"all": False, "branch_ids": [], "room_ids": [r_br1]}
    )
    names = [s["hostname"] for s in c.get("/api/rdp/servers").json()["items"]]
    assert names == ["HO-SR-RDP02"]
    assert c.get(f"/api/devices/{srv['id']}").json()["view_only"] is True
    assert br1  # the room's branch is not fully in scope: other BR1 servers stay hidden


def test_patch_serves_needs_scope_over_both_branches(admin: TestClient) -> None:
    ho = branch_id(admin, "HO")
    br1, br2 = branch_id(admin, "BR1"), branch_id(admin, "BR2")
    c = staff_client(
        admin, "hoadmin", ["devices.view", "devices.manage"], {"all": False, "branch_ids": [ho, br1], "room_ids": []}
    )
    rdp20 = _dev(admin, "HO-SR-RDP20")
    rdp06 = _dev(admin, "HO-SR-RDP06")  # serves BR2, which this user does not own
    r = c.patch(f"/api/devices/{rdp20['id']}", json={"serves_branch_id": br1})
    assert r.status_code == 200 and r.json()["serves_branch_id"] == br1
    assert c.patch(f"/api/devices/{rdp20['id']}", json={"serves_branch_id": br2}).status_code in (403, 404)
    assert c.patch(f"/api/devices/{rdp06['id']}", json={"serves_branch_id": None}).status_code == 403
    assert c.patch(f"/api/devices/{rdp06['id']}", json={"notes": "rack 2"}).status_code == 200


# ---- Placement rules ----------------------------------------------------------------------------------


def test_server_rule_default_room_general_room_and_pending(env: Env) -> None:
    c, provider, factory = env
    br1, br2, br3 = (branch_id(c, x) for x in ("BR1", "BR2", "BR3"))
    r_br1 = room_id(c, "BR1", "R2")
    general = c.post("/api/rooms", json={"branch_id": br2, "name": "General", "code": "GEN"}).json()
    c.patch(f"/api/devices/{_dev(c, 'HO-SR-RDP01')['id']}", json={"serves_room_id": r_br1})
    provider.extra = {
        "HO-SR-RDP01": [("ACC-LAPTOP-1", "10.20.0.11")],  # BR1 server with a default room
        "HO-SR-RDP06": [("SALES-TAB-2", "10.20.0.12")],  # BR2 server, no default room, BR2 has "General"
        "HO-SR-RDP11": [("GUEST-PC-3", "10.20.0.13")],  # BR3 server, no default room, no General room
        "HO-SR-RDP20": [("VISITOR-4", "10.20.0.14")],  # head office server: serves nothing
        "HO-SR-RDP07": [("BR1-R1-PC77", "10.20.0.15")],  # naming rule wins over the BR2 server
    }
    c.get("/api/rdp/sessions")
    c.get("/api/rdp/sessions")
    with factory() as db:
        acc = _by_name(db, "ACC-LAPTOP-1")
        assert acc is not None and acc.state == "approved" and acc.room_id == r_br1 and acc.notes is None
        ev = db.scalar(select(Event).where(Event.device_id == acc.id, Event.kind == "new_device"))
        assert ev is not None and "(via HO-SR-RDP01)" in ev.title
        tab = _by_name(db, "SALES-TAB-2")
        assert tab is not None and tab.state == "approved" and tab.room_id == general["id"]
        guest = _by_name(db, "GUEST-PC-3")
        assert guest is not None and guest.state == "pending" and guest.room_id is None
        assert guest.notes == "Connects to HO-SR-RDP11 (serves Branch 3) — choose a room"
        visitor = _by_name(db, "VISITOR-4")
        assert visitor is not None and visitor.state == "pending" and visitor.notes == PENDING_NOTE
        named = _by_name(db, "BR1-R1-PC77")
        assert named is not None and named.room is not None and named.room.code == "R1" and named.room.branch_id == br1
        assert br3
    pend = {d["hostname"]: d for d in c.get("/api/devices/pending").json()["items"]}
    assert pend["GUEST-PC-3"]["placement_note"] == "Connects to HO-SR-RDP11 (serves Branch 3) — choose a room"
    assert pend["GUEST-PC-3"]["rdp_multi_branch"] is False


def test_multi_branch_majority_tie_and_flag(env: Env) -> None:
    c, provider, factory = env
    br1, br2 = branch_id(c, "BR1"), branch_id(c, "BR2")
    r_br1, r_br2 = room_id(c, "BR1", "R1"), room_id(c, "BR2", "R1")
    c.patch(f"/api/devices/{_dev(c, 'HO-SR-RDP02')['id']}", json={"serves_room_id": r_br1})
    c.patch(f"/api/devices/{_dev(c, 'HO-SR-RDP08')['id']}", json={"serves_room_id": r_br2})
    with factory() as db:
        _history(db, "HO-SR-RDP02", "ROAMER-1", 3, days_ago=2)  # BR1: 3 old sessions
        _history(db, "HO-SR-RDP08", "TIE-2", 1, days_ago=5)  # BR2: 1 older session
        _history(db, "HO-SR-RDP02", "OLD-3", 5, days_ago=40)  # outside the 30-day window
    provider.extra = {
        "HO-SR-RDP08": [("ROAMER-1", None), ("OLD-3", None)],  # BR2: 1 live session each
        "HO-SR-RDP02": [("TIE-2", None)],  # BR1: 1 live session (more recent) -> tie goes to BR1
    }
    c.get("/api/rdp/sessions")
    with factory() as db:
        roamer = _by_name(db, "ROAMER-1")
        assert roamer is not None and roamer.state == "approved" and roamer.room_id == r_br1
        info = roamer.hardware["discovery"]
        assert info["rdp_multi_branch"] is True and info["rdp_branch_ids"] == [br1, br2]
        assert roamer.notes is not None and roamer.notes.startswith("Uses RDP servers of several branches")
        assert "Branch 1 (3 sessions), Branch 2 (1 session)" in roamer.notes
        tie = _by_name(db, "TIE-2")
        assert tie is not None and tie.room_id == r_br1 and tie.hardware["discovery"]["rdp_multi_branch"] is True
        old = _by_name(db, "OLD-3")
        assert old is not None and old.room_id == r_br2 and not old.hardware["discovery"]["rdp_multi_branch"]
        # Pure function: same answer, and a device already placed is never moved by the live refresh.
        p = decide_placement(db, "ROAMER-1", roamer.id, utcnow())
        assert p.rule == "server" and p.multi_branch and p.room is not None and p.room.id == r_br1
    c.get("/api/rdp/sessions")
    d = c.get(f"/api/devices/{_dev(c, 'ROAMER-1')['id']}").json()
    assert d["rdp_multi_branch"] is True and d["room_id"] == r_br1


def test_pending_client_gets_flag_when_it_uses_a_second_branch(env: Env) -> None:
    c, provider, factory = env
    provider.extra = {"HO-SR-RDP03": [("WANDER-5", None)]}
    c.get("/api/rdp/sessions")
    provider.extra = {"HO-SR-RDP03": [("WANDER-5", None)], "HO-SR-RDP09": [("WANDER-5", None)]}
    c.get("/api/rdp/sessions")
    pend = {d["hostname"]: d for d in c.get("/api/devices/pending").json()["items"]}
    assert pend["WANDER-5"]["rdp_multi_branch"] is True
    assert pend["WANDER-5"]["placement_note"] == "Uses RDP servers of several branches — choose a room"
    with factory() as db:
        w = _by_name(db, "WANDER-5")
        assert (
            w is not None and w.state == "pending" and w.notes == "Uses RDP servers of several branches — choose a room"
        )


def test_reapply_rule_dry_run_then_apply(env: Env) -> None:
    c, provider, factory = env
    provider.extra = {"HO-SR-RDP04": [("CASHIER-9", "10.20.0.40"), ("BR1-R2-PC88", "10.20.0.41")]}
    c.get("/api/rdp/sessions")
    srv = _dev(c, "HO-SR-RDP04")
    with factory() as db:
        cashier = _by_name(db, "CASHIER-9")
        assert cashier is not None and cashier.state == "pending"
        cashier_id = cashier.id
        placed = _by_name(db, "BR1-R2-PC88")
        assert placed is not None and placed.state == "approved"
        placed_id, placed_room = placed.id, placed.room_id
    # An admin moves the named PC elsewhere: re-apply must never move it back.
    other_room = room_id(c, "BR2", "R2")
    c.patch(f"/api/devices/{placed_id}", json={"room_id": other_room})

    r_br1 = room_id(c, "BR1", "R1")
    c.patch(f"/api/devices/{srv['id']}", json={"serves_room_id": r_br1})
    preview = c.post(f"/api/devices/{srv['id']}/serves-rule", json={"dry_run": True}).json()
    assert preview["applied"] is False
    assert [(m["hostname"], m["to_room_id"], m["rule"], m["from_label"]) for m in preview["moves"]] == [
        ("CASHIER-9", r_br1, "server", "Pending")
    ]
    assert c.get(f"/api/devices/{cashier_id}").json()["state"] == "pending"  # dry run changes nothing
    n_audit = c.get("/api/audit", params={"action": "device.serves_rule"}).json()["total"]
    assert n_audit == 0

    done = c.post(f"/api/devices/{srv['id']}/serves-rule", json={"dry_run": False}).json()
    assert done["applied"] is True and len(done["moves"]) == 1
    d = c.get(f"/api/devices/{cashier_id}").json()
    assert d["state"] == "approved" and d["room_id"] == r_br1
    assert c.get(f"/api/devices/{placed_id}").json()["room_id"] == other_room != placed_room
    entry = c.get("/api/audit", params={"action": "device.serves_rule"}).json()["items"][0]
    assert entry["target_id"] == srv["id"] and entry["detail"]["moves"][0]["id"] == cashier_id

    # Nothing left to place; a server that serves nothing -> 409.
    again = c.post(f"/api/devices/{srv['id']}/serves-rule", json={"dry_run": True}).json()
    assert again["moves"] == [] and again["stay_pending"] == []
    rdp20 = _dev(c, "HO-SR-RDP20")
    r = c.post(f"/api/devices/{rdp20['id']}/serves-rule", json={"dry_run": True})
    assert r.status_code == 409 and r.json()["code"] == "not_serving"
    with factory() as db:
        assert db.query(AuditLog).filter_by(action="device.serves_rule").count() == 1
