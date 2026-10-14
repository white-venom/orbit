"""Security view for the whole fleet: antivirus, Windows Update, Windows activation, risky open ports and low disks,
plus the security status from agent 0.2.4 (disk encryption, screen lock, Windows Firewall, local admins).

Computed from the cached device inventory (demo seed or the Zabbix orbit.* items), scope-filtered like /devices.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ValidationError

from .. import linux as linux_os
from .. import restrictions as rx
from .. import risk
from ..deps import DbDep, ScopeDep, require_permission
from ..models import Device, User
from ..pc_user import pc_user_name
from ..schemas import (
    ActivationCount,
    AntivirusCount,
    FleetIssueOut,
    HardwareOut,
    PortOut,
    RiskyPortGroupOut,
    SecurityFleetOut,
    SecurityOut,
    SecurityTotals,
    UpdatesCount,
)
from ..timeutil import utcnow
from ..views import activation_raw, device_query, hosting_server_ids, risk_device_type

router = APIRouter(tags=["security"])
ViewDep = Annotated[User, Depends(require_permission("devices.view"))]


# Security status from agent 0.2.4. `not_reported` = devices whose agent is older (no such field yet);
# `unknown` = the agent sent the field but could not tell.
class EncryptionCount(BaseModel):
    encrypted: int = 0
    not_encrypted: int = 0
    unknown: int = 0
    not_reported: int = 0


class ScreenLockCount(BaseModel):
    ok: int = 0
    off: int = 0  # never locks by itself
    long: int = 0  # locks only after more than max_minutes
    unknown: int = 0
    not_reported: int = 0
    max_minutes: int = risk.SCREEN_LOCK_MAX_MINUTES


class FirewallCount(BaseModel):
    on: int = 0  # every profile on
    off: int = 0  # at least one profile off
    unknown: int = 0
    not_reported: int = 0


class AdminsCount(BaseModel):
    ok: int = 0
    too_many: int = 0  # more than `limit` members in the local Administrators group
    unknown: int = 0  # the agent could not read the group
    not_reported: int = 0
    limit: int = risk.MAX_LOCAL_ADMINS


class RestrictionCount(BaseModel):
    """Phase 3: devices that get a restriction policy, by overall state (app/restrictions.py)."""

    devices: int = 0
    compliant: int = 0
    drift: int = 0  # an enforced setting changed on the PC (drift or conflict)
    error: int = 0
    pending: int = 0  # restart pending / waiting for the change window
    not_supported: int = 0
    report_only: int = 0  # nothing enforced yet
    off: int = 0  # no restriction at all
    not_reported: int = 0  # agent older than 0.3.0
    paused: int = 0
    silent: int = 0  # stopped reporting after a drift (restrictions.check_silent)


class SecurityFleetStatusOut(SecurityFleetOut):
    encryption: EncryptionCount
    screen_lock: ScreenLockCount
    firewall: FirewallCount
    local_admins: AdminsCount
    restrictions: RestrictionCount | None = None


STATUS_KEYS = ("bitlocker", "local_admins", "screen_lock", "firewall")


def raw_security(d: Device) -> dict[str, Any]:
    """Device.security for the rules: the validated antivirus / Windows Update part plus the agent 0.2.4 fields only
    when the agent sent them (a missing key is "not reported"; `local_admins: null` is "could not read")."""
    raw = d.security if isinstance(d.security, dict) else {}
    base = {k: v for k, v in _security(d).model_dump().items() if k not in STATUS_KEYS}
    return {**base, **{k: raw[k] for k in STATUS_KEYS if k in raw}}


def _ports(d: Device) -> list[dict[str, Any]]:
    out = []
    for p in d.open_ports or []:
        try:
            out.append(PortOut.model_validate(p).model_dump())
        except ValidationError:
            continue
    return out


def _security(d: Device) -> SecurityOut:
    try:
        return SecurityOut.model_validate(d.security or {})
    except ValidationError:
        return SecurityOut()


NotReported = Literal["antivirus", "updates"]


def security_devices_filter() -> Any:
    """The devices the Security page checks: approved agent types that have (or had) the Orbit agent. Devices
    without it (seen only via RDP, found by the scan, or added by hand) report nothing, so they would sit in
    "not reported" for ever."""
    return (
        Device.state == "approved",
        Device.type.in_(risk.AGENT_TYPES),
        Device.discovered_by.notin_(("rdp", "scan", "manual")),
    )


def not_reported(d: Device, what: NotReported) -> bool:
    """True when the device is counted as "not reported" for antivirus / updates on the Security page. A Linux device
    has no antivirus rule, and its updates come from linux_updates."""
    if linux_os.is_linux(d):
        return what == "updates" and risk.linux_updates_state(d.security) == "unknown"
    if what == "antivirus":
        return risk.antivirus_state(d.security) in ("none", "not_reported")
    sec = _security(d)
    return sec.windows_update is None or sec.windows_update.pending_count is None


def _hardware(d: Device) -> dict[str, Any]:
    try:
        return HardwareOut.model_validate(d.hardware or {}).model_dump()
    except ValidationError:
        return {}


@router.get("/security", response_model=SecurityFleetStatusOut)
def fleet_security(db: DbDep, scope: ScopeDep, _: ViewDep) -> SecurityFleetStatusOut:
    now = utcnow()
    # Devices without the agent report nothing about antivirus or updates, so they are left out.
    q = device_query().where(*security_devices_filter())
    cond = scope.device_filter()
    if cond is not None:
        q = q.where(cond)
    devices = list(db.scalars(q.order_by(Device.hostname)).unique().all())
    hosting = hosting_server_ids(db, [d.id for d in devices])

    av = {"ok": 0, "off": 0, "outdated": 0, "unknown": 0}
    upd = {"up_to_date": 0, "pending": 0, "unknown": 0}
    act = {"licensed": 0, "not_licensed": 0, "unknown": 0}
    enc, lock, fw, admins = EncryptionCount(), ScreenLockCount(), FirewallCount(), AdminsCount()
    enc_key = {"on": "encrypted", "off": "not_encrypted", "unknown": "unknown", "not_reported": "not_reported"}
    groups: dict[tuple[int, str], dict[str, Any]] = {}
    issues: list[FleetIssueOut] = []
    with_issues = critical = warning = 0

    linux_count = 0
    # Phase 3: restriction compliance of the same devices (tile + restriction_drift issues).
    restricted = {c.device.id: c for c in rx.compliance_for(db, devices, now)}
    for d in devices:
        sec = _security(d)
        raw = raw_security(d)
        # Linux devices (app/linux.py) count only where their rule applies: updates, encryption (LUKS), firewall,
        # admins (sudo / wheel), ports, software, disks; never antivirus, Windows activation or screen lock.
        linux = linux_os.is_linux(d)
        activation = None if linux else activation_raw(d)
        if linux:
            linux_count += 1
            upd[risk.linux_updates_state(raw)] += 1
        else:
            # Same rule as the device list's antivirus column; "none" + "not_reported" = "not reported" here.
            state = risk.antivirus_state(d.security)
            av["unknown" if state in ("none", "not_reported") else state] += 1
            act[risk.activation_group(activation.get("status") if activation else None)] += 1
            wu = sec.windows_update
            if wu is None or wu.pending_count is None:
                upd["unknown"] += 1
            elif wu.pending_count > 0:
                upd["pending"] += 1
            else:
                upd["up_to_date"] += 1
        key = enc_key[risk.linux_encryption_state(raw) if linux else risk.encryption_state(raw)]
        setattr(enc, key, getattr(enc, key) + 1)
        if not linux:
            lock_state = risk.screen_lock(raw)[0]
            setattr(lock, lock_state, getattr(lock, lock_state) + 1)
        fw_state = risk.linux_firewall_state(raw) if linux else risk.firewall_state(raw)[0]
        setattr(fw, fw_state, getattr(fw, fw_state) + 1)
        admin_state = risk.admins_state(raw)
        setattr(admins, admin_state, getattr(admins, admin_state) + 1)

        ports = _ports(d)
        # Same per-device dedupe as the device's own issue list (port + service, any protocol / address).
        rtype = risk_device_type(d, hosting)  # a PC hosting RDP sessions: Remote Desktop is expected
        for r in risk.risky_services(ports, rtype):
            g = groups.setdefault(
                (r["port"], r["name"]),
                {"port": r["port"], "proto": r["proto"], "name": r["name"], "severity": r["severity"], "ids": set()},
            )
            g["ids"].add(d.id)
            if "tcp" in r["protos"]:
                g["proto"] = "tcp"
            if risk.SEVERITY_ORDER[r["severity"]] < risk.SEVERITY_ORDER[g["severity"]]:
                g["severity"] = r["severity"]

        software = d.software if isinstance(d.software, list) else None
        dev_issues = risk.security_issues(
            rtype, ports, raw, _hardware(d), now, activation, software=software, linux=linux
        )
        dev_issues += rx.security_issues(restricted.get(d.id))
        sevs = {i["severity"] for i in dev_issues}
        if "critical" in sevs:
            critical += 1
        elif "warning" in sevs:
            warning += 1
        if sevs & {"critical", "warning"}:
            with_issues += 1
        room = d.room
        for i in dev_issues:
            issues.append(
                FleetIssueOut(
                    **i,
                    device_id=d.id,
                    hostname=d.hostname,
                    user_name=pc_user_name(d.assigned_user),
                    branch_name=room.branch.name if room else None,
                    room_name=room.name if room else None,
                )
            )

    issues.sort(key=lambda i: (risk.SEVERITY_ORDER[i.severity], i.kind, i.hostname))
    port_rows = sorted(
        (
            RiskyPortGroupOut(
                port=g["port"], proto=g["proto"], name=g["name"], severity=g["severity"], device_count=len(g["ids"])
            )
            for g in groups.values()
        ),
        key=lambda g: (risk.SEVERITY_ORDER[g.severity], -g.device_count, g.port),
    )
    return SecurityFleetStatusOut(
        as_of=now,
        totals=SecurityTotals(
            devices=len(devices), with_issues=with_issues, critical=critical, warning=warning, linux=linux_count
        ),
        antivirus=AntivirusCount(**av),
        updates=UpdatesCount(**upd),
        activation=ActivationCount(**act),
        risky_ports=port_rows,
        issues=issues,
        encryption=enc,
        screen_lock=lock,
        firewall=fw,
        local_admins=admins,
        restrictions=RestrictionCount(**rx.security_counts(restricted.values())),
    )
