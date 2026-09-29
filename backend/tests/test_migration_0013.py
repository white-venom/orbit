"""Migration 0013: "remote.connect" becomes "remote.control" in users.permissions, the identity claims table,
and the way back."""

from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from conftest import db_url_for
from sqlalchemy import JSON, Integer, String, column, inspect, select, table, text

from alembic import command
from app.db import BACKEND_DIR, make_engine

USERS = table("users", column("id", Integer), column("username", String), column("permissions", JSON))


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


def test_upgrade_renames_the_right_and_downgrade_maps_it_back(tmp_path: Path) -> None:
    url = db_url_for(tmp_path, "m13.db")
    cfg = _cfg(url)
    command.upgrade(cfg, "0012")
    engine = make_engine(url)
    with engine.begin() as conn:
        for name, perms in (
            ("ravi", '["devices.view", "remote.connect"]'),
            ("meena", '["devices.view"]'),
            ("nobody", "[]"),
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

    command.upgrade(cfg, "0013")
    assert _perms(url) == {"ravi": ["devices.view", "remote.control"], "meena": ["devices.view"], "nobody": []}
    engine = make_engine(url)
    assert "device_identity_claims" in inspect(engine).get_table_names()
    with engine.begin() as conn:  # a right that only exists from 0013
        conn.execute(
            USERS.update().where(USERS.c.username == "meena").values(permissions=["devices.view", "scripts.run"])
        )
    engine.dispose()

    command.downgrade(cfg, "0012")
    assert _perms(url) == {"ravi": ["devices.view", "remote.connect"], "meena": ["devices.view"], "nobody": []}
    engine = make_engine(url)
    assert "device_identity_claims" not in inspect(engine).get_table_names()
    engine.dispose()

    command.upgrade(cfg, "head")  # and forward again
    assert _perms(url)["ravi"] == ["devices.view", "remote.control"]
