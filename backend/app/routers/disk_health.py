"""Phase 2 view: disk health (req 28).

- GET /devices/{id}/disk-health  the physical disks of one device with a state and plain reasons
- GET /disk-health               fleet view: the devices whose disks need attention (warning or critical)

Read-only, computed from the cached inventory, scope-filtered like /devices. Needs `devices.view`.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from .. import disk_health as dh
from .. import linux as linux_os
from .. import risk
from ..deps import DbDep, ScopeDep, require_permission
from ..errors import not_found
from ..models import Device, User
from ..pc_user import pc_user_name
from ..schemas import (
    DeviceDiskHealthOut,
    DiskHealthOut,
    DiskHealthTotals,
    FleetDiskHealthOut,
    FleetDiskOut,
)
from ..timeutil import utcnow
from ..views import device_query

router = APIRouter(tags=["disk-health"])
ViewDep = Annotated[User, Depends(require_permission("devices.view"))]


def _reports_out(hardware: object, os_family: str | None = None) -> list[DiskHealthOut]:
    # os_family: the reasons say "SMART reports …" on Linux, "Windows reports …" otherwise.
    return [DiskHealthOut(**r) for r in dh.disk_reports(hardware, os_family)]


@router.get("/devices/{device_id}/disk-health", response_model=DeviceDiskHealthOut)
def device_disk_health(device_id: int, db: DbDep, scope: ScopeDep, _: ViewDep) -> DeviceDiskHealthOut:
    d = db.scalars(device_query().where(Device.id == device_id)).unique().one_or_none()
    if d is None or not scope.sees_device(d):
        raise not_found("Device")
    has = dh.has_disk_health(d.hardware)
    return DeviceDiskHealthOut(
        device_id=d.id,
        state=dh.device_state(d.hardware),  # type: ignore[arg-type]
        has_data=has,
        needs_agent=not has,
        disks=_reports_out(d.hardware, linux_os.family_of(d)),
    )


@router.get("/disk-health", response_model=FleetDiskHealthOut)
def fleet_disk_health(db: DbDep, scope: ScopeDep, _: ViewDep) -> FleetDiskHealthOut:
    # The devices the disk check applies to: approved agent PCs/servers (the same set as Security).
    q = device_query().where(
        Device.state == "approved",
        Device.type.in_(risk.AGENT_TYPES),
        Device.discovered_by.notin_(("rdp", "scan", "manual")),
    )
    cond: object | None = scope.device_filter()
    if cond is not None:
        q = q.where(cond)  # type: ignore[arg-type]
    devices = list(db.scalars(q.order_by(Device.hostname)).unique().all())

    items: list[FleetDiskOut] = []
    warning = critical = needs = 0
    for d in devices:
        if not dh.has_disk_health(d.hardware):
            needs += 1
            continue
        state = dh.device_state(d.hardware)
        if state == "critical":
            critical += 1
        elif state == "warning":
            warning += 1
        else:
            continue  # ok / unknown-with-data: not listed
        room = d.room
        items.append(
            FleetDiskOut(
                device_id=d.id,
                hostname=d.hostname,
                user_name=pc_user_name(d.assigned_user),
                branch_name=room.branch.name if room else None,
                room_name=room.name if room else None,
                state=state,  # type: ignore[arg-type]
                disks=_reports_out(d.hardware, linux_os.family_of(d)),
                reasons=dh.device_reasons(d.hardware, linux_os.family_of(d)),
            )
        )
    items.sort(key=lambda i: (0 if i.state == "critical" else 1, i.hostname))
    return FleetDiskHealthOut(
        as_of=utcnow(),
        totals=DiskHealthTotals(devices=len(devices), warning=warning, critical=critical, needs_agent=needs),
        items=items,
    )
