from __future__ import annotations

from pathlib import Path

from conftest import login, make_settings
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select

from app.db import Base, make_engine, make_sessionmaker, run_migrations
from app.live import LiveState, refresh
from app.main import create_app
from app.models import Device, Event, RdpSession
from app.providers.base import DeviceLive, LiveSession
from app.providers.demo import DemoProvider


def test_alembic_migration_matches_models(tmp_path: Path) -> None:
    url = f"sqlite:///{(tmp_path / 'm.db').as_posix()}"
    run_migrations(url)
    tables = set(inspect(make_engine(url)).get_table_names())
    assert set(Base.metadata.tables) <= tables


def test_app_start_with_migrations_and_bootstrap_env(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path,
        auto_migrate=True,
        auto_seed=False,
        bootstrap_admin_user="boss",
        bootstrap_admin_password="boss-password-1",
    )
    with TestClient(create_app(settings)) as c:
        assert login(c).status_code == 401  # default admin not created
        assert login(c, "boss", "boss-password-1").status_code == 200
        assert c.get("/api/devices").json()["total"] == 0


class FlakyProvider(DemoProvider):
    """Demo provider where every device of one room can be forced offline."""

    def __init__(self) -> None:
        super().__init__()
        self.offline_room: int | None = None

    def device_live(self, devices: list[Device]) -> dict[int, DeviceLive]:
        out = super().device_live(devices)
        for d in devices:
            if self.offline_room is not None and d.room_id == self.offline_room:
                out[d.id] = DeviceLive(online="offline", internet="offline", health="critical")
            elif d.state == "approved":
                out[d.id].online = "online"
        return out

    def sessions(self, servers: list[Device]) -> dict[int, list[LiveSession]]:
        out = super().sessions(servers)
        if self.offline_room is None:
            return out
        return {k: [s for s in v if not (s.client_name or "").startswith("BR3-R1-")] for k, v in out.items()}


def test_refresh_events_and_session_history(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    app = create_app(settings)
    with TestClient(app):
        factory = make_sessionmaker(app.state.engine)
        provider = FlakyProvider()
        state = LiveState(0)
        with factory() as db:
            assert refresh(db, provider, state, force=True)
            open_before = db.scalar(select(RdpSession.id).where(RdpSession.ended_at.is_(None)))
            assert open_before is not None

            room = db.scalar(select(Device.room_id).where(Device.hostname == "BR3-R1-PC01"))
            provider.offline_room = room
            refresh(db, provider, state, force=True)
            kinds = [e.kind for e in db.scalars(select(Event).order_by(Event.id.desc())).all()]
            assert "room_switch_suspect" in kinds
            assert "device_offline" in kinds
            # Sessions of BR3 PCs ended -> history
            ended = db.scalars(
                select(RdpSession).where(RdpSession.client_name.like("BR3-R1-%"), RdpSession.ended_at.is_not(None))
            ).all()
            assert ended

            # No duplicate room alert on the next refresh.
            before = db.query(Event).filter_by(kind="room_switch_suspect", room_id=room).count()
            refresh(db, provider, state, force=True)
            assert db.query(Event).filter_by(kind="room_switch_suspect", room_id=room).count() == before

            provider.offline_room = None
            refresh(db, provider, state, force=True)
            assert db.query(Event).filter_by(kind="device_online").count() >= 15
