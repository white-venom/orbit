"""T7, remote control's link to MeshCentral (unit level): the state, its plain reasons and the antivirus answer
(app/remote_link.py), the identity-bound automatic re-link (device_identity.auto_relink, also against a forged Zabbix
report through the device's own host), one node per device (migration 0028), and the Alerts rule pc.remote_link.
The app level (Devices filter, error texts, the repair) is in test_remote_link_api.py."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from conftest import db_url_for
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from test_identity_conflict import World, approve, events, the_device

from alembic import command
from app import alerts as al
from app import mesh_repair as mr
from app.db import BACKEND_DIR, Base, make_engine, make_sessionmaker
from app.device_identity import auto_relink, relink_reason, relink_vouched, take_node
from app.mesh import FakeMesh, MeshNodeInfo
from app.mesh.sync import run_sync
from app.models import AgentUpdateStatus, Alert, AppSetting, AuditLog, Device, DeviceIdentityClaim, Event, MeshNode
from app.pc_inventory import mesh_agent
from app.remote_link import link_state, mesh_id_hash, unknown_node_message
from app.timeutil import iso, utcnow

# The same sample as agent/tests/Test-MeshAgentStatus.ps1: a 48-byte group id, its MeshCentral id and the hash the PC
# sends for "MeshID=0x<hex>" in its .msh.
SAMPLE_MESH = "mesh//AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8gISIjJCUmJygpKissLS4v"
SAMPLE_HASH = "68781a3a5497be50"
NODE = "node//" + "A" * 43
NEW = "node//" + "B" * 43
THIRD = "node//" + "C" * 43
ANCHOR = "node//" + "Z" * 43


def report(**over: Any) -> dict[str, Any]:
    """A mesh_agent report of a healthy MeshCentral agent, cleaned like the Zabbix sync does."""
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
        "agent_version": "0.3.2",
        "last_online_state": "online",
        "primary_ip": "192.168.5.20",
        "ips": [{"interface": "Ethernet", "ip": "192.168.5.20"}],
        **over,
    }
    d = Device(**values)
    db.add(d)
    db.commit()
    return d


def updater(
    db: Session, d: Device, node: str | None = None, caps: str | None = "mesh_repair", age_min: int = 1
) -> None:
    """What the PC's updater said at its last check-in: its capabilities and the node id it vouches for."""
    row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == d.id))
    if row is None:
        row = AgentUpdateStatus(device_id=d.id, checks=1, secret_hash="0" * 64)
        db.add(row)
    row.caps = caps
    row.mesh_node_id = node
    row.mesh_node_at = utcnow() - timedelta(minutes=age_min) if node else None
    row.last_check_at = utcnow()
    db.commit()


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


def _with(db: Session, d: Device, rep: dict[str, Any]) -> Device:
    d.hardware = {"mesh_agent": rep}
    db.commit()
    return d


# ---- the state and its reasons ---------------------------------------------------------------------------------------


def test_checking_remote_control_right_after_start_up(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """O78: just after Orbit starts, a PC connected within a day shows "checking remote control…" (not broken), not
    "not connected"; after 10 minutes with a MeshCentral sync since start-up, the plain state again."""
    import app.remote as remote

    now = utcnow()
    d = pc(db)
    node(db, NODE, online=False, last_connect_at=now - timedelta(hours=1))
    monkeypatch.setattr(remote, "STARTED_AT", now - timedelta(minutes=2))
    link = link_state(db, d)
    assert link.checking is True and link.broken is False and "Checking remote control" in (link.reason or "")
    ml = remote.mesh_link(db, d)
    assert ml.checking is True and ml.online is False and "Checking" in (ml.reason or "")
    monkeypatch.setattr(remote, "STARTED_AT", now - timedelta(minutes=20))  # synced since (the node row is new)
    assert link_state(db, d).checking is False and remote.mesh_link(db, d).checking is False
    monkeypatch.setattr(remote, "STARTED_AT", None)  # tests and old callers: never "checking"
    assert link_state(db, d).broken is True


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
    assert "reaches mesh.orbit:8443" in link.reason
    assert link.antivirus_note == "No sign of it: Microsoft Defender has no detection of the MeshCentral agent."

    d.last_online_state = "offline"  # the PC is off: nothing to judge
    db.commit()
    assert (link_state(db, d).state, link_state(db, d).broken) == ("offline", False)

    # MeshCentral's list is two hours old: Orbit never calls a node unknown then.
    other = pc(db, device_key="KEY-T7-2", serial="KEY-T7-2", hostname="PC-STALE", mesh_node_id=NEW)
    for r in db.scalars(select(MeshNode)):
        r.updated_at = utcnow() - timedelta(hours=2)
    db.commit()
    link = link_state(db, other)
    assert (link.state, link.broken) == ("offline", False) and "hasn't been read recently" in (link.reason or "")


def test_unknown_node_reasons_and_the_repair_capability(db: Session) -> None:
    fresh_list(db)
    # An agent without the T7 code (no report, no capability): judged from MeshCentral's list alone.
    d = pc(db)
    link = link_state(db, d)
    assert (link.state, link.broken, link.antivirus) == ("unknown_node", True, "unknown")
    reason = link.reason or ""
    assert "MeshCentral doesn't know this PC's MeshCentral agent" in reason
    assert "an antivirus blocked it" in reason and "made for an older MeshCentral group or server" in reason
    assert "The next Orbit agent release reports which" in reason
    assert (
        link.antivirus_note
        == "Not known: this PC's Orbit agent doesn't report it yet (the next Orbit agent release does)."
    )
    assert not link.can_repair and link.repair_blocker == (
        "Repair needs the next Orbit agent release on this PC: its updater can't do it yet"
    )
    # The updater declares the capability (no version number involved): repair offered.
    updater(db, d, caps="mesh_repair")
    assert link_state(db, d).can_repair
    assert link_state(db, d).antivirus_note == "Not known: the PC's last report had no MeshCentral details."

    # With a report: the PC can't reach the server, then it can.
    _with(db, d, report(reachable=False))
    link = link_state(db, d)
    assert link.state == "unknown_node" and link.antivirus == "no"
    assert "can't reach mesh.orbit:8443" in (link.reason or "")
    assert (link.fix or "").startswith("Fix the network path first (TCP 8443") and link.can_repair
    _with(db, d, report())
    link = link_state(db, d)
    assert "reaches mesh.orbit:8443, so the agent itself doesn't connect" in (link.reason or "")
    assert "Repair remote control" in (link.fix or "")

    # The PC now reports another id that MeshCentral knows (an open identity alert): say so.
    node(db, NEW)
    db.add(DeviceIdentityClaim(device_id=d.id, kind="mesh_node", claim_key=NEW, mesh_node_id=NEW, status="open"))
    db.commit()
    link = link_state(db, d)
    assert "accept it in the identity alert" in (link.reason or "")
    assert link.fix == "Accept the new link in the identity alert."


def test_antivirus_answers(db: Session) -> None:
    fresh_list(db)
    d = pc(db)
    updater(db, d)
    hit = {"threat": "HackTool:Win64/Meshagent!MSR", "at": "2026-10-10T08:00:00Z", "action": "Quarantine"}
    cases: list[tuple[dict[str, Any], str, str, str, str]] = [
        (report(defender=hit), "blocked", "yes", "Microsoft Defender flagged the MeshCentral agent", "Yes: "),
        (report(exe=False), "blocked", "likely", "most likely removed it", "Probably: "),
        (report(service="missing", exe=False, msh=False), "no_mesh_agent", "no", "not installed on this PC", "No "),
        (report(server_host="rmm.example.com"), "other_server", "no", "another server (rmm.example.com)", "No: "),
        (report(mesh_id_hash="0123456789abcdef", mesh_name="Helpdesk"), "other_server", "no", "(Helpdesk)", "No: "),
        (report(service="stopped", start_type="disabled"), "blocked", "no", "is stopped and set to Disabled", "No "),
        (report(defender_log="denied"), "unknown_node", "unknown", "doesn't know", "Can't tell: Microsoft Defender"),
    ]
    for rep, state, av, text_, note in cases:
        link = link_state(db, _with(db, d, rep))
        assert (link.state, link.antivirus, link.broken) == (state, av, True), (state, link)
        assert text_ in (link.reason or ""), link.reason
        assert (link.antivirus_note or "").startswith(note), link.antivirus_note
        assert link.fix
    link = link_state(db, _with(db, d, report(defender=hit)))
    assert "HackTool:Win64/Meshagent!MSR, 2026-10-10: Quarantine" in (link.reason or "")
    # Another antivirus is the active one: Orbit can't read its log, so it says so (named), never "no".
    d.security = {"antivirus": {"name": "Quick Heal Total Security", "enabled": True, "up_to_date": True}}
    for rep in (report(service="stopped"), report(), report(service="missing", exe=False)):
        link = link_state(db, _with(db, d, rep))
        assert link.antivirus == "unknown"
        assert link.antivirus_note == (
            "Can't tell: Quick Heal Total Security is the active antivirus, and Orbit can't read its log."
        )
    link = link_state(db, _with(db, d, report(exe=False)))
    assert link.antivirus == "likely" and "(Quick Heal Total Security)" in (link.reason or "")
    # Another tool's agent is never replaced; Orbit's own server in another group is.
    other = link_state(db, _with(db, d, report(server_host="rmm.example.com")))
    assert not other.can_repair and "another server" in (other.repair_blocker or "")
    group = link_state(db, _with(db, d, report(mesh_id_hash="0123456789abcdef")))
    assert group.can_repair and group.repair_blocker is None
    # No readable .msh: only "Replace anyway".
    unknown = link_state(db, _with(db, d, report(msh=False, server_host=None, mesh_id_hash=None)))
    assert (unknown.can_repair, unknown.can_replace_unknown) == (False, True)
    assert "no readable settings file (.msh)" in (unknown.repair_blocker or "")


def test_on_purpose_and_linux_devices_are_not_broken(db: Session) -> None:
    fresh_list(db)
    skipped = pc(db, mesh_node_id=None, hardware={"mesh_agent": report(service="missing", exe=False, skipped=True)})
    link = link_state(db, skipped)
    assert (link.state, link.broken) == ("no_mesh_agent", False)
    assert "without the MeshCentral agent on purpose (-SkipMesh)" in (link.reason or "")
    linux = pc(db, device_key="KEY-LNX", serial="KEY-LNX", hostname="lnx-01", mesh_node_id=None, os={"family": "linux"})
    link = link_state(db, linux)
    assert (link.state, link.broken) == ("no_mesh_agent", False)
    assert link.antivirus_note == "Not checked on Linux devices."
    assert "Linux" in (link.reason or "")


def test_no_node_id_and_devices_it_never_applies_to(db: Session) -> None:
    fresh_list(db)
    old = pc(db, mesh_node_id=None, agent_version="0.1.0")
    assert (link_state(db, old).state, link_state(db, old).broken) == ("not_reported", False)
    old.agent_version = "0.2.4"
    db.commit()
    link = link_state(db, old)
    assert (link.state, link.broken) == ("no_mesh_agent", True)
    assert "reports no MeshCentral agent" in (link.reason or "")
    link = link_state(db, _with(db, old, report()))  # it runs, but its id comes with the next hourly report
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
    text_ = unknown_node_message(db, d)
    assert text_.startswith("MeshCentral doesn't know this PC's MeshCentral agent") and "Invalid" not in text_
    node(db, NODE)  # still listed in Orbit, but MeshCentral just refused it: deleted there since the last sync
    assert "deleted there" in unknown_node_message(db, d)


# ---- the identity-bound automatic re-link ----------------------------------------------------------------------------


def test_relink_only_on_a_node_the_updater_vouches_for(db: Session) -> None:
    fresh_list(db)
    d = pc(db)
    node(db, NEW)
    claim = DeviceIdentityClaim(device_id=d.id, kind="mesh_node", claim_key=NEW, mesh_node_id=NEW, status="open")
    db.add(claim)
    db.commit()
    assert relink_reason(db, d, NEW) == "unknown"
    assert not auto_relink(db, d, NEW, "a Zabbix report")  # nobody vouched with the PC's identity
    updater(db, d, NEW, age_min=180)
    assert not auto_relink(db, d, NEW, "the PC's updater")  # vouched too long ago
    updater(db, d, THIRD)
    assert not auto_relink(db, d, NEW, "the PC's updater")  # the updater vouches for another node
    updater(db, d, NEW)
    assert auto_relink(db, d, NEW, "the PC's updater")
    db.commit()
    assert d.mesh_node_id == NEW and claim.status == "accepted" and claim.resolved_by == "Orbit (automatic)"
    [ev] = db.scalars(select(Event).where(Event.kind == "mesh_relinked")).all()
    assert ev.title.startswith("Remote control re-linked: DESKTOP-IM6BU2R uses its new MeshCentral agent")
    [entry] = db.scalars(select(AuditLog).where(AuditLog.action == "device.mesh_relink")).all()
    assert entry.username == "Orbit (automatic)" and entry.user_id is None
    assert (entry.detail["from_mesh_node_id"], entry.detail["to_mesh_node_id"], entry.detail["reason"]) == (
        NODE,
        NEW,
        "unknown",
    )


def test_no_relink_in_every_other_case(db: Session) -> None:
    fresh_list(db)
    d = pc(db)
    updater(db, d, NEW)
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
    for r in db.scalars(select(MeshNode)):
        r.updated_at = utcnow() - timedelta(hours=2)  # a stale list can't tell
    db.commit()
    assert relink_reason(db, d, NEW) is None
    assert d.mesh_node_id == NODE


def test_relink_takes_the_node_from_a_retired_device(db: Session) -> None:
    fresh_list(db)
    d = pc(db)
    node(db, NEW)
    old_pc = pc(db, device_key="KEY-OLD", serial="KEY-OLD", hostname="OLD-PC", mesh_node_id=NEW, state="retired")
    updater(db, d, NEW)
    assert auto_relink(db, d, NEW, "the PC's updater")
    db.commit()
    db.refresh(old_pc)
    assert (d.mesh_node_id, old_pc.mesh_node_id) == (NEW, None)


def test_relink_when_the_old_node_is_long_offline_or_after_a_repair(db: Session) -> None:
    fresh_list(db)
    d = pc(db)
    old = node(db, NODE, online=False, last_connect_at=utcnow() - timedelta(days=2))
    node(db, NEW)
    updater(db, d, NEW)
    assert relink_reason(db, d, NEW) is None  # offline only 2 days: the admin decides
    old.last_connect_at = utcnow() - timedelta(days=8)
    db.commit()
    assert relink_reason(db, d, NEW) == "replaced"
    old.last_connect_at = utcnow() - timedelta(days=2)
    db.commit()
    # A repair the admin asked for finished "done" with this node: any old node that is not online.
    db.add(
        AppSetting(
            key=f"{mr.KEY_PREFIX}{d.id}",
            value={"id": "0" * 16, "status": "done", "node_id": NEW, "finished_at": iso(utcnow())},
        )
    )
    db.commit()
    assert auto_relink(db, d, NEW, "the PC's updater (repair)")
    db.commit()
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "device.mesh_relink")).one()
    assert d.mesh_node_id == NEW and entry.detail["reason"] == "repaired"


def test_a_forged_zabbix_report_through_the_device_own_host_never_relinks(db: Session) -> None:
    w = World()
    w.add("A", "DESKTOP-IM6BU2R", mesh=NODE)
    w.sync(db)
    d = the_device(db)
    approve(db, d)
    fresh_list(db)
    node(db, NEW)
    node(db, THIRD)
    # Someone on the LAN sends orbit.inventory as this PC's own Zabbix host, naming a node they control. MeshCentral
    # lists it, and the stored node is unknown: still only a claim for the admin.
    w.hosts["A"]["mesh"] = THIRD
    w.sync(db)
    assert the_device(db).mesh_node_id == NODE
    assert len(events(db, "mesh_link_changed")) == 1 and not events(db, "mesh_relinked")
    # A second host with this device's key: a claim too (D1).
    w.add("B", "EVIL-PC", ip="192.168.5.66", mesh=THIRD)
    w.sync(db)
    assert the_device(db).mesh_node_id == NODE
    del w.hosts["B"]
    # The PC's own updater vouches for NEW with its identity; its own host reports the same: re-linked.
    updater(db, the_device(db), NEW)
    w.hosts["A"]["mesh"] = NEW
    w.sync(db)
    assert the_device(db).mesh_node_id == NEW and len(events(db, "mesh_relinked")) == 1


def test_inventory_keeps_the_mesh_agent_report() -> None:
    from test_zabbix import INVENTORY, item

    from app.providers.zabbix import map_inventory

    odd = {**report(), "server_host": "MESH.Orbit", "extra": "dropped", "mesh_id_hash": "x", "skipped": True}
    hw = map_inventory({"orbit.inventory": item("1", "orbit.inventory", {**INVENTORY, "mesh_agent": odd})})["hardware"]
    assert hw["mesh_agent"]["server_host"] == "mesh.orbit" and hw["mesh_agent"]["mesh_id_hash"] is None
    assert "extra" not in hw["mesh_agent"] and hw["mesh_agent"]["skipped"] is True
    hw = map_inventory({"orbit.inventory": item("1", "orbit.inventory", {**INVENTORY, "mesh_agent": None})})["hardware"]
    assert "mesh_agent" not in hw  # null: not reported


def test_mesh_sync_links_a_vouched_node_and_finalises_the_repair(db: Session) -> None:
    d = pc(db)
    node(db, NODE, online=False)  # known, offline: only a repair links over it
    updater(db, d, NEW)
    db.add(
        AppSetting(
            key=f"{mr.KEY_PREFIX}{d.id}",
            value={"id": "0" * 16, "status": "done", "node_id": NEW, "finished_at": iso(utcnow())},
        )
    )
    db.commit()
    fake = FakeMesh()
    fake.nodes[NEW] = MeshNodeInfo(node_id=NEW, name="DESKTOP-IM6BU2R", mesh_id=SAMPLE_MESH, online=True)
    fake.nodes[NODE] = MeshNodeInfo(node_id=NODE, name="DESKTOP-IM6BU2R", mesh_id=SAMPLE_MESH, online=False)
    run_sync(make_sessionmaker(db.get_bind()), fake)  # type: ignore[arg-type]
    db.expire_all()
    assert db.get(Device, d.id).mesh_node_id == NEW  # type: ignore[union-attr]
    rec = mr.get(db, d.id)
    assert rec is not None and rec["node_id"] is None and rec["linked"] is True  # finalised: never looked at again
    assert relink_vouched(db) == 0


def test_one_node_belongs_to_one_device(db: Session) -> None:
    a = pc(db)
    with pytest.raises(IntegrityError):
        pc(db, device_key="KEY-DUP", serial="KEY-DUP", hostname="DUP-PC", mesh_node_id=NODE)
    db.rollback()
    b = pc(db, device_key="KEY-B", serial="KEY-B", hostname="B-PC", mesh_node_id=None, state="retired")
    take_node(db, b, NEW)
    db.commit()
    a.state = "retired"
    db.commit()
    c = pc(db, device_key="KEY-C", serial="KEY-C", hostname="C-PC", mesh_node_id=None)
    take_node(db, c, NODE)  # the retired device lets it go
    db.commit()
    db.refresh(a)
    assert (a.mesh_node_id, c.mesh_node_id, b.mesh_node_id) == (None, NODE, NEW)


# ---- migration 0028 --------------------------------------------------------------------------------------------------


def _cfg(url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    cfg.attributes["configure_logger"] = False
    return cfg


def test_migration_0028_clears_duplicates_and_adds_the_index(tmp_path: Path) -> None:
    url = db_url_for(tmp_path, "m28.db")
    cfg = _cfg(url)
    command.upgrade(cfg, "0026")
    engine = make_engine(url)
    rows = [  # (hostname, state, node, last seen)
        ("KEEP-NEWEST", "approved", NODE, "2026-10-13 10:00:00"),
        ("OLDER", "approved", NODE, "2026-10-12 10:00:00"),
        ("RETIRED-NEWER", "retired", NEW, "2026-10-13 11:00:00"),
        ("ACTIVE", "approved", NEW, "2026-10-01 10:00:00"),
        ("ALONE", "approved", THIRD, None),
    ]
    with engine.begin() as conn:
        for host, state, node_id, seen in rows:
            conn.execute(
                text(
                    "INSERT INTO devices (device_key, serial, hostname, type, state, discovered_by, created_at, "
                    "power_protect, trading_pc, mesh_node_id, last_seen_at) VALUES (:k, :k, :h, 'pc', :s, 'agent', "
                    "CURRENT_TIMESTAMP, false, false, :n, :seen)"
                ),
                {"k": f"KEY-{host}", "h": host, "s": state, "n": node_id, "seen": seen},
            )
    engine.dispose()
    command.upgrade(cfg, "0028")
    engine = make_engine(url)
    with engine.begin() as conn:
        got = dict(conn.execute(text("SELECT hostname, mesh_node_id FROM devices")).tuples().all())
        assert got == {"KEEP-NEWEST": NODE, "OLDER": None, "RETIRED-NEWER": None, "ACTIVE": NEW, "ALONE": THIRD}
        assert conn.execute(text("SELECT caps, mesh_node_id, mesh_node_at FROM agent_update_status")).all() == []
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(text("UPDATE devices SET mesh_node_id = :n WHERE hostname = 'OLDER'"), {"n": NODE})
    engine.dispose()
    command.downgrade(cfg, "0026")
    engine = make_engine(url)
    with engine.begin() as conn:  # no index any more
        conn.execute(text("UPDATE devices SET mesh_node_id = :n WHERE hostname = 'OLDER'"), {"n": NODE})
    engine.dispose()
    command.upgrade(cfg, "0028")  # forward again with a duplicate: cleared first, then the index
    engine = make_engine(url)
    with engine.begin() as conn:
        assert conn.execute(text("SELECT mesh_node_id FROM devices WHERE hostname = 'OLDER'")).scalar_one() is None
    engine.dispose()


# ---- the Alerts rule -------------------------------------------------------------------------------------------------


def test_remote_link_alert_after_an_hour_and_resolved_by_itself(db: Session) -> None:
    fresh_list(db)
    d = pc(db)
    now = utcnow()
    al._remote_link_alerts(db, [d], now)
    db.commit()
    assert db.scalar(select(Alert).where(Alert.rule == "pc.remote_link")) is None  # not before an hour
    al._remote_link_alerts(db, [d], now + timedelta(minutes=61))
    db.commit()
    a = db.scalars(select(Alert).where(Alert.key == f"remote_link:{d.id}")).one()
    assert a.status == "open" and a.title == "Remote control broken on DESKTOP-IM6BU2R"
    assert (a.summary or "").startswith("MeshCentral doesn't know") and a.detail["state"] == "unknown_node"
    node(db, NODE)  # MeshCentral knows it again
    al._remote_link_alerts(db, [d], now + timedelta(minutes=62))
    db.commit()
    db.refresh(a)
    assert a.status == "resolved" and a.resolve_reason == "Remote control works again"
    # Broken again, then retired: its own reason.
    db.query(MeshNode).filter(MeshNode.node_id == NODE).delete()
    db.commit()
    al._remote_link_alerts(db, [d], now + timedelta(minutes=63))
    al._remote_link_alerts(db, [d], now + timedelta(minutes=130))
    db.commit()
    again = db.scalars(select(Alert).where(Alert.key == f"remote_link:{d.id}", Alert.status == "open")).one()
    al._remote_link_alerts(db, [], now + timedelta(minutes=131))
    db.commit()
    db.refresh(again)
    assert again.status == "resolved" and again.resolve_reason == "The device was retired or is no longer approved"


def test_many_broken_at_once_is_one_alert_and_on_purpose_is_none(db: Session) -> None:
    fresh_list(db)
    skipped = pc(db, mesh_node_id=None, hardware={"mesh_agent": report(service="missing", exe=False, skipped=True)})
    pcs = [skipped] + [
        pc(
            db,
            device_key=f"KEY-F{i}",
            serial=f"KEY-F{i}",
            hostname=f"PC-F{i:02d}",
            mesh_node_id=f"node//{'F' * 42}{i:x}",
        )
        for i in range(12)
    ]
    now = utcnow()
    al._remote_link_alerts(db, pcs, now)
    al._remote_link_alerts(db, pcs, now + timedelta(minutes=61))
    db.commit()
    rows = db.scalars(select(Alert).where(Alert.rule == "pc.remote_link", Alert.status == "open")).all()
    assert [a.title for a in rows] == ["MeshCentral link down for 12 PCs"] and rows[0].severity == "critical"


def test_the_rule_never_stops_the_other_rules(db: Session, monkeypatch: Any) -> None:
    import app.remote_link as rl

    pc(db, device_key="KEY-APPROVED", serial="KEY-APPROVED", hostname="APPROVED-PC")
    d = pc(db, state="pending", mesh_node_id=None)

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(rl, "link_states", boom)
    al.sync_status(db, utcnow())
    db.commit()
    assert db.scalar(select(Alert.key).where(Alert.rule == "device.pending")) == f"pending:{d.id}"
