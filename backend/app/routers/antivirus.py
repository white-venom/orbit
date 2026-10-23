"""Antivirus guides (request 139): the steps to add Orbit to each antivirus product's trusted list."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from .. import antivirus_guides as ag
from ..deps import require_permission
from ..models import User

router = APIRouter(prefix="/antivirus", tags=["antivirus"])
ViewDep = Annotated[User, Depends(require_permission("devices.view"))]


@router.get("/guides")
def guides(_: ViewDep) -> dict[str, Any]:
    return {
        "guides": ag.public_guides(),
        "may_affect": ag.MAY_AFFECT,
        "short_affect": ag.SHORT_AFFECT,
    }
