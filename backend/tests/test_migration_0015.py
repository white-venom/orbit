"""Migration 0015: rights split off existing ones go to whoever had the old one (devices.manage -> devices.install,
power.control -> power.schedule), the Phase 2b tables, and the way back."""

from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from conftest import db_url_for
from sqlalchemy import JSON, Integer, String, column, inspect, select, table, text

from alembic import command
from app.db import BACKEND_DIR, make_engine

USERS = table("users", column("id", Integer), column("username", String), column("permissions", JSON))
NEW_TABLES = {"install_codes", "enrollments", "user_activity_days", "app_usage_days", "device_events"}


def _cfg(url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    cfg.attributes["configure_logger"] = False
    return cfg


def _perms(url: str) -> dict[str, list[str]]:
    engine = make_engine(url)
    try:
        with engine.connect() as conn:
            return {u: sorted(p) for u, p in conn.execute(select(USERS.c.username, USERS.c.permissions))}
    finally:
        engine.dispose()


def _tables(url: str) -> set[str]:
    engine = make_engine(url)
    try:
        return set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_split_rights_are_granted_and_removed_again(tmp_path: Path) -> None:
    url = db_url_for(tmp_path, "m15.db")
    cfg = _cfg(url)
    command.upgrade(cfg, "0014")
    engine = make_engine(url)
    with engine.begin() as conn:
        for name, perms in (
            ("manager", '["devices.view", "devices.manage"]'),
            ("power", '["devices.view", "power.control"]'),
            ("viewer", '["devices.view"]'),
        ):
            conn.execute(
                text(
                    "INSERT INTO users (username, full_name, designation, role, password_hash, permissions, scope, "
                    "totp_enabled, is_active, session_version, must_change_password, created_at) VALUES "
                    "(:u, '', '', 'staff', 'x', :p, '{}', false, true, 1, false, CURRENT_TIMESTAMP)"
                ),
                {"u": name, "p": perms},
            )
    engine.dispose()

    command.upgrade(cfg, "0015")
    assert _perms(url) == {
        "manager": ["devices.install", "devices.manage", "devices.view"],
        "power": ["devices.view", "power.control", "power.schedule"],
        "viewer": ["devices.view"],
    }
    assert _tables(url) >= NEW_TABLES
    engine = make_engine(url)
    with engine.begin() as conn:  # rights that exist only from 0015
        conn.execute(
            USERS.update()
            .where(USERS.c.username == "viewer")
            .values(permissions=["devices.view", "reports.work_hours", "messages.send"])
        )
    engine.dispose()

    command.downgrade(cfg, "0014")
    assert _perms(url) == {
        "manager": ["devices.manage", "devices.view"],
        "power": ["devices.view", "power.control"],
        "viewer": ["devices.view"],
    }
    assert not (NEW_TABLES & _tables(url))

    command.upgrade(cfg, "head")  # and forward again
    assert _perms(url)["manager"] == ["devices.install", "devices.manage", "devices.view"]
