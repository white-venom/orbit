"""Permission catalog and role helpers."""

from __future__ import annotations

from typing import Any

from .models import User

CATALOG: list[dict[str, Any]] = [
    {"key": "devices.view", "label": "View devices, PCs and servers", "group": "Devices", "phase": 1},
    {"key": "devices.manage", "label": "Add, approve, move and retire devices", "group": "Devices", "phase": 1},
    {"key": "rdp.view", "label": "View RDP sessions and history", "group": "RDP", "phase": 1},
    {"key": "lines.view", "label": "View internet lines", "group": "Network", "phase": 1},
    {"key": "networks.view", "label": "View networks and IP ranges", "group": "Network", "phase": 1},
    {"key": "firewalls.view", "label": "View firewall stats", "group": "Firewalls", "phase": 1},
    {"key": "remote.connect", "label": "Remote connect to a PC or server", "group": "Remote", "phase": 2},
    {"key": "remote.screenshot", "label": "Take a screenshot of a PC screen", "group": "Remote", "phase": 2},
    {"key": "power.control", "label": "Restart, shut down and wake PCs", "group": "Remote", "phase": 2},
    {"key": "audit.view", "label": "View the audit log", "group": "Admin", "phase": 2},
    {"key": "firewall.control", "label": "Change firewall rules and block IPs", "group": "Firewalls", "phase": 4},
]

ALL_PERMISSIONS: list[str] = [p["key"] for p in CATALOG]
MAX_SUPER_ADMINS = 2


def effective_permissions(user: User) -> list[str]:
    if user.role == "super_admin":
        return list(ALL_PERMISSIONS)
    have = set(user.permissions or [])
    return [p for p in ALL_PERMISSIONS if p in have]


def has_permission(user: User, permission: str) -> bool:
    return user.role == "super_admin" or permission in (user.permissions or [])


def effective_scope(user: User) -> dict[str, Any]:
    if user.role == "super_admin":
        return {"all": True, "branch_ids": [], "room_ids": []}
    scope = user.scope or {}
    return {
        "all": bool(scope.get("all", False)),
        "branch_ids": sorted({int(x) for x in scope.get("branch_ids", [])}),
        "room_ids": sorted({int(x) for x in scope.get("room_ids", [])}),
    }
