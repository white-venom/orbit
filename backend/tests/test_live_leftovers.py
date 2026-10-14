"""The live-updates leftovers (docs/live-updates.md, docs/clipboard-report.md):
- "logons" pushes: a PC's lock / unlock stored at once (the same parser and dedupe as orbit.logons), shown as "locked"
  on the Users tab;
- "clipboard" pushes: the Linux agent's copy records, the same checks and clipboard_log level as the Zabbix values; the
  "unsupported" row of a Wayland session; GET /api/agent/live-settings for the Linux recorder;
- "details" pushes: a new PC's orbit.inventory + orbit.ips right after Orbit Setup enrolled it, applied through the
  Zabbix host sync itself (app/agent_details.py), with the update identity checked as strictly as every push."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest
from conftest import room_id
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from test_identity_conflict import World
from test_live_updates import AUTH, SECRET, Collect, _agent_pc, _db
from test_zabbix import INVENTORY

from app import agent_details, clipboard
from app import setup as st
from app.device_users import lock_times
from app.models import (
    AgentUpdateStatus,
    ClipboardEvent,
    Device,
    DeviceIdentityClaim,
    Enrollment,
    LogonEvent,
)
from app.providers.base import LiveUser
from app.providers.zabbix import sync_hosts
from app.routers import live as live_routes
from app.timeutil import utcnow


@pytest.fixture
def collect() -> Any:
    c = Collect()
    yield c
    c.close()


def _iso(minutes_ago: float) -> str:
    return (utcnow() - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _lock(event: str, user: str = "ravi", minutes_ago: float = 1, logon_id: str = "0x3e7a1") -> dict[str, Any]:
    """One Security-log lock / unlock as Orbit Live sends it (the orbit.logons shape)."""
    return {
        "at": _iso(minutes_ago),
        "event": event,
        "user": user,
        "domain": "OFFICE",
        "logon_type": None,
        "source_ip": None,
        "source_host": None,
        "logon_id": logon_id,
    }


# ---- "logons": lock / unlock ---------------------------------------------------------------------------------------


def test_lock_and_unlock_are_stored_at_once_and_refresh_the_dashboards(admin: TestClient, collect: Collect) -> None:
    did, key = _agent_pc(admin)
    collect.messages()
    events = [
        _lock("lock", minutes_ago=3),
        _lock("unlock", minutes_ago=2),
        {**_lock("logon", minutes_ago=2), "logon_type": 2},  # sign-ins keep coming through orbit.logons only
        {"event": "lock"},  # no time, no user: dropped
    ]
    r = admin.post("/api/agent/push", json={"device_key": key, "kinds": ["logons"], "logons": events}, headers=AUTH)
    assert r.status_code == 200, r.text
    assert {k: r.json()[k] for k in ("stored",)} == {"stored": 0}  # (update_waiting rides along, T1b); "stored" counts new USB events (unchanged for older agents)
    with _db(admin) as db:
        rows = db.scalars(select(LogonEvent).where(LogonEvent.device_id == did, LogonEvent.username == "ravi")).all()
        assert sorted(e.event for e in rows) == ["lock", "unlock"]
        lock = next(e for e in rows if e.event == "lock")
        assert (lock.domain, lock.logon_type, lock.logon_id) == ("OFFICE", None, "0x3e7a1")
    assert {"t": "device", "id": did, "what": ["logons"]} in collect.messages()

    # The orbit.logons item reports the same events a few minutes later (and Orbit Live may send one again): once.
    r = admin.post("/api/agent/push", json={"device_key": key, "kinds": ["logons"], "logons": events}, headers=AUTH)
    assert r.status_code == 200
    from app.logons import store_logons
    from app.providers.zabbix import map_logons

    with _db(admin) as db:
        assert store_logons(db, did, map_logons(json.dumps(events[:2]))) == 0  # the item's lock + unlock: known
        n = db.scalar(
            select(func.count())
            .select_from(LogonEvent)
            .where(LogonEvent.device_id == did, LogonEvent.username == "ravi")
        )
        assert n == 2

    # They show in the login history like the Zabbix ones.
    body = admin.get("/api/logons", params={"device_id": did, "event": "lock"}).json()
    assert any(x["event"] == "lock" and x["username"] == "ravi" for x in body["items"]), body


def test_logons_push_needs_the_pcs_own_identity(admin: TestClient) -> None:
    _, key = _agent_pc(admin)
    body = {"device_key": key, "kinds": ["logons"], "logons": [_lock("lock")]}
    assert admin.post("/api/agent/push", json=body).status_code == 401
    r = admin.post("/api/agent/push", json=body, headers={"Authorization": "Orbit-Agent " + "ef" * 32})
    assert r.status_code == 403
    too_many = {"device_key": key, "kinds": ["logons"], "logons": [_lock("lock")] * 101}
    assert admin.post("/api/agent/push", json=too_many, headers=AUTH).status_code == 422


def test_users_tab_says_locked_since_the_newest_lock(admin: TestClient) -> None:
    did, _ = _agent_pc(admin)
    now = utcnow()
    with _db(admin) as db:
        for event, user, ago in (
            ("lock", "ravi", 30),
            ("unlock", "ravi", 20),
            ("lock", "ravi", 10),  # locked again 10 minutes ago
            ("lock", "amit", 120),  # before amit's logon (an earlier session)
            ("lock", "neha", 15),
            ("unlock", "neha", 5),
        ):
            db.add(LogonEvent(device_id=did, at=now - timedelta(minutes=ago), event=event, username=user, logon_id=""))
        db.commit()
        users = [
            LiveUser(session_id=2, username="Ravi", state="active", logon_at=now - timedelta(hours=2)),
            LiveUser(session_id=3, username="amit", state="active", logon_at=now - timedelta(minutes=60)),
            LiveUser(session_id=4, username="neha", state="active", logon_at=now - timedelta(hours=1)),
            LiveUser(session_id=5, username="ravi", state="disconnected", logon_at=now - timedelta(hours=3)),
        ]
        got = lock_times(db, did, users, now)
    assert set(got) == {2}
    assert abs((got[2] - (now - timedelta(minutes=10))).total_seconds()) < 2


def test_locks_count_for_their_own_session(admin: TestClient) -> None:
    """One user, two sessions on an RDP server: a lock in session 7 and an unlock in session 8 leave only session 7
    locked (the push and orbit.logons carry the session of 4800 / 4801)."""
    did, key = _agent_pc(admin)
    events = [
        {**_lock("lock", user="sunil", minutes_ago=6, logon_id="0x1"), "session_id": 7},
        {**_lock("lock", user="sunil", minutes_ago=5, logon_id="0x2"), "session_id": 8},
        {**_lock("unlock", user="sunil", minutes_ago=4, logon_id="0x2"), "session_id": 8},
        {**_lock("lock", user="old", minutes_ago=60 * 30, logon_id="0x3")},  # no session (an older agent), 30 h old
        {**_lock("lock", user="kiran", minutes_ago=4, logon_id="0x4"), "session_id": 99999},  # not a session number
    ]
    r = admin.post("/api/agent/push", json={"device_key": key, "kinds": ["logons"], "logons": events}, headers=AUTH)
    assert r.status_code == 200, r.text
    now = utcnow()
    with _db(admin) as db:
        rows = db.scalars(select(LogonEvent).where(LogonEvent.device_id == did, LogonEvent.username == "sunil"))
        assert sorted((e.event, e.session_id) for e in rows) == [("lock", 7), ("lock", 8), ("unlock", 8)]
        kiran = db.scalars(select(LogonEvent).where(LogonEvent.device_id == did, LogonEvent.username == "kiran")).one()
        assert kiran.session_id is None
        users = [
            LiveUser(session_id=7, username="sunil", state="active", logon_at=now - timedelta(hours=1)),
            LiveUser(session_id=8, username="sunil", state="active", logon_at=now - timedelta(hours=1)),
            LiveUser(session_id=9, username="sunil", state="active", logon_at=now - timedelta(hours=1)),
            LiveUser(session_id=3, username="old", state="active", logon_at=None),
        ]
        got = lock_times(db, did, users, now)
    # Session 9 has no lock of its own; the user's 30-hour-old lock without a session and an unknown logon time: no.
    assert set(got) == {7}


# ---- "clipboard": the Linux agent's copy records -------------------------------------------------------------------


def _clip(kind: str = "text", user: str = "ravi", **extra: Any) -> dict[str, Any]:
    rec = {"at": _iso(1), "user": user, "session_id": 3, "kind": kind, "app": "gedit", "title": "notes.txt - gedit"}
    if kind == "text":
        rec.update(len=12, sha256="ab" * 32, preview="hello world!")
    rec.update(extra)
    return rec


def _clip_rows(c: TestClient, did: int) -> list[ClipboardEvent]:
    with _db(c) as db:
        rows = db.scalars(select(ClipboardEvent).where(ClipboardEvent.device_id == did).order_by(ClipboardEvent.id))
        out = list(rows)
        for r in out:
            db.expunge(r)
        return out


def test_clipboard_push_is_stored_like_the_zabbix_records(admin: TestClient) -> None:
    did, key = _agent_pc(admin)
    records = [
        _clip("text"),
        _clip("files", files=[{"n": "a.xlsx", "s": 1200}], count=1, bytes=1200),
        _clip("excluded", app="keepassxc"),
        _clip("unsupported", fmt="wayland", app=None),
        _clip("shell"),  # not a kind: dropped
    ]
    body = {"device_key": key, "kinds": ["clipboard"], "clipboard": {"records": records}}
    r = admin.post("/api/agent/push", json=body, headers=AUTH)
    assert r.status_code == 200, r.text
    rows = _clip_rows(admin, did)
    assert [x.kind for x in rows] == ["text", "files", "excluded", "unsupported"]
    text = rows[0]
    assert (text.username, text.app, text.length, text.sha256) == ("ravi", "gedit", 12, "ab" * 32)
    assert text.preview is None  # the default level (metadata) keeps no preview
    assert rows[3].format_name == "wayland"
    # Sent again (a retry): stored once.
    admin.post("/api/agent/push", json=body, headers=AUTH)
    assert len(_clip_rows(admin, did)) == 4
    # The report lists the Wayland row with its reason.
    rep = admin.get("/api/reports/clipboard", params={"device_id": did}).json()
    unsupported = [x for x in rep["items"] if x["kind"] == "unsupported"]
    assert unsupported and unsupported[0]["reason"] == "wayland"
    assert rep["by_kind"]["unsupported"] == 1 and rep["summary"]["copies"] == 3


def test_clipboard_push_follows_the_devices_level(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    did, key = _agent_pc(admin)
    level = {"value": "preview"}
    monkeypatch.setattr(clipboard, "clipboard_levels", lambda db, devices, now: {d.id: level["value"] for d in devices})
    body = {"device_key": key, "kinds": ["clipboard"], "clipboard": {"records": [_clip("text")]}}
    assert admin.post("/api/agent/push", json=body, headers=AUTH).status_code == 200
    assert [x.preview for x in _clip_rows(admin, did)] == ["hello world!"]
    level["value"] = "off"  # "Not recorded": nothing stored, whatever the PC still sends
    other = {"device_key": key, "kinds": ["clipboard"], "clipboard": {"records": [_clip("text", user="amit")]}}
    assert admin.post("/api/agent/push", json=other, headers=AUTH).status_code == 200
    assert len(_clip_rows(admin, did)) == 1


def test_live_settings_tell_the_linux_recorder_its_level(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _, key = _agent_pc(admin)
    assert admin.get("/api/agent/live-settings", params={"device_key": key}).status_code == 401
    r = admin.get("/api/agent/live-settings", params={"device_key": key}, headers=AUTH)
    assert r.status_code == 200 and r.json() == {"clipboard_log": "metadata"}
    monkeypatch.setattr(clipboard, "clipboard_levels", lambda db, devices, now: {d.id: "off" for d in devices})
    assert admin.get("/api/agent/live-settings", params={"device_key": key}, headers=AUTH).json() == {
        "clipboard_log": "off"
    }
    wrong = {"Authorization": "Orbit-Agent " + "ef" * 32}
    assert admin.get("/api/agent/live-settings", params={"device_key": key}, headers=wrong).status_code == 403
    assert admin.get("/api/agent/live-settings", params={"device_key": "NO-SUCH"}, headers=AUTH).status_code == 404
    monkeypatch.setattr(live_routes, "LIVE_SETTINGS_LIMIT", (1, 600.0))
    other_key = _agent_pc(admin, secret=SECRET)[1]
    codes = [admin.get("/api/agent/live-settings", params={"device_key": other_key}, headers=AUTH).status_code]
    codes.append(admin.get("/api/agent/live-settings", params={"device_key": other_key}, headers=AUTH).status_code)
    assert codes[-1] == 429


# ---- "details": a new PC on Pending with its details at once ------------------------------------------------------

NEW_KEY = "NEW-PC-SERIAL-0042"
NEW_SECRET = "5a" * 32
NEW_AUTH = {"Authorization": f"Orbit-Agent {NEW_SECRET}"}


def _inventory(key: str = NEW_KEY, hostname: str = "DESKTOP-NEW42") -> dict[str, Any]:
    return {**INVENTORY, "hostname": hostname, "device_key": key, "bios_serial": key, "agent_version": "0.3.2"}


IPS = [
    {"interface": "Ethernet", "ip": "192.168.5.142", "prefix": 24, "mac": "AA:BB:CC:00:00:42", "gateway": "192.168.5.1"}
]


def _details(key: str = NEW_KEY, hostname: str = "DESKTOP-NEW42") -> dict[str, Any]:
    return {"device_key": key, "kinds": ["details"], "details": {"inventory": _inventory(key, hostname), "ips": IPS}}


def _enrollment(c: TestClient, key: str = NEW_KEY, secret: str = NEW_SECRET, hostname: str = "DESKTOP-NEW42") -> int:
    """What Orbit Setup's enroll leaves for a PC Orbit hasn't seen yet ("waiting")."""
    rid = room_id(c, "BR1", "R2")
    with _db(c) as db:
        now = utcnow()
        e = Enrollment(
            device_key=key,
            hostname=hostname,
            alias="Accounts 42",
            branch_id=None,
            room_id=rid,
            assigned_user="Asha",
            consent_at=now,
            consent_by="Asha",
            consent_version=st.CONSENT_VERSION,
            source="setup",
            identity_hash=st.identity_hash(secret),
            created_at=now,
            updated_at=now,
        )
        db.add(e)
        db.commit()
        return rid


def _device(c: TestClient, key: str = NEW_KEY) -> Device | None:
    with _db(c) as db:
        d = db.scalar(select(Device).where(Device.device_key == key))
        if d is not None:
            db.expunge(d)
        return d


def test_details_of_an_enrolled_pc_make_it_pending_with_its_details(admin: TestClient, collect: Collect) -> None:
    # Before Orbit Setup has enrolled it: unknown (the PC asks again a few seconds later).
    r = admin.post("/api/agent/push", json=_details(), headers=NEW_AUTH)
    assert r.status_code == 404
    _enrollment(admin)
    collect.messages()
    r = admin.post("/api/agent/push", json=_details(), headers=NEW_AUTH)
    assert r.status_code == 200, r.text
    assert {k: r.json()[k] for k in ("stored", "details")} == {"stored": 0, "details": "created"}
    d = _device(admin)
    assert d is not None and d.state == "pending" and d.discovered_by == "agent" and d.room_id is None
    assert d.hostname == "DESKTOP-NEW42" and d.zabbix_host_id is None  # bound when its Zabbix host reports
    assert d.hardware and d.hardware["cpu"] == INVENTORY["cpu"] and d.os and d.os["name"] == INVENTORY["os"]["name"]
    assert d.primary_ip == "192.168.5.142" and d.agent_version == "0.3.2"
    assert (d.alias, d.assigned_user, d.consent_by) == ("Accounts 42", "Asha", "Asha")  # Orbit Setup's details
    with _db(admin) as db:
        status = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == d.id))
        assert status is not None and status.secret_hash == st.identity_hash(NEW_SECRET)  # the enrollment's identity
        assert db.scalar(select(func.count()).select_from(Device).where(Device.zabbix_host_id == "orbit-push")) == 0
    got = collect.messages()
    assert {"t": "device", "id": d.id, "what": ["status"]} in got
    # The Pending page shows it at once, with the room asked for in Orbit Setup.
    items = admin.get("/api/devices/pending").json()["items"]
    row = next(x for x in items if x["id"] == d.id)
    assert row["hostname"] == "DESKTOP-NEW42"

    # Pushed again (the agent restarted): nothing to do, the sync keeps it current.
    r = admin.post("/api/agent/push", json=_details(), headers=NEW_AUTH)
    assert {k: r.json()[k] for k in ("stored", "details")} == {"stored": 0, "details": "known"}


def test_details_need_the_identity_the_pc_was_enrolled_with(admin: TestClient) -> None:
    _enrollment(admin)
    wrong = {"Authorization": "Orbit-Agent " + "77" * 32}
    assert admin.post("/api/agent/push", json=_details(), headers=wrong).status_code == 404
    assert admin.post("/api/agent/push", json=_details()).status_code == 401
    assert _device(admin) is None
    # An inventory of another PC (another device key) is refused, whoever sends it.
    body = _details()
    body["details"]["inventory"]["device_key"] = "SOMEONE-ELSE"
    assert admin.post("/api/agent/push", json=body, headers=NEW_AUTH).status_code == 422
    # "details" goes alone.
    body = {**_details(), "kinds": ["details", "idle"]}
    assert admin.post("/api/agent/push", json=body, headers=NEW_AUTH).status_code == 422
    assert _device(admin) is None


def test_details_with_an_identity_another_device_has_are_refused(admin: TestClient) -> None:
    _agent_pc(admin, secret=NEW_SECRET)  # a copied disk image: the identity belongs to another device
    _enrollment(admin)
    r = admin.post("/api/agent/push", json=_details(), headers=NEW_AUTH)
    assert r.status_code == 409 and r.json()["code"] == "identity_in_use"
    assert _device(admin) is None


def test_a_push_never_binds_a_placeholder_the_sync_drops_it_by_key(admin: TestClient) -> None:
    """The Zabbix sync put the PC's host on Pending before its inventory came ("ZABBIX-<name>"). The push never binds to
    it (no binding by name): it makes its own device without a host. When the host's own inventory names the key, the
    sync binds that host to the pushed device and drops the placeholder."""
    _enrollment(admin)
    w = World()
    w.add("20042", "DESKTOP-NEW42", key="")
    with _db(admin) as db:
        sync_hosts(db, w.client())
    ph = _device(admin, "ZABBIX-DESKTOP-NEW42")
    assert ph is not None and ph.zabbix_host_id == "20042"
    r = admin.post("/api/agent/push", json=_details(), headers=NEW_AUTH)
    assert r.status_code == 200 and r.json()["details"] == "created", r.text
    d = _device(admin)
    assert d is not None and d.id != ph.id and d.zabbix_host_id is None and d.hardware and d.alias == "Accounts 42"
    still = _device(admin, "ZABBIX-DESKTOP-NEW42")
    assert still is not None and still.zabbix_host_id == "20042" and still.id == ph.id  # untouched
    w.hosts["20042"]["key"] = NEW_KEY  # the host's own inventory arrives
    with _db(admin) as db:
        res = sync_hosts(db, w.client())
    assert res.conflicts == 0
    d = _device(admin)
    assert d is not None and d.zabbix_host_id == "20042"
    assert _device(admin, "ZABBIX-DESKTOP-NEW42") is None  # the same PC: dropped


def test_a_name_never_lends_a_placeholder_to_another_pc(admin: TestClient) -> None:
    """Auditor PoC 3: an enrollment that names another PC's host (its placeholder is on Pending) gets its own device;
    the real PC's host keeps its placeholder, which becomes the real device when its inventory names its key."""
    w = World()
    w.add("30002", "VICTIM2", key="")
    with _db(admin) as db:
        sync_hosts(db, w.client())
    _enrollment(admin, key="ATT-KEY-2", secret=ATT_SECRET, hostname="VICTIM2")
    r = admin.post("/api/agent/push", json=_details("ATT-KEY-2", "VICTIM2"), headers=ATT_AUTH)
    assert r.status_code == 200 and r.json()["details"] == "created"
    att = _device(admin, "ATT-KEY-2")
    assert att is not None and att.zabbix_host_id is None
    w.hosts["30002"]["key"] = "VICTIM2-REAL"
    with _db(admin) as db:
        res = sync_hosts(db, w.client())
    assert res.conflicts == 0
    real = _device(admin, "VICTIM2-REAL")
    assert real is not None and real.zabbix_host_id == "30002"
    assert _device(admin, "ATT-KEY-2").zabbix_host_id is None  # type: ignore[union-attr]


ATT_SECRET = "a1" * 32
ATT_AUTH = {"Authorization": f"Orbit-Agent {ATT_SECRET}"}


def _victim(c: TestClient, hid: str, name: str, key: str, state: str) -> Device:
    w = World()
    w.add(hid, name, key=key, ip="192.168.5.77")
    with _db(c) as db:
        sync_hosts(db, w.client())
        v = db.scalar(select(Device).where(Device.device_key == key))
        assert v is not None
        v.state = state
        db.commit()
    v = _device(c, key)
    assert v is not None
    return v


@pytest.mark.parametrize("state", ["pending", "approved"])
def test_a_case_variant_key_never_reaches_another_device(admin: TestClient, state: str) -> None:
    """Auditor PoC 1 and 2: an Orbit Setup enrollment for the lower-case spelling of another device's key, with a fresh
    identity, then a push whose inventory names the real key (or the variant): refused, the other device unchanged, no
    claim, no identity event, no new device."""
    from app.models import Event

    v = _victim(admin, "30001", "VICTIM-PC", "VICTIM-KEY-1", state)
    _enrollment(admin, key="victim-key-1", secret=ATT_SECRET, hostname="ATTACKER")
    with _db(admin) as db:
        devices_before = db.scalar(select(func.count()).select_from(Device))
    for named in ("VICTIM-KEY-1", "victim-key-1"):
        inv: dict[str, Any] = {**_inventory(named, "ATTACKER"), "mesh_node_id": "node//attackerAAAA", "cpu": "EVIL CPU"}
        body = {
            "device_key": "victim-key-1",
            "kinds": ["details"],
            "details": {"inventory": inv, "ips": [{**IPS[0], "ip": "10.9.9.9"}]},
        }
        r = admin.post("/api/agent/push", json=body, headers=ATT_AUTH)
        assert r.status_code in (409, 422), r.text
        if named == "victim-key-1":
            assert r.json()["code"] == "key_in_use"
    after = _device(admin, "VICTIM-KEY-1")
    assert after is not None
    assert (after.zabbix_host_id, after.mesh_node_id, after.primary_ip, after.state) == (
        "30001",
        v.mesh_node_id,
        v.primary_ip,
        state,
    )
    assert (after.hardware or {}).get("cpu") != "EVIL CPU"
    with _db(admin) as db:
        assert db.scalar(select(func.count()).select_from(DeviceIdentityClaim)) == 0
        kinds = set(db.scalars(select(Event.kind).where(Event.device_id == v.id)))
        assert not kinds & set(agent_details.IDENTITY_EVENTS), kinds
        assert db.scalar(select(func.count()).select_from(Device)) == devices_before


def test_a_mesh_node_of_another_device_is_left_out(admin: TestClient) -> None:
    did, _ = _agent_pc(admin)
    with _db(admin) as db:
        d = db.get(Device, did)
        d.mesh_node_id = "node//takenAAAA"
        db.commit()
    _enrollment(admin)
    inv = {**_inventory(), "mesh_node_id": "node//takenAAAA"}
    r = admin.post("/api/agent/push", json={**_details(), "details": {"inventory": inv, "ips": IPS}}, headers=NEW_AUTH)
    assert r.status_code == 200 and r.json()["details"] == "created", r.text
    new = _device(admin)
    assert new is not None and new.mesh_node_id is None
    with _db(admin) as db:
        assert db.scalar(select(func.count()).select_from(DeviceIdentityClaim)) == 0


def test_the_guard_refuses_a_claim_or_another_device(admin: TestClient) -> None:
    did, _ = _agent_pc(admin)
    with _db(admin) as db:
        guard = agent_details._guard(db, None)
        db.add(DeviceIdentityClaim(device_id=did, kind="mesh_node", claim_key="x", status="open"))
        with pytest.raises(agent_details._RefusedError):
            db.flush()
        db.rollback()
        db.get(Device, did).alias = "changed"
        with pytest.raises(agent_details._RefusedError):
            db.flush()
        db.rollback()
        from sqlalchemy import event as sa_event

        sa_event.remove(db, "before_flush", guard)


def test_a_known_device_with_another_os_family_is_left_to_the_sync(admin: TestClient) -> None:
    did, key = _agent_pc(admin)
    with _db(admin) as db:
        d = db.get(Device, did)
        d.hardware = None
        d.os = {**(d.os or {}), "family": "windows", "name": "Windows 11 Pro"}
        db.commit()
    inv = {**_inventory(key), "os": {"family": "linux", "name": "Ubuntu 24.04", "version": "24.04"}}
    r = admin.post("/api/agent/push", json={**_details(key), "details": {"inventory": inv}}, headers=AUTH)
    assert r.status_code == 200 and r.json()["details"] == "known"
    with _db(admin) as db:
        assert db.get(Device, did).hardware is None
        assert db.scalar(select(func.count()).select_from(DeviceIdentityClaim)) == 0


def test_new_pcs_from_outside_are_capped(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The outside entrance: at most OUTSIDE_NEW_PER_SOURCE new devices per address (and OUTSIDE_NEW_TOTAL in all) an
    hour; then 429 and one summarised alert. Office pushes are not counted."""
    from app.models import Alert

    monkeypatch.setattr(agent_details, "OUTSIDE_NEW_PER_SOURCE", (2, 3600.0))
    outside = {"X-Orbit-Entrance": "outside"}
    codes = []
    for i in range(4):
        secret = f"{i + 1:02x}" * 32
        key = f"OUT-PC-{i}"
        _enrollment(admin, key=key, secret=secret, hostname=f"OUT-{i}")
        r = admin.post(
            "/api/agent/push",
            json=_details(key, f"OUT-{i}"),
            headers={"Authorization": f"Orbit-Agent {secret}", **outside},
        )
        codes.append(r.status_code)
    assert codes == [200, 200, 429, 429]
    with _db(admin) as db:
        flood = db.scalars(select(Alert).where(Alert.rule == agent_details.FLOOD_RULE)).all()
        assert len(flood) == 1 and flood[0].count == 2  # one summarised entry
    assert _device(admin, "OUT-PC-2") is None
    # From the office the cap doesn't apply.
    _enrollment(admin, key="OFFICE-PC-9", secret="9f" * 32, hostname="OFFICE-9")
    r = admin.post(
        "/api/agent/push",
        json=_details("OFFICE-PC-9", "OFFICE-9"),
        headers={"Authorization": "Orbit-Agent " + "9f" * 32},
    )
    assert r.status_code == 200 and r.json()["details"] == "created"


def test_outside_failures_never_block_the_office(admin: TestClient) -> None:
    outside = {**NEW_AUTH, "X-Orbit-Entrance": "outside"}
    for _ in range(9):
        admin.post("/api/agent/push", json=_details(), headers=outside)
    assert admin.post("/api/agent/push", json=_details(), headers=outside).status_code == 429
    assert admin.post("/api/agent/push", json=_details(), headers=NEW_AUTH).status_code == 404  # the office: own bucket


def test_the_sync_binds_the_pushed_pc_by_its_key_never_by_name(admin: TestClient) -> None:
    _enrollment(admin)
    assert admin.post("/api/agent/push", json=_details(), headers=NEW_AUTH).json()["details"] == "created"
    pushed = _device(admin)
    assert pushed is not None
    w = World()
    w.add("20043", "DESKTOP-NEW42", key="")  # its Zabbix host, before the host's own inventory
    with _db(admin) as db:
        sync_hosts(db, w.client())
        n = db.scalar(select(func.count()).select_from(Device).where(func.upper(Device.hostname) == "DESKTOP-NEW42"))
        assert n == 1  # no "ZABBIX-DESKTOP-NEW42" next to it
    assert _device(admin).zabbix_host_id is None  # type: ignore[union-attr]
    w.hosts["20043"]["key"] = NEW_KEY  # the host's inventory names the key
    with _db(admin) as db:
        sync_hosts(db, w.client())
    d = _device(admin)
    assert d is not None and d.id == pushed.id and d.zabbix_host_id == "20043"
    # Another PC with the same name but another key is never bound to it.
    w2 = World()
    w2.add("20044", "DESKTOP-NEW42", key="OTHER-HW-0001")
    with _db(admin) as db:
        sync_hosts(db, w2.client())
        other = db.scalar(select(Device).where(Device.device_key == "OTHER-HW-0001"))
        assert other is not None and other.id != pushed.id
    assert _device(admin).zabbix_host_id == "20043"  # type: ignore[union-attr]


def test_details_of_a_known_device_without_inventory(admin: TestClient) -> None:
    """A device Orbit knows (its identity) that has no inventory yet gets it; one with its details is left alone."""
    did, key = _agent_pc(admin)
    with _db(admin) as db:
        d = db.get(Device, did)
        d.hardware = None
        db.commit()
    body = _details(key, "WHATEVER")
    r = admin.post("/api/agent/push", json=body, headers=AUTH)
    assert r.status_code == 200 and r.json()["details"] == "updated", r.text
    with _db(admin) as db:
        d = db.get(Device, did)
        assert d.hardware and d.hardware["cpu"] == INVENTORY["cpu"]
        assert d.zabbix_host_id != "orbit-push"
        claims = db.scalar(
            select(func.count())
            .select_from(DeviceIdentityClaim)
            .where(DeviceIdentityClaim.zabbix_host_id == agent_details.PUSH_HOST_ID)
        )
        assert claims == 0
    r = admin.post("/api/agent/push", json=body, headers=AUTH)
    assert r.json()["details"] == "known"
    wrong = {"Authorization": "Orbit-Agent " + "ef" * 32}
    assert admin.post("/api/agent/push", json=body, headers=wrong).status_code == 403


def test_details_of_a_retired_pc_wait_for_zabbix(admin: TestClient) -> None:
    did, key = _agent_pc(admin)
    with _db(admin) as db:
        d = db.get(Device, did)
        d.state = "retired"
        db.commit()
    r = admin.post("/api/agent/push", json=_details(key), headers=AUTH)
    assert r.status_code == 200 and r.json()["details"] == "waiting"
    with _db(admin) as db:
        assert db.get(Device, did).state == "retired"
    wrong = {"Authorization": "Orbit-Agent " + "ef" * 32}
    assert admin.post("/api/agent/push", json=_details(key), headers=wrong).status_code == 403


def test_details_are_rate_limited_per_pc(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_details, "DETAILS_LIMIT", (2, 3600.0))
    _enrollment(admin)
    codes = [admin.post("/api/agent/push", json=_details(), headers=NEW_AUTH).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_failed_details_checks_have_their_own_bucket(admin: TestClient) -> None:
    """A new PC asks a few times before Orbit Setup has enrolled it: those 404s never use up the bucket of its other
    pushes (or anyone else's)."""
    for _ in range(9):
        admin.post("/api/agent/push", json=_details(), headers=NEW_AUTH)
    r = admin.post("/api/agent/push", json=_details(), headers=NEW_AUTH)
    assert r.status_code == 429  # 8 failures per 10 minutes for this key
    _, key = _agent_pc(admin)
    assert admin.post("/api/agent/push", json={"device_key": key, "kinds": ["idle"]}, headers=AUTH).status_code == 200


def test_pushed_twin_rule() -> None:
    assert agent_details.PUSH_HOST_ID != "" and not agent_details.PUSH_HOST_ID.isdigit()
    host = agent_details._PushedHost("orbit-push", "PC-1", {"orbit.inventory": "{}"})
    [h] = host.host_get(selectParentTemplates=["host"])
    assert h["hostid"] == "orbit-push" and h["parentTemplates"] == []
    [it] = host.item_get(hostids=["orbit-push"])
    assert it["key_"] == "orbit.inventory" and it["hostid"] == "orbit-push" and int(it["lastclock"]) > 0
