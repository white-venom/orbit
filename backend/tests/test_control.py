"""The Phase 2 control guard rails (app/control.py), through a test-only router: rights, approved devices,
manage scope (a served server is view-only), step-up last, one audit entry per device with the result."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any

import pytest
from conftest import STAFF_PASSWORD, branch_id, login, make_settings, staff_client
from fastapi import APIRouter, Depends, Request
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import select

from app.bootstrap import DEV_ADMIN_PASSWORD
from app.control import BulkControl, ControlTarget, record_control, require_bulk_control, require_device_control
from app.deps import DbDep
from app.main import create_app
from app.models import AuditLog, Device

fake_control_router = APIRouter(prefix="/test-control")
Restart = Annotated[ControlTarget, Depends(require_device_control("power.control", "power.restart"))]
RunScript = Annotated[BulkControl, Depends(require_bulk_control("scripts.run", "scripts.run"))]


class IdsIn(BaseModel):
    device_ids: list[int]


@fake_control_router.post("/devices/{device_id}/restart")
def fake_restart(target: Restart, request: Request, db: DbDep) -> dict[str, Any]:
    ok = target.device.hostname != "BR1-R1-PC02"  # pretend this one did not answer
    record_control(
        db, request, target.user, "power.restart", target.device, "ok" if ok else "failed", None if ok else "offline"
    )
    return {"device": target.device.hostname, "ok": ok}


@fake_control_router.post("/scripts/run")
def fake_run(body: IdsIn, bulk: RunScript, request: Request, db: DbDep) -> dict[str, Any]:
    devices = bulk.check(body.device_ids)
    for d in devices:
        record_control(db, request, bulk.user, "scripts.run", d, "ok", detail={"script": "hello"}, commit=False)
    db.commit()
    return {"devices": [d.hostname for d in devices]}


@pytest.fixture
def app_client(tmp_path: Path) -> Iterator[TestClient]:
    app = create_app(make_settings(tmp_path))
    app.include_router(fake_control_router, prefix="/api")
    with TestClient(app, base_url="http://testserver") as c:
        assert login(c).status_code == 200
        yield c


def dev_id(c: TestClient, hostname: str) -> int:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        found = db.scalar(select(Device.id).where(Device.hostname == hostname, Device.state != "retired"))
        assert found is not None, hostname
        return int(found)


def audit(c: TestClient, action: str) -> list[dict[str, Any]]:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        rows = db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)).all()
        return [{"username": r.username, "target_id": r.target_id, **r.detail} for r in rows]


def br1_staff(c: TestClient, rights: list[str]) -> TestClient:
    br1 = branch_id(c, "BR1")
    return staff_client(c, f"br1x{len(rights)}", ["devices.view", *rights], {"all": False, "branch_ids": [br1]})


def step_up(c: TestClient, password: str) -> None:
    assert c.post("/api/auth/step-up", json={"password": password}).status_code == 200


def test_single_device_rules_in_order(app_client: TestClient) -> None:
    admin = app_client
    pc1, pc2 = dev_id(admin, "BR1-R1-PC01"), dev_id(admin, "BR1-R1-PC02")
    ho_pc, rdp01 = dev_id(admin, "HO-R1-PC01"), dev_id(admin, "HO-SR-RDP01")  # RDP01 serves Branch 1

    # 1. The right.
    no_right = br1_staff(admin, [])
    r = no_right.post(f"/api/test-control/devices/{pc1}/restart")
    assert r.status_code == 403 and r.json() == {"detail": "Missing permission: power.control", "code": "forbidden"}
    assert audit(admin, "power.restart")[-1] == {
        "username": no_right.get("/api/auth/me").json()["username"],
        "target_id": pc1,
        "target": {"id": pc1, "name": None},
        "result": "refused",
        "reason": "missing_permission:power.control",
    }

    c = br1_staff(admin, ["power.control"])
    # 2. Outside what the user can see: 404, and the audit entry names no device.
    r = c.post(f"/api/test-control/devices/{ho_pc}/restart")
    assert r.status_code == 404
    assert audit(admin, "power.restart")[-1]["target"] == {"id": ho_pc, "name": None}
    assert audit(admin, "power.restart")[-1]["reason"] == "not_found"
    assert c.post("/api/test-control/devices/999999/restart").status_code == 404

    # 3. A server the user sees only because it serves their branch: view only.
    r = c.post(f"/api/test-control/devices/{rdp01}/restart")
    assert r.status_code == 403 and "can't control it" in r.json()["detail"]
    assert audit(admin, "power.restart")[-1]["target"] == {"id": rdp01, "name": "HO-SR-RDP01"}
    assert audit(admin, "power.restart")[-1]["reason"] == "view_only"

    # 4. Not approved.
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.get(Device, pc2)
        assert d is not None
        d.state = "pending"
        db.commit()
    r = c.post(f"/api/test-control/devices/{pc2}/restart")
    assert r.status_code == 409 and r.json()["code"] == "device_not_approved"
    assert audit(admin, "power.restart")[-1]["reason"] == "not_approved"
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.get(Device, pc2)
        assert d is not None
        d.state = "approved"
        db.commit()

    # 5. Step-up last; the prompt itself is not an audited refusal.
    before = len(audit(admin, "power.restart"))
    r = c.post(f"/api/test-control/devices/{pc1}/restart")
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    assert len(audit(admin, "power.restart")) == before

    step_up(c, STAFF_PASSWORD)
    r = c.post(f"/api/test-control/devices/{pc1}/restart")
    assert r.status_code == 200 and r.json() == {"device": "BR1-R1-PC01", "ok": True}
    ok = audit(admin, "power.restart")[-1]
    assert ok["target"] == {"id": pc1, "name": "BR1-R1-PC01"} and ok["result"] == "ok" and "reason" not in ok
    r = c.post(f"/api/test-control/devices/{pc2}/restart")
    assert r.status_code == 200
    assert audit(admin, "power.restart")[-1] | {"username": ""} == {
        "username": "",
        "target_id": pc2,
        "target": {"id": pc2, "name": "BR1-R1-PC02"},
        "result": "failed",
        "reason": "offline",
    }


def test_super_admin_controls_everything_after_step_up(app_client: TestClient) -> None:
    rdp01 = dev_id(app_client, "HO-SR-RDP01")
    r = app_client.post(f"/api/test-control/devices/{rdp01}/restart")
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(app_client, DEV_ADMIN_PASSWORD)
    assert app_client.post(f"/api/test-control/devices/{rdp01}/restart").status_code == 200


def test_bulk_refuses_the_whole_request_and_names_the_devices(app_client: TestClient) -> None:
    admin = app_client
    pc1, pc2 = dev_id(admin, "BR1-R1-PC01"), dev_id(admin, "BR1-R1-PC02")
    ho_pc, rdp01 = dev_id(admin, "HO-R1-PC01"), dev_id(admin, "HO-SR-RDP01")

    assert (
        br1_staff(admin, ["power.control"])
        .post("/api/test-control/scripts/run", json={"device_ids": [pc1]})
        .json()["code"]
        == "forbidden"
    )

    c = br1_staff(admin, ["scripts.run", "devices.manage"])
    step_up(c, STAFF_PASSWORD)
    # One the user can't see: 404 for the whole request, nothing runs.
    r = c.post("/api/test-control/scripts/run", json={"device_ids": [pc1, ho_pc]})
    assert r.status_code == 404 and r.json()["detail"] == f"Devices not found: {ho_pc}"
    # One seen only through the served branch: 403 naming it.
    r = c.post("/api/test-control/scripts/run", json={"device_ids": [pc1, pc2, rdp01]})
    assert r.status_code == 403
    assert r.json()["detail"] == "These devices are outside the branches and rooms you can manage: HO-SR-RDP01"
    assert [e["result"] for e in audit(admin, "scripts.run")] == ["refused", "refused", "refused"]
    assert {e["reason"] for e in audit(admin, "scripts.run")} == {
        "missing_permission:scripts.run",
        "not_found",
        "view_only",
    }
    # Empty list: 422.
    assert c.post("/api/test-control/scripts/run", json={"device_ids": []}).status_code == 422

    # All allowed: runs on each, one audit entry per device.
    r = c.post("/api/test-control/scripts/run", json={"device_ids": [pc2, pc1, pc2]})
    assert r.status_code == 200 and r.json() == {"devices": ["BR1-R1-PC02", "BR1-R1-PC01"]}
    oks = [e for e in audit(admin, "scripts.run") if e["result"] == "ok"]
    assert [e["target"]["name"] for e in oks] == ["BR1-R1-PC02", "BR1-R1-PC01"]
    assert all(e["script"] == "hello" for e in oks)


def test_bulk_checks_the_step_up_after_the_devices(app_client: TestClient) -> None:
    admin = app_client
    pc1, rdp01 = dev_id(admin, "BR1-R1-PC01"), dev_id(admin, "HO-SR-RDP01")
    c = br1_staff(admin, ["scripts.run"])
    # Without a grant a refused device is still reported first (nobody types a password for nothing).
    r = c.post("/api/test-control/scripts/run", json={"device_ids": [pc1, rdp01]})
    assert r.status_code == 403 and r.json()["code"] == "forbidden"
    r = c.post("/api/test-control/scripts/run", json={"device_ids": [pc1]})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    # Pending devices are refused with their names.
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.get(Device, pc1)
        assert d is not None
        d.state = "pending"
        db.commit()
    r = c.post("/api/test-control/scripts/run", json={"device_ids": [pc1]})
    assert r.status_code == 409 and r.json()["detail"].endswith("Not approved: BR1-R1-PC01")
