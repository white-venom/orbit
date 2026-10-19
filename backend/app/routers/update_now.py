"""POST /devices/{id}/agent/check-now (request 116, first part): the PC's PC Helper updater checks Orbit now instead of
at its next 15-minute run. Orbit starts the SYSTEM task "\\Orbit\\Orbit Agent Update" through MeshCentral (as SYSTEM,
schtasks /Run), so an update waiting for this PC (a rollout) installs within a minute or two. Windows PCs with remote
control only; devices.manage + remote.control; audited as agent.check_now; at most twice a minute per PC."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..control import record_control, require_device_control
from ..deps import DbDep, ScopeDep, UserDep
from ..errors import ApiError, forbidden
from ..linux import is_linux
from ..mesh import MeshError
from ..permissions import has_permission
from ..remote import mesh_link

router = APIRouter(tags=["agent-updates"])
log = logging.getLogger("orbit.check_now")

ACTION = "agent.check_now"
TASK = r"\Orbit\Orbit Agent Update"
SCRIPT = (
    "$ErrorActionPreference = 'Continue'\n"
    f"$out = & schtasks.exe /Run /TN '{TASK}' 2>&1 | Out-String\n"
    "[Console]::Out.WriteLine(('ORBIT-CHECK|' + $LASTEXITCODE + '|' + ($out -replace '\\s+', ' ').Trim()))\n"
)
LIMIT = (2, 60.0)  # per PC: two pushes a minute
BULK_ACTION = "agent.check_now_rollout"
BULK_WORKERS = 8  # PCs told at once when a rollout starts
BULK_MAX = 500  # more online PCs than this: the rest check by themselves within 15 minutes
BULK_TIMEOUT = 30  # seconds per PC


def parse_result(result: Any) -> tuple[bool, str, str]:
    """(started, exit code, what schtasks said) from the script's ORBIT-CHECK line (demo mode: started)."""
    marker = next((ln for ln in (result.output or "").splitlines() if ln.startswith("ORBIT-CHECK|")), "")
    _, code, said = [*marker.split("|", 2), "", "", ""][:3]
    demo = (result.output or "").startswith("(demo) ")
    return bool(result.ok and (code == "0" or demo)), code, said


def rollout_targets(db: Session, rollout: Any) -> list[tuple[int, str]]:
    """(device id, MeshCentral node) of the online Windows PCs a new rollout covers (percent included)."""
    from .. import agent_updates as au
    from ..remote_link import MeshView

    if (rollout.version.platform or au.WINDOWS) != au.WINDOWS:
        return []
    view = MeshView.load(db)
    if not view.fresh:
        return []
    out = [
        (d.id, d.mesh_node_id)
        for d in au.platform_devices(db, au.WINDOWS)
        if d.mesh_node_id and view.online(d.mesh_node_id) and au.rollout_matches(rollout, d, au.WINDOWS)
    ]
    return out[:BULK_MAX]


def push_rollout(app: Any, rollout_id: int, targets: list[tuple[int, str]], actor: str) -> None:
    """Background task after a rollout starts (request 116): tell each online target PC to check now, BULK_WORKERS at
    a time, then one audit entry with the counts. Best effort: a PC that isn't told checks by itself in 15 min."""
    if not targets:
        return
    mesh = app.state.mesh

    def one(node: str) -> bool:
        try:
            return parse_result(mesh.run_command(node, SCRIPT, shell="powershell", timeout_seconds=BULK_TIMEOUT))[0]
        except Exception:
            log.warning("check-now push to %s failed", node, exc_info=True)
            return False

    with ThreadPoolExecutor(max_workers=BULK_WORKERS) as pool:
        results = list(pool.map(one, [node for _, node in targets]))
    started = sum(results)
    try:
        from ..models import AuditLog

        with app.state.sessionmaker() as db:
            db.add(
                AuditLog(
                    username=actor,
                    action=BULK_ACTION,
                    target_type="agent_rollout",
                    target_id=rollout_id,
                    detail={"pcs": len(targets), "started": started, "not_reached": len(targets) - started},
                    ip="",
                )
            )
            db.commit()
    except Exception:
        log.warning("check-now audit for rollout %s not written", rollout_id, exc_info=True)


class CheckNowOut(BaseModel):
    started: bool
    message: str


@router.post("/devices/{device_id}/agent/check-now", response_model=CheckNowOut)
def check_now(device_id: int, request: Request, db: DbDep, user: UserDep, scope: ScopeDep) -> CheckNowOut:
    if not has_permission(user, "devices.manage"):
        record_control(
            db, request, user, ACTION, None, "refused", "missing_permission:devices.manage", device_id=device_id
        )
        raise forbidden("Missing permission: devices.manage")
    d = require_device_control("remote.control", ACTION)(device_id, request, db, user, scope).device

    def refuse(status: int, code: str, message: str) -> ApiError:
        record_control(db, request, user, ACTION, d, "refused", code)
        return ApiError(status, code, message)

    if is_linux(d):
        raise refuse(409, "not_windows", "Check now is for Windows PCs; a Linux agent updates by its own timer")
    link = mesh_link(db, d)
    if not link.linked or not d.mesh_node_id:
        raise refuse(409, "no_mesh_link", link.reason or "This device has no remote-control link")
    if link.online is False:
        raise refuse(409, "device_offline", "The PC is off or its remote control isn't connected")
    if request.app.state.agent_limiter.hit(f"check-now:{d.id}", *LIMIT):
        raise refuse(429, "too_many_requests", "Asked a moment ago: give the PC a minute")
    try:
        result = request.app.state.mesh.run_command(d.mesh_node_id, SCRIPT, shell="powershell", timeout_seconds=45)
    except MeshError as exc:
        record_control(db, request, user, ACTION, d, "failed", str(exc)[:200])
        raise ApiError(502, "mesh_error", str(exc)) from exc
    ok, code, said = parse_result(result)
    detail = {"exit_code": code or None, "output": said[:300] or None}
    if not ok:
        record_control(
            db, request, user, ACTION, d, "failed", (result.error or said or "no result")[:200], detail=detail
        )
        return CheckNowOut(
            started=False,
            message="The PC could not start its updater now (it still checks by itself every 15 minutes): "
            + (result.error or said or "no answer"),
        )
    record_control(db, request, user, ACTION, d, "ok", detail=detail)
    return CheckNowOut(started=True, message="The PC's updater is checking now")
