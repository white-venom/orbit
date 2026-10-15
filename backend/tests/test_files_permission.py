"""File access with permission (request 99): Settings -> Remote "File access" (who must ask: nobody / staff / everyone;
Allow / Deny or only a notice; a notice when IT copies a file off the PC), how it raises the consent of Orbit's file
explorer and of MeshCentral links with Files, servers getting only the notice, and the audit of every step."""

from __future__ import annotations

from typing import Any

from conftest import STAFF_PASSWORD, staff_client
from control_helpers import audit_rows, dev_id, link_devices, step_up
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_files_api import base, first_home, open_session

from app.bootstrap import DEV_ADMIN_PASSWORD
from app.models import ControlJob, Device
from app.timeutil import utcnow

PC = "HO-R1-PC01"


def _files(c: TestClient, **files: Any) -> dict[str, Any]:
    step_up(c, DEV_ADMIN_PASSWORD)
    r = c.patch("/api/remote/settings", json={"files": files})
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


def _set_device(c: TestClient, device: int, **fields: Any) -> None:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.get(Device, device)
        for k, v in fields.items():
            setattr(d, k, v)
        db.commit()


def _message_jobs(c: TestClient) -> list[ControlJob]:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        return list(db.scalars(select(ControlJob).where(ControlJob.kind == "message").order_by(ControlJob.id)))


def test_settings_defaults_change_and_audit(admin: TestClient) -> None:
    got = admin.get("/api/remote/settings").json()
    # Off by default: nothing changes until a super admin switches it on.
    assert got["files"] == {"ask": "nobody", "mode": "prompt", "copy_notice": False}
    assert got["consent_timeout_seconds"] == 60
    staff = staff_client(admin, "perm.staff", ["devices.view", "remote.control"], {"all": True})
    assert staff.patch("/api/remote/settings", json={"files": {"ask": "nobody"}}).status_code == 403
    r = admin.patch("/api/remote/settings", json={"files": {"ask": "staff"}})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    out = _files(admin, ask="staff", copy_notice=True)
    assert out["files"] == {"ask": "staff", "mode": "prompt", "copy_notice": True}
    entry = audit_rows(admin, "remote.settings")[-1]
    assert entry["files"] == {"ask": {"from": "nobody", "to": "staff"}, "copy_notice": {"from": False, "to": True}}
    for bad in ({"ask": "admins"}, {"mode": "none"}, {"copy_notice": "maybe"}):
        assert admin.patch("/api/remote/settings", json={"files": bad}).status_code == 422
    n = len(audit_rows(admin, "remote.settings"))
    _files(admin, ask="staff")  # no change: no audit entry
    assert len(audit_rows(admin, "remote.settings")) == n


def test_only_staff_must_ask(admin: TestClient) -> None:
    mesh = link_devices(admin, [PC])
    device = dev_id(admin, PC)
    _files(admin, ask="staff", mode="prompt")
    staff = staff_client(admin, "perm.helper", ["devices.view", "remote.control"], {"all": True})
    s = open_session(staff, device, STAFF_PASSWORD)
    assert s["consent"] == "prompt"
    call = mesh.calls_of("open_files")[-1]
    assert call.args["consent"] == "prompt" and call.args["guest_name"].startswith("Orbit: ")
    row = audit_rows(admin, "files.open")[-1]
    assert row["username"] == "perm.helper" and row["result"] == "ok" and row["answer"] == "allowed"
    assert row["files_rule"] == {"ask": "staff", "mode": "prompt", "applies": True}
    assert row["consent_raised_from"] == "notify"
    # A super admin doesn't have to ask: the device type's normal notice.
    s = open_session(admin, device)
    assert s["consent"] == "notify"
    assert audit_rows(admin, "files.open")[-1]["files_rule"]["applies"] is False


def test_everyone_asks_even_where_the_user_agreed_at_install(admin: TestClient) -> None:
    link_devices(admin, [PC])
    device = dev_id(admin, PC)
    _set_device(admin, device, consent_at=utcnow())  # the PC's user agreed to remote help at install
    _files(admin, ask="everyone", mode="prompt")
    assert open_session(admin, device)["consent"] == "prompt"
    # "Only a notice": at least the notice, never less than the device type's mode.
    _files(admin, mode="notify")
    assert open_session(admin, device)["consent"] == "notify"


def test_servers_get_only_the_notice(admin: TestClient) -> None:
    link_devices(admin, [PC])
    device = dev_id(admin, PC)
    _set_device(admin, device, type="rdp_server")
    _files(admin, ask="everyone", mode="prompt")
    s = open_session(admin, device)
    assert s["consent"] == "notify"  # the server's own mode is "none": raised to the notice, never a prompt
    rule = audit_rows(admin, "files.open")[-1]["files_rule"]
    assert rule["server_notice_only"] is True and rule["applies"] is True


def test_meshcentral_link_with_files_follows_the_rule(admin: TestClient) -> None:
    link_devices(admin, [PC])
    device = dev_id(admin, PC)
    _files(admin, ask="everyone", mode="prompt")
    step_up(admin, DEV_ADMIN_PASSWORD)
    desk = admin.post(f"/api/devices/{device}/remote", json={"kinds": ["desktop"]}).json()
    assert desk["consent"] == "notify"  # no Files: the rule doesn't apply
    both = admin.post(f"/api/devices/{device}/remote", json={"kinds": ["desktop", "files"]}).json()
    assert both["consent"] == "prompt"
    row = audit_rows(admin, "remote.session")[-1]
    assert row["files_rule"]["applies"] is True and row["consent"] == "prompt"


def test_denied_or_no_answer_is_audited(admin: TestClient) -> None:
    link_devices(admin, [PC])
    device = dev_id(admin, PC)
    mesh = admin.app.state.mesh  # type: ignore[attr-defined]
    _files(admin, ask="everyone", mode="prompt")
    mesh.files_denied.add(next(iter(mesh.nodes)))
    step_up(admin, DEV_ADMIN_PASSWORD)
    r = admin.post(f"/api/devices/{device}/files/sessions")
    assert r.status_code == 409 and r.json()["code"] == "consent_denied"
    row = audit_rows(admin, "files.open")[-1]
    assert row["result"] == "refused" and row["reason"] == "consent_denied" and row["consent"] == "prompt"
    assert row["answer"] == "denied or no answer"


def test_copy_notice_on_download(admin: TestClient) -> None:
    link_devices(admin, [PC])
    device = dev_id(admin, PC)
    s = open_session(admin, device)
    b = base(device, s["session_id"])
    pdf = first_home(s) + "\\Downloads\\statement.pdf"
    before = len(_message_jobs(admin))
    assert admin.get(f"{b}/download", params={"path": pdf}).status_code == 200
    assert len(_message_jobs(admin)) == before  # off by default
    _files(admin, copy_notice=True)
    assert admin.get(f"{b}/download", params={"path": pdf}).status_code == 200
    jobs = _message_jobs(admin)
    assert len(jobs) == before + 1
    job = jobs[-1]
    assert (
        job.params["text"].startswith("Orbit message from ")
        and "copied statement.pdf from this PC" in job.params["text"]
    )
    assert job.params["minutes"] == 1
    (notice,) = audit_rows(admin, "files.copy_notice")
    assert notice["result"] == "ok" and notice["what"] == "statement.pdf" and notice["job_id"] == job.id
    # A second copy right after: no second message box (at most one every 2 minutes per file session).
    assert admin.get(f"{b}/download", params={"path": pdf}).status_code == 200
    assert len(_message_jobs(admin)) == before + 1


def test_no_copy_notice_on_servers(admin: TestClient) -> None:
    link_devices(admin, [PC])
    device = dev_id(admin, PC)
    _set_device(admin, device, type="shared_pc")  # several people work on it: msg.exe would reach them all
    _files(admin, copy_notice=True)
    s = open_session(admin, device)
    before = len(_message_jobs(admin))
    pdf = first_home(s) + "\\Downloads\\statement.pdf"
    assert admin.get(f"{base(device, s['session_id'])}/download", params={"path": pdf}).status_code == 200
    assert len(_message_jobs(admin)) == before and audit_rows(admin, "files.copy_notice") == []
