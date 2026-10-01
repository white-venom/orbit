"""Phase 2b API: the compliance report (for the yearly SEBI cyber audit; app/reports.py).

- GET   /reports/compliance       summary counts, one row per PC / server, and the logins of the last 30 days
- GET   /reports/compliance.xlsx  sheets Summary, Assets, Patches, Antivirus, Encryption, Local admins,
                                  Screen lock + firewall, Logins (30 days), Risky ports (audited)
- PATCH /reports/settings         {firm_name}: the name at the top of the report (super admin + step-up, audited)

Right: reports.compliance. Super admins see every device, staff the devices in their scope (the report says which).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from .. import audit
from .. import reports as core
from ..app_settings import get_setting, set_setting
from ..deps import DbDep, ScopeDep, SuperAdminStepUpDep, require_permission
from ..errors import ApiError
from ..models import User
from ..software import CONTROL_CHARS
from ..timeutil import Ts, utcnow

router = APIRouter(tags=["compliance"])
ReportsDep = Annotated[User, Depends(require_permission("reports.compliance"))]
FIRM_NAME_KEY = "reports.firm_name"


class UpdatesOut(BaseModel):
    pending: int | None
    last_installed_at: Ts | None
    state: Literal["up_to_date", "pending", "overdue", "unknown"]  # overdue: 10+ pending or none in 30 days


class AntivirusOut(BaseModel):
    state: Literal["ok", "off", "outdated", "none", "not_reported"]
    name: str | None


class VolumeOut(BaseModel):
    drive: str
    protection: Literal["on", "off", "unknown"]
    status: str | None
    method: str | None


class EncryptionOut(BaseModel):
    state: Literal["on", "off", "unknown", "not_reported"]  # BitLocker on the system drive
    volumes: list[VolumeOut]


class AdminMemberOut(BaseModel):
    name: str
    kind: Literal["user", "group"]
    source: Literal["local", "domain", "azure", "unknown"]


class AdminsOut(BaseModel):
    state: Literal["ok", "too_many", "unknown", "not_reported"]
    count: int | None
    members: list[AdminMemberOut]


class ScreenLockOut(BaseModel):
    state: Literal["ok", "off", "long", "unknown", "not_reported"]
    minutes: int | None


class FirewallOut(BaseModel):
    state: Literal["on", "off", "unknown", "not_reported"]
    off_profiles: list[str]
    profiles: dict[str, bool | None]  # domain / private / public


class RiskyPortOut(BaseModel):
    port: int
    name: str
    severity: Literal["critical", "warning", "info"]
    protos: list[str]
    process: str


class ComplianceDeviceOut(BaseModel):
    id: int
    hostname: str
    alias: str | None
    type: str
    branch_name: str | None
    room_name: str | None
    assigned_user: str | None
    department: str | None
    asset_tag: str | None
    serial: str
    manufacturer: str | None
    model: str | None
    cpu: str | None
    ram_gb: float | None
    disk_gb: float | None
    os_name: str | None
    os_build: str | None
    ips: list[str]
    last_seen_at: Ts | None
    reporting: bool  # seen within not_reporting_hours
    agent_version: str | None
    updates: UpdatesOut
    antivirus: AntivirusOut
    encryption: EncryptionOut
    local_admins: AdminsOut
    screen_lock: ScreenLockOut
    firewall: FirewallOut
    activation: Literal["licensed", "not_licensed", "unknown"]
    risky_ports: list[RiskyPortOut]  # critical and warning only
    logins: int  # in the last login_days
    failed_logins: int
    login_users: int
    last_login_at: Ts | None


class LoginRowOut(BaseModel):
    device_id: int
    hostname: str
    username: str
    logins: int
    failed: int
    last_login_at: Ts | None


class NameCount(BaseModel):
    name: str
    count: int


class ComplianceSummaryOut(BaseModel):
    devices: int
    by_type: dict[str, int]
    os: list[NameCount]
    not_reporting: int
    updates: dict[str, int]
    antivirus: dict[str, int]
    encryption: dict[str, int]
    local_admins: dict[str, int]
    screen_lock: dict[str, int]
    firewall: dict[str, int]
    activation: dict[str, int]
    logins: int
    failed_logins: int
    risky_port_devices: int
    risky_port_critical: int


class ComplianceOut(BaseModel):
    as_of: Ts
    firm_name: str
    generated_by: str
    scope: str  # "All branches", or the user's branches and rooms
    login_days: int
    not_reporting_hours: int
    max_local_admins: int
    screen_lock_max_minutes: int
    can_edit_firm_name: bool
    summary: ComplianceSummaryOut
    devices: list[ComplianceDeviceOut]
    logins: list[LoginRowOut]  # per PC and user, most failed logins first


class ReportSettingsIn(BaseModel):
    firm_name: str = Field(max_length=120)


class ReportSettingsOut(BaseModel):
    firm_name: str


def _firm_name(db: DbDep) -> str:
    value = get_setting(db, FIRM_NAME_KEY)
    return value.strip() if isinstance(value, str) else ""


@router.get("/reports/compliance", response_model=ComplianceOut)
def compliance(db: DbDep, scope: ScopeDep, user: ReportsDep) -> ComplianceOut:
    data: dict[str, Any] = core.compliance_data(db, scope, user, utcnow())
    return ComplianceOut(
        **data,
        firm_name=_firm_name(db),
        can_edit_firm_name=user.role == "super_admin",
    )


@router.get("/reports/compliance.xlsx")
def compliance_xlsx(request: Request, db: DbDep, scope: ScopeDep, user: ReportsDep) -> Response:
    now = utcnow()
    data = core.compliance_data(db, scope, user, now)
    content = core.compliance_xlsx(data, _firm_name(db))
    audit.record(
        db,
        request,
        user,
        "report.compliance_download",
        None,
        None,
        {"scope": data["scope"], "devices": len(data["devices"])},
    )
    return Response(
        content=content,
        media_type=core.XLSX_MEDIA,
        headers={
            "Content-Disposition": f'attachment; filename="{core.xlsx_name("compliance", None, now)}"',
            "Cache-Control": "no-store",
        },
    )


@router.patch("/reports/settings", response_model=ReportSettingsOut)
def update_report_settings(
    body: ReportSettingsIn, request: Request, db: DbDep, user: SuperAdminStepUpDep
) -> ReportSettingsOut:
    name = " ".join(body.firm_name.split())
    if CONTROL_CHARS.search(body.firm_name.replace("\n", " ").replace("\t", " ")):
        raise ApiError(422, "validation_error", "firm_name: must be one line of plain text")
    before = _firm_name(db)
    if name != before:
        set_setting(db, FIRM_NAME_KEY, name, user)
        audit.record(
            db, request, user, "report.settings", None, None, {"firm_name": {"from": before, "to": name}}, commit=False
        )
        db.commit()
    return ReportSettingsOut(firm_name=name)
