"""Linux follow-ups: disk-health wording per OS, SSH logons are not Remote Desktop, Linux devices never become RDP
hosts, the Agent updates page lists Linux devices apart, and the session helper version note (agent 0.3.0)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import disk_health as dh
from app import linux, logons, power
from app.device_users import HELPER_NOTE, helper_note
from app.live import session_hosts
from app.models import Branch, Device, Room
from app.providers.base import LiveSession, LiveUser
from app.providers.zabbix import map_logons, map_users
from app.timeutil import utcnow

LINUX_OS = {"family": "linux", "name": "Ubuntu 24.04.1 LTS", "version": "24.04", "kernel": "6.8.0-45-generic"}


def add_device(c: TestClient, hostname: str, *, os_: dict[str, Any], agent_version: str, dtype: str = "server") -> int:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        room = db.scalar(
            select(Room).join(Branch, Branch.id == Room.branch_id).where(Branch.code == "HO", Room.code == "SR")
        )
        assert room is not None
        d = Device(
            device_key=f"T-{hostname}",
            serial=f"T-{hostname}",
            hostname=hostname,
            type=dtype,
            state="approved",
            room_id=room.id,
            discovered_by="agent",
            primary_ip="192.168.5.160",
            agent_version=agent_version,
            os=os_,
            approved_at=utcnow(),
            last_seen_at=utcnow(),
        )
        db.add(d)
        db.commit()
        return int(d.id)


# ---- 1. disk health: "SMART reports ..." on Linux, Windows unchanged ------------------------------------------------


def test_disk_reasons_name_who_judged_the_disk() -> None:
    disk = {"health": "unhealthy", "operational_status": "Predictive Failure", "predict_failure": True}
    state, reasons = dh.disk_state(disk)
    assert state == "critical"
    assert reasons[0] == "Windows reports this disk as unhealthy"
    assert "Windows reports the disk as Predictive Failure" in reasons
    state, reasons = dh.disk_state(disk, "linux")
    assert state == "critical" and not any("Windows" in r for r in reasons)
    assert reasons[0] == "SMART reports this disk as unhealthy"
    hw = {"physical_disks": [disk]}
    assert dh.device_reasons(hw, "linux")[0] == "SMART reports this disk as unhealthy"
    assert dh.disk_reports(hw)[0]["reasons"][0].startswith("Windows reports")


# ---- 2. SSH logons ------------------------------------------------------------------------------------------------


def test_ssh_logons_are_stored_apart_from_remote_desktop() -> None:
    raw = json.dumps(
        [
            {
                "at": "2026-10-04T08:00:00Z",
                "event": "logon",
                "user": "sujeet",
                "logon_type": 10,
                "method": "ssh",
                "source_ip": "192.168.5.68",
                "logon_id": "0x4d2",
            },
            {
                "at": "2026-10-04T08:00:05Z",
                "event": "failed",
                "user": "root",
                "logon_type": 10,
                "method": "ssh",
                "source_ip": "192.168.5.99",
            },
            {"at": "2026-10-04T08:01:00Z", "event": "logon", "user": "x", "logon_type": 10, "method": "remote_desktop"},
            {"at": "2026-10-04T08:02:00Z", "event": "logon", "user": "pankaj", "logon_type": 10},  # Windows
        ]
    )
    types = [e.logon_type for e in map_logons(raw)]
    assert types == [linux.SSH_LOGON_TYPE, linux.SSH_LOGON_TYPE, 10, 10]
    assert logons.logon_type_label(linux.SSH_LOGON_TYPE) == "Remote (SSH)"
    assert logons.logon_type_label(10) == "Remote Desktop"


def test_quick_ssh_command_is_not_an_rdp_reconnect(admin: TestClient) -> None:
    dev = add_device(admin, "ops-ubuntu-09", os_=LINUX_OS, agent_version="0.1.0")
    at = datetime(2026, 10, 4, 8, 0, tzinfo=UTC)
    raw = json.dumps(
        [
            {
                "at": at.isoformat().replace("+00:00", "Z"),
                "event": "logon",
                "user": "sujeet",
                "logon_type": 10,
                "method": "ssh",
                "source_ip": "192.168.5.68",
                "logon_id": "0x4d2",
            },
            {
                "at": (at + timedelta(seconds=1)).isoformat().replace("+00:00", "Z"),
                "event": "logoff",
                "user": "sujeet",
                "logon_type": 10,
                "method": "ssh",
                "source_ip": "192.168.5.68",
                "logon_id": "0x4d2",
            },
        ]
    )
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert logons.store_logons(db, dev, map_logons(raw)) == 2
        db.commit()
    r = admin.get("/api/logons", params={"device_id": dev})
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    # An RDP check logon would hide its logoff and read "Reconnected"; an `ssh host command` is a real logon + logoff.
    assert [(i["event"], i["logon_type_label"], i["reconnect"]) for i in items] == [
        ("logoff", "Remote (SSH)", False),
        ("logon", "Remote (SSH)", False),
    ]
    assert items[1]["logon_type"] == linux.SSH_LOGON_TYPE


# ---- 2. Linux devices are never RDP hosts -------------------------------------------------------------------------


def test_linux_devices_never_become_rdp_hosts() -> None:
    lnx = Device(id=1, hostname="ops-ubuntu-01", type="server", state="approved", discovered_by="agent", os=LINUX_OS)
    win = Device(
        id=2,
        hostname="HO-SRV-01",
        type="server",
        state="approved",
        discovered_by="agent",
        os={"name": "Microsoft Windows Server 2022 Standard"},
    )
    ssh = LiveSession(session_id=3, username="sujeet", state="active", logon_at=utcnow(), client_name="192.168.5.68")
    hosts = session_hosts([lnx, win], {1: [ssh], 2: [ssh]}, {})
    assert [d.hostname for d, _ in hosts] == ["HO-SRV-01"]


def test_power_guard_says_ssh_for_linux() -> None:
    p = power.Presence(count=1, remote=1, users=["sujeet"], remote_from="192.168.5.68")
    lnx = Device(type="server", os=LINUX_OS)
    win = Device(type="server", os={"name": "Microsoft Windows Server 2022 Standard"})
    assert power.busy_reason(lnx, p) == "1 user is logged in (SSH from 192.168.5.68)"
    assert power.busy_reason(win, p) == "1 user is logged in (Remote Desktop from 192.168.5.68)"


# ---- 3. Agent updates: Linux devices apart --------------------------------------------------------------------------


def test_agent_updates_page_lists_linux_devices_apart(admin: TestClient) -> None:
    dev = add_device(admin, "ops-ubuntu-02", os_=LINUX_OS, agent_version="0.1.0")
    page = admin.get("/api/agent-updates").json()
    assert dev not in [d["device_id"] for d in page["devices"]]
    rows = {d["device_id"]: d for d in page["linux_devices"]}
    assert rows[dev]["current_version"] == "0.1.0" and rows[dev]["hostname"] == "ops-ubuntu-02"
    assert rows[dev]["newer_installer"] is None  # no Linux installer on the test server
    assert page["linux_installer_version"] is None


# ---- 4. Session helper version ------------------------------------------------------------------------------------


def _users(**extra: Any) -> str:
    u = {"session_id": 3, "username": "pankaj", "state": "active", "logon_at": "2026-10-05T03:00:00Z", **extra}
    return json.dumps({"v": 1, "collected_at": "2026-10-05T08:00:00Z", "users": [u]})


def test_helper_version_is_read_with_get() -> None:
    old = map_users(_users())
    assert old is not None and old.users[0].helper_version is None and old.users[0].helper_reported is False
    new = map_users(_users(helper_version="0.3.0"))
    assert new is not None and new.users[0].helper_version == "0.3.0" and new.users[0].helper_reported is True
    none = map_users(_users(helper_version=None))
    assert none is not None and none.users[0].helper_version is None and none.users[0].helper_reported is True


def test_helper_note_rules() -> None:
    now = datetime(2026, 10, 5, 8, 0, tzinfo=UTC)
    long_ago = now - timedelta(hours=5)

    def user(**kw: Any) -> LiveUser:
        return LiveUser(session_id=3, username="pankaj", state="active", logon_at=long_ago, **kw)

    assert helper_note(user(), "0.3.1", now) is None  # an older agent says nothing
    assert helper_note(user(helper_reported=True, helper_version="0.3.1"), "0.3.1", now) is None
    assert helper_note(user(helper_reported=True, helper_version="0.3.0"), "0.3.1", now) == HELPER_NOTE
    assert helper_note(user(helper_reported=True), "0.3.0", now) == HELPER_NOTE  # missing
    fresh = LiveUser(session_id=4, username="new", state="active", logon_at=now - timedelta(minutes=1))
    fresh.helper_reported = True
    assert helper_note(fresh, "0.3.0", now) is None  # just signed in: the helper writes within a minute
