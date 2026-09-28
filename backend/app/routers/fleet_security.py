"""Security view for the whole fleet: antivirus, Windows Update, Windows activation, risky open ports and low disks.

Computed from the cached device inventory (demo seed or the Zabbix orbit.* items), scope-filtered like /devices.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import ValidationError

from .. import risk
from ..deps import DbDep, ScopeDep, require_permission
from ..models import Device, User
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
    """True when the device is counted as "not reported" for antivirus / updates on the Security page."""
    if what == "antivirus":
        return risk.antivirus_state(d.security) in ("none", "not_reported")
    sec = _security(d)
    return sec.windows_update is None or sec.windows_update.pending_count is None


def _hardware(d: Device) -> dict[str, Any]:
    try:
        return HardwareOut.model_validate(d.hardware or {}).model_dump()
    except ValidationError:
        return {}


@router.get("/security", response_model=SecurityFleetOut)
def fleet_security(db: DbDep, scope: ScopeDep, _: ViewDep) -> SecurityFleetOut:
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
    groups: dict[tuple[int, str], dict[str, Any]] = {}
    issues: list[FleetIssueOut] = []
    with_issues = critical = warning = 0

    for d in devices:
        sec = _security(d)
        # Same rule as the device list's antivirus column; "none" + "not_reported" = "not reported" here.
        state = risk.antivirus_state(d.security)
        av["unknown" if state in ("none", "not_reported") else state] += 1
        activation = activation_raw(d)
        act[risk.activation_group(activation.get("status") if activation else None)] += 1
        wu = sec.windows_update
        if wu is None or wu.pending_count is None:
            upd["unknown"] += 1
        elif wu.pending_count > 0:
            upd["pending"] += 1
        else:
            upd["up_to_date"] += 1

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
            rtype, ports, sec.model_dump(), _hardware(d), now, activation, software=software
        )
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
    return SecurityFleetOut(
        as_of=now,
        totals=SecurityTotals(devices=len(devices), with_issues=with_issues, critical=critical, warning=warning),
        antivirus=AntivirusCount(**av),
        updates=UpdatesCount(**upd),
        activation=ActivationCount(**act),
        risky_ports=port_rows,
        issues=issues,
    )
