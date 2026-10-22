"""Request 143: which programs Remote tools and Cloud drives block is picked in the dashboard (items / custom), and the
PC's own hotspot is a setting apart from phone tethering. docs/policy-contract.md section 1; migration 0039."""

from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from conftest import db_url_for
from control_helpers import dev_id, step_up
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text

from alembic import command
from app import restriction_programs as rp
from app import restrictions as rx
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.db import BACKEND_DIR, make_engine
from app.models import Device, RestrictionState
from app.timeutil import utcnow

AGENT_COMMON = BACKEND_DIR.parent / "agent" / "policy" / "OrbitPolicy.Common.ps1"


def _until(days: float) -> str:
    return (utcnow() + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _db(c: TestClient) -> Any:
    return c.app.state.sessionmaker()  # type: ignore[attr-defined]


def _policy(c: TestClient, hostname: str) -> dict[str, Any]:
    with _db(c) as db:
        ctx = rx.PolicyContext.load(db, utcnow())
        d = db.scalar(select(Device).where(Device.hostname == hostname))
        return rx.device_policy(ctx, d)


def _engine(c: TestClient, hostname: str, new: bool) -> None:
    """new: the device's agent has reported the hotspot (PC Helper 0.7.2), so it gets the hotspot and the program
    lists; else it never has (an older PC Helper)."""
    with _db(c) as db:
        d = db.scalar(select(Device).where(Device.hostname == hostname))
        db.execute(
            delete(RestrictionState).where(RestrictionState.device_id == d.id, RestrictionState.setting == "hotspot")
        )
        if new:
            db.add(RestrictionState(device_id=d.id, setting="hotspot", mode="off", state="off"))
        db.commit()


# ---- the catalog and the agent's list ----------------------------------------------------------------------------


def _agent_catalog() -> dict[str, dict[str, str]]:
    """setting -> key -> name, read from the agent's catalog block (the agent's list is the source of truth)."""
    if not AGENT_COMMON.exists():  # a backend-only checkout (e.g. a container build)
        pytest.skip("agent/policy/OrbitPolicy.Common.ps1 is not next to the backend")
    src = AGENT_COMMON.read_text(encoding="utf-8-sig")
    block = src.split("# catalog:begin", 1)[1].split("# catalog:end", 1)[0]
    out: dict[str, dict[str, str]] = {}
    current = None
    for line in block.splitlines():
        m = re.match(r"\s*(remote_tools|cloud_drives)\s*=\s*\[ordered\]@\{", line)
        if m:
            current = m.group(1)
            out[current] = {}
            continue
        m = re.match(r"\s*'([a-z0-9_]+)'\s*=\s*@\{\s*name\s*=\s*'([^']+)'", line)
        if m and current:
            out[current][m.group(1)] = m.group(2)
    return out


def test_catalog_matches_the_agent() -> None:
    agent = _agent_catalog()
    assert set(agent) == set(rp.PROGRAM_CATALOG) == {"remote_tools", "cloud_drives"}
    for setting, progs in rp.PROGRAM_CATALOG.items():
        assert list(agent[setting]) == [p.key for p in progs], f"{setting}: the keys differ from the agent's list"
        assert agent[setting] == {p.key: p.label for p in progs}, f"{setting}: the names differ from the agent's list"
    assert len(rp.KEYS["remote_tools"]) >= 25 and "onedrive" in rp.KEYS["cloud_drives"]


def test_protected_programs_match_the_agent() -> None:
    if not AGENT_COMMON.exists():
        pytest.skip("agent/policy/OrbitPolicy.Common.ps1 is not next to the backend")
    src = AGENT_COMMON.read_text(encoding="utf-8-sig")
    block = src.split("$script:PolProtectedExe = @(", 1)[1].split(")", 1)[0]
    assert set(re.findall(r"'([^']+)'", block)) == rp.PROTECTED_EXE


def test_catalog_in_the_api(admin: TestClient) -> None:
    cat = {c["key"]: c for c in admin.get("/api/restrictions/summary").json()["catalog"]}
    rt = cat["remote_tools"]
    assert [p["key"] for p in rt["programs"]] == list(rp.KEYS["remote_tools"]) and rt["max_custom"] == 50
    assert {p["group"] for p in rt["programs"]} == {"remote", "torrent"}
    assert cat["cloud_drives"]["programs"][0] == {
        "key": "onedrive",
        "label": "OneDrive",
        "group": "cloud",
        "group_label": "Cloud drives",
    }
    assert cat["tethering"]["label"] == "Phone tethering (USB)" and cat["hotspot"]["label"] == "This PC's own hotspot"
    assert "programs" not in cat["usb_storage"] or cat["usb_storage"]["programs"] is None


# ---- validation ---------------------------------------------------------------------------------------------------


def test_items_and_custom_validation() -> None:
    e = rx.clean_entry("remote_tools", {"mode": "enforce", "value": "blocked", "items": ["teamviewer", "anydesk"]})
    assert e == {"mode": "enforce", "value": "blocked", "items": ["anydesk", "teamviewer"]}  # catalog order
    # Left out, or every program ticked: no items (= every program, also ones added to the catalog later).
    assert rx.clean_entry("remote_tools", {"mode": "enforce", "value": "blocked"}) == {
        "mode": "enforce",
        "value": "blocked",
    }
    every = list(rp.KEYS["cloud_drives"])
    assert "items" not in rx.clean_entry("cloud_drives", {"mode": "report", "value": "blocked", "items": every})
    assert rx.clean_entry("cloud_drives", {"mode": "enforce", "value": "blocked", "items": []})["items"] == []
    with pytest.raises(ValueError, match="Unknown programs: nope"):
        rx.clean_entry("remote_tools", {"mode": "enforce", "value": "blocked", "items": ["anydesk", "nope"]})
    with pytest.raises(ValueError, match="list"):
        rx.clean_entry("remote_tools", {"mode": "enforce", "value": "blocked", "items": "anydesk"})
    own = [{"name": " Office  VPN ", "exe": "VPNTool.exe"}, {"name": "Same file", "exe": "vpntool.EXE"}]
    e = rx.clean_entry("remote_tools", {"mode": "enforce", "value": "blocked", "custom": own})
    assert e["custom"] == [{"name": "Office VPN", "exe": "VPNTool.exe"}]  # spaces tidied, the second copy dropped
    for name, exe, why in [
        ("Tool", "C:\\Tools\\tool.exe", "without a folder"),
        ("Tool", "..\\tool.exe", "without a folder"),
        ("Tool", "tool.bat", "ending in .exe"),
        ("Tool", "a" * 61 + ".exe", "at most 64"),
        ("Tool", ".exe", "ending in .exe"),
        ("Bad<name>", "tool.exe", "letters, digits"),
        ("", "tool.exe", "give it a name"),
        ("Tool", "", ".exe file name"),
        ("Shell", "Explorer.exe", "Windows or Orbit program"),
        ("Orbit", "zabbix_agent2.exe", "Windows or Orbit program"),
        ("Mesh", "MeshAgent.exe", "Windows or Orbit program"),
    ]:
        with pytest.raises(ValueError, match=why):
            rx.clean_entry(
                "remote_tools", {"mode": "enforce", "value": "blocked", "custom": [{"name": name, "exe": exe}]}
            )
    many = [{"name": f"P{i}", "exe": f"p{i}.exe"} for i in range(51)]
    with pytest.raises(ValueError, match="at most 50"):
        rx.clean_entry("cloud_drives", {"mode": "enforce", "value": "blocked", "custom": many})
    # Other settings never carry program lists.
    assert "items" not in rx.clean_entry("usb_storage", {"mode": "off", "value": "blocked", "items": ["anydesk"]})


def test_stored_entries_never_get_weaker() -> None:
    # A saved list that is odd now (a program taken off the catalog, a bad own entry) reads back without failing.
    e = rx.stored_entry(
        "remote_tools",
        {
            "mode": "enforce",
            "value": "blocked",
            "items": ["anydesk", "gone_tool"],
            "custom": [{"name": "x", "exe": "x"}],
        },
    )
    assert e == {"mode": "enforce", "value": "blocked", "items": ["anydesk"]}
    assert "items" not in rx.stored_entry("remote_tools", {"mode": "enforce", "value": "blocked", "items": "odd"})


def test_loosening_with_program_lists() -> None:
    def rt(items: list[str] | None, *own: str) -> dict[str, Any]:
        e: dict[str, Any] = {"mode": "enforce", "value": "blocked", "items": items}
        e["custom"] = [{"name": x, "exe": x} for x in own]
        return e

    assert rx.is_looser("remote_tools", rt(None), rt(["anydesk"]))  # programs unticked
    assert not rx.is_looser("remote_tools", rt(["anydesk"]), rt(None))  # every program: stricter
    assert not rx.is_looser("remote_tools", rt(["anydesk"]), rt(["anydesk", "teamviewer"]))
    assert rx.is_looser("remote_tools", rt(["anydesk"], "a.exe"), rt(["anydesk"]))  # an own program removed
    assert not rx.is_looser("remote_tools", rt(["anydesk"]), rt(["anydesk"], "a.exe"))
    assert rx.is_looser("remote_tools", rt(None), {"mode": "enforce", "value": "allowed"})
    assert rp.blocked_count("remote_tools", rt(["anydesk"])) == (1, len(rp.KEYS["remote_tools"]))


# ---- hotspot: apart from tethering, never weaker for profiles saved before ----------------------------------------


def test_hotspot_inherits_tethering() -> None:
    old = {"tethering": {"mode": "enforce", "value": "blocked"}}
    assert rx.clean_settings(old)["hotspot"] == {"mode": "enforce", "value": "blocked"}
    assert rx.profile_entry(old, "hotspot") == {"mode": "enforce", "value": "blocked"}
    both = {"tethering": {"mode": "enforce", "value": "blocked"}, "hotspot": {"mode": "report", "value": "allowed"}}
    assert rx.clean_settings(both)["hotspot"] == {"mode": "report", "value": "allowed"}
    assert rx.clean_settings({})["hotspot"]["mode"] == "off"
    standard = next(v for n, _, v in rx.DEFAULT_PROFILES if n == rx.STANDARD)
    assert standard["hotspot"] == {"mode": "report", "value": "blocked"}


def test_policy_contents_and_old_agents(admin: TestClient) -> None:
    step_up(admin, DEV_ADMIN_PASSWORD)
    settings = {
        "remote_tools": {
            "mode": "enforce",
            "value": "blocked",
            "items": ["anydesk", "teamviewer"],
            "custom": [{"name": "Office VPN tool", "exe": "VPNTool.exe"}],
        },
        "cloud_drives": {"mode": "enforce", "value": "blocked"},
        "tethering": {"mode": "enforce", "value": "blocked"},
        "hotspot": {"mode": "enforce", "value": "allowed"},
    }
    r = admin.post("/api/restrictions/profiles", json={"name": "Programs", "settings": settings})
    assert r.status_code == 201, r.text
    out = r.json()["settings"]
    assert out["remote_tools"]["items"] == ["anydesk", "teamviewer"]
    assert out["remote_tools"]["custom"] == [{"name": "Office VPN tool", "exe": "VPNTool.exe"}]
    assert out["cloud_drives"]["items"] is None and out["cloud_drives"]["custom"] == []
    pid = r.json()["id"]
    pc = dev_id(admin, "BR2-R1-PC02")
    admin.post("/api/restrictions/assignments", json={"target": "device", "target_id": pc, "profile_id": pid})

    # An agent that has not reported the hotspot yet (PC Helper before 0.7.2): no hotspot, no program lists, the
    # same entry as before request 143 (it blocks its whole built-in list; its tethering covers the hotspot).
    _engine(admin, "BR2-R1-PC02", new=False)
    old = _policy(admin, "BR2-R1-PC02")["settings"]
    assert "hotspot" not in old and old["remote_tools"] == {"mode": "enforce", "value": "blocked"}
    _engine(admin, "BR2-R1-PC02", new=True)
    new = _policy(admin, "BR2-R1-PC02")["settings"]
    assert new["remote_tools"] == {
        "mode": "enforce",
        "value": "blocked",
        "items": ["anydesk", "teamviewer"],
        "custom": [{"name": "Office VPN tool", "exe": "VPNTool.exe"}],
    }
    assert new["cloud_drives"] == {"mode": "enforce", "value": "blocked"}  # every program: nothing extra sent
    assert new["hotspot"] == {"mode": "enforce", "value": "allowed"}
    assert new["tethering"] == {"mode": "enforce", "value": "blocked"}

    # The device page shows the lists in force.
    detail = admin.get(f"/api/restrictions/devices/{pc}").json()
    row = next(s for s in detail["settings"] if s["key"] == "remote_tools")
    assert row["items"] == ["anydesk", "teamviewer"] and row["custom"][0]["exe"] == "VPNTool.exe"


def test_exception_with_program_lists(admin: TestClient) -> None:
    step_up(admin, DEV_ADMIN_PASSWORD)
    pc = dev_id(admin, "BR2-R1-PC02")
    _engine(admin, "BR2-R1-PC02", new=True)
    body = {
        "setting": "remote_tools",
        "mode": "enforce",
        "value": "blocked",
        "items": ["anydesk"],
        "custom": [{"name": "Chat tool", "exe": "chat.exe"}],
        "note": "Dealer needs TeamViewer for the broker's support",
        "until": _until(3),
    }
    r = admin.post(f"/api/restrictions/devices/{pc}/exceptions", json=body)
    assert r.status_code == 201, r.text
    assert r.json()["items"] == ["anydesk"] and r.json()["custom"] == [{"name": "Chat tool", "exe": "chat.exe"}]
    pol = _policy(admin, "BR2-R1-PC02")["settings"]["remote_tools"]
    assert pol["items"] == ["anydesk"] and pol["custom"] == [{"name": "Chat tool", "exe": "chat.exe"}]
    listed = admin.get(f"/api/restrictions/exceptions?device_id={pc}").json()
    assert listed[0]["items"] == ["anydesk"]
    bad = {**body, "custom": [{"name": "Shell", "exe": "cmd.exe"}]}
    r = admin.post(f"/api/restrictions/devices/{pc}/exceptions", json=bad)
    assert r.status_code == 422 and "Windows or Orbit program" in r.text
    r = admin.post(f"/api/restrictions/devices/{pc}/exceptions", json={**body, "items": ["nope"]})
    assert r.status_code == 422 and "Unknown programs" in r.text
    # The exception for another setting stores no program lists.
    r = admin.post(
        f"/api/restrictions/devices/{pc}/exceptions",
        json={"setting": "hotspot", "mode": "enforce", "value": "blocked", "note": "Lab PC", "until": _until(1)},
    )
    assert r.status_code == 201 and r.json()["items"] is None


# ---- migration 0039 -----------------------------------------------------------------------------------------------


def _cfg(url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    cfg.attributes["configure_logger"] = False
    return cfg


def test_migration_0039_hotspot_and_programs(tmp_path: Path) -> None:
    url = db_url_for(tmp_path, "m39.db")
    cfg = _cfg(url)
    command.upgrade(cfg, "0038")
    engine = make_engine(url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO restriction_profiles (name, description, settings, version, created_by, created_at, "
                "updated_by, updated_at) VALUES ('Old', '', :s, 1, 'admin', CURRENT_TIMESTAMP, 'admin', "
                "CURRENT_TIMESTAMP)"
            ),
            {"s": json.dumps({"tethering": {"mode": "enforce", "value": "blocked"}, "usb_storage": {"mode": "off"}})},
        )
        conn.execute(
            text(
                "INSERT INTO devices (device_key, serial, hostname, type, state, discovered_by, created_at, "
                "power_protect, trading_pc) VALUES ('KEY-1', 'KEY-1', 'PC-1', 'pc', 'approved', 'agent', "
                "CURRENT_TIMESTAMP, false, false)"
            )
        )
        dev = conn.execute(text("SELECT id FROM devices")).scalar_one()
        conn.execute(
            text(
                "INSERT INTO restriction_exceptions (device_id, setting, mode, value, ssids, sites, note, until, "
                "created_by, created_at, updated_at) VALUES (:d, 'tethering', 'enforce', 'allowed', '[]', '[]', "
                "'Needs the phone', CURRENT_TIMESTAMP, 'admin', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            ),
            {"d": dev},
        )
    engine.dispose()

    command.upgrade(cfg, "0039")
    engine = make_engine(url)
    with engine.connect() as conn:
        settings = json.loads(conn.execute(text("SELECT settings FROM restriction_profiles")).scalar_one())
        assert settings["hotspot"] == {"mode": "enforce", "value": "blocked"}  # never weaker than before
        rows = conn.execute(
            text("SELECT setting, mode, value, note FROM restriction_exceptions ORDER BY setting")
        ).all()
        assert [tuple(r) for r in rows] == [
            ("hotspot", "enforce", "allowed", "Needs the phone"),
            ("tethering", "enforce", "allowed", "Needs the phone"),
        ]
        assert conn.execute(text("SELECT programs FROM restriction_exceptions")).all()[0][0] is None
    engine.dispose()

    command.downgrade(cfg, "0038")
    engine = make_engine(url)
    with engine.connect() as conn:
        settings = json.loads(conn.execute(text("SELECT settings FROM restriction_profiles")).scalar_one())
        assert "hotspot" not in settings and settings["tethering"]["value"] == "blocked"
        assert [r[0] for r in conn.execute(text("SELECT setting FROM restriction_exceptions")).all()] == ["tethering"]
    engine.dispose()
    command.upgrade(cfg, "head")
