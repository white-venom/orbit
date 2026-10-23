"""Request 149: server errors kept in the database, grouped (app/server_errors.py), Admin > Server errors
(routers/server_errors.py) and the "Orbit health" alert when they pile up."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

import pytest
from conftest import DEV_ADMIN_PASSWORD, login, staff_client
from control_helpers import audit_rows, step_up
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import server_errors as se
from app.models import Alert, ServerError
from app.timeutil import utcnow


def _rows(c: TestClient) -> list[ServerError]:
    se.flush()
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        return list(db.scalars(select(ServerError).order_by(ServerError.id)))


def _new_rows(c: TestClient) -> list[ServerError]:
    """Rows other than the two demo ones."""
    return [r for r in _rows(c) if r.exc_type not in ("TimeoutError",) and r.logger != "orbit.live"]


def _boom_client(admin: TestClient, exc: Exception) -> TestClient:
    async def boom() -> None:
        raise exc

    admin.app.add_api_route("/api/test-boom", boom, methods=["GET", "POST"])  # type: ignore[attr-defined]
    c = TestClient(admin.app, base_url="http://testserver", raise_server_exceptions=False)
    assert login(c).status_code == 200
    return c


def test_normalize_and_fingerprint_group_the_same_error() -> None:
    a = se.fingerprint("KeyError", "device 42 not in 192.168.5.1 /var/lib/x/y.json", "app/live.py:refresh")
    b = se.fingerprint("KeyError", "device 7 not in 10.0.0.9 /tmp/abc/z.json", "app/live.py:refresh")
    c = se.fingerprint("KeyError", "device 42 gone", "app/live.py:refresh")
    d = se.fingerprint("ValueError", "device 42 not in 192.168.5.1 /var/lib/x/y.json", "app/live.py:refresh")
    assert a == b and a != c and a != d
    assert "<n>" in se.normalize("id 123e4567-e89b-12d3-a456-426614174000 at 0x7f00 count 5")


def test_scrub_blanks_secrets() -> None:
    text = se.scrub("postgresql://orbit:S3cret!@db/orbit password=hunter2 token: abc.def Authorization: Bearer xyz")
    assert "S3cret" not in text and "hunter2" not in text and "abc.def" not in text and "xyz" not in text


def test_request_error_is_recorded_without_secrets(admin: TestClient) -> None:
    c = _boom_client(admin, ValueError("bad value 42 password=hunter2"))
    c.cookies.set("orbit_extra", "cookie-secret")
    r = c.get("/api/test-boom?token=query-secret", headers={"X-Api-Key": "header-secret"})
    assert r.status_code == 500
    assert r.json() == {"detail": "Something went wrong on the server", "code": "server_error"}
    c.post("/api/test-boom", json={"password": "body-secret"})
    rows = _new_rows(admin)
    assert len(rows) == 1  # same error twice: one group
    row = rows[0]
    assert row.count == 2 and row.source == "request" and row.exc_type == "ValueError"
    assert row.method == "POST" and row.path == "/api/test-boom"
    assert row.location.endswith(":boom") or "test_server_errors" in row.location
    stored = " ".join(str(v) for v in (row.message, row.traceback, row.path, row.method, row.location))
    for secret in ("hunter2", "query-secret", "header-secret", "cookie-secret", "body-secret"):
        assert secret not in stored
    assert row.status == "open"


def test_a_failing_recorder_never_breaks_the_request(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(**_: Any) -> None:
        raise RuntimeError("recorder down")

    monkeypatch.setattr(se, "_add", broken)
    c = _boom_client(admin, KeyError("x"))
    r = c.get("/api/test-boom")
    assert r.status_code == 500 and r.json()["code"] == "server_error"


def test_a_failing_database_write_is_swallowed(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_db() -> Any:
        raise RuntimeError("database down")

    se.record_error("something broke", logger="orbit.test")
    monkeypatch.setattr(se._state, "factory", no_db)
    assert se.flush() == 0  # no exception


def test_orbit_log_errors_are_recorded_once_and_own_logs_are_not(admin: TestClient) -> None:
    lg = logging.getLogger("orbit.testloop")
    for n in range(3):
        try:
            {}["missing"]
        except KeyError:
            lg.exception("background loop %s crashed", n)
    lg.error("plain error without an exception")
    lg.warning("a warning is not kept")
    logging.getLogger("orbit.server_errors").error("own log: never recorded")
    rows = _new_rows(admin)
    by_type = {r.exc_type: r for r in rows}
    assert set(by_type) == {"KeyError", "Logged error"}
    assert by_type["KeyError"].count == 3 and by_type["KeyError"].source == "log"
    assert by_type["KeyError"].logger == "orbit.testloop"
    assert "background loop" in by_type["KeyError"].message


def test_api_list_resolve_delete_clear(admin: TestClient) -> None:
    se.record_error("first problem", logger="orbit.a")
    se.record_error("second problem", logger="orbit.b")
    r = admin.get("/api/server-errors", params={"status": "all"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 4 and body["open"] == 3 and body["resolved"] == 1  # with the two demo rows
    assert body["storage_bytes"] > 0 and body["max_groups"] == se.MAX_GROUPS
    assert "traceback" not in body["items"][0]
    first = next(i for i in body["items"] if i["message"] == "first problem")
    assert admin.get("/api/server-errors", params={"q": "SECOND"}).json()["total"] == 1

    detail = admin.get(f"/api/server-errors/{first['id']}").json()
    assert detail["traceback"] == "first problem"
    r = admin.post(f"/api/server-errors/{first['id']}/resolve")
    assert r.status_code == 200 and r.json()["status"] == "resolved"
    assert audit_rows(admin, "server_errors.resolve")[0]["target_id"] == first["id"]
    assert admin.get("/api/server-errors", params={"status": "resolved"}).json()["total"] == 2

    # It comes back: open again.
    se.record_error("first problem", logger="orbit.a")
    assert admin.get(f"/api/server-errors/{first['id']}").json()["status"] == "open"

    # Deleting asks "Confirm it's you".
    r = admin.delete(f"/api/server-errors/{first['id']}")
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(admin, DEV_ADMIN_PASSWORD)
    assert admin.delete(f"/api/server-errors/{first['id']}").status_code == 204
    assert admin.get(f"/api/server-errors/{first['id']}").status_code == 404
    assert audit_rows(admin, "server_errors.delete")[0]["count"] == 2

    assert admin.post("/api/server-errors/clear", json={"which": "resolved"}).json() == {"removed": 1}
    assert admin.post("/api/server-errors/clear", json={"which": "all"}).json() == {"removed": 2}
    assert admin.get("/api/server-errors", params={"status": "all"}).json()["total"] == 0
    assert [a["which"] for a in audit_rows(admin, "server_errors.clear")] == ["resolved", "all"]


def test_only_super_admins(admin: TestClient) -> None:
    staff = staff_client(admin, "errstaff", ["devices.view", "audit.view", "alerts.view"], {"all": True})
    assert staff.get("/api/server-errors").status_code == 403
    assert staff.post("/api/server-errors/clear", json={"which": "all"}).status_code == 403


def test_safety_cap_drops_the_oldest_resolved_first(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(se, "MAX_GROUPS", 4)  # the two demo rows (one resolved) + new ones
    now = utcnow()
    for n in range(3):
        se._add(source="log", exc_type=f"E{n}", message="m", location="", trace="t", now=now + timedelta(seconds=n))
    rows = _rows(admin)
    assert len(rows) == 4
    assert all(r.status == "open" for r in rows)  # the resolved demo row went first
    assert {r.exc_type for r in rows} >= {"E0", "E1", "E2"}


def test_health_alert_when_errors_pile_up_and_closes_by_itself(admin: TestClient) -> None:
    now = utcnow()
    for _ in range(25):
        se._add(source="log", exc_type="BurstError", message="burst", location="app/x.py:f", trace="t", now=now)
    factory = admin.app.state.sessionmaker  # type: ignore[attr-defined]
    with factory() as db:
        se.sync_alerts(db, now)
        db.commit()
        alerts = {a.key: a for a in db.scalars(select(Alert).where(Alert.rule == se.RULE))}
    assert set(alerts) == {"server_errors:burst", f"server_errors:new:{_new_rows(admin)[0].id}"}
    assert all(a.status == "open" for a in alerts.values())
    assert "25 errors" in alerts["server_errors:burst"].title
    # Calm: two hours later nothing is due, both close.
    with factory() as db:
        se.sync_alerts(db, now + timedelta(hours=2))
        db.commit()
        statuses = {a.status for a in db.scalars(select(Alert).where(Alert.rule == se.RULE))}
    assert statuses == {"resolved"}
    # The rule is in the "Orbit health" group.
    health = admin.get("/api/alerts/health").json()
    assert se.RULE in {r["rule"] for r in health["rules"]}
