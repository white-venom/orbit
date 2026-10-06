"""Screenshots (req 17): the control-job handler with the fake MeshCentral, the token upload (once, only for its
job, size and type limits), viewing rights and scope, prune, and the demo placeholder flow."""

from __future__ import annotations

import base64
import os
import re
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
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
# A real 37 x 23 JPEG from the encoder the PCs use (System.Drawing, quality 10): JFIF APP0, two DQT, SOF0, DHT, SOS.
JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAFk9Q05DOFlOSE5kXllphd6QhXp6hf/CzaHe////////////////////////////////"
    "////////////////////2wBDAV5kZIV1hf+QkP//////////////////////////////////////////////////////////////"
    "////////////wAARCAAXACUDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUF"
    "BAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVW"
    "V1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi"
    "4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAEC"
    "AxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVm"
    "Z2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq"
    "8vP09fb3+Pn6/9oADAMBAAIRAxEAPwAAzS7D7UJ1p2R6iplKSegRSa1G7D7U2pMj1FMPU04Sb3CSS2EooorQgKKKKACiiigAoooo"
    "A//Z"
)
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
        # The size comes from the picture itself (8 x 8), not from the w / h the PC sent.
        assert alice.width == 8 and alice.height == 8 and alice.size_bytes == len(PNG) and alice.mime == "image/png"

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
    # The dialog gets the PC's notes, so it can say why a session has no picture.
    lst = admin.get(f"/api/devices/{d.id}/screenshots", params={"job_id": job_id}).json()
    assert lst["job"]["skipped"] == ["session 3: disconnected, no picture"]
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


def test_a_jpeg_upload_stores_its_real_size(admin: TestClient) -> None:
    """Lab bug L8: the capture script sends no w / h, so every picture was stored (and shown) as 0 x 0."""
    mesh, d = _online_pc(admin)
    app = admin.app
    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        create_job(db, kind=shots.KIND, title="Shot", devices=[db.get(Device, d.id)], user=None)
    app.state.jobs.run_due(wait_for_results=True)  # type: ignore[attr-defined]
    token = _token_from(mesh)
    assert _upload(admin, token, session=1, user="alice", body=JPEG, ctype="image/jpeg").status_code == 204
    # Bytes that are no picture at all: the size the PC sent, else 0 x 0.
    assert _upload(admin, token, session=2, user="bob", body=b"not a picture", ctype="image/jpeg").status_code == 204
    assert _upload(admin, token, session=3, body=b"junk", ctype="image/jpeg", w=1280, h=720).status_code == 204
    items = {i["session_id"]: i for i in admin.get(f"/api/devices/{d.id}/screenshots").json()["items"]}
    assert (items[1]["width"], items[1]["height"]) == (37, 23)
    assert (items[2]["width"], items[2]["height"]) == (0, 0)
    assert (items[3]["width"], items[3]["height"]) == (1280, 720)


def test_picture_size_reads_the_frame_header() -> None:
    assert shots.picture_size(JPEG) == (37, 23)
    assert shots.picture_size(PNG) == (8, 8)
    # Progressive JPEG (SOF2) and fill bytes before a marker.
    sof0 = JPEG.index(b"\xff\xc0")
    assert shots.picture_size(JPEG[:sof0] + b"\xff\xc2" + JPEG[sof0 + 2 :]) == (37, 23)
    assert shots.picture_size(JPEG[:sof0] + b"\xff\xff" + JPEG[sof0:]) == (37, 23)
    # Cut before the frame header, no frame header before the scan, broken, empty: unknown.
    assert shots.picture_size(JPEG[: sof0 + 5]) == (0, 0)
    assert shots.picture_size(b"\xff\xd8\xff\xda\x00\x08" + b"\x00" * 20) == (0, 0)
    assert shots.picture_size(b"\xff\xd8\x00\x00\x00\x00") == (0, 0)
    assert shots.picture_size(b"") == (0, 0)
    # Unknown bytes fall back to the size the PC sent (only a whole one).
    assert shots.picture_size(b"junk", 800, 600) == (800, 600)
    assert shots.picture_size(b"junk", 800, None) == (0, 0)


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
    item = lst["items"][0]
    img = admin.get(f"/api/screenshots/{item['id']}/image")
    assert img.status_code == 200 and img.content.startswith(b"\x89PNG")
    assert item["size_bytes"] == len(img.content) and (item["width"], item["height"]) == (640, 400)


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


def test_the_capture_uses_a_private_folder_per_session() -> None:
    """Live bug ("no picture" on a PC with a standard user): the child capture runs as the signed-in user, but its
    script and picture were in C:\\ProgramData\\Orbit\\shots, which the agent locks to SYSTEM + Administrators. Only
    an admin's capture could read the script and save the picture there."""
    script = shots.build_capture_script("https://orbit:8443", "t" * 40)
    # Never C:\ProgramData\Orbit (it is not opened to users) and no shared temp folder.
    assert "$env:ProgramData" not in script and "Orbit\\shots" not in script
    assert "$env:TEMP" not in script and "orbit-shots" not in script
    # A new folder per session under C:\Windows\Temp with a random name; CreateDirectory refuses an existing path.
    assert "$TempRoot = Join-Path $env:SystemRoot 'Temp'" in script
    assert "'OrbitShot-' + [guid]::NewGuid().ToString('N')" in script
    assert "CreateDirectory(path, ref sa) ? 0 : Marshal.GetLastWin32Error()" in script
    assert "if ($err -ne 0) { throw" in script
    # The ACL is set in the create call: nothing inherited (P), SYSTEM + Administrators full, the session's user may
    # list and add files (no delete, no folders: 0x1200ab) and change the files in it (Modify, inherit-only).
    sddl = '"D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;;0x1200ab;;;" + sid + ")(A;OIIO;0x1301bf;;;" + sid + ")"'
    assert sddl in script
    # The user's SID comes from that session's own token.
    fn = script[script.index("public static string SessionUserSid") :][:400]
    assert "WTSQueryUserToken(id, out token)" in fn and "new WindowsIdentity(token)" in fn and "wi.User.Value" in fn
    assert "$sid = [OrbitShot.Native]::SessionUserSid([uint32]$s.Id)" in script
    assert "$dir = New-ShotDir -UserSid $sid" in script
    # The script and the picture live in that folder, which is also the child's working folder.
    assert "$childFile = Join-Path $dir 'capture.ps1'" in script and "$jpg = Join-Path $dir 'shot.jpg'" in script
    assert "RunInSession([uint32]$s.Id, $cmd, $dir, 30000)" in script
    assert "CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW, env, dir, ref si, out pi)" in script
    # Always removed afterwards: only the folder's own entries, then the folder; nothing recursive.
    assert "} finally { Remove-ShotDir $dir }" in script
    assert "-Recurse" not in script
    assert "[IO.Directory]::Delete($e.FullName, $false)" in script and "[IO.File]::Delete($e.FullName)" in script
    assert "[IO.Directory]::Delete($di.FullName, $false)" in script
    # A link in place of the picture is never read.
    assert "$fi.Attributes -band [IO.FileAttributes]::ReparsePoint" in script


def test_the_lock_screen_note_is_only_for_a_real_capture_failure() -> None:
    script = shots.build_capture_script("https://orbit:8443", "t" * 40)
    lock = "could not capture the screen (lock screen or secure desktop)"
    lines = [ln.strip() for ln in script.splitlines() if lock in ln]
    assert len(lines) == 1 and lines[0].startswith("if ($code -eq 3 -or $code -eq 4)")
    # A picture that could not be saved (or no private folder) has its own note.
    saved = "elseif ($code -eq 5 -or $code -eq -400) { $meta = 'not_saved'; $why = 'the picture could not be saved' }"
    assert saved in script
    # The child reports a failed save itself instead of exiting 0 without a picture.
    assert "try { $img.Save($out, $enc, $ps) } catch { exit 5 }" in script
    assert "if (-not (Test-Path -LiteralPath $out)) { exit 5 }" in script
    # The other notes stay as they were.
    for note in ("disconnected, no picture", "'picture too large'", "upload failed (HTTP {1})"):
        assert note in script


def test_script_skips_sessions_without_a_user_and_notes_only_state_4():
    script = shots.build_capture_script("https://orbit:8443", "t" * 40)
    assert "public const int WTSDisconnected = 4;" in script
    # Sessions with no user are skipped silently, before any state check.
    assert script.index("if (-not $hasUser) { continue }") < script.index("[OrbitShot.Native]::WTSDisconnected)")
    # Only state 4 gets the disconnected note.
    assert "if ($s.State -eq [OrbitShot.Native]::WTSDisconnected) {" in script
    # One note when nobody is signed in at all.
    assert "if ($signed -eq 0) { $skips.Add('nobody is signed in') }" in script


_CHECK_PS = r"""
$t = $null; $e = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($args[0], [ref]$t, [ref]$e)
if ($e.Count) { $e | ForEach-Object { 'PARSE {0}: {1}' -f $_.Extent.StartLineNumber, $_.Message }; exit 2 }
function Get-Assigned([string]$name) {
    $ast.Find({ param($n) $n -is [System.Management.Automation.Language.AssignmentStatementAst] -and
        $n.Left.Extent.Text -eq $name }, $true).Right.Expression.Value
}
[void][System.Management.Automation.Language.Parser]::ParseInput((Get-Assigned '$child'), [ref]$t, [ref]$e)
if ($e.Count) { $e | ForEach-Object { 'CHILD {0}: {1}' -f $_.Extent.StartLineNumber, $_.Message }; exit 3 }
Add-Type -TypeDefinition (Get-Assigned '$src') -Language CSharp -ReferencedAssemblies System.dll
'OK'
"""


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows PowerShell")
def test_the_capture_script_parses_and_its_csharp_compiles(tmp_path: Path) -> None:
    """The generated SYSTEM script and its child parse in Windows PowerShell 5.1, and its C# compiles."""
    script = tmp_path / "capture.ps1"
    script.write_text(shots.build_capture_script("https://orbit:8443", "t" * 40), encoding="utf-8-sig")
    check = tmp_path / "check.ps1"
    check.write_text(_CHECK_PS, encoding="utf-8-sig")
    exe = os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), r"System32\WindowsPowerShell\v1.0\powershell.exe")
    done = subprocess.run(
        [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(check), str(script)],
        capture_output=True,
        timeout=120,
        check=False,
    )
    out = (done.stdout + done.stderr).decode("utf-8", "replace")
    assert done.returncode == 0 and out.strip().endswith("OK"), out
