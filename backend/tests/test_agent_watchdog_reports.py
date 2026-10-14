"""T12: the PCs' watchdog reports (POST /api/agent/watchdog): an Orbit service stopped, ended or disabled, and the PC
Helper ended again and again, become entries on the Alerts tab. The updater identity is required and never claimed."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import agent_updates as au
from app import alerts as al
from app.models import Alert, Device
from app.timeutil import iso, utcnow

AUTH = {"Authorization": "Orbit-Agent " + "5a" * 32}


def _device(c: TestClient) -> Device:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = next(x for x in au.agent_devices(db) if x.type == "pc" and x.state == "approved")
        db.expunge(d)
        return d


def _bind(c: TestClient, d: Device, headers: dict[str, str] = AUTH) -> None:
    """The updater's first check-in binds its identity (the watchdog route never claims one)."""
    r = c.get("/api/agent/update-check", params={"device_key": d.device_key, "version": "0.3.3"}, headers=headers)
    assert r.status_code == 200, r.text


def _report(c: TestClient, d: Device, *events: dict[str, Any], headers: dict[str, str] = AUTH) -> Any:
    return c.post("/api/agent/watchdog", json={"device_key": d.device_key, "events": list(events)}, headers=headers)


def _ev(kind: str, what: str, **extra: Any) -> dict[str, Any]:
    return {"kind": kind, "what": what, "at": iso(utcnow()), **extra}


def _alerts(c: TestClient, rule: str, device_id: int) -> list[Alert]:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        rows = list(
            db.scalars(select(Alert).where(Alert.rule == rule, Alert.device_id == device_id).order_by(Alert.id))
        )
        for a in rows:
            db.expunge(a)
        return rows


def test_service_events_become_alerts(admin: TestClient) -> None:
    c = admin
    d = _device(c)
    _bind(c, d)
    r = _report(c, d, _ev("service_killed", "monitor", detail="Orbit Monitor ended unexpectedly"))
    assert r.status_code == 204, r.text
    rows = _alerts(c, "agent.service_stopped", d.id)
    assert len(rows) == 1 and rows[0].title == f"Orbit Monitor (the Zabbix agent) was ended on {d.hostname}"
    assert rows[0].severity == "warning" and "Task Manager" in (rows[0].summary or "")
    # The same service the same day: one alert, its count goes up.
    assert _report(c, d, _ev("service_restarted", "monitor")).status_code == 204
    rows = _alerts(c, "agent.service_stopped", d.id)
    assert len(rows) == 1 and rows[0].count == 2 and rows[0].title.endswith("was stopped on " + d.hostname)
    # A service that would not start: critical. Disabled (with who did it): an alert of its own.
    assert (
        _report(
            c, d, _ev("service_down", "remote"), _ev("service_disabled", "monitor", user="OFFICE\\amit")
        ).status_code
        == 204
    )
    rows = _alerts(c, "agent.service_stopped", d.id)
    titles = {a.title: a for a in rows}
    down = titles[f"Orbit Remote (remote control) is stopped on {d.hostname} and does not start"]
    assert down.severity == "critical"
    disabled = titles[f"Orbit Monitor (the Zabbix agent) was disabled on {d.hostname} by OFFICE\\amit"]
    assert "doesn't turn it back on" in (disabled.summary or "")


def test_helper_restarts_alert_from_the_third_time(admin: TestClient) -> None:
    c = admin
    d = _device(c)
    _bind(c, d)
    for n in (1, 2):
        assert _report(c, d, _ev("app_restarted", "tray", user="OFFICE\\lata", count=n)).status_code == 204
    assert _alerts(c, "agent.helper_ended", d.id) == []
    assert _report(c, d, _ev("app_restarted", "tray", user="OFFICE\\lata", count=3)).status_code == 204
    rows = _alerts(c, "agent.helper_ended", d.id)
    assert (
        len(rows) == 1
        and rows[0].title == f"The PC Helper (Orbit icon) was ended 3 times today on {d.hostname} (OFFICE\\lata)"
    )
    assert _report(c, d, _ev("app_restarted", "tray", user="office\\LATA", count=4)).status_code == 204
    rows = _alerts(c, "agent.helper_ended", d.id)
    assert len(rows) == 1 and rows[0].count == 2 and "4 times" in rows[0].title  # the same user, any letter case
    # Another user, or the session helper: still the one alert of this PC today (audit F9: the user is free text from
    # the PC and never makes a new alert); its title says the latest.
    for n in range(3, 40):
        c.app.state.agent_limiter = au.RateLimiter()  # type: ignore[attr-defined]
        assert _report(c, d, _ev("app_restarted", "helper", user=f"OFFICE\\user{n}", count=3)).status_code == 204
    rows = _alerts(c, "agent.helper_ended", d.id)
    assert len(rows) == 1 and "OFFICE\\user39" in rows[0].title


def test_times_rules_and_bad_input(admin: TestClient) -> None:
    c = admin
    d = _device(c)
    _bind(c, d)
    old = {"kind": "service_killed", "what": "monitor", "at": iso(utcnow() - timedelta(days=8))}
    assert _report(c, d, old).status_code == 204
    assert _alerts(c, "agent.service_stopped", d.id) == []  # a week-old queue is history, not an alert
    future = {"kind": "service_killed", "what": "monitor", "at": iso(utcnow() + timedelta(days=2))}
    assert _report(c, d, future).status_code == 204
    rows = _alerts(c, "agent.service_stopped", d.id)
    assert len(rows) == 1 and rows[0].last_at <= utcnow()  # a PC clock ahead never makes a future alert
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        al.save_rules(db, {"agent.helper_ended": {"enabled": False}}, "t")
        db.commit()
    assert _report(c, d, _ev("app_restarted", "tray", user="u", count=9)).status_code == 204
    assert _alerts(c, "agent.helper_ended", d.id) == []  # rule switched off on the Alerts tab
    for bad in (
        {"device_key": d.device_key, "events": []},
        {"device_key": d.device_key, "events": [_ev("service_hacked", "monitor")]},
        {"device_key": d.device_key, "events": [_ev("service_killed", "printer")]},
        {"device_key": d.device_key, "events": [_ev("service_killed", "monitor")] * 51},
    ):
        assert c.post("/api/agent/watchdog", json=bad, headers=AUTH).status_code == 422


def test_identity_is_required_and_never_claimed(admin: TestClient) -> None:
    c = admin
    d = _device(c)
    ev = _ev("service_killed", "monitor")
    assert c.post("/api/agent/watchdog", json={"device_key": d.device_key, "events": [ev]}).status_code == 401
    r = _report(c, d, ev)
    assert r.status_code == 403 and r.json()["code"] == "agent_identity_unknown"  # no identity bound yet
    _bind(c, d)
    r = _report(c, d, ev, headers={"Authorization": "Orbit-Agent " + "6b" * 32})
    assert r.status_code == 403 and r.json()["code"] == "agent_identity_mismatch"
    r = c.post("/api/agent/watchdog", json={"device_key": "NO-SUCH-PC", "events": [ev]}, headers=AUTH)
    assert r.status_code == 404
    assert _alerts(c, "agent.service_stopped", d.id) == []


def test_rate_limit(admin: TestClient) -> None:
    c = admin
    d = _device(c)
    _bind(c, d)
    codes = [_report(c, d, _ev("service_killed", "monitor")).status_code for _ in range(21)]
    assert codes[:20] == [204] * 20 and codes[20] == 429
