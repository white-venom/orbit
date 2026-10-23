"""Request 147: Orbit's uninstaller on the PC (check / report), the one-time uninstall code, the "Allow PC Helper
uninstall without approval" setting and the "PC Helper missing on a PC that is on the network" rule."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from conftest import new_client, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import agent_uninstall as un
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.models import AgentUpdateStatus, Alert, AppSetting, AuditLog, Device, RdpSession
from app.timeutil import iso, utcnow

HEADERS = {"Authorization": "Orbit-Agent " + "b" * 64}
REASON = "Moving this PC to the branch office"


def _device(c: TestClient) -> Device:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.scalars(
            select(Device).where(Device.state == "approved", Device.discovered_by == "agent", Device.device_key != "")
        ).first()
        assert d is not None
        db.expunge(d)
    # The updater's first check-in gives the PC its identity (trust on first use).
    r = c.get("/api/agent/update-check", params={"device_key": d.device_key, "version": "0.7.3"}, headers=HEADERS)
    assert r.status_code == 200, r.text
    return d


def _step_up(c: TestClient) -> None:
    assert c.post("/api/auth/step-up", json={"password": DEV_ADMIN_PASSWORD}).status_code == 200


def _code(c: TestClient, dev_id: int) -> str:
    _step_up(c)
    r = c.post(f"/api/devices/{dev_id}/uninstall-code")
    assert r.status_code == 200, r.text
    return str(r.json()["code"])


def _report(c: TestClient, key: str, **extra: Any) -> Any:
    body = {"device_key": key, "user": "OFFICE\\ramesh", "reason": REASON, "version": "0.7.4", **extra}
    return c.post("/api/agent/uninstall/report", json=body, headers=HEADERS)


def _audit(c: TestClient, action: str) -> list[AuditLog]:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        return list(db.scalars(select(AuditLog).where(AuditLog.action == action)))


def test_setting_default_off_and_needs_step_up(admin: TestClient) -> None:
    assert admin.get("/api/settings/uninstall").json() == {"open": False}
    fresh = new_client(admin)
    assert fresh.post("/api/auth/login", json={"username": "admin", "password": DEV_ADMIN_PASSWORD}).status_code == 200
    r = fresh.patch("/api/settings/uninstall", json={"open": True})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    _step_up(admin)
    assert admin.patch("/api/settings/uninstall", json={"open": True}).json() == {"open": True}
    rows = _audit(admin, "agent.uninstall_setting")
    assert len(rows) == 1 and rows[0].detail == {"open": {"from": False, "to": True}}


def test_staff_needs_devices_manage(admin: TestClient) -> None:
    d = _device(admin)
    viewer = staff_client(admin, "viewer147", ["devices.view"], {"all": True})
    assert viewer.post(f"/api/devices/{d.id}/uninstall-code").status_code == 403
    assert viewer.patch("/api/settings/uninstall", json={"open": True}).status_code == 403


def test_code_needs_step_up_is_audited_and_shown_once(admin: TestClient) -> None:
    d = _device(admin)
    fresh = new_client(admin)
    assert fresh.post("/api/auth/login", json={"username": "admin", "password": DEV_ADMIN_PASSWORD}).status_code == 200
    r = fresh.post(f"/api/devices/{d.id}/uninstall-code")
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    code = _code(admin, d.id)
    info = admin.get(f"/api/devices/{d.id}/uninstall").json()
    assert info["open"] is False and info["removed"] is None
    assert info["code"]["hint"] == code.replace("-", "")[-2:] and info["code"]["by"] == "admin"
    assert code not in str(info)  # the page never shows the code again
    rows = _audit(admin, "agent.uninstall_code")
    assert len(rows) == 1 and rows[0].target_id == d.id and code not in str(rows[0].detail)


def test_check_needs_identity_and_tells_about_codes(admin: TestClient) -> None:
    d = _device(admin)
    r = admin.post("/api/agent/uninstall/check", json={"device_key": d.device_key})
    assert r.status_code == 401
    other = {"Authorization": "Orbit-Agent " + "c" * 64}
    assert admin.post("/api/agent/uninstall/check", json={"device_key": d.device_key}, headers=other).status_code == 403
    r = admin.post("/api/agent/uninstall/check", json={"device_key": d.device_key}, headers=HEADERS)
    assert r.json() == {"approval_needed": True, "code_ok": None}
    code = _code(admin, d.id)
    ok = admin.post("/api/agent/uninstall/check", json={"device_key": d.device_key, "code": code}, headers=HEADERS)
    assert ok.json() == {"approval_needed": True, "code_ok": True}
    bad = admin.post(
        "/api/agent/uninstall/check", json={"device_key": d.device_key, "code": "AAA-AAA-AA"}, headers=HEADERS
    )
    assert bad.json()["code_ok"] is False


def test_report_needs_code_uses_it_once_and_raises_alert(admin: TestClient) -> None:
    d = _device(admin)
    r = _report(admin, d.device_key)
    assert r.status_code == 403 and r.json()["code"] == "approval_needed"
    code = _code(admin, d.id)
    r = _report(admin, d.device_key, code=code, reason="too short")
    assert r.status_code == 422 and r.json()["code"] == "reason_too_short"
    r = _report(admin, d.device_key, code=code)
    assert r.status_code == 200, r.text
    again = _report(admin, d.device_key, code=code)
    # Refused: the code is used up, and the report also freed the PC's update identity (a reinstall claims a new one).
    assert again.status_code == 403 and again.json()["code"] in {"code_invalid", "agent_identity_unknown"}
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        a = db.scalars(select(Alert).where(Alert.rule == "agent.removed")).one()
        assert a.severity == "critical" and a.device_id == d.id
        assert a.title == f"Orbit removed from {d.hostname} by OFFICE\\ramesh: {REASON}"
    rows = _audit(admin, "agent.uninstall")
    assert len(rows) == 1 and rows[0].detail["reason"] == REASON and rows[0].detail["with_code"] is True
    removed = admin.get(f"/api/devices/{d.id}/uninstall").json()["removed"]
    assert removed["by"] == "OFFICE\\ramesh" and removed["reason"] == REASON
    # A reinstall (the updater checks in again later) ends the "removed" note.
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.scalars(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == d.id)).one()
        row.last_check_at = utcnow() + timedelta(hours=1)
        db.commit()
    assert admin.get(f"/api/devices/{d.id}/uninstall").json()["removed"] is None


def test_expired_code_is_refused(admin: TestClient) -> None:
    d = _device(admin)
    code = _code(admin, d.id)
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.get(AppSetting, un.CODES_KEY)
        assert row is not None
        value = dict(row.value)
        value[str(d.id)] = {**value[str(d.id)], "expires_at": iso(utcnow() - timedelta(minutes=1))}
        row.value = value
        db.commit()
    r = _report(admin, d.device_key, code=code)
    assert r.status_code == 403 and r.json()["code"] == "code_invalid"
    assert admin.get(f"/api/devices/{d.id}/uninstall").json()["code"] is None


def test_open_setting_lets_report_through_without_code(admin: TestClient) -> None:
    d = _device(admin)
    _step_up(admin)
    assert admin.patch("/api/settings/uninstall", json={"open": True}).status_code == 200
    r = admin.post("/api/agent/uninstall/check", json={"device_key": d.device_key}, headers=HEADERS)
    assert r.json()["approval_needed"] is False
    assert _report(admin, d.device_key).status_code == 200
    rows = _audit(admin, "agent.uninstall")
    assert rows and rows[0].detail["with_code"] is False


def test_report_frees_the_update_identity_for_a_reinstall(admin: TestClient) -> None:
    d = _device(admin)
    _step_up(admin)
    assert admin.patch("/api/settings/uninstall", json={"open": True}).status_code == 200
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.scalars(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == d.id)).first()
        assert row is not None and row.secret_hash is not None  # the identity the check used
    assert _report(admin, d.device_key).status_code == 200
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.scalars(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == d.id)).first()
        assert row is not None and row.secret_hash is None


class _View:
    fresh = True

    def __init__(self, online: set[str]) -> None:
        self._on = online

    def online(self, node: str) -> bool:
        return node in self._on


def _status(db: Any, d: Device, at: Any) -> None:
    row = db.scalars(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == d.id)).first()
    if row is None:
        row = AgentUpdateStatus(device_id=d.id, checks=1)
        db.add(row)
    row.last_check_at = at


def _missing(client: TestClient, monkeypatch: pytest.MonkeyPatch, online: set[str], setup: Any) -> dict[str, Any]:
    import app.remote_link as rl

    monkeypatch.setattr(rl.MeshView, "load", classmethod(lambda cls, db, now=None: _View(online)))
    with client.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.scalars(
            select(Device).where(Device.state == "approved", Device.discovered_by == "agent", Device.device_key != "")
        ).first()
        assert d is not None
        now = utcnow()
        d.last_online_state = "offline"
        d.approved_at = now - timedelta(days=2)
        d.mesh_node_id = "node//x147"
        d.os = {"name": "Windows 11 Pro"}
        setup(db, d, now)
        db.flush()
        return un.missing_alerts(db, [d], now)


def test_missing_rule_needs_network_sighting(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def silent_only(db: Any, d: Device, now: Any) -> None:
        _status(db, d, now - timedelta(hours=3))

    assert _missing(client, monkeypatch, set(), silent_only) == {}  # off, nothing on the network says otherwise

    def seen_on_net(db: Any, d: Device, now: Any) -> None:
        silent_only(db, d, now)
        un.note_network_seen(db, {d.id: now - timedelta(minutes=5)}, now)

    want = _missing(client, monkeypatch, set(), seen_on_net)
    assert len(want) == 1
    (alert,) = want.values()
    assert "PC Helper missing" in alert["title"]
    # Remote control still connected: "monitoring missing" covers it, not this rule.
    assert _missing(client, monkeypatch, {"node//x147"}, seen_on_net) == {}


def test_missing_rule_rdp_session_and_recent_updater(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def rdp(db: Any, d: Device, now: Any) -> None:
        _status(db, d, now - timedelta(hours=2))
        db.add(
            RdpSession(
                server_id=d.id, session_id=3, username="u", client_name=d.hostname.lower(), logon_at=now, updated_at=now
            )
        )

    assert len(_missing(client, monkeypatch, set(), rdp)) == 1

    def recent(db: Any, d: Device, now: Any) -> None:
        _status(db, d, now - timedelta(minutes=20))
        un.note_network_seen(db, {d.id: now}, now)

    assert _missing(client, monkeypatch, set(), recent) == {}  # its updater still checks in
