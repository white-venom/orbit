"""Live 23 Oct 2026: after two PCs updated to PC Helper 0.7.3 (unique Zabbix host names, request 122), the sync made
new Pending devices from their old plain-named Zabbix hosts (no data, so a placeholder key "ZABBIX-<name>"). Now such a
host makes no device, an existing such Pending device is retired by itself, and the host is switched off in Zabbix
after an hour without data. A genuinely new PC still lands on Pending."""

from __future__ import annotations

import hashlib
import time
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session
from test_identity_conflict import KEY, db  # noqa: F401 (db is a fixture)
from test_zabbix import INVENTORY, item, make_transport

from app.models import AuditLog, Device, DeviceIdentityClaim
from app.providers.zabbix import ZabbixClient, sync_hosts
from app.timeutil import utcnow

SUFFIX = hashlib.sha256(KEY.encode()).hexdigest()[:6]
NAME = "DESKTOP-3M2L8UG"


class World:
    """A fake Zabbix: hosts with their name, key (empty = no inventory), data age (None = no data) and status."""

    def __init__(self) -> None:
        self.hosts: dict[str, dict[str, Any]] = {}
        self.updates: list[dict[str, Any]] = []

    def add(self, hid: str, name: str, key: str = KEY, age: int | None = 30, status: str = "0") -> None:
        self.hosts[hid] = {"name": name, "key": key, "age": age, "status": status}

    def client(self) -> ZabbixClient:
        now = int(time.time())
        hosts = [
            {"hostid": h, "host": v["name"], "name": v["name"], "status": v["status"]} for h, v in self.hosts.items()
        ]
        items: list[dict[str, Any]] = []
        for hid, v in self.hosts.items():
            if v["age"] is None:  # the template is linked, nothing arrived (or Zabbix dropped it)
                items += [item(hid, "agent.ping", "", clock=0, value_type=3), item(hid, "orbit.inventory", "", clock=0)]
                continue
            inv = {**INVENTORY, "hostname": v["name"], "device_key": v["key"]}
            items += [
                item(hid, "agent.ping", "1", clock=now - v["age"], value_type=3),
                item(hid, "orbit.inventory", inv, clock=now - v["age"]),
            ]

        def update(p: dict[str, Any]) -> dict[str, Any]:
            self.updates.append(p)
            return {"hostids": [p["hostid"]]}

        handlers = {
            "host.get": lambda p: hosts,
            "item.get": lambda p: [i for i in items if not p.get("hostids") or i["hostid"] in p["hostids"]],
            "host.update": update,
        }
        return ZabbixClient("http://zabbix.local/zabbix", "T", transport=make_transport(handlers, []))

    def sync(self, s: Session) -> Any:
        return sync_hosts(s, self.client())


def _moved_pc(s: Session) -> Device:
    """The real PC: approved, its monitoring on its unique host "B"; nothing was written down about the old host "A"
    (as on the live system)."""
    d = Device(
        device_key=KEY,
        serial=KEY,
        hostname=NAME,
        type="pc",
        state="approved",
        discovered_by="agent",
        zabbix_host_id="B",
    )
    s.add(d)
    s.commit()
    return d


def _count(s: Session) -> int:
    return int(s.scalar(select(func.count()).select_from(Device)) or 0)


def test_the_old_plain_host_makes_no_pending_device(db: Session) -> None:  # noqa: F811
    real = _moved_pc(db)
    w = World()
    w.add("B", f"{NAME}-{SUFFIX}")
    w.add("A", NAME, key="", age=None)
    result = w.sync(db)
    assert result.created == 0 and _count(db) == 1
    claim = db.scalar(select(DeviceIdentityClaim).where(DeviceIdentityClaim.claim_key == "A"))
    assert claim is not None and claim.device_id == real.id and claim.status == "ignored"
    w.sync(db)  # later syncs: still nothing new
    assert _count(db) == 1


def test_an_existing_leftover_on_pending_is_retired_with_the_reason(db: Session) -> None:  # noqa: F811
    real = _moved_pc(db)
    left = Device(
        device_key=f"ZABBIX-{NAME}",
        serial=f"ZABBIX-{NAME}",
        hostname=NAME,
        type="pc",
        state="pending",
        discovered_by="agent",
        zabbix_host_id="A",
    )
    db.add(left)
    db.commit()
    w = World()
    w.add("B", f"{NAME}-{SUFFIX}")
    w.add("A", NAME, key="", age=None)
    assert w.sync(db).leftovers_retired == 1
    db.expire_all()
    left = db.get(Device, left.id)
    assert left is not None and left.state == "retired" and left.retired_at is not None
    row = db.scalar(select(AuditLog).where(AuditLog.action == "device.retire", AuditLog.target_id == left.id))
    assert row is not None and row.username == "Orbit (automatic)"
    assert row.detail["reason"] == f"leftover of {NAME} after its Zabbix name moved to {NAME}-{SUFFIX}"
    assert row.detail["leftover_of"] == real.id
    assert db.get(Device, real.id).state == "approved"  # the real PC is untouched
    assert w.sync(db).leftovers_retired == 0  # once only; it stays retired (no "reporting again")
    db.expire_all()
    assert db.get(Device, left.id).state == "retired"


def test_the_left_behind_host_is_switched_off_after_an_hour_without_data(db: Session) -> None:  # noqa: F811
    _moved_pc(db)
    w = World()
    w.add("B", f"{NAME}-{SUFFIX}")
    w.add("A", NAME, key="", age=None)
    w.sync(db)
    assert w.updates == []  # just set aside: not quiet for an hour yet
    claim = db.scalar(select(DeviceIdentityClaim).where(DeviceIdentityClaim.claim_key == "A"))
    claim.first_seen_at = utcnow() - timedelta(minutes=61)
    db.commit()
    w.sync(db)
    assert w.updates == [{"hostid": "A", "status": 1}]
    audit = db.scalars(select(AuditLog).where(AuditLog.action == "zabbix.host_disable")).all()
    assert len(audit) == 1 and audit[0].detail["zabbix_host_id"] == "A"
    w.hosts["A"]["status"] = "1"  # Zabbix lists it as switched off now
    w.sync(db)
    assert len(w.updates) == 1  # never twice


def test_a_left_behind_host_that_still_sends_data_stays_on(db: Session) -> None:  # noqa: F811
    real = _moved_pc(db)
    w = World()
    w.add("B", f"{NAME}-{SUFFIX}")
    w.add("A", NAME, key="", age=60)  # data a minute ago (no key yet)
    claim = DeviceIdentityClaim(
        device_id=real.id,
        kind="zabbix_host",
        claim_key="A",
        status="ignored",
        first_seen_at=utcnow() - timedelta(hours=5),
    )
    db.add(claim)
    db.commit()
    w.sync(db)
    assert w.updates == [] and _count(db) == 1
    w.hosts["A"]["age"] = 2 * 3600  # its last data is 2 hours old
    w.sync(db)
    assert w.updates == [{"hostid": "A", "status": 1}]


def test_a_new_pc_still_lands_on_pending(db: Session) -> None:  # noqa: F811
    _moved_pc(db)
    w = World()
    w.add("B", f"{NAME}-{SUFFIX}")
    w.add("C", "DESKTOP-NEW01", key="", age=None)  # a new PC, before its first inventory
    w.add("D", NAME, key="KEY-OTHER-PC")  # another PC with the same Windows name and its own key
    result = w.sync(db)
    assert result.created == 2 and w.updates == []
    names = sorted(db.scalars(select(Device.hostname).where(Device.state == "pending")).all())
    assert names == [NAME, "DESKTOP-NEW01"]


def test_no_leftover_while_the_device_is_not_on_its_unique_host(db: Session) -> None:  # noqa: F811
    """A device on another plain host (not its own suffix): a second host of the same name is no leftover of it."""
    d = _moved_pc(db)
    d.zabbix_host_id = "B"
    db.commit()
    w = World()
    w.add("B", "SOME-OTHER-NAME")
    w.add("A", NAME, key="", age=None)
    assert w.sync(db).created == 1


# ---- The Pending row (views.summaries) ----------------------------------------------------------------------------


def _placeholder(s: Session, name: str, minutes_ago: int) -> Device:
    d = Device(
        device_key=f"ZABBIX-{name}",
        serial=f"ZABBIX-{name}",
        hostname=name,
        type="pc",
        state="pending",
        discovered_by="agent",
        created_at=utcnow() - timedelta(minutes=minutes_ago),
    )
    s.add(d)
    s.commit()
    return d


def test_the_pending_row_says_when_the_first_report_is_late(db: Session) -> None:  # noqa: F811
    from app.providers.demo import DemoProvider
    from app.views import FIRST_REPORT_NOTE, summaries

    real = _moved_pc(db)
    fresh = _placeholder(db, "DESKTOP-FRESH", 5)
    late_twin = _placeholder(db, NAME.lower(), 20)  # the name in another case still matches
    late_alone = _placeholder(db, "DESKTOP-ALONE", 190)
    out = {d.id: s for d, _, s in summaries(db, DemoProvider(), [fresh, late_twin, late_alone])}
    assert out[fresh.id].placement_note == FIRST_REPORT_NOTE and out[fresh.id].first_report_wait_minutes is None
    s = out[late_twin.id]
    assert s.placement_note == "No report from this PC in 20 minutes."
    assert s.first_report_wait_minutes == 20
    assert (s.leftover_of_id, s.leftover_of_name) == (real.id, NAME)
    s = out[late_alone.id]
    assert s.placement_note == "No report from this PC in 3 hours."
    assert s.leftover_of_id is None and s.leftover_of_name is None


def test_wait_words() -> None:
    from app.views import wait_words

    assert [wait_words(m) for m in (1, 15, 60, 119, 120, 47 * 60, 49 * 60)] == [
        "1 minute",
        "15 minutes",
        "1 hour",
        "1 hour",
        "2 hours",
        "47 hours",
        "2 days",
    ]
