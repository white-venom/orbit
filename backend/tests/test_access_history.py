"""T2 + T1a: a device's lifetime access history (app/access_history.py, migration 0027). Every request to join (Orbit
Setup: requested / rejoined with the install code's name, the agent and Setup versions and the address; the Zabbix
sync's first sighting of an agent without a Setup request, and a retired device's agent reporting again) and every
admin decision (approved one or several, rejected, retired, restored, purged, added) adds a row, and so does every
change Orbit makes by itself (RDP-connected PC records and scan finds: found, back, approved by the rule, merged,
retired). Rows are never deleted: not by "Delete for good" or the discovery clean-up (the device id is cleared,
hostname and key stay), not by the nightly clean-up, not by a downgrade of 0027, and there is no delete API. The
Pending list carries the newest request's code name and versions."""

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
from app import discovery, retention
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.db import BACKEND_DIR, Base, make_engine, make_sessionmaker
from app.discovery_cli import apply_purge, plan_purge
from app.models import Branch, Device, DeviceAccessHistory, InstallCode, Room
from app.rdp_clients import ClientResolver, merge_into_agents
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


def _sample_0026(url: str) -> None:
    """A database at 0026 with one of each kind of older record the backfill reads."""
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
            # id, key, host, state, room, discovered_by, created, approved
            (1, "KEY-1", "PC-1", "approved", 1, "agent", datetime(2026, 9, 30, 10), datetime(2026, 9, 30, 11)),
            (2, "KEY-2", "PC-2", "pending", None, "agent", datetime(2026, 10, 1, 10), None),
            (3, "KEY-3", "PC-3", "approved", 1, "agent", datetime(2026, 10, 2, 10), datetime(2026, 10, 2, 12)),
            (4, "SCAN-192.168.5.40", "192.168.5.40", "pending", None, "scan", datetime(2026, 10, 3, 8), None),
            (
                5,
                "RDP-BR1-PC9",
                "BR1-PC9",
                "approved",
                1,
                "rdp",
                datetime(2026, 10, 3, 8, 30),
                datetime(2026, 10, 3, 8, 30),
            ),
            (6, "KEY-6", "PC-6", "retired", None, "agent", datetime(2026, 10, 4, 9), None),
            (7, "KEY-7", "PC-7", "retired", None, "agent", datetime(2026, 10, 5, 9), datetime(2026, 10, 5, 9, 30)),
        ]
        conn.execute(
            sa.insert(devices),
            [
                {
                    "id": did,
                    "device_key": key,
                    "serial": key,
                    "hostname": host,
                    "state": state,
                    "room_id": room,
                    "type": "unknown" if by == "scan" else "rdp_client" if by == "rdp" else "pc",
                    "discovered_by": by,
                    "power_protect": False,
                    "trading_pc": False,
                    "created_at": created,
                    "approved_at": approved,
                }
                for did, key, host, state, room, by, created, approved in sample
            ],
        )
        conn.execute(
            text(
                "INSERT INTO enrollments (id, device_key, install_code_id, device_id, hostname, alias, room_id, "
                "source, consent_at, created_at, updated_at) VALUES "
                "(1, 'KEY-1', 7, 1, 'PC-1', 'Desk 1', 1, 'setup', "
                "'2026-09-30 09:58:00', '2026-09-30 09:58:00', '2026-09-30 09:58:00'),"
                "(8, 'KEY-8', 7, NULL, 'PC-8', 'Desk 8', 1, 'setup', "
                "'2026-10-06 09:00:00', '2026-10-06 09:00:00', '2026-10-06 10:00:00')"
            )
        )
        audit_log = sa.table(
            "audit_log",
            *(sa.column(n) for n in ("user_id", "username", "action", "target_type", "target_id", "ip")),
            sa.column("at", sa.DateTime),
            sa.column("detail", sa.JSON),
        )

        def entry(at: datetime, who: str, action: str, target_type: str, target: int, detail: Any) -> dict[str, Any]:
            return {
                "at": at,
                "user_id": 1,
                "username": who,
                "action": action,
                "target_type": target_type,
                "target_id": target,
                "detail": detail,
                "ip": "192.168.5.67",
            }

        orbit_setup = "Orbit Setup (code …M2)"
        conn.execute(
            sa.insert(audit_log),
            [
                entry(datetime(2026, 9, 30, 11), "admin", "device.approve", "device", 1, {"room_id": 1}),
                entry(datetime(2026, 10, 3, 9), "pankaj", "device.purge", "device", 9, {"hostname": "GONE-PC"}),
                entry(datetime(2026, 10, 4, 10), "admin", "device.retire", "device", 6, {"hostname": "PC-6"}),
                # Listed twice and with a bad id: one row.
                entry(
                    datetime(2026, 10, 5, 9, 30),
                    "admin",
                    "device.approve_bulk",
                    "device",
                    0,
                    {"approved_ids": [7, 7, "x"]},
                ),
                # Not a list: ignored, never an error.
                entry(datetime(2026, 10, 5, 9, 31), "admin", "device.approve_bulk", "device", 0, {"approved_ids": 5}),
                entry(
                    datetime(2026, 10, 5, 9, 45),
                    orbit_setup,
                    "setup.enroll",
                    "device",
                    7,
                    {"code_id": 7, "label": "Sales PCs", "device_key": "KEY-7", "state": "approved"},
                ),
                entry(datetime(2026, 10, 5, 11), "admin", "device.retire", "device", 7, {"hostname": "PC-7"}),
                # An enroll aimed at the enrollment, without device_key in it: the key comes from the enrollment.
                entry(
                    datetime(2026, 10, 6, 9),
                    orbit_setup,
                    "setup.enroll",
                    "enrollment",
                    8,
                    {"code_id": 7, "label": "Sales PCs"},
                ),
                entry(
                    datetime(2026, 10, 6, 10),
                    orbit_setup,
                    "setup.enroll",
                    "enrollment",
                    8,
                    {"code_id": 7, "label": "Sales PCs"},
                ),
                # Nothing to show anywhere: no key, no hostname.
                entry(datetime(2026, 10, 6, 11), "admin", "device.purge", "device", 99, {}),
                entry(datetime(2026, 10, 6, 12), orbit_setup, "setup.enroll", "enrollment", 999, {}),
            ],
        )
    engine.dispose()


EXPECTED_BACKFILL = [
    # event, device_id, device_key, hostname, code name, actor
    ("requested", 1, "KEY-1", "PC-1", "Sales PCs", "Orbit Setup"),  # the enrollment, with its code's name
    ("approved", 1, "KEY-1", "PC-1", None, "admin"),  # the audit log's approval (approved_at not repeated)
    ("requested", 2, "KEY-2", "PC-2", None, "Orbit agent"),  # an agent device without Setup
    ("requested", 3, "KEY-3", "PC-3", None, "Orbit agent"),
    ("approved", 3, "KEY-3", "PC-3", None, None),  # approved_at without an audit row
    ("found", 4, "SCAN-192.168.5.40", "192.168.5.40", None, "Orbit (automatic)"),  # a scan find
    ("found", 5, "RDP-BR1-PC9", "BR1-PC9", None, "Orbit (automatic)"),  # an RDP-connected PC record
    ("approved", 5, "RDP-BR1-PC9", "BR1-PC9", None, "Orbit (automatic)"),  # by the RDP placement rule
    ("purged", None, "", "GONE-PC", None, "pankaj"),
    ("requested", 6, "KEY-6", "PC-6", None, "Orbit agent"),
    ("rejected", 6, "KEY-6", "PC-6", None, "admin"),  # retired before it was ever approved
    ("approved", 7, "KEY-7", "PC-7", None, "admin"),  # once, from approve_bulk
    ("setup_rerun", 7, "KEY-7", "PC-7", "Sales PCs", "Orbit Setup"),  # Setup on an approved PC
    ("retired", 7, "KEY-7", "PC-7", None, "admin"),
    ("requested", None, "KEY-8", "PC-8", "Sales PCs", "Orbit Setup"),  # the key from the enrollment
    ("rejoined", None, "KEY-8", "PC-8", "Sales PCs", "Orbit Setup"),
]


def _history_rows(url: str) -> list[tuple[Any, ...]]:
    engine = make_engine(url)
    try:
        with engine.connect() as conn:
            return list(
                conn.execute(
                    text(
                        "SELECT event, device_id, device_key, hostname, install_code_label, actor, note, backfilled "
                        "FROM device_access_history ORDER BY at, id"
                    )
                ).all()
            )
    finally:
        engine.dispose()


def test_migration_0027_backfills_every_kind_of_older_record(tmp_path: Path) -> None:
    url = db_url_for(tmp_path, "m27.db")
    cfg = _cfg(url)
    command.upgrade(cfg, "0026")
    _sample_0026(url)
    command.upgrade(cfg, "0027")
    got = _history_rows(url)
    assert [tuple(r[:6]) for r in got] == EXPECTED_BACKFILL
    assert all(r[7] for r in got)  # every row marked backfilled
    notes = {(r[0], r[1]): r[6] for r in got}
    assert notes[("approved", 1)] == "Head office → Sales"
    assert notes[("approved", 5)] == "By the RDP placement rule"


def test_migration_0027_downgrade_keeps_the_history_and_upgrade_reuses_it(tmp_path: Path) -> None:
    url = db_url_for(tmp_path, "m27b.db")
    cfg = _cfg(url)
    command.upgrade(cfg, "0026")
    _sample_0026(url)
    command.upgrade(cfg, "0027")
    engine = make_engine(url)
    with engine.begin() as conn:  # a row written after the upgrade (can't be rebuilt from older records)
        conn.execute(
            text(
                "INSERT INTO device_access_history (at, device_id, device_key, hostname, event, agent_version, actor, "
                "backfilled) VALUES ('2026-10-13 10:00:00', 2, 'KEY-2', 'PC-2', 'approved', '0.3.2', 'admin', false)"
            )
        )
    engine.dispose()
    before = _history_rows(url)
    assert len(before) == len(EXPECTED_BACKFILL) + 1

    command.downgrade(cfg, "0026")  # a no-op for the history: the table and every row stay
    assert "device_access_history" in inspect(make_engine(url)).get_table_names()
    assert _history_rows(url) == before
    command.upgrade(cfg, "0027")  # the kept table is used as it is: no second backfill
    assert _history_rows(url) == before
    command.downgrade(cfg, "0025")  # further back and forward again: still the same rows
    command.upgrade(cfg, "head")
    assert _history_rows(url) == before

    # A kept table that is empty gets the backfill on the next upgrade.
    command.downgrade(cfg, "0026")
    engine = make_engine(url)
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM device_access_history"))
    engine.dispose()
    command.upgrade(cfg, "0027")
    assert [tuple(r[:6]) for r in _history_rows(url)] == EXPECTED_BACKFILL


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


# ---- what Orbit does by itself (RDP-connected PC records, scan finds) ------------------------------------------------


def _lab(tmp_path: Path, name: str) -> tuple[Session, Device]:
    """A fresh database with Head office → R2 and an RDP server."""
    db = make_sessionmaker(_engine(tmp_path, name))()
    ho = Branch(name="Head office", code="HO", is_head_office=True)
    db.add(ho)
    db.flush()
    db.add(Room(branch_id=ho.id, name="Sales", code="R2"))
    server = Device(device_key="KEY-SRV", serial="KEY-SRV", hostname="HO-SR-RDP01", type="rdp_server", state="approved")
    db.add(server)
    db.commit()
    return db, server


def _engine(tmp_path: Path, name: str) -> Any:
    engine = make_engine(db_url_for(tmp_path, name))
    Base.metadata.create_all(engine)
    return engine


def _events(
    db: Session, device_id: int | None = None, key: str | None = None
) -> list[tuple[str, str | None, str | None]]:
    db.expire_all()
    q = select(DeviceAccessHistory).order_by(DeviceAccessHistory.id)
    if device_id is not None:
        q = q.where(DeviceAccessHistory.device_id == device_id)
    if key is not None:
        q = q.where(DeviceAccessHistory.device_key == key)
    return [(r.event, r.actor, r.note) for r in db.scalars(q)]


def test_rdp_records_found_approved_merged_and_back(tmp_path: Path) -> None:
    db, server = _lab(tmp_path, "rdp.db")
    now = utcnow()
    resolver = ClientResolver(db, now, set())
    placed = resolver.resolve("HO-R2-ZZ99", "192.168.5.99", server)  # the naming rule finds its room
    waiting = resolver.resolve("RANDOMPC", "192.168.5.98", server)  # no rule: waits on Pending
    db.commit()
    assert placed is not None and placed.state == "approved"
    assert waiting is not None and waiting.state == "pending"
    auto = ah.AUTO_ACTOR
    assert _events(db, placed.id) == [
        ("found", auto, "Seen as an RDP client on HO-SR-RDP01"),
        ("approved", auto, "Head office → Sales (naming rule)"),
    ]
    assert _events(db, waiting.id) == [("found", auto, "Seen as an RDP client on HO-SR-RDP01")]

    # The agent arrives on that PC: the record is merged into the agent device and retired.
    agent = Device(
        device_key="KEY-AGENT", serial="KEY-AGENT", hostname="RANDOMPC", state="pending", discovered_by="agent"
    )
    db.add(agent)
    db.commit()
    assert merge_into_agents(db, utcnow()) == 1
    db.commit()
    assert _events(db, waiting.id)[-1] == ("retired", auto, "Merged into RANDOMPC (the same name)")

    # The agent device goes away; the client shows up in a session again: the record comes back.
    agent.state = "retired"
    db.commit()
    back = ClientResolver(db, utcnow(), set()).resolve("RANDOMPC", "192.168.5.98", server)
    db.commit()
    assert back is not None and back.id == waiting.id and back.state == "pending"
    assert _events(db, waiting.id)[-1] == ("rejoined", auto, "Seen again as an RDP client on HO-SR-RDP01")
    db.close()


def _find(ip: str) -> discovery.HostFind:
    return discovery.HostFind(ip=ip, ports={80}, icmp=True, sources={"probe"})


def test_scan_finds_found_retired_back_and_deleted_with_their_history_kept(tmp_path: Path) -> None:
    db = make_sessionmaker(_engine(tmp_path, "scan.db"))()
    start = utcnow() - timedelta(days=60)
    stats = discovery.RunStats(id="run-1", trigger="manual", started_at=start)
    discovery.apply_finds(db, [_find("192.168.5.40"), _find("192.168.5.41")], start, stats)
    db.commit()
    first = db.scalar(select(Device).where(Device.primary_ip == "192.168.5.40"))
    second = db.scalar(select(Device).where(Device.primary_ip == "192.168.5.41"))
    assert first is not None and second is not None
    auto = ah.AUTO_ACTOR
    assert _events(db, first.id) == [("found", auto, "Found on the network (network scan)")]

    # Not seen for a week: retired by itself.
    discovery.retire_unknowns(
        db, start + timedelta(days=8), discovery.RunStats(id="run-2", trigger="manual", started_at=start)
    )
    db.commit()
    assert _events(db, first.id)[-1] == ("retired", auto, "Not seen on the network for 7 days")
    # Seen again: back on Pending.
    later = start + timedelta(days=9)
    discovery.apply_finds(
        db, [_find("192.168.5.40")], later, discovery.RunStats(id="run-3", trigger="manual", started_at=later)
    )
    db.commit()
    assert _events(db, first.id)[-1] == ("rejoined", auto, "Found again on the network (network scan)")

    # The other one stays gone: the automatic clean-up deletes the device, never its history (no blocker).
    old = start + timedelta(days=8) + discovery.DELETE_RETIRED_AFTER + timedelta(days=1)
    gone_id = second.id
    discovery.delete_old_unknowns(db, old, discovery.RunStats(id="run-4", trigger="manual", started_at=old), [])
    db.commit()
    assert db.get(Device, gone_id) is None
    kept = _events(db, key="SCAN-192.168.5.41")
    assert [e for e, _a, _n in kept] == ["found", "retired"]
    assert all(
        r.device_id is None
        for r in db.scalars(select(DeviceAccessHistory).where(DeviceAccessHistory.device_key == "SCAN-192.168.5.41"))
    )
    db.close()


def test_the_clean_up_unlinks_only_the_devices_it_really_deleted(tmp_path: Path, monkeypatch: Any) -> None:
    """A device approved between the clean-up's choice and its delete stays, and so does the link of its history."""
    import app.discovery_cli as cli

    db = make_sessionmaker(_engine(tmp_path, "race.db"))()
    start = utcnow() - timedelta(days=60)
    discovery.apply_finds(
        db,
        [_find("192.168.5.50"), _find("192.168.5.51")],
        start,
        discovery.RunStats(id="run-1", trigger="manual", started_at=start),
    )
    db.commit()
    gone = db.scalar(select(Device).where(Device.primary_ip == "192.168.5.50"))
    kept = db.scalar(select(Device).where(Device.primary_ip == "192.168.5.51"))
    assert gone is not None and kept is not None
    gone_id, kept_id = gone.id, kept.id
    discovery.retire_unknowns(
        db, start + timedelta(days=8), discovery.RunStats(id="run-2", trigger="manual", started_at=start)
    )
    db.commit()

    real = cli._find_references

    def approve_in_between(session: Session, plan: Any) -> None:
        real(session, plan)
        session.execute(sa.update(Device).where(Device.id == kept_id).values(approved_at=utcnow()))

    monkeypatch.setattr(cli, "_find_references", approve_in_between)
    old = start + timedelta(days=8) + discovery.DELETE_RETIRED_AFTER + timedelta(days=1)
    stats = discovery.RunStats(id="run-3", trigger="manual", started_at=old)
    discovery.delete_old_unknowns(db, old, stats, [])
    db.commit()
    db.expire_all()
    assert stats.deleted == 1
    assert db.get(Device, gone_id) is None and db.get(Device, kept_id) is not None
    by_key = {
        r.device_key: r.device_id
        for r in db.scalars(select(DeviceAccessHistory).where(DeviceAccessHistory.event == "found"))
    }
    assert by_key == {"SCAN-192.168.5.50": None, "SCAN-192.168.5.51": kept_id}
    assert [e for e, _a, _n in _events(db, kept_id)] == ["found", "retired"]
    db.close()


def test_the_scan_run_purge_tool_keeps_the_history_too(tmp_path: Path) -> None:
    db = make_sessionmaker(_engine(tmp_path, "purge.db"))()
    now = utcnow()
    stats = discovery.RunStats(id="bad-run", trigger="manual", started_at=now)
    discovery.apply_finds(db, [_find("10.0.2.50")], now, stats)
    db.commit()
    plan = plan_purge(db, "bad-run", now - timedelta(minutes=1), now + timedelta(minutes=1), "given")
    assert len(plan.devices) == 1 and not plan.blockers  # the history row is no blocker
    assert apply_purge(db, plan, skip_referenced=False)[0] == 1
    assert db.scalar(select(func.count()).select_from(Device)) == 0
    assert [(e, a) for e, a, _n in _events(db, key="SCAN-10.0.2.50")] == [("found", ah.AUTO_ACTOR)]
    db.close()


# ---- whose rows a device page shows ----------------------------------------------------------------------------------


def test_rows_by_id_and_by_stable_key_only_after_the_device_is_gone(admin: TestClient) -> None:
    did = pending_agent(admin, "PC-KEYS", "KEY-KEYS")
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        other = Device(device_key="KEY-OTHER", serial="KEY-OTHER", hostname="PC-OTHER", state="approved")
        db.add(other)
        db.flush()
        # Another live device's row with this key (an old key moved by an identity decision): not this device's.
        ah.record(db, "approved", device=other, device_key="KEY-KEYS", actor="admin")
        # A row from before a purge (no device id any more) with this key: this device's past.
        ah.record(db, "retired", device_key="KEY-KEYS", hostname="PC-KEYS-OLD", actor="admin")
        # Reused keys never match that way: an old record of the same address or client name.
        ah.record(db, "found", device_key="SCAN-192.168.5.77", hostname="192.168.5.77", actor=ah.AUTO_ACTOR)
        scan = Device(
            device_key="SCAN-192.168.5.77",
            serial="SCAN-192.168.5.77",
            hostname="192.168.5.77",
            state="pending",
            discovered_by="scan",
            type="unknown",
        )
        db.add(scan)
        db.commit()
        scan_id = scan.id
    items = history(admin, did)
    assert [(x["event"], x["hostname"]) for x in items] == [("retired", "PC-KEYS-OLD")]
    assert history(admin, scan_id) == []


def test_who_did_it_is_shown_to_viewers_the_address_only_with_the_audit_right(admin: TestClient) -> None:
    did = pending_agent(admin)
    assert admin.post(f"/api/devices/{did}/approve", json={"room_id": room_id(admin, "HO", "R2")}).status_code == 200
    (mine,) = history(admin, did)
    assert mine["actor"] == "admin" and mine["source_ip"]
    viewer = staff_client(admin, "viewer2", ["devices.view"], {"all": True, "branch_ids": [], "room_ids": []})
    (theirs,) = viewer.get(f"/api/devices/{did}/access-history").json()["items"]
    assert theirs["actor"] == "admin" and theirs["source_ip"] is None
    auditor = staff_client(
        admin, "auditor", ["devices.view", "audit.view"], {"all": True, "branch_ids": [], "room_ids": []}
    )
    assert auditor.get(f"/api/devices/{did}/access-history").json()["items"][0]["source_ip"] == mine["source_ip"]


def test_total_counts_every_row_past_the_first_500(admin: TestClient) -> None:
    did = pending_agent(admin)
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.get(Device, did)
        for i in range(503):
            ah.record(db, "found", device=d, actor=ah.AUTO_ACTOR, at=utcnow() - timedelta(minutes=i))
        db.commit()
    body = admin.get(f"/api/devices/{did}/access-history").json()
    assert len(body["items"]) == 500 and body["total"] == 503


# ---- the Zabbix sync and Orbit Setup ---------------------------------------------------------------------------------


def test_a_request_is_recorded_when_the_real_key_arrives_after_an_early_approval(tmp_path: Path) -> None:
    db = _db(tmp_path)
    created = utcnow() - timedelta(hours=1)
    d = Device(
        device_key="ZABBIX-HO-R1-PC07",
        serial="ZABBIX-HO-R1-PC07",
        hostname="HO-R1-PC07",
        state="approved",
        discovered_by="agent",
        zabbix_host_id="A",
        created_at=created,
    )
    db.add(d)
    db.flush()
    ah.record(db, "approved", device=d, actor="admin")  # approved before its inventory came
    db.commit()
    w = World()
    w.add("A", "HO-R1-PC07", key="KEY-REAL-07")
    w.sync(db)
    db.expire_all()
    rows_ = list(
        db.scalars(
            select(DeviceAccessHistory).where(DeviceAccessHistory.device_id == d.id).order_by(DeviceAccessHistory.at)
        )
    )
    assert [r.event for r in rows_] == ["requested", "approved"]  # the request dates from the first sighting
    assert rows_[0].device_key == "KEY-REAL-07"
    w.sync(db)  # once only
    assert (
        db.scalar(select(func.count()).select_from(DeviceAccessHistory).where(DeviceAccessHistory.event == "requested"))
        == 1
    )
    db.close()


def test_setup_on_an_approved_pc_is_a_rerun_not_a_request(c: TestClient) -> None:  # noqa: F811
    put_zip(c)
    did = pending_agent(c, "DESKTOP-NEW01", "SETUP-KEY-0001")
    assert c.post(f"/api/devices/{did}/approve", json={"room_id": room_id(c, "HO", "R2")}).status_code == 200
    made = make_code(c)
    r = enroll(c, enroll_body(made["code"], room_id(c, "HO", "R2"), branch_id(c, "HO")))
    assert r.status_code == 200 and r.json()["state"] == "approved", r.text
    assert [x["event"] for x in history(c, did)] == ["setup_rerun", "approved"]
