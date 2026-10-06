"""The jobs API (routers/jobs.py): who sees which jobs (the kind's right + the devices in view, counts of only
those), filters, the job page with clipped output, cancel (creator or super admin), retry of failed / expired
devices through the same guard rails, and the device list for the pickers."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from conftest import STAFF_PASSWORD, branch_id, staff_client
from control_helpers import audit_rows, dev_id, link_devices, node_of, run_jobs, step_up
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import jobs
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.jobs import Handler, TargetOutcome
from app.mesh import CommandResult
from app.models import ControlJob, ControlJobTarget, Device
from app.routers.jobs import OUTPUT_PREVIEW


def script_id(c: TestClient, name: str = "Show free disk space") -> int:
    return next(s["id"] for s in c.get("/api/scripts").json()["items"] if s["name"] == name)


def run_script(c: TestClient, hosts: list[str], name: str = "Show free disk space") -> dict[str, Any]:
    r = c.post(f"/api/scripts/{script_id(c, name)}/run", json={"device_ids": [dev_id(c, h) for h in hosts]})
    assert r.status_code == 201, r.text
    return r.json()  # type: ignore[no-any-return]


@pytest.fixture
def power_kind() -> Iterator[None]:
    """A stand-in power kind (the real ones belong to app/power.py): no retry support."""
    jobs.register("power.test", Handler(run=lambda ctx: TargetOutcome("ok")))
    yield
    jobs.HANDLERS.pop("power.test", None)


def test_visibility_counts_and_filters(admin: TestClient, power_kind: None) -> None:
    link_devices(admin, ["BR1-R1-PC01", "BR1-R1-PC02", "HO-R1-PC01"])
    step_up(admin, DEV_ADMIN_PASSWORD)
    mixed = run_script(admin, ["BR1-R1-PC01", "HO-R1-PC01", "BR1-R1-PC02"])
    ho_only = run_script(admin, ["HO-R1-PC01"])
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        power = jobs.create_job(
            db, kind="power.test", title="Restart", devices=[db.get(Device, dev_id(admin, "BR1-R1-PC01"))], user=None
        )
        power_id = power.id

    everything = admin.get("/api/jobs").json()
    assert [j["id"] for j in everything["items"]] == [power_id, ho_only["id"], mixed["id"]]  # newest first
    assert everything["total"] == 3
    assert admin.get("/api/jobs", params={"kind": "power"}).json()["total"] == 1
    assert admin.get("/api/jobs", params={"kind": "script.run"}).json()["total"] == 2
    assert admin.get("/api/jobs", params={"created_by": "me"}).json()["total"] == 2
    assert admin.get("/api/jobs", params={"device_id": dev_id(admin, "BR1-R1-PC02")}).json()["total"] == 1
    assert admin.get("/api/jobs", params={"status": "open"}).json()["total"] == 3
    assert admin.get("/api/jobs", params={"limit": 1, "offset": 1}).json()["items"][0]["id"] == ho_only["id"]

    # Branch 1 staff with scripts.run: only jobs with a Branch 1 device, counted over those devices only.
    scope = {"all": False, "branch_ids": [branch_id(admin, "BR1")]}
    c = staff_client(admin, "br1jobs", ["devices.view", "scripts.run"], scope)
    seen = c.get("/api/jobs").json()
    assert [j["id"] for j in seen["items"]] == [mixed["id"]]
    assert seen["items"][0]["counts"]["total"] == 2 and seen["items"][0]["devices_label"] == "BR1-R1-PC01, BR1-R1-PC02"
    assert c.get(f"/api/jobs/{ho_only['id']}").status_code == 404
    assert c.get(f"/api/jobs/{power_id}").status_code == 404  # no power.control
    detail = c.get(f"/api/jobs/{mixed['id']}").json()
    assert [t["hostname"] for t in detail["targets"]] == ["BR1-R1-PC01", "BR1-R1-PC02"]
    assert detail["targets"][0]["branch_name"] == "Branch 1" and detail["targets"][0]["room_name"] == "Billing"

    # Without any control right the list is refused.
    viewer = staff_client(admin, "viewer", ["devices.view"], scope)
    assert viewer.get("/api/jobs").status_code == 403
    power_staff = staff_client(admin, "power1", ["devices.view", "power.control"], scope)
    assert [j["id"] for j in power_staff.get("/api/jobs").json()["items"]] == [power_id]


def test_output_is_clipped_on_the_job_page(admin: TestClient) -> None:
    mesh = link_devices(admin, ["HO-R1-PC01"])
    long_output = "x" * (OUTPUT_PREVIEW + 500)
    mesh.outputs[node_of(admin, "HO-R1-PC01")] = CommandResult(ok=True, output=long_output, exit_code=0)
    step_up(admin, DEV_ADMIN_PASSWORD)
    job = run_script(admin, ["HO-R1-PC01"])
    run_jobs(admin)
    t = admin.get(f"/api/jobs/{job['id']}").json()["targets"][0]
    assert t["output_clipped"] is True and len(t["output"]) == OUTPUT_PREVIEW
    full = admin.get(f"/api/jobs/{job['id']}/targets/{t['id']}").json()
    assert full["output"] == long_output and full["output_clipped"] is False
    assert admin.get(f"/api/jobs/{job['id']}/targets/{t['id'] + 999}").status_code == 404


def test_cancel_by_creator_or_super_admin(admin: TestClient) -> None:
    link_devices(admin, ["BR1-R1-PC01", "BR1-R1-PC02"], offline={"BR1-R1-PC01", "BR1-R1-PC02"})
    scope = {"all": False, "branch_ids": [branch_id(admin, "BR1")]}
    maker = staff_client(admin, "maker", ["devices.view", "scripts.run"], scope)
    other = staff_client(admin, "other", ["devices.view", "scripts.run"], scope)
    step_up(maker, STAFF_PASSWORD)
    job = run_script(maker, ["BR1-R1-PC01", "BR1-R1-PC02"])
    run_jobs(admin)
    detail = maker.get(f"/api/jobs/{job['id']}").json()
    assert detail["can_cancel"] is True and detail["counts"]["waiting"] == 2
    assert other.get(f"/api/jobs/{job['id']}").json()["can_cancel"] is False
    r = other.post(f"/api/jobs/{job['id']}/cancel")
    assert r.status_code == 403 and "Only the person who started this job" in r.json()["detail"]

    r = maker.post(f"/api/jobs/{job['id']}/cancel")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "cancelled" and body["counts"]["cancelled"] == 2 and body["can_cancel"] is False
    assert maker.post(f"/api/jobs/{job['id']}/cancel").json()["code"] == "job_finished"
    entry = audit_rows(admin, "job.cancel")[-1]
    assert entry["username"] == "maker" and entry["cancelled"] == 2 and entry["target_type"] == "control_job"
    # A super admin can cancel anyone's job.
    step_up(maker, STAFF_PASSWORD)
    second = run_script(maker, ["BR1-R1-PC01"])
    assert admin.post(f"/api/jobs/{second['id']}/cancel").json()["status"] == "cancelled"


def test_retry_failed_and_expired_devices(admin: TestClient, power_kind: None) -> None:
    mesh = link_devices(admin, ["HO-R1-PC01", "HO-R1-PC02", "HO-R1-PC03"], offline={"HO-R1-PC03"})
    mesh.outputs[node_of(admin, "HO-R1-PC02")] = CommandResult(ok=True, output="no", exit_code=2)
    step_up(admin, DEV_ADMIN_PASSWORD)
    job = run_script(admin, ["HO-R1-PC01", "HO-R1-PC02", "HO-R1-PC03"])
    run_jobs(admin)
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        j = db.get(ControlJob, job["id"])
        assert j is not None
        j.expires_at = j.created_at - timedelta(minutes=1)  # PC03 never came back in time
        db.commit()
    run_jobs(admin)
    detail = admin.get(f"/api/jobs/{job['id']}").json()
    assert [t["status"] for t in detail["targets"]] == ["ok", "failed", "expired"] and detail["can_retry"] is True

    r = admin.post(f"/api/jobs/{job['id']}/retry", json={"which": "failed"})
    assert r.status_code == 201, r.text
    retry = r.json()
    assert retry["title"] == "Retry: Script: Show free disk space (v1)" and retry["params"]["retry_of"] == job["id"]
    assert retry["devices_label"] == "HO-R1-PC02"
    r = admin.post(f"/api/jobs/{retry['id']}/retry", json={"which": "failed"})
    assert r.status_code == 409  # nothing failed yet in the retry
    expired = admin.post(f"/api/jobs/{job['id']}/retry", json={"which": "expired"}).json()
    assert expired["devices_label"] == "HO-R1-PC03"
    runs = [e for e in audit_rows(admin, "script.run") if e.get("retry_of") == job["id"]]
    assert [e["target"]["name"] for e in runs] == ["HO-R1-PC02", "HO-R1-PC03"]
    assert runs[0]["script"]["name"] == "Show free disk space"

    # Staff without the right: refused (audited); kinds that don't support retry: 409.
    viewer = staff_client(admin, "powerless", ["devices.view", "power.control"], {"all": True})
    assert viewer.post(f"/api/jobs/{job['id']}/retry", json={"which": "failed"}).status_code == 404
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        p = jobs.create_job(
            db, kind="power.test", title="Restart", devices=[db.get(Device, dev_id(admin, "HO-R1-PC01"))], user=None
        )
        t = db.scalar(select(ControlJobTarget).where(ControlJobTarget.job_id == p.id))
        assert t is not None
        t.status = "failed"
        db.commit()
        power_id = p.id
    assert admin.get(f"/api/jobs/{power_id}").json()["can_retry"] is False
    r = admin.post(f"/api/jobs/{power_id}/retry", json={"which": "failed"})
    assert r.status_code == 409 and r.json()["code"] == "retry_not_supported"


def test_retry_needs_step_up_and_scope(admin: TestClient) -> None:
    link_devices(admin, ["BR1-R1-PC01"])
    mesh = admin.app.state.mesh  # type: ignore[attr-defined]
    mesh.outputs[node_of(admin, "BR1-R1-PC01")] = CommandResult(ok=False, error="The PC refused it", exit_code=1)
    scope = {"all": False, "branch_ids": [branch_id(admin, "BR1")]}
    c = staff_client(admin, "retrier", ["devices.view", "scripts.run"], scope)
    step_up(admin, DEV_ADMIN_PASSWORD)
    job = run_script(admin, ["BR1-R1-PC01"])
    run_jobs(admin)
    r = c.post(f"/api/jobs/{job['id']}/retry", json={"which": "failed"})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(c, STAFF_PASSWORD)
    assert c.post(f"/api/jobs/{job['id']}/retry", json={"which": "failed"}).status_code == 201
    # The device moved out of the staff's branch since: it can't be retried by them any more.
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.get(Device, dev_id(admin, "BR1-R1-PC01"))
        ho_room = db.get(Device, dev_id(admin, "HO-R1-PC01"))
        assert d is not None and ho_room is not None
        d.room_id = ho_room.room_id
        db.commit()
    assert c.post(f"/api/jobs/{job['id']}/retry", json={"which": "failed"}).status_code == 404


def test_control_devices_for_the_picker(admin: TestClient) -> None:
    link_devices(admin, ["BR1-R1-PC01"], offline=set())
    scope = {"all": False, "branch_ids": [branch_id(admin, "BR1")]}
    c = staff_client(admin, "picker", ["devices.view", "scripts.run"], scope)
    assert c.get("/api/control/devices", params={"right": "software.install"}).status_code == 403
    assert c.get("/api/control/devices", params={"right": "power.schedule"}).status_code == 403
    assert c.get("/api/control/devices").status_code == 422
    # The power schedule dialog counts the devices per room with its own right.
    planner = staff_client(admin, "planner", ["devices.view", "power.schedule"], scope)
    planned = planner.get("/api/control/devices", params={"right": "power.schedule"}).json()["items"]
    assert "BR1-R1-PC01" in {d["hostname"] for d in planned}
    items = c.get("/api/control/devices", params={"right": "scripts.run"}).json()["items"]
    names = {d["hostname"] for d in items}
    assert "BR1-R1-PC01" in names and "HO-R1-PC01" not in names
    assert "HO-SR-RDP01" not in names  # seen (serves Branch 1) but not managed
    assert all(d["branch_name"] == "Branch 1" for d in items)
    pc = next(d for d in items if d["hostname"] == "BR1-R1-PC01")
    assert pc["linked"] is True and pc["online"] is True
    # The PC itself by the monitoring, so the picker can tell "remote-control link offline" from "PC offline" (B8).
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.get(Device, pc["id"])
        assert d is not None
        d.last_online_state = "offline"
        db.commit()
    again = c.get("/api/control/devices", params={"right": "scripts.run"}).json()["items"]
    assert next(x for x in again if x["id"] == pc["id"])["pc_online"] is False
    everything = admin.get("/api/control/devices", params={"right": "power.control"}).json()
    types = {d["type"] for d in everything["items"]}
    assert types <= {"pc", "server", "rdp_server", "shared_pc", "rdp_client"} and "switch" not in types
    # Agentless rows (RDP clients seen in sessions, scan finds, manual adds) can never run anything: left out.
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        approved = select(Device.id).where(Device.state == "approved", Device.discovered_by != "agent")
        agentless = set(db.scalars(approved))
    assert agentless, "the demo data has approved agentless devices"
    assert not agentless & {d["id"] for d in everything["items"]}
