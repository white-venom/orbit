"""Orbit's file explorer over MeshCentral's relay (app/mesh/files.py) against the fake MeshCentral, which checks the
relay cookie like MeshCentral 1.2.6 and plays the agent's side of the files protocol on an in-memory PC
(tests/mesh_fake_server.py): the share and cookie, listing, folders, uploads (escaping, acks), downloads (blocks,
acks, stop), consent, an offline PC, a removed share, and that the cookie never reaches the log."""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from mesh_fake_server import PC1, PC2, FakeMeshCentral
from test_mesh_client import KEY, client_for

from app.mesh.client import MeshClient, read_login_cookie
from app.mesh.files import FilesError, RelayFiles, relay_cookie

GUEST = "Orbit: Asha Rao"


@pytest.fixture
def mc() -> Iterator[FakeMeshCentral]:
    with FakeMeshCentral(KEY) as server:
        yield server
        # Closing a session removes its share in the background: let that finish before the server stops.
        wait_for(lambda: not server.shares)
        time.sleep(0.1)


def client(tmp_path: Path, mc: FakeMeshCentral) -> MeshClient:
    c = client_for(tmp_path, mc)
    c.files_connect_timeout = 3
    c.files_consent_timeout = 3
    return c


def open_pc1(c: MeshClient, consent: Any = "notify") -> RelayFiles:
    return c.open_files(PC1, consent=consent, minutes=30, guest_name=GUEST)


def wait_for(check: Any, seconds: float = 3.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.05)
    return bool(check())


def test_relay_cookie_has_the_sharing_page_shape() -> None:
    end = datetime(2026, 10, 5, 12, 0, tzinfo=UTC)
    cookie = relay_cookie(
        KEY,
        user_id="user//orbitadmin",
        node_id=PC1,
        share_id="abc123",
        consent_flags=4,
        guest_name=GUEST,
        expires_at=end,
        now=1_790_000_000,
    )
    assert "+" not in cookie and "/" not in cookie
    assert read_login_cookie(KEY, cookie) == {
        "userid": "user//orbitadmin",
        "domainid": "",
        "nid": PC1,
        "p": 4,
        "gn": GUEST,
        "cf": 4,
        "r": 8,
        "pid": "abc123",
        "expire": int(end.timestamp() * 1000),
        "time": 1_790_000_000,
    }


def test_open_lists_and_closes(tmp_path: Path, mc: FakeMeshCentral) -> None:
    c = client(tmp_path, mc)
    ch = open_pc1(c)
    try:
        share = next(m for m in mc.received if m.get("action") == "createDeviceShareLink")
        assert share["p"] == 4 and share["consent"] == 0x04 and share["guestname"] == GUEST and share["expire"] == 30
        cookie = mc.relay_cookies[-1]
        assert cookie["nid"] == PC1 and cookie["pid"] == ch.share_id and cookie["cf"] == 4 and cookie["gn"] == GUEST
        assert mc.relay_received[0] == "5"  # files protocol after MeshCentral's "c"
        drives = ch.ls("")
        assert drives is not None
        assert [(d.name, d.kind) for d in drives] == [("C:", "drive"), ("D:", "drive")]
        assert drives[0].size and drives[0].free is not None
        users = ch.ls("C:/Users")
        assert users is not None and {"orbit.user", "Administrator"} <= {e.name for e in users}
        docs = ch.ls("C:/Users/orbit.user/Documents")
        assert docs is not None
        letter = next(e for e in docs if e.name == "Letter.docx")
        assert letter.kind == "file" and letter.size == len(b"PK\x03\x04 demo document") and letter.modified
        assert ch.ls("C:/Nope") is None  # missing: the agent sends dir null
        # The agent's ping got Orbit's pong.
        assert wait_for(lambda: {"ctrlChannel": "102938", "type": "pong"} in mc.relay_received)
        assert ch.alive()
    finally:
        ch.close()
    assert not ch.alive()
    assert wait_for(lambda: not mc.shares)  # closing removes the share


def test_folders_rename_and_delete(tmp_path: Path, mc: FakeMeshCentral) -> None:
    ch = open_pc1(client(tmp_path, mc))
    try:
        desk = "C:/Users/orbit.user/Desktop"
        ch.mkdir(f"{desk}/Project files")
        names = {e.name: e for e in ch.ls(desk) or []}
        assert names["Project files"].kind == "folder"
        ch.rename(desk, "Project files", "Projects 2026")
        assert {e.name for e in ch.ls(desk) or []} >= {"Projects 2026"}
        ch.mkdir(f"{desk}/Projects 2026/inner")
        ch.delete(desk, ["Projects 2026"], True)
        ch.delete(desk, ["Orbit notes.txt"], False)
        assert {e.name for e in ch.ls(desk) or []} == {"Daily report.xlsx"}
        sent = [m for m in mc.relay_received if isinstance(m, dict) and m.get("action") in ("mkdir", "rename", "rm")]
        assert sent[1] == {
            "action": "rename",
            "reqid": sent[1]["reqid"],
            "path": desk,
            "oldname": "Project files",
            "newname": "Projects 2026",
        }
        assert [m.get("rec") for m in sent if m["action"] == "rm"] == [True, False]
    finally:
        ch.close()


def test_upload_escapes_and_acks(tmp_path: Path, mc: FakeMeshCentral) -> None:
    ch = open_pc1(client(tmp_path, mc))
    try:
        # Pieces start with "{" and 0x00 at the 64 KiB frame edges: each must get one escaping 0x00.
        data = b"{" + os.urandom(65535) + b"\x00" + os.urandom(65535) + b"tail" * 1000 + os.urandom(1_200_000)
        up = ch.upload("C:/Users/orbit.user/Downloads", "big.bin", len(data))
        up.write(data[:100_000])
        up.write(data[100_000:])
        up.finish()
        stored = mc.file_systems[PC1].read("C:/Users/orbit.user/Downloads/big.bin")
        assert stored == data
        start = next(m for m in mc.relay_received if isinstance(m, dict) and m.get("action") == "upload")
        assert start["name"] == "big.bin" and start["size"] == len(data)
        assert any(isinstance(m, dict) and m.get("action") == "uploaddone" for m in mc.relay_received)
        # An empty file is fine too.
        empty = ch.upload("C:/Users/orbit.user/Downloads", "empty.txt", 0)
        empty.finish()
        assert mc.file_systems[PC1].read("C:/Users/orbit.user/Downloads/empty.txt") == b""
    finally:
        ch.close()


def test_upload_cancel_and_refusal(tmp_path: Path, mc: FakeMeshCentral) -> None:
    ch = open_pc1(client(tmp_path, mc))
    try:
        up = ch.upload("C:/Users/orbit.user/Downloads", "half.bin", 1000)
        up.write(b"x" * 500)
        up.cancel()
        assert mc.file_systems[PC1].read("C:/Users/orbit.user/Downloads/half.bin") is None  # the PC deleted it
        with pytest.raises(FilesError) as refused:
            ch.upload("C:/Windows", "evil.dll", 10)
        assert refused.value.code == "access_denied"
        ok = ch.upload("C:/Users/orbit.user/Downloads", "after.txt", 2)  # the transfer slot was given back
        ok.write(b"ok")
        ok.finish()
    finally:
        ch.close()


@pytest.mark.parametrize("size", [0, 100, 16380, 16380 * 3, 250_000])
def test_download_blocks(tmp_path: Path, mc: FakeMeshCentral, size: int) -> None:
    ch = open_pc1(client(tmp_path, mc))
    try:
        data = os.urandom(size)
        # The fake PC's file system is made when the relay socket joins, which can be just after open_files returns.
        assert wait_for(lambda: PC1 in mc.file_systems)
        fs = mc.file_systems[PC1]
        node = fs.open_write("C:/Users/orbit.user/Downloads", "d.bin")
        assert node is not None
        node.data = bytearray(data)
        stream = ch.download("C:/Users/orbit.user/Downloads/d.bin")
        assert b"".join(stream.chunks()) == data
        start = next(m for m in mc.relay_received if isinstance(m, dict) and m.get("sub") == "start")
        assert start["path"] == "C:/Users/orbit.user/Downloads/d.bin"
    finally:
        ch.close()


def test_download_refusal_stop_and_busy(tmp_path: Path, mc: FakeMeshCentral) -> None:
    ch = open_pc1(client(tmp_path, mc))
    try:
        with pytest.raises(FilesError) as missing:
            ch.download("C:/Users/orbit.user/Downloads/none.bin")
        assert missing.value.code == "access_denied"
        assert wait_for(lambda: PC1 in mc.file_systems)  # made when the relay socket joins
        node = mc.file_systems[PC1].open_write("C:/Users/orbit.user/Downloads", "long.bin")
        assert node is not None
        node.data = bytearray(os.urandom(500_000))
        stream = ch.download("C:/Users/orbit.user/Downloads/long.bin")
        with pytest.raises(FilesError) as busy:
            ch.upload("C:/Users/orbit.user/Downloads", "x.txt", 1)
        assert busy.value.code == "busy"
        chunks = stream.chunks()
        assert len(next(chunks)) == 16380
        chunks.close()  # the browser went away: Orbit tells the PC to stop
        assert wait_for(lambda: any(isinstance(m, dict) and m.get("sub") == "stop" for m in mc.relay_received))
        again = ch.download("C:/Users/orbit.user/Downloads/long.bin")
        assert b"".join(again.chunks()) == bytes(node.data)
    finally:
        ch.close()


def test_consent_prompt_allowed(tmp_path: Path, mc: FakeMeshCentral) -> None:
    mc.files_consent[PC1] = "allow"
    ch = open_pc1(client(tmp_path, mc), consent="prompt")
    try:
        share = next(m for m in mc.received if m.get("action") == "createDeviceShareLink")
        assert share["consent"] == 0x20  # the files Allow prompt
        assert ch.ls("") is not None  # waited for Allow
    finally:
        ch.close()


@pytest.mark.parametrize("answer", ["deny", "wait"])
def test_consent_refused_or_unanswered(tmp_path: Path, mc: FakeMeshCentral, answer: str) -> None:
    mc.files_consent[PC1] = answer
    c = client(tmp_path, mc)
    c.files_consent_timeout = 1
    ch = open_pc1(c, consent="prompt")
    try:
        with pytest.raises(FilesError) as refused:
            ch.ls("")
        assert refused.value.code == "consent_denied"
    finally:
        ch.close()


def test_offline_pc_and_removed_share(tmp_path: Path, mc: FakeMeshCentral) -> None:
    c = client(tmp_path, mc)
    with pytest.raises(FilesError) as offline:
        c.open_files(PC2, consent="notify", minutes=30, guest_name=GUEST)
    assert offline.value.code == "offline"
    assert wait_for(lambda: not mc.shares)  # the share made for it is removed again

    ch = open_pc1(c)
    assert ch.share_id
    c.remove_share(PC1, ch.share_id)  # "End now" elsewhere: MeshCentral closes the relay
    assert wait_for(lambda: not ch.alive())
    with pytest.raises(FilesError) as ended:
        ch.ls("")
    assert ended.value.code == "ended"
    ch.close()


def test_a_cookie_for_a_missing_share_is_refused(mc: FakeMeshCentral) -> None:
    cookie = relay_cookie(
        KEY,
        user_id="user//orbitadmin",
        node_id=PC1,
        share_id="no-such-share",
        consent_flags=0,
        guest_name=GUEST,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    url = mc.url.replace("http", "ws") + f"/meshrelay.ashx?browser=1&p=5&id=t1&auth={cookie}"
    ch = RelayFiles(url, share_id=None, expires_at=datetime.now(UTC), connect_timeout=2, secret=cookie)
    with pytest.raises(FilesError) as refused:
        ch.connect()
    assert refused.value.code == "offline"
    assert mc.relay_refused == ["share"]


def test_the_relay_cookie_is_never_logged(
    tmp_path: Path, mc: FakeMeshCentral, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    c = client(tmp_path, mc)
    ch = open_pc1(c)
    try:
        assert ch.ls("C:/Users") is not None
        secret = ch._secret
        assert secret and secret not in caplog.text
    finally:
        ch.close()
    with pytest.raises(FilesError):
        c.open_files(PC2, consent="none", minutes=5, guest_name=GUEST)
    assert "auth=" not in caplog.text  # no request line with a cookie in it, for the offline PC either


def test_the_api_through_the_real_client(tmp_path: Path, mc: FakeMeshCentral, admin: Any) -> None:
    """routers/files.py -> MeshClient -> the relay of the fake MeshCentral: open, list, upload, download, delete."""
    from control_helpers import audit_rows, dev_id, step_up
    from sqlalchemy import select

    from app.bootstrap import DEV_ADMIN_PASSWORD
    from app.mesh import FakeMesh, MeshNodeInfo
    from app.mesh.sync import sync_nodes
    from app.models import Device

    device = dev_id(admin, "HO-R1-PC01")
    with admin.app.state.sessionmaker() as db:
        d = db.scalar(select(Device).where(Device.id == device))
        assert d is not None
        d.mesh_node_id = PC1
        db.commit()
        listed = FakeMesh()
        listed.nodes[PC1] = MeshNodeInfo(node_id=PC1, name="HO-R1-PC01", online=True)
        sync_nodes(db, listed)
    admin.app.state.mesh = client(tmp_path, mc)
    step_up(admin, DEV_ADMIN_PASSWORD)
    r = admin.post(f"/api/devices/{device}/files/sessions")
    assert r.status_code == 201, r.text
    s = r.json()
    assert [x["path"] for x in s["drives"]] == ["C:\\", "D:\\"]
    assert s["places"] and s["places"][0]["home"].startswith("C:\\Users\\")
    b = f"/api/devices/{device}/files/sessions/{s['session_id']}"
    down = "C:\\Users\\orbit.user\\Downloads"
    assert "statement.pdf" in [e["name"] for e in admin.get(f"{b}/list", params={"path": down}).json()["entries"]]
    data = os.urandom(300_000)
    headers = {"Content-Type": "application/octet-stream"}
    r = admin.post(f"{b}/upload", params={"path": down, "name": "via relay.bin"}, content=data, headers=headers)
    assert r.status_code == 201, r.text
    assert mc.file_systems[PC1].read("C:/Users/orbit.user/Downloads/via relay.bin") == data
    got = admin.get(f"{b}/download", params={"path": down + "\\via relay.bin"})
    assert got.status_code == 200 and got.content == data
    r = admin.post(f"{b}/delete", json={"path": down, "names": ["via relay.bin"]})
    assert r.json() == {"deleted": ["via relay.bin"], "failed": [], "missing": []}
    assert [x["result"] for x in audit_rows(admin, "files.upload")] == ["ok"]
    assert admin.delete(b).status_code == 204
    assert wait_for(lambda: not mc.shares)


def test_folders_through_the_real_client(tmp_path: Path, mc: FakeMeshCentral, admin: Any) -> None:
    """A .zip of a folder (one download after another through one tunnel) and a folder upload over the relay."""
    import io
    import zipfile

    from control_helpers import audit_rows, dev_id, step_up
    from sqlalchemy import select

    from app.bootstrap import DEV_ADMIN_PASSWORD
    from app.mesh import FakeMesh, MeshNodeInfo
    from app.mesh.sync import sync_nodes
    from app.models import Device

    device = dev_id(admin, "HO-R1-PC01")
    with admin.app.state.sessionmaker() as db:
        d = db.scalar(select(Device).where(Device.id == device))
        assert d is not None
        d.mesh_node_id = PC1
        db.commit()
        listed = FakeMesh()
        listed.nodes[PC1] = MeshNodeInfo(node_id=PC1, name="HO-R1-PC01", online=True)
        sync_nodes(db, listed)
    admin.app.state.mesh = client(tmp_path, mc)
    step_up(admin, DEV_ADMIN_PASSWORD)
    s = admin.post(f"/api/devices/{device}/files/sessions").json()
    b = f"/api/devices/{device}/files/sessions/{s['session_id']}"
    fs = mc.file_systems[PC1]
    big = fs.open_write("C:/Users/orbit.user/Downloads", "big.bin")
    assert big is not None
    big.data = bytearray(os.urandom(100_000))  # several blocks, then the next file in the same tunnel
    plan = admin.post(f"{b}/zips", json={"path": "C:\\Users\\orbit.user", "names": ["Downloads"]}).json()
    got = admin.get(f"{b}/zips/{plan['zip_id']}/download")
    assert got.status_code == 200
    z = zipfile.ZipFile(io.BytesIO(got.content))
    assert z.testzip() is None
    for name in ("big.bin", "statement.pdf", "photo.jpg", "tools.zip", "setup.exe"):
        assert z.read(f"Downloads/{name}") == fs.read(f"C:/Users/orbit.user/Downloads/{name}"), name
    assert admin.get(f"{b}/zips/{plan['zip_id']}").json()["state"] == "done"

    desk = "C:\\Users\\orbit.user\\Desktop"
    tree = {"path": desk, "folders": ["Up/empty"], "files": [{"path": "Up/sub/a.bin", "size": 70_000}]}
    up = admin.post(f"{b}/folder-uploads", json=tree).json()
    assert up["folders_created"] == 3
    data = os.urandom(70_000)
    r = admin.post(
        f"{b}/upload",
        params={"path": desk + "\\Up\\sub", "name": "a.bin", "batch": up["upload_id"]},
        content=data,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert r.status_code == 201, r.text
    assert fs.read("C:/Users/orbit.user/Desktop/Up/sub/a.bin") == data
    assert admin.post(f"{b}/folder-uploads/{up['upload_id']}/finish", json={}).json()["uploaded"] == 1
    assert [x["result"] for x in audit_rows(admin, "files.upload_folder")] == ["ok"]
    assert admin.delete(b).status_code == 204
    assert wait_for(lambda: not mc.shares)
