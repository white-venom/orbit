"""T7, remote control's link to MeshCentral: the state and its plain reasons (app/remote_link.py), what the remote /
files / job errors say when MeshCentral answers "Invalid node id", the safe automatic re-link (device_identity
auto_relink), the Devices filter "Remote control broken", the Alerts rule pc.remote_link, and "Repair remote control"
(app/mesh_repair.py: the request, the updater's check-in, the signed installer files, the PC's result)."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import STAFF_PASSWORD, branch_id, db_url_for, login, make_settings, staff_client
from control_helpers import dev_id, link_devices, run_jobs, step_up
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_identity_conflict import World, approve, events, the_device

from app import alerts as al
from app import mesh_repair as mr
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.db import Base, make_engine, make_sessionmaker
from app.device_identity import auto_relink, relink_after_repairs, relink_reason
from app.main import create_app
from app.mesh import FakeMesh, MeshNodeInfo
from app.mesh.sync import run_sync
from app.models import (
    AgentUpdateStatus,
    Alert,
    AppSetting,
    AuditLog,
    ControlJobTarget,
    Device,
    DeviceIdentityClaim,
    Event,
    MeshNode,
)
from app.pc_inventory import mesh_agent
from app.remote_link import MeshView, link_state, mesh_id_hash, unknown_node_message
from app.setup import identity_hash
from app.timeutil import utcnow

# The same sample as agent/tests/Test-MeshAgentStatus.ps1: a 48-byte group id, its MeshCentral id and the hash the PC
# sends for "MeshID=0x<hex>" in its .msh.
SAMPLE_MESH = "mesh//AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8gISIjJCUmJygpKissLS4v"
SAMPLE_HASH = "68781a3a5497be50"
NODE = "node//" + "A" * 43
NEW = "node//" + "B" * 43
ANCHOR = "node//" + "Z" * 43
SECRET = "ab" * 32
AUTH = {"Authorization": f"Orbit-Agent {SECRET}"}


def report(**over: Any) -> dict[str, Any]:
    """An agent 0.3.3 mesh_agent report of a healthy MeshCentral agent, cleaned like the Zabbix sync does."""
    raw = {
        "service": "running",
        "start_type": "auto",
        "exe": True,
        "msh": True,
        "server_host": "mesh.orbit",
        "server_port": 8443,
        "mesh_name": "Orbit",
        "mesh_id_hash": SAMPLE_HASH,
        "checked_host": "mesh.orbit",
        "checked_port": 8443,
        "reachable": True,
        "connect_ms": 12,
        "defender": None,
        "defender_log": "ok",
        "checked_at": "2026-10-13T09:00:00Z",
        **over,
    }
    return mesh_agent(raw)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Session]:
    engine = make_engine(db_url_for(tmp_path, "link.db"))
    Base.metadata.create_all(engine)
    session = make_sessionmaker(engine)()
    yield session
    session.close()
    engine.dispose()


def pc(db: Session, **over: Any) -> Device:
    values: dict[str, Any] = {
        "device_key": "KEY-T7-1",
        "serial": "KEY-T7-1",
        "hostname": "DESKTOP-IM6BU2R",
        "type": "pc",
        "state": "approved",
        "discovered_by": "agent",
        "mesh_node_id": NODE,
        "agent_version": "0.3.3",
        "last_online_state": "online",
        "primary_ip": "192.168.5.20",
        "ips": [{"interface": "Ethernet", "ip": "192.168.5.20"}],
        **over,
    }
    d = Device(**values)
    db.add(d)
    db.commit()
    return d


def node(db: Session, node_id: str, *, online: bool = True, listed: bool = True, **over: Any) -> MeshNode:
    now = utcnow()
    row = MeshNode(
        node_id=node_id,
        name="x",
        mesh_id=over.pop("mesh_id", SAMPLE_MESH),
        online=online,
        updated_at=now if listed else now - timedelta(hours=2),
        **over,
    )
    db.add(row)
    db.commit()
    return row


def fresh_list(db: Session) -> None:
    """MeshCentral's list was read just now (another node, listed and online)."""
    node(db, ANCHOR)


# ---- the state and its reasons --------------------------------------------------------------------------------------


def test_mesh_id_hash_matches_the_agent() -> None:
    assert mesh_id_hash(SAMPLE_MESH) == SAMPLE_HASH
    assert mesh_id_hash(None) is None and mesh_id_hash("mesh//!!") is None and mesh_id_hash("mesh//") is None


def test_ok_offline_and_a_stale_list(db: Session) -> None:
    d = pc(db, hardware={"mesh_agent": report()})
    node(db, NODE)
    link = link_state(db, d)
    assert (link.state, link.broken, link.reason, link.antivirus) == ("ok", False, None, "no")
    assert link.report is not None and link.report.server_ours and link.report.group_ours and not link.can_repair

    row = db.scalar(select(MeshNode).where(MeshNode.node_id == NODE))
    assert row is not None
    row.online = False
    db.commit()
    link = link_state(db, d)
    assert (link.state, link.broken) == ("offline", True)
    assert link.reason and link.reason.startswith("The PC is on, but its MeshCentral agent isn't connected.")
    assert "reaches mesh.orbit:8443" in link.reason and link.can_repair

    d.last_online_state = "offline"  # the PC is off: nothing to judge
    db.commit()
    link = link_state(db, d)
    assert (link.state, link.broken) == ("offline", False)

    # MeshCentral's list is two hours old: Orbit never calls a node unknown then.
    other = pc(db, device_key="KEY-T7-2", serial="KEY-T7-2", hostname="PC-STALE", mesh_node_id=NEW)
    for row in db.scalars(select(MeshNode)):
        row.updated_at = utcnow() - timedelta(hours=2)
    db.commit()
    link = link_state(db, other)
    assert (link.state, link.broken) == ("offline", False) and "hasn't been read recently" in (link.reason or "")


def test_unknown_node_reasons(db: Session) -> None:
    fresh_list(db)
    # An agent older than 0.3.3 (no report): judged from MeshCentral's list alone.
    d = pc(db, agent_version="0.3.2")
    link = link_state(db, d)
    assert (link.state, link.broken, link.antivirus) == ("unknown_node", True, "unknown")
    assert "MeshCentral doesn't know this PC's MeshCentral agent" in (link.reason or "")
    assert "an antivirus blocked it" in (link.reason or "") and "0.3.3" in (link.reason or "")
    assert not link.can_repair and "needs Orbit agent 0.3.3 or newer" in (link.repair_blocker or "")
    assert "it has 0.3.2" in (link.repair_blocker or "")

    # Agent 0.3.3 that can't reach the server, then one that can.
    d.agent_version = "0.3.3"
    d.hardware = {"mesh_agent": report(reachable=False)}
    db.commit()
    link = link_state(db, d)
    assert link.state == "unknown_node" and link.antivirus == "no"
    assert "can't reach mesh.orbit:8443" in (link.reason or "")
    assert (link.fix or "").startswith("Fix the network path first (TCP 8443") and link.can_repair
    d.hardware = {"mesh_agent": report()}
    db.commit()
    link = link_state(db, d)
    assert "reaches mesh.orbit:8443, so the agent itself doesn't connect" in (link.reason or "")
    assert "Repair remote control" in (link.fix or "")

    # The PC now reports another id that MeshCentral knows (an open identity alert): say so.
    node(db, NEW)
    db.add(DeviceIdentityClaim(device_id=d.id, kind="mesh_node", claim_key=NEW, mesh_node_id=NEW, status="open"))
    db.commit()
    link = link_state(db, d)
    assert (
        "accept it in the identity alert" in (link.reason or "")
        and link.fix == "Accept the new link in the identity alert."
    )


def test_antivirus_and_agent_problems(db: Session) -> None:
    fresh_list(db)
    d = pc(db, security={"antivirus": {"name": "Quick Heal", "enabled": True, "up_to_date": True}})
    hit = {"threat": "HackTool:Win64/Meshagent!MSR", "at": "2026-10-10T08:00:00Z", "action": "Quarantine"}
    cases: list[tuple[dict[str, Any], str, str, str]] = [
        (report(defender=hit), "blocked", "yes", "Microsoft Defender flagged the MeshCentral agent"),
        (report(exe=False), "blocked", "likely", "an antivirus (Quick Heal) most likely removed it"),
        (report(service="missing", exe=False, msh=False), "no_mesh_agent", "no", "not installed on this PC"),
        (report(server_host="rmm.example.com"), "other_server", "no", "belongs to another server (rmm.example.com)"),
        (report(mesh_id_hash="0123456789abcdef", mesh_name="Helpdesk"), "other_server", "no", "(Helpdesk)"),
        (report(service="stopped", start_type="disabled"), "blocked", "no", "is stopped and set to Disabled"),
    ]
    for rep, state, av, text in cases:
        d.hardware = {"mesh_agent": rep}
        db.commit()
        link = link_state(db, d)
        assert (link.state, link.antivirus, link.broken) == (state, av, True), (state, link)
        assert text in (link.reason or ""), link.reason
        assert link.fix
    assert "HackTool:Win64/Meshagent!MSR, 2026-10-10: Quarantine" in (
        link_state(db, _with(db, d, report(defender=hit))).reason or ""
    )
    # Another tool's agent is never replaced by Orbit's repair; Orbit's own server in another group is.
    other = link_state(db, _with(db, d, report(server_host="rmm.example.com")))
    assert not other.can_repair and "another server" in (other.repair_blocker or "")
    group = link_state(db, _with(db, d, report(mesh_id_hash="0123456789abcdef")))
    assert group.can_repair and group.repair_blocker is None


def _with(db: Session, d: Device, rep: dict[str, Any]) -> Device:
    d.hardware = {"mesh_agent": rep}
    db.commit()
    return d


def test_no_node_id_and_devices_it_never_applies_to(db: Session) -> None:
    fresh_list(db)
    old = pc(db, mesh_node_id=None, agent_version="0.1.0")
    assert (link_state(db, old).state, link_state(db, old).broken) == ("not_reported", False)
    old.agent_version = "0.2.4"
    db.commit()
    link = link_state(db, old)
    assert (link.state, link.broken) == ("no_mesh_agent", True)
    assert "reports no MeshCentral agent" in (link.reason or "")
    old.hardware = {"mesh_agent": report()}  # it runs, but its id comes with the next hourly report
    db.commit()
    link = link_state(db, old)
    assert (link.state, link.broken) == ("not_reported", False)
    assert "hasn't reached Orbit yet" in (link.reason or "")
    switch = pc(db, device_key="SW", serial="SW", hostname="SW1", type="switch", mesh_node_id=None)
    scan = pc(db, device_key="SCAN-1", serial="SCAN-1", hostname="PC-SCAN", discovered_by="scan", mesh_node_id=None)
    for d in (switch, scan):
        link = link_state(db, d)
        assert (link.applies, link.broken, link.can_repair) == (False, False, False)


def test_unknown_node_message_never_shows_meshcentral_words(db: Session) -> None:
    fresh_list(db)
    d = pc(db)
    text = unknown_node_message(db, d)
    assert text.startswith("MeshCentral doesn't know this PC's MeshCentral agent") and "Invalid" not in text
    node(db, NODE)  # still listed in Orbit, but MeshCentral just refused it: deleted there since the last sync
    assert "deleted there" in unknown_node_message(db, d)


# ---- the safe automatic re-link -------------------------------------------------------------------------------------


def test_relink_when_the_stored_node_is_unknown(db: Session) -> None:
    fresh_list(db)
    d = pc(db)
    node(db, NEW)
    claim = DeviceIdentityClaim(device_id=d.id, kind="mesh_node", claim_key=NEW, mesh_node_id=NEW, status="open")
    db.add(claim)
    db.commit()
    assert relink_reason(db, d, NEW) == "unknown"
    assert auto_relink(db, d, NEW, "Zabbix host DESKTOP-IM6BU2R")
    db.commit()
    assert d.mesh_node_id == NEW and claim.status == "accepted" and claim.resolved_by == "Orbit (automatic)"
    [ev] = db.scalars(select(Event).where(Event.kind == "mesh_relinked")).all()
    assert ev.title.startswith("Remote control re-linked: DESKTOP-IM6BU2R uses its new MeshCentral agent")
    [entry] = db.scalars(select(AuditLog).where(AuditLog.action == "device.mesh_relink")).all()
    assert entry.username == "Orbit (automatic)" and entry.user_id is None
    assert entry.detail["from_mesh_node_id"] == NODE and entry.detail["to_mesh_node_id"] == NEW
    assert entry.detail["reason"] == "unknown"


def test_no_relink_in_every_other_case(db: Session) -> None:
    fresh_list(db)
    d = pc(db)
    assert relink_reason(db, d, NEW) is None  # the new node is not listed by MeshCentral
    node(db, NEW)
    assert not auto_relink(db, d, NEW, "x", copied=True)  # a copied PC: the admin decides
    owner = pc(db, device_key="KEY-OTHER", serial="KEY-OTHER", hostname="OTHER-PC", mesh_node_id=NEW)
    assert relink_reason(db, d, NEW) is None  # another device has it
    owner.state = "retired"
    db.commit()
    db.add(DeviceIdentityClaim(device_id=d.id, kind="mesh_node", claim_key=NEW, mesh_node_id=NEW, status="ignored"))
    db.commit()
    assert relink_reason(db, d, NEW) is None  # the admin chose "keep" for this id before
    db.query(DeviceIdentityClaim).delete()
    db.commit()
    assert relink_reason(db, d, NEW) == "unknown"
    node(db, NODE)  # the stored node is known and online: never by itself
    assert relink_reason(db, d, NEW) is None
    for row in db.scalars(select(MeshNode)):
        row.updated_at = utcnow() - timedelta(hours=2)  # a stale list can't tell
    db.commit()
    assert relink_reason(db, d, NEW) is None
    assert d.mesh_node_id == NODE


def test_relink_when_the_old_node_is_long_offline(db: Session) -> None:
    fresh_list(db)
    d = pc(db)
    node(db, NODE, online=False, last_connect_at=utcnow() - timedelta(days=8))
    new = node(db, NEW, last_address="10.0.2.2")
    assert relink_reason(db, d, NEW) is None  # MeshCentral sees another address (the VirtualBox NAT)
    new.last_address = "192.168.5.20"
    db.commit()
    assert relink_reason(db, d, NEW) == "replaced"
    old = db.scalar(select(MeshNode).where(MeshNode.node_id == NODE))
    assert old is not None
    old.last_connect_at = utcnow() - timedelta(days=2)
    db.commit()
    assert relink_reason(db, d, NEW) is None


def test_zabbix_sync_relinks_only_through_the_device_own_host(db: Session) -> None:
    w = World()
    w.add("A", "DESKTOP-IM6BU2R", mesh=NODE)
    w.sync(db)
    d = the_device(db)
    approve(db, d)
    fresh_list(db)
    node(db, NEW)
    third = "node//" + "C" * 43
    node(db, third)
    # A second host with this device's key and a node MeshCentral knows: a claim, never a link (D1).
    w.add("B", "EVIL-PC", ip="192.168.5.66", mesh=third)
    w.sync(db)
    assert the_device(db).mesh_node_id == NODE
    del w.hosts["B"]
    # The device's own host reports a new node MeshCentral lists, while the stored one is unknown: re-linked.
    w.hosts["A"]["mesh"] = NEW
    w.sync(db)
    assert the_device(db).mesh_node_id == NEW
    assert events(db, "mesh_relinked") and not events(db, "mesh_link_changed")
    # Now the stored node is known and online: another id waits for the admin as before.
    w.hosts["A"]["mesh"] = third
    w.sync(db)
    assert the_device(db).mesh_node_id == NEW and len(events(db, "mesh_link_changed")) == 1


def test_inventory_keeps_the_mesh_agent_report(db: Session) -> None:
    from test_zabbix import INVENTORY, item

    from app.providers.zabbix import map_inventory

    inv = {
        **INVENTORY,
        "mesh_agent": {**report(), "server_host": "MESH.Orbit", "extra": "dropped", "mesh_id_hash": "x"},
    }
    hw = map_inventory({"orbit.inventory": item("1", "orbit.inventory", inv)})["hardware"]
    assert hw["mesh_agent"]["server_host"] == "mesh.orbit" and hw["mesh_agent"]["mesh_id_hash"] is None
    assert "extra" not in hw["mesh_agent"]
    hw = map_inventory({"orbit.inventory": item("1", "orbit.inventory", {**INVENTORY, "mesh_agent": None})})["hardware"]
    assert "mesh_agent" not in hw  # null: not reported


def test_mesh_sync_links_a_repaired_agent_at_once(db: Session) -> None:
    d = pc(db)
    db.add(AppSetting(key=f"{mr.KEY_PREFIX}{d.id}", value={"id": "0" * 16, "status": "done", "node_id": NEW}))
    db.commit()
    fake = FakeMesh()
    fake.nodes[NEW] = MeshNodeInfo(node_id=NEW, name="DESKTOP-IM6BU2R", mesh_id=SAMPLE_MESH, online=True)
    factory = make_sessionmaker(db.get_bind())  # type: ignore[arg-type]
    run_sync(factory, fake)
    db.expire_all()
    assert db.get(Device, d.id).mesh_node_id == NEW  # type: ignore[union-attr]
    assert relink_after_repairs(db, MeshView.load(db)) == 0  # done once


# ---- the app: device page, Devices filter, errors, alerts -----------------------------------------------------------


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


def test_device_page_filter_and_error_texts(admin: TestClient) -> None:
    mesh = link_devices(admin, ["HO-R1-PC01", "HO-R1-PC02", "HO-R1-PC03"])
    broken = unlist(admin, "HO-R1-PC02", mesh)
    ok = dev_id(admin, "HO-R1-PC01")
    link = admin.get(f"/api/devices/{broken}").json()["remote_link"]
    assert (link["state"], link["broken"], link["applies"]) == ("unknown_node", True, True)
    assert link["reason"].startswith("MeshCentral doesn't know this PC's MeshCentral agent")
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


def test_remote_link_alert_after_an_hour(admin: TestClient) -> None:
    mesh = link_devices(admin, ["HO-R1-PC01", "HO-R1-PC03"])
    broken = unlist(admin, "HO-R1-PC01", mesh)
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        for a in db.scalars(select(Alert)):
            db.delete(a)
        db.commit()
        now = utcnow()
        al.sync_status(db, now)
        db.commit()
        key = f"remote_link:{broken}"
        assert db.scalar(select(Alert).where(Alert.key == key)) is None  # not before an hour
        al.sync_status(db, now + timedelta(minutes=61))
        db.commit()
        a = db.scalars(select(Alert).where(Alert.key == key)).one()
        assert a.rule == "pc.remote_link" and a.status == "open" and a.title == "Remote control broken on HO-R1-PC01"
        assert (a.summary or "").startswith("MeshCentral doesn't know") and a.detail["state"] == "unknown_node"
        # Fixed (MeshCentral knows the node again): resolved by itself.
        d = db.get(Device, broken)
        assert d is not None
        mesh.unknown_nodes.clear()
        mesh.nodes[str(d.mesh_node_id)] = MeshNodeInfo(node_id=str(d.mesh_node_id), name="x", online=True)
        from app.mesh.sync import sync_nodes

        sync_nodes(db, mesh)
        al.sync_status(db, now + timedelta(minutes=62))
        db.commit()
        db.refresh(a)
        assert a.status == "resolved" and a.resolve_reason == "Remote control works again"


# ---- Repair remote control -------------------------------------------------------------------------------------------


def signed_installer(folder: Path, version: str = "0.3.3") -> bytes:
    """An installer zip with the MeshCentral agent, and its release files (the backend checks names, size and hash;
    the PC checks the signature)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("agent/VERSION", version)
        z.writestr("agent/installer/bin/meshagent64-Orbit.exe", b"MZ" + b"\0" * 64)
    data = buf.getvalue()
    name = f"Orbit-Agent-Installer-{version}.zip"
    (folder / name).write_bytes(data)
    release = {
        "format": 1,
        "kind": "release",
        "product": "orbit-agent",
        "version": version,
        "update": {"manifest_sha256": "0" * 64},
        "installer": {"filename": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()},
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


def broken_pc(c: TestClient, hostname: str = "HO-R1-PC01", version: str = "0.3.3", checked_in: bool = True) -> Device:
    """A PC whose MeshCentral node MeshCentral doesn't know, with an agent that can repair and an updater identity."""
    mesh = link_devices(c, ["HO-R1-PC03"])
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.scalar(select(Device).where(Device.hostname == hostname))
        assert d is not None
        d.agent_version, d.mesh_node_id, d.last_online_state = version, NODE, "online"
        row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == d.id))
        if row is None:
            row = AgentUpdateStatus(device_id=d.id, checks=0)
            db.add(row)
        row.secret_hash = identity_hash(SECRET)
        row.reported_version = version
        row.last_check_at = utcnow() if checked_in else None
        db.commit()
        db.expunge(d)
    assert mesh
    return d


def check_in(c: TestClient, d: Device, version: str = "0.3.3") -> dict[str, Any]:
    r = c.get("/api/agent/update-check", params={"device_key": d.device_key, "version": version}, headers=AUTH)
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


def test_repair_end_to_end(repair: TestClient) -> None:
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

    # An updater older than 0.3.3 is never offered it; a 0.3.3 one gets it once and the request becomes "sent".
    assert check_in(c, d, "0.3.2")["mesh_repair"] is None
    offer = check_in(c, d)["mesh_repair"]
    assert offer["version"] == "0.3.3" and len(offer["id"]) == 16
    assert offer["package_url"] == "/api/agent/mesh-repair/files/0.3.3/installer.zip"
    assert c.get(f"/api/devices/{d.id}").json()["remote_link"]["repair"]["status"] == "sent"

    # The files: only for this device's updater, only for the repair's version.
    params = {"device_key": d.device_key}
    got = c.get(offer["package_url"], params=params, headers=AUTH)
    assert got.status_code == 200 and got.content == zip_bytes
    assert c.get(offer["release_url"], params=params, headers=AUTH).json()["installer"]["size"] == len(zip_bytes)
    assert c.get(offer["release_signature_url"], params=params, headers=AUTH).status_code == 200
    assert c.get(offer["package_url"], params=params).status_code == 401
    wrong = {"Authorization": "Orbit-Agent " + "cd" * 32}
    assert c.get(offer["package_url"], params=params, headers=wrong).status_code == 403
    assert c.get("/api/agent/mesh-repair/files/0.3.2/installer.zip", params=params, headers=AUTH).status_code == 404
    assert c.get("/api/agent/mesh-repair/files/0.3.3/other.exe", params=params, headers=AUTH).status_code == 404

    # The PC's result.
    body = {
        "device_key": d.device_key,
        "id": offer["id"],
        "status": "done",
        "detail": "Mesh Agent running",
        "node_id": NEW,
    }
    assert c.post("/api/agent/mesh-repair", json={**body, "id": "f" * 16}, headers=AUTH).status_code == 404
    assert c.post("/api/agent/mesh-repair", json=body, headers=AUTH).status_code == 204
    repaired = c.get(f"/api/devices/{d.id}").json()["remote_link"]["repair"]
    assert repaired["status"] == "done" and repaired["detail"] == "Mesh Agent running" and repaired["finished_at"]
    assert c.get(offer["package_url"], params=params, headers=AUTH).status_code == 404  # nothing open any more
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert db.scalar(select(Event.title).where(Event.kind == "mesh_repair")) == (
            "Remote control repaired on HO-R1-PC01: its MeshCentral agent was reinstalled"
        )
        actions = [a.action for a in db.scalars(select(AuditLog).where(AuditLog.target_id == d.id))]
        assert "remote.repair" in actions and "remote.repair_result" in actions
        assert mr.get(db, d.id)["node_id"] == NEW  # type: ignore[index]


def test_repair_refusals(repair: TestClient) -> None:
    c = repair
    step_up(c, DEV_ADMIN_PASSWORD)
    d = broken_pc(c)
    r = c.post(f"/api/devices/{d.id}/remote-link/repair")
    assert r.status_code == 409 and r.json()["code"] == "no_signed_installer"
    signed_installer(c.app.state.installer_folder)  # type: ignore[attr-defined]

    old = broken_pc(c, "HO-R1-PC02", version="0.3.2")
    r = c.post(f"/api/devices/{old.id}/remote-link/repair")
    assert r.status_code == 409 and r.json()["code"] == "cannot_repair" and "0.3.3" in r.json()["detail"]
    silent = broken_pc(c, "HO-R1-PC04", checked_in=False)
    r = c.post(f"/api/devices/{silent.id}/remote-link/repair")
    assert r.status_code == 409 and r.json()["code"] == "no_update_channel"
    fine = dev_id(c, "HO-R1-PC03")  # linked and online
    r = c.post(f"/api/devices/{fine}/remote-link/repair")
    assert r.status_code == 409 and r.json()["code"] == "nothing_to_repair"

    # Rights: devices.manage and remote.control.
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
    assert both.post(f"/api/devices/{target.id}/remote-link/repair").status_code == 200
