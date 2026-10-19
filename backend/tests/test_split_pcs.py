"""Request 122 part 3: "These are 2 different PCs" on the identity alert. A second PC that reports through a device's
own Zabbix host (the same Windows name) with another hardware key becomes its own device on Pending; the sync never
binds it to the shared host, only to its own (unique-name) host later; the first device keeps its data."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_identity_conflict import KEY, World, approve, db, events, the_device  # noqa: F401 (db is a fixture)

from app import device_identity as identity
from app.errors import ApiError
from app.models import AuditLog, DeviceIdentityClaim

KEY2 = "KEY-PC-0002"
REQ = SimpleNamespace(client=None)
ADMIN = SimpleNamespace(id=None, username="admin")


def _claim(s: Session) -> DeviceIdentityClaim:
    rows = list(s.scalars(select(DeviceIdentityClaim).where(DeviceIdentityClaim.status == "open")))
    assert len(rows) == 1
    return rows[0]


def _two_pcs_one_host(s: Session) -> World:
    w = World()
    w.add("A", "HO-R1-PC05", ip="192.168.5.10")
    w.sync(s)
    approve(s, the_device(s))
    w.add("A", "HO-R1-PC05", key=KEY2, ip="192.168.5.77", mesh="node//second")  # the other PC, same host name
    w.sync(s)
    return w


def test_split_makes_the_second_pc_its_own_pending_device(db: Session) -> None:  # noqa: F811
    w = _two_pcs_one_host(db)
    first = the_device(db)
    claim = identity.pick_claim(db, first, "split", None)
    identity.resolve(db, REQ, ADMIN, first, "split", claim)  # type: ignore[arg-type]
    other = the_device(db, KEY2)
    assert (other.state, other.hostname, other.primary_ip, other.zabbix_host_id) == (
        "pending",
        "HO-R1-PC05",
        "192.168.5.77",
        None,
    )
    assert other.mesh_node_id == "node//second"
    first = the_device(db)
    assert (first.state, first.zabbix_host_id, first.primary_ip) == ("approved", "A", "192.168.5.10")
    assert db.get(DeviceIdentityClaim, claim.id).status == "ignored"
    row = db.scalars(select(AuditLog).where(AuditLog.action == "device.identity_split")).one()
    assert row.detail["split_device_id"] == other.id
    assert any("second PC with the same name" in e.title for e in events(db, "new_device"))
    # The shared host keeps reporting the second PC: no new claim, and the split device is not bound to it.
    w.sync(db)
    assert the_device(db, KEY2).zabbix_host_id is None
    assert db.scalars(select(DeviceIdentityClaim).where(DeviceIdentityClaim.status == "open")).all() == []
    # Once it reports through its own host (PC Helper with unique names), it is bound there.
    w.add("B", "HO-R1-PC05-abc123", key=KEY2, ip="192.168.5.77")
    w.sync(db)
    assert the_device(db, KEY2).zabbix_host_id == "B"
    assert the_device(db).zabbix_host_id == "A"


def test_split_only_for_a_second_pc_and_only_once(db: Session) -> None:  # noqa: F811
    _two_pcs_one_host(db)
    first = the_device(db)
    claim = _claim(db)
    identity.resolve(db, REQ, ADMIN, first, "split", claim)  # type: ignore[arg-type]
    # A claim from another host with the device's own key (a rename / reinstall) is not a second PC.
    w = World()
    w.add("C", "OTHER-NAME")
    w.sync(db)
    other_host = _claim(db)
    with pytest.raises(ApiError) as e:
        identity.resolve(db, REQ, ADMIN, the_device(db), "split", other_host)  # type: ignore[arg-type]
    assert e.value.code == "not_a_second_pc"
