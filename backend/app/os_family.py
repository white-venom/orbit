"""A device's OS family (Windows or Linux) changes only when the change is consistent (security review C10).

Why: the family decides a lot (app/linux.py is_linux): a Linux device gets the all-off restriction policy, no Windows
agent updates, no screenshots or PowerShell, and "Not applicable" in the Windows compliance rules. The family comes
from orbit.inventory (os.family), which anyone who can send Zabbix data for a host can forge. So one forged
`{"os": {"family": "linux"}}` would switch a Windows PC's restrictions off.

The rule (providers/zabbix.py sync_hosts calls settle() before it copies the inventory to the device):
- The first family a device reports is taken, unless the Zabbix host's Orbit template says otherwise ("Orbit Windows"
  vs "Orbit Linux", linked at auto-registration from the agent's HostMetadata `orbit;pc|server` / `orbit;linux`).
- A later change is taken only when the host's templates point to the new family alone, and (Windows -> Linux) the
  device's Windows updater has never checked in.
- Otherwise nothing of the new family is applied (the OS facts, and Linux-shaped security data on a Windows device,
  are kept as they were), the claim is kept for an admin with ONE critical event (device_identity.KIND_OS), and the
  device page offers "Keep current" / "Accept the new OS". The admin's choice is pinned in Device.os
  (family + family_source "admin"), so later reports can't move it either.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import device_identity as identity
from . import linux as linux_os
from .linux import OsFamily
from .models import AgentUpdateStatus, Device, Event

TEMPLATES: dict[str, OsFamily] = {"Orbit Windows": "windows", "Orbit Linux": "linux"}
# Device.os keys: the family an admin chose (pinned) and where it came from.
FAMILY_KEY = "family"
SOURCE_KEY = "family_source"
SOURCE_ADMIN = "admin"
LABEL = {"windows": "Windows", "linux": "Linux"}
# orbit.security values parsed the Linux way (providers/zabbix.py map_inventory) have one of these keys.
LINUX_SECURITY_KEYS = ("linux_updates", "linux_firewall", "luks")


def linux_shaped(security: Any) -> bool:
    return isinstance(security, dict) and any(k in security for k in LINUX_SECURITY_KEYS)


def reported_family(inv: dict[str, Any]) -> OsFamily | None:
    """The family one sync's mapped inventory claims (its os dict, else Linux-shaped security data)."""
    family = linux_os.os_family(inv.get("os"))
    if family is None and linux_shaped(inv.get("security")):
        family = "linux"
    return family


def template_family(templates: list[str] | None) -> OsFamily | None:
    """windows / linux when the host has exactly one of the two Orbit OS templates; None when it has both, neither,
    or the templates are not known."""
    found = {TEMPLATES[t] for t in templates or [] if t in TEMPLATES}
    return next(iter(found)) if len(found) == 1 else None


def pinned_family(device: Device) -> OsFamily | None:
    os_ = device.os if isinstance(device.os, dict) else None
    if not os_ or os_.get(SOURCE_KEY) != SOURCE_ADMIN:
        return None
    return linux_os.os_family(os_)


def pin(device: Device, family: OsFamily) -> None:
    """An admin's choice: the device keeps this family whatever later reports say (until another decision)."""
    device.os = {**(device.os if isinstance(device.os, dict) else {}), FAMILY_KEY: family, SOURCE_KEY: SOURCE_ADMIN}


def _windows_updater_seen(db: Session, device: Device) -> bool:
    if device.id is None:
        return False
    q = select(AgentUpdateStatus.id).where(
        AgentUpdateStatus.device_id == device.id, AgentUpdateStatus.last_check_at.is_not(None)
    )
    return db.scalar(q.limit(1)) is not None


def _drop_conflicting(inv: dict[str, Any], keep: OsFamily | None) -> None:
    """Remove from this sync what would move the device to the other family."""
    inv.pop("os", None)
    inv.pop("os_desktop", None)
    sec = inv.get("security")
    if isinstance(sec, dict) and (linux_shaped(sec) != (keep == "linux")):
        inv.pop("security", None)


def settle(
    db: Session,
    device: Device,
    inv: dict[str, Any],
    host_id: str,
    host_name: str,
    templates: list[str] | None,
) -> OsFamily | None:
    """Apply the family rule to one sync's mapped inventory of `device` (changes `inv` in place: what must not be
    applied is removed). Returns the family the device has after the sync (None: not known)."""
    reported = reported_family(inv)
    current = linux_os.os_family(device.os)
    pinned = pinned_family(device)
    if reported is None:
        return current
    if pinned is not None:
        if reported == pinned:
            os_ = inv.get("os")
            if isinstance(os_, dict):
                inv["os"] = {**os_, FAMILY_KEY: pinned, SOURCE_KEY: SOURCE_ADMIN}
            return pinned
        _drop_conflicting(inv, pinned)
        identity.record_os_claim(db, device, reported, pinned, host_id, host_name, inv, "an admin chose it")
        return pinned
    template = template_family(templates)
    if current is None:
        if template is not None and template != reported:
            # The first report contradicts the host's Orbit template (its registration metadata).
            _drop_conflicting(inv, template)
            reason = f"its Zabbix template is {TEMPLATE_NAME[template]}"
            identity.record_os_claim(db, device, reported, template, host_id, host_name, inv, reason)
            return None
        return reported
    if reported == current:
        return current
    updater = current == "windows" and _windows_updater_seen(db, device)
    if template == reported and not updater:
        db.add(
            Event(
                severity="warning",
                kind=identity.OS_EVENT,
                title=(
                    f"{device.hostname} now runs {LABEL[reported]} (was {LABEL[current]}); its Zabbix template agrees"
                )[:255],
                device_id=device.id,
            )
        )
        return reported
    _drop_conflicting(inv, current)
    if updater:
        reason = "its Windows updater has checked in"
    elif template == current:
        reason = f"its Zabbix template is {TEMPLATE_NAME[current]}"
    else:
        reason = "nothing else confirms it"
    identity.record_os_claim(db, device, reported, current, host_id, host_name, inv, reason)
    return current


TEMPLATE_NAME: dict[str, str] = {family: name for name, family in TEMPLATES.items()}
