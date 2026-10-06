"""Security review 5 Oct 2026, C10: a forged orbit.inventory that claims `os.family: linux` must not switch a Windows
PC's Windows rules (restrictions, agent updates, screenshots) off. The OS family changes only when the host's Orbit
template agrees (and no Windows updater ever checked in), or when an admin accepts it on the device page."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import db_url_for, login, make_settings
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_zabbix import INVENTORY, SECURITY, item, make_transport

from app import linux
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.db import Base, make_engine, make_sessionmaker
from app.main import create_app
from app.models import AgentUpdateStatus, AuditLog, Device, DeviceIdentityClaim, Event
from app.os_family import reported_family, template_family
from app.providers.zabbix import ZabbixClient, sync_hosts
from app.timeutil import utcnow

KEY = "KEY-WIN-0001"
WIN_OS = {"name": "Microsoft Windows 11 Pro", "version": "10.0.22631", "product_type": "workstation"}
LINUX_OS = {"family": "linux", "name": "Ubuntu 24.04.1 LTS", "version": "24.04", "kernel": "6.8.0-45-generic"}
LINUX_SEC = {"platform": "linux", "firewall": {"active": "inactive", "tool": "ufw"}, "updates": {"pending": 3}}
WIN_T = ["Orbit Windows"]
LINUX_T = ["Orbit Linux"]


class World:
    """The fake Zabbix: hosts with their inventory OS, orbit.security and Orbit templates (None: not sent)."""

    def __init__(self) -> None:
        self.hosts: dict[str, dict[str, Any]] = {}
        self.host_get_params: list[dict[str, Any]] = []

    def add(
        self,
        hid: str,
        name: str,
        key: str = KEY,
        os_: dict[str, Any] | None = None,
        security: dict[str, Any] | None = None,
        templates: list[str] | None = None,
    ) -> None:
        self.hosts[hid] = {
            "name": name,
            "key": key,
            "os": os_ or WIN_OS,
            "security": security or SECURITY,
            "templates": templates,
        }

    def client(self) -> ZabbixClient:
        now = int(time.time())
        hosts = []
        items: list[dict[str, Any]] = []
        for hid, v in self.hosts.items():
            h: dict[str, Any] = {"hostid": hid, "host": v["name"], "name": v["name"], "status": "0"}
            if v["templates"] is not None:
                h["parentTemplates"] = [{"host": t} for t in v["templates"]]
            hosts.append(h)
            inv = {**INVENTORY, "hostname": v["name"], "device_key": v["key"], "os": v["os"]}
            items += [
                item(hid, "agent.ping", "1", clock=now - 30, value_type=3),
                item(hid, "orbit.inventory", inv, clock=now - 30),
                item(hid, "orbit.security", v["security"], clock=now - 30),
            ]

        def host_get(p: dict[str, Any]) -> list[dict[str, Any]]:
            self.host_get_params.append(p)
            return hosts

        handlers = {
            "host.get": host_get,
            "item.get": lambda p: [i for i in items if not p.get("hostids") or i["hostid"] in p["hostids"]],
        }
        return ZabbixClient("http://zabbix.local/zabbix", "T", transport=make_transport(handlers, []))

    def sync(self, db: Session) -> Any:
        return sync_hosts(db, self.client())

    def forge_linux(self, hid: str, templates: list[str] | str | None = "same") -> None:
        h = self.hosts[hid]
        h["os"], h["security"] = LINUX_OS, LINUX_SEC
        if templates != "same":
            h["templates"] = templates


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Session]:
    engine = make_engine(db_url_for(tmp_path, "osfamily.db"))
    Base.metadata.create_all(engine)
    session = make_sessionmaker(engine)()
    yield session
    session.close()
    engine.dispose()


def the_device(db: Session, key: str = KEY) -> Device:
    db.expire_all()
    d = db.scalar(select(Device).where(Device.device_key == key))
    assert d is not None
    return d


def os_events(db: Session) -> list[Event]:
    return list(db.scalars(select(Event).where(Event.kind == "os_family_changed").order_by(Event.id)))


def os_claims(db: Session) -> list[DeviceIdentityClaim]:
    return list(db.scalars(select(DeviceIdentityClaim).where(DeviceIdentityClaim.kind == "os_family")))


def windows_pc(db: Session, w: World, templates: list[str] | None = WIN_T) -> Device:
    w.add("A", "HO-R1-PC05", templates=templates)
    w.sync(db)
    d = the_device(db)
    d.state, d.type = "approved", "pc"
    db.commit()
    assert linux.family_of(d) == "windows"
    return d


# ---- The rule --------------------------------------------------------------------------------------------------


def test_helpers() -> None:
    assert reported_family({"os": LINUX_OS}) == "linux"
    assert reported_family({"os": WIN_OS}) == "windows"
    assert reported_family({"security": {"linux_firewall": {"enabled": True}}}) == "linux"
    assert reported_family({}) is None
    assert template_family(["Orbit Windows", "Template X"]) == "windows"
    assert template_family(["Orbit Linux"]) == "linux"
    assert template_family(["Orbit Windows", "Orbit Linux"]) is None  # both: no clear answer
    assert template_family([]) is None and template_family(None) is None


def test_the_sync_asks_zabbix_for_the_templates(db: Session) -> None:
    w = World()
    w.add("A", "PC-A", templates=WIN_T)
    w.sync(db)
    assert w.host_get_params[-1].get("selectParentTemplates") == ["host"]


def test_a_forged_linux_inventory_keeps_a_windows_pc_windows(db: Session) -> None:
    w = World()
    windows_pc(db, w)
    w.forge_linux("A")
    w.sync(db)
    w.sync(db)
    d = the_device(db)
    assert not linux.is_linux(d) and linux.family_of(d) == "windows"
    assert d.os is not None and d.os["name"] == WIN_OS["name"]  # the forged OS facts were not applied
    assert d.security is not None and d.security["antivirus"]["name"] == "Microsoft Defender Antivirus"
    assert "linux_firewall" not in d.security  # nor the Linux-shaped security data
    [ev] = os_events(db)  # one event, not one per sync
    assert ev.severity == "critical" and ev.device_id == d.id
    assert ev.title.startswith("HO-R1-PC05 reports Linux, but Orbit keeps it as Windows (its Zabbix template is")
    [claim] = os_claims(db)
    assert (claim.claim_key, claim.status, claim.zabbix_host_id, claim.bound_host_name) == (
        "linux",
        "open",
        "A",
        "Windows",
    )


def test_unknown_templates_refuse_the_change_too(db: Session) -> None:
    w = World()
    windows_pc(db, w, templates=None)
    w.forge_linux("A")
    w.sync(db)
    assert not linux.is_linux(the_device(db))
    assert "nothing else confirms it" in os_events(db)[0].title


def test_a_change_the_template_confirms_is_taken(db: Session) -> None:
    w = World()
    windows_pc(db, w)
    # The PC was reinstalled with Linux and registered again: its host has only the Linux template now.
    w.forge_linux("A", templates=LINUX_T)
    w.sync(db)
    d = the_device(db)
    assert linux.is_linux(d) and d.os is not None and d.os["kernel"] == "6.8.0-45-generic"
    assert os_claims(db) == []
    [ev] = os_events(db)
    assert ev.severity == "warning" and "now runs Linux (was Windows)" in ev.title


def test_a_windows_updater_check_in_keeps_it_windows(db: Session) -> None:
    w = World()
    d = windows_pc(db, w)
    db.add(AgentUpdateStatus(device_id=d.id, secret_hash="a" * 64, last_check_at=utcnow()))
    db.commit()
    w.forge_linux("A", templates=LINUX_T)
    w.sync(db)
    assert not linux.is_linux(the_device(db))
    assert "its Windows updater has checked in" in os_events(db)[0].title


def test_a_first_report_against_the_template_is_not_taken(db: Session) -> None:
    w = World()
    w.add("A", "NEW-PC", os_=LINUX_OS, security=LINUX_SEC, templates=WIN_T)
    w.sync(db)
    d = the_device(db)
    assert d.state == "pending" and not linux.is_linux(d)
    [claim] = os_claims(db)
    assert claim.claim_key == "linux" and claim.bound_host_name == "Windows"


def test_a_new_linux_device_is_linux(db: Session) -> None:
    w = World()
    w.add("A", "ops-ubuntu-01", key="LNX-1", os_=LINUX_OS, security=LINUX_SEC, templates=LINUX_T)
    w.add("B", "ops-ubuntu-02", key="LNX-2", os_=LINUX_OS, security=LINUX_SEC, templates=None)
    w.sync(db)
    assert linux.is_linux(the_device(db, "LNX-1")) and linux.is_linux(the_device(db, "LNX-2"))
    assert os_events(db) == []
    # And a Linux device can't be turned into Windows by a forged report either.
    w.hosts["A"]["os"], w.hosts["A"]["security"] = WIN_OS, SECURITY
    w.sync(db)
    d = the_device(db, "LNX-1")
    assert linux.is_linux(d) and d.security is not None and "linux_firewall" in d.security
    assert [c.claim_key for c in os_claims(db)] == ["windows"]


# ---- Admin decision (device page) -------------------------------------------------------------------------------


@pytest.fixture
def app_client(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(create_app(make_settings(tmp_path)), base_url="http://testserver") as c:
        assert login(c).status_code == 200
        yield c


def _bound_demo_pc(c: TestClient, w: World) -> tuple[int, Session]:
    db: Session = c.app.state.sessionmaker()  # type: ignore[attr-defined]
    d = db.scalar(select(Device).where(Device.hostname == "BR1-R1-PC01"))
    assert d is not None
    d.zabbix_host_id, d.os = "A1", dict(WIN_OS)
    db.commit()
    w.add("A1", d.hostname, key=d.device_key, templates=WIN_T)
    return d.id, db


def test_admin_accepts_the_new_os(app_client: TestClient) -> None:
    c = app_client
    w = World()
    dev_id, db = _bound_demo_pc(c, w)
    w.forge_linux("A1")
    w.sync(db)
    [claim] = c.get(f"/api/devices/{dev_id}").json()["identity_claims"]
    assert (claim["kind"], claim["severity"], claim["os_family"], claim["current_os_family"]) == (
        "os_family",
        "critical",
        "linux",
        "windows",
    )
    url = f"/api/devices/{dev_id}/identity"
    assert c.post(url, json={"action": "accept_mesh"}).json()["code"] == "no_identity_claim"
    r = c.post(url, json={"action": "accept_os"})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    assert c.post("/api/auth/step-up", json={"password": DEV_ADMIN_PASSWORD}).status_code == 200
    r = c.post(url, json={"action": "accept_os"})
    assert r.status_code == 200 and r.json()["identity_claims"] == []
    d = db.get(Device, dev_id)
    db.expire_all()
    d = db.get(Device, dev_id)
    assert d is not None and linux.is_linux(d) and d.os is not None and d.os["family_source"] == "admin"
    audit = db.scalars(select(AuditLog).where(AuditLog.action == "device.identity_accept_os")).one()
    assert audit.detail["os_family"] == {"from": "windows", "to": "linux"}

    # The next sync brings the Linux facts (the family stays pinned); a Windows report now needs an admin again.
    w.sync(db)
    db.expire_all()
    d = db.get(Device, dev_id)
    assert d is not None and d.os is not None and d.os["kernel"] == "6.8.0-45-generic" and linux.is_linux(d)
    w.hosts["A1"]["os"], w.hosts["A1"]["security"] = WIN_OS, SECURITY
    w.sync(db)
    db.expire_all()
    assert linux.is_linux(db.get(Device, dev_id))
    db.close()


def test_admin_keeps_the_current_os_for_good(app_client: TestClient) -> None:
    c = app_client
    w = World()
    dev_id, db = _bound_demo_pc(c, w)
    w.forge_linux("A1")
    w.sync(db)
    assert c.post("/api/auth/step-up", json={"password": DEV_ADMIN_PASSWORD}).status_code == 200
    r = c.post(f"/api/devices/{dev_id}/identity", json={"action": "keep"})
    assert r.status_code == 200 and r.json()["identity_claims"] == []
    # Pinned: even a template that agrees with the report no longer moves it, and the ignored claim stays quiet.
    w.hosts["A1"]["templates"] = LINUX_T
    w.sync(db)
    w.sync(db)
    db.expire_all()
    d = db.get(Device, dev_id)
    assert d is not None and not linux.is_linux(d) and d.os is not None and d.os["family_source"] == "admin"
    assert len(list(db.scalars(select(Event).where(Event.kind == "os_family_changed")))) == 1
    db.close()
