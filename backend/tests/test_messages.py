"""Message to PCs (app/messages.py, routers/messages.py): the text rules and the script (nothing in the text is run),
the result per PC (shown, no msg.exe, nobody signed in), targets by device / branch / room with the scope rules,
rights, step-up, the audit trail per PC, the Jobs page and retry."""

from __future__ import annotations

from datetime import timedelta

from conftest import STAFF_PASSWORD, branch_id, room_id, staff_client
from control_helpers import audit_rows, dev_id, job_count, link_devices, node_of, run_jobs, step_up
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import messages as core
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.mesh import CommandResult
from app.models import ControlJob, Device
from app.timeutil import as_utc


def test_normalize_text() -> None:
    assert core.normalize_text('Lunch at 1 pm.\r\nSay "hi"\tto IT') == "Lunch at 1 pm. Say 'hi' to IT"
    assert core.normalize_text("  a \x07 b  ") == "a b"
    assert core.normalize_text("/TIME:1 hello") == " /TIME:1 hello"  # never read as a msg.exe option
    assert core.normalize_text("Save to D:\\") == "Save to D:"  # a trailing backslash would eat the closing quote
    assert core.normalize_text("line one\u2028line two") == "line one line two"


def test_script_quotes_the_text_as_a_literal() -> None:
    text = 'It\'s $(Remove-Item C:\\) `whoami` \u2018smart\u2019 "quoted"\nnext'
    script = core.message_script(text, 5)
    line = next(ln for ln in script.splitlines() if ln.startswith("$Text = "))
    # Single quotes (also the curly ones PowerShell treats as quotes) are doubled; double quotes became single ones.
    assert line == "$Text = 'It''s $(Remove-Item C:\\) `whoami` \u2018\u2018smart\u2019\u2019 ''quoted'' next'"
    assert "$Seconds = 300" in script
    assert "& $msg '*' \"/TIME:$Seconds\" $Text" in script
    assert core.message_script("x", 999).count("$Seconds = 3600") == 1  # clamped to 60 minutes


def outcome(output: str, ok: bool = True) -> tuple[str, str | None, str | None]:
    o = core.outcome_of(CommandResult(ok=ok, output=output, exit_code=0 if ok else 1))
    return o.status, o.reason, o.output


def test_outcomes() -> None:
    assert outcome("Shown to ramesh, neha\nORBIT-MESSAGE|ok|0|Shown to ramesh, neha\n") == (
        "ok",
        None,
        "Shown to ramesh, neha",
    )
    assert outcome("x\nORBIT-MESSAGE|nomsg|-|This Windows edition has no msg.exe")[:2] == ("failed", core.NO_MSG)
    assert outcome("ORBIT-MESSAGE|nobody|-|Nobody is signed in")[:2] == ("skipped", "Nobody is signed in")
    assert outcome("ORBIT-MESSAGE|failed|1|msg.exe ended with exit code 1: Error 5")[:2] == (
        "failed",
        "msg.exe ended with exit code 1: Error 5",
    )
    assert outcome("garbage", ok=False)[0] == "failed"
    assert outcome("(demo) ran: # Orbit")[:2] == ("ok", None)


def test_send_to_pcs_runs_msg_exe_and_audits_each_pc(admin: TestClient) -> None:
    pcs = ["HO-R1-PC01", "HO-R1-PC02", "HO-R1-PC03"]
    mesh = link_devices(admin, pcs)
    ids = [dev_id(admin, h) for h in pcs]
    mesh.outputs[node_of(admin, "HO-R1-PC01")] = CommandResult(ok=True, output="ORBIT-MESSAGE|ok|0|Shown to ramesh\n")
    mesh.outputs[node_of(admin, "HO-R1-PC02")] = CommandResult(
        ok=True, output="ORBIT-MESSAGE|nobody|-|Nobody is signed in"
    )
    mesh.outputs[node_of(admin, "HO-R1-PC03")] = CommandResult(
        ok=True, output="ORBIT-MESSAGE|nomsg|-|This Windows edition has no msg.exe"
    )
    body = {"device_ids": ids, "text": 'Server restart at 7 pm. Save your "work".', "minutes": 10}
    r = admin.post("/api/messages", json=body)
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    assert job_count(admin) == 0
    step_up(admin, DEV_ADMIN_PASSWORD)
    r = admin.post("/api/messages", json=body)
    assert r.status_code == 201, r.text
    job = r.json()
    assert (
        job["kind"] == "message"
        and job["title"] == "Message to 3 devices: \"Server restart at 7 pm. Save your 'work'.\""
    )
    # The PC shows who sent it first (security review B13); the job title keeps the message itself.
    shown = "Orbit message from Super Admin: Server restart at 7 pm. Save your 'work'."
    assert job["params"]["text"] == shown and job["params"]["minutes"] == 10
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        j = db.get(ControlJob, job["id"])
        assert j is not None and j.expires_at is not None
        assert timedelta(minutes=29) < as_utc(j.expires_at) - as_utc(j.created_at) <= timedelta(minutes=30)

    run_jobs(admin)
    detail = admin.get(f"/api/jobs/{job['id']}").json()
    by_host = {t["hostname"]: (t["status"], t["reason"]) for t in detail["targets"]}
    assert by_host == {
        "HO-R1-PC01": ("ok", None),
        "HO-R1-PC02": ("skipped", "Nobody is signed in"),
        "HO-R1-PC03": ("failed", "This Windows edition has no msg.exe"),
    }
    call = mesh.calls_of("run_command")[0]
    assert call.args["as_user"] is False and "$Seconds = 600" in call.args["script"]
    assert (
        "$Text = 'Orbit message from Super Admin: Server restart at 7 pm. Save your ''work''.'" in call.args["script"]
    )

    entries = [e for e in audit_rows(admin, "message") if e.get("job_id") == job["id"]]
    assert len(entries) == 3 and {e["target"]["name"] for e in entries} == set(pcs)
    assert all(e["text"] == shown and e["minutes"] == 10 for e in entries)


def test_branch_and_room_targets_and_scope(admin: TestClient) -> None:
    link_devices(admin, ["BR1-R1-PC01", "BR1-R2-PC01"])
    step_up(admin, DEV_ADMIN_PASSWORD)
    br1 = branch_id(admin, "BR1")
    r = admin.post("/api/messages", json={"branch_ids": [br1], "text": "Hello Branch 1"})
    assert r.status_code == 201, r.text
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        expected = db.scalars(
            select(Device.hostname).where(
                Device.state == "approved",
                Device.discovered_by == "agent",
                Device.type.in_(core.TARGET_TYPES),
                Device.room.has(branch_id=br1),
            )
        ).all()
    detail = admin.get(f"/api/jobs/{r.json()['id']}").json()
    assert {t["hostname"] for t in detail["targets"]} == set(expected) and expected
    assert r.json()["params"]["branch_ids"] == [br1]

    room = room_id(admin, "BR1", "R2")
    r = admin.post("/api/messages", json={"room_ids": [room], "text": "Stores only"})
    assert r.status_code == 201
    assert all(t["room_name"] == "Stores" for t in admin.get(f"/api/jobs/{r.json()['id']}").json()["targets"])

    assert admin.post("/api/messages", json={"branch_ids": [99999], "text": "x"}).status_code == 404
    assert admin.post("/api/messages", json={"text": "x"}).status_code == 422  # no target

    # Staff with one room of Branch 1: the whole branch is refused (pick the room), the room works.
    staff = staff_client(admin, "roomsender", ["devices.view", "messages.send"], {"all": False, "room_ids": [room]})
    step_up(staff, STAFF_PASSWORD)
    r = staff.post("/api/messages", json={"branch_ids": [br1], "text": "x"})
    assert r.status_code == 403 and "pick those rooms" in r.json()["detail"]
    assert staff.post("/api/messages", json={"room_ids": [room], "text": "x"}).status_code == 201
    other = room_id(admin, "BR1", "R1")
    assert staff.post("/api/messages", json={"room_ids": [other], "text": "x"}).status_code == 404
    # Devices outside the manage scope are refused by the guard rails.
    r = staff.post("/api/messages", json={"device_ids": [dev_id(admin, "BR1-R1-PC01")], "text": "x"})
    assert r.status_code == 404


def test_validation_and_rights(admin: TestClient) -> None:
    link_devices(admin, ["HO-R1-PC01"])
    step_up(admin, DEV_ADMIN_PASSWORD)
    pc = dev_id(admin, "HO-R1-PC01")
    for bad in ({"text": "   \n "}, {"text": "x" * 501}, {"text": "x", "minutes": 0}, {"text": "x", "minutes": 61}):
        r = admin.post("/api/messages", json={"device_ids": [pc], **bad})
        assert r.status_code == 422, bad
    assert admin.post("/api/messages", json={"device_ids": [pc], "text": "x" * 500}).status_code == 201

    staff = staff_client(admin, "nomessages", ["devices.view"], {"all": True})
    r = staff.post("/api/messages", json={"device_ids": [pc], "text": "x"})
    assert r.status_code == 403 and r.json()["detail"] == "Missing permission: messages.send"
    assert audit_rows(admin, "message")[-1]["reason"] == "missing_permission:messages.send"
    assert staff.get("/api/jobs", params={"kind": "message"}).status_code == 403


def test_jobs_page_and_retry(admin: TestClient) -> None:
    mesh = link_devices(admin, ["HO-R1-PC01", "HO-R1-PC02"])
    mesh.fail_nodes.add(node_of(admin, "HO-R1-PC02"))
    step_up(admin, DEV_ADMIN_PASSWORD)
    ids = [dev_id(admin, "HO-R1-PC01"), dev_id(admin, "HO-R1-PC02")]
    job = admin.post("/api/messages", json={"device_ids": ids, "text": "Hello"}).json()
    run_jobs(admin)
    detail = admin.get(f"/api/jobs/{job['id']}").json()
    assert detail["can_retry"] is True
    assert {t["hostname"]: t["status"] for t in detail["targets"]} == {"HO-R1-PC01": "ok", "HO-R1-PC02": "failed"}

    staff = staff_client(admin, "sender", ["devices.view", "messages.send"], {"all": True})
    listed = staff.get("/api/jobs", params={"kind": "message"}).json()["items"]
    assert [j["id"] for j in listed] == [job["id"]] and listed[0]["params"][
        "text"
    ] == "Orbit message from Super Admin: Hello"
    assert staff.get("/api/control/devices", params={"right": "messages.send"}).status_code == 200

    mesh.fail_nodes.clear()
    r = admin.post(f"/api/jobs/{job['id']}/retry", json={"which": "failed"})
    assert r.status_code == 201, r.text
    retry = r.json()
    assert retry["kind"] == "message" and retry["params"]["retry_of"] == job["id"] and retry["counts"]["total"] == 1
    run_jobs(admin)
    assert admin.get(f"/api/jobs/{retry['id']}").json()["targets"][0]["status"] == "ok"
    entry = audit_rows(admin, "message")[-1]
    assert entry["retry_of"] == job["id"] and entry["text"] == "Orbit message from Super Admin: Hello"


def test_the_pop_up_names_the_sender_first() -> None:
    """Windows titles every msg.exe box "Message from SYSTEM": the text itself says who in IT sent it (B13)."""
    from app.models import User

    odd = User(username="ravi", full_name='Ravi "R"\nVerma')
    assert core.shown_text("Hi", odd) == "Orbit message from Ravi 'R' Verma: Hi"
    assert core.shown_text("Hi", User(username="neha", full_name="")) == "Orbit message from neha: Hi"
