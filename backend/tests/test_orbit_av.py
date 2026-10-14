"""T11 antivirus versus PC Helper: the orbit.antivirus value cleaned into Device.security["orbit_av"] (always valid for
the device page), the Zabbix mapping next to orbit.security, the device API field, and the alert "Antivirus acted on an
Orbit file on <PC>" (opens on a new detection, bumps on a newer one, never reopens one a person closed, closes itself
after 7 quiet days)."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import alerts as al
from app import orbit_av
from app.models import Alert, Device
from app.providers.zabbix import KEY_ANTIVIRUS, KEY_SECURITY, map_inventory
from app.schemas import SecurityOut
from app.timeutil import iso, utcnow


def _db(c: TestClient) -> Any:
    return c.app.state.sessionmaker()  # type: ignore[attr-defined]


def _pc(db: Any) -> Device:
    d = db.scalars(select(Device).where(Device.state == "approved", Device.type == "pc").order_by(Device.id)).first()
    assert d is not None
    return d  # type: ignore[no-any-return]


def _raw(detections: list[dict[str, Any]] | None = None, **exclusion: Any) -> dict[str, Any]:
    return {
        "exclusion": {
            "state": "yes",
            "reason": None,
            "paths": ["C:\\Program Files\\Orbit", "C:\\ProgramData\\Orbit\\cache"],
            "missing": [],
            "choice": "on",
            "set_at": "2026-10-13T04:00:00Z",
            **exclusion,
        },
        "defender": {"present": True, "mode": "Normal", "real_time": True, "tamper_protected": False},
        "other_av": [{"name": "Quick Heal Total Security", "enabled": True, "up_to_date": True}],
        "detections": detections or [],
        "exclusion_changes": [],
        "events": "ok",
        "collected_at": "2026-10-13T08:00:00Z",
    }


def _hit(at: str, threat: str = "Trojan:Win32/Wacatac.B!ml", action: str = "Quarantine") -> dict[str, Any]:
    return {
        "at": at,
        "event_id": 1117,
        "threat": threat,
        "action": action,
        "path": "C:\\Program Files\\Orbit\\tray\\Orbit.exe",
    }


# ---- cleaning ---------------------------------------------------------------------------------------------------


def test_clean_keeps_the_shape_and_clips_bad_values() -> None:
    assert orbit_av.clean(None) is None and orbit_av.clean([1]) is None and orbit_av.clean("x") is None
    good = orbit_av.clean(_raw([_hit("2026-10-12T05:00:00Z")]))
    assert good is not None
    assert good["exclusion"]["state"] == "yes" and good["exclusion"]["choice"] == "on"
    assert good["other_av"] == [{"name": "Quick Heal Total Security", "enabled": True, "up_to_date": True}]
    assert good["detections"][0]["at"] == "2026-10-12T05:00:00Z" and good["detections"][0]["event_id"] == 1117
    bad = orbit_av.clean(
        {
            "exclusion": {"state": "hacked", "reason": "<script>", "paths": ["x" * 999, 5, None], "choice": "maybe"},
            "defender": "yes",
            "other_av": [{"name": ""}, {"name": "K7\x00 Total Security", "enabled": 1}, "Kaspersky"],
            "detections": [{"at": "not a time", "event_id": 4, "threat": {"a": 1}, "path": "p" * 999}] * 40,
            "exclusion_changes": [
                {"change": "edited", "path": "x"},
                {"change": "removed", "path": "C:\\Program Files\\Orbit"},
            ],
            "events": "maybe",
        }
    )
    assert bad is not None
    assert bad["exclusion"] == {
        "state": "unknown",
        "reason": None,
        "paths": ["x" * 260, "5"],
        "missing": [],
        "unsafe": [],
        "choice": None,
        "set_at": None,
    }
    assert bad["defender"] is None and bad["events"] is None
    assert bad["other_av"] == [{"name": "K7 Total Security", "enabled": True, "up_to_date": True}]
    assert len(bad["detections"]) == orbit_av.MAX_DETECTIONS
    assert bad["detections"][0] == {"at": None, "event_id": 1116, "threat": None, "action": None, "path": "p" * 260}
    assert bad["exclusion_changes"] == [{"at": None, "change": "removed", "path": "C:\\Program Files\\Orbit"}]
    unsafe = orbit_av.clean(
        _raw(None, state="unsafe", reason="users_can_write", unsafe=["C:\\ProgramData\\Orbit\\cache"])
    )
    assert unsafe is not None and unsafe["exclusion"]["state"] == "unsafe"
    assert unsafe["exclusion"]["unsafe"] == ["C:\\ProgramData\\Orbit\\cache"]
    # Whatever comes in, the device page's security card still validates (a bad value would empty it).
    for v in (good, bad, unsafe):
        out = SecurityOut.model_validate({"antivirus": None, "orbit_av": v})
        assert out.orbit_av is not None


def test_secrets_in_command_lines_are_masked() -> None:
    m = orbit_av.mask_secrets
    assert m('C:\\Users\\amit\\Downloads\\Orbit-Setup.exe /quiet /code=K7P-4QX-M2 /alias="Desk"') == (
        'C:\\Users\\amit\\Downloads\\Orbit-Setup.exe /quiet /code=*** /alias="Desk"'
    )
    assert m("tool.exe -Password hunter2 -User amit") == "tool.exe -Password *** -User amit"
    assert m("x.exe --token abc123 /key:ZZZ") == "x.exe --token *** /key:***"
    assert m("https://h/x?code=ABC&b=1") == "https://h/x?code=***&b=1"
    assert m("C:\\Program Files\\Orbit\\tray\\Orbit.exe") == "C:\\Program Files\\Orbit\\tray\\Orbit.exe"
    assert m(None) is None
    # bare code:, JSON "code":"X", Authorization: Bearer X, token= / PASSWORD= in any case
    assert m("setup.exe code: K7P-4QX-M2 done") == "setup.exe code: *** done"
    assert m('{"code":"K7P-4QX-M2","a":"b"}') == '{"code":***,"a":"b"}'
    assert m("curl -H Authorization: Bearer abc.DEF-123 https://h") == "curl -H Authorization: *** https://h"
    assert m("x --header Bearer abc.DEF-123456") == "x --header Bearer ***"
    assert m("a.exe TOKEN=abc123 PassWord=hunter2&b=1") == "a.exe TOKEN=*** PassWord=***&b=1"
    assert "K7P" not in (m("run Install-Code: K7P-4QX") or "")
    raw = _raw([{**_hit("2026-10-12T05:00:00Z"), "path": "C:\\x\\Orbit-Setup.exe /code=K7P-4QX-M2"}])
    cleaned = orbit_av.clean(raw)
    assert cleaned is not None and cleaned["detections"][0]["path"] == "C:\\x\\Orbit-Setup.exe /code=***"


def test_map_inventory_puts_it_next_to_orbit_security() -> None:
    sec = {
        "antivirus": {"name": "Microsoft Defender Antivirus", "enabled": True, "up_to_date": True},
        "windows_update": None,
    }
    items = {
        KEY_SECURITY: {"lastvalue": json.dumps(sec)},
        KEY_ANTIVIRUS: {
            "lastvalue": json.dumps(_raw(None, state="blocked", reason="policy", missing=["C:\\Program Files\\Orbit"]))
        },
    }
    out = map_inventory(items)
    av = out["security"]["orbit_av"]
    assert av["exclusion"]["state"] == "blocked" and av["exclusion"]["reason"] == "policy"
    assert out["security"]["antivirus"]["name"] == "Microsoft Defender Antivirus"
    # Without the security status (no value yet) nothing is stored on its own (it would replace the whole card).
    assert "security" not in map_inventory({KEY_ANTIVIRUS: items[KEY_ANTIVIRUS]})
    # An older agent / template without the item: no orbit_av.
    assert "orbit_av" not in map_inventory({KEY_SECURITY: items[KEY_SECURITY]})["security"]
    # Not JSON: left out.
    assert (
        "orbit_av"
        not in map_inventory({KEY_SECURITY: items[KEY_SECURITY], KEY_ANTIVIRUS: {"lastvalue": "oops"}})["security"]
    )


def test_device_api_shows_it(admin: TestClient) -> None:
    with _db(admin) as db:
        d = _pc(db)
        d.security = {**(d.security or {}), "orbit_av": orbit_av.clean(_raw(None, state="no", reason="not_tried"))}
        db.commit()
        did = d.id
    body = admin.get(f"/api/devices/{did}").json()
    av = body["security"]["orbit_av"]
    assert av["exclusion"]["state"] == "no" and av["exclusion"]["reason"] == "not_tried"
    assert av["other_av"][0]["name"] == "Quick Heal Total Security"
    # The rest of the card is still there.
    assert "antivirus" in body["security"]


# ---- the alert --------------------------------------------------------------------------------------------------


def _clear(db: Any) -> None:
    for a in db.scalars(select(Alert)):
        db.delete(a)
    db.commit()


def _set(db: Any, d: Device, detections: list[dict[str, Any]]) -> None:
    d.discovered_by = "agent"
    d.security = {
        "antivirus": {"name": "Microsoft Defender Antivirus", "enabled": True, "up_to_date": True},
        "orbit_av": orbit_av.clean(_raw(detections)),
    }
    db.commit()


def _alerts(db: Any, d: Device) -> list[Alert]:
    return list(
        db.scalars(select(Alert).where(Alert.rule == orbit_av.RULE, Alert.device_id == d.id).order_by(Alert.id))
    )


def test_rule_is_listed_and_can_be_switched_off(admin: TestClient) -> None:
    with _db(admin) as db:
        state = {r["id"]: r for r in al.rules_state(db)}
        assert state["pc.av_orbit"]["label"] == "Antivirus acted on an Orbit file" and state["pc.av_orbit"]["enabled"]
        _clear(db)
        d = _pc(db)
        now = utcnow()
        _set(db, d, [_hit(iso(now - timedelta(hours=2)))])
        al.save_rules(db, {"pc.av_orbit": {"enabled": False}}, "t")
        al.sync_status(db, now)
        db.commit()
        assert _alerts(db, d) == []


def test_alert_opens_bumps_and_closes_after_seven_quiet_days(admin: TestClient) -> None:
    with _db(admin) as db:
        _clear(db)
        d = _pc(db)
        now = utcnow()
        first = now - timedelta(days=1)
        # An old detection (8 days) alone raises nothing.
        _set(db, d, [_hit(iso(now - timedelta(days=8)))])
        al.sync_status(db, now)
        db.commit()
        assert _alerts(db, d) == []

        _set(db, d, [_hit(iso(first)), _hit(iso(now - timedelta(days=8)))])
        al.sync_status(db, now)
        db.commit()
        [a] = _alerts(db, d)
        assert a.status == "open" and a.severity == "warning" and a.count == 1
        assert a.title == f"Antivirus acted on an Orbit file on {d.hostname}"
        assert "Trojan:Win32/Wacatac.B!ml" in (a.summary or "") and "antivirus-allow-pc-helper.md" in (a.summary or "")
        assert (
            a.detail["newest_at"] == iso(first)
            and a.detail["detections"] == 2
            and a.detail["path"].endswith("Orbit.exe")
        )

        # The same data again: no count bump.
        al.sync_status(db, now)
        db.commit()
        assert db.get(Alert, a.id).count == 1

        # A newer detection: the same alert, counted again, with the new time.
        newer = now - timedelta(hours=1)
        _set(db, d, [_hit(iso(newer), threat="HackTool:Win32/RemoteAdmin"), _hit(iso(first))])
        al.sync_status(db, now)
        db.commit()
        a = db.get(Alert, a.id)
        assert a.count == 2 and a.detail["newest_at"] == iso(newer) and a.title.endswith(d.hostname)

        # Seven days without a new one: closed by itself.
        later = newer + timedelta(days=7, minutes=1)
        al.sync_status(db, later)
        db.commit()
        a = db.get(Alert, a.id)
        assert a.status == "resolved" and a.resolved_by == "auto" and "7 days" in (a.resolve_reason or "")


def test_a_person_closed_alert_stays_closed_until_a_new_detection(admin: TestClient) -> None:
    with _db(admin) as db:
        _clear(db)
        d = _pc(db)
        now = utcnow()
        hit_at = now - timedelta(hours=3)
        _set(db, d, [_hit(iso(hit_at))])
        al.sync_status(db, now)
        db.commit()
        [a] = _alerts(db, d)
        al.resolve_alert(db, key=a.key, reason="Checked: Orbit's own file", by="admin")
        db.commit()
        al.sync_status(db, now)
        db.commit()
        assert [x.status for x in _alerts(db, d)] == ["resolved"]
        _set(db, d, [_hit(iso(now - timedelta(minutes=5))), _hit(iso(hit_at))])
        al.sync_status(db, now)
        db.commit()
        rows = _alerts(db, d)
        assert [x.status for x in rows] == ["resolved", "open"] and rows[1].count == 1


def test_linux_and_unapproved_devices_never_alert(admin: TestClient) -> None:
    with _db(admin) as db:
        _clear(db)
        d = _pc(db)
        now = utcnow()
        _set(db, d, [_hit(iso(now - timedelta(hours=1)))])
        d.state = "pending"
        db.commit()
        al.sync_status(db, now)
        db.commit()
        assert _alerts(db, d) == []


def test_a_broken_value_never_breaks_the_alert_sync(admin: TestClient) -> None:
    with _db(admin) as db:
        _clear(db)
        d = _pc(db)
        d.discovered_by = "agent"
        d.security = {"antivirus": None, "orbit_av": {"detections": "nope"}}
        db.commit()
        al.sync_status(db, utcnow())  # must not raise
        db.commit()
        assert _alerts(db, d) == []
