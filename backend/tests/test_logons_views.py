"""Login history as the list shows it: no self "source", sources named by known devices, linked-logon duplicates
collapsed, RDP reconnects shown once (live audit 2026-09-28)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from conftest import login, make_settings
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import make_sessionmaker
from app.main import create_app
from app.models import Device, LogonEvent

AT = datetime(2030, 3, 2, 5, 0, tzinfo=UTC)


def _row(device_id: int, at: datetime, event: str, user: str, **kw: Any) -> LogonEvent:
    return LogonEvent(device_id=device_id, at=at, event=event, username=user, logon_id=kw.pop("logon_id", ""), **kw)


def test_logon_sources_duplicates_and_reconnects(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path))
    with TestClient(app, base_url="http://testserver") as c:
        assert login(c).status_code == 200
        factory = make_sessionmaker(app.state.engine)
        with factory() as db:
            host = db.scalar(select(Device).where(Device.hostname == "HO-R1-PC05"))
            client = db.scalar(select(Device).where(Device.hostname == "HO-R3-PC02"))
            assert host is not None and client is not None and client.primary_ip
            h, name, ip = host.id, host.hostname, client.primary_ip
            db.add_all(
                [
                    # RDP logon: WorkstationName is the host itself, the IP is the client PC's.
                    _row(h, AT, "logon", "sujeet", logon_type=10, source_ip=ip, source_host=name, logon_id="0x1"),
                    # Reconnect 2 h later: a check logon that is logged off in the same second.
                    _row(h, AT + timedelta(hours=2), "logon", "sujeet", logon_type=10, source_ip=ip, logon_id="0x2"),
                    _row(h, AT + timedelta(hours=2, seconds=1), "logoff", "sujeet", logon_type=10, logon_id="0x2"),
                    # An administrator's console logon: two linked logon sessions in the same second.
                    _row(h, AT + timedelta(hours=3), "logon", "bsm", logon_type=2, source_host=name, logon_id="0xa"),
                    _row(h, AT + timedelta(hours=3), "logon", "bsm", logon_type=2, source_host=name, logon_id="0xb"),
                    _row(h, AT + timedelta(hours=4), "logoff", "bsm", logon_type=2, logon_id="0xa"),
                    _row(h, AT + timedelta(hours=4), "logoff", "bsm", logon_type=2, logon_id="0xb"),
                    # A real RDP session that lasted 8 hours: its logoff stays.
                    _row(h, AT + timedelta(hours=9), "logoff", "sujeet", logon_type=10, logon_id="0x1"),
                    # From an address Orbit doesn't know.
                    _row(h, AT + timedelta(hours=5), "logon", "pankaj", logon_type=7, source_ip="10.99.1.5"),
                ]
            )
            db.commit()

        body = c.get(f"/api/logons?device_id={h}&from=2030-03-01T00:00:00Z&limit=500").json()
        rows = body["items"]
        assert body["total"] == len(rows) == 6  # 9 stored: 2 duplicates and 1 reconnect check logoff hidden
        by = {(r["at"], r["event"], r["username"]): r for r in rows}

        first = by[("2030-03-02T05:00:00Z", "logon", "sujeet")]
        # The host's own name is not a source; the client IP names the client PC.
        assert first["source_host"] == "HO-R3-PC02" and first["source_device_id"] == client.id
        assert first["source_ip"] == ip and first["reconnect"] is False

        again = by[("2030-03-02T07:00:00Z", "logon", "sujeet")]
        assert again["reconnect"] is True and again["source_device_id"] == client.id
        assert ("2030-03-02T07:00:01Z", "logoff", "sujeet") not in by  # the check logoff is not a real logoff
        assert ("2030-03-02T14:00:00Z", "logoff", "sujeet") in by  # the 8-hour session's logoff is

        console = by[("2030-03-02T08:00:00Z", "logon", "bsm")]
        assert console["source_host"] is None and console["source_ip"] is None and console["reconnect"] is False
        assert [r["event"] for r in rows if r["username"] == "bsm"].count("logoff") == 1

        unknown = by[("2030-03-02T10:00:00Z", "logon", "pankaj")]
        assert unknown["source_host"] is None and unknown["source_ip"] == "10.99.1.5"
        assert unknown["source_device_id"] is None

        # Paging stays consistent with the hidden rows.
        page = c.get(f"/api/logons?device_id={h}&from=2030-03-01T00:00:00Z&limit=2&offset=2").json()
        assert page["total"] == 6 and [r["id"] for r in page["items"]] == [r["id"] for r in rows[2:4]]

        # The device page's latest logins use the same rules.
        last = c.get(f"/api/devices/{h}").json()["last_logons"]
        assert [r["id"] for r in last[:6]] == [r["id"] for r in rows]


def test_demo_shared_pc_logons(admin: TestClient) -> None:
    spc = next(d for d in admin.get("/api/devices?type=shared_pc&limit=50").json()["items"] if d["state"] == "approved")
    rows = admin.get(f"/api/logons?device_id={spc['id']}&limit=500").json()["items"]
    assert rows
    assert any(r["reconnect"] for r in rows)
    assert all(r["source_host"] != spc["hostname"] for r in rows)  # never the shared PC itself
    console = [r for r in rows if r["logon_type"] == 2 and r["event"] == "logon"]
    stamps = [r["at"] for r in console]
    assert console and len(stamps) == len(set(stamps))  # linked logon pairs shown once
