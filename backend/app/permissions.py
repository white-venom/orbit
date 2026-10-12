"""Permission catalog and role helpers."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .models import User

CATALOG: list[dict[str, Any]] = [
    {"key": "devices.view", "label": "View devices, PCs and servers", "group": "Devices", "phase": 1},
    {"key": "devices.manage", "label": "Add, approve, move and retire devices", "group": "Devices", "phase": 1},
    {
        "key": "devices.install",
        "label": "Install Orbit on PCs (install codes, installer downloads)",
        "group": "Devices",
        "phase": 2,
    },
    {"key": "rdp.view", "label": "View RDP sessions and history", "group": "RDP", "phase": 1},
    {"key": "lines.view", "label": "View internet lines", "group": "Network", "phase": 1},
    {"key": "networks.view", "label": "View networks and IP ranges", "group": "Network", "phase": 1},
    {"key": "firewalls.view", "label": "View firewall stats", "group": "Firewalls", "phase": 1},
    # Phase 2 control rights. Every control action also needs the device in the user's *manage* scope and a
    # fresh step-up confirmation (control.py). Managing the script and software library stays super admin only.
    {"key": "remote.view", "label": "See a PC's screen (view only)", "group": "Remote", "phase": 2},
    {
        "key": "remote.control",
        "label": "Full remote control: desktop, terminal and files",
        "group": "Remote",
        "phase": 2,
    },
    {"key": "remote.screenshot", "label": "Take a screenshot of a PC's screen", "group": "Remote", "phase": 2},
    {"key": "power.control", "label": "Restart, shut down, sleep and wake PCs", "group": "Power", "phase": 2},
    {
        "key": "power.schedule",
        "label": 'Create and change power schedules ("Run now" switches PCs off at once)',
        "group": "Power",
        "phase": 2,
    },
    {"key": "scripts.run", "label": "Run scripts from the library on PCs", "group": "Scripts and software", "phase": 2},
    {
        "key": "software.install",
        "label": "Install software from the library on PCs",
        "group": "Scripts and software",
        "phase": 2,
    },
    # Phase 2b.
    {"key": "messages.send", "label": "Send a pop-up message to PCs", "group": "Remote", "phase": 2},
    {
        "key": "updates.install",
        "label": "Install Windows updates on PCs",
        "group": "Scripts and software",
        "phase": 2,
    },
    # Personal / sensitive data: one switch each.
    {"key": "reports.work_hours", "label": "See work hours per user", "group": "Reports", "phase": 2},
    {"key": "reports.app_usage", "label": "See app usage per user", "group": "Reports", "phase": 2},
    {
        "key": "reports.compliance",
        "label": "See and download the compliance report",
        "group": "Reports",
        "phase": 2,
    },
    # The copy-paste report (app/clipboard.py): what was copied, by whom, from which app; files copied to USB drives.
    {
        "key": "reports.clipboard",
        "label": "See the copy-paste report (what was copied, by whom; files copied to USB)",
        "group": "Reports",
        "phase": 3,
    },
    {"key": "audit.view", "label": "View the audit log", "group": "Admin", "phase": 2},
    # Phase 3 restrictions (USB, downloads, copy-paste...). Editing profiles and the emergency pause stay super admin
    # only (they reach every PC). Assign and unlock also need the device / room / branch in the user's manage scope
    # and a fresh step-up confirmation (app/restrictions.py).
    {
        "key": "restrictions.view",
        "label": "See restrictions and compliance (USB, downloads, copy-paste)",
        "group": "Restrictions",
        "phase": 3,
    },
    {
        "key": "restrictions.assign",
        "label": "Give rooms and PCs a restriction profile or an exception, and apply it now",
        "group": "Restrictions",
        "phase": 3,
    },
    {
        "key": "restrictions.unlock",
        "label": "Unlock a restriction on a PC for a short time (with a reason)",
        "group": "Restrictions",
        "phase": 3,
    },
    {"key": "firewall.control", "label": "Change firewall rules and block IPs", "group": "Firewalls", "phase": 4},
    {"key": "alerts.view", "label": "See alerts", "group": "Alerts", "phase": 2},
    {"key": "alerts.manage", "label": "Acknowledge, resolve and mute alerts", "group": "Alerts", "phase": 2},
    # PC placement (app/placement.py): PCs in the wrong room or used in the wrong role. Actions also need the device
    # in the user's manage scope (and a new room in scope for "Change its room").
    {"key": "placement.view", "label": "See PC placement: wrong room and wrong role", "group": "Placement", "phase": 2},
    {
        "key": "placement.manage",
        "label": "Act on wrong-room PCs (move back, change room, allow for a while) and set room IP ranges",
        "group": "Placement",
        "phase": 2,
    },
]

ALL_PERMISSIONS: list[str] = [p["key"] for p in CATALOG]
MAX_SUPER_ADMINS = 2

# Renamed rights. The old key is still accepted on input for one release (mapped to the new one) and in stored
# rows that migration 0013 has not rewritten yet. Remove after the next release.
LEGACY_PERMISSIONS: dict[str, str] = {"remote.connect": "remote.control"}


def normalize_permissions(values: Iterable[str] | None) -> list[str]:
    """Sorted, unique, with renamed keys mapped to their new names."""
    return sorted({LEGACY_PERMISSIONS.get(v, v) for v in values or []})


def effective_permissions(user: User) -> list[str]:
    if user.role == "super_admin":
        return list(ALL_PERMISSIONS)
    have = set(normalize_permissions(user.permissions))
    return [p for p in ALL_PERMISSIONS if p in have]


def has_permission(user: User, permission: str) -> bool:
    return user.role == "super_admin" or permission in normalize_permissions(user.permissions)


def effective_scope(user: User) -> dict[str, Any]:
    if user.role == "super_admin":
        return {"all": True, "branch_ids": [], "room_ids": []}
    scope = user.scope or {}
    return {
        "all": bool(scope.get("all", False)),
        "branch_ids": sorted({int(x) for x in scope.get("branch_ids", [])}),
        "room_ids": sorted({int(x) for x in scope.get("room_ids", [])}),
    }
