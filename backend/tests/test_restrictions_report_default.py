"""Report only by default (user, 23 Oct 2026): a profile's Enforce settings enforce only on the PCs switched to
"Enforce the blocks on this PC"; every other PC reports only (app/restrictions.py PolicyContext.effective)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from conftest import db_url_for, room_id
from control_helpers import audit_rows, dev_id, step_up
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from test_device_categories import _cfg

from alembic import command
from app import restrictions as rx
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.db import make_engine
from app.models import Device, RestrictionAssignment, RestrictionEnforce, RestrictionProfile
from app.timeutil import utcnow

PC = "BR1-R1-PC01"


def _db(c: TestClient) -> Any:
    return c.app.state.sessionmaker()  # type: ignore[attr-defined]


def _policy(c: TestClient, hostname: str) -> tuple[rx.Effective, dict[str, Any], list[rx.DeviceCompliance]]:
    with _db(c) as db:
        d = db.scalar(select(Device).where(Device.hostname == hostname))
        ctx = rx.PolicyContext.load(db, utcnow())
        return ctx.effective(d), rx.device_policy(ctx, d), rx.compliance_for(db, [d])


def _enforce_profile(c: TestClient, name: str) -> int:
    """A profile with downloads and USB enforced, the rest report only."""
    settings = rx._profile_values(downloads="block_all", usb_storage="blocked")
    settings["downloads"]["mode"] = settings["usb_storage"]["mode"] = "enforce"
    r = c.post("/api/restrictions/profiles", json={"name": name, "description": "", "settings": settings})
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


def test_room_profile_with_enforce_reports_on_pcs_not_switched_on(admin: TestClient) -> None:
    step_up(admin, DEV_ADMIN_PASSWORD)
    pid = _enforce_profile(admin, "Pilot blocks")
    room = room_id(admin, "BR1", "R1")
    r = admin.post("/api/restrictions/assignments", json={"target": "room", "target_id": room, "profile_id": pid})
    assert r.status_code == 200, r.text
    pc = dev_id(admin, PC)
    # The demo pilot switched every demo PC on; this one is switched off (a PC approved into the room today).
    r = admin.delete(f"/api/restrictions/devices/{pc}/enforce")
    assert r.status_code == 200, r.text
    assert r.json()["on"] is False and set(r.json()["held"]) == {"downloads", "usb_storage"}
    eff, policy, comp = _policy(admin, PC)
    assert eff.enforce_on is False
    assert eff.settings["downloads"] == {
        **eff.settings["downloads"],
        "mode": "report",
        "value": "block_all",
        "held": True,
    }
    assert policy["settings"]["downloads"] == {"mode": "report", "value": "block_all"}
    assert all(s["mode"] == "report" for s in policy["settings"].values())
    # The compliance view and the device page read the same: report only, same policy version.
    assert comp[0].version == policy["policy_version"]
    assert all(s["mode"] != "enforce" for s in comp[0].effective.settings.values())
    assert comp[0].overall in ("report_only", "not_reported", "pending", "drift", "silent")
    page = admin.get(f"/api/restrictions/devices/{pc}").json()
    dl = next(s for s in page["settings"] if s["key"] == "downloads")
    assert (dl["mode"], dl["held"]) == ("report", True)
    assert page["enforce"]["on"] is False and page["can_enforce"] is True
    assert page["policy_version"] == policy["policy_version"]
    reported_version = policy["policy_version"]

    # Switched on: the same PC enforces; the policy version changes, so the PC fetches it.
    r = admin.put(f"/api/restrictions/devices/{pc}/enforce", json={"reason": "Pilot PC, asked by IT"})
    assert r.status_code == 200, r.text
    assert r.json()["on"] is True and r.json()["set_by"] == "admin"
    eff, policy, _ = _policy(admin, PC)
    assert eff.enforce_on and policy["settings"]["downloads"] == {"mode": "enforce", "value": "block_all"}
    assert policy["policy_version"] != reported_version
    # Another PC of the room, switched off, still reports only.
    admin.delete(f"/api/restrictions/devices/{dev_id(admin, 'BR1-R1-PC02')}/enforce")
    assert _policy(admin, "BR1-R1-PC02")[1]["settings"]["downloads"]["mode"] == "report"
    # "Enforced on: N PCs" for the profile.
    items = admin.get(f"/api/restrictions/enforce?profile_id={pid}").json()["items"]
    assert items[0]["hostname"] == PC and items[0]["on"] is True
    assert any(i["hostname"] == "BR1-R1-PC02" and not i["on"] for i in items)
    on = [a for a in audit_rows(admin, "restrictions.enforce_on")]
    assert on and on[-1]["to"]["reason"] == "Pilot PC, asked by IT"
    assert audit_rows(admin, "restrictions.enforce_off")


def test_enforce_switch_needs_step_up_a_reason_and_ends(admin: TestClient) -> None:
    pc = dev_id(admin, PC)
    assert admin.delete(f"/api/restrictions/devices/{pc}/enforce").json()["code"] == "step_up_required"
    step_up(admin, DEV_ADMIN_PASSWORD)
    assert admin.put(f"/api/restrictions/devices/{pc}/enforce", json={"reason": " "}).status_code == 422
    past = (utcnow() - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert (
        admin.put(f"/api/restrictions/devices/{pc}/enforce", json={"reason": "Pilot", "until": past}).status_code == 422
    )
    soon = (utcnow() + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    r = admin.put(f"/api/restrictions/devices/{pc}/enforce", json={"reason": "Pilot", "until": soon})
    assert r.status_code == 200 and r.json()["until"]
    # After its end the PC reports only again, without anyone switching it off.
    with _db(admin) as db:
        row = db.scalar(select(RestrictionEnforce).where(RestrictionEnforce.device_id == pc))
        row.until = utcnow() - timedelta(minutes=1)
        db.commit()
    eff, policy, _ = _policy(admin, PC)
    assert not eff.enforce_on and all(s["mode"] != "enforce" for s in policy["settings"].values())


def test_defaults_are_report_only() -> None:
    for _name, _desc, values in rx.DEFAULT_PROFILES:
        assert {v["mode"] for v in values.values()} == {"report"}
    # A setting a profile does not have yet is off, never enforced.
    assert rx.clean_settings({})["usb_storage"]["mode"] == "off"


def test_migration_keeps_only_device_level_enforce(tmp_path: Path) -> None:
    url = db_url_for(tmp_path, "m42.db")
    cfg = _cfg(url)
    command.upgrade(cfg, "0041")
    engine = make_engine(url)
    enforce = rx._profile_values()
    enforce["downloads"]["mode"] = "enforce"
    with Session(engine) as db:
        devs = {
            h: Device(
                device_key=f"K-{h}", serial=f"S-{h}", hostname=h, type="pc", state="approved", discovered_by="agent"
            )
            for h in ("ORBIT-LAB-05", "ROOM-PC", "OTHER-PC")
        }
        db.add_all(devs.values())
        pilot = RestrictionProfile(name="Pilot blocks", settings=enforce)
        lab = RestrictionProfile(name="Lab enforce test", settings=enforce)
        calm = RestrictionProfile(name="Calm", settings=rx._profile_values())
        db.add_all([pilot, lab, calm])
        db.flush()
        db.add_all(
            [
                RestrictionAssignment(target="room", target_id=1, profile_id=pilot.id),
                RestrictionAssignment(target="device", target_id=devs["ORBIT-LAB-05"].id, profile_id=lab.id),
                RestrictionAssignment(target="device", target_id=devs["OTHER-PC"].id, profile_id=calm.id),
            ]
        )
        db.commit()
    command.upgrade(cfg, "0042")
    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT d.hostname, e.until FROM restriction_enforce e JOIN devices d ON d.id = e.device_id")
        ).all()
        assert [(h, u) for h, u in rows] == [("ORBIT-LAB-05", None)]
        # The profiles keep their settings.
        kept = conn.execute(text("SELECT settings FROM restriction_profiles WHERE name = 'Pilot blocks'")).scalar_one()
        assert "enforce" in (kept if isinstance(kept, str) else json.dumps(kept))
    command.downgrade(cfg, "0041")
    command.upgrade(cfg, "0042")
    engine.dispose()


def test_always_unlock_and_exception_last_until_ended(admin: TestClient) -> None:
    """Request 159: "Always (until I end it)" for an unlock and an exception."""
    step_up(admin, DEV_ADMIN_PASSWORD)
    pc = dev_id(admin, "BR2-R1-PC02")
    r = admin.post(
        f"/api/restrictions/devices/{pc}/unlocks",
        json={"setting": "usb_storage", "always": True, "reason": "Scanner PC"},
    )
    assert r.status_code == 201, r.text
    u = r.json()
    assert rx.is_always(datetime.fromisoformat(u["until"].replace("Z", "+00:00")))
    later = utcnow() + timedelta(days=400)
    with _db(admin) as db:
        d = db.get(Device, pc)
        policy = rx.device_policy(rx.PolicyContext.load(db, later), d)
    assert policy["unlocks"] == [{"id": u["id"], "setting": "usb_storage", "until": "2100-01-01T00:00:00Z"}]
    assert audit_rows(admin, "restrictions.unlock")[-1]["until"] == "always"
    r = admin.post(f"/api/restrictions/devices/{pc}/unlocks/{u['id']}/end")
    assert r.status_code == 200, r.text
    assert _policy(admin, "BR2-R1-PC02")[1]["unlocks"] == []
    body = {"setting": "uploads", "mode": "report", "value": "allowed", "note": "KRA portal", "always": True}
    r = admin.post(f"/api/restrictions/devices/{pc}/exceptions", json=body)
    assert r.status_code == 201, r.text
    with _db(admin) as db:
        eff = rx.PolicyContext.load(db, later).effective(db.get(Device, pc))
    assert eff.settings["uploads"]["source"] == "exception"
    assert audit_rows(admin, "restrictions.exception")[-1]["to"]["until"] == "always"
    no_end = {k: v for k, v in body.items() if k != "always"}
    assert admin.post(f"/api/restrictions/devices/{pc}/exceptions", json=no_end).status_code == 422
