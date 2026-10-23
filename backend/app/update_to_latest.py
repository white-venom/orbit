"""Update to latest (request 146): one explicit admin action on the device page that brings ONE Windows PC's PC Helper
up to the version new installs get, now, also on a trading PC during market hours.

The admin sees a warning, types "update" and (if the "confirm it's you" window ran out) confirms. Orbit then
1. tells the people signed in on that PC through the "Message to PCs" mechanism (msg.exe through MeshCentral); a
   message that fails never stops the update, the result says so;
2. picks the way itself (plan()):
   - "update_now": the PC's own updater checked in within FRESH_CHECK_MINUTES and the version is a signed release. A
     rollout for just this PC is made, the PC skips the market-hours hold for an hour (agent_updates.hold_overridden)
     and its updater task starts now (the Request 116 check-now). If the task can't be started, the rollout is taken
     back and the second way is used.
   - "repair": the updater is silent or the version has no signed release (a 0.2.6 PC whose updater went quiet).
     Repair PC Helper (app/helper_repair.py, request 142) runs Install-Orbit -Upgrade as SYSTEM through MeshCentral.
3. audits it as agent.update_to_latest: user, PC, versions, the way, "market_hours_overridden" and the message result.
The market-hours hold is skipped ONLY here: the automatic runs, rollouts and the Repair button keep it. Nothing
restarts the PC; the Orbit services and the PC Helper icon restart for about a minute. Once per 5 minutes per PC.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import agent_updates as au
from . import helper_repair as hr
from . import messages as msgs
from .linux import is_linux
from .models import AgentRollout, AgentUpdateStatus, AgentVersion, Device, User
from .timeutil import as_utc

ACTION = "agent.update_to_latest"
CONFIRM_WORD = "update"
LIMIT = (1, 300.0)  # per PC: once in 5 minutes
FRESH_CHECK = timedelta(minutes=30)  # the updater checks in every 15 minutes
OVERRIDE_FOR = timedelta(hours=1)
CREATED_BY_NOTE = "Update to latest"
WARNING_TEXT = (
    "IT is updating Orbit on this PC now. Its icon may disappear for about a minute; you can keep working. "
    "Nothing will restart the PC."
)
WARNING_MINUTES = 2
PATHS = ("update_now", "repair")


class UpdateRefusedError(Exception):
    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status, self.code, self.detail = status, code, detail


@dataclass
class Plan:
    current: str | None
    target: str  # the version new installs get
    path: str  # update_now | repair
    installer: Any  # the installer zip the repair path uses (also the source of `target`)
    signed: AgentVersion | None  # the signed release for the update_now path
    hold: str | None  # why a trading PC would wait for the market close (this action ignores it)
    update_hold: str | None = None  # "held: ..." when updates are on hold for this PC (the admin must confirm)


def current_version(db: Session, d: Device) -> str | None:
    return au.agent_version_of(d, au.reported_versions(db, [d.id]).get(d.id))


def plan(db: Session, settings: Any, d: Device, now: Any) -> Plan:
    """The way this PC is updated, or UpdateRefusedError with a plain reason (the market-hours hold is not checked)."""
    from .orbit_health import updating_ids
    from .remote import mesh_link

    if is_linux(d):
        raise UpdateRefusedError(409, "not_windows", "Update to latest is for Windows PCs")
    if d.state != "approved":
        raise UpdateRefusedError(409, "device_not_approved", "Only approved devices can be updated")
    link = mesh_link(db, d)
    if not link.linked or not d.mesh_node_id:
        raise UpdateRefusedError(409, "no_mesh_link", link.reason or "This device has no remote-control link")
    if link.online is False:
        raise UpdateRefusedError(409, "device_offline", "The PC is off or its remote control isn't connected")
    if d.id in updating_ids(db, [d.id], now):
        raise UpdateRefusedError(
            409, "update_running", "A PC Helper install runs on this PC now: try again in 30 minutes"
        )
    current = current_version(db, d)
    installer = hr.pick_installer(db, settings, current)
    if installer is None:
        raise UpdateRefusedError(
            404,
            "no_installer",
            "No installer at least as new as this PC's PC Helper is on the Orbit server: upload a release under "
            "Admin > Agent updates first.",
        )
    if current is not None and au.compare_versions(current, installer.version) >= 0:
        raise UpdateRefusedError(409, "up_to_date", f"This PC already runs PC Helper {current}, the latest")
    row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == d.id))
    fresh = row is not None and row.last_check_at is not None and now - as_utc(row.last_check_at) <= FRESH_CHECK
    signed = au.find_version(db, installer.version, au.WINDOWS)
    path = "update_now" if fresh and signed is not None else "repair"
    from . import update_hold

    held = update_hold.hold_text(db, d, now)
    return Plan(current, installer.version, path, installer, signed, au.market_hold(db, d, now), held)


def check_repair(db: Session, d: Device, now: Any) -> None:
    if hr.open_repair(db, d.id, now) is not None:
        raise UpdateRefusedError(409, "repair_running", "A repair of PC Helper is already running on this PC")


def warn_users(mesh: Any, d: Device, user: User) -> tuple[bool, str]:
    """The warning to the people signed in on the PC (msg.exe through MeshCentral, as Message to PCs). Never raises."""
    try:
        text = msgs.shown_text(msgs.check_text(WARNING_TEXT), user)
        result = mesh.run_command(
            d.mesh_node_id,
            msgs.message_script(text, WARNING_MINUTES),
            shell="powershell",
            as_user=False,
            timeout_seconds=msgs.COMMAND_TIMEOUT,
        )
        out = msgs.outcome_of(result)
    except Exception as exc:  # noqa: BLE001 - a failed warning never blocks the update
        return False, f"The warning could not be sent: {str(exc)[:150] or 'no answer'}"
    if out.status == "ok":
        return True, "The people signed in on the PC were told"
    if out.status == "skipped":
        return False, f"No warning shown: {(out.reason or 'nobody is signed in').lower()}"
    return False, f"The warning could not be shown: {out.reason or 'no answer'}"


def start_update_now(db: Session, d: Device, p: Plan, user: User, now: Any) -> int:
    """The rollout for just this PC and its hold override, committed (the PC's updater asks Orbit within seconds after
    its task starts). Returns the rollout id, for undo_update_now."""
    assert p.signed is not None
    r = AgentRollout(
        version_id=p.signed.id,
        kind="update",
        target="devices",
        target_ids=[d.id],
        percent=100,
        created_at=now,
        updated_at=now,
        created_by=user.username,
    )
    db.add(r)
    au.set_hold_override(db, d.id, now + OVERRIDE_FOR, now)
    db.commit()
    return int(r.id)


def undo_update_now(db: Session, d: Device, rollout_id: int, now: Any) -> None:
    """The PC's updater task could not be started: take back the rollout and the override (the repair path follows)."""
    r = db.get(AgentRollout, rollout_id)
    if r is not None:
        db.delete(r)
    au.set_hold_override(db, d.id, None, now)
    db.commit()
