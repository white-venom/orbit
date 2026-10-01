"""Migration 0016 (security review 2026-10-01): enrollments.identity_hash (existing rows stay NULL: sent by Orbit Setup
0.2.5, they keep applying as before) and install_codes.downloads (existing codes start at 0), and the way back."""

from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from conftest import db_url_for
from sqlalchemy import inspect, text

from alembic import command
from app.db import BACKEND_DIR, make_engine


def _cfg(url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    cfg.attributes["configure_logger"] = False
    return cfg


def _columns(url: str, table: str) -> set[str]:
    engine = make_engine(url)
    try:
        return {c["name"] for c in inspect(engine).get_columns(table)}
    finally:
        engine.dispose()


def test_identity_and_download_columns_up_down_up(tmp_path: Path) -> None:
    url = db_url_for(tmp_path, "m16.db")
    cfg = _cfg(url)
    command.upgrade(cfg, "0015")
    engine = make_engine(url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO install_codes (code_hash, hint, label, max_uses, uses, expires_at, revoked, created_by, "
                "created_at) VALUES ('h1', 'M2', 'Old code', 5, 2, CURRENT_TIMESTAMP, false, 'admin', "
                "CURRENT_TIMESTAMP)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO enrollments (device_key, hostname, alias, source, created_at, updated_at) VALUES "
                "('KEY-OLD-1', 'PC-OLD', 'Old PC', 'setup', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )
    engine.dispose()

    command.upgrade(cfg, "0016")
    assert "identity_hash" in _columns(url, "enrollments") and "downloads" in _columns(url, "install_codes")
    engine = make_engine(url)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT identity_hash, alias FROM enrollments")).one() == (None, "Old PC")
        assert conn.execute(text("SELECT downloads, uses FROM install_codes")).one() == (0, 2)
    engine.dispose()

    command.downgrade(cfg, "0015")
    assert "identity_hash" not in _columns(url, "enrollments") and "downloads" not in _columns(url, "install_codes")
    engine = make_engine(url)
    with engine.connect() as conn:  # the rows themselves survive the way back
        assert conn.execute(text("SELECT alias FROM enrollments")).scalar_one() == "Old PC"
        assert conn.execute(text("SELECT label FROM install_codes")).scalar_one() == "Old code"
    engine.dispose()

    command.upgrade(cfg, "head")  # and forward again
    assert "identity_hash" in _columns(url, "enrollments")
