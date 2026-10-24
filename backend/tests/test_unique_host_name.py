"""Request 122: a unique Zabbix host name per PC ("<Windows name>-<suffix>"). The sync moves a device to its unique host
only when the PC's own updater vouched for it (caps "zbx_unique" at its check-in), ignores the old plain-named host
then, and shows the plain Windows name for new devices. Without the vouch it stays a claim, as before (D1)."""

from __future__ import annotations

import hashlib
from datetime import timedelta

from sqlalchemy.orm import Session
from test_identity_conflict import KEY, World, approve, db, events, the_device  # noqa: F401 (db is a fixture)

from app import device_identity as identity
from app.models import AgentUpdateStatus
from app.timeutil import utcnow

SUFFIX = hashlib.sha256(KEY.encode()).hexdigest()[:6]


def _vouch(
    s: Session, device_id: int, caps: str = "mesh_repair,zbx_unique", minutes_ago: int = 5, host: str | None = None
) -> None:
    s.add(
        AgentUpdateStatus(
            device_id=device_id, caps=caps, last_check_at=utcnow() - timedelta(minutes=minutes_ago), zbx_host=host
        )
    )
    s.commit()


def test_a_renamed_pc_moves_once_to_the_fresher_host_and_does_not_bounce(db: Session) -> None:  # noqa: F811
    """O75 #3: renamed in Windows, then upgraded: two hosts carry its suffix. The one with the fresher data wins."""
    w = World()
    w.add("A", f"OLD-NAME-{SUFFIX}")
    w.sync(db)
    d = the_device(db)
    approve(db, d)
    _vouch(db, d.id)
    w.hosts["A"]["age"] = 20 * 60  # the old name's host stopped reporting
    w.add("B", f"NEW-NAME-{SUFFIX}", age=30)
    w.sync(db)
    assert the_device(db).zabbix_host_id == "B"
    for _ in range(3):
        w.sync(db)
    assert the_device(db).zabbix_host_id == "B"
    assert len(events(db, "zabbix_host_renamed")) == 1
    assert identity.open_claims(db, the_device(db)) == [] and events(db, "duplicate_device") == []


def test_a_staler_suffixed_host_never_takes_the_device(db: Session) -> None:  # noqa: F811
    w = World()
    w.add("A", f"NEW-NAME-{SUFFIX}", age=30)
    w.sync(db)
    d = the_device(db)
    approve(db, d)
    _vouch(db, d.id)
    w.add("B", f"OLD-NAME-{SUFFIX}", age=40 * 60)  # an old host with older data
    w.sync(db)
    assert the_device(db).zabbix_host_id == "A" and events(db, "zabbix_host_renamed") == []


def test_the_vouch_names_the_exact_host(db: Session) -> None:  # noqa: F811
    """O75 #4: an updater that sends its conf Hostname: the device moves to that host only."""
    w = World()
    w.add("A", "HO-R1-PC05")
    w.sync(db)
    d = the_device(db)
    approve(db, d)
    _vouch(db, d.id, host=f"HO-R1-PC05-{SUFFIX}".upper())
    w.add("B", f"SOMEONE-{SUFFIX}", age=5)  # fresher, with the suffix, but not the named host
    w.add("C", f"HO-R1-PC05-{SUFFIX}", age=30)
    w.sync(db)
    w.sync(db)
    assert the_device(db).zabbix_host_id == "C"
    assert len(events(db, "zabbix_host_renamed")) == 1


def test_the_automatic_move_respects_an_admins_keep_current(db: Session) -> None:  # noqa: F811
    """O75 #10: the admin chose "Keep current" for the unique host before the updater vouched: the device stays."""
    from app.models import DeviceIdentityClaim

    w = World()
    w.add("A", "HO-R1-PC05")
    w.sync(db)
    d = the_device(db)
    approve(db, d)
    w.add("B", f"HO-R1-PC05-{SUFFIX}")
    assert w.sync(db).conflicts == 1
    claim = db.query(DeviceIdentityClaim).filter_by(device_id=d.id, claim_key="B").one()
    claim.status, claim.resolved_by = "ignored", "admin"
    db.commit()
    _vouch(db, d.id)
    w.sync(db)
    assert the_device(db).zabbix_host_id == "A" and events(db, "zabbix_host_renamed") == []


def test_a_retired_pc_reinstalled_with_a_unique_name_comes_back_to_pending(db: Session) -> None:  # noqa: F811
    """O75 #7: retired on its old plain host, reinstalled later with PC Helper 0.7.x (a new "<name>-<suffix>" host)."""
    w = World()
    w.add("A", "HO-R1-PC05")
    w.sync(db)
    d = the_device(db)
    d.state, d.last_seen_at = "retired", utcnow() - timedelta(hours=2)
    db.commit()
    w.hosts["A"]["age"] = 2 * 3600  # uninstalled: the old host is quiet
    w.add("B", f"HO-R1-PC05-{SUFFIX}", age=30)
    w.sync(db)
    d = the_device(db)
    assert (d.state, d.zabbix_host_id) == ("pending", "B")
    assert events(db, "duplicate_device") == []


def test_name_helpers() -> None:
    assert identity.unique_host_name("HO-R1-PC05", KEY) == f"HO-R1-PC05-{SUFFIX}"
    assert identity.plain_name(f"HO-R1-PC05-{SUFFIX}", KEY) == "HO-R1-PC05"
    assert identity.plain_name(f"HO-R1-PC05-{SUFFIX.upper()}", KEY) == "HO-R1-PC05"
    assert identity.plain_name("HO-R1-PC05-abcdef", KEY) == "HO-R1-PC05-abcdef"  # someone else's suffix
    assert len(identity.unique_host_name("X" * 200, KEY)) <= 128


def test_vouched_pc_moves_to_its_unique_host_and_the_old_one_is_ignored(db: Session) -> None:  # noqa: F811
    w = World()
    w.add("A", "HO-R1-PC05")
    w.sync(db)
    d = the_device(db)
    approve(db, d)
    _vouch(db, d.id)
    w.add("B", f"HO-R1-PC05-{SUFFIX}")
    result = w.sync(db)
    d = the_device(db)
    assert d.zabbix_host_id == "B" and d.state == "approved" and d.hostname == "HO-R1-PC05"
    assert result.conflicts == 0 and events(db, "duplicate_device") == []
    assert len(events(db, "zabbix_host_renamed")) == 1
    # The old plain host keeps reporting for a while: still no claim, no second move event.
    w.sync(db)
    assert the_device(db).zabbix_host_id == "B"
    assert events(db, "duplicate_device") == [] and len(events(db, "zabbix_host_renamed")) == 1


def test_without_the_vouch_it_stays_a_claim(db: Session) -> None:  # noqa: F811
    w = World()
    w.add("A", "HO-R1-PC05")
    w.sync(db)
    d = the_device(db)
    approve(db, d)
    _vouch(db, d.id, caps="mesh_repair")  # an older PC Helper: no zbx_unique
    w.add("B", f"HO-R1-PC05-{SUFFIX}")
    assert w.sync(db).conflicts == 1
    assert the_device(db).zabbix_host_id == "A"


def test_a_claim_raised_before_the_vouch_closes_after_the_move(db: Session) -> None:  # noqa: F811
    """22 Oct 2026 (0.7.1 rollout): the unique host showed up a few minutes before the updater's check-in vouched for
    it, so a "Two agents" claim opened; the move a minute later left it open, naming the host now in use."""
    from app.models import DeviceIdentityClaim

    w = World()
    w.add("A", "HO-R1-PC05")
    w.sync(db)
    d = the_device(db)
    approve(db, d)
    w.add("B", f"HO-R1-PC05-{SUFFIX}")
    assert w.sync(db).conflicts == 1  # not vouched yet: a claim, the device stays on A
    assert identity.open_claims(db, the_device(db))
    _vouch(db, d.id)  # the updater checks in with zbx_unique
    w.sync(db)
    d = the_device(db)
    assert d.zabbix_host_id == "B"
    assert identity.open_claims(db, d) == []  # the claim about B (its own host now) closed by itself
    claim = db.query(DeviceIdentityClaim).filter_by(device_id=d.id, claim_key="B").one()
    assert claim.status == "accepted" and claim.resolved_by == "Orbit"
    assert len(events(db, "identity_settled")) == 1
    w.sync(db)  # later syncs: nothing reopens, no second event
    assert identity.open_claims(db, the_device(db)) == [] and len(events(db, "identity_settled")) == 1


def test_the_old_host_stays_quiet_after_the_vouch_runs_out_and_makes_no_new_device(db: Session) -> None:  # noqa: F811
    """Audit 22 Oct 2026, findings 1 and 2: after the move the PC is off overnight (no vouch), its old plain-named
    host still holds the key: no new "Two agents" claim; once Zabbix drops that inventory, no pending duplicate."""
    from sqlalchemy import func, select

    from app.models import Device

    w = World()
    w.add("A", "HO-R1-PC05")
    w.sync(db)
    d = the_device(db)
    approve(db, d)
    _vouch(db, d.id)
    w.add("B", f"HO-R1-PC05-{SUFFIX}")
    w.sync(db)
    assert the_device(db).zabbix_host_id == "B"
    row = db.query(AgentUpdateStatus).filter_by(device_id=d.id).one()
    row.last_check_at = utcnow() - timedelta(hours=12)  # the vouch ran out
    db.commit()
    w.sync(db)
    assert identity.open_claims(db, the_device(db)) == []
    assert events(db, "duplicate_device") == [] and the_device(db).zabbix_host_id == "B"
    w.add("A", "HO-R1-PC05", key="")  # Zabbix no longer returns the old host's inventory
    w.sync(db)
    assert db.scalar(select(func.count()).select_from(Device)) == 1


def test_an_old_vouch_does_not_count(db: Session) -> None:  # noqa: F811
    w = World()
    w.add("A", "HO-R1-PC05")
    w.sync(db)
    d = the_device(db)
    approve(db, d)
    _vouch(db, d.id, minutes_ago=180)
    w.add("B", f"HO-R1-PC05-{SUFFIX}")
    assert w.sync(db).conflicts == 1
    assert the_device(db).zabbix_host_id == "A"


def test_a_new_pc_with_a_unique_name_shows_the_plain_name(db: Session) -> None:  # noqa: F811
    w = World()
    w.add("A", f"HO-R1-PC05-{SUFFIX}")
    w.sync(db)
    assert the_device(db).hostname == "HO-R1-PC05"
