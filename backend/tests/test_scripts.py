"""Script library and script runs (app/scripts.py, routers/scripts.py): super-admin-only library with versions and
SHA-256, staff rights, runs through the fake MeshCentral (output and exit codes on the job), the snapshot rule,
guard rails (scope, step-up) and the audit trail."""

from __future__ import annotations

import hashlib
from typing import Any

from conftest import STAFF_PASSWORD, branch_id, staff_client
from control_helpers import audit_rows, dev_id, job_count, link_devices, node_of, run_jobs, step_up
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import scripts as core
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.jobs import JobContext
from app.mesh import CommandResult, FakeMesh
from app.models import ControlJob

BODY = "Get-Service Spooler | Format-Table -AutoSize\n"


def new_script(c: TestClient, **over: Any) -> dict[str, Any]:
    body = {
        "name": "Check the print spooler",
        "description": "Shows the spooler service state",
        "shell": "powershell",
        "body": BODY,
        "run_as": "system",
        "timeout_seconds": 120,
        **over,
    }
    r = c.post("/api/scripts", json=body)
    assert r.status_code == 201, r.text
    return r.json()  # type: ignore[no-any-return]


def br1_staff(c: TestClient, name: str, rights: list[str]) -> TestClient:
    return staff_client(c, name, ["devices.view", *rights], {"all": False, "branch_ids": [branch_id(c, "BR1")]})


def test_library_versions_hash_and_validation(admin: TestClient) -> None:
    s = new_script(admin)
    assert s["version"] == 1 and s["sha256"] == hashlib.sha256(BODY.encode()).hexdigest()
    assert s["created_by"] == "admin" and s["is_active"] is True
    # The seeded demo scripts are in the library too; names are unique, whatever the case.
    names = [x["name"] for x in admin.get("/api/scripts").json()["items"]]
    assert "Check the print spooler" in names and "Show free disk space" in names
    r = admin.post("/api/scripts", json={"name": "check THE print spooler", "body": "dir"})
    assert r.status_code == 409 and r.json()["code"] == "name_exists"

    # Every change to the script bumps the version and recomputes the hash; an unchanged PATCH does nothing.
    r = admin.patch(f"/api/scripts/{s['id']}", json={"body": "Get-Service Spooler\n"})
    assert r.json()["version"] == 2 and r.json()["sha256"] == hashlib.sha256(b"Get-Service Spooler\n").hexdigest()
    assert admin.patch(f"/api/scripts/{s['id']}", json={"body": "Get-Service Spooler\n"}).json()["version"] == 2
    assert admin.patch(f"/api/scripts/{s['id']}", json={"timeout_seconds": 60}).json()["version"] == 3
    # Turning it off is not a change of the script itself.
    off = admin.patch(f"/api/scripts/{s['id']}", json={"is_active": False}).json()
    assert off["version"] == 3 and off["is_active"] is False

    for bad in (
        {"timeout_seconds": 5},
        {"timeout_seconds": 4000},
        {"shell": "zsh"},  # bash is a shell for Linux devices (test_linux_devices.py); others are not
        {"run_as": "admin"},
        {"body": "   "},
        {"name": "two\nlines"},
    ):
        r = admin.post("/api/scripts", json={"name": "Bad one", "body": "dir", **bad})
        assert r.status_code == 422, bad

    creates = audit_rows(admin, "script.create")
    assert creates[-1]["name"] == "Check the print spooler" and creates[-1]["sha256"] == s["sha256"]
    updates = audit_rows(admin, "script.update")
    assert [u["version"] for u in updates] == [2, 3, 3]
    assert updates[0]["changed"] == ["body"] and updates[-1]["is_active"] is False


def test_staff_rights(admin: TestClient) -> None:
    s = new_script(admin)
    off = new_script(admin, name="Old script")
    admin.patch(f"/api/scripts/{off['id']}", json={"is_active": False})

    none = br1_staff(admin, "noscripts", [])
    assert none.get("/api/scripts").status_code == 403
    assert none.post(f"/api/scripts/{s['id']}/run", json={"device_ids": [dev_id(admin, "BR1-R1-PC01")]}).json() == {
        "detail": "Missing permission: scripts.run",
        "code": "forbidden",
    }
    assert audit_rows(admin, "script.run")[-1]["reason"] == "missing_permission:scripts.run"

    runner = br1_staff(admin, "runner", ["scripts.run"])
    items = runner.get("/api/scripts").json()["items"]
    mine = next(x for x in items if x["id"] == s["id"])
    assert mine["body"] == BODY  # they must see what they run
    assert off["id"] not in [x["id"] for x in items]
    assert runner.get(f"/api/scripts/{off['id']}").status_code == 404
    # The library itself is super admin only.
    assert runner.post("/api/scripts", json={"name": "Mine", "body": "dir"}).status_code == 403
    assert runner.patch(f"/api/scripts/{s['id']}", json={"body": "dir"}).status_code == 403
    assert runner.delete(f"/api/scripts/{s['id']}").status_code == 403


def test_run_on_two_pcs_output_and_exit_codes(admin: TestClient) -> None:
    s = new_script(admin, run_as="user", shell="cmd", body="echo hello\n", timeout_seconds=90)
    pcs = ["HO-R1-PC01", "HO-R1-PC02"]
    mesh = link_devices(admin, pcs)
    mesh.outputs[node_of(admin, "HO-R1-PC02")] = CommandResult(ok=True, output="Access is denied.", exit_code=5)
    ids = [dev_id(admin, h) for h in pcs]

    r = admin.post(f"/api/scripts/{s['id']}/run", json={"device_ids": ids})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    assert job_count(admin) == 0
    step_up(admin, DEV_ADMIN_PASSWORD)
    r = admin.post(f"/api/scripts/{s['id']}/run", json={"device_ids": ids})
    assert r.status_code == 201, r.text
    job = r.json()
    assert job["kind"] == "script.run" and job["title"] == "Script: Check the print spooler (v1)"
    assert job["counts"]["queued"] == 2 and job["devices_label"] == "HO-R1-PC01, HO-R1-PC02"
    assert "body" not in job["params"] and job["params"]["sha256"] == s["sha256"]

    assert run_jobs(admin) == 2
    detail = admin.get(f"/api/jobs/{job['id']}").json()
    assert detail["status"] == "done" and detail["counts"]["ok"] == 1 and detail["counts"]["failed"] == 1
    assert detail["params"]["body"] == "echo hello\n"
    by_host = {t["hostname"]: t for t in detail["targets"]}
    assert by_host["HO-R1-PC01"]["status"] == "ok" and by_host["HO-R1-PC01"]["output"] == "(demo) ran: echo hello"
    assert by_host["HO-R1-PC01"]["exit_code"] == 0 and by_host["HO-R1-PC01"]["attempts"] == 1
    failed = by_host["HO-R1-PC02"]
    assert failed["status"] == "failed" and failed["reason"] == "Exit code 5" and failed["exit_code"] == 5
    assert failed["output"] == "Access is denied."
    calls = mesh.calls_of("run_command")
    assert {c.args["shell"] for c in calls} == {"cmd"} and {c.args["as_user"] for c in calls} == {True}
    assert {c.args["timeout"] for c in calls} == {90} and {c.args["script"] for c in calls} == {"echo hello\n"}

    runs = audit_rows(admin, "script.run")
    assert [r["target"]["name"] for r in runs] == pcs and {r["result"] for r in runs} == {"ok"}
    assert runs[0]["script"] == {"id": s["id"], "name": s["name"], "version": 1, "sha256": s["sha256"]}
    assert runs[0]["job_id"] == job["id"] and runs[0]["run_as"] == "user"


def test_meshcentral_error_fails_with_its_message() -> None:
    assert core.outcome_of(CommandResult(ok=False, error="The PC went offline", exit_code=None)).reason == (
        "The PC went offline"
    )
    ok = core.outcome_of(CommandResult(ok=True, output="done", exit_code=None))
    assert ok.status == "ok" and ok.output == "done"
    assert core.outcome_of(CommandResult(ok=False)).reason == "The script failed"


def test_a_queued_job_keeps_its_snapshot(admin: TestClient) -> None:
    s = new_script(admin)
    mesh = link_devices(admin, ["HO-R1-PC01"], offline={"HO-R1-PC01"})
    node = node_of(admin, "HO-R1-PC01")
    mesh.outputs[node] = CommandResult(ok=True, output="Cannot find the service", exit_code=1)
    step_up(admin, DEV_ADMIN_PASSWORD)
    job = admin.post(f"/api/scripts/{s['id']}/run", json={"device_ids": [dev_id(admin, "HO-R1-PC01")]}).json()
    run_jobs(admin)  # the PC is off: waiting
    assert admin.get(f"/api/jobs/{job['id']}").json()["targets"][0]["status"] == "waiting"
    # A super admin edits the script while the job waits.
    assert admin.patch(f"/api/scripts/{s['id']}", json={"body": "Remove-Item C:\\temp -Recurse\n"}).status_code == 200
    mesh.nodes[node].online = True
    link_devices(admin, [], mesh=mesh)  # sync the online state
    run_jobs(admin)
    assert [c.args["script"] for c in mesh.calls_of("run_command")] == [BODY]  # the queued version ran
    detail = admin.get(f"/api/jobs/{job['id']}").json()
    assert detail["params"]["version"] == 1 and detail["targets"][0]["status"] == "failed"
    # Retrying it would run the old code again: refused, with where to go instead.
    r = admin.post(f"/api/jobs/{job['id']}/retry", json={"which": "failed"})
    assert r.status_code == 409 and r.json()["code"] == "script_changed"
    assert "version 1, now 2" in r.json()["detail"]
    r = admin.post(f"/api/jobs/{job['id']}/retry", json={"which": "expired"})
    assert r.status_code == 409 and r.json()["code"] == "nothing_to_retry"


def test_handler_refuses_a_body_that_does_not_match_its_hash() -> None:
    mesh = FakeMesh()
    ctx = JobContext(
        job_id=1,
        target_id=1,
        kind=core.KIND,
        title="x",
        params={"body": "evil", "sha256": hashlib.sha256(b"good").hexdigest(), "shell": "powershell"},
        forced=False,
        device_id=1,
        hostname="PC",
        device_type="pc",
        node_id="node//x",
        mesh=mesh,
        settings=None,  # type: ignore[arg-type]
    )
    out = core._run(ctx)
    assert out.status == "failed" and "checksum" in (out.reason or "")
    assert mesh.calls_of("run_command") == []


def test_scope_and_approval_guard_rails(admin: TestClient) -> None:
    s = new_script(admin)
    c = br1_staff(admin, "br1runner", ["scripts.run"])
    step_up(c, STAFF_PASSWORD)
    pc = dev_id(admin, "BR1-R1-PC01")
    ho_pc, rdp01 = dev_id(admin, "HO-R1-PC01"), dev_id(admin, "HO-SR-RDP01")  # RDP01 serves Branch 1
    r = c.post(f"/api/scripts/{s['id']}/run", json={"device_ids": [pc, ho_pc]})
    assert r.status_code == 404 and r.json()["detail"] == f"Devices not found: {ho_pc}"
    r = c.post(f"/api/scripts/{s['id']}/run", json={"device_ids": [pc, rdp01]})
    assert r.status_code == 403 and "HO-SR-RDP01" in r.json()["detail"]
    assert job_count(admin) == 0
    refused = [e for e in audit_rows(admin, "script.run") if e["result"] == "refused"]
    assert {e["reason"] for e in refused} == {"not_found", "view_only"}
    r = c.post(f"/api/scripts/{s['id']}/run", json={"device_ids": [pc]})
    assert r.status_code == 201 and r.json()["created_by"] == "br1runner"
    assert admin.post(f"/api/scripts/{s['id'] + 999}/run", json={"device_ids": [pc]}).status_code == 404


def test_delete_turns_off_a_used_script(admin: TestClient) -> None:
    used = new_script(admin)
    unused = new_script(admin, name="Never ran")
    link_devices(admin, ["HO-R1-PC01"])
    step_up(admin, DEV_ADMIN_PASSWORD)
    admin.post(f"/api/scripts/{used['id']}/run", json={"device_ids": [dev_id(admin, "HO-R1-PC01")]})

    r = admin.delete(f"/api/scripts/{used['id']}")
    assert r.status_code == 200 and r.json() == {"deleted": False}
    assert admin.get(f"/api/scripts/{used['id']}").json()["is_active"] is False
    r = admin.post(f"/api/scripts/{used['id']}/run", json={"device_ids": [dev_id(admin, "HO-R1-PC01")]})
    assert r.status_code == 409 and r.json()["code"] == "script_inactive"
    assert admin.delete(f"/api/scripts/{unused['id']}").json() == {"deleted": True}
    assert admin.get(f"/api/scripts/{unused['id']}").status_code == 404
    assert [e["name"] for e in audit_rows(admin, "script.deactivate")] == [used["name"]]
    assert [e["name"] for e in audit_rows(admin, "script.delete")] == [unused["name"]]
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert len(db.scalars(select(ControlJob)).all()) == 1
