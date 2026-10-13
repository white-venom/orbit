"""T2 + T1a: a device's lifetime access history (app/access_history.py, migration 0027). Every request to join (Orbit
Setup: requested / rejoined with the install code's name, the agent and Setup versions and the address; the Zabbix
sync's first sighting of an agent without a Setup request, and a retired device's agent reporting again) and every
admin decision (approved one or several, rejected, retired, restored, purged, added) adds a row. Rows are never
deleted: not by "Delete for good" (the device id is cleared, hostname and key stay), not by the nightly clean-up,
and there is no delete API. The Pending list carries the newest request's code name and versions."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from alembic.config import Config
from conftest import branch_id, db_url_for, room_id, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import func, inspect, select, text
from sqlalchemy.orm import Session
from test_identity_conflict import World
from test_setup import AGENT, c, enroll, enroll_body, ident, make_code, put_zip, s_settings  # noqa: F401

from alembic import command
from app import access_history as ah
from app import retention
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.db import BACKEND_DIR, Base, make_engine, make_sessionmaker
from app.models import Device, DeviceAccessHistory, InstallCode
from app.timeutil import utcnow


def rows(client: TestClient, key: str | None = None) -> list[DeviceAccessHistory]:
    with client.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        q = select(DeviceAccessHistory).order_by(DeviceAccessHistory.id)
        if key is not None:
            q = q.where(DeviceAccessHistory.device_key == key)
        out = list(db.scalars(q))
        for r in out:
            db.expunge(r)
        return out


def device_by_name(client: TestClient, hostname: str) -> Device:
    with client.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.scalar(select(Device).where(Device.hostname == hostname).order_by(Device.id.desc()))
        assert d is not None, hostname
        db.expunge(d)
        return d


def history(client: TestClient, device_id: int) -> list[dict[str, Any]]:
    r = client.get(f"/api/devices/{device_id}/access-history")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == len(body["items"])
    return body["items"]  # type: ignore[no-any-return]


def step_up(client: TestClient) -> None:
    assert client.post("/api/auth/step-up", json={"password": DEV_ADMIN_PASSWORD}).status_code == 200


def pending_agent(client: TestClient, name: str = "PC-HIST-01", key: str = "KEY-HIST-01") -> int:
    with client.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = Device(
            device_key=key, serial=key, hostname=name, state="pending", discovered_by="agent", agent_version="0.3.1"
        )
        db.add(d)
        db.commit()
        return d.id


# ---- Orbit Setup -----------------------------------------------------------------------------------------------------


def test_setup_enroll_records_requested_then_rejoined_with_code_name_and_versions(c: TestClient) -> None:  # noqa: F811
    put_zip(c)
    made = make_code(c, label="Sales PCs")
    room, branch = room_id(c, "HO", "R2"), branch_id(c, "HO")
    body = enroll_body(made["code"], room, branch, agent_version="0.3.2", setup_version="0.4.0")
    r = enroll(c, body)
    assert r.status_code == 200, r.text
    first = rows(c, "SETUP-KEY-0001")
    assert [x.event for x in first] == ["requested"]
    row = first[0]
    assert (row.install_code_id, row.install_code_label) == (made["id"], "Sales PCs")
    assert (row.agent_version, row.setup_version, row.actor) == ("0.3.2", "0.4.0", "Orbit Setup")
    assert row.hostname == "DESKTOP-NEW01" and row.device_id is None  # Orbit hasn't seen its agent yet
    assert row.source_ip and row.note and "→" in row.note and row.backfilled is False
    # The code itself is never kept: not its text, not its normalized form.
    normalized = made["code"].replace("-", "")
    for value in (row.install_code_label, row.note, row.actor):
        assert made["code"] not in (value or "") and normalized not in (value or "")

    # Setup again on the same PC: "rejoined"; the version from the User-Agent when the body has none.
    again = enroll_body(made["code"], room, branch)
    r = c.post("/api/setup/enroll", json=again, headers={**AGENT, "User-Agent": "OrbitSetup/0.4.1"})
    assert r.status_code == 200, r.text
    later = rows(c, "SETUP-KEY-0001")
    assert [x.event for x in later] == ["requested", "rejoined"]
    assert (later[1].setup_version, later[1].agent_version, later[1].install_code_label) == ("0.4.1", None, "Sales PCs")


def test_setup_enroll_ignores_values_that_are_not_versions(c: TestClient) -> None:  # noqa: F811
    put_zip(c)
    made = make_code(c)
    body = enroll_body(
        made["code"], room_id(c, "HO", "R2"), branch_id(c, "HO"), agent_version="<script>", setup_version="x"
    )
    r = c.post("/api/setup/enroll", json=body, headers={**AGENT, "User-Agent": "Mozilla/5.0"})
    assert r.status_code == 200, r.text
    (row,) = rows(c, "SETUP-KEY-0001")
    assert (row.agent_version, row.setup_version) == (None, None)


def test_setup_enroll_for_a_known_pending_pc_links_it_and_takes_its_agent_version(c: TestClient) -> None:  # noqa: F811
    put_zip(c)
    did = pending_agent(c, "DESKTOP-NEW01", "SETUP-KEY-0001")
    made = make_code(c, label="Lab")
    r = enroll(c, enroll_body(made["code"], room_id(c, "HO", "R2"), branch_id(c, "HO")))
    assert r.status_code == 200 and r.json()["state"] == "pending", r.text
    (row,) = rows(c, "SETUP-KEY-0001")
    assert (row.event, row.device_id, row.agent_version) == ("requested", did, "0.3.1")

    # The Pending list shows the code's name and the versions of the newest request.
    item = next(x for x in c.get("/api/devices/pending").json()["items"] if x["id"] == did)
    assert (item["request_code"], item["request_agent_version"], item["request_setup_version"]) == (
        "Lab",
        "0.3.1",
        None,
    )


def test_pending_without_a_request_row_falls_back_to_the_device_version(c: TestClient) -> None:  # noqa: F811
    did = pending_agent(c)
    item = next(x for x in c.get("/api/devices/pending").json()["items"] if x["id"] == did)
    assert (item["request_code"], item["request_agent_version"]) == (None, "0.3.1")


# ---- the Zabbix sync -------------------------------------------------------------------------------------------------


def _db(tmp_path: Path) -> Session:
    engine = make_engine(db_url_for(tmp_path, "hist-sync.db"))
    Base.metadata.create_all(engine)
    return make_sessionmaker(engine)()


def test_sync_first_sighting_and_a_retired_agent_reporting_again(tmp_path: Path) -> None:
    db = _db(tmp_path)
    w = World()
    w.add("A", "HO-R1-PC05", key="KEY-SYNC-1", ip="192.168.5.10", version="0.3.1")
    w.sync(db)
    w.sync(db)  # a second sync adds nothing
    found = list(db.scalars(select(DeviceAccessHistory)))
    assert [(r.event, r.actor, r.agent_version, r.source_ip) for r in found] == [
        ("requested", "Orbit agent", "0.3.1", "192.168.5.10")
    ]
    d = db.scalar(select(Device).where(Device.device_key == "KEY-SYNC-1"))
    assert d is not None and found[0].device_id == d.id

    # Retired; its agent was quiet, then reports again: back on Pending, "rejoined".
    d.state, d.retired_at, d.last_seen_at = "retired", utcnow(), utcnow() - timedelta(hours=2)
    db.commit()
    w.sync(db)
    db.expire_all()
    assert [r.event for r in db.scalars(select(DeviceAccessHistory).order_by(DeviceAccessHistory.id))] == [
        "requested",
        "rejoined",
    ]
    db.close()


def test_sync_adds_no_request_for_a_pc_that_came_through_orbit_setup(tmp_path: Path) -> None:
    from app.models import Enrollment

    db = _db(tmp_path)
    db.add(Enrollment(device_key="KEY-SYNC-2", hostname="HO-R1-PC06", alias="Desk 6"))
    db.commit()
    w = World()
    w.add("A", "HO-R1-PC06", key="KEY-SYNC-2")
    w.sync(db)
    assert db.scalar(select(func.count()).select_from(DeviceAccessHistory)) == 0
    db.close()


# ---- the dashboard ---------------------------------------------------------------------------------------------------


def test_admin_actions_are_recorded_with_who_did_them(admin: TestClient) -> None:
    room = room_id(admin, "HO", "R2")
    one, two, three = (
        pending_agent(admin, "PC-A", "KEY-A"),
        pending_agent(admin, "PC-B", "KEY-B"),
        pending_agent(admin, "PC-C", "KEY-C"),
    )
    assert admin.post(f"/api/devices/{one}/approve", json={"room_id": room}).status_code == 200
    r = admin.post("/api/devices/approve-bulk", json={"ids": [two], "room_id": room})
    assert r.status_code == 200 and r.json()["approved"] == 1
    assert admin.delete(f"/api/devices/{three}").status_code == 204  # still waiting: turned down
    assert admin.delete(f"/api/devices/{one}").status_code == 204  # approved: retired

    a, b, cc = history(admin, one), history(admin, two), history(admin, three)
    assert [x["event"] for x in a] == ["retired", "approved"]  # newest first
    assert a[1]["actor"] == "admin" and a[1]["note"] and a[1]["source_ip"] is not None
    assert [x["event"] for x in b] == ["approved"] and b[0]["actor"] == "admin"
    assert [x["event"] for x in cc] == ["rejected"]


def test_ignore_and_restore_of_a_scan_device(admin: TestClient) -> None:
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = Device(
            device_key="SCAN-aa",
            serial="SCAN-aa",
            hostname="192.168.5.201",
            state="pending",
            discovered_by="scan",
            type="unknown",
        )
        db.add(d)
        db.commit()
        did = d.id
    assert admin.post(f"/api/devices/{did}/ignore").status_code == 200
    assert admin.post(f"/api/devices/{did}/restore").status_code == 200
    assert [x["event"] for x in history(admin, did)] == ["restored", "rejected"]


def test_purge_keeps_the_history_and_a_returning_pc_sees_it(admin: TestClient) -> None:
    did = pending_agent(admin, "OLD-PC", "KEY-OLD")
    assert admin.post(f"/api/devices/{did}/approve", json={"room_id": room_id(admin, "HO", "R2")}).status_code == 200
    assert admin.delete(f"/api/devices/{did}").status_code == 204
    step_up(admin)
    assert admin.post(f"/api/devices/{did}/purge", json={"confirm_hostname": "OLD-PC"}).status_code == 200

    kept = rows(admin, "KEY-OLD")
    assert [r.event for r in kept] == ["approved", "retired", "purged"]
    assert all(r.device_id is None and r.hostname == "OLD-PC" for r in kept)

    # The same PC joins again (a new device row with the same key): its page shows the whole past.
    new_id = pending_agent(admin, "OLD-PC", "KEY-OLD")
    assert [x["event"] for x in history(admin, new_id)] == ["purged", "retired", "approved"]


def test_retention_never_removes_history(admin: TestClient) -> None:
    did = pending_agent(admin)
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        old = utcnow() - timedelta(days=3650 * 2)
        ah.record(db, "requested", device=db.get(Device, did), at=old, actor="Orbit agent")
        db.commit()
        before = db.scalar(select(func.count()).select_from(DeviceAccessHistory))
        assert before and before >= 1
        res = retention.prune(db, utcnow() + timedelta(days=3650 * 3))
        assert res.total > 0  # the clean-up did run (the demo's old logons, events ... went)
        assert db.scalar(select(func.count()).select_from(DeviceAccessHistory)) == before
        assert db.scalar(select(DeviceAccessHistory.id).where(DeviceAccessHistory.at < utcnow() - timedelta(days=3650)))


def test_no_delete_api_and_scope(admin: TestClient) -> None:
    did = pending_agent(admin)
    assert admin.post(f"/api/devices/{did}/approve", json={"room_id": room_id(admin, "HO", "R2")}).status_code == 200
    assert admin.delete(f"/api/devices/{did}/access-history").status_code == 405
    assert len(history(admin, did)) == 1
    # Someone who can't see the device gets 404; someone who can, reads it.
    br1 = branch_id(admin, "BR1")
    outsider = staff_client(admin, "outsider", ["devices.view"], {"all": False, "branch_ids": [br1], "room_ids": []})
    assert outsider.get(f"/api/devices/{did}/access-history").status_code == 404
    viewer = staff_client(admin, "viewer", ["devices.view"], {"all": True, "branch_ids": [], "room_ids": []})
    assert [x["event"] for x in viewer.get(f"/api/devices/{did}/access-history").json()["items"]] == ["approved"]


def test_demo_data_has_history(admin: TestClient) -> None:
    d = device_by_name(admin, "HO-R2-PC03")
    events = [x["event"] for x in history(admin, d.id)]
    assert events == ["approved", "requested"]


# ---- migration 0027 --------------------------------------------------------------------------------------------------


def _cfg(url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    cfg.attributes["configure_logger"] = False
    return cfg


def test_migration_0027_backfills_and_goes_back(tmp_path: Path) -> None:
    url = db_url_for(tmp_path, "m27.db")
    cfg = _cfg(url)
    command.upgrade(cfg, "0026")
    engine = make_engine(url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO branches (id, name, code, is_head_office, created_at) "
                "VALUES (1, 'Head office', 'HO', true, '2026-09-01 10:00:00')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO rooms (id, branch_id, name, code, kind, created_at) "
                "VALUES (1, 1, 'Sales', 'R2', 'office', '2026-09-01 10:00:00')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO install_codes (id, code_hash, hint, label, max_uses, uses, downloads, expires_at, "
                "revoked, created_by, created_at) VALUES (7, 'h7', 'M2', 'Sales PCs', 5, 1, 0, "
                "'2026-12-01 10:00:00', false, 'admin', '2026-09-30 09:00:00')"
            )
        )
        devices = sa.table(
            "devices",
            *(sa.column(n) for n in ("id", "device_key", "serial", "hostname", "state", "room_id", "type")),
            *(sa.column(n) for n in ("discovered_by", "power_protect", "trading_pc")),
            sa.column("created_at", sa.DateTime),
            sa.column("approved_at", sa.DateTime),
        )
        sample = [
            (1, "approved", 1, datetime(2026, 9, 30, 10), datetime(2026, 9, 30, 11)),
            (2, "pending", None, datetime(2026, 10, 1, 10), None),
            (3, "approved", 1, datetime(2026, 10, 2, 10), datetime(2026, 10, 2, 12)),
        ]
        conn.execute(
            sa.insert(devices),
            [
                {
                    "id": did,
                    "device_key": f"KEY-{did}",
                    "serial": f"KEY-{did}",
                    "hostname": f"PC-{did}",
                    "state": state,
                    "room_id": room,
                    "type": "pc",
                    "discovered_by": "agent",
                    "power_protect": False,
                    "trading_pc": False,
                    "created_at": created,
                    "approved_at": approved,
                }
                for did, state, room, created, approved in sample
            ],
        )
        conn.execute(
            text(
                "INSERT INTO enrollments (device_key, install_code_id, device_id, hostname, alias, room_id, source, "
                "consent_at, created_at, updated_at) VALUES ('KEY-1', 7, 1, 'PC-1', 'Desk 1', 1, 'setup', "
                "'2026-09-30 09:58:00', '2026-09-30 09:58:00', '2026-09-30 09:58:00')"
            )
        )
        audit_log = sa.table(
            "audit_log",
            *(sa.column(n) for n in ("user_id", "username", "action", "target_type", "target_id", "ip")),
            sa.column("at", sa.DateTime),
            sa.column("detail", sa.JSON),
        )
        conn.execute(
            sa.insert(audit_log),
            [
                {
                    "at": datetime(2026, 9, 30, 11),
                    "user_id": 1,
                    "username": "admin",
                    "action": "device.approve",
                    "target_type": "device",
                    "target_id": 1,
                    "detail": {"room_id": 1},
                    "ip": "192.168.5.67",
                },
                {
                    "at": datetime(2026, 10, 3, 9),
                    "user_id": 1,
                    "username": "pankaj",
                    "action": "device.purge",
                    "target_type": "device",
                    "target_id": 9,
                    "detail": {"hostname": "GONE-PC"},
                    "ip": "192.168.5.68",
                },
            ],
        )
    engine.dispose()

    command.upgrade(cfg, "0027")
    assert "device_access_history" in inspect(make_engine(url)).get_table_names()
    engine = make_engine(url)
    with engine.connect() as conn:
        got = conn.execute(
            text(
                "SELECT event, device_id, device_key, hostname, install_code_label, actor, note, backfilled "
                "FROM device_access_history ORDER BY at, id"
            )
        ).all()
    engine.dispose()
    simple = [(r[0], r[1], r[2], r[3], r[4], r[5], r[7]) for r in got]
    assert simple == [
        ("requested", 1, "KEY-1", "PC-1", "Sales PCs", "Orbit Setup", True),  # the enrollment, with its code's name
        ("approved", 1, "KEY-1", "PC-1", None, "admin", True),  # the audit log's approval (approved_at not repeated)
        ("requested", 2, "KEY-2", "PC-2", None, "Orbit agent", True),  # an agent device without Setup
        ("requested", 3, "KEY-3", "PC-3", None, "Orbit agent", True),
        ("approved", 3, "KEY-3", "PC-3", None, None, True),  # approved_at without an audit row
        ("purged", None, "", "GONE-PC", None, "pankaj", True),
    ]
    assert got[1][6] == "Head office → Sales"

    command.downgrade(cfg, "0026")
    assert "device_access_history" not in inspect(make_engine(url)).get_table_names()
    engine = make_engine(url)
    with engine.connect() as conn:  # the records it was made from stay
        assert conn.execute(text("SELECT count(*) FROM enrollments")).scalar_one() == 1
        assert conn.execute(text("SELECT count(*) FROM audit_log")).scalar_one() == 2
    engine.dispose()
    command.upgrade(cfg, "head")
    assert "device_access_history" in inspect(make_engine(url)).get_table_names()


def test_install_code_is_never_exposed_in_the_api(c: TestClient) -> None:  # noqa: F811
    put_zip(c)
    made = make_code(c, label="Front office")
    did = pending_agent(c, "DESKTOP-NEW01", "SETUP-KEY-0001")
    assert (
        enroll(c, enroll_body(made["code"], room_id(c, "HO", "R2"), branch_id(c, "HO")), ident(0xA1)).status_code == 200
    )
    raw = c.get(f"/api/devices/{did}/access-history").text
    assert made["code"] not in raw and made["code"].replace("-", "") not in raw and "Front office" in raw
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert db.get(InstallCode, made["id"]) is not None
