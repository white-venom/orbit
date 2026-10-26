"""Request 146: "Update to latest" on the device page (app/update_to_latest.py, routers/update_to_latest.py): rights,
step-up, the typed word, the way (update now / Repair PC Helper), the market-hours override (audited, only here),
the once-per-5-minutes limit and a failed warning that never blocks the update."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from conftest import login, make_settings, staff_client
from control_helpers import audit_rows, dev_id, link_devices, node_of, step_up
from fastapi.testclient import TestClient
from sqlalchemy import select

import app.agent_updates as au
from app import helper_repair as hr
from app import update_to_latest as utl
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.config import Settings
from app.main import create_app
from app.mesh import CommandResult
from app.models import AgentRollout, AgentUpdateStatus, AgentVersion, Device
from app.timeutil import utcnow

PC = "HO-R1-PC01"
VERSION = "9.9.0"
HELD = "Trading PC: it updates after the market closes (NSE open until 15:30 IST)"
OK_OUTPUT = "ORBIT-MESSAGE|ok|0|Shown to sujeet\nORBIT-CHECK|0|SUCCESS: Attempted to run"


def _zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("agent/installer/Install-Orbit.ps1", "# installer")
    return buf.getvalue()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path, agent_installer_dir=str(tmp_path / "installer"))


@pytest.fixture
def c(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url="http://testserver") as client:
        assert login(client).status_code == 200
        d = Path(settings.agent_installer_dir)
        d.mkdir(parents=True, exist_ok=True)
        (d / f"Orbit-Agent-Installer-{VERSION}.zip").write_bytes(_zip())
        yield client


def _prepare(c: TestClient, *, version: str | None = "0.2.6", fresh_updater: bool = False, signed: bool = False) -> int:
    """The PC runs `version`; fresh_updater: its updater checked in just now; signed: release 9.9.0 exists."""
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.scalar(select(Device).where(Device.hostname == PC, Device.state != "retired"))
        assert d is not None
        d.agent_version = version
        row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == d.id))
        if row is None:
            row = AgentUpdateStatus(device_id=d.id)
            db.add(row)
        row.reported_version = version
        row.last_check_at = utcnow() - timedelta(minutes=1 if fresh_updater else 600)
        if signed and au.find_version(db, VERSION) is None:
            db.add(
                AgentVersion(
                    version=VERSION,
                    package_file="x.zip",
                    package_sha256="a" * 64,
                    manifest_sha256="b" * 64,
                )
            )
        db.commit()
        return int(d.id)


def test_repair_way_when_the_updater_is_silent(c: TestClient) -> None:
    mesh = link_devices(c, [PC])
    _prepare(c)
    device = dev_id(c, PC)
    plan = c.get(f"/api/devices/{device}/agent/update-to-latest").json()
    assert plan["outdated"] is True and plan["can_update"] is True and plan["path"] == "repair"
    assert plan["current_version"] == "0.2.6" and plan["target_version"] == VERSION
    # No fresh "confirm it's you": asked for first.
    assert c.post(f"/api/devices/{device}/agent/update-to-latest", json={"confirm": "update"}).status_code == 403
    step_up(c, DEV_ADMIN_PASSWORD)
    mesh.outputs[node_of(c, PC)] = CommandResult(ok=True, output="ORBIT-MESSAGE|ok|0|Shown to sujeet", exit_code=0)
    r = c.post(f"/api/devices/{device}/agent/update-to-latest", json={"confirm": "update"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["path"] == "repair" and body["job_id"] and body["from_version"] == "0.2.6"
    assert body["to_version"] == VERSION and body["warning_sent"] is True
    assert c.get(f"/api/jobs/{body['job_id']}").json()["kind"] == hr.KIND
    # The warning went to the PC's users first, as a msg.exe message from the admin.
    sent = mesh.calls_of("run_command")[0].args["script"]
    assert "IT is updating Orbit on this PC now" in sent and "msg.exe" in sent
    row = audit_rows(c, utl.ACTION)[-1]
    assert row["result"] == "ok" and row["path"] == "repair" and row["market_hours_overridden"] is False
    assert row["from_version"] == "0.2.6" and row["to_version"] == VERSION and row["warning_sent"] is True


def test_the_typed_word_is_required(c: TestClient) -> None:
    link_devices(c, [PC])
    _prepare(c)
    device = dev_id(c, PC)
    step_up(c, DEV_ADMIN_PASSWORD)
    for word in ("", "yes", "updat"):
        r = c.post(f"/api/devices/{device}/agent/update-to-latest", json={"confirm": word})
        assert r.status_code == 422 and r.json()["code"] == "confirm_word"
    assert audit_rows(c, utl.ACTION)[-1]["result"] == "refused"
    ok = c.post(f"/api/devices/{device}/agent/update-to-latest", json={"confirm": " Update "})
    assert ok.status_code == 200, ok.text


def test_update_now_way_overrides_market_hours_and_is_audited(c: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    mesh = link_devices(c, [PC])
    device = _prepare(c, fresh_updater=True, signed=True)
    monkeypatch.setattr(au, "market_hold", lambda _db, _d, _now: HELD)
    step_up(c, DEV_ADMIN_PASSWORD)
    mesh.outputs[node_of(c, PC)] = CommandResult(ok=True, output=OK_OUTPUT, exit_code=0)
    plan = c.get(f"/api/devices/{device}/agent/update-to-latest").json()
    assert plan["path"] == "update_now" and plan["market_hours"] is True and plan["market_hours_note"] == HELD
    r = c.post(f"/api/devices/{device}/agent/update-to-latest", json={"confirm": "update"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["path"] == "update_now" and body["job_id"] is None and body["market_hours_overridden"] is True
    scripts = [x.args["script"] for x in mesh.calls_of("run_command")]
    assert "IT is updating Orbit" in scripts[0] and r"\Orbit\Orbit Agent Update" in scripts[1]
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        rollout = next(
            r for r in db.scalars(select(AgentRollout)) if r.target == "devices" and r.target_ids == [device]
        )
        assert rollout.target == "devices" and rollout.target_ids == [device] and rollout.percent == 100
        d = db.get(Device, device)
        assert d is not None
        # Only this PC skips the hold, and only for a while.
        assert au.hold_overridden(db, d, utcnow()) is True
        assert au.hold_overridden(db, d, utcnow() + timedelta(hours=2)) is False
    row = audit_rows(c, utl.ACTION)[-1]
    assert row["market_hours_overridden"] is True and "market hours overridden" in row["note"]
    assert row["username"] == "admin" and row["path"] == "update_now" and row["rollout_id"] == rollout.id


def test_no_market_hold_means_no_override_note(c: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    mesh = link_devices(c, [PC])
    device = _prepare(c, fresh_updater=True, signed=True)
    monkeypatch.setattr(au, "market_hold", lambda _db, _d, _now: None)
    step_up(c, DEV_ADMIN_PASSWORD)
    mesh.outputs[node_of(c, PC)] = CommandResult(ok=True, output=OK_OUTPUT, exit_code=0)
    assert c.post(f"/api/devices/{device}/agent/update-to-latest", json={"confirm": "update"}).status_code == 200
    row = audit_rows(c, utl.ACTION)[-1]
    assert row["market_hours_overridden"] is False and "note" not in row


def test_a_task_that_cannot_start_falls_back_to_repair(c: TestClient) -> None:
    mesh = link_devices(c, [PC])
    device = _prepare(c, fresh_updater=True, signed=True)
    step_up(c, DEV_ADMIN_PASSWORD)
    mesh.outputs[node_of(c, PC)] = CommandResult(
        ok=True, output="ORBIT-CHECK|1|ERROR: The system cannot find the file specified.", exit_code=0
    )
    r = c.post(f"/api/devices/{device}/agent/update-to-latest", json={"confirm": "update"})
    assert r.status_code == 200, r.text
    body = r.json()
    # The message gave no result (its script printed nothing the message code knows) and the update still ran.
    assert body["path"] == "repair" and body["job_id"] and body["warning_sent"] is False
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert not [r for r in db.scalars(select(AgentRollout)) if r.target_ids == [device]]  # taken back
        d = db.get(Device, device)
        assert d is not None and au.hold_overridden(db, d, utcnow()) is False
    row = audit_rows(c, utl.ACTION)[-1]
    assert row["path"] == "repair" and "cannot find" in row["update_now_failed"]


def test_a_failed_warning_never_blocks_the_update(c: TestClient) -> None:
    mesh = link_devices(c, [PC])
    device = _prepare(c)
    step_up(c, DEV_ADMIN_PASSWORD)
    mesh.fail_nodes.add(node_of(c, PC))
    r = c.post(f"/api/devices/{device}/agent/update-to-latest", json={"confirm": "update"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["started"] is True and body["warning_sent"] is False and "could not" in body["warning_note"]
    assert audit_rows(c, utl.ACTION)[-1]["warning_sent"] is False


def test_rate_limit_answer(c: TestClient) -> None:
    link_devices(c, [PC])
    device = _prepare(c)
    step_up(c, DEV_ADMIN_PASSWORD)
    c.app.state.agent_limiter.hit(f"update-to-latest:{device}", *utl.LIMIT)  # type: ignore[attr-defined]
    r = c.post(f"/api/devices/{device}/agent/update-to-latest", json={"confirm": "update"})
    assert r.status_code == 429 and r.json()["code"] == "too_many_requests"


def test_refusals_and_rights(c: TestClient) -> None:
    link_devices(c, [PC])
    device = _prepare(c)
    step_up(c, DEV_ADMIN_PASSWORD)
    viewer = staff_client(c, "update.viewer", ["devices.view", "remote.control"], {"all": True})
    assert viewer.post(f"/api/devices/{device}/agent/update-to-latest", json={"confirm": "update"}).status_code == 403
    assert viewer.get(f"/api/devices/{device}/agent/update-to-latest").status_code == 403
    # Already on the latest: nothing to do.
    _prepare(c, version=VERSION)
    plan = c.get(f"/api/devices/{device}/agent/update-to-latest").json()
    assert plan["outdated"] is False and plan["can_update"] is False  # no button at all
    r = c.post(f"/api/devices/{device}/agent/update-to-latest", json={"confirm": "update"})
    assert r.status_code == 409 and r.json()["code"] == "up_to_date"


def test_offline_pc_is_refused(c: TestClient) -> None:
    link_devices(c, [PC], offline={PC})
    device = _prepare(c)
    # The button still shows, switched off with the reason.
    plan = c.get(f"/api/devices/{device}/agent/update-to-latest").json()
    assert plan["outdated"] is True and plan["can_update"] is False and "off" in plan["blocker"]
    step_up(c, DEV_ADMIN_PASSWORD)
    r = c.post(f"/api/devices/{device}/agent/update-to-latest", json={"confirm": "update"})
    assert r.status_code == 409 and r.json()["code"] == "device_offline"


def test_the_override_lifts_the_hold_for_that_pc_only(
    c: TestClient, monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    from app.routers.agent_updates import _offer_for

    device = _prepare(c)
    monkeypatch.setattr(au, "market_hold", lambda _db, _d, _now: HELD)
    monkeypatch.setattr(au, "decide_offer", lambda *_a, **_k: au.Offer(True, None, VERSION, "upgrade"))
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.get(Device, device)
        assert d is not None
        assert _offer_for(db, settings, d, "0.2.6", None)[1].reason == "market_hours"  # type: ignore[arg-type]
        au.set_hold_override(db, device, utcnow() + timedelta(hours=1), utcnow())
        db.commit()
        assert _offer_for(db, settings, d, "0.2.6", None)[1].update is True  # type: ignore[arg-type]
        au.set_hold_override(db, device, None, utcnow())
        db.commit()
        assert _offer_for(db, settings, d, "0.2.6", None)[1].reason == "market_hours"  # type: ignore[arg-type]

def test_old_helpers_lists_old_pcs(c: TestClient) -> None:
    link_devices(c, [PC])
    _prepare(c, version="0.2.6")
    r = c.get("/api/agent-updates/old-helpers")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["target_version"] == VERSION
    row = next(x for x in body["items"] if x["hostname"] == PC)
    assert row["current_version"] == "0.2.6" and row["can_update"] is True
    _prepare(c, version=VERSION)
    assert not any(x["hostname"] == PC for x in c.get("/api/agent-updates/old-helpers").json()["items"])
