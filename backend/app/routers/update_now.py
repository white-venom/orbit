"""POST /devices/{id}/agent/check-now (request 116, first part): the PC's PC Helper updater checks Orbit now instead of
at its next 15-minute run. Orbit starts the SYSTEM task "\\Orbit\\Orbit Agent Update" through MeshCentral (as SYSTEM,
schtasks /Run), so an update waiting for this PC (a rollout) installs within a minute or two. Windows PCs with remote
control only; devices.manage + remote.control; audited as agent.check_now; at most twice a minute per PC."""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel

from ..control import record_control, require_device_control
from ..deps import DbDep, ScopeDep, UserDep
from ..errors import ApiError, forbidden
from ..linux import is_linux
from ..mesh import MeshError
from ..permissions import has_permission
from ..remote import mesh_link

router = APIRouter(tags=["agent-updates"])

ACTION = "agent.check_now"
TASK = r"\Orbit\Orbit Agent Update"
SCRIPT = (
    "$ErrorActionPreference = 'Continue'\n"
    f"$out = & schtasks.exe /Run /TN '{TASK}' 2>&1 | Out-String\n"
    "[Console]::Out.WriteLine(('ORBIT-CHECK|' + $LASTEXITCODE + '|' + ($out -replace '\\s+', ' ').Trim()))\n"
)
LIMIT = (2, 60.0)  # per PC: two pushes a minute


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
    marker = next((ln for ln in (result.output or "").splitlines() if ln.startswith("ORBIT-CHECK|")), "")
    _, code, said = [*marker.split("|", 2), "", "", ""][:3]
    demo = (result.output or "").startswith("(demo) ")
    ok = result.ok and (code == "0" or demo)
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
