"""Behaviour that must be the same on SQLite and PostgreSQL (run with ORBIT_TEST_DATABASE_URL for Postgres)."""

from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from conftest import db_url_for
from fastapi.testclient import TestClient
from sqlalchemy import inspect

from alembic import command
from app.db import BACKEND_DIR, Base, make_engine, run_migrations


def test_search_text_is_literal_in_like(admin: TestClient) -> None:
    # "\" is PostgreSQL's default LIKE escape: a trailing one used to be a server error there.
    for q in ("\\", "%", "_", "PC0\\"):
        r = admin.get("/api/devices", params={"q": q})
        assert r.status_code == 200, r.text
        assert r.json()["total"] == 0, q
    assert admin.get("/api/devices", params={"q": "ho-r1-pc01"}).json()["total"] == 1
    for path, params in (
        ("/api/logons", {"username": "\\"}),
        ("/api/logons", {"username": "%"}),
        ("/api/rdp/history", {"username": "\\"}),
        ("/api/rdp/history", {"client_name": "%"}),
        ("/api/audit", {"action": "\\"}),
    ):
        r = admin.get(path, params=params)
        assert r.status_code == 200, (path, params, r.text)
        assert r.json()["total"] == 0, (path, params)


def test_text_longer_than_column_is_422(admin: TestClient) -> None:
    # PostgreSQL enforces VARCHAR(n); SQLite silently stores anything. The API must reject it first.
    r = admin.post(
        "/api/users",
        json={"username": "longname", "full_name": "x" * 121, "password": "staff-password-1", "permissions": []},
    )
    assert r.status_code == 422, r.text
    r = admin.post("/api/lines", json={"name": "L", "kind": "leased", "support_phone": "9" * 41})
    assert r.status_code == 422, r.text


def test_migrations_downgrade_and_upgrade_again(tmp_path: Path) -> None:
    url = db_url_for(tmp_path, "roundtrip.db")
    run_migrations(url)
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    cfg.attributes["configure_logger"] = False
    command.downgrade(cfg, "base")
    engine = make_engine(url)
    try:
        # The access history is never deleted, not even by a downgrade (migration 0027): it is the one table left.
        assert set(Base.metadata.tables) & set(inspect(engine).get_table_names()) == {"device_access_history"}
        command.upgrade(cfg, "head")
        assert set(Base.metadata.tables) <= set(inspect(engine).get_table_names())
    finally:
        engine.dispose()
