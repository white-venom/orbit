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


def _vouch(s: Session, device_id: int, caps: str = "mesh_repair,zbx_unique", minutes_ago: int = 5) -> None:
    s.add(AgentUpdateStatus(device_id=device_id, caps=caps, last_check_at=utcnow() - timedelta(minutes=minutes_ago)))
    s.commit()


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
