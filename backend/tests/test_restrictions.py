"""Phase 3 restrictions (app/restrictions.py, routers/restrictions.py, docs/policy-contract.md): the default profiles,
precedence and exceptions, unlocks and their expiry, the change window for Trading PCs, the agent's GET /agent/policy
(identity rules, format, policy_version), the orbit.policy loop (states, events without spam, blocked items, old
agents), rights + scope + step-up + audit, the emergency pause, "Apply now", the Security tile, the compliance Excel
sheets and migration 0017."""

from __future__ import annotations

import base64
import io
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from conftest import STAFF_PASSWORD, db_url_for, login, make_settings, room_id, staff_client
from control_helpers import audit_rows, dev_id, link_devices, run_jobs, step_up
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import inspect, select, text

from alembic import command
from app import restrictions as rx
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.db import BACKEND_DIR, make_engine
from app.main import create_app
from app.mesh import CommandResult
from app.models import (
    AgentUpdateStatus,
    ControlJob,
    Device,
    Event,
    RestrictionAssignment,
    RestrictionBlocked,
    RestrictionDeviceStatus,
    RestrictionProfile,
    RestrictionState,
    RestrictionStateChange,
    RestrictionUnlock,
)
from app.providers.demo import DEMO_TRADING_PC
from app.setup import identity_hash
from app.timeutil import utcnow

SECRET = "ab" * 32
AUTH = {"Authorization": f"Orbit-Agent {SECRET}"}


def _until(days: float) -> str:
    return (utcnow() + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _db(c: TestClient) -> Any:
    return c.app.state.sessionmaker()  # type: ignore[attr-defined]


def _device(c: TestClient, hostname: str) -> Device:
    with _db(c) as db:
        d = db.scalar(select(Device).where(Device.hostname == hostname))
        assert d is not None
        return d


def _ctx(c: TestClient, now: datetime | None = None) -> tuple[Any, Any]:
    db = _db(c)
    return db, rx.PolicyContext.load(db, now or utcnow())


def _effective(c: TestClient, hostname: str) -> rx.Effective:
    db, ctx = _ctx(c)
    with db:
        d = db.scalar(select(Device).where(Device.hostname == hostname))
        return ctx.effective(d)


def _profile_id(c: TestClient, name: str) -> int:
    with _db(c) as db:
        pid = db.scalar(select(RestrictionProfile.id).where(RestrictionProfile.name == name))
        assert pid is not None
        return int(pid)


def _set_identity(c: TestClient, hostname: str, secret: str = SECRET) -> str:
    """Gives the device an update identity (as its updater would) and returns its device_key."""
    with _db(c) as db:
        d = db.scalar(select(Device).where(Device.hostname == hostname))
        row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == d.id))
        if row is None:
            row = AgentUpdateStatus(device_id=d.id, checks=0)
            db.add(row)
        row.secret_hash = identity_hash(secret)
        db.commit()
        return str(d.device_key)


# ---- defaults ---------------------------------------------------------------------------------------------------


def test_first_start_makes_report_only_profiles(tmp_path: Path) -> None:
    """A fresh (non-demo) install: the five example profiles, every setting report only, Standard office for everyone
    and the RDP profile for RDP hosts. Nothing is enforced until an admin says so."""
    settings = make_settings(tmp_path, auto_seed=False)
    with TestClient(create_app(settings)) as c, _db(c) as db:
        profiles = {p.name: p for p in db.scalars(select(RestrictionProfile))}
        assert set(profiles) == {
            "IT (open)",
            "Standard office",
            "Back office / KYC",
            "Dealer desk (Trading PC)",
            "RDP servers / shared PCs",
        }
        for p in profiles.values():
            assert set(p.settings) == set(rx.SETTING_KEYS)
            # Websites stays off: it has no site list until an admin writes one.
            assert {s["mode"] for k, s in p.settings.items() if k != "websites"} == {"report"}, p.name
            assert p.settings["websites"] == {"mode": "off", "value": "block", "sites": []}
        a = rx.Assignments.load(db)
        assert a.default == profiles["Standard office"].id
        assert a.rdp_hosts == profiles["RDP servers / shared PCs"].id
        std = profiles["Standard office"].settings
        assert std["usb_storage"]["value"] == "read_only" and std["downloads"]["value"] == "block_programs"
        assert profiles["Dealer desk (Trading PC)"].settings["downloads"]["value"] == "block_all"
        assert profiles["RDP servers / shared PCs"].settings["rdp_clipboard"]["value"] == "text_in"
        assert rx.ensure_defaults(db) is False  # never again once a profile exists


def test_setting_values_and_ssids() -> None:
    assert rx.check_value("screen_lock", "10") == "10" and rx.check_value("screen_lock", "off") == "off"
    for bad in ("0", "121", "ten"):
        with pytest.raises(ValueError):
            rx.check_value("screen_lock", bad)
    with pytest.raises(ValueError):
        rx.check_value("usb_storage", "sometimes")
    with pytest.raises(ValueError, match="at least one office network"):
        rx.clean_entry("wifi_office_only", {"mode": "enforce", "value": "on", "ssids": []})
    assert rx.clean_entry("wifi_office_only", {"mode": "report", "value": "on", "ssids": [" HO ", "HO", ""]})[
        "ssids"
    ] == ["HO"]
    with pytest.raises(ValueError):
        rx.clean_ssids(['bad"name'])
    with pytest.raises(ValueError):
        rx.clean_settings({"usb_storage": {"mode": "enforce", "value": "blocked"}, "printer": {"mode": "off"}})
    full = rx.clean_settings({"usb_storage": {"mode": "enforce", "value": "blocked"}})
    assert set(full) == set(rx.SETTING_KEYS) and full["cd_dvd"] == {"mode": "off", "value": "allowed"}


# ---- precedence, exceptions ------------------------------------------------------------------------------------


def test_precedence_default_branch_room_rdp_host_device(admin: TestClient) -> None:
    step_up(admin, DEV_ADMIN_PASSWORD)
    dealer, it = _profile_id(admin, "Dealer desk (Trading PC)"), _profile_id(admin, "IT (open)")
    assert _effective(admin, "BR1-R1-PC01").profile_name == "Standard office"  # the default
    assert _effective(admin, "BR1-R1-PC01").source == "default"
    with _db(admin) as db:
        br1 = db.scalar(select(Device).where(Device.hostname == "BR1-R1-PC01")).room.branch_id
    r = admin.post("/api/restrictions/assignments", json={"target": "branch", "target_id": br1, "profile_id": dealer})
    assert r.status_code == 200, r.text
    assert (_effective(admin, "BR1-R1-PC01").profile_name, _effective(admin, "BR1-R1-PC01").source) == (
        "Dealer desk (Trading PC)",
        "branch",
    )
    room = room_id(admin, "BR1", "R1")
    admin.post("/api/restrictions/assignments", json={"target": "room", "target_id": room, "profile_id": it})
    assert _effective(admin, "BR1-R1-PC01").source == "room" and _effective(admin, "BR1-R2-PC01").source == "branch"
    # An RDP server takes the RDP-host profile, even with a profile on its room.
    sr = room_id(admin, "HO", "SR")
    admin.post("/api/restrictions/assignments", json={"target": "room", "target_id": sr, "profile_id": it})
    rdp = _effective(admin, "HO-SR-RDP01")
    assert (rdp.profile_name, rdp.source) == ("RDP servers / shared PCs", "rdp_hosts")
    assert "rdp_clipboard" in rdp.settings and "rdp_clipboard" not in _effective(admin, "BR1-R1-PC01").settings
    assert _effective(admin, "HO-SR-FS01").source == "room"  # a plain server is no RDP host
    # The device's own profile wins over everything.
    pc = dev_id(admin, "BR1-R1-PC01")
    admin.post("/api/restrictions/assignments", json={"target": "device", "target_id": pc, "profile_id": dealer})
    assert _effective(admin, "BR1-R1-PC01").source == "device"
    # Clearing goes back one level.
    admin.post("/api/restrictions/assignments", json={"target": "device", "target_id": pc, "profile_id": None})
    assert _effective(admin, "BR1-R1-PC01").source == "room"
    tree = admin.get("/api/restrictions/assignments").json()
    b1 = next(b for b in tree["branches"] if b["id"] == br1)
    assert b1["profile_id"] == dealer and b1["effective"]["source"] == "branch"
    r1 = next(x for x in b1["rooms"] if x["id"] == room)
    assert r1["effective"] == {"profile_id": it, "profile_name": "IT (open)", "source": "room"} and r1["devices"] > 0
    rows = audit_rows(admin, "restrictions.assign")
    assert rows[0]["to"] == "Dealer desk (Trading PC)" and rows[0]["label"].startswith("Branch: ")
    assert rows[-1]["target"] == "device" and rows[-1]["to"] is None


def test_exception_replaces_one_setting(admin: TestClient) -> None:
    pc = dev_id(admin, "BR2-R1-PC02")
    body = {
        "setting": "usb_storage",
        "mode": "enforce",
        "value": "company_only",
        "note": "KYC scans to pendrive",
        "until": _until(7),
    }
    assert admin.post(f"/api/restrictions/devices/{pc}/exceptions", json=body).json()["code"] == "step_up_required"
    step_up(admin, DEV_ADMIN_PASSWORD)
    r = admin.post(f"/api/restrictions/devices/{pc}/exceptions", json=body)
    assert r.status_code == 201, r.text
    assert r.json()["value_label"] == "Company pendrives only"
    eff = _effective(admin, "BR2-R1-PC02")
    assert (
        eff.settings["usb_storage"]["source"] == "exception" and eff.settings["usb_storage"]["value"] == "company_only"
    )
    assert eff.settings["downloads"]["source"] == "default"
    # Not a setting of this PC (RDP hosts only), a bad value, an empty note
    bad = admin.post(f"/api/restrictions/devices/{pc}/exceptions", json={**body, "setting": "rdp_clipboard"})
    assert bad.status_code == 422
    assert admin.post(f"/api/restrictions/devices/{pc}/exceptions", json={**body, "value": "x"}).status_code == 422
    assert admin.post(f"/api/restrictions/devices/{pc}/exceptions", json={**body, "note": " a "}).status_code == 422
    detail = admin.get(f"/api/restrictions/devices/{pc}").json()
    usb = next(s for s in detail["settings"] if s["key"] == "usb_storage")
    assert usb["source"] == "exception" and usb["note"] == "KYC scans to pendrive" and detail["exceptions"]
    assert admin.delete(f"/api/restrictions/devices/{pc}/exceptions/usb_storage").status_code == 204
    assert _effective(admin, "BR2-R1-PC02").settings["usb_storage"]["source"] == "default"
    assert [r["result"] for r in audit_rows(admin, "restrictions.exception")] == ["ok"]
    assert audit_rows(admin, "restrictions.exception_delete")[0]["from"]["value"] == "company_only"


# ---- the agent's policy ------------------------------------------------------------------------------------------


def _verified(c: TestClient, body: dict[str, Any]) -> dict[str, Any]:
    """The policy of a signed answer ({"policy", "sig", "key_id"}), after its signature checked out with the public key
    the installer would fetch (GET /api/agent/policy-key)."""
    assert set(body) == {"policy", "sig", "key_id"}
    pem = TestClient(c.app).get("/api/agent/policy-key").text  # public route, no identity
    pub = serialization.load_pem_public_key(pem.encode())
    pub.verify(
        base64.b64decode(body["sig"], validate=True),
        body["policy"].encode("utf-8"),
        padding.PKCS1v15(),
        hashes.SHA256(),
    )
    return json.loads(body["policy"])  # type: ignore[no-any-return]


def test_policy_signature_verifies_and_a_changed_policy_fails(admin: TestClient) -> None:
    c = TestClient(admin.app)
    key = _device(admin, "HO-R2-PC07").device_key
    _set_identity(admin, "HO-R2-PC07")
    r = c.get("/api/agent/policy", params={"device_key": key}, headers=AUTH)
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(base64.b64decode(body["sig"])) == 384  # RSA-3072
    pem = c.get("/api/agent/policy-key")  # public: no identity header
    assert pem.status_code == 200 and pem.text.startswith("-----BEGIN PUBLIC KEY-----")
    pub = serialization.load_pem_public_key(pem.text.encode())
    sig = base64.b64decode(body["sig"])
    pub.verify(sig, body["policy"].encode("utf-8"), padding.PKCS1v15(), hashes.SHA256())  # raises when it is wrong
    # One changed byte of the policy, or a signature from another policy, fails.
    tampered = body["policy"].replace('"enforce"', '"off"', 1)
    assert tampered != body["policy"]
    with pytest.raises(InvalidSignature):
        pub.verify(sig, tampered.encode("utf-8"), padding.PKCS1v15(), hashes.SHA256())
    # The JSON form has the update-pubkey.txt format and the same key id as the answer.
    kj = c.get("/api/agent/policy-key", params={"format": "json"}).json()
    assert kj["alg"] == "RSA-PKCS1-SHA256" and kj["key_id"] == body["key_id"] and len(kj["key_id"]) == 16
    n, e = int.from_bytes(base64.b64decode(kj["n"]), "big"), int.from_bytes(base64.b64decode(kj["e"]), "big")
    assert n == pub.public_numbers().n and e == pub.public_numbers().e and n.bit_length() == 3072
    # The key is made once and kept: a second answer uses the same key; the private file is never served.
    r2 = c.get("/api/agent/policy", params={"device_key": key}, headers=AUTH)
    assert r2.json()["key_id"] == body["key_id"]
    key_dir = Path(admin.app.state.settings.policy_key_dir)  # type: ignore[attr-defined]
    private = key_dir / "policy-sign-private.pem"
    assert private.exists() and "PRIVATE KEY" in private.read_text()
    if os.name == "posix":
        assert (private.stat().st_mode & 0o777) == 0o600 and (key_dir.stat().st_mode & 0o777) == 0o700
    assert "PRIVATE" not in pem.text and "PRIVATE" not in json.dumps(kj)
    assert c.get("/api/agent/policy-key", params={"format": "xml"}).status_code == 422


def test_agent_policy_identity_rules_and_format(admin: TestClient) -> None:
    c = TestClient(admin.app)
    key = _device(admin, "HO-R2-PC07").device_key
    assert c.get("/api/agent/policy", params={"device_key": key}).status_code == 401
    r = c.get("/api/agent/policy", params={"device_key": "NO-SUCH-KEY"}, headers=AUTH)
    assert (r.status_code, r.json()["code"]) == (404, "unknown_device")
    # The identity is never claimed here.
    r = c.get("/api/agent/policy", params={"device_key": key}, headers=AUTH)
    assert (r.status_code, r.json()["code"]) == (403, "agent_identity_unknown")
    _set_identity(admin, "HO-R2-PC07", "cd" * 32)
    r = c.get("/api/agent/policy", params={"device_key": key}, headers=AUTH)
    assert (r.status_code, r.json()["code"]) == (403, "agent_identity_mismatch")
    _set_identity(admin, "HO-R2-PC07")
    r = c.get("/api/agent/policy", params={"device_key": key}, headers=AUTH)
    assert r.status_code == 200, r.text
    p = _verified(admin, r.json())
    assert set(p) == {
        "format",
        "policy_version",
        "generated_at",
        "profile",
        "paused",
        "settings",
        "unlocks",
        "stricter_allowed",
        "request_token",  # "Ask IT for USB access" (test_restriction_requests.py)
    }
    assert p["format"] == 1 and p["profile"] == "Standard office" and p["paused"] is False
    assert len(p["policy_version"]) == 16 and int(p["policy_version"], 16) >= 0
    assert p["generated_at"].endswith("Z") and p["stricter_allowed"] is True and p["unlocks"] == []
    # Only settings whose mode is not off; Wi-Fi carries its SSIDs, others only mode + value; no RDP-only settings.
    # "Office Wi-Fi only" with no office Wi-Fi names yet is not sent: the agent refuses an empty list (lab, 19 Oct).
    assert p["settings"]["usb_storage"] == {"mode": "enforce", "value": "read_only"}  # the demo pilot enforces it
    assert "wifi_office_only" not in p["settings"]
    assert "rdp_clipboard" not in p["settings"] and all(s["mode"] != "off" for s in p["settings"].values())
    with _db(admin) as db:
        st = db.scalar(
            select(RestrictionDeviceStatus).where(RestrictionDeviceStatus.device_id == dev_id(admin, "HO-R2-PC07"))
        )
        assert st.served_version == p["policy_version"] and st.last_fetch_at is not None
    # A device Orbit knows but that gets no policy (pending, retired, Linux) is told "everything off": the agent keeps
    # its cached policy on any error answer, so a 404 would leave a retired PC locked.
    all_off = {"settings": {}, "unlocks": [], "paused": False, "profile": "", "stricter_allowed": True}
    pending = _device(admin, "HO-R2-PC26")
    _set_identity(admin, "HO-R2-PC26")
    r = c.get("/api/agent/policy", params={"device_key": pending.device_key}, headers=AUTH)
    assert r.status_code == 200 and {k: _verified(admin, r.json())[k] for k in all_off} == all_off
    retired = _device(admin, "HO-R2-PC08")
    _set_identity(admin, "HO-R2-PC08")
    with _db(admin) as db:
        db.get(Device, retired.id).state = "retired"
        db.commit()
    r = c.get("/api/agent/policy", params={"device_key": retired.device_key}, headers=AUTH)
    got = _verified(admin, r.json())
    assert r.status_code == 200 and got["settings"] == {} and len(got["policy_version"]) == 16
    linux = _device(admin, "HO-R2-PC09")
    _set_identity(admin, "HO-R2-PC09")
    with _db(admin) as db:
        db.get(Device, linux.id).os = {"family": "linux", "name": "Ubuntu 24.04.1 LTS"}
        db.commit()
    r = c.get("/api/agent/policy", params={"device_key": linux.device_key}, headers=AUTH)
    assert r.status_code == 200 and _verified(admin, r.json())["settings"] == {}
    assert linux.id not in {i["device_id"] for i in admin.get("/api/restrictions/compliance").json()["items"]}
    # Rate limit per device key
    codes = [c.get("/api/agent/policy", params={"device_key": key}, headers=AUTH).status_code for _ in range(12)]
    assert codes[-1] == 429 and r.status_code == 200


def test_policy_version_is_stable_and_covers_what_the_agent_acts_on(admin: TestClient) -> None:
    db, ctx = _ctx(admin)
    with db:
        d = db.scalar(select(Device).where(Device.hostname == "HO-R2-PC07"))
        first = rx.device_policy(ctx, d)
        later = rx.device_policy(rx.PolicyContext.load(db, ctx.now + timedelta(seconds=30)), d)
    assert first["policy_version"] == later["policy_version"] and first["generated_at"] != later["generated_at"]
    s = {"usb_storage": {"mode": "enforce", "value": "blocked"}, "downloads": {"value": "block_all", "mode": "report"}}
    reordered = dict(reversed(list(s.items())))
    assert rx.policy_version(s, [], False, True) == rx.policy_version(reordered, [], False, True)
    assert rx.policy_version(s, [], False, True) != rx.policy_version(s, [], True, True)
    assert rx.policy_version(s, [], False, True) != rx.policy_version(s, [], False, False)
    unlock = [{"id": 1, "setting": "usb_storage", "until": "2026-10-04T12:30:00Z"}]
    assert rx.policy_version(s, [], False, True) != rx.policy_version(s, unlock, False, True)
    canonical = json.dumps(
        {"paused": False, "settings": s, "stricter_allowed": True, "unlocks": []}, sort_keys=True, separators=(",", ":")
    )
    import hashlib

    assert rx.policy_version(s, [], False, True) == hashlib.sha256(canonical.encode()).hexdigest()[:16]


def test_stricter_allowed_window_and_market_hours(admin: TestClient) -> None:
    def allowed(hostname: str, ist: str) -> bool:
        local = datetime.fromisoformat(ist + "+05:30")
        db, ctx = _ctx(admin, local.astimezone(UTC))
        with db:
            return ctx.stricter_allowed(db.scalar(select(Device).where(Device.hostname == hostname)))

    trader, office = DEMO_TRADING_PC, "HO-R2-PC07"  # on the trading LAN / on the office LAN
    assert datetime(2026, 10, 5).weekday() == 0  # Monday
    assert allowed(trader, "2026-10-05T11:00") is False  # market open
    assert allowed(trader, "2026-10-05T22:00") is False  # MCX open until 23:30
    assert allowed(trader, "2026-10-05T23:40") is False  # closed, but before the window (23:45)
    assert allowed(trader, "2026-10-05T23:50") is True
    assert allowed(trader, "2026-10-06T07:59") is True
    assert allowed(trader, "2026-10-06T08:30") is False  # closed, outside the window (the hour before the open)
    assert allowed(trader, "2026-10-10T12:00") is True  # Saturday
    for t in ("2026-10-05T11:00", "2026-10-05T23:40", "2026-10-06T08:30"):
        assert allowed(office, t) is True  # not a Trading PC: always
    # The "Trading PC" flag counts like the trading network; the window can be changed (super admin, step-up).
    with _db(admin) as db:
        db.scalar(select(Device).where(Device.hostname == office)).trading_pc = True
        db.commit()
    assert allowed(office, "2026-10-05T11:00") is False
    step_up(admin, DEV_ADMIN_PASSWORD)
    r = admin.patch(
        "/api/restrictions/settings", json={"window": {"start": "20:00", "end": "07:00", "weekends": False}}
    )
    assert r.status_code == 200 and r.json()["window"] == {"start": "20:00", "end": "07:00", "weekends": False}
    assert allowed(trader, "2026-10-10T12:00") is False  # Saturday no longer whole
    assert allowed(trader, "2026-10-10T20:30") is True
    bad = admin.patch("/api/restrictions/settings", json={"window": {"start": "25:00", "end": "07:00"}})
    assert bad.status_code == 422
    assert audit_rows(admin, "restrictions.settings")[0]["window"]["to"]["start"] == "20:00"


# ---- unlocks ---------------------------------------------------------------------------------------------------


def test_unlock_rules_expiry_and_end_early(admin: TestClient) -> None:
    pc = dev_id(admin, "HO-R2-PC07")
    link_devices(admin, ["HO-R2-PC07"])
    body = {"setting": "usb_storage", "minutes": 30, "reason": "Copy the auditor's files"}
    assert admin.post(f"/api/restrictions/devices/{pc}/unlocks", json=body).json()["code"] == "step_up_required"
    step_up(admin, DEV_ADMIN_PASSWORD)
    r = admin.post(f"/api/restrictions/devices/{pc}/unlocks", json=body)
    assert r.status_code == 201, r.text
    u = r.json()
    assert u["active"] and u["setting_label"] == "USB storage" and u["job_id"] is not None
    with _db(admin) as db:
        assert db.get(ControlJob, u["job_id"]).kind == "policy.apply"
        ev = db.scalar(select(Event).where(Event.kind == "restriction_unlocked"))
        assert ev is not None and "USB storage unlocked on HO-R2-PC07" in ev.title and ev.severity == "info"
    # The agent gets it with its end time; the version changes.
    db, ctx = _ctx(admin)
    with db:
        p = rx.device_policy(ctx, db.get(Device, pc))
    assert p["unlocks"] == [{"id": u["id"], "setting": "usb_storage", "until": u["until"]}]
    # Rules: reason, limit (4 h by default), nothing to unlock in report mode / off
    assert admin.post(f"/api/restrictions/devices/{pc}/unlocks", json={**body, "reason": " "}).status_code == 422
    assert admin.post(f"/api/restrictions/devices/{pc}/unlocks", json={**body, "minutes": 241}).status_code == 422
    r = admin.post(f"/api/restrictions/devices/{pc}/unlocks", json={**body, "setting": "cd_dvd"})
    assert (r.status_code, r.json()["code"]) == (409, "nothing_to_unlock")
    # A second unlock of the same setting replaces the first.
    r2 = admin.post(f"/api/restrictions/devices/{pc}/unlocks", json={**body, "minutes": 60}).json()
    active = admin.get("/api/restrictions/unlocks", params={"device_id": pc}).json()["items"]
    assert [x["id"] for x in active] == [r2["id"]]
    # Expiry: past its end it is history and the agent no longer gets it.
    with _db(admin) as db:
        db.get(RestrictionUnlock, r2["id"]).until = utcnow() - timedelta(minutes=1)
        db.commit()
    db, ctx = _ctx(admin)
    with db:
        assert rx.device_policy(ctx, db.get(Device, pc))["unlocks"] == []
    hist = admin.get("/api/restrictions/unlocks", params={"status": "history", "device_id": pc}).json()["items"]
    assert {x["id"] for x in hist} >= {u["id"], r2["id"]} and not any(x["active"] for x in hist)
    # End early
    r3 = admin.post(f"/api/restrictions/devices/{pc}/unlocks", json=body).json()
    ended = admin.post(f"/api/restrictions/devices/{pc}/unlocks/{r3['id']}/end")
    assert ended.status_code == 200 and ended.json()["active"] is False and ended.json()["ended_by"] == "admin"
    again = admin.post(f"/api/restrictions/devices/{pc}/unlocks/{r3['id']}/end")
    assert again.json()["code"] == "unlock_ended"
    rows = audit_rows(admin, "restrictions.unlock")
    assert rows[0]["reason"] == "Copy the auditor's files" and rows[0]["minutes"] == 30 and rows[1]["replaced"]
    assert audit_rows(admin, "restrictions.unlock_end")[0]["unlock_id"] == r3["id"]


# ---- the orbit.policy loop ---------------------------------------------------------------------------------------


class FakeZabbix:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.history: list[dict[str, Any]] = []

    def item_get(self, **params: Any) -> list[dict[str, Any]]:
        keys = set(params["filter"]["key_"])
        return [i for i in self.items if i["key_"] in keys and i["hostid"] in params["hostids"]]

    def history_get(self, itemids: list[str], value_type: int, time_from: int, time_till: int) -> list[dict[str, Any]]:
        return [r for r in self.history if r["itemid"] in itemids and time_from <= int(r["clock"]) <= time_till]


def _report(**settings: tuple[str, str, str, str]) -> dict[str, Any]:
    return {
        "v": 1,
        "agent": "0.3.0",
        "edition": "Professional",
        "policy_version": "3f1c0a9e7b2d4c11",
        "fetched_at": "2026-10-04T10:00:05Z",
        "applied_at": "2026-10-04T10:00:07Z",
        "paused": False,
        "settings": {
            k: {"mode": m, "required": req, "actual": act, "state": st, "detail": None}
            for k, (m, req, act, st) in settings.items()
        },
        "unlocks": [],
        "usb_devices": [
            {"name": "SanDisk Cruzer 32 GB", "class": "DiskDrive", "storage": True, "vid_pid": "0781:5567"}
        ],
        "blocked": [],
        "errors": [],
    }


def test_policy_status_is_stored_at_once(admin: TestClient) -> None:
    """POST /api/agent/policy-status: the PC reports its status right after a run that changed something, with the
    same identity as the policy fetch; a wrong identity, a bad body and an unknown key are refused."""
    json_type = {"Content-Type": "application/json"}
    json_auth = {**AUTH, **json_type}
    c = TestClient(admin.app)
    key = _device(admin, "HO-R2-PC07").device_key
    _set_identity(admin, "HO-R2-PC07")
    report = _report(usb_storage=("enforce", "blocked", "blocked", "ok"))
    report["paused"] = True
    r = c.post("/api/agent/policy-status", params={"device_key": key}, headers=json_auth, content=json.dumps(report))
    assert r.status_code == 200 and r.json()["ok"] is True, r.text
    with _db(admin) as db:
        d = db.scalar(select(Device).where(Device.device_key == key))
        st = db.scalar(select(RestrictionDeviceStatus).where(RestrictionDeviceStatus.device_id == d.id))
        assert st is not None and st.paused is True and st.policy_version == "3f1c0a9e7b2d4c11"
    bad = c.post("/api/agent/policy-status", params={"device_key": key}, headers=json_auth, content="not json")
    assert bad.status_code == 422
    other = {"Authorization": "Orbit-Agent " + "cd" * 32}
    refused = c.post(
        "/api/agent/policy-status",
        params={"device_key": key},
        headers={**other, **json_type},
        content=json.dumps(report),
    )
    assert refused.status_code in (401, 403)
    unknown = c.post(
        "/api/agent/policy-status", params={"device_key": "no-such-key"}, headers=json_auth, content=json.dumps(report)
    )
    assert unknown.status_code == 404


def test_loop_states_events_without_spam(admin: TestClient) -> None:
    with _db(admin) as db:
        d = db.scalar(select(Device).where(Device.hostname == "BR3-R1-PC02"))
        d.zabbix_host_id = "10777"
        for model in (RestrictionState, RestrictionDeviceStatus):
            for row in db.scalars(select(model).where(model.device_id == d.id)):
                db.delete(row)
        db.commit()
        device_id = d.id
    z = FakeZabbix()
    z.items = [{"itemid": "5001", "hostid": "10777", "key_": "orbit.policy", "lastclock": 0, "lastvalue": ""}]
    state = rx.LoopState()
    base = utcnow()

    def push(at: datetime, report: dict[str, Any]) -> rx.RunResult:
        z.items[0]["lastclock"] = int(at.timestamp())
        z.items[0]["lastvalue"] = json.dumps(report)
        z.history.append({"itemid": "5001", "clock": str(int(at.timestamp())), "value": json.dumps(report)})
        with _db(admin) as db:
            return rx.run_zabbix_policy(db, z, state, at + timedelta(seconds=20))

    def events() -> list[Event]:
        with _db(admin) as db:
            return list(
                db.scalars(
                    select(Event)
                    .where(Event.device_id == device_id, Event.kind.in_(("restriction_drift", "usb_blocked")))
                    .order_by(Event.id)
                )
            )

    ok = _report(usb_storage=("enforce", "read_only", "read_only", "ok"))
    drift = _report(usb_storage=("enforce", "read_only", "allowed", "drift"))
    r = push(base, ok)
    assert (r.reports, r.events) == (1, 0)
    push(base + timedelta(minutes=5), drift)
    push(base + timedelta(minutes=10), drift)  # still drifting: no second event
    assert [(e.kind, e.severity) for e in events()] == [("restriction_drift", "warning")]
    assert "USB storage is Allowed, should be Read only" in events()[0].title
    push(base + timedelta(minutes=15), ok)
    push(base + timedelta(minutes=20), drift)
    push(base + timedelta(minutes=25), ok)
    push(base + timedelta(minutes=30), drift)  # the third drift in 24 hours: critical
    assert [e.severity for e in events()] == ["warning", "warning", "critical"]
    conflict = _report(usb_storage=("enforce", "read_only", "allowed", "conflict"))
    push(base + timedelta(minutes=35), conflict)
    assert events()[-1].severity == "critical" and "keeps changing back" in events()[-1].title
    with _db(admin) as db:
        st = db.scalar(select(RestrictionState).where(RestrictionState.device_id == device_id))
        assert (st.state, st.actual) == ("conflict", "allowed")
        changes = db.scalars(
            select(RestrictionStateChange.to_state)
            .where(RestrictionStateChange.device_id == device_id)
            .order_by(RestrictionStateChange.id)
        ).all()
        assert changes == ["ok", "drift", "ok", "drift", "ok", "drift", "conflict"]
        status = db.scalar(select(RestrictionDeviceStatus).where(RestrictionDeviceStatus.device_id == device_id))
        assert status.edition == "Professional" and status.usb_devices[0]["vid_pid"] == "0781:5567"
    # Blocked: stored once, one usb_blocked event per run; report mode = "would have been blocked", no event.
    blocked = {
        **ok,
        "blocked": [
            {"at": "2026-10-04T09:58:00Z", "setting": "usb_storage", "what": "SanDisk Cruzer 32 GB"},
            {"at": "2026-10-04T09:59:00Z", "setting": "usb_storage", "what": "HP v236w"},
        ],
    }
    n_before = len(events())
    push(base + timedelta(minutes=40), blocked)
    push(base + timedelta(minutes=45), blocked)  # the same items again
    usb = [e for e in events()[n_before:] if e.kind == "usb_blocked"]
    assert len(usb) == 1 and usb[0].title.endswith("SanDisk Cruzer 32 GB and 1 more") and usb[0].severity == "info"
    would = {
        **_report(usb_storage=("report", "blocked", "allowed", "report_only")),
        "blocked": [{"at": "2026-10-04T10:30:00Z", "setting": "usb_storage", "what": "Kingston 8 GB"}],
    }
    push(base + timedelta(minutes=50), would)
    assert len([e for e in events() if e.kind == "usb_blocked"]) == 1
    items = admin.get("/api/restrictions/blocked", params={"device_id": device_id}).json()["items"]
    assert [(i["what"], i["would"]) for i in items][:3] == [
        ("Kingston 8 GB", True),
        ("HP v236w", False),
        ("SanDisk Cruzer 32 GB", False),
    ]
    # The agent lists all 15 settings; on a PC the RDP-only ones are stored but not shown as problems.
    every = _report(
        usb_storage=("enforce", "read_only", "read_only", "ok"),
        rdp_clipboard=("off", "allowed", "allowed", "not_supported"),
    )
    push(base + timedelta(minutes=55), every)
    item = next(i for i in admin.get("/api/restrictions/compliance").json()["items"] if i["device_id"] == device_id)
    assert "rdp_clipboard" not in item["settings"] and item["settings"]["usb_storage"]["state"] == "ok"
    # Garbage never breaks the loop.
    assert rx.parse_report("not json") is None and rx.parse_report({"v": 0}) is None
    odd = rx.parse_report({"v": 1, "settings": {"usb_storage": {"state": "weird"}, "printer": {"state": "ok"}}})
    assert (
        odd is not None
        and list(odd["settings"]) == ["usb_storage"]
        and odd["settings"]["usb_storage"]["state"] == "error"
    )


def test_old_agent_is_not_reported(admin: TestClient) -> None:
    hostname = "BR3-R1-PC04"
    comp = admin.get("/api/restrictions/compliance").json()
    item = next(i for i in comp["items"] if i["hostname"] == hostname)
    assert item["state"] != "not_reported"
    with _db(admin) as db:
        d = db.scalar(select(Device).where(Device.hostname == hostname))
        d.agent_version = "0.2.6"  # went back to an older agent
        st = db.scalar(select(RestrictionDeviceStatus).where(RestrictionDeviceStatus.device_id == d.id))
        st.checked_at = utcnow() - timedelta(minutes=30)
        db.commit()
        assert rx.forget_old_agents(db, [d], utcnow()) == 0  # a fresh report is kept for an hour
        st.checked_at = utcnow() - timedelta(hours=2)
        assert rx.forget_old_agents(db, [d], utcnow()) == 1
        db.commit()
    item = next(i for i in admin.get("/api/restrictions/compliance").json()["items"] if i["hostname"] == hostname)
    assert item["state"] == "not_reported" and item["settings"] == {} and item["checked_at"] is None


# ---- rights, scope, step-up, audit -------------------------------------------------------------------------------


def test_rights_scope_and_step_up(admin: TestClient) -> None:
    br1 = next(b for b in admin.get("/api/tree").json() if b["code"] == "BR1")
    nobody = staff_client(admin, "norx", ["devices.view"], {"all": True})
    for path in ("/api/restrictions/summary", "/api/restrictions/compliance", "/api/restrictions/profiles"):
        assert nobody.get(path).status_code == 403
    viewer = staff_client(admin, "rxview", ["restrictions.view"], {"branch_ids": [br1["id"]]})
    comp = viewer.get("/api/restrictions/compliance").json()
    assert comp["items"] and all(i["branch_name"] == "Branch 1" or i["type"] == "rdp_server" for i in comp["items"])
    other = dev_id(admin, "BR2-R1-PC02")
    assert viewer.get(f"/api/restrictions/devices/{other}").status_code == 404
    pc = dev_id(admin, "BR1-R1-PC03")
    detail = viewer.get(f"/api/restrictions/devices/{pc}").json()
    assert detail["can_assign"] is False and detail["can_unlock"] is False
    # View only: no writes
    assert (
        viewer.post(
            "/api/restrictions/assignments",
            json={"target": "room", "target_id": br1["rooms"][0]["id"], "profile_id": _profile_id(admin, "IT (open)")},
        ).status_code
        == 403
    )
    body = {"setting": "usb_storage", "minutes": 15, "reason": "Driver install"}
    assert viewer.post(f"/api/restrictions/devices/{pc}/unlocks", json=body).status_code == 403
    # Assign + unlock in Branch 1
    it = _profile_id(admin, "IT (open)")
    staff = staff_client(admin, "rxstaff", ["restrictions.assign", "restrictions.unlock"], {"branch_ids": [br1["id"]]})
    room = br1["rooms"][0]["id"]
    r = staff.post("/api/restrictions/assignments", json={"target": "room", "target_id": room, "profile_id": it})
    assert r.json()["code"] == "step_up_required"
    step_up(staff, STAFF_PASSWORD)
    assert (
        staff.post(
            "/api/restrictions/assignments", json={"target": "room", "target_id": room, "profile_id": it}
        ).status_code
        == 200
    )
    ho_room = room_id(admin, "HO", "R2")
    r = staff.post("/api/restrictions/assignments", json={"target": "room", "target_id": ho_room, "profile_id": it})
    assert r.status_code == 404
    assert (
        staff.post("/api/restrictions/assignments", json={"target": "default", "profile_id": it}).status_code == 403
    )  # everyone: super admins only
    r = staff.post(f"/api/restrictions/devices/{other}/unlocks", json=body)
    assert r.status_code == 404
    pc2 = dev_id(admin, "BR1-R1-PC05")
    staff.post("/api/restrictions/assignments", json={"target": "room", "target_id": room, "profile_id": None})
    r = staff.post(f"/api/restrictions/devices/{pc2}/unlocks", json=body)
    assert r.status_code == 201, r.text
    # Profiles, pause and settings: super admins only
    assert staff.post("/api/restrictions/profiles", json={"name": "Mine"}).status_code == 403
    assert staff.post("/api/restrictions/pause", json={"on": True, "reason": "test"}).status_code == 403
    assert staff.patch("/api/restrictions/settings", json={"unlock_max_minutes": 60}).status_code == 403
    rows = audit_rows(admin, "restrictions.assign")
    assert [r["username"] for r in rows] == ["rxstaff", "rxstaff"] and rows[0]["to"] == "IT (open)"
    refused = [r for r in audit_rows(admin, "restrictions.unlock") if r["result"] == "refused"]
    assert any(r["reason"] == "not_found" for r in refused) and any(
        r["reason"] == "missing_permission:restrictions.unlock" for r in refused
    )


def test_profiles_crud(admin: TestClient) -> None:
    assert admin.post("/api/restrictions/profiles", json={"name": "Lab"}).json()["code"] == "step_up_required"
    step_up(admin, DEV_ADMIN_PASSWORD)
    r = admin.post(
        "/api/restrictions/profiles",
        json={"name": "Lab", "settings": {"usb_storage": {"mode": "enforce", "value": "blocked"}}},
    )
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["settings"]["usb_storage"]["mode"] == "enforce" and p["settings"]["cd_dvd"]["mode"] == "off"
    assert admin.post("/api/restrictions/profiles", json={"name": "lab"}).json()["code"] == "name_taken"
    bad = {"wifi_office_only": {"mode": "enforce", "value": "on", "ssids": []}}
    assert admin.patch(f"/api/restrictions/profiles/{p['id']}", json={"settings": bad}).status_code == 422
    good = {"wifi_office_only": {"mode": "enforce", "value": "on", "ssids": ["OFFICE-HO"]}}
    r = admin.patch(f"/api/restrictions/profiles/{p['id']}", json={"settings": good, "description": "The lab VMs"})
    assert r.status_code == 200 and r.json()["version"] == 2
    assert r.json()["settings"]["usb_storage"]["mode"] == "enforce"  # untouched settings stay
    upd = audit_rows(admin, "restrictions.profile_update")[0]
    assert upd["settings"]["wifi_office_only"]["to"]["ssids"] == ["OFFICE-HO"]
    room = room_id(admin, "BR3", "R1")
    admin.post("/api/restrictions/assignments", json={"target": "room", "target_id": room, "profile_id": p["id"]})
    r = admin.delete(f"/api/restrictions/profiles/{p['id']}")
    assert (r.status_code, r.json()["code"]) == (409, "profile_in_use")
    listed = next(x for x in admin.get("/api/restrictions/profiles").json()["items"] if x["id"] == p["id"])
    assert listed["used_by"] == ["Room: Branch 3 → Office"] and listed["devices"] > 0
    admin.post("/api/restrictions/assignments", json={"target": "room", "target_id": room, "profile_id": None})
    assert admin.delete(f"/api/restrictions/profiles/{p['id']}").status_code == 204
    assert len(audit_rows(admin, "restrictions.profile_delete")) == 1
    assert (
        admin.post("/api/restrictions/assignments", json={"target": "default", "profile_id": None}).status_code == 422
    )


# ---- pause, apply now -------------------------------------------------------------------------------------------


def test_emergency_pause(admin: TestClient) -> None:
    link_devices(admin, ["HO-R2-PC07", "HO-R2-PC08"], offline={"HO-R2-PC08"})
    assert admin.post("/api/restrictions/pause", json={"on": True, "reason": "x"}).json()["code"] == "step_up_required"
    step_up(admin, DEV_ADMIN_PASSWORD)
    assert admin.post("/api/restrictions/pause", json={"on": True, "reason": ""}).status_code == 422
    r = admin.post("/api/restrictions/pause", json={"on": True, "reason": "Trading app broke after USB block"})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["paused"]["on"] is True and res["paused"]["by"] and res["devices"] >= 1 and res["job_id"]
    with _db(admin) as db:
        job = db.get(ControlJob, res["job_id"])
        names = {t.device.hostname for t in job.targets}
        assert "HO-R2-PC07" in names and "HO-R2-PC08" not in names  # only online PCs; the rest within 15 min
    db, ctx = _ctx(admin)
    with db:
        p = rx.device_policy(ctx, db.scalar(select(Device).where(Device.hostname == "HO-R2-PC07")))
    assert p["paused"] is True and p["settings"] == {}
    comp = admin.get("/api/restrictions/compliance").json()
    assert comp["totals"]["paused"] > 0
    r = admin.post("/api/restrictions/pause", json={"on": False})
    assert r.json()["paused"]["on"] is False and r.json()["job_id"] is None
    assert [a["reason"] for a in audit_rows(admin, "restrictions.pause")] == ["Trading app broke after USB block"]
    assert len(audit_rows(admin, "restrictions.resume")) == 1


def test_apply_now_job(admin: TestClient) -> None:
    mesh = link_devices(admin, ["HO-R2-PC07", "HO-R2-PC09"])
    ids = [dev_id(admin, "HO-R2-PC07"), dev_id(admin, "HO-R2-PC09")]
    assert admin.post("/api/restrictions/apply", json={"device_ids": ids}).json()["code"] == "step_up_required"
    step_up(admin, DEV_ADMIN_PASSWORD)
    mesh.outputs[f"node//test-{ids[1]}"] = CommandResult(
        ok=True, output="ERROR: The system cannot find the file\nORBIT-EXIT 1"
    )
    r = admin.post("/api/restrictions/apply", json={"device_ids": ids})
    assert r.status_code == 201, r.text
    job = r.json()
    assert job["kind"] == "policy.apply" and job["title"] == "Apply restrictions now on 2 devices"
    run_jobs(admin)
    detail = admin.get(f"/api/jobs/{job['id']}").json()
    by = {t["hostname"]: t for t in detail["targets"]}
    assert by["HO-R2-PC07"]["status"] == "ok"
    assert by["HO-R2-PC09"]["status"] == "failed" and "0.3.0" in by["HO-R2-PC09"]["reason"]
    script = mesh.calls_of("run_command")[0].args["script"]
    assert "schtasks.exe /run /tn '\\Orbit\\Orbit Policy'" in script
    assert len(audit_rows(admin, "policy.apply")) == 2
    # Staff with restrictions.assign see these jobs on the Jobs page.
    staff = staff_client(admin, "rxjobs", ["restrictions.assign"], {"all": True})
    assert any(j["id"] == job["id"] for j in staff.get("/api/jobs").json()["items"])
    assert admin.post(f"/api/jobs/{job['id']}/retry", json={"which": "failed"}).status_code == 201


# ---- read views, Security page, Excel -------------------------------------------------------------------------


def test_compliance_filters_and_device_detail(admin: TestClient) -> None:
    comp = admin.get("/api/restrictions/compliance").json()
    t = comp["totals"]
    assert t["devices"] == len(comp["items"]) and t["drift"] >= 1 and t["not_reported"] >= 1 and t["compliant"] >= 1
    drift = admin.get("/api/restrictions/compliance", params={"state": "drift"}).json()["items"]
    assert drift and all(i["state"] == "drift" for i in drift)
    usb = admin.get("/api/restrictions/compliance", params={"setting": "usb_storage", "state": "ok"}).json()["items"]
    assert usb and all(i["settings"]["usb_storage"]["state"] == "ok" for i in usb)
    it = _profile_id(admin, "IT (open)")
    by_profile = admin.get("/api/restrictions/compliance", params={"profile_id": it}).json()["items"]
    assert by_profile and all(i["profile"] == "IT (open)" and i["room_name"] == "IT" for i in by_profile)
    room = admin.get("/api/restrictions/compliance", params={"room_id": room_id(admin, "BR1", "R1")}).json()["items"]
    assert room and all(i["room_name"] == "Billing" and i["branch_name"] == "Branch 1" for i in room)
    assert admin.get("/api/restrictions/compliance", params={"setting": "printer"}).status_code == 422
    one = drift[0]
    d = admin.get(f"/api/restrictions/devices/{one['device_id']}").json()
    assert d["state"] == "drift" and d["reported"] and d["policy_current"] and d["history"]
    assert any(s["state"] in ("drift", "conflict") for s in d["settings"])
    summary = admin.get("/api/restrictions/summary").json()
    assert summary["window"] == {"start": "23:45", "end": "08:00", "weekends": True}
    assert summary["unlock_max_minutes"] == 240 and summary["rights"]["edit_profiles"] is True
    assert [s["key"] for s in summary["catalog"]] == list(rx.SETTING_KEYS)
    nonagent = dev_id(admin, "HO-SR-SW01")
    sw = admin.get(f"/api/restrictions/devices/{nonagent}").json()
    assert sw["applies"] is False and sw["reason"] and sw["settings"] == []


def test_security_tile_and_issues(admin: TestClient) -> None:
    sec = admin.get("/api/security").json()
    rx_counts = sec["restrictions"]
    assert rx_counts["devices"] > 0 and rx_counts["compliant"] > 0 and rx_counts["drift"] >= 1
    drift = [i for i in sec["issues"] if i["kind"] == "restriction_drift"]
    assert drift and all(i["severity"] in ("warning", "critical") for i in drift)
    assert any(i["title"].startswith("Restriction changed on the PC: ") for i in drift)


def test_compliance_excel_restrictions_and_unlocks(admin: TestClient) -> None:
    r = admin.get("/api/reports/compliance.xlsx")
    assert r.status_code == 200
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames[-2:] == ["Restrictions", "Unlocks"]
    ws = wb["Restrictions"]
    header = [c.value for c in ws[1]]
    assert header == [
        "Name",
        "Branch → Room",
        "Profile",
        "PC state",
        "Setting",
        "Mode",
        "Required",
        "Actual",
        "State",
        "Last checked (IST)",
    ]
    rows = [[c.value for c in row] for row in ws.iter_rows(min_row=2)]
    assert any(row[4] == "USB storage" and row[5] == "Enforce" and row[6] == "Read only" for row in rows)
    assert any(row[3] == "Not reported (agent older than 0.3.0)" for row in rows)
    un = wb["Unlocks"]
    assert [c.value for c in un[1]][:4] == ["Name", "Branch → Room", "Setting", "Unlocked by"]
    unlocks = [[c.value for c in row] for row in un.iter_rows(min_row=2)]
    assert any(u[0] == "HO-R2-PC04" and u[2] == "USB storage" and "auditor" in u[9] for u in unlocks)
    summary = {row[0].value: row[1].value for row in wb["Summary"].iter_rows(min_row=3) if row[0].value}
    assert summary["Restrictions: compliant"] > 0 and summary["Restrictions: not reported (agent older than 0.3.0)"] > 0


# ---- migration 0017 ---------------------------------------------------------------------------------------------


def _cfg(url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    cfg.attributes["configure_logger"] = False
    return cfg


TABLES = {
    "restriction_profiles",
    "restriction_assignments",
    "restriction_exceptions",
    "restriction_unlocks",
    "restriction_device_status",
    "restriction_states",
    "restriction_state_changes",
    "restriction_blocked",
}


def test_migration_0017_up_down_up(tmp_path: Path) -> None:
    url = db_url_for(tmp_path, "m17.db")
    cfg = _cfg(url)
    command.upgrade(cfg, "0016")
    engine = make_engine(url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO users (username, full_name, designation, role, password_hash, permissions, scope, "
                "totp_enabled, is_active, session_version, must_change_password, created_at) VALUES "
                "('s1', 'S', '', 'staff', 'x', '[\"devices.view\"]', '{}', false, true, 1, false, CURRENT_TIMESTAMP)"
            )
        )
    engine.dispose()
    command.upgrade(cfg, "0017")
    engine = make_engine(url)
    assert set(inspect(engine).get_table_names()) >= TABLES
    with engine.begin() as conn:
        conn.execute(text('UPDATE users SET permissions = \'["devices.view", "restrictions.view"]\''))
    engine.dispose()
    command.downgrade(cfg, "0016")
    engine = make_engine(url)
    assert not (TABLES & set(inspect(engine).get_table_names()))
    with engine.connect() as conn:
        perms = conn.execute(text("SELECT permissions FROM users")).scalar_one()
        # SQLite gives the JSON column back as text, PostgreSQL as the parsed list.
        assert (json.loads(perms) if isinstance(perms, str) else perms) == ["devices.view"]
    engine.dispose()
    command.upgrade(cfg, "head")
    engine = make_engine(url)
    assert set(inspect(engine).get_table_names()) >= TABLES
    engine.dispose()


def test_models_match_migrations(tmp_path: Path) -> None:
    """`alembic check`: the models need no new migration."""
    url = db_url_for(tmp_path, "check.db")
    cfg = _cfg(url)
    command.upgrade(cfg, "head")
    command.check(cfg)


def test_agentless_and_pending_devices_get_no_policy(admin: TestClient) -> None:
    with _db(admin) as db:
        ids = {
            d.hostname: rx.applies_to(d)
            for d in db.scalars(select(Device).where(Device.hostname.in_(("HO-SR-SW01", "HO-R2-PC26", "HO-R2-PC07"))))
        }
    assert ids == {"HO-SR-SW01": False, "HO-R2-PC26": False, "HO-R2-PC07": True}
    with _db(admin) as db:
        assert db.scalar(select(RestrictionAssignment).where(RestrictionAssignment.target == "default")) is not None
        assert db.scalar(select(RestrictionBlocked.id).limit(1)) is not None  # demo blocked USB drives
    assert login(TestClient(admin.app), "nobody", "x").status_code == 401
