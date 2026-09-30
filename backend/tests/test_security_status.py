"""Security status from agent 0.2.4 (risk.py status rules, routers/fleet_security.py): disk encryption, screen lock,
Windows Firewall per profile and local admin accounts, their issues with the fix text, the Security page's counts
(with "not reported" for older agents) and the device page's issue list."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from control_helpers import dev_id
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import risk
from app.models import Device

NOW = datetime(2026, 9, 30, 6, 0, tzinfo=UTC)
NEW_FIELDS = ("bitlocker", "local_admins", "screen_lock", "firewall")
GOOD: dict[str, Any] = {
    "bitlocker": {
        "volumes": [{"drive": "C:", "protection": "on", "status": "FullyEncrypted", "method": "XtsAes128"}],
        "system_drive": "on",
    },
    "local_admins": [
        {"name": "Administrator", "kind": "user", "source": "local"},
        {"name": "itadmin", "kind": "user", "source": "local"},
    ],
    "screen_lock": {"enabled": True, "timeout_seconds": 600, "source": "policy"},
    "firewall": {"domain": True, "private": True, "public": True},
}


def kinds(issues: list[dict[str, Any]]) -> dict[str, str]:
    return {i["kind"]: i["severity"] for i in issues}


def test_nothing_reported_means_no_issue() -> None:
    assert risk.status_issues("pc", {}, {}) == []
    assert risk.status_issues("pc", None, None) == []
    assert risk.encryption_state({}) == "not_reported"
    assert risk.screen_lock({}) == ("not_reported", None)
    assert risk.firewall_state({}) == ("not_reported", [])
    assert risk.admins_state({}) == "not_reported"
    assert risk.status_issues("pc", GOOD, {}) == []


def test_disk_encryption() -> None:
    off = {**GOOD, "bitlocker": {"volumes": [{"drive": "C:", "protection": "off"}], "system_drive": "off"}}
    (issue,) = risk.status_issues("pc", off, {"chassis": "desktop"})
    assert (issue["kind"], issue["severity"], issue["title"]) == ("disk_not_encrypted", "warning", "Disk not encrypted")
    assert "Fix: Turn on BitLocker" in issue["detail"]
    # A laptop leaves the office: critical.
    assert kinds(risk.status_issues("pc", off, {"chassis": "Laptop"})) == {"disk_not_encrypted": "critical"}
    unknown = {**GOOD, "bitlocker": {"volumes": [], "system_drive": "unknown"}}
    assert risk.status_issues("pc", unknown, {}) == [] and risk.encryption_state(unknown) == "unknown"
    assert risk.encryption_volumes(off) == [{"drive": "C:", "protection": "off", "status": None, "method": None}]
    # A Windows without BitLocker at all counts as not encrypted, with its own fix.
    none = {**GOOD, "bitlocker": {"volumes": [], "system_drive": "unknown", "reason": "not_installed"}}
    assert risk.encryption_state(none) == "off"
    (missing,) = risk.status_issues("server", none, {})
    assert "This Windows has no BitLocker" in missing["detail"] and "add the BitLocker feature" in missing["detail"]
    denied = {**GOOD, "bitlocker": {"volumes": [], "system_drive": "unknown", "reason": "access_denied"}}
    assert risk.encryption_state(denied) == "unknown"


def test_screen_lock() -> None:
    def lock(enabled: bool | None, seconds: int | None) -> dict[str, Any]:
        return {**GOOD, "screen_lock": {"enabled": enabled, "timeout_seconds": seconds, "source": "user"}}

    assert risk.screen_lock(lock(True, 900)) == ("ok", 15)  # exactly 15 minutes is fine
    assert risk.screen_lock(lock(True, 901)) == ("long", 16)
    assert risk.screen_lock(lock(False, None)) == ("off", None)
    assert risk.screen_lock(lock(True, 0)) == ("off", None)  # a timeout of 0 = never
    assert risk.screen_lock(lock(None, None)) == ("unknown", None)
    assert risk.screen_lock(lock(True, None)) == ("ok", None)

    (long,) = risk.status_issues("pc", lock(True, 1800), {})
    assert (long["kind"], long["severity"], long["title"]) == (
        "screen_lock_off",
        "warning",
        "Screen locks only after 30 minutes",
    )
    assert "Fix: Set the screen to lock after 15 minutes or less" in long["detail"]
    (off,) = risk.status_issues("pc", lock(False, None), {})
    assert off["title"] == "Screen lock is off"
    some = {
        **GOOD,
        "screen_lock": {
            "enabled": False,
            "timeout_seconds": None,
            "source": "user",
            "users_checked": 3,
            "users_without_lock": 1,
        },
    }
    assert "1 of the 3 signed-in users have no screen lock" in risk.status_issues("pc", some, {})[0]["detail"]
    # Nobody sits at a rack server's console: info only.
    assert kinds(risk.status_issues("rdp_server", lock(False, None), {})) == {"screen_lock_off": "info"}


def test_firewall_per_profile() -> None:
    public_off = {**GOOD, "firewall": {"domain": True, "private": True, "public": False}}
    (issue,) = risk.status_issues("pc", public_off, {})
    assert (issue["kind"], issue["severity"], issue["title"]) == (
        "firewall_off",
        "warning",
        "Windows Firewall off (Public)",
    )
    assert "off for the Public profile" in issue["detail"] and "Fix: Turn Windows Firewall back on" in issue["detail"]
    two = {**GOOD, "firewall": {"domain": False, "private": False, "public": True}}
    assert risk.status_issues("pc", two, {})[0]["title"] == "Windows Firewall off (Domain, Private)"
    every = {**GOOD, "firewall": {"domain": False, "private": False, "public": False}}
    assert kinds(risk.status_issues("pc", every, {})) == {"firewall_off": "critical"}
    # Off only for a profile not in use now (Domain on a workgroup PC): info.
    idle = {**GOOD, "firewall": {"domain": False, "private": True, "public": True, "active": ["private"]}}
    (idle_issue,) = risk.status_issues("pc", idle, {})
    assert (
        idle_issue["severity"] == "info" and "not in use now: this PC is on a Private network" in idle_issue["detail"]
    )
    in_use = {**GOOD, "firewall": {"domain": True, "private": False, "public": True, "active": ["private"]}}
    assert kinds(risk.status_issues("pc", in_use, {})) == {"firewall_off": "warning"}
    partial = {**GOOD, "firewall": {"domain": None, "private": True, "public": True}}
    assert risk.firewall_state(partial) == ("unknown", []) and risk.status_issues("pc", partial, {}) == []


def test_too_many_local_admins() -> None:
    names = ["Administrator", "itadmin", "ramesh", "Domain Admins"]
    admins = {
        **GOOD,
        "local_admins": [{"name": n, "kind": "group" if " " in n else "user", "source": "local"} for n in names],
    }
    (issue,) = risk.status_issues("pc", admins, {})
    assert (issue["kind"], issue["severity"], issue["title"]) == (
        "too_many_admins",
        "warning",
        "4 local admin accounts",
    )
    assert "Administrator, itadmin, ramesh, Domain Admins" in issue["detail"]
    assert f"More than {risk.MAX_LOCAL_ADMINS} accounts" in issue["detail"]
    assert risk.admins_state(GOOD) == "ok"
    # null = the agent could not read the group: unknown, no issue.
    assert risk.admins_state({**GOOD, "local_admins": None}) == "unknown"
    assert risk.status_issues("pc", {**GOOD, "local_admins": None}, {}) == []
    # Junk entries are ignored.
    assert risk.local_admins({"local_admins": [{"name": " "}, "x", {"name": "a", "kind": "?", "source": "?"}]}) == [
        {"name": "a", "kind": "user", "source": "unknown"}
    ]


def test_security_issues_include_the_status_rules() -> None:
    sec = {**GOOD, "firewall": {"domain": True, "private": True, "public": False}}
    assert "firewall_off" in kinds(risk.security_issues("pc", [], sec, {}, NOW))


def _set_status(c: TestClient, values: dict[str, dict[str, Any] | None]) -> int:
    """Clears the agent 0.2.4 fields on every device, then sets them on the given hostnames. Returns the number of
    devices the Security page checks."""
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        for d in db.scalars(select(Device)):
            if isinstance(d.security, dict) and any(k in d.security for k in NEW_FIELDS):
                d.security = {k: v for k, v in d.security.items() if k not in NEW_FIELDS}
        for host, fields in values.items():
            d = db.scalar(select(Device).where(Device.hostname == host))
            assert d is not None, host
            d.security = {**(d.security or {}), **(fields or {})}
        db.commit()
    return int(c.get("/api/security").json()["totals"]["devices"])


def test_fleet_counts_and_issues(admin: TestClient) -> None:
    total = _set_status(
        admin,
        {
            "HO-R1-PC01": GOOD,
            "HO-R1-PC02": {**GOOD, "bitlocker": {"volumes": [], "system_drive": "off"}},
            "HO-R1-PC03": {**GOOD, "screen_lock": {"enabled": False, "timeout_seconds": None, "source": "none"}},
            "HO-R1-PC04": {**GOOD, "screen_lock": {"enabled": True, "timeout_seconds": 3600, "source": "user"}},
            "HO-R1-PC05": {**GOOD, "firewall": {"domain": True, "private": False, "public": True}},
            "HO-R1-PC06": {
                **GOOD,
                "local_admins": [{"name": n, "kind": "user", "source": "local"} for n in ("a", "b", "c")],
            },
        },
    )
    body = admin.get("/api/security").json()
    assert body["encryption"] == {"encrypted": 5, "not_encrypted": 1, "unknown": 0, "not_reported": total - 6}
    assert body["screen_lock"] == {
        "ok": 4,
        "off": 1,
        "long": 1,
        "unknown": 0,
        "not_reported": total - 6,
        "max_minutes": risk.SCREEN_LOCK_MAX_MINUTES,
    }
    assert body["firewall"] == {"on": 5, "off": 1, "unknown": 0, "not_reported": total - 6}
    assert body["local_admins"] == {
        "ok": 5,
        "too_many": 1,
        "unknown": 0,
        "not_reported": total - 6,
        "limit": risk.MAX_LOCAL_ADMINS,
    }
    found = {(i["hostname"], i["kind"]) for i in body["issues"]}
    assert {
        ("HO-R1-PC02", "disk_not_encrypted"),
        ("HO-R1-PC03", "screen_lock_off"),
        ("HO-R1-PC04", "screen_lock_off"),
        ("HO-R1-PC05", "firewall_off"),
        ("HO-R1-PC06", "too_many_admins"),
    } <= found
    assert not any(h == "HO-R1-PC01" and k in ("disk_not_encrypted", "firewall_off") for h, k in found)


def test_device_page_lists_the_status_issues(admin: TestClient) -> None:
    _set_status(admin, {"HO-R1-PC05": {**GOOD, "firewall": {"domain": True, "private": False, "public": True}}})
    detail = admin.get(f"/api/devices/{dev_id(admin, 'HO-R1-PC05')}").json()
    issue = next(i for i in detail["security_issues"] if i["kind"] == "firewall_off")
    assert issue["title"] == "Windows Firewall off (Private)" and issue["severity"] == "warning"
