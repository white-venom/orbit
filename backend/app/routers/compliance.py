"""Phase 2b API: the compliance report (for the yearly SEBI cyber audit; app/reports.py).

- GET   /reports/compliance       summary counts, one row per PC / server, the logins of the last 30 days and the
                                  Phase 3 restriction compliance (per device: profile, state, drifts, unlocks)
- GET   /reports/compliance.xlsx  sheets Summary, Assets, Patches, Antivirus, Encryption, Local admins,
                                  Screen lock + firewall, Logins (30 days), Risky ports, Restrictions, Unlocks (audited)

Linux devices get their own rules (package updates, LUKS, the Linux firewall, sudo members) and "not_applicable" for
the Windows-only ones (antivirus, screen lock, Windows activation); `os_family` says which.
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
from ..restrictions_schemas import DeviceState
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
    state: Literal["ok", "off", "outdated", "none", "not_reported", "not_applicable"]  # not_applicable: Linux
    name: str | None


class VolumeOut(BaseModel):
    drive: str
    protection: Literal["on", "off", "unknown"]
    status: str | None
    method: str | None


class EncryptionOut(BaseModel):
    state: Literal["on", "off", "unknown", "not_reported"]  # BitLocker on the system drive; Linux: LUKS on /
    volumes: list[VolumeOut]  # Linux: drive = mount point, status = device, method "LUKS"


class AdminMemberOut(BaseModel):
    name: str
    kind: Literal["user", "group"]
    source: Literal["local", "domain", "azure", "unknown"]


class AdminsOut(BaseModel):
    state: Literal["ok", "too_many", "unknown", "not_reported"]
    count: int | None
    members: list[AdminMemberOut]


class ScreenLockOut(BaseModel):
    state: Literal["ok", "off", "long", "unknown", "not_reported", "not_applicable"]  # not_applicable: Linux
    minutes: int | None


class FirewallOut(BaseModel):
    state: Literal["on", "off", "unknown", "not_reported"]  # Linux: its own firewall (ufw, firewalld, ...)
    off_profiles: list[str]
    profiles: dict[str, bool | None]  # domain / private / public (Linux: all null)
    tool: str | None = None  # Linux: ufw / firewalld / nftables / iptables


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
    user_name: str | None = None  # the person at the PC (request 103)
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
    os_family: Literal["windows", "linux"] | None = None  # app/linux.py
    ips: list[str]
    last_seen_at: Ts | None
    reporting: bool  # seen within not_reporting_hours
    agent_version: str | None
    updates: UpdatesOut  # Linux: package updates (security ones when the distribution tells them apart)
    antivirus: AntivirusOut
    encryption: EncryptionOut
    local_admins: AdminsOut  # Linux: the sudo / wheel / admin members
    screen_lock: ScreenLockOut
    firewall: FirewallOut
    activation: Literal["licensed", "not_licensed", "unknown", "not_applicable"]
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
    linux: int = 0  # Linux devices among `devices` (the Windows-only checks: not_applicable)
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


class RestrictionUnlockNowOut(BaseModel):
    setting: str
    setting_label: str
    until: Ts


class RestrictionReportDeviceOut(BaseModel):
    """One device that gets a restriction policy (app/restrictions.py report_rows)."""

    id: int
    hostname: str
    alias: str | None
    user_name: str | None = None  # the person at the PC (request 103)
    type: str
    branch_name: str | None
    room_name: str | None
    profile: str | None
    profile_source: str  # device | rdp_hosts | room | branch | default | none
    state: DeviceState  # the device's overall state (as on Control → Restrictions)
    drift_count: int  # changes into drift or conflict in the last drift_days days
    drifting: list[str]  # the settings in drift or conflict now (labels)
    active_unlocks: list[RestrictionUnlockNowOut]
    checked_at: Ts | None  # its last orbit.policy report
    silent_since: Ts | None  # state "silent": it stopped reporting after a drift


class RestrictionReportSummaryOut(BaseModel):
    devices: int  # devices that get a policy (Windows, approved, Orbit agent)
    silent: int
    drift: int
    error: int
    pending: int
    not_supported: int
    not_reported: int
    paused: int
    report_only: int
    compliant: int
    off: int
    not_applicable: int  # Linux devices of the report (no restriction engine)
    drift_changes: int  # changes into drift or conflict in the last drift_days days, all devices
    active_unlocks: int
    unlocks: int  # in the last unlock_days days


class RestrictionsReportOut(BaseModel):
    drift_days: int
    unlock_days: int
    summary: RestrictionReportSummaryOut
    devices: list[RestrictionReportDeviceOut]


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
    restrictions: RestrictionsReportOut | None = None  # Phase 3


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
