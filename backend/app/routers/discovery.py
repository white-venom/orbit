"""Network discovery: status and manual run trigger (sources: the agents' neighbour tables, and the VM's own probe)."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from pydantic import BaseModel

from .. import audit
from ..deps import DbDep, ScopeDep, require_permission
from ..discovery import DiscoveryRunner
from ..errors import ApiError
from ..models import User
from ..scope import require_all_scope
from ..timeutil import Ts

router = APIRouter(prefix="/discovery", tags=["discovery"])
ViewDep = Annotated[User, Depends(require_permission("devices.view"))]
ManageDep = Annotated[User, Depends(require_permission("devices.manage"))]


Source = Literal["agents", "probe", "zabbix"]


class DiscoveryRunOut(BaseModel):
    id: str
    trigger: Literal["schedule", "manual"]
    started_at: Ts
    finished_at: Ts | None
    duration_seconds: float | None
    sources: list[Source]
    targets: list[str]
    hosts_probed: int
    agents: int
    found: int
    new: int
    known: int
    retired: int
    unreliable: bool
    unreliable_networks: list[str]
    errors: list[str]


class CurrentRunOut(BaseModel):
    id: str
    trigger: Literal["schedule", "manual"]
    started_at: Ts


class DiscoveryStatusOut(BaseModel):
    enabled: bool
    running: bool
    interval_minutes: int
    sources: list[Source]
    next_run_at: Ts | None
    current_run: CurrentRunOut | None
    last_run: DiscoveryRunOut | None


class DiscoveryStartOut(BaseModel):
    run_id: str
    started: bool  # false = a run was already going; run_id is that run


def _runner(request: Request) -> DiscoveryRunner:
    return request.app.state.discovery  # type: ignore[no-any-return]


@router.get("/status", response_model=DiscoveryStatusOut)
def discovery_status(request: Request, _: ViewDep) -> DiscoveryStatusOut:
    s = _runner(request).status()
    last = s.pop("last_run")
    return DiscoveryStatusOut(
        **s,
        last_run=DiscoveryRunOut.model_validate(last, from_attributes=True) if last is not None else None,
    )


@router.post("/run", response_model=DiscoveryStartOut, status_code=202)
def discovery_run(
    request: Request, background: BackgroundTasks, db: DbDep, scope: ScopeDep, user: ManageDep
) -> DiscoveryStartOut:
    # A scan covers every network, so a branch-limited manager can't start one.
    require_all_scope(scope)
    runner = _runner(request)
    if not runner.enabled:
        raise ApiError(409, "discovery_disabled", "Network discovery is turned off (ORBIT_DISCOVERY_ENABLED=false)")
    stats = runner.try_start("manual")
    if stats is None:
        current = runner.current
        out = DiscoveryStartOut(run_id=current.id if current else "", started=False)
    else:
        background.add_task(runner.execute, stats)
        out = DiscoveryStartOut(run_id=stats.id, started=True)
    audit.record(db, request, user, "discovery.run", "discovery", None, out.model_dump())
    return out
