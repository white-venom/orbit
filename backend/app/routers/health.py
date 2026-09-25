"""Health check (no login needed)."""

from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import text

from .. import __version__
from ..deps import DbDep, SettingsDep
from ..schemas import HealthOut

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthOut)
def health(db: DbDep, settings: SettingsDep) -> HealthOut:
    try:
        db.execute(text("SELECT 1"))
        db_state = "ok"
    except Exception:  # noqa: BLE001 - report, don't crash
        db_state = "error"
    return HealthOut(
        status="ok" if db_state == "ok" else "degraded",
        version=__version__,
        data_source=settings.data_source,
        db=db_state,
    )
