"""T7 at the app level: the device page's remote_link and the Devices filter, what remote / files / job errors say when
MeshCentral answers "Invalid node id", the updater's check-in (capability, vouched node id, an automatic re-link), and
"Repair remote control" end to end (rights, scope, rate limits, the signed release files for the device's own updater
only, the outside entrance, late results, Trading PCs in market hours, "Replace anyway")."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import STAFF_PASSWORD, branch_id, login, make_settings, staff_client
from control_helpers import dev_id, link_devices, run_jobs, step_up
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_remote_link import report

from app.bootstrap import DEV_ADMIN_PASSWORD
from app.main import create_app
from app.mesh import FakeMesh
from app.models import AgentUpdateStatus, AuditLog, ControlJobTarget, Device, Event, MeshNode
from app.setup import identity_hash
from app.timeutil import utcnow

NODE = "node//" + "A" * 43
NEW = "node//" + "B" * 43
SECRET = "ab" * 32
AUTH = {"Authorization": f"Orbit-Agent {SECRET}"}
OTHER_SECRET = "cd" * 32
EXE = b"MZ" + b"\x07" * 64


def unlist(c: TestClient, hostname: str, mesh: FakeMesh) -> int:
    """MeshCentral never knew this device's node (it answers "Invalid node id" for it), like DESKTOP-IM6BU2R."""
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.scalar(select(Device).where(Device.hostname == hostname, Device.state != "retired"))
        assert d is not None and d.mesh_node_id
        mesh.nodes.pop(str(d.mesh_node_id), None)
        mesh.unknown_nodes.add(str(d.mesh_node_id))
        db.query(MeshNode).filter(MeshNode.node_id == d.mesh_node_id).delete()
        db.commit()
        return d.id


# ---- device page, filter, error texts -------------------------------------------------------------------------------


def test_device_page_filter_and_error_texts(admin: TestClient) -> None:
    mesh = link_devices(admin, ["HO-R1-PC01", "HO-R1-PC02", "HO-R1-PC03"])
    broken = unlist(admin, "HO-R1-PC02", mesh)
    ok = dev_id(admin, "HO-R1-PC01")
    link = admin.get(f"/api/devices/{broken}").json()["remote_link"]
    assert (link["state"], link["broken"], link["applies"]) == ("unknown_node", True, True)
    assert link["reason"].startswith("MeshCentral doesn't know this PC's MeshCentral agent")
    assert link["antivirus"] == "unknown" and link["antivirus_note"].startswith("Not known")
    assert admin.get(f"/api/devices/{ok}").json()["remote_link"]["state"] == "ok"
    ids = [x["id"] for x in admin.get("/api/devices", params={"remote": "broken", "limit": 500}).json()["items"]]
    assert broken in ids and ok not in ids
    assert admin.get("/api/devices", params={"remote": "fine"}).status_code == 422

    step_up(admin, DEV_ADMIN_PASSWORD)
    r = admin.post(f"/api/devices/{broken}/remote", json={"kinds": ["desktop"]})
    assert r.status_code == 502 and r.json()["code"] == "mesh_error"
    assert r.json()["detail"].startswith("MeshCentral doesn't know this PC's MeshCentral agent")
    assert "Invalid node id" not in r.json()["detail"] and "Repair remote control" in r.json()["detail"]
    r = admin.post(f"/api/devices/{broken}/files/sessions")
    assert r.status_code == 502 and r.json()["detail"].startswith("MeshCentral doesn't know")
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        rows = db.scalars(select(AuditLog).where(AuditLog.target_id == broken, AuditLog.action == "remote.session"))
        assert [e.detail.get("reason") for e in rows][-1] == "unknown_node"


def test_job_errors_and_waiting_reasons(admin: TestClient) -> None:
    from test_scripts import new_script

    mesh = link_devices(admin, ["HO-R1-PC01", "HO-R1-PC02"])
    gone = unlist(admin, "HO-R1-PC02", mesh)
    listed = dev_id(admin, "HO-R1-PC01")
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        node_id = str(db.get(Device, listed).mesh_node_id)  # type: ignore[union-attr]
    mesh.unknown_nodes.add(node_id)  # listed in Orbit, but MeshCentral refuses it now
    s = new_script(admin)
    step_up(admin, DEV_ADMIN_PASSWORD)
    r = admin.post(f"/api/scripts/{s['id']}/run", json={"device_ids": [listed, gone]})
    assert r.status_code == 201, r.text
    run_jobs(admin)
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        rows = db.scalars(select(ControlJobTarget).where(ControlJobTarget.job_id == r.json()["id"]))
        targets = {t.device_id: t for t in rows}
        assert targets[listed].status == "failed" and "Invalid" not in (targets[listed].reason or "")
        assert "deleted there" in (targets[listed].reason or "")
        assert targets[gone].status == "waiting"
        assert (targets[gone].reason or "").startswith("Waiting: MeshCentral doesn't know this PC's MeshCentral agent")


# ---- Repair remote control -------------------------------------------------------------------------------------------


def signed_installer(folder: Path, version: str = "0.3.3", name_exe: bool = True) -> bytes:
    """An installer zip with the MeshCentral agent, and its release files. With name_exe, release.json names the
    agent program (path, size, SHA-256), as New-OrbitRelease.ps1 does now. The backend checks names, size and hash;
    the PC checks the signature."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("agent/VERSION", version)
        z.writestr("agent/installer/bin/meshagent64-Orbit.exe", EXE)
        z.writestr("agent/installer/bin/orbit-zabbix.psk", "00" * 32)
    data = buf.getvalue()
    name = f"Orbit-Agent-Installer-{version}.zip"
    (folder / name).write_bytes(data)
    installer: dict[str, Any] = {"filename": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    if name_exe:
        installer["meshagent"] = {
            "path": "agent/installer/bin/meshagent64-Orbit.exe",
            "size": len(EXE),
            "sha256": hashlib.sha256(EXE).hexdigest(),
        }
    release = {
        "format": 1,
        "kind": "release",
        "product": "orbit-agent",
        "version": version,
        "update": {"manifest_sha256": "0" * 64},
        "installer": installer,
    }
    (folder / f"Orbit-Agent-Installer-{version}.release.json").write_text(json.dumps(release))
    (folder / f"Orbit-Agent-Installer-{version}.release.sig").write_text('{"alg": "RSA-PKCS1-SHA256", "sig": "AA=="}')
    return data


@pytest.fixture
def repair(tmp_path: Path) -> Iterator[TestClient]:
    folder = tmp_path / "installers"
    folder.mkdir()
    settings = make_settings(tmp_path, agent_installer_dir=str(folder), agent_releases_dir=str(tmp_path / "releases"))
    with TestClient(create_app(settings), base_url="http://testserver") as c:
        assert login(c).status_code == 200
        c.app.state.installer_folder = folder  # type: ignore[attr-defined]
        yield c


def broken_pc(
    c: TestClient,
    hostname: str = "HO-R1-PC01",
    caps: str | None = "mesh_repair",
    checked_in: bool = True,
    secret: str = SECRET,
    rep: dict[str, Any] | None = None,
) -> Device:
    """A PC whose MeshCentral node MeshCentral doesn't know, with an updater identity (and its capabilities)."""
    link_devices(c, ["HO-R1-PC03"])
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.scalar(select(Device).where(Device.hostname == hostname))
        assert d is not None
        d.agent_version, d.last_online_state = "0.3.3", "online"
        d.mesh_node_id = NODE if hostname == "HO-R1-PC01" else f"node//{hostname.replace('-', '')[:10]}{'Q' * 33}"
        if rep is not None:
            d.hardware = {**(d.hardware or {}), "mesh_agent": rep}
        row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == d.id))
        if row is None:
            row = AgentUpdateStatus(device_id=d.id, checks=0)
            db.add(row)
        row.secret_hash = identity_hash(secret)
        row.reported_version = "0.3.3"
        row.caps = caps
        row.last_check_at = utcnow() if checked_in else None
        db.commit()
        db.expunge(d)
    return d


def check_in(c: TestClient, d: Device, caps: str | None = "mesh_repair", **extra: str) -> dict[str, Any]:
    params = {"device_key": d.device_key, "version": "0.3.3", **({"caps": caps} if caps else {}), **extra}
    r = c.get("/api/agent/update-check", params=params, headers=AUTH)
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


def test_repair_end_to_end_with_the_agent_program_alone(repair: TestClient) -> None:
    c = repair
    zip_bytes = signed_installer(c.app.state.installer_folder)  # type: ignore[attr-defined]
    d = broken_pc(c)
    link = c.get(f"/api/devices/{d.id}").json()["remote_link"]
    assert link["state"] == "unknown_node" and link["can_repair"] and link["repair"] is None

    r = c.post(f"/api/devices/{d.id}/remote-link/repair")
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(c, DEV_ADMIN_PASSWORD)
    r = c.post(f"/api/devices/{d.id}/remote-link/repair")
    assert r.status_code == 200, r.text
    assert r.json()["repair"]["status"] == "requested" and r.json()["repair"]["requested_by"] == "admin"
    again = c.post(f"/api/devices/{d.id}/remote-link/repair")
    assert again.status_code == 409 and again.json()["code"] == "repair_pending"

    # An updater that doesn't declare the capability is never offered it; one that does gets it, and it is "sent".
    assert check_in(c, d, caps=None)["mesh_repair"] is None
    offer = check_in(c, d)["mesh_repair"]
    assert (offer["version"], offer["package"], offer["replace_unknown"]) == ("0.3.3", "exe", False)
    assert offer["package_url"] == "/api/agent/mesh-repair/files/0.3.3/meshagent.exe"
    assert c.get(f"/api/devices/{d.id}").json()["remote_link"]["repair"]["status"] == "sent"

    # The files: only for this device's updater, only for the repair's version; the zip is not served at all.
    params = {"device_key": d.device_key}
    got = c.get(offer["package_url"], params=params, headers=AUTH)
    assert got.status_code == 200 and got.content == EXE
    assert c.get(offer["release_url"], params=params, headers=AUTH).json()["installer"]["size"] == len(zip_bytes)
    assert c.get(offer["release_signature_url"], params=params, headers=AUTH).status_code == 200
    zip_url = "/api/agent/mesh-repair/files/0.3.3/installer.zip"
    assert c.get(zip_url, params=params, headers=AUTH).status_code == 404
    assert c.get(offer["package_url"], params=params).status_code == 401
    assert (
        c.get(offer["package_url"], params=params, headers={"Authorization": f"Orbit-Agent {OTHER_SECRET}"}).status_code
        == 403
    )
    assert c.get("/api/agent/mesh-repair/files/0.3.2/meshagent.exe", params=params, headers=AUTH).status_code == 404
    assert c.get("/api/agent/mesh-repair/files/0.3.3/other.exe", params=params, headers=AUTH).status_code == 404
    # Through the outside entrance (port 8444) the same rules apply, in their own rate buckets.
    outside = {**AUTH, "X-Orbit-Entrance": "outside"}
    assert c.get(offer["package_url"], params=params, headers=outside).content == EXE

    # The PC's result: vouches for its new node; a late or repeated result is ignored.
    body = {"device_key": d.device_key, "id": offer["id"], "status": "done", "detail": "Mesh Agent running"}
    body["node_id"] = NEW
    assert c.post("/api/agent/mesh-repair", json={**body, "id": "f" * 16}, headers=AUTH).status_code == 404
    assert c.post("/api/agent/mesh-repair", json=body, headers=AUTH).status_code == 204
    assert c.post("/api/agent/mesh-repair", json={**body, "status": "failed"}, headers=AUTH).status_code == 404
    repaired = c.get(f"/api/devices/{d.id}").json()["remote_link"]["repair"]
    assert repaired["status"] == "done" and repaired["detail"] == "Mesh Agent running" and repaired["finished_at"]
    assert c.get(offer["package_url"], params=params, headers=AUTH).status_code == 404  # nothing open any more
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert db.scalar(select(Event.title).where(Event.kind == "mesh_repair")) == (
            "Remote control repaired on HO-R1-PC01: its MeshCentral agent was reinstalled"
        )
        actions = [a.action for a in db.scalars(select(AuditLog).where(AuditLog.target_id == d.id))]
        assert "remote.repair" in actions and "remote.repair_result" in actions
        row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == d.id))
        assert row is not None and row.mesh_node_id == NEW  # vouched by the PC's identity


def test_older_releases_fall_back_to_the_zip(repair: TestClient) -> None:
    c = repair
    zip_bytes = signed_installer(c.app.state.installer_folder, name_exe=False)  # type: ignore[attr-defined]
    step_up(c, DEV_ADMIN_PASSWORD)
    d = broken_pc(c)
    assert c.post(f"/api/devices/{d.id}/remote-link/repair").status_code == 200
    offer = check_in(c, d)["mesh_repair"]
    assert offer["package"] == "zip" and offer["package_url"].endswith("/installer.zip")
    params = {"device_key": d.device_key}
    assert c.get(offer["package_url"], params=params, headers=AUTH).content == zip_bytes
    assert c.get("/api/agent/mesh-repair/files/0.3.3/meshagent.exe", params=params, headers=AUTH).status_code == 404


def test_another_device_identity_and_the_device_rate_bucket(repair: TestClient) -> None:
    c = repair
    signed_installer(c.app.state.installer_folder)  # type: ignore[attr-defined]
    step_up(c, DEV_ADMIN_PASSWORD)
    d = broken_pc(c)
    other = broken_pc(c, "HO-R1-PC02", secret=OTHER_SECRET)
    assert c.post(f"/api/devices/{d.id}/remote-link/repair").status_code == 200
    offer = check_in(c, d)["mesh_repair"]
    theirs = {"Authorization": f"Orbit-Agent {OTHER_SECRET}"}
    # PC02's valid identity asking for PC01's files: refused; with its own key: no repair open for it.
    assert c.get(offer["package_url"], params={"device_key": d.device_key}, headers=theirs).status_code == 403
    assert c.get(offer["package_url"], params={"device_key": other.device_key}, headers=theirs).status_code == 404
    # Unauthenticated tries never use up the PC's own budget (12 an hour).
    for _ in range(15):
        assert c.get(offer["package_url"], params={"device_key": d.device_key}, headers=theirs).status_code == 403
    assert c.get(offer["package_url"], params={"device_key": d.device_key}, headers=AUTH).status_code == 200


def test_refusals_rights_scope_and_the_user_limit(repair: TestClient) -> None:
    c = repair
    step_up(c, DEV_ADMIN_PASSWORD)
    d = broken_pc(c)
    r = c.post(f"/api/devices/{d.id}/remote-link/repair")
    assert r.status_code == 409 and r.json()["code"] == "no_signed_installer"
    signed_installer(c.app.state.installer_folder, version="0.3.2")  # type: ignore[attr-defined]
    r = c.post(f"/api/devices/{d.id}/remote-link/repair")  # older than the PC's agent: the updater would refuse it
    assert r.status_code == 409 and r.json()["code"] == "no_signed_installer" and "0.3.3" in r.json()["detail"]
    signed_installer(c.app.state.installer_folder)  # type: ignore[attr-defined]

    old = broken_pc(c, "HO-R1-PC02", caps=None)
    r = c.post(f"/api/devices/{old.id}/remote-link/repair")
    assert r.status_code == 409 and r.json()["code"] == "cannot_repair"
    assert "the next Orbit agent release" in r.json()["detail"]
    silent = broken_pc(c, "HO-R1-PC04", checked_in=False)
    r = c.post(f"/api/devices/{silent.id}/remote-link/repair")
    assert r.status_code == 409 and r.json()["code"] == "no_update_channel"

    # Rights: devices.manage and remote.control; and only inside the user's branches.
    br1 = {"all": False, "branch_ids": [branch_id(c, "BR1")]}
    target = broken_pc(c, "BR1-R1-PC01")
    for name, rights, missing in (
        ("viewer9", ["devices.view", "remote.control"], "devices.manage"),
        ("manager9", ["devices.view", "devices.manage"], "remote.control"),
    ):
        s = staff_client(c, name, rights, br1)
        step_up(s, STAFF_PASSWORD)
        r = s.post(f"/api/devices/{target.id}/remote-link/repair")
        assert r.status_code == 403 and r.json()["detail"] == f"Missing permission: {missing}"
    both = staff_client(c, "fixer9", ["devices.view", "devices.manage", "remote.control"], br1)
    step_up(both, STAFF_PASSWORD)
    assert both.post(f"/api/devices/{d.id}/remote-link/repair").status_code == 404  # head office: not their branch
    assert both.post(f"/api/devices/{target.id}/remote-link/repair").status_code == 200

    # The user limit: 10 requests an hour (refused ones count too).
    fine = dev_id(c, "HO-R1-PC03")  # linked and online: nothing to repair
    codes = [c.post(f"/api/devices/{fine}/remote-link/repair").status_code for _ in range(12)]
    assert codes.count(409) == 10 - 4 and codes[-1] == 429  # 4 requests above already counted


def test_trading_pc_waits_for_the_close(repair: TestClient, monkeypatch: Any) -> None:
    import app.power as power
    import app.windows_updates as wu

    c = repair
    signed_installer(c.app.state.installer_folder)  # type: ignore[attr-defined]
    step_up(c, DEV_ADMIN_PASSWORD)
    d = broken_pc(c)
    assert c.post(f"/api/devices/{d.id}/remote-link/repair").status_code == 200
    monkeypatch.setattr(wu, "open_now", lambda sessions, now: (["NSE"], "15:30"))
    monkeypatch.setattr(power, "on_trading_network", lambda device, index: True)
    assert check_in(c, d)["mesh_repair"] is None
    repair_out = c.get(f"/api/devices/{d.id}").json()["remote_link"]["repair"]
    assert (repair_out["status"], repair_out["waits_for_close"]) == ("requested", "15:30")
    monkeypatch.setattr(wu, "open_now", lambda sessions, now: None)
    assert check_in(c, d)["mesh_repair"] is not None


def test_replace_anyway_for_an_agent_orbit_cannot_identify(repair: TestClient) -> None:
    c = repair
    signed_installer(c.app.state.installer_folder)  # type: ignore[attr-defined]
    step_up(c, DEV_ADMIN_PASSWORD)
    d = broken_pc(c, rep=report(msh=False, server_host=None, mesh_id_hash=None))
    link = c.get(f"/api/devices/{d.id}").json()["remote_link"]
    assert (link["can_repair"], link["can_replace_unknown"]) == (False, True)
    r = c.post(f"/api/devices/{d.id}/remote-link/repair")
    assert r.status_code == 409 and ".msh" in r.json()["detail"]
    r = c.post(f"/api/devices/{d.id}/remote-link/repair", json={"replace_unknown": True})
    assert r.status_code == 200 and r.json()["repair"]["replace_unknown"] is True
    assert check_in(c, d)["mesh_repair"]["replace_unknown"] is True
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        entry = db.scalars(select(AuditLog).where(AuditLog.action == "remote.repair").order_by(AuditLog.id)).all()[-1]
        assert entry.detail["result"] == "ok" and entry.detail["replace_unknown"] is True


def test_check_in_vouches_for_the_node_and_relinks(repair: TestClient) -> None:
    c = repair
    d = broken_pc(c)
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        db.add(MeshNode(node_id=NEW, name="x", online=True, updated_at=db.scalar(select(MeshNode.updated_at))))
        db.commit()
    r = c.get(  # an id that isn't one is refused by the query rules
        "/api/agent/update-check",
        params={"device_key": d.device_key, "version": "0.3.3", "mesh_node": "not-a-node"},
        headers=AUTH,
    )
    assert r.status_code == 422
    check_in(c, d, mesh_node=NEW)
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert db.get(Device, d.id).mesh_node_id == NEW  # type: ignore[union-attr]
        assert db.scalar(select(Event.kind).where(Event.kind == "mesh_relinked")) == "mesh_relinked"


def test_check_in_keeps_the_zabbix_host_name_the_updater_sends(repair: TestClient) -> None:
    """O75 #4: an updater that sends its agent config's Hostname: kept for the unique-name move; cleared when absent."""
    c = repair
    d = broken_pc(c)
    check_in(c, d, caps="mesh_repair,zbx_unique", zbx_host="HO-R1-PC01-0a1b2c")
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == d.id))
        assert row is not None and row.zbx_host == "HO-R1-PC01-0a1b2c"
    params = {"device_key": d.device_key, "version": "0.3.3", "zbx_host": "bad name;"}
    assert c.get("/api/agent/update-check", params=params, headers=AUTH).status_code == 422
    check_in(c, d, caps="mesh_repair,zbx_unique")
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == d.id))
        assert row is not None and row.zbx_host is None
