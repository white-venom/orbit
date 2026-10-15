"""Orbit's file explorer API (routers/files.py) with the fake MeshCentral's in-memory PCs (app/mesh/fake_files.py):
opening a session (rights, scope, step-up, consent, MeshCentral errors), browsing, new folder, rename, delete,
upload and download, the audit of every write and download, session ownership and ending, Linux paths, the
middleware's upload exception, and the path / name / quick-folder rules (app/remote_files.py)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from conftest import STAFF_PASSWORD, branch_id, staff_client
from control_helpers import audit_rows, dev_id, link_devices, step_up
from fastapi.testclient import TestClient

from app import remote_files as rf
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.mesh import DisabledMesh, FakeMesh
from app.mesh.files import RemoteFileEntry
from app.middleware import binary_types
from app.models import Device
from app.remote_files import sessions_for
from app.routers import files as files_router
from app.timeutil import utcnow

PC = "HO-R1-PC01"
OCTET = {"Content-Type": "application/octet-stream"}


def setup_pc(c: TestClient, hostname: str = PC) -> tuple[int, FakeMesh]:
    mesh = link_devices(c, [hostname])
    return dev_id(c, hostname), mesh


def open_session(c: TestClient, device: int, password: str = DEV_ADMIN_PASSWORD) -> dict[str, Any]:
    step_up(c, password)
    r = c.post(f"/api/devices/{device}/files/sessions")
    assert r.status_code == 201, r.text
    return r.json()  # type: ignore[no-any-return]


def base(device: int, sid: str) -> str:
    return f"/api/devices/{device}/files/sessions/{sid}"


def names(listing: dict[str, Any]) -> list[str]:
    return [e["name"] for e in listing["entries"]]


def first_home(s: dict[str, Any]) -> str:
    """A profile folder with Desktop / Documents / Downloads (the quick folders, or Administrator's)."""
    for g in s["places"]:
        if len(g["folders"]) == 3:
            return str(g["home"])
    return "C:\\Users\\Administrator"


# ---- opening -------------------------------------------------------------------------------------------------------


def test_open_needs_step_up_and_gives_drives_and_quick_folders(admin: TestClient) -> None:
    device, mesh = setup_pc(admin)
    r = admin.post(f"/api/devices/{device}/files/sessions")
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    s = open_session(admin, device)
    assert s["os"] == "windows" and s["root"] == "" and s["consent"] == "notify"
    assert s["hostname"] == PC and s["idle_minutes"] == 10 and s["max_upload_bytes"] == 2 * 1024**3
    assert [d["path"] for d in s["drives"]] == ["C:\\", "D:\\"]
    assert all(d["kind"] == "drive" and d["size"] for d in s["drives"])
    assert s["places"], "quick folders of the PC's users"
    for g in s["places"]:
        assert g["home"].startswith("C:\\Users\\")
        assert [f["label"] for f in g["folders"]] == ["Desktop", "Documents", "Downloads"]
    call = mesh.calls_of("open_files")[0]
    assert call.args["consent"] == "notify" and call.args["guest_name"].startswith("Orbit: ")
    (row,) = audit_rows(admin, "files.open")
    assert row["result"] == "ok" and row["consent"] == "notify" and row["share_id"] and row["minutes"] == 60
    assert row["target"]["name"] == PC


def test_open_refusals_and_mesh_errors(admin: TestClient) -> None:
    device, mesh = setup_pc(admin)
    step_up(admin, DEV_ADMIN_PASSWORD)
    node = next(iter(mesh.nodes))
    mesh.files_denied.add(node)
    r = admin.post(f"/api/devices/{device}/files/sessions")
    assert r.status_code == 409 and r.json()["code"] == "consent_denied"
    mesh.files_denied.clear()
    mesh.files_offline.add(node)
    r = admin.post(f"/api/devices/{device}/files/sessions")
    assert r.status_code == 409 and r.json()["code"] == "device_offline"
    # Denied (or no answer) is the PC saying no: "refused", with the answer (request 99).
    assert [x["result"] for x in audit_rows(admin, "files.open")] == ["refused", "failed"]
    assert audit_rows(admin, "files.open")[0]["answer"] == "denied or no answer"
    # MeshCentral lists the PC offline: refused before any session.
    link_devices(admin, [PC], offline={PC})
    r = admin.post(f"/api/devices/{device}/files/sessions")
    assert r.status_code == 409 and r.json()["code"] == "device_offline"
    link_devices(admin, [PC])  # online again, then MeshCentral isn't set up
    admin.app.state.mesh = DisabledMesh()  # type: ignore[attr-defined]
    r = admin.post(f"/api/devices/{device}/files/sessions")
    assert r.status_code == 503 and r.json()["code"] == "mesh_unavailable"


def test_rights_scope_and_session_ownership(admin: TestClient) -> None:
    device, _ = setup_pc(admin)
    viewer = staff_client(admin, "files.viewer", ["devices.view", "remote.view"], {"all": True})
    step_up(viewer, STAFF_PASSWORD)
    r = viewer.post(f"/api/devices/{device}/files/sessions")
    assert r.status_code == 403 and "remote.control" in r.json()["detail"]
    br1 = staff_client(
        admin, "files.br1", ["devices.view", "remote.control"], {"all": False, "branch_ids": [branch_id(admin, "BR1")]}
    )
    step_up(br1, STAFF_PASSWORD)
    assert br1.post(f"/api/devices/{device}/files/sessions").status_code == 404  # a head-office PC
    s = open_session(admin, device)
    helper = staff_client(admin, "files.helper", ["devices.view", "remote.control"], {"all": True})
    r = helper.get(f"{base(device, s['session_id'])}/list", params={"path": "C:\\"})
    assert r.status_code == 404 and r.json()["code"] == "not_found"  # someone else's session
    other = dev_id(admin, "HO-SR-RDP01")
    link_devices(admin, [PC, "HO-SR-RDP01"])
    r = admin.get(f"{base(other, s['session_id'])}/list", params={"path": "C:\\"})
    assert r.status_code == 404  # the session is for another device
    # A staff user who loses the right can't go on with an open session.
    staff = staff_client(admin, "files.staff", ["devices.view", "remote.control"], {"all": True})
    s2 = open_session(staff, device, STAFF_PASSWORD)
    me = admin.get("/api/users").json()["items"]
    staff_id = next(u["id"] for u in me if u["username"] == "files.staff")
    step_up(admin, DEV_ADMIN_PASSWORD)
    assert admin.patch(f"/api/users/{staff_id}", json={"permissions": ["devices.view"]}).status_code == 200
    r = staff.get(f"{base(device, s2['session_id'])}/list", params={"path": ""})
    assert r.status_code in (401, 403)


# ---- browsing and writes ----------------------------------------------------------------------------------------


def test_browse_paths(admin: TestClient) -> None:
    device, _ = setup_pc(admin)
    s = open_session(admin, device)
    b = base(device, s["session_id"])
    top = admin.get(f"{b}/list", params={"path": ""}).json()
    assert top["path"] == "" and top["parent"] is None and names(top) == ["C:", "D:"]
    assert top["entries"][0]["path"] == "C:\\"
    users = admin.get(f"{b}/list", params={"path": "c:/Users/"}).json()
    assert users["path"] == "C:\\Users" and users["parent"] == "C:\\"
    assert {"Administrator", "Public"} <= set(names(users))
    folders_first = [
        e["kind"] for e in admin.get(f"{b}/list", params={"path": first_home(s) + "\\Documents"}).json()["entries"]
    ]
    assert folders_first == sorted(folders_first, key=lambda k: k != "folder")
    r = admin.get(f"{b}/list", params={"path": "C:\\Nope"})
    assert r.status_code == 404 and r.json()["code"] == "path_not_found"
    for bad in ("Users", "C:\\..\\Windows", "\\\\server\\share", "C:\\a|b"):
        r = admin.get(f"{b}/list", params={"path": bad})
        assert r.status_code == 422, bad


def test_new_folder_rename_and_delete_are_audited(admin: TestClient) -> None:
    device, _ = setup_pc(admin)
    s = open_session(admin, device)
    b = base(device, s["session_id"])
    desk = first_home(s) + "\\Desktop"
    r = admin.post(f"{b}/folders", json={"path": desk, "name": "Month end"})
    assert r.status_code == 201 and r.json()["kind"] == "folder" and r.json()["path"] == desk + "\\Month end"
    r = admin.post(f"{b}/folders", json={"path": desk, "name": "month END"})
    assert r.status_code == 409 and r.json()["code"] == "exists"  # Windows names ignore case
    for bad in ("a:b", "CON", "trailing.", ""):
        assert admin.post(f"{b}/folders", json={"path": desk, "name": bad}).status_code == 422, bad
    assert admin.post(f"{b}/folders", json={"path": "", "name": "x"}).status_code == 422  # the drive list
    admin.post(f"{b}/folders", json={"path": desk + "\\Month end", "name": "inner"})
    r = admin.post(f"{b}/rename", json={"path": desk, "name": "Month end", "new_name": "Month end 2026"})
    assert r.status_code == 200 and r.json()["name"] == "Month end 2026"
    r = admin.post(f"{b}/rename", json={"path": desk, "name": "Month end 2026", "new_name": "Daily report.xlsx"})
    assert r.status_code == 409 and r.json()["code"] == "exists"
    r = admin.post(f"{b}/rename", json={"path": desk, "name": "gone.txt", "new_name": "x.txt"})
    assert r.status_code == 404
    r = admin.post(f"{b}/delete", json={"path": desk, "names": ["Month end 2026", "Orbit notes.txt"]})
    assert r.status_code == 422 and r.json()["code"] == "confirm_recursive"
    r = admin.post(
        f"{b}/delete", json={"path": desk, "names": ["Month end 2026", "Orbit notes.txt", "x"], "recursive": True}
    )
    assert r.status_code == 200
    assert r.json() == {"deleted": ["Month end 2026", "Orbit notes.txt"], "failed": [], "missing": ["x"]}
    assert names(admin.get(f"{b}/list", params={"path": desk}).json()) == ["Daily report.xlsx"]
    (mk,) = [x for x in audit_rows(admin, "files.mkdir") if x["path"].endswith("Month end")]
    assert mk["result"] == "ok"
    (rn,) = audit_rows(admin, "files.rename")
    assert rn["path"] == desk + "\\Month end" and rn["new_name"] == "Month end 2026"
    (dl,) = audit_rows(admin, "files.delete")
    assert dl["path"] == desk and dl["count"] == 2 and dl["recursive"] is True and dl["failed"] == []


def test_the_pc_refusing_is_reported(admin: TestClient) -> None:
    device, _ = setup_pc(admin)
    s = open_session(admin, device)
    b = base(device, s["session_id"])
    r = admin.post(f"{b}/folders", json={"path": "C:\\Windows", "name": "Orbit"})
    assert r.status_code == 409 and r.json()["code"] == "windows_refused"
    assert audit_rows(admin, "files.mkdir")[-1]["result"] == "failed"
    docs = first_home(s) + "\\Documents"
    r = admin.post(f"{b}/delete", json={"path": docs, "names": ["~$Letter.docx", "Letter.docx"]})
    assert r.json() == {"deleted": ["Letter.docx"], "failed": ["~$Letter.docx"], "missing": []}
    assert audit_rows(admin, "files.delete")[-1]["result"] == "failed"
    r = admin.post(f"{b}/rename", json={"path": docs, "name": "~$Letter.docx", "new_name": "x.docx"})
    assert r.status_code == 409 and r.json()["code"] == "windows_refused"


def test_upload_and_download(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    device, _ = setup_pc(admin)
    s = open_session(admin, device)
    b = base(device, s["session_id"])
    down = first_home(s) + "\\Downloads"
    data = bytes(range(256)) * 400 + "नमस्ते".encode()
    r = admin.post(f"{b}/upload", params={"path": down, "name": "report ₹ 2026.bin"}, content=data, headers=OCTET)
    assert r.status_code == 201, r.text
    assert r.json()["size"] == len(data) and r.json()["path"] == down + "\\report ₹ 2026.bin"
    r = admin.post(f"{b}/upload", params={"path": down, "name": "REPORT ₹ 2026.bin"}, content=b"x", headers=OCTET)
    assert r.status_code == 409 and r.json()["code"] == "file_exists"
    r = admin.post(
        f"{b}/upload",
        params={"path": down, "name": "Report ₹ 2026.bin", "overwrite": "true"},
        content=data[:10],
        headers=OCTET,
    )
    assert r.status_code == 201 and r.json()["name"] == "report ₹ 2026.bin" and r.json()["size"] == 10
    r = admin.post(
        f"{b}/upload", params={"path": down, "name": "a.txt"}, content=b"x", headers={"Content-Type": "text/plain"}
    )
    assert r.status_code == 415
    r = admin.post(f"{b}/upload", params={"path": "C:\\Windows", "name": "a.dll"}, content=b"x", headers=OCTET)
    assert r.status_code == 409 and r.json()["code"] == "windows_refused"
    monkeypatch.setattr(files_router, "MAX_UPLOAD_BYTES", 5)
    r = admin.post(f"{b}/upload", params={"path": down, "name": "big.bin"}, content=b"123456", headers=OCTET)
    assert r.status_code == 413
    monkeypatch.undo()

    got = admin.get(f"{b}/download", params={"path": down + "\\report ₹ 2026.bin"})
    assert got.status_code == 200 and got.content == data[:10]
    assert got.headers["content-type"] == "application/octet-stream"
    assert got.headers["content-length"] == "10"
    assert "filename*=UTF-8''report%20%E2%82%B9%202026.bin" in got.headers["content-disposition"]
    big = admin.get(f"{b}/download", params={"path": first_home(s) + "\\Downloads\\statement.pdf"})
    assert big.content.startswith(b"%PDF")
    assert admin.get(f"{b}/download", params={"path": down}).status_code == 422  # a folder
    assert admin.get(f"{b}/download", params={"path": down + "\\none.txt"}).status_code == 404
    assert admin.get(f"{b}/download", params={"path": "C:\\"}).status_code == 422

    ups = [x for x in audit_rows(admin, "files.upload") if x["result"] == "ok"]
    assert [x["size"] for x in ups] == [len(data), 10]
    assert ups[0]["path"] == down + "\\report ₹ 2026.bin"
    dls = audit_rows(admin, "files.download")
    assert [(x["path"].rsplit("\\", 1)[-1], x["size"]) for x in dls] == [
        ("report ₹ 2026.bin", 10),
        ("statement.pdf", 18),
    ]


def test_session_end_idle_and_limits(admin: TestClient) -> None:
    device, _ = setup_pc(admin)
    s = open_session(admin, device)
    b = base(device, s["session_id"])
    assert admin.get(f"{b}/list", params={"path": ""}).status_code == 200
    assert admin.delete(b).status_code == 204
    r = admin.get(f"{b}/list", params={"path": ""})
    assert r.status_code == 410 and r.json()["code"] == "files_session_ended"
    assert admin.delete(b).status_code == 204  # already gone: fine

    reg = sessions_for(admin.app)
    s = open_session(admin, device)
    reg.idle_seconds = 0
    assert admin.get(f"{base(device, s['session_id'])}/list", params={"path": ""}).status_code == 410
    reg.idle_seconds = 600
    s = open_session(admin, device)
    reg._items[s["session_id"]].expires_at = utcnow() - timedelta(seconds=1)
    assert admin.get(f"{base(device, s['session_id'])}/list", params={"path": ""}).status_code == 410

    opened = [open_session(admin, device)["session_id"] for _ in range(rf.MAX_SESSIONS_PER_USER + 1)]
    assert admin.get(f"{base(device, opened[0])}/list", params={"path": ""}).status_code == 410  # the oldest closed
    assert admin.get(f"{base(device, opened[-1])}/list", params={"path": ""}).status_code == 200
    reg.close_all()


def test_linux_device_paths(admin: TestClient) -> None:
    device, _ = setup_pc(admin)
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.get(Device, device)
        assert d is not None
        d.os = {"family": "linux", "name": "Ubuntu 24.04.1 LTS"}
        db.commit()
    s = open_session(admin, device)
    assert s["os"] == "linux" and s["root"] == "/" and s["drives"] == []
    b = base(device, s["session_id"])
    top = admin.get(f"{b}/list", params={"path": "/"}).json()
    assert top["parent"] is None and "home" in names(top)
    assert top["entries"][0]["path"].startswith("/")
    home = s["places"][0]["home"] if s["places"] else "/home/orbit"
    r = admin.post(f"{b}/folders", json={"path": home + "/Desktop", "name": "a:b"})  # fine on Linux
    assert r.status_code == 201 and r.json()["path"] == home + "/Desktop/a:b"
    assert admin.post(f"{b}/folders", json={"path": "/etc", "name": "x"}).status_code == 409
    assert admin.get(f"{b}/list", params={"path": "home"}).status_code == 422


# ---- rules ------------------------------------------------------------------------------------------------------


def test_upload_path_may_send_octet_stream() -> None:
    assert binary_types("/api/devices/12/files/sessions/Ab_c-123456789012345678/upload") == {"application/octet-stream"}
    assert binary_types("/api/devices/12/files/sessions/x/upload") is None  # not a session id
    assert binary_types("/api/devices/12/files/sessions/Abc12345/rename") is None
    assert binary_types("/api/software/upload") == {"application/octet-stream"}


def test_path_rules() -> None:
    n = rf.normalize
    assert n("windows", "") == "" and n("windows", "/") == ""
    assert n("windows", "c:") == "C:\\" and n("windows", "c:/Users//x/") == "C:\\Users\\x"
    assert n("linux", "") == "/" and n("linux", "/home//x/") == "/home/x"
    for bad in ("Users", "\\\\srv\\share", "C:\\..", "C:\\a?b", "x" * 1100):
        with pytest.raises(rf.PathError):
            n("windows", bad)
    with pytest.raises(rf.PathError):
        n("linux", "home")
    assert rf.parent("windows", "C:\\Users\\x") == "C:\\Users"
    assert rf.parent("windows", "C:\\Users") == "C:\\" and rf.parent("windows", "C:\\") == ""
    assert rf.parent("windows", "") is None
    assert rf.parent("linux", "/home/x") == "/home" and rf.parent("linux", "/home") == "/"
    assert rf.parent("linux", "/") is None
    assert rf.join("windows", "", "C:") == "C:\\" and rf.join("windows", "C:\\", "a") == "C:\\a"
    assert rf.join("linux", "/", "home") == "/home"
    assert rf.to_agent("windows", "C:\\Users\\x") == "C:/Users/x" and rf.to_agent("windows", "C:\\") == "C:/"
    assert rf.check_name("windows", "  Report.xlsx ", new=True) == "Report.xlsx"
    for bad in ("a/b", "a\\b", "..", "lpt1.txt", "end.", 'q"', "x" * 256):
        with pytest.raises(rf.PathError):
            rf.check_name("windows", bad, new=True)
    assert rf.check_name("windows", "odd name. ", new=False) == "odd name. "  # an existing name is used as it is
    assert rf.content_disposition('a"b.txt') == "attachment; filename=\"a_b.txt\"; filename*=UTF-8''a%22b.txt"


def test_quick_folder_matching() -> None:
    def folder(name: str, day: int) -> RemoteFileEntry:
        return RemoteFileEntry(name=name, kind="folder", modified=utcnow() - timedelta(days=day))

    profiles = [folder("Public", 0), folder("sujeet.OFFICE", 2), folder("pankaj", 1), folder("old", 50)]
    got = rf.match_profiles(profiles, [("SUJEET", True), ("ravi", False), ("pankaj", False)])
    assert got == [("SUJEET", "sujeet.OFFICE", True), ("pankaj", "pankaj", False)]
    # Nobody known: the most recently used real profiles.
    assert rf.match_profiles(profiles, []) == [
        ("pankaj", "pankaj", False),
        ("sujeet.OFFICE", "sujeet.OFFICE", False),
        ("old", "old", False),
    ]
