"""Folders in the file explorer (routers/files.py, app/remote_folders.py) with the fake MeshCentral's in-memory PCs:
"Download as .zip" (the plan and its limits, the streamed .zip, skipped files in _skipped.txt, progress, cancel, a
session that ends, the audit) and "Upload folder" (the check, replace / skip, making the tree, the batch uploads,
the one audit entry, limits, clashes, rights), plus the tree and naming rules."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from conftest import STAFF_PASSWORD, branch_id, staff_client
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
    at_first_file: list[dict[str, Any]] = []
    real_first = sess.channel.inner.download

    def first(path: str) -> Any:  # the audit entry is there before any file is read
        if not at_first_file:
            at_first_file.extend(audit_rows(admin, "files.download_zip"))
        return real_first(path)

    sess.channel.inner.download = first
    with pytest.raises(rfold.ZipStoppedError):
        admin.get(f"{b}/zips/{plan['zip_id']}/download")
    (started,) = at_first_file
    assert started["result"] == "started" and started["count"] == 4 and started["size"] == plan["bytes"]
    assert job.state == "cancelled" and job.files_done == 1
    assert sess.busy == 0
    (row,) = audit_rows(admin, "files.download_zip")  # the same entry, completed
    assert row["result"] == "failed" and row["reason"] == "cancelled" and row["files_done"] == 1
    assert row["count"] == 4 and row["sent"] > 0
    del sess.channel.inner.download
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
    with pytest.raises(rfold.ZipStoppedError):  # expected: one log line, no traceback (QuietZipStops)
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
    assert {k: v for k, v in r.json().items() if k != "seconds_left"} == {
        "files": 2,
        "bytes": 5,
        "new_folders": 3,
        "existing": [],
        "blocked": [],
    }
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


# ---- audit findings: names, dates, a busy tunnel, sizes, scope, time, logs --------------------------------------


class _Listed:
    """A FilesChannel with fixed listings and file contents (names a real Linux PC may have)."""

    def __init__(self, tree: dict[str, list[RemoteFileEntry]], data: dict[str, bytes]) -> None:
        self.tree, self.data, self.share_id, self.expires_at = tree, data, "x", utcnow()

    def ls(self, path: str, *, timeout: float | None = None) -> list[RemoteFileEntry] | None:
        return self.tree.get(path)

    def download(self, path: str) -> Any:
        if path not in self.data:
            raise FilesError("access_denied", "no")
        blob = self.data[path]

        class _D:
            def chunks(self) -> Any:
                yield blob

            def close(self) -> None:
                pass

        return _D()


def _f(name: str, size: int, when: datetime | None = None) -> RemoteFileEntry:
    return RemoteFileEntry(name=name, kind="file", size=size, modified=when)


def test_names_from_a_linux_pc_cannot_leave_the_unzip_folder() -> None:
    evil = "..\\..\\..\\Users\\Public\\run.bat"
    ch = _Listed(
        {
            "/srv/share": [
                _f(evil, 3),
                _f("a\\b", 1),
                _f("a_b", 1),
                _f("C:", 1),
                _f("tab\there", 1),
                RemoteFileEntry(name="..\\up", kind="folder"),
            ],
            "/srv/share/..\\up": [_f("x.txt", 1)],
        },
        {
            f"/srv/share/{evil}": b"bad",
            "/srv/share/a\\b": b"1",
            "/srv/share/a_b": b"2",
            "/srv/share/C:": b"3",
            "/srv/share/tab\there": b"4",
            "/srv/share/..\\up/x.txt": b"5",
        },
    )
    picked = [RemoteFileEntry(name="share", kind="folder"), _f("..\\top.txt", 1)]
    ch.tree["/srv"] = picked
    ch.data["/srv/..\\top.txt"] = b"t"
    plan = rfold.plan_zip(ch, "linux", "/srv", picked)  # type: ignore[arg-type]
    job = rfold.ZipJob(id="j", name="srv.zip", plan=plan)
    z = zipfile.ZipFile(io.BytesIO(b"".join(rfold.stream_zip(job, ch, hostname="LNX"))))  # type: ignore[arg-type]
    got = z.namelist()
    assert "share/.._.._.._Users_Public_run.bat" in got and z.read("share/.._.._.._Users_Public_run.bat") == b"bad"
    assert {"share/a_b", "share/a_b (2)", "share/C_", "share/tab_here", "share/.._up/x.txt", ".._top.txt"} <= set(got)
    for name in got:
        assert "\\" not in name and not name.startswith("/") and ":" not in name
        assert ".." not in name.split("/"), name
    assert rfold.arc_segment("..") == "__" and rfold.arc_segment(".") == "_" and rfold.arc_segment("") == "_"
    assert rfold.arc_segment("ok name.txt") == "ok name.txt"
    picked_skipped = rfold.unique_segment("_skipped.txt", {rfold.SKIPPED_NAME})
    assert picked_skipped == "_skipped (2).txt"  # a picked file never takes the place of Orbit's list


def test_non_english_names_and_dates_outside_the_dos_range(admin: TestClient) -> None:
    device, mesh = setup_pc(admin)
    s = open_session(admin, device)
    b = base(device, s["session_id"])
    desk = first_home(s) + "\\Desktop"
    fs = memfs(mesh)
    hindi = "रिपोर्ट ₹ २०२६.txt"
    node = fs.open_write(agent(desk), hindi)
    assert node is not None
    node.data = bytearray("नमस्ते".encode())
    node.mtime = datetime(2150, 6, 1, tzinfo=UTC)  # a bogus date far after 2107
    old = fs.open_write(agent(desk), "old.txt")
    assert old is not None
    old.data = bytearray(b"old")
    old.mtime = datetime(1970, 1, 2, tzinfo=UTC)
    plan = admin.post(f"{b}/zips", json={"path": desk, "names": [hindi, "old.txt"]}).json()
    got = admin.get(f"{b}/zips/{plan['zip_id']}/download")
    assert got.status_code == 200
    z = zipfile.ZipFile(io.BytesIO(got.content))
    info = z.getinfo(hindi)
    assert info.flag_bits & 0x800  # the name is marked UTF-8
    assert z.read(hindi).decode() == "नमस्ते"
    assert info.date_time == (2107, 12, 31, 23, 59, 58)
    assert z.getinfo("old.txt").date_time == (1980, 1, 1, 0, 0, 0)
    assert admin.get(f"{b}/zips/{plan['zip_id']}").json()["state"] == "done"


def test_one_transfer_at_a_time_per_tunnel(admin: TestClient) -> None:
    device, _ = setup_pc(admin)
    s = open_session(admin, device)
    b = base(device, s["session_id"])
    desk = first_home(s) + "\\Desktop"
    sess = sessions_for(admin.app)._items[s["session_id"]]
    status = admin.get(f"{b}/status").json()
    assert status["busy"] is False and 3500 <= status["seconds_left"] <= 3600

    # A .zip doesn't start while another transfer runs (a big file the browser saves): 409, nothing starts.
    plan = admin.post(f"{b}/zips", json={"path": desk, "names": ["Orbit notes.txt"]}).json()
    sess.busy = 1
    assert admin.get(f"{b}/status").json()["busy"] is True
    r = admin.get(f"{b}/zips/{plan['zip_id']}/download")
    assert r.status_code == 409 and r.json()["code"] == "transfer_busy"
    assert admin.get(f"{b}/zips/{plan['zip_id']}").json()["state"] == "ready"
    assert audit_rows(admin, "files.download_zip") == []
    sess.busy = 0
    assert admin.get(f"{b}/zips/{plan['zip_id']}/download").status_code == 200

    # A file of a folder upload finds the tunnel busy: 409, not counted as failed, not audited; later it goes.
    up = admin.post(f"{b}/folder-uploads", json={"path": desk, **TREE}).json()
    channel = sess.channel
    assert isinstance(channel, FakeFiles)
    channel._transfer.acquire()
    try:
        r = upload(admin, b, desk + "\\Proj", "a.txt", b"abc", up["upload_id"])
        assert r.status_code == 409 and r.json()["code"] == "transfer_busy"
        r = admin.get(f"{b}/download", params={"path": desk + "\\Orbit notes.txt"})
        assert r.status_code == 409 and r.json()["code"] == "transfer_busy"
    finally:
        channel._transfer.release()
    assert [x for x in audit_rows(admin, "files.upload") if x["result"] != "ok"] == []
    assert audit_rows(admin, "files.download") == []
    assert upload(admin, b, desk + "\\Proj", "a.txt", b"abc", up["upload_id"]).status_code == 201
    assert upload(admin, b, desk + "\\Proj\\sub", "b.txt", b"xy", up["upload_id"]).status_code == 201
    r = admin.post(f"{b}/folder-uploads/{up['upload_id']}/finish", json={}).json()
    assert r == {"files": 2, "uploaded": 2, "skipped": 0, "failed": 0, "bytes": 5}


def test_a_zip_waits_for_another_tab_then_stops_clearly(monkeypatch: pytest.MonkeyPatch) -> None:
    fs = MemFS(users=("asha",))
    ch = FakeFiles(fs, share_id="x", expires_at=utcnow())
    docs = "C:\\Users\\asha\\Downloads"
    picked = [e for e in (fs.ls(agent(docs)) or []) if e.kind == "file"]
    job = rfold.ZipJob(id="b", name="x.zip", plan=rfold.plan_zip(ch, "windows", docs, picked))
    monkeypatch.setattr(rfold, "BUSY_WAIT_SECONDS", 0.3)
    ch._transfer.acquire()  # another tab's download holds the tunnel
    with pytest.raises(FilesError) as busy:
        list(rfold.stream_zip(job, ch, hostname="PC"))
    assert busy.value.code == "busy" and job.state == "failed"
    ch._transfer.release()


def test_a_pc_that_stops_answering_ends_the_zip() -> None:
    fs = MemFS(users=("asha",))
    ch = FakeFiles(fs, share_id="x", expires_at=utcnow())
    docs = "C:\\Users\\asha\\Downloads"
    picked = [e for e in (fs.ls(agent(docs)) or []) if e.kind == "file"]
    job = rfold.ZipJob(id="t", name="x.zip", plan=rfold.plan_zip(ch, "windows", docs, picked))
    ch.download = lambda path: (_ for _ in ()).throw(FilesError("timeout", "The PC did not answer in time"))  # type: ignore[method-assign]
    with pytest.raises(FilesError) as stopped:
        list(rfold.stream_zip(job, ch, hostname="PC"))
    assert stopped.value.code == "timeout"
    assert str(stopped.value) == "The PC stopped answering, so the .zip stopped after 3 of 4 files. Try again later."
    assert job.files_done == rfold.MAX_NO_ANSWER and job.state == "failed"


def test_batch_files_must_keep_their_planned_size_and_go_once(admin: TestClient) -> None:
    device, _ = setup_pc(admin)
    s = open_session(admin, device)
    b = base(device, s["session_id"])
    desk = first_home(s) + "\\Desktop"
    up = admin.post(f"{b}/folder-uploads", json={"path": desk, **TREE}).json()["upload_id"]
    r = upload(admin, b, desk + "\\Proj", "a.txt", b"abcdef", up)  # planned 3 bytes, 6 sent
    assert r.status_code == 422 and r.json()["code"] == "size_changed" and "Proj/a.txt" in r.json()["detail"]

    def chunked() -> Any:  # no Content-Length: the size can't be checked first, so it is refused too
        yield b"abc"

    r = admin.post(
        f"{b}/upload", params={"path": desk + "\\Proj", "name": "a.txt", "batch": up}, content=chunked(), headers=OCTET
    )
    assert r.status_code == 411 and r.json()["code"] == "length_required"
    assert upload(admin, b, desk + "\\Proj", "a.txt", b"abc", up).status_code == 201
    r = upload(admin, b, desk + "\\Proj", "a.txt", b"abc", up)  # the same file again
    assert r.status_code == 409 and r.json()["code"] == "already_uploaded"
    summary = admin.post(f"{b}/folder-uploads/{up}/finish", json={"cancelled": True}).json()
    assert summary["uploaded"] == 1 and summary["bytes"] == 3 and summary["failed"] == 0


def test_a_staff_user_of_one_branch_cannot_reach_another_branch_pc(admin: TestClient) -> None:
    device, _ = setup_pc(admin)  # a head-office PC
    s = open_session(admin, device)
    b = base(device, s["session_id"])
    desk = first_home(s) + "\\Desktop"
    br1 = staff_client(
        admin,
        "folders.br1",
        ["devices.view", "remote.control"],
        {"all": False, "branch_ids": [branch_id(admin, "BR1")]},
    )
    step_up(br1, STAFF_PASSWORD)
    for method, path, body in (
        ("post", f"{b}/zips", {"path": desk, "names": ["Orbit notes.txt"]}),
        ("post", f"{b}/folder-uploads/check", {"path": desk, **TREE}),
        ("post", f"{b}/folder-uploads", {"path": desk, **TREE}),
        ("get", f"{b}/status", None),
    ):
        r = br1.post(path, json=body) if method == "post" else br1.get(path)
        assert r.status_code == 404, path
    refused = [x for a in ("files.download_zip", "files.upload_folder", "files.list") for x in audit_rows(admin, a)]
    assert refused and all(x["result"] == "refused" and x["reason"] == "not_found" for x in refused)
    assert all(x["username"] == "folders.br1" and x["target"]["name"] is None for x in refused)


def test_plans_and_starts_say_the_session_time_left(admin: TestClient) -> None:
    device, _ = setup_pc(admin)
    s = open_session(admin, device)
    b = base(device, s["session_id"])
    desk = first_home(s) + "\\Desktop"
    sess = sessions_for(admin.app)._items[s["session_id"]]
    plan = admin.post(f"{b}/zips", json={"path": desk, "names": ["Orbit notes.txt"]}).json()
    assert 3500 <= plan["seconds_left"] <= 3600
    check = admin.post(f"{b}/folder-uploads/check", json={"path": desk, **TREE}).json()
    assert 3500 <= check["seconds_left"] <= 3600
    sess.expires_at = utcnow() + timedelta(minutes=4)
    start = admin.post(f"{b}/folder-uploads", json={"path": desk, **TREE}).json()
    assert 200 <= start["seconds_left"] <= 240


def test_starting_a_folder_upload_has_one_time_limit(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    device, _ = setup_pc(admin)
    s = open_session(admin, device)
    b = base(device, s["session_id"])
    desk = first_home(s) + "\\Desktop"
    monkeypatch.setattr(rfold, "PLAN_SECONDS", -1.0)  # the time is already up
    r = admin.post(f"{b}/folder-uploads", json={"path": desk, **TREE})
    assert r.status_code == 504 and r.json()["code"] == "too_slow" and "took too long" in r.json()["detail"]
    assert audit_rows(admin, "files.upload_folder")[-1]["reason"] == "too_slow"
    fs = MemFS(users=("asha",))
    ch = FakeFiles(fs, share_id="x", expires_at=utcnow())
    with pytest.raises(rfold.TooSlowError, match="Making the folders on the PC took too long"):
        rfold.make_folders(ch, "windows", ["C:\\Users\\asha\\New"], deadline=0.0)


def test_zip_jobs_claim_once_expire_and_are_never_pushed_out_while_running() -> None:
    plan = rfold.ZipPlan(folder="C:\\", names=[])
    ended: list[tuple[str, str | None]] = []
    job = rfold.ZipJob(id="a", name="a.zip", plan=plan, created=0.0)
    assert job.claim() and not job.claim()  # two requests at once: one streams
    job.claimed = 0.0
    assert job.shown_state == "running"
    job.on_end = lambda j: ended.append((j.state, j.error_code))
    jobs: dict[str, Any] = {}
    rfold.remember(jobs, job, now=0.0)
    # Asked for but never started (the browser went away first): it expires and its audit entry is completed.
    rfold.remember(jobs, rfold.ZipJob(id="b", name="b.zip", plan=plan), now=rfold.KEEP_SECONDS + 1)
    assert "a" not in jobs and ended == [("failed", "not_started")]
    job.report()
    assert len(ended) == 1  # once
    # MAX_JOBS running: a new plan is refused instead of stopping one.
    running = {}
    for i in range(rfold.MAX_JOBS):
        j = rfold.ZipJob(id=f"r{i}", name="r.zip", plan=plan)
        assert j.start()
        running[j.id] = j
    with pytest.raises(rfold.TooManyJobsError):
        rfold.remember(running, rfold.ZipJob(id="new", name="n.zip", plan=plan))
    assert all(not j.cancel.is_set() for j in running.values())
    # A session that closes expires what never started, and a running one is told to stop.
    left = rfold.ZipJob(id="c", name="c.zip", plan=plan)
    left.claim()
    seen: list[str] = []
    left.on_end = lambda j: seen.append(j.error_code or "")
    left.expire()
    assert seen == ["not_started"]
    run = running["r0"]
    run.expire()
    assert run.cancel.is_set() and run.state == "running"


def test_a_zip_asked_for_and_never_started_is_audited_when_the_session_closes(admin: TestClient) -> None:
    device, _ = setup_pc(admin)
    s = open_session(admin, device)
    b = base(device, s["session_id"])
    desk = first_home(s) + "\\Desktop"
    sess = sessions_for(admin.app)._items[s["session_id"]]
    plan = admin.post(f"{b}/zips", json={"path": desk, "names": ["Orbit notes.txt"]}).json()
    job = sess.zips[plan["zip_id"]]
    real_start = job.start
    job.start = lambda: False  # type: ignore[method-assign]  # as if the browser left before the stream began
    with pytest.raises(rfold.ZipStoppedError):
        admin.get(f"{b}/zips/{plan['zip_id']}/download")
    job.start = real_start  # type: ignore[method-assign]
    (row,) = audit_rows(admin, "files.download_zip")
    assert row["result"] == "failed" and row["count"] == 1
    # And one that was claimed but whose stream never ran at all: completed when the session closes.
    plan2 = admin.post(f"{b}/zips", json={"path": desk, "names": ["Orbit notes.txt"]}).json()
    job2 = sess.zips[plan2["zip_id"]]
    assert job2.claim()
    ended: list[str | None] = []
    job2.on_end = lambda j: ended.append(j.error_code)
    assert admin.delete(b).status_code == 204
    assert ended == ["not_started"]


def test_quiet_zip_stops_drop_only_the_intended_tracebacks() -> None:
    import logging

    f = rfold.QuietZipStops()

    def rec(exc: BaseException) -> logging.LogRecord:
        return logging.LogRecord("uvicorn.error", logging.ERROR, __file__, 1, "Exception in ASGI application", None, (
            type(exc), exc, None
        ))  # fmt: skip

    assert f.filter(rec(rfold.ZipStoppedError("cancelled"))) is False
    assert f.filter(rec(ExceptionGroup("g", [rfold.ZipStoppedError("ended")]))) is False
    assert f.filter(rec(ValueError("a bug"))) is True
    assert f.filter(rec(ExceptionGroup("g", [rfold.ZipStoppedError("x"), ValueError("bug")]))) is True
    plain = logging.LogRecord("uvicorn.error", logging.INFO, __file__, 1, "started", None, None)
    assert f.filter(plain) is True
    rfold.install_quiet_zip_stops(["orbit.test.quiet"])
    rfold.install_quiet_zip_stops(["orbit.test.quiet"])
    assert sum(isinstance(x, rfold.QuietZipStops) for x in logging.getLogger("orbit.test.quiet").filters) == 1


# ---- re-check: year 9999, a browser that leaves before the first block, no Content-Length, Windows names -------


def test_the_last_dates_of_year_9999_do_not_break_the_zip() -> None:
    assert rfold._dos_time(datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)) == rfold.DOS_LAST  # past 9999 in IST
    assert rfold._dos_time(datetime(2108, 1, 1, tzinfo=UTC)) == rfold.DOS_LAST
    assert rfold._dos_time(datetime(1, 1, 1, tzinfo=UTC)) == rfold.DOS_FIRST
    fs = MemFS(users=("asha",))
    ch = FakeFiles(fs, share_id="x", expires_at=utcnow())
    node = fs.open_write("C:/Users/asha/Desktop", "sentinel.txt")
    assert node is not None
    node.data = bytearray(b"9999")
    node.mtime = datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)
    picked = [e for e in (fs.ls("C:/Users/asha/Desktop") or []) if e.name == "sentinel.txt"]
    job = rfold.ZipJob(id="s", name="x.zip", plan=rfold.plan_zip(ch, "windows", "C:\\Users\\asha\\Desktop", picked))
    z = zipfile.ZipFile(io.BytesIO(b"".join(rfold.stream_zip(job, ch, hostname="PC"))))
    assert z.getinfo("sentinel.txt").date_time == rfold.DOS_LAST and z.read("sentinel.txt") == b"9999"
    assert job.state == "done"


def _leave_before_the_first_block(c: TestClient, path: str, params: dict[str, str]) -> None:
    """A GET whose browser goes away while the answer starts (the body never runs)."""
    import contextlib
    from urllib.parse import urlencode

    import anyio

    cookie = "; ".join(f"{k}={v}" for k, v in c.cookies.items())
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": urlencode(params).encode(),
        "root_path": "",
        "headers": [(b"host", b"testserver"), (b"cookie", cookie.encode())],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
        "state": {},
    }
    started: list[int] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            started.append(message["status"])
            raise OSError("the browser went away")

    async def call() -> None:
        with contextlib.suppress(Exception):
            await c.app(scope, receive, send)  # type: ignore[arg-type]

    anyio.run(call)
    assert started and started[0] == 200


def test_a_download_the_browser_leaves_before_the_first_block_frees_the_tunnel(admin: TestClient) -> None:
    device, _ = setup_pc(admin)
    s = open_session(admin, device)
    b = base(device, s["session_id"])
    desk = first_home(s) + "\\Desktop"
    sess = sessions_for(admin.app)._items[s["session_id"]]
    channel = sess.channel
    assert isinstance(channel, FakeFiles)
    _leave_before_the_first_block(admin, f"{b}/download", {"path": desk + "\\Orbit notes.txt"})
    assert sess.busy == 0 and not channel._transfer.locked()
    assert admin.get(f"{b}/status").json()["busy"] is False
    got = admin.get(f"{b}/download", params={"path": desk + "\\Orbit notes.txt"})  # the next one goes at once
    assert got.status_code == 200 and got.content.startswith(b"Notes")
    # The same for a .zip: the plan ends at once and its audit entry says it never started.
    plan = admin.post(f"{b}/zips", json={"path": desk, "names": ["Orbit notes.txt"]}).json()
    _leave_before_the_first_block(admin, f"{b}/zips/{plan['zip_id']}/download", {})
    assert sess.busy == 0 and admin.get(f"{b}/zips/{plan['zip_id']}").json()["state"] == "failed"
    (row,) = audit_rows(admin, "files.download_zip")
    assert row["result"] == "failed" and row["reason"] == "not_started" and row["count"] == 1


def test_a_batch_file_without_content_length_gets_its_own_answer(admin: TestClient) -> None:
    device, _ = setup_pc(admin)
    s = open_session(admin, device)
    b = base(device, s["session_id"])
    desk = first_home(s) + "\\Desktop"
    up = admin.post(f"{b}/folder-uploads", json={"path": desk, **TREE}).json()["upload_id"]

    def chunked() -> Any:
        yield b"abc"

    r = admin.post(
        f"{b}/upload", params={"path": desk + "\\Proj", "name": "a.txt", "batch": up}, content=chunked(), headers=OCTET
    )
    assert r.status_code == 411 and r.json()["code"] == "length_required"
    assert "Content-Length" in r.json()["detail"] and "changed" not in r.json()["detail"]
    assert upload(admin, b, desk + "\\Proj", "a.txt", b"abc", up).status_code == 201  # it may still go


def test_names_windows_cannot_make_are_made_safe() -> None:
    assert rfold.arc_segment("CON") == "_CON" and rfold.arc_segment("con.txt") == "_con.txt"
    assert rfold.arc_segment("Lpt9.log.gz") == "_Lpt9.log.gz" and rfold.arc_segment("aux ") == "_aux_"
    assert rfold.arc_segment("console.txt") == "console.txt" and rfold.arc_segment("com10") == "com10"
    assert rfold.arc_segment("a.") == "a_" and rfold.arc_segment("b . ") == "b___" and rfold.arc_segment("..") == "__"
    ch = _Listed(
        {
            "/srv/x": [_f(n, len(n)) for n in ("a", "a.", "a_", "CON", "con.txt", "nul.")],
        },
        {f"/srv/x/{n}": n.encode() for n in ("a", "a.", "a_", "CON", "con.txt", "nul.")},
    )
    picked = [RemoteFileEntry(name="x", kind="folder")]
    plan = rfold.plan_zip(ch, "linux", "/srv", picked)  # type: ignore[arg-type]
    job = rfold.ZipJob(id="w", name="x.zip", plan=plan)
    z = zipfile.ZipFile(io.BytesIO(b"".join(rfold.stream_zip(job, ch, hostname="LNX"))))  # type: ignore[arg-type]
    names_in = sorted(n for n in z.namelist() if n != "x/")
    assert names_in == ["x/_CON", "x/_con.txt", "x/_nul_", "x/a", "x/a_", "x/a_ (2)"]
    assert z.read("x/_CON") == b"CON" and z.read("x/_nul_") == b"nul."
    assert {z.read("x/a_"), z.read("x/a_ (2)")} == {b"a.", b"a_"}  # "a." and "a_" stay two files
