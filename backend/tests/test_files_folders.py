"""Folders in the file explorer (routers/files.py, app/remote_folders.py) with the fake MeshCentral's in-memory PCs:
"Download as .zip" (the plan and its limits, the streamed .zip, skipped files in _skipped.txt, progress, cancel, a
session that ends, the audit) and "Upload folder" (the check, replace / skip, making the tree, the batch uploads,
the one audit entry, limits, clashes, rights), plus the tree and naming rules."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime
from typing import Any

import pytest
from conftest import STAFF_PASSWORD, staff_client
from control_helpers import audit_rows, step_up
from fastapi.testclient import TestClient
from test_files_api import OCTET, base, first_home, names, open_session, setup_pc

from app import remote_folders as rfold
from app.mesh import FakeMesh
from app.mesh.fake_files import FakeFiles, MemFS
from app.mesh.files import FilesError, RemoteFileEntry
from app.remote_files import sessions_for
from app.timeutil import utcnow


def memfs(mesh: FakeMesh) -> MemFS:
    (fs,) = mesh.file_systems.values()
    return fs


def agent(path: str) -> str:
    return path.replace("\\", "/")


def zip_of(content: bytes) -> zipfile.ZipFile:
    z = zipfile.ZipFile(io.BytesIO(content))
    assert z.testzip() is None
    return z


# ---- download as .zip --------------------------------------------------------------------------------------------


def test_zip_of_a_pick_streams_the_files_and_lists_the_skipped(admin: TestClient) -> None:
    device, mesh = setup_pc(admin)
    s = open_session(admin, device)
    b = base(device, s["session_id"])
    docs = first_home(s) + "\\Documents"
    assert admin.post(f"{b}/folders", json={"path": docs, "name": "Empty"}).status_code == 201
    fs = memfs(mesh)
    r = admin.post(f"{b}/zips", json={"path": docs, "names": ["Reports", "Letter.docx", "~$Letter.docx", "Empty"]})
    assert r.status_code == 201, r.text
    plan = r.json()
    assert plan["name"] == "Documents.zip" and plan["state"] == "ready"
    assert plan["files"] == 4 and plan["folders"] == 2 and plan["files_done"] == 0
    sizes = [
        len(fs.read(agent(f"{docs}\\{n}")) or b"") for n in ("Reports\\Q2 summary.pdf", "Reports\\Client list.csv")
    ]
    assert plan["bytes"] == sum(sizes) + len(fs.read(agent(docs + "\\Letter.docx")) or b"") + len(b"lock")

    got = admin.get(f"{b}/zips/{plan['zip_id']}/download")
    assert got.status_code == 200
    assert got.headers["content-type"] == "application/zip"
    assert "filename*=UTF-8''Documents.zip" in got.headers["content-disposition"]
    assert "content-length" not in got.headers
    z = zip_of(got.content)
    assert set(z.namelist()) == {
        "Reports/",
        "Empty/",
        "Reports/Q2 summary.pdf",
        "Reports/Client list.csv",
        "Letter.docx",
        "_skipped.txt",
    }
    assert z.read("Reports/Q2 summary.pdf") == fs.read(agent(docs + "\\Reports\\Q2 summary.pdf"))
    assert z.read("Letter.docx") == fs.read(agent(docs + "\\Letter.docx"))
    skipped = z.read("_skipped.txt").decode()
    assert "~$Letter.docx    could not be read" in skipped and f"PC: {s['hostname']}" in skipped
    assert all(i.compress_type == zipfile.ZIP_DEFLATED for i in z.infolist() if not i.is_dir())

    done = admin.get(f"{b}/zips/{plan['zip_id']}").json()
    assert done["state"] == "done" and done["files_done"] == 4 and done["skipped"] == 1 and done["error"] is None
    assert done["bytes_done"] == plan["bytes"] - len(b"lock")
    (row,) = audit_rows(admin, "files.download_zip")
    assert row["result"] == "ok" and row["path"] == docs and row["zip"] == "Documents.zip"
    assert row["count"] == 4 and row["size"] == plan["bytes"] and row["skipped"] == 1
    assert row["skipped_names"] == ["~$Letter.docx"] and row["target"]["name"] == s["hostname"]
    # Once per plan.
    again = admin.get(f"{b}/zips/{plan['zip_id']}/download")
    assert again.status_code == 409 and again.json()["code"] == "zip_started"
    # One folder: named after it; no _skipped.txt when nothing was skipped.
    r = admin.post(f"{b}/zips", json={"path": docs, "names": ["reports"]})  # Windows names ignore case
    assert r.json()["name"] == "Reports.zip"
    z = zip_of(admin.get(f"{b}/zips/{r.json()['zip_id']}/download").content)
    assert "_skipped.txt" not in z.namelist() and "Reports/Client list.csv" in z.namelist()


def test_zip_refusals_and_limits(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    device, _ = setup_pc(admin)
    s = open_session(admin, device)
    b = base(device, s["session_id"])
    home = first_home(s)
    r = admin.post(f"{b}/zips", json={"path": "", "names": ["C:"]})
    assert r.status_code == 422 and "drive" in r.json()["detail"]
    r = admin.post(f"{b}/zips", json={"path": home, "names": ["nothing here"]})
    assert r.status_code == 404 and r.json()["code"] == "path_not_found"
    assert admin.post(f"{b}/zips", json={"path": "Users", "names": ["x"]}).status_code == 422
    assert admin.get(f"{b}/zips/unknown").status_code == 404
    assert admin.get(f"{b}/zips/unknown/download").status_code == 404

    monkeypatch.setattr(rfold, "MAX_FOLDER_FILES", 3)
    r = admin.post(f"{b}/zips", json={"path": home, "names": ["Desktop", "Downloads"]})  # 2 + 4 files
    assert r.status_code == 413 and r.json()["code"] == "too_large"
    assert "more than 3 files" in r.json()["detail"] and "one at a time" in r.json()["detail"]
    monkeypatch.setattr(rfold, "MAX_FOLDER_FILES", 5000)
    monkeypatch.setattr(rfold, "MAX_FOLDER_BYTES", 40)
    r = admin.post(f"{b}/zips", json={"path": home, "names": ["Downloads"]})
    assert r.status_code == 413 and "At most 2 GB" in r.json()["detail"]
    rows = audit_rows(admin, "files.download_zip")
    assert [(x["result"], x["reason"]) for x in rows] == [("failed", "too_large"), ("failed", "too_large")]
    assert rows[0]["names"] == ["Desktop", "Downloads"]

    # Cancelled before it started: it can't be fetched any more.
    monkeypatch.setattr(rfold, "MAX_FOLDER_BYTES", 2 * 1024**3)
    plan = admin.post(f"{b}/zips", json={"path": home, "names": ["Downloads"]}).json()
    assert admin.delete(f"{b}/zips/{plan['zip_id']}").status_code == 204
    assert admin.get(f"{b}/zips/{plan['zip_id']}").json()["state"] == "cancelled"
    assert admin.get(f"{b}/zips/{plan['zip_id']}/download").status_code == 409
    assert admin.delete(f"{b}/zips/gone").status_code == 204


def test_a_folder_the_pc_cannot_list_is_skipped(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    device, mesh = setup_pc(admin)
    s = open_session(admin, device)
    b = base(device, s["session_id"])
    docs = first_home(s) + "\\Documents"
    fs = memfs(mesh)
    real_ls = fs.ls
    monkeypatch.setattr(fs, "ls", lambda p: None if p.endswith("/Reports") else real_ls(p))
    plan = admin.post(f"{b}/zips", json={"path": docs, "names": ["Reports", "Letter.docx"]}).json()
    assert plan["files"] == 1 and plan["skipped"] == 1
    z = zip_of(admin.get(f"{b}/zips/{plan['zip_id']}/download").content)
    assert "Reports/" in z.namelist() and "Letter.docx" in z.namelist()
    assert "Reports/    could not be opened" in z.read("_skipped.txt").decode()


class _CancelOnSecond:
    """A channel that cancels the .zip when its second file starts (the person pressed Cancel)."""

    def __init__(self, inner: Any, job: Any) -> None:
        self.inner, self.job, self.calls = inner, job, 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def download(self, path: str) -> Any:
        self.calls += 1
        if self.calls == 2:
            self.job.cancel.set()
        return self.inner.download(path)


def test_cancel_and_an_ended_session_break_the_stream(admin: TestClient) -> None:
    device, _ = setup_pc(admin)
    s = open_session(admin, device)
    b = base(device, s["session_id"])
    down = first_home(s) + "\\Downloads"
    reg = sessions_for(admin.app)
    plan = admin.post(f"{b}/zips", json={"path": down.rsplit("\\", 1)[0], "names": ["Downloads"]}).json()
    sess = reg._items[s["session_id"]]
    job = sess.zips[plan["zip_id"]]
    sess.channel = _CancelOnSecond(sess.channel, job)
    with pytest.raises(rfold.ZipStoppedError):
        admin.get(f"{b}/zips/{plan['zip_id']}/download")
    assert job.state == "cancelled" and job.files_done == 1
    assert sess.busy == 0
    row = audit_rows(admin, "files.download_zip")[-1]
    assert row["result"] == "failed" and row["reason"] == "cancelled" and row["files_done"] == 1
    # The PC goes away in the middle: the session ends too.
    sess.channel = sess.channel.inner
    plan = admin.post(f"{b}/zips", json={"path": down.rsplit("\\", 1)[0], "names": ["Downloads"]}).json()
    real = sess.channel.download

    def dies(path: str) -> Any:
        if path.endswith("photo.jpg"):
            sess.channel.closed = True
            raise FilesError("ended", "The file session with the PC ended")
        return real(path)

    sess.channel.download = dies
    with pytest.raises(FilesError):
        admin.get(f"{b}/zips/{plan['zip_id']}/download")
    row = audit_rows(admin, "files.download_zip")[-1]
    assert row["result"] == "failed" and row["reason"] == "ended"
    assert admin.get(f"{b}/list", params={"path": down}).status_code == 410


def test_stream_zip_counts_cancel_and_cut_short() -> None:
    fs = MemFS(users=("asha",))
    ch = FakeFiles(fs, share_id="x", expires_at=utcnow())
    docs = "C:\\Users\\asha\\Downloads"
    picked = [e for e in (fs.ls(agent(docs)) or []) if e.kind == "file"]
    plan = rfold.plan_zip(ch, "windows", docs, picked)
    job = rfold.ZipJob(id="j", name="Downloads.zip", plan=plan)
    pieces = rfold.stream_zip(job, ch, hostname="PC")
    first = next(pieces)
    assert first.startswith(b"PK") and job.state == "running"
    job.cancel.set()
    with pytest.raises(rfold.ZipStoppedError):
        list(pieces)
    assert job.state == "cancelled" and job.error_code == "cancelled"
    assert not ch._transfer.locked()  # the PC's transfer slot is free again

    # The browser goes away: the generator is closed.
    job = rfold.ZipJob(id="k", name="Downloads.zip", plan=plan)
    pieces = rfold.stream_zip(job, ch, hostname="PC")
    next(pieces)
    pieces.close()
    assert job.state == "cancelled" and not ch._transfer.locked()

    # A file that stops half way is kept as far as it came and named in _skipped.txt.
    class Broken:
        def __init__(self, inner: Any) -> None:
            self.inner = inner

        def chunks(self) -> Any:
            for i, c in enumerate(self.inner.chunks()):
                if i == 1:
                    raise FilesError("failed", "The PC stopped sending the file")
                yield c

        def close(self) -> None:
            self.inner.close()

    big = fs.open_write("C:/Users/asha/Downloads", "big.bin")
    assert big is not None
    big.data = bytearray(b"z" * 40_000)
    real = ch.download
    ch.download = lambda p: Broken(real(p)) if p.endswith("big.bin") else real(p)  # type: ignore[method-assign]
    picked = [e for e in (fs.ls(agent(docs)) or []) if e.name in ("big.bin", "statement.pdf")]
    job = rfold.ZipJob(id="m", name="x.zip", plan=rfold.plan_zip(ch, "windows", docs, picked))
    z = zip_of(b"".join(rfold.stream_zip(job, ch, hostname="PC")))
    assert len(z.read("big.bin")) == 16380 and z.read("statement.pdf") == b"%PDF-1.7 statement"
    assert "big.bin    incomplete: the PC stopped sending it after 16.4 KB" in z.read("_skipped.txt").decode()
    assert job.state == "done" and job.files_done == 2


def test_plan_limits_depth_and_time() -> None:
    fs = MemFS(users=("asha",))
    ch = FakeFiles(fs, share_id="x", expires_at=utcnow())
    users = [e for e in (fs.ls("C:/Users") or []) if e.name == "asha"]
    plan = rfold.plan_zip(ch, "windows", "C:\\Users", users)
    assert [d for d, _ in plan.dirs][:2] == ["asha/", "asha/Desktop/"]
    assert "asha/Documents/Reports/Q2 summary.pdf" in [f.arcname for f in plan.files]
    # A loop of folders (a link back to its own folder) ends at MAX_DEPTH.
    loop = FakeFiles(MemFS(linux=True), share_id="x", expires_at=utcnow())
    loop.ls = lambda path, timeout=None: [RemoteFileEntry(name="again", kind="folder")]  # type: ignore[method-assign]
    plan = rfold.plan_zip(loop, "linux", "/tmp", [RemoteFileEntry(name="again", kind="folder")])
    assert len(plan.dirs) == rfold.MAX_DEPTH and plan.skipped[-1][1] == rfold.TOO_DEEP
    ticks = iter(range(0, 10_000, 100))
    with pytest.raises(rfold.LimitError, match="took too long"):
        rfold.plan_zip(ch, "windows", "C:\\Users", users, clock=lambda: float(next(ticks)))


def test_zip_names_sizes_and_times() -> None:
    f = RemoteFileEntry(name="a.txt", kind="file", size=1)
    folder = RemoteFileEntry(name="Q2: final", kind="folder")
    assert rfold.zip_name("windows", "C:\\Users\\x\\Documents", [f, folder]) == "Documents.zip"
    assert rfold.zip_name("windows", "C:\\", [f]) == "C.zip"
    assert rfold.zip_name("windows", "C:\\x", [folder]) == "Q2 final.zip"
    assert rfold.zip_name("linux", "/", [f]) == "files.zip"
    assert [rfold.size_text(n) for n in (999, 4_200, 16_380, 1_600_000_000, 256_000_000_000)] == [
        "999 B",
        "4.2 KB",
        "16.4 KB",
        "1.6 GB",
        "256 GB",
    ]
    assert rfold._dos_time(datetime(1970, 1, 1, tzinfo=UTC)) == (1980, 1, 1, 0, 0, 0)
    assert rfold._dos_time(datetime(2026, 10, 13, 4, 0, tzinfo=UTC)) == (2026, 10, 13, 9, 30, 0)  # IST


def test_old_zip_jobs_are_forgotten() -> None:
    plan = rfold.ZipPlan(folder="C:\\", names=[])
    jobs: dict[str, Any] = {}
    old = rfold.ZipJob(id="old", name="a.zip", plan=plan, created=0.0)
    rfold.remember(jobs, old, now=0.0)
    for i in range(rfold.MAX_JOBS):
        rfold.remember(jobs, rfold.ZipJob(id=f"j{i}", name="a.zip", plan=plan, created=10.0 + i), now=10.0 + i)
    assert "old" not in jobs and old.cancel.is_set() and len(jobs) == rfold.MAX_JOBS
    rfold.remember(jobs, rfold.ZipJob(id="late", name="a.zip", plan=plan), now=rfold.KEEP_SECONDS + 100)
    assert list(jobs) == ["late"]  # the others waited too long


# ---- upload a folder ---------------------------------------------------------------------------------------------


TREE = {
    "folders": ["Proj", "Proj/empty"],
    "files": [{"path": "Proj/a.txt", "size": 3}, {"path": "Proj/sub/b.txt", "size": 2}],
}


def upload(c: TestClient, b: str, folder: str, name: str, data: bytes, batch: str) -> Any:
    return c.post(f"{b}/upload", params={"path": folder, "name": name, "batch": batch}, content=data, headers=OCTET)


def test_folder_upload_makes_the_tree_and_audits_once(admin: TestClient) -> None:
    device, mesh = setup_pc(admin)
    s = open_session(admin, device)
    b = base(device, s["session_id"])
    desk = first_home(s) + "\\Desktop"
    r = admin.post(f"{b}/folder-uploads/check", json={"path": desk, **TREE})
    assert r.status_code == 200, r.text
    assert r.json() == {"files": 2, "bytes": 5, "new_folders": 3, "existing": [], "blocked": []}
    assert audit_rows(admin, "files.upload_folder") == []  # a check changes nothing
    r = admin.post(f"{b}/folder-uploads", json={"path": desk, **TREE, "mode": "skip"})
    assert r.status_code == 201, r.text
    start = r.json()
    assert start["files"] == 2 and start["folders_created"] == 3 and start["skip"] == []
    assert sorted(names(admin.get(f"{b}/list", params={"path": desk + "\\Proj"}).json())) == ["empty", "sub"]
    uid = start["upload_id"]
    assert upload(admin, b, desk + "\\Proj", "a.txt", b"abc", uid).status_code == 201
    r = upload(admin, b, desk + "\\proj\\SUB", "b.txt", b"xy", uid)  # Windows paths ignore case
    assert r.status_code == 201 and r.json()["size"] == 2
    assert memfs(mesh).read(agent(desk + "\\Proj\\sub\\b.txt")) == b"xy"
    r = upload(admin, b, desk + "\\Proj", "other.txt", b"x", uid)
    assert r.status_code == 422 and "not part of the folder upload" in r.json()["detail"]
    r = admin.post(f"{b}/folder-uploads/{uid}/finish", json={})
    assert r.json() == {"files": 2, "uploaded": 2, "skipped": 0, "failed": 0, "bytes": 5}
    assert admin.post(f"{b}/folder-uploads/{uid}/finish", json={}).status_code == 404
    assert upload(admin, b, desk + "\\Proj", "a.txt", b"abc", uid).json()["code"] == "upload_over"
    (row,) = audit_rows(admin, "files.upload_folder")
    assert row["result"] == "ok" and row["path"] == desk and row["names"] == ["Proj"]
    assert row["count"] == 2 and row["size"] == 5 and row["uploaded"] == 2 and row["uploaded_size"] == 5
    assert row["folders_created"] == 3 and row["skipped"] == 0 and row["failed"] == 0 and row["mode"] == "skip"
    per_file = [x for x in audit_rows(admin, "files.upload") if x.get("folder_upload") == uid]
    assert [(x["result"], x["path"].rsplit("\\", 1)[-1]) for x in per_file] == [("ok", "a.txt"), ("ok", "b.txt")]

    # The same tree again: both files are there. Skip them, then replace them.
    r = admin.post(f"{b}/folder-uploads/check", json={"path": desk, **TREE}).json()
    assert r["existing"] == ["Proj/a.txt", "Proj/sub/b.txt"] and r["new_folders"] == 0
    skip = admin.post(f"{b}/folder-uploads", json={"path": desk, **TREE, "mode": "skip"}).json()
    assert skip["skip"] == ["Proj/a.txt", "Proj/sub/b.txt"] and skip["folders_created"] == 0
    r = upload(admin, b, desk + "\\Proj", "a.txt", b"new", skip["upload_id"])
    assert r.status_code == 409 and r.json()["code"] == "file_exists"
    r = admin.post(f"{b}/folder-uploads/{skip['upload_id']}/finish", json={}).json()
    assert r == {"files": 2, "uploaded": 0, "skipped": 2, "failed": 0, "bytes": 0}
    rep = admin.post(f"{b}/folder-uploads", json={"path": desk, **TREE, "mode": "replace"}).json()
    assert rep["skip"] == []
    assert upload(admin, b, desk + "\\Proj", "a.txt", b"new", rep["upload_id"]).status_code == 201
    assert memfs(mesh).read(agent(desk + "\\Proj\\a.txt")) == b"new"
    r = admin.post(f"{b}/folder-uploads/{rep['upload_id']}/finish", json={"cancelled": True}).json()
    assert r["uploaded"] == 1 and r["skipped"] == 0
    rows = audit_rows(admin, "files.upload_folder")
    assert [(x["result"], x.get("reason"), x["mode"]) for x in rows[1:]] == [
        ("ok", None, "skip"),
        ("failed", "cancelled", "replace"),
    ]


def test_folder_upload_refusals(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    device, _ = setup_pc(admin)
    s = open_session(admin, device)
    b = base(device, s["session_id"])
    desk = first_home(s) + "\\Desktop"
    one = {"files": [{"path": "Orbit notes.txt/x.txt", "size": 1}]}  # a file is where the folder would go
    r = admin.post(f"{b}/folder-uploads/check", json={"path": desk, **one}).json()
    assert r["blocked"] == ["Orbit notes.txt"] and r["existing"] == []
    r = admin.post(f"{b}/folder-uploads", json={"path": desk, **one, "mode": "replace"})
    assert r.status_code == 409 and r.json()["code"] == "exists" and "Orbit notes.txt" in r.json()["detail"]
    folder_where_file = {"files": [{"path": "Desktop", "size": 1}]}
    r = admin.post(f"{b}/folder-uploads/check", json={"path": first_home(s), **folder_where_file}).json()
    assert r["blocked"] == ["Desktop"]
    for bad in ("a:b/c.txt", "ok/CON", "x/../y.txt"):
        r = admin.post(f"{b}/folder-uploads/check", json={"path": desk, "files": [{"path": bad, "size": 1}]})
        assert r.status_code == 422, bad
    r = admin.post(f"{b}/folder-uploads/check", json={"path": desk, "files": [{"path": "a:b/c.txt", "size": 1}]})
    assert r.json()["detail"].startswith('"a:b/c.txt": ')
    dup = {"files": [{"path": "D/a.txt", "size": 1}, {"path": "d/A.TXT", "size": 1}]}
    assert "twice" in admin.post(f"{b}/folder-uploads/check", json={"path": desk, **dup}).json()["detail"]
    assert admin.post(f"{b}/folder-uploads/check", json={"path": "", **TREE}).status_code == 422  # the drive list
    r = admin.post(f"{b}/folder-uploads/check", json={"path": desk + "\\Gone", **TREE})
    assert r.status_code == 404 and r.json()["code"] == "path_not_found"
    assert admin.post(f"{b}/folder-uploads/check", json={"path": desk}).status_code == 422  # nothing in it

    monkeypatch.setattr(rfold, "MAX_FOLDER_FILES", 1)
    r = admin.post(f"{b}/folder-uploads/check", json={"path": desk, **TREE})
    assert r.status_code == 413 and r.json()["detail"].startswith("This has 2 files. At most 1 files can be uploaded")
    monkeypatch.setattr(rfold, "MAX_FOLDER_FILES", 5000)
    monkeypatch.setattr(rfold, "MAX_FOLDER_BYTES", 4)
    r = admin.post(f"{b}/folder-uploads", json={"path": desk, **TREE})
    assert r.status_code == 413 and r.json()["detail"].startswith("This is 5 B. At most 2 GB can be uploaded")
    assert [x["reason"] for x in audit_rows(admin, "files.upload_folder")] == ["too_large", "too_large"]
    monkeypatch.setattr(rfold, "MAX_FOLDER_BYTES", 2 * 1024**3)

    # A protected folder: the PC makes nothing.
    r = admin.post(f"{b}/folder-uploads", json={"path": "C:\\Windows", **TREE})
    assert r.status_code == 409 and r.json()["code"] == "windows_refused"
    row = audit_rows(admin, "files.upload_folder")[-1]
    assert row["result"] == "failed" and row["reason"] == "not_created" and row["count"] == 2
    r = upload(admin, b, desk, "a.txt", b"x", "no-such-batch")
    assert r.status_code == 409 and r.json()["code"] == "upload_over"


def test_an_unfinished_folder_upload_is_audited_when_the_session_ends(admin: TestClient) -> None:
    device, _ = setup_pc(admin)
    s = open_session(admin, device)
    b = base(device, s["session_id"])
    desk = first_home(s) + "\\Desktop"
    up = admin.post(f"{b}/folder-uploads", json={"path": desk, **TREE}).json()
    assert upload(admin, b, desk + "\\Proj", "a.txt", b"abc", up["upload_id"]).status_code == 201
    assert admin.delete(b).status_code == 204
    (row,) = audit_rows(admin, "files.upload_folder")
    assert row["result"] == "failed" and row["reason"] == "session_ended" and row["uploaded"] == 1


def test_folder_rights_and_ownership(admin: TestClient) -> None:
    device, _ = setup_pc(admin)
    s = open_session(admin, device)
    b = base(device, s["session_id"])
    desk = first_home(s) + "\\Desktop"
    viewer = staff_client(admin, "folders.viewer", ["devices.view", "remote.view"], {"all": True})
    step_up(viewer, STAFF_PASSWORD)
    for path, body in ((f"{b}/zips", {"path": desk, "names": ["Orbit notes.txt"]}), (f"{b}/folder-uploads", TREE)):
        r = viewer.post(path, json={**body, "path": desk})
        assert r.status_code == 403 and "remote.control" in r.json()["detail"]
    helper = staff_client(admin, "folders.helper", ["devices.view", "remote.control"], {"all": True})
    r = helper.post(f"{b}/zips", json={"path": desk, "names": ["Orbit notes.txt"]})
    assert r.status_code == 404  # someone else's session
    plan = admin.post(f"{b}/zips", json={"path": desk, "names": ["Orbit notes.txt"]}).json()
    assert helper.get(f"{b}/zips/{plan['zip_id']}/download").status_code == 404
    refused = [x for x in audit_rows(admin, "files.download_zip") if x["result"] == "refused"]
    assert refused and refused[0]["reason"] == "missing_permission:remote.control"


# ---- the tree rules ----------------------------------------------------------------------------------------------


def test_parse_tree_rules() -> None:
    plan = rfold.parse_tree("windows", "C:\\x", ["A", "A/B/C"], [("A/f.txt", 2), ("A/B/g.txt", 3), ("top.txt", 1)])
    assert plan.roots == ["A", "top.txt"] and plan.bytes == 6
    assert plan.folders == ["C:\\x\\A", "C:\\x\\A\\B", "C:\\x\\A\\B\\C"]
    assert [(f.folder, f.name) for f in plan.files] == [
        ("C:\\x\\A", "f.txt"),
        ("C:\\x\\A\\B", "g.txt"),
        ("C:\\x", "top.txt"),
    ]
    linux = rfold.parse_tree("linux", "/home/x", [], [("A/a:b.txt", 1), ("a/A:B.txt", 1)])
    assert [f.path for f in linux.files] == ["/home/x/A/a:b.txt", "/home/x/a/A:B.txt"]  # Linux keeps case
    with pytest.raises(rfold.PathError, match="both a file and a folder"):
        rfold.parse_tree("windows", "C:\\x", ["A/b"], [("a/B", 1)])
    with pytest.raises(rfold.PathError, match="empty"):
        rfold.parse_tree("windows", "C:\\x", [], [])
    with pytest.raises(rfold.LimitError, match=r"This is 2\.1 GB\. At most 2 GB"):
        rfold.parse_tree("windows", "C:\\x", [], [("big.iso", 2 * 1024**3 + 1)])
    with pytest.raises(rfold.PathError, match="too long"):
        rfold.parse_tree("windows", "C:\\x", [], [("/".join(["folder" * 20] * 10) + "/a.txt", 1)])


def test_check_tree_lists_only_folders_that_exist() -> None:
    fs = MemFS(users=("asha",))
    ch = FakeFiles(fs, share_id="x", expires_at=utcnow())
    seen: list[str] = []
    real = ch.ls

    def ls(path: str, *, timeout: float | None = None) -> Any:
        seen.append(path)
        return real(path)

    ch.ls = ls  # type: ignore[method-assign]
    home = "C:\\Users\\asha"
    plan = rfold.parse_tree(
        "windows",
        home,
        ["New/deep/er"],
        [("Documents/Letter.docx", 1), ("Documents/Reports/new.csv", 1), ("New/x.txt", 1), ("Desktop", 1)],
    )
    rfold.check_tree(ch, "windows", plan)
    assert plan.existing == ["Documents/Letter.docx"] and plan.blocked == ["Desktop"]
    assert plan.missing == [home + "\\New", home + "\\New\\deep", home + "\\New\\deep\\er"]
    assert seen == ["C:/Users/asha", "C:/Users/asha/Documents", "C:/Users/asha/Documents/Reports"]
    assert rfold.make_folders(ch, "windows", plan.missing) == []
    assert [e.name for e in fs.ls("C:/Users/asha/New/deep") or []] == ["er"]
    assert rfold.make_folders(ch, "windows", ["C:\\Windows\\Orbit", "C:\\Windows\\Orbit\\x"]) == [
        "C:\\Windows\\Orbit",
        "C:\\Windows\\Orbit\\x",
    ]
