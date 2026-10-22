"""Remote sessions (req 7, 16) with the fake MeshCentral: the device page's MeshCentral link status, rights (view
only vs full control, enforced on the server), guard rails and audit, ending a session early, the remote settings
and the MeshCentral status for super admins."""

from __future__ import annotations

from typing import Any

import pytest
from conftest import STAFF_PASSWORD, branch_id, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.bootstrap import DEV_ADMIN_PASSWORD
from app.mesh import DisabledMesh, FakeMesh, MeshNodeInfo
from app.mesh.sync import run_sync, sync_nodes
from app.models import AuditLog, Device


def dev(c: TestClient, hostname: str) -> Device:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.scalar(select(Device).where(Device.hostname == hostname, Device.state != "retired"))
        assert d is not None, hostname
        db.expunge(d)
        return d


def audit(c: TestClient, action: str) -> list[dict[str, Any]]:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        rows = db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)).all()
        return [{"username": r.username, "target_id": r.target_id, **r.detail} for r in rows]


def step_up(c: TestClient, password: str) -> None:
    assert c.post("/api/auth/step-up", json={"password": password}).status_code == 200


def use_mesh(c: TestClient, online: dict[str, bool]) -> FakeMesh:
    """A fake MeshCentral that lists every linked device (online unless `online` says otherwise), synced."""
    app = c.app
    mesh = FakeMesh()
    app.state.mesh = mesh  # type: ignore[attr-defined]
    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        for d in db.scalars(select(Device).where(Device.mesh_node_id.is_not(None))):
            node = str(d.mesh_node_id)
            mesh.nodes[node] = MeshNodeInfo(node_id=node, name=d.hostname, online=online.get(d.hostname, True))
        sync_nodes(db, mesh)
    return mesh


def br1_staff(c: TestClient, name: str, rights: list[str]) -> TestClient:
    s = staff_client(c, name, ["devices.view", *rights], {"all": False, "branch_ids": [branch_id(c, "BR1")]})
    step_up(s, STAFF_PASSWORD)
    return s


# ---- the device page's link status --------------------------------------------------------------------------------


def test_demo_devices_have_demo_mesh_ids(admin: TestClient) -> None:
    d = dev(admin, "HO-R1-PC01")
    assert d.mesh_node_id == f"node//demo-{d.id}"
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        agentless = db.scalars(select(Device).where(Device.discovered_by != "agent")).all()
        assert agentless and all(x.mesh_node_id is None for x in agentless)


def test_mesh_link_reasons(admin: TestClient) -> None:
    pc = dev(admin, "HO-R1-PC01")
    body = admin.get(f"/api/devices/{pc.id}").json()["remote"]
    assert body["mesh_node_id"] == pc.mesh_node_id
    assert body["mesh"] == {
        "linked": True,
        "node_seen": False,
        "online": None,
        "reason": "MeshCentral hasn't seen this PC yet",
        "checking": False,
    }

    use_mesh(admin, {"HO-R1-PC01": False})
    mesh = admin.get(f"/api/devices/{pc.id}").json()["remote"]["mesh"]
    assert mesh == {
        "linked": True,
        "node_seen": True,
        "online": False,
        "reason": "The PC is off, or its MeshCentral agent isn't connected",
        "checking": False,
    }
    rdp = dev(admin, "HO-SR-RDP01")
    assert admin.get(f"/api/devices/{rdp.id}").json()["remote"]["mesh"] == {
        "linked": True,
        "node_seen": True,
        "online": True,
        "reason": None,
        "checking": False,
    }

    switch = dev(admin, "HO-SR-SW01")
    assert "only for PCs and servers" in admin.get(f"/api/devices/{switch.id}").json()["remote"]["mesh"]["reason"]
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        agentless = db.scalar(select(Device).where(Device.discovered_by == "rdp", Device.state == "approved"))
        assert agentless is not None
        agentless_id = agentless.id
        old = db.get(Device, pc.id)
        assert old is not None
        old.mesh_node_id, old.agent_version = None, "0.1.0"
        db.commit()
    assert "No Orbit agent" in admin.get(f"/api/devices/{agentless_id}").json()["remote"]["mesh"]["reason"]
    reason = admin.get(f"/api/devices/{pc.id}").json()["remote"]["mesh"]["reason"]
    assert reason == "This PC's Orbit agent is older than 0.2.1: update it to link remote control"
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        new = db.get(Device, pc.id)
        assert new is not None
        new.agent_version = "0.2.1"
        db.commit()
    reason = admin.get(f"/api/devices/{pc.id}").json()["remote"]["mesh"]["reason"]
    assert "hasn't reported a MeshCentral id yet" in reason


# ---- starting a session -------------------------------------------------------------------------------------------


def test_admin_starts_a_session_after_step_up(admin: TestClient) -> None:
    mesh = use_mesh(admin, {})
    pc = dev(admin, "HO-R1-PC01")
    r = admin.post(f"/api/devices/{pc.id}/remote", json={"kinds": ["desktop"], "view_only": False})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    assert mesh.calls_of("share_link") == []
    step_up(admin, DEV_ADMIN_PASSWORD)

    r = admin.post(f"/api/devices/{pc.id}/remote", json={"kinds": ["files", "desktop"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["url"].startswith("https://mesh.orbit:8443/sharing?c=demo-")
    assert body["consent"] == "notify" and body["kinds"] == ["desktop", "files"] and body["minutes"] == 60
    assert body["share_id"] and body["expires_at"].endswith("Z") and body["view_only"] is False
    call = mesh.calls_of("share_link")[-1]
    assert call.node_ids == [pc.mesh_node_id]
    assert call.args == {
        "kinds": ["desktop", "files"],
        "view_only": False,
        "consent": "notify",
        "minutes": 60,
        "guest_name": "Orbit: Super Admin",  # what the person at the PC sees
    }
    entry = audit(admin, "remote.session")[-1]
    assert entry["result"] == "ok" and entry["target"] == {"id": pc.id, "name": "HO-R1-PC01"}
    assert (entry["kinds"], entry["consent"], entry["share_id"]) == (["desktop", "files"], "notify", body["share_id"])
    assert body["url"] not in str(entry)  # the link itself is never stored

    # A rack RDP server: nobody sits at it, no notice by default.
    rdp = dev(admin, "HO-SR-RDP01")
    r = admin.post(f"/api/devices/{rdp.id}/remote", json={"kinds": ["terminal"]})
    assert r.status_code == 200 and r.json()["consent"] == "none"


def test_view_only_right_gets_only_a_view_only_desktop(admin: TestClient) -> None:
    mesh = use_mesh(admin, {})
    pc = dev(admin, "BR1-R1-PC01")
    viewer = br1_staff(admin, "viewer1", ["remote.view"])
    ok = viewer.post(f"/api/devices/{pc.id}/remote", json={"kinds": ["desktop"], "view_only": True})
    assert ok.status_code == 200 and ok.json()["view_only"] is True
    assert mesh.calls_of("share_link")[-1].args["view_only"] is True
    assert mesh.calls_of("share_link")[-1].args["guest_name"] == "Orbit: Viewer1"
    for kinds, view_only in ((["desktop"], False), (["terminal"], False), (["files"], False)):
        r = viewer.post(f"/api/devices/{pc.id}/remote", json={"kinds": kinds, "view_only": view_only})
        assert r.status_code == 403 and r.json()["detail"] == "Missing permission: remote.control"
    assert len(mesh.calls_of("share_link")) == 1
    refused = [e for e in audit(admin, "remote.session") if e["result"] == "refused"]
    assert refused and refused[-1]["reason"] == "missing_permission:remote.control"
    # View only goes with the desktop alone; each part once.
    r = viewer.post(f"/api/devices/{pc.id}/remote", json={"kinds": ["terminal"], "view_only": True})
    assert r.status_code == 422
    assert viewer.post(f"/api/devices/{pc.id}/remote", json={"kinds": []}).status_code == 422
    assert viewer.post(f"/api/devices/{pc.id}/remote", json={"kinds": ["desktop", "desktop"]}).status_code == 422

    nobody = br1_staff(admin, "noremote1", [])
    r = nobody.post(f"/api/devices/{pc.id}/remote", json={"kinds": ["desktop"], "view_only": True})
    assert r.status_code == 403 and r.json()["detail"] == "Missing permission: remote.view"

    controller = br1_staff(admin, "controller1", ["remote.control"])
    for body in ({"kinds": ["desktop"], "view_only": True}, {"kinds": ["desktop", "terminal", "files"]}):
        assert controller.post(f"/api/devices/{pc.id}/remote", json=body).status_code == 200
    # Outside the manage scope: a head office PC is not even visible.
    ho = dev(admin, "HO-R1-PC01")
    assert controller.post(f"/api/devices/{ho.id}/remote", json={"kinds": ["desktop"]}).status_code == 404


def test_no_link_offline_and_meshcentral_errors(admin: TestClient) -> None:
    step_up(admin, DEV_ADMIN_PASSWORD)
    mesh = use_mesh(admin, {"HO-R1-PC02": False})
    off = dev(admin, "HO-R1-PC02")
    r = admin.post(f"/api/devices/{off.id}/remote", json={"kinds": ["desktop"]})
    assert r.status_code == 409 and r.json()["code"] == "device_offline"
    assert audit(admin, "remote.session")[-1]["reason"] == "offline"

    switch = dev(admin, "HO-SR-SW01")
    r = admin.post(f"/api/devices/{switch.id}/remote", json={"kinds": ["desktop"]})
    assert r.status_code == 409 and r.json()["code"] == "no_mesh_link"
    assert "only for PCs and servers" in r.json()["detail"]

    pc = dev(admin, "HO-R1-PC03")
    mesh.fail_nodes.add(str(pc.mesh_node_id))
    r = admin.post(f"/api/devices/{pc.id}/remote", json={"kinds": ["desktop"]})
    assert r.status_code == 502 and r.json()["code"] == "mesh_error"
    assert audit(admin, "remote.session")[-1]["result"] == "failed"

    admin.app.state.mesh = DisabledMesh()  # type: ignore[attr-defined]
    r = admin.post(f"/api/devices/{dev(admin, 'HO-R1-PC04').id}/remote", json={"kinds": ["desktop"]})
    assert (
        r.status_code == 503 and r.json()["code"] == "mesh_unavailable" and "ORBIT_MESH_TOKEN_KEY" in r.json()["detail"]
    )


# ---- ending a session early ---------------------------------------------------------------------------------------


def test_end_a_session_early(admin: TestClient) -> None:
    mesh = use_mesh(admin, {})
    pc = dev(admin, "BR1-R1-PC01")
    viewer = br1_staff(admin, "viewer2", ["remote.view"])
    share = viewer.post(f"/api/devices/{pc.id}/remote", json={"kinds": ["desktop"], "view_only": True}).json()
    sid = share["share_id"]

    other = br1_staff(admin, "controller2", ["remote.control"])
    r = other.delete(f"/api/devices/{pc.id}/remote/{sid}")
    assert r.status_code == 404  # staff end only their own sessions
    assert audit(admin, "remote.session_end")[-1]["reason"] == "not_your_session"
    assert viewer.delete(f"/api/devices/{pc.id}/remote/bad%20id").status_code == 422

    assert viewer.delete(f"/api/devices/{pc.id}/remote/{sid}").status_code == 204
    assert mesh.calls_of("remove_share")[-1].args == {"share_id": sid}
    ended = audit(admin, "remote.session_end")[-1]
    assert ended["result"] == "ok" and ended["share_id"] == sid

    # A super admin can end anyone's session.
    sid2 = other.post(f"/api/devices/{pc.id}/remote", json={"kinds": ["terminal"]}).json()["share_id"]
    step_up(admin, DEV_ADMIN_PASSWORD)
    assert admin.delete(f"/api/devices/{pc.id}/remote/{sid2}").status_code == 204


# ---- settings and status ------------------------------------------------------------------------------------------


def test_remote_settings(admin: TestClient) -> None:
    staff = br1_staff(admin, "staffset", ["remote.control"])
    assert staff.get("/api/remote/settings").status_code == 403
    assert staff.patch("/api/remote/settings", json={"session_minutes": 30}).status_code == 403

    got = admin.get("/api/remote/settings").json()
    assert got["consent"] == {
        "pc": "notify",
        "rdp_client": "notify",
        "shared_pc": "notify",
        "server": "none",
        "rdp_server": "none",
        "rdp_session": "notify",
        "default": "notify",
    }
    assert (got["session_minutes"], got["min_minutes"], got["max_minutes"]) == (60, 5, 480)

    r = admin.patch("/api/remote/settings", json={"session_minutes": 30})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(admin, DEV_ADMIN_PASSWORD)
    r = admin.patch("/api/remote/settings", json={"consent": {"pc": "prompt"}, "session_minutes": 30})
    assert r.status_code == 200
    assert r.json()["consent"]["pc"] == "prompt" and r.json()["consent"]["server"] == "none"
    assert r.json()["session_minutes"] == 30
    entry = audit(admin, "remote.settings")[-1]
    assert entry["consent"] == {"pc": {"from": "notify", "to": "prompt"}}
    assert entry["session_minutes"] == {"from": 60, "to": 30}
    for bad in ({"consent": {"printer": "none"}}, {"consent": {"pc": "maybe"}}, {"session_minutes": 2}):
        assert admin.patch("/api/remote/settings", json=bad).status_code == 422

    use_mesh(admin, {})
    pc = dev(admin, "HO-R1-PC01")
    body = admin.post(f"/api/devices/{pc.id}/remote", json={"kinds": ["desktop"]}).json()
    assert (body["consent"], body["minutes"]) == ("prompt", 30)


def test_mesh_status(admin: TestClient) -> None:
    staff = br1_staff(admin, "staffstatus", ["remote.control"])
    assert staff.get("/api/mesh/status").status_code == 403
    run_sync(admin.app.state.sessionmaker, admin.app.state.mesh)  # type: ignore[attr-defined]
    st = admin.get("/api/mesh/status").json()
    assert st["configured"] and st["reachable"] and st["demo"] is True
    assert st["nodes"] > 50 and st["devices_linked"] > 50 and st["last_sync_at"] and st["last_sync_error"] is None
    admin.app.state.mesh = DisabledMesh()  # type: ignore[attr-defined]
    st = admin.get("/api/mesh/status").json()
    assert (st["configured"], st["reachable"]) == (False, False) and "ORBIT_MESH_TOKEN_KEY" in st["message"]


@pytest.mark.parametrize("path", ["/api/devices/1/remote"])
def test_remote_needs_a_session(client: TestClient, path: str) -> None:
    assert client.post(path, json={"kinds": ["desktop"]}).status_code == 401
