"""Screenshots (req 17): the control-job handler with the fake MeshCentral, the token upload (once, only for its
job, size and type limits), viewing rights and scope, prune, and the demo placeholder flow."""

from __future__ import annotations

import re
from datetime import timedelta

from conftest import staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import screenshots as shots
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.jobs import create_job
from app.mesh import FakeMesh, MeshNodeInfo
from app.mesh.sync import sync_nodes
from app.models import ControlJob, Device, Screenshot
from app.timeutil import utcnow

PNG = shots.make_placeholder_png(8, 8, 0)
_PC = select(Device).where(Device.state == "approved", Device.type == "pc").order_by(Device.id)


def _online_pc(client: TestClient) -> tuple[FakeMesh, Device]:
    app = client.app
    mesh = FakeMesh()
    app.state.mesh = mesh  # type: ignore[attr-defined]
    app.state.jobs.mesh = mesh  # type: ignore[attr-defined]
    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.scalars(_PC).first()
        assert d is not None
        d.mesh_node_id = "node//shot0"
        mesh.nodes[d.mesh_node_id] = MeshNodeInfo(node_id=d.mesh_node_id, name=d.hostname, online=True)
        db.commit()
        sync_nodes(db, mesh)
        db.refresh(d)
        db.expunge(d)
    return mesh, d


def _token_from(mesh: FakeMesh) -> str:
    script = mesh.calls_of("run_command")[0].args["script"]
    m = re.search(r"\$Token = '([^']+)'", script)
    assert m, "the capture script must carry the one-time token"
    return m.group(1)


def _upload(client: TestClient, token: str, **q: object) -> object:
    body = q.pop("body", PNG)
    ctype = q.pop("ctype", "image/png")
    headers = {"Content-Type": ctype} if body is not None else {}
    return client.post("/api/agent/screenshots", params={"token": token, **q}, content=body, headers=headers)


def test_handler_captures_and_the_pc_uploads_once(admin: TestClient) -> None:
    mesh, d = _online_pc(admin)
    app = admin.app
    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        job = create_job(db, kind=shots.KIND, title="Shot", devices=[db.get(Device, d.id)], user=None)
        job_id = job.id
    # The runner sends the capture script and leaves the target running (the PC uploads later).
    assert app.state.jobs.run_due(wait_for_results=True) == 1  # type: ignore[attr-defined]
    call = mesh.calls_of("run_command")[0]
    assert "/api/agent/screenshots" in call.args["script"] and call.args["as_user"] is False
    token = _token_from(mesh)

    # One picture per session.
    assert _upload(admin, token, session=1, user="alice", w=800, h=600).status_code == 204
    assert _upload(admin, token, session=2, user="bob").status_code == 204
    # A second picture for a session already uploaded is ignored, not an error.
    assert _upload(admin, token, session=1, user="alice").status_code == 204

    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        rows = db.scalars(select(Screenshot).where(Screenshot.device_id == d.id)).all()
        assert {r.session_id for r in rows} == {1, 2}
        alice = next(r for r in rows if r.session_id == 1)
        assert alice.width == 800 and alice.height == 600 and alice.size_bytes == len(PNG) and alice.mime == "image/png"

    # The list shows the pictures and the job is still running until the PC says done.
    lst = admin.get(f"/api/devices/{d.id}/screenshots", params={"job_id": job_id}).json()
    assert len(lst["items"]) == 2 and lst["job"]["target_status"] == "running" and lst["job"]["taken"] == 2

    # The image endpoint returns the bytes and is never cached.
    shot_id = lst["items"][0]["id"]
    img = admin.get(f"/api/screenshots/{shot_id}/image")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    assert img.headers["cache-control"] == "no-store" and img.content == PNG

    # Done finishes the job; the summary keeps the skipped-session note.
    assert _upload(admin, token, body=None, done=1, skip="session 3: disconnected, no picture").status_code == 204
    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        job = db.get(ControlJob, job_id)
        assert job is not None and job.status == "done"
        assert "disconnected" in (job.targets[0].output or "")
    # The token works only once: after done it is gone.
    assert _upload(admin, token, session=9, user="late").status_code == 403


def test_upload_rejects_bad_token_type_and_size(admin: TestClient) -> None:
    mesh, d = _online_pc(admin)
    app = admin.app
    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        create_job(db, kind=shots.KIND, title="Shot", devices=[db.get(Device, d.id)], user=None)
    app.state.jobs.run_due(wait_for_results=True)  # type: ignore[attr-defined]
    token = _token_from(mesh)

    assert _upload(admin, "deadbeefdeadbeef", session=1).status_code == 403  # wrong token
    assert _upload(admin, token, session=1, ctype="application/octet-stream").status_code == 415  # not an image
    too_big = b"\x00" * (shots.MAX_IMAGE_BYTES + 1)
    assert _upload(admin, token, session=1, body=too_big).status_code == 413


def test_a_token_cannot_be_used_for_another_job(admin: TestClient) -> None:
    mesh, d = _online_pc(admin)
    app = admin.app
    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        create_job(db, kind=shots.KIND, title="Shot", devices=[db.get(Device, d.id)], user=None)
    app.state.jobs.run_due(wait_for_results=True)  # type: ignore[attr-defined]
    token = _token_from(mesh)
    # target_by_token only accepts the "screenshot" kind, so this token is useless for anything else.
    from app.jobs import target_by_token

    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert target_by_token(db, token, ["software.install"]) is None
        assert target_by_token(db, token, [shots.KIND]) is not None


def test_prune_drops_old_screenshots(admin: TestClient) -> None:
    mesh, d = _online_pc(admin)
    app = admin.app
    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        create_job(db, kind=shots.KIND, title="Shot", devices=[db.get(Device, d.id)], user=None)
    app.state.jobs.run_due(wait_for_results=True)  # type: ignore[attr-defined]
    token = _token_from(mesh)
    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        db.add(
            Screenshot(
                device_id=d.id,
                job_id=None,
                session_id=1,
                taken_at=utcnow() - timedelta(days=30),
                width=1,
                height=1,
                size_bytes=1,
                mime="image/png",
                data=b"x",
            )
        )
        db.commit()
    # A new upload prunes the 30-day-old one (keep_days default 7).
    assert _upload(admin, token, session=1, user="a").status_code == 204
    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        rows = db.scalars(select(Screenshot).where(Screenshot.device_id == d.id)).all()
        assert len(rows) == 1 and rows[0].session_id == 1


def test_demo_take_makes_placeholder_pictures(admin: TestClient) -> None:
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.scalars(_PC).first()
        assert d is not None
        dev_id = d.id
    # Step-up first (a screenshot is a control action).
    assert admin.post("/api/auth/step-up", json={"password": DEV_ADMIN_PASSWORD}).status_code == 200
    r = admin.post(f"/api/devices/{dev_id}/screenshot")
    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]
    lst = admin.get(f"/api/devices/{dev_id}/screenshots", params={"job_id": job_id}).json()
    assert lst["job"]["status"] == "done" and len(lst["items"]) >= 1
    img = admin.get(f"/api/screenshots/{lst['items'][0]['id']}/image")
    assert img.status_code == 200 and img.content.startswith(b"\x89PNG")


def test_viewing_needs_the_right_and_scope(admin: TestClient) -> None:
    # A picture on an HO device is invisible to a BR1-only staff member even with remote.screenshot.
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        ho = db.scalars(
            select(Device).where(Device.state == "approved", Device.hostname.like("HO-%"), Device.type == "pc")
        ).first()
        assert ho is not None
        ho_id = ho.id
        db.add(
            Screenshot(
                device_id=ho_id,
                job_id=None,
                session_id=1,
                taken_at=utcnow(),
                width=1,
                height=1,
                size_bytes=1,
                mime="image/png",
                data=b"x",
            )
        )
        db.commit()
        shot_id = db.scalar(select(Screenshot.id).where(Screenshot.device_id == ho_id))

    from conftest import branch_id

    br1 = branch_id(admin, "BR1")
    staff = staff_client(admin, "shotstaff", ["devices.view", "remote.screenshot"], {"all": False, "branch_ids": [br1]})
    assert staff.get(f"/api/devices/{ho_id}/screenshots").status_code == 404
    assert staff.get(f"/api/screenshots/{shot_id}/image").status_code == 404

    # A staff member without remote.screenshot is refused outright.
    plain = staff_client(admin, "noshot", ["devices.view"], {"all": True})
    assert plain.get(f"/api/devices/{ho_id}/screenshots").status_code == 403


def test_the_capture_waits_on_the_process_handle() -> None:
    """Lab bug L5: a Process object from GetProcessById can't read the exit code of a process it didn't start, so
    every picture was reported as "could not capture the screen". The script waits on the handle it got instead."""
    script = shots.build_capture_script("https://orbit:8443", "t" * 40)
    assert "Process.GetProcessById(" not in script and "p.ExitCode" not in script
    for call in ("WaitForSingleObject(pi.hProcess", "GetExitCodeProcess(pi.hProcess", "TerminateProcess(pi.hProcess"):
        assert call in script
