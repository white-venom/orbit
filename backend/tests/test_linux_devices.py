"""Linux devices (app/linux.py, the Linux agent in agent/linux): the mapping of its orbit.* items, the host sync and
type guess, the Linux security rules (and none of the Windows-only ones), the Security page counts, control on Linux
(warned power in bash, bash scripts, Windows-only actions refused), the Linux installer download, the Zabbix template
and the auto-registration action. Linux devices are built here (the demo seed has none)."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest
from conftest import db_url_for, make_settings, new_client, staff_client
from control_helpers import audit_rows, dev_id, link_devices, node_of, run_jobs, step_up
from fastapi.testclient import TestClient
from mesh_fake_server import PC1, FakeMeshCentral
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import data_usage, linux, power, risk
from app.agent_updates import agent_devices
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.db import Base, make_engine, make_sessionmaker
from app.main import create_app
from app.mesh import CommandResult
from app.mesh.client import MeshClient, build_launcher, parse_command_output
from app.models import Branch, Device, Room
from app.providers.zabbix import ZabbixClient, map_device_live, map_inventory, sync_hosts
from app.remote import mesh_link
from app.timeutil import utcnow
from app.type_guess import guess_device_type

REPO = Path(__file__).resolve().parents[2]
NOW = int(datetime.now(UTC).timestamp())
SATURDAY = datetime(2026, 10, 3, 6, 0, tzinfo=UTC)  # no market: the trading rule never interferes

LINUX_OS = {
    "family": "linux",
    "name": "Ubuntu 24.04.1 LTS",
    "version": "24.04",
    "kernel": "6.8.0-45-generic",
    "product_type": "server",
    "desktop": None,
    "install_date": "2026-01-10T00:00:00Z",
    "last_boot_at": "2026-09-30T01:00:00Z",
}
LINUX_INV = {
    "hostname": "ops-ubuntu-01",
    "logged_in_user": None,
    "manufacturer": "Dell Inc.",
    "model": "PowerEdge R250",
    "bios_serial": "7XK2Q93",
    "bios_serial_is_placeholder": False,
    "device_key": "7XK2Q93",
    "device_key_source": "bios_serial",
    "chassis": "rack",
    "cpu": "Intel(R) Xeon(R) E-2314 CPU @ 2.80GHz",
    "cpu_cores": 4,
    "ram_gb": 16,
    "disks": [{"name": "/", "size_gb": 100.0, "free_gb": 40.0, "media": "ssd"}],
    "os": LINUX_OS,
    "uptime_seconds": 3600,
    "agent_version": "0.3.0",
    "mesh_node_id": "node//linux-abc",
}
# What the Linux agent may send in orbit.security (common spellings; app/linux.py accepts them).
LINUX_SEC = {
    "updates": {"pending": 14, "security": 3, "reboot_required": True, "last_upgrade_at": "2026-09-01T00:00:00Z"},
    "firewall": {"active": "inactive", "tool": "ufw"},
    "luks": {"volumes": [{"device": "/dev/nvme0n1p3", "mount": "/", "type": "crypt"}]},
    "sudo_members": ["admin", "ops", "dev1"],
}
# The same, as Orbit keeps it in Device.security.
SEC_STORED = {"antivirus": None, "windows_update": None, **linux.security_fields(LINUX_SEC)}
IPS = [{"interface": "eth0", "ip": "192.168.5.150", "prefix": 24, "mac": "52:54:00:12:34:56", "gateway": "192.168.5.1"}]


def item(hostid: str, key: str, value: Any, clock: int = NOW, value_type: int = 4) -> dict[str, Any]:
    return {
        "itemid": f"{hostid}-{key}",
        "hostid": hostid,
        "key_": key,
        "lastvalue": value if isinstance(value, str) else json.dumps(value),
        "lastclock": str(clock),
        "value_type": str(value_type),
    }


# ---- what Orbit knows about the OS -----------------------------------------------------------------------------


def test_os_family_and_is_linux() -> None:
    assert linux.os_family({"family": "linux", "name": "anything"}) == "linux"
    assert linux.os_family({"name": "Ubuntu 24.04.1 LTS"}) == "linux"
    assert linux.os_family({"name": "Debian GNU/Linux 12 (bookworm)"}) == "linux"
    assert linux.os_family({"name": "Rocky Linux 9.4 (Blue Onyx)"}) == "linux"
    assert linux.os_family({"name": "Microsoft Windows Server 2022 Standard"}) == "windows"
    assert linux.os_family({"name": "Windows 11 Pro"}) == "windows"
    for unknown in (None, {}, {"name": ""}, {"name": "FortiOS"}, "Ubuntu"):
        assert linux.os_family(unknown) is None
    assert linux.is_linux(Device(os={"family": "linux"})) and not linux.is_linux(Device(os=None))


def test_security_fields_accept_the_common_spellings() -> None:
    sec = linux.security_fields(LINUX_SEC)
    assert sec["linux_updates"] == {
        "pending_count": 14,
        "security_count": 3,
        "reboot_required": True,
        "last_upgrade_at": "2026-09-01T00:00:00Z",
        "manager": None,
    }
    assert sec["linux_firewall"] == {"enabled": False, "tool": "ufw"}
    assert sec["luks"] == {"root": "on", "volumes": [{"device": "/dev/nvme0n1p3", "mount": "/", "encrypted": True}]}
    assert [a["name"] for a in sec["local_admins"]] == ["admin", "ops", "dev1"]
    assert {a["source"] for a in sec["local_admins"]} == {"local"}
    # The documented names, booleans and a root flag work too.
    other = linux.security_fields(
        {
            "linux_updates": {"pending_count": 0, "security_count": 0, "manager": "dnf"},
            "linux_firewall": {"enabled": True, "tool": "firewalld"},
            "disk_encryption": {"root_encrypted": False},
            "local_admins": [{"name": "root", "kind": "user", "source": "local"}],
        }
    )
    assert other["linux_firewall"]["enabled"] is True and other["luks"]["root"] == "off"
    assert other["linux_updates"]["manager"] == "dnf"
    # A Windows-shaped firewall value is not a Linux firewall; junk becomes "unknown" / None, never an error.
    assert "linux_firewall" not in linux.security_fields({"firewall": {"domain": True, "private": True}})
    junk = linux.security_fields({"updates": "x", "linux_firewall": 5, "luks": {"root": "maybe"}, "sudo_members": None})
    assert junk == {
        "linux_updates": None,
        "linux_firewall": None,
        "luks": {"root": "unknown", "volumes": []},
        "local_admins": None,
    }


def test_the_linux_agents_own_security_shape() -> None:
    """What agent/linux/collectors/orbit_collect.py build_security sends (Ubuntu with ufw off and LUKS on root)."""
    agent_sec = {
        "platform": "linux",
        "antivirus": {"name": "ClamAV", "enabled": True, "up_to_date": None},
        "windows_update": None,
        "updates": {
            "manager": "apt",
            "pending_count": 7,
            "security_count": 2,
            "reboot_required": False,
            "last_installed_at": "2026-09-30T04:00:00Z",
            "lists_updated_at": None,
            "scanned_at": "2026-10-04T05:00:00Z",
            "error": None,
        },
        "bitlocker": None,
        "disk_encryption": {
            "system_drive": "on",
            "volumes": [
                {"name": "dm_crypt-0", "device": "dm-0", "mountpoints": ["/boot/efi", "/"], "protection": "on"}
            ],
            "reason": None,
        },
        "local_admins": [
            {"name": "ravi", "kind": "user", "source": "local", "sid": None, "uid": 1000, "via": ["sudo"]},
            {"name": "root", "kind": "user", "source": "local", "sid": None, "uid": 0, "via": ["root password set"]},
        ],
        "screen_lock": {"enabled": False, "timeout_seconds": None, "source": "policy"},
        "firewall": {"tool": "ufw", "enabled": False, "rules": 0, "input_policy": "ACCEPT"},
    }
    inv = map_inventory({"orbit.security": item("20009", "orbit.security", agent_sec)})
    sec = inv["security"]
    assert sec["antivirus"] is None and sec["windows_update"] is None and "screen_lock" not in sec
    assert sec["linux_updates"] == {
        "pending_count": 7,
        "security_count": 2,
        "reboot_required": False,
        "last_upgrade_at": "2026-09-30T04:00:00Z",
        "manager": "apt",
    }
    assert sec["luks"] == {"root": "on", "volumes": [{"device": "dm-0", "mount": "/", "encrypted": True}]}
    assert sec["linux_firewall"] == {"enabled": False, "tool": "ufw"}
    assert [a["name"] for a in sec["local_admins"]] == ["ravi", "root"]
    issues = kinds(risk.security_issues("pc", [], sec, {"chassis": "desktop"}, NOW_DT, linux=True))
    assert issues == {"updates_pending": "warning", "firewall_off": "warning"}
    # The firewall tool "unknown" is no tool name.
    assert linux.firewall({"tool": "unknown", "enabled": None})["tool"] is None  # type: ignore[index]


def test_desktop_signal() -> None:
    assert linux.desktop_signal({"desktop": "GNOME"}) is True
    assert linux.desktop_signal({"product_type": "workstation"}) is True
    assert linux.desktop_signal({"graphical": False}) is False
    assert linux.desktop_signal({}, [{"username": "ravi", "session_type": "wayland"}]) is True
    assert linux.desktop_signal({}, [{"username": "ravi", "session_type": "tty"}]) is None


# ---- mapping and sync ------------------------------------------------------------------------------------------


def test_map_inventory_of_a_linux_host() -> None:
    items = {
        "orbit.inventory": item("20001", "orbit.inventory", LINUX_INV),
        "orbit.security": item("20001", "orbit.security", LINUX_SEC),
        "orbit.ips": item("20001", "orbit.ips", IPS),
    }
    inv = map_inventory(items)
    assert inv["os"] == {
        "name": "Ubuntu 24.04.1 LTS",
        "version": "24.04",
        "build": "",
        "install_date": "2026-01-10T00:00:00Z",
        "last_boot_at": "2026-09-30T01:00:00Z",
        "family": "linux",
        "kernel": "6.8.0-45-generic",
        "desktop": None,
    }
    assert inv["device_key"] == "7XK2Q93" and inv["serial"] == "7XK2Q93" and inv["mesh_node_id"] == "node//linux-abc"
    assert inv["hardware"]["chassis"] == "rack" and inv["hardware"]["disks"][0]["name"] == "/"
    assert inv["security"]["antivirus"] is None and inv["security"]["windows_update"] is None
    assert inv["security"]["linux_updates"]["security_count"] == 3
    assert inv["security"]["linux_firewall"] == {"enabled": False, "tool": "ufw"}
    assert "bitlocker" not in inv["security"] and "firewall" not in inv["security"]
    assert inv["ips"][0]["interface"] == "eth0"
    # Security before the inventory (first sync): the Linux-only keys still tell it is Linux.
    early = map_inventory({"orbit.security": item("20001", "orbit.security", {"linux_updates": {"pending_count": 1}})})
    assert early["security"]["linux_updates"]["pending_count"] == 1 and early["security"]["antivirus"] is None


def test_live_values_and_nic_items_of_a_linux_host() -> None:
    now = datetime.fromtimestamp(NOW, UTC)
    items = {
        it["key_"]: it
        for it in (
            item("20001", "agent.ping", "1", value_type=3),
            item("20001", "vm.memory.size[pused]", "41.26", value_type=0),
            item("20001", "system.cpu.util", "12.3", value_type=0),
            item("20001", 'net.if.in["eth0"]', "800", value_type=3),
            item("20001", 'net.if.in["wlp2s0"]', "200", value_type=3),
            item("20001", 'net.if.out["eth0"]', "50", value_type=3),
        )
    }
    live = map_device_live(items, now)
    assert live.online == "online" and live.ram_pct == 41.3 and live.rx_bps == 1000 and live.tx_bps == 50
    # Data usage: the card name comes from the item tag (Linux interface name) and matches orbit.ips.
    raw = [
        {
            "itemid": "1",
            "hostid": "20001",
            "key_": 'net.if.in["enp3s0"]',
            "name": "Interface enp3s0: bits received",
            "tags": [{"tag": "interface", "value": "enp3s0"}],
            "delay": "1m",
            "value_type": "3",
        },
        {"itemid": "2", "hostid": "20001", "key_": 'net.if.out["eth0"]', "name": "Interface eth0: bits sent"},
    ]
    found = data_usage.index_if_items(raw)
    assert [(i.direction, i.label, i.delay) for i in found] == [("in", "enp3s0", 60), ("out", "eth0", 60)]
    d = Device(ips=[{"interface": "enp3s0", "ip": "192.168.5.150"}, {"interface": "eth0", "ip": "10.0.0.5"}])
    assert data_usage.match_card("enp3s0", data_usage.device_cards(d))["ip"] == "192.168.5.150"  # type: ignore[index]


def _transport(hosts: list[dict[str, Any]], items: list[dict[str, Any]]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        method, params = body["method"], body["params"]
        if method == "host.get":
            result: Any = hosts
        elif method == "item.get":
            result = [i for i in items if not params.get("hostids") or i["hostid"] in params["hostids"]]
        else:
            result = []
        return httpx.Response(200, json={"jsonrpc": "2.0", "result": result, "id": body["id"]})

    return httpx.MockTransport(handler)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Session]:
    engine = make_engine(db_url_for(tmp_path, "linux.db"))
    Base.metadata.create_all(engine)
    session = make_sessionmaker(engine)()
    yield session
    session.close()
    engine.dispose()


def test_sync_creates_pending_linux_devices_with_a_type_guess(db: Session) -> None:
    def inv(key: str, os_: dict[str, Any], chassis: str) -> dict[str, Any]:
        return {**LINUX_INV, "device_key": key, "bios_serial": key, "chassis": chassis, "os": os_}

    desktop_os = {**LINUX_OS, "product_type": "workstation", "desktop": "GNOME"}
    plain_os = {k: v for k, v in LINUX_OS.items() if k not in ("product_type", "desktop")}
    hosts = [
        {"hostid": str(h), "host": name, "name": name, "status": "0"}
        for h, name in ((20001, "ops-ubuntu-01"), (20002, "dev-laptop-07"), (20003, "lab-desk-02"), (20004, "vm-db"))
    ]
    items = [
        item("20001", "agent.ping", "1", value_type=3),
        item("20001", "orbit.inventory", inv("SRV1", LINUX_OS, "rack")),
        item("20001", "orbit.security", LINUX_SEC),
        item("20002", "agent.ping", "1", value_type=3),
        item("20002", "orbit.inventory", inv("LAP7", desktop_os, "laptop")),
        # No desktop data in the inventory, but a graphical session now: a PC.
        item("20003", "orbit.inventory", inv("DESK2", plain_os, "desktop")),
        item("20003", "orbit.users", {"users": [{"session_id": 2, "username": "ravi", "session_type": "x11"}]}),
        # A virtual machine whose agent says it has no desktop: a server.
        item("20004", "orbit.inventory", inv("VM9", {**plain_os, "graphical": False}, "vm")),
    ]
    client = ZabbixClient("http://zabbix.local", "T", transport=_transport(hosts, items))
    result = sync_hosts(db, client)
    assert result.created == 4
    by_key = {d.device_key: d for d in db.scalars(select(Device))}
    srv = by_key["SRV1"]
    assert (srv.state, srv.type, srv.type_guess_reason) == ("pending", "server", "Ubuntu 24.04.1 LTS, server edition")
    assert srv.os is not None and srv.os["family"] == "linux" and srv.os["kernel"] == "6.8.0-45-generic"
    assert srv.security is not None and srv.security["linux_firewall"]["enabled"] is False
    assert srv.mesh_node_id == "node//linux-abc" and srv.zabbix_host_id == "20001"
    assert (by_key["LAP7"].type, by_key["LAP7"].type_guess_reason) == ("pc", "Laptop, Ubuntu 24.04.1 LTS")
    assert (by_key["DESK2"].type, by_key["DESK2"].type_guess_reason) == ("pc", "Ubuntu 24.04.1 LTS with a desktop")
    assert (by_key["VM9"].type, by_key["VM9"].type_guess_reason) == ("server", "Ubuntu 24.04.1 LTS, no desktop session")
    assert all(linux.is_linux(d) for d in by_key.values())


def test_type_guess_rules_for_linux() -> None:
    def g(**kw: Any) -> tuple[str, str]:
        r = guess_device_type(os_family="linux", **kw)
        return r.type, r.reason

    assert g(os_name="Rocky Linux 9.4", product_type="server") == ("server", "Rocky Linux 9.4, server edition")
    assert g(os_name="Ubuntu Server 22.04") == ("server", "Ubuntu Server 22.04, server edition")
    assert g(os_name="Debian 12", chassis="rack", desktop=True) == ("server", "Rack chassis, Debian 12")
    assert g(os_name="Fedora 40", desktop=True) == ("pc", "Fedora 40 with a desktop")
    assert g(os_name="Debian 12", desktop=False) == ("server", "Debian 12, no desktop session")
    assert g(os_name="Debian 12", chassis="vm") == ("server", "Virtual machine, Debian 12")
    assert g(os_name="Debian 12", chassis="laptop") == ("pc", "Laptop, Debian 12")
    assert g(os_name="Debian 12", chassis="desktop") == ("pc", "Debian 12 (desktop not reported)")
    # Never an RDP server or shared PC, whatever the sessions say (that is Windows Remote Desktop).
    r = guess_device_type(os_family="linux", os_name="Debian 12", rdp_role=True, users_seen=5, rdp_users=3)
    assert r.type == "pc"
    # Windows devices keep their rules.
    assert guess_device_type(os_name="Windows 11 Pro", product_type="workstation").type == "pc"


# ---- security rules --------------------------------------------------------------------------------------------

NOW_DT = datetime(2026, 10, 4, 6, 0, tzinfo=UTC)


def kinds(issues: list[dict[str, Any]]) -> dict[str, str]:
    return {i["kind"]: i["severity"] for i in issues}


def test_linux_rules_and_no_windows_only_rules() -> None:
    hw = {"chassis": "rack", "disks": [{"name": "/", "size_gb": 100, "free_gb": 40}]}
    # Windows-only data next to the Linux data (e.g. a reinstalled device): never a Windows issue on Linux.
    windows_bits = {
        "antivirus": {"name": "X", "enabled": False, "up_to_date": False},
        "windows_update": {"pending_count": 40, "last_installed_at": None},
        "bitlocker": {"system_drive": "off", "volumes": []},
        "screen_lock": {"enabled": False},
        "firewall": {"domain": False, "private": False, "public": False},
    }
    issues = risk.security_issues(
        "server", [], {**SEC_STORED, **windows_bits}, hw, NOW_DT, activation={"status": "unlicensed"}, linux=True
    )
    # 3 security updates, last upgrade 33 days ago: critical; ufw off; 3 sudo members; root on LUKS: no disk issue.
    assert kinds(issues) == {"updates_pending": "critical", "firewall_off": "warning", "too_many_admins": "warning"}
    upd = next(i for i in issues if i["kind"] == "updates_pending")
    assert upd["title"] == "3 security updates pending"
    assert "(14 package updates in all)" in upd["detail"] and "restart is needed" in upd["detail"]
    assert next(i for i in issues if i["kind"] == "firewall_off")["title"] == "Firewall off (ufw)"
    assert next(i for i in issues if i["kind"] == "too_many_admins")["title"] == "3 accounts can use sudo"
    # The same data on a Windows device: the Windows rules, none of the Linux ones.
    win = kinds(risk.security_issues("server", [], {**SEC_STORED, **windows_bits}, hw, NOW_DT))
    assert "antivirus_off" in win and "screen_lock_off" in win and win["updates_pending"] == "critical"


def test_linux_update_and_encryption_severities() -> None:
    def issues(sec: dict[str, Any], dtype: str = "server", chassis: str = "rack") -> dict[str, str]:
        return kinds(risk.linux_issues(dtype, sec, {"chassis": chassis}, NOW_DT))

    recent = "2026-10-01T00:00:00Z"
    assert issues({"linux_updates": {"pending_count": 4, "security_count": 2, "last_upgrade_at": recent}}) == {
        "updates_pending": "warning"
    }
    # The distribution can't tell security updates apart: every pending update counts (10+: critical).
    assert issues({"linux_updates": {"pending_count": 12, "security_count": None}}) == {"updates_pending": "critical"}
    # Only non-security updates: info.
    only_other = risk.linux_issues("pc", {"linux_updates": {"pending_count": 5, "security_count": 0}}, {}, NOW_DT)
    assert [(i["severity"], i["title"]) for i in only_other] == [
        ("info", "5 package updates pending (none for security)")
    ]
    assert issues({"linux_updates": {"pending_count": 0, "security_count": 0}}) == {}
    # No LUKS: info on a server or desktop, warning on a laptop.
    off = {"luks": {"root": "off", "volumes": []}}
    assert issues(off) == {"disk_not_encrypted": "info"}
    assert issues(off, "pc", "desktop") == {"disk_not_encrypted": "info"}
    assert issues(off, "pc", "laptop") == {"disk_not_encrypted": "warning"}
    # Unknown or not reported: no issue.
    assert issues({"luks": {"root": "unknown"}, "linux_firewall": {"enabled": None}}) == {}
    assert risk.linux_updates_state({}) == "unknown" and risk.linux_firewall_state({}) == "not_reported"
    assert risk.linux_encryption_state({"luks": {"root": "on"}}) == "on"


# ---- the dashboard (demo app with Linux devices added) ------------------------------------------------------------


def add_linux(
    c: TestClient,
    hostname: str,
    dtype: str = "server",
    *,
    chassis: str = "rack",
    room: tuple[str, str] = ("HO", "SR"),
    ip: str = "192.168.5.150",
    security: dict[str, Any] | None = None,
    agent_version: str = "0.3.0",
) -> int:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        r = db.scalar(
            select(Room).join(Branch, Branch.id == Room.branch_id).where(Branch.code == room[0], Room.code == room[1])
        )
        assert r is not None
        d = Device(
            device_key=f"LNX-{hostname}",
            serial=f"LNX-{hostname}",
            hostname=hostname,
            type=dtype,
            state="approved",
            room_id=r.id,
            discovered_by="agent",
            primary_ip=ip,
            agent_version=agent_version,
            os={k: v for k, v in LINUX_OS.items() if k != "product_type"} | {"build": ""},
            hardware={
                "manufacturer": "Dell Inc.",
                "model": "PowerEdge R250",
                "cpu": "Xeon",
                "cpu_cores": 4,
                "ram_gb": 16,
                "disks": [{"name": "/", "size_gb": 100.0, "free_gb": 40.0, "media": "ssd"}],
                "bios_serial": hostname,
                "chassis": chassis,
            },
            ips=[{**IPS[0], "ip": ip}],
            open_ports=[{"proto": "tcp", "port": 22, "address": "0.0.0.0", "process": "sshd"}],
            software=[{"name": "openssh-server", "version": "1:9.6p1", "publisher": "Ubuntu", "installed_on": None}],
            security=SEC_STORED if security is None else security,
            approved_at=utcnow(),
            last_seen_at=utcnow(),
        )
        db.add(d)
        db.commit()
        return int(d.id)


def test_device_page_list_and_security_page(admin: TestClient) -> None:
    srv = add_linux(admin, "ops-ubuntu-01")
    lap = add_linux(
        admin,
        "dev-laptop-07",
        "pc",
        chassis="laptop",
        room=("HO", "R1"),
        ip="192.168.5.151",
        security={**SEC_STORED, "luks": {"root": "off", "volumes": []}},
    )

    d = admin.get(f"/api/devices/{srv}").json()
    assert d["os_family"] == "linux" and d["os"]["family"] == "linux" and d["os"]["kernel"] == "6.8.0-45-generic"
    assert d["remote"]["rdp_address"] is None  # no Remote Desktop on Linux: MeshCentral's desktop / terminal instead
    assert d["windows_activation"] is None and d["antivirus"] is None
    assert d["security"]["linux_updates"]["security_count"] == 3 and d["security"]["luks"]["root"] == "on"
    assert set(kinds(d["security_issues"])) == {"updates_pending", "firewall_off", "too_many_admins"}

    rows = {r["hostname"]: r for r in admin.get("/api/devices", params={"limit": 500}).json()["items"]}
    assert rows["dev-laptop-07"]["os_family"] == "linux" and rows["dev-laptop-07"]["antivirus"] is None
    assert rows["HO-R1-PC01"]["os_family"] == "windows"

    s = admin.get("/api/security").json()
    t = s["totals"]
    assert t["linux"] == 2
    # Linux devices count only where their rule applies.
    assert sum(s["antivirus"].values()) == t["devices"] - 2
    assert sum(s["activation"].values()) == t["devices"] - 2
    lock = {k: v for k, v in s["screen_lock"].items() if k != "max_minutes"}
    assert sum(lock.values()) == t["devices"] - 2
    assert sum(s["updates"].values()) == t["devices"]
    assert sum(v for k, v in s["firewall"].items()) == t["devices"]
    assert sum(v for k, v in s["encryption"].items()) == t["devices"]
    linux_issues = [i for i in s["issues"] if i["device_id"] in (srv, lap)]
    assert {i["kind"] for i in linux_issues} <= {
        "updates_pending",
        "firewall_off",
        "too_many_admins",
        "disk_not_encrypted",
    }
    assert ("disk_not_encrypted", "warning") in {
        (i["kind"], i["severity"]) for i in linux_issues if i["device_id"] == lap
    }
    # "Not reported" lists: a Linux device never sits in "antivirus not reported"; its updates did report.
    page = {"limit": 500, "not_reported": "antivirus"}
    names = [r["hostname"] for r in admin.get("/api/devices", params=page).json()["items"]]
    assert "ops-ubuntu-01" not in names
    page = {"limit": 500, "not_reported": "updates"}
    names = [r["hostname"] for r in admin.get("/api/devices", params=page).json()["items"]]
    assert "ops-ubuntu-01" not in names


def test_windows_only_actions_are_refused_for_linux(admin: TestClient) -> None:
    srv = add_linux(admin, "ops-ubuntu-01")
    link_devices(admin, ["ops-ubuntu-01", "HO-R1-PC01"])
    # Before any password: the refusal needs no step-up, and every refusal is audited with the reason.
    r = admin.post(f"/api/devices/{srv}/screenshot")
    assert r.status_code == 409 and r.json()["code"] == "windows_only"
    assert "Remote and choose Desktop" in r.json()["detail"]
    assert audit_rows(admin, "remote.screenshot")[-1]["reason"] == "windows_only"
    step_up(admin, DEV_ADMIN_PASSWORD)
    pc = dev_id(admin, "HO-R1-PC01")
    r = admin.post("/api/messages", json={"device_ids": [pc, srv], "text": "Hello"})
    assert r.status_code == 409 and r.json()["code"] == "windows_only" and "ops-ubuntu-01" in r.json()["detail"]
    r = admin.post("/api/windows-updates", json={"device_ids": [srv]})
    assert r.status_code == 409 and r.json()["code"] == "windows_only" and "apt-get upgrade" in r.json()["detail"]
    package = admin.get("/api/software").json()["items"][0]["id"]
    r = admin.post(f"/api/software/{package}/install", json={"device_ids": [srv]})
    assert r.status_code == 409 and r.json()["code"] == "windows_only"
    assert [a["reason"] for a in audit_rows(admin, "software.install")][-1] == "windows_only"

    # A room or branch leaves its Linux devices out of messages and Windows updates.
    ho_sr = admin.get("/api/tree").json()
    sr_room = next(r["id"] for b in ho_sr if b["code"] == "HO" for r in b["rooms"] if r["code"] == "SR")
    r = admin.post("/api/messages", json={"room_ids": [sr_room], "text": "Server room notice"})
    if r.status_code == 201:
        assert srv not in [t["device_id"] for t in admin.get(f"/api/jobs/{r.json()['id']}").json()["targets"]]
    else:  # the room has only the Linux device
        assert r.status_code == 422 and "No PCs with the Orbit agent" in r.json()["detail"]

    # The pickers: Windows-only rights never list Linux devices; scripts and power list them with their OS.
    for right in ("messages.send", "updates.install", "software.install", "remote.screenshot"):
        ids = [x["id"] for x in admin.get("/api/control/devices", params={"right": right}).json()["items"]]
        assert srv not in ids and pc in ids, right
    for right in ("scripts.run", "power.control"):
        items = {x["id"]: x for x in admin.get("/api/control/devices", params={"right": right}).json()["items"]}
        assert items[srv]["os_family"] == "linux" and items[pc]["os_family"] == "windows", right
    assert srv not in [x["id"] for x in admin.get("/api/windows-updates").json()["items"]]


def test_bash_scripts_run_only_on_linux(admin: TestClient) -> None:
    srv = add_linux(admin, "ops-ubuntu-01")
    mesh = link_devices(admin, ["ops-ubuntu-01", "HO-R1-PC01"])
    pc = dev_id(admin, "HO-R1-PC01")
    bash = admin.post(
        "/api/scripts", json={"name": "Disk use (Linux)", "shell": "bash", "body": "df -h /\n", "timeout_seconds": 60}
    ).json()
    assert bash["shell"] == "bash"
    ps = admin.post("/api/scripts", json={"name": "Disk use (Windows)", "shell": "powershell", "body": "Get-PSDrive C"})
    step_up(admin, DEV_ADMIN_PASSWORD)
    r = admin.post(f"/api/scripts/{bash['id']}/run", json={"device_ids": [srv, pc]})
    assert r.status_code == 409 and r.json()["code"] == "wrong_os"
    assert r.json()["detail"] == "This is a bash script: it runs only on Linux devices. Not Linux: HO-R1-PC01"
    assert audit_rows(admin, "script.run")[-1]["reason"] == "wrong_os"
    r = admin.post(f"/api/scripts/{ps.json()['id']}/run", json={"device_ids": [srv]})
    assert r.status_code == 409 and "Linux devices: ops-ubuntu-01 (use a bash script)" in r.json()["detail"]

    r = admin.post(f"/api/scripts/{bash['id']}/run", json={"device_ids": [srv]})
    assert r.status_code == 201, r.text
    run_jobs(admin)
    call = mesh.calls_of("run_command")[-1]
    assert call.node_ids == [node_of(admin, "ops-ubuntu-01")] and call.args["shell"] == "bash"
    assert call.args["script"] == "df -h /\n"
    t = admin.get(f"/api/jobs/{r.json()['id']}").json()["targets"][0]
    assert t["status"] == "ok"


@pytest.fixture
def quiet(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nobody logged in anywhere, and a Saturday (no market): the power guard rules let everything through."""
    monkeypatch.setattr(admin.app.state.provider, "users", lambda devices: {})  # type: ignore[attr-defined]
    monkeypatch.setattr(power, "utcnow", lambda: SATURDAY)


def test_power_on_linux_runs_shutdown_in_bash(admin: TestClient, quiet: None) -> None:
    srv = add_linux(admin, "ops-ubuntu-01")
    mesh = link_devices(admin, ["ops-ubuntu-01"])
    node = node_of(admin, "ops-ubuntu-01")
    step_up(admin, DEV_ADMIN_PASSWORD)

    r = admin.post(f"/api/devices/{srv}/power", json={"action": "restart"})
    assert r.status_code == 201, r.text
    run_jobs(admin)
    call = mesh.calls_of("run_command")[-1]
    assert call.args["shell"] == "bash" and call.args["as_user"] is False
    assert "shutdown -r +5 'IT will restart this PC in 5 minutes. Save your work.'" in call.args["script"]
    assert "/run/systemd/shutdown/scheduled" in call.args["script"]
    t = admin.get(f"/api/jobs/{r.json()['id']}").json()["targets"][0]
    assert (t["status"], t["output"]) == ("ok", "Restarting in 5 min (the logged-in users get a warning)")

    # A pending one: the same plain reason as on Windows. Linux's own refusal names Linux.
    mesh.outputs[node] = CommandResult(ok=True, output="ORBIT-EXIT 1190\n")
    r = admin.post(f"/api/devices/{srv}/power", json={"action": "shutdown", "warn_minutes": 2})
    run_jobs(admin)
    assert "shutdown -h +2 " in mesh.calls_of("run_command")[-1].args["script"]
    t = admin.get(f"/api/jobs/{r.json()['id']}").json()["targets"][0]
    assert t["reason"] == "A restart or shutdown is already pending on this PC (cancel it first)"
    mesh.outputs[node] = CommandResult(ok=True, output="ORBIT-EXIT 1\n")
    r = admin.post(f"/api/devices/{srv}/power", json={"action": "restart"})
    run_jobs(admin)
    assert admin.get(f"/api/jobs/{r.json()['id']}").json()["targets"][0]["reason"] == (
        "Linux refused the shutdown command (exit code 1)"
    )

    # Cancel: shutdown -c; nothing pending is fine.
    mesh.outputs[node] = CommandResult(ok=True, output="ORBIT-EXIT 1116\n")
    r = admin.post(f"/api/devices/{srv}/power", json={"action": "cancel"})
    run_jobs(admin)
    call = mesh.calls_of("run_command")[-1]
    assert call.args["shell"] == "bash" and "shutdown -c" in call.args["script"]
    assert admin.get(f"/api/jobs/{r.json()['id']}").json()["targets"][0]["output"] == "Nothing to cancel"

    # At once: MeshCentral's own power action, like on Windows.
    r = admin.post(f"/api/devices/{srv}/power", json={"action": "shutdown", "warn_minutes": 0})
    run_jobs(admin)
    assert mesh.calls_of("power")[-1].args["action"] == "shutdown" and mesh.calls_of("power")[-1].node_ids == [node]


def test_bash_launcher_and_meshcentral_request(tmp_path: Path) -> None:
    marker = "ORBIT-EXIT-abc123="
    line = build_launcher("echo 'hi there'\r\nexit 3\n", "bash", marker)
    assert "\n" not in line and line.startswith("c=1;f=$(mktemp /tmp/orbit-XXXXXXXXXX)&&")
    b64 = re.search(r"printf '%s' '([A-Za-z0-9+/=]+)'\|base64 -d", line)
    assert b64 is not None and base64.b64decode(b64.group(1)) == b"echo 'hi there'\nexit 3\n"
    assert line.endswith("echo;echo 'ORBIT-EXIT-abc123='\"$c\"")
    assert 'bash "$f"' in line and "</dev/null 2>&1" in line and 'rm -f "$f"' in line
    assert parse_command_output("Filesystem  Size\n\nORBIT-EXIT-abc123=0\n", marker) == ("Filesystem  Size", 0)

    key = bytes(range(80))
    with FakeMeshCentral(key) as mc:
        settings = make_settings(
            tmp_path, data_source="zabbix", mesh_url=mc.url, mesh_token_key=key.hex(), mesh_user="orbitadmin"
        )
        result = MeshClient(settings, connect_timeout=2, call_timeout=1).run_command(
            PC1, "uname -a\n", shell="bash", timeout_seconds=5
        )
        sent = [m for m in mc.received if m["action"] == "runcommands"][-1]
        assert sent["type"] == 3  # MeshCentral's Linux shell
        assert mc.scripts[-1] == ("uname -a\n", "bash")
        assert result.ok and result.output == "ran (bash): uname -a"


def test_remote_link_and_agent_updates_for_linux(admin: TestClient) -> None:
    srv = add_linux(admin, "ops-ubuntu-01", agent_version="0.1.0")
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.get(Device, srv)
        assert d is not None
        # Any Linux agent version reports the MeshCentral id: the "older than 0.2.1" hint is Windows-only.
        assert mesh_link(db, d).reason == (
            "The Orbit agent hasn't reported a MeshCentral id yet: is the MeshCentral agent installed on this server?"
        )
        assert srv not in [x.id for x in agent_devices(db)]  # automatic agent updates: Windows only
    step_up(admin, DEV_ADMIN_PASSWORD)
    r = admin.post("/api/agent-updates/rollouts", json={"version": "0.2.0", "target": "devices", "target_ids": [srv]})
    assert r.status_code == 422 and "Unknown Windows devices with the Orbit agent" in r.json()["detail"]


# ---- the Linux installer download ----------------------------------------------------------------------------


@pytest.fixture
def inst(tmp_path: Path) -> Iterator[TestClient]:
    settings = make_settings(tmp_path, agent_installer_dir=str(tmp_path / "installer"))
    with TestClient(create_app(settings), base_url="http://testserver") as client:
        assert (
            client.post("/api/auth/login", json={"username": "admin", "password": DEV_ADMIN_PASSWORD}).status_code
            == 200
        )
        yield client


def put(c: TestClient, name: str, content: bytes | None = None) -> bytes:
    folder = Path(c.app.state.settings.agent_installer_dir)  # type: ignore[attr-defined]
    folder.mkdir(parents=True, exist_ok=True)
    data = content if content is not None else f"fake-{name}".encode() * 50
    (folder / name).write_bytes(data)
    return data


def test_installer_info_lists_the_linux_tarball(inst: TestClient) -> None:
    body = inst.get("/api/agent-installer").json()
    assert body["linux"]["available"] is False and "New-OrbitLinuxInstaller.ps1 -Upload" in body["linux"]["reason"]
    put(inst, "Orbit-Agent-Installer-0.2.5.zip")
    put(inst, "Orbit-Agent-Linux-0.2.9.tar.gz")
    newest = put(inst, "Orbit-Agent-Linux-0.3.0.tar.gz")
    put(inst, "Orbit-Agent-Linux-latest.tar.gz")  # not a version: ignored
    body = inst.get("/api/agent-installer").json()
    assert body["version"] == "0.2.5" and body["filename"] == "Orbit-Agent-Installer-0.2.5.zip"
    lx = body["linux"]
    assert (lx["available"], lx["version"], lx["filename"]) == (True, "0.3.0", "Orbit-Agent-Linux-0.3.0.tar.gz")
    assert lx["sha256"] == hashlib.sha256(newest).hexdigest() and lx["size_bytes"] == len(newest)
    # Only a Linux tarball, no Windows zip: still offered.
    folder = Path(inst.app.state.settings.agent_installer_dir)  # type: ignore[attr-defined]
    (folder / "Orbit-Agent-Installer-0.2.5.zip").unlink()
    body = inst.get("/api/agent-installer").json()
    assert body["available"] is False and body["linux"]["version"] == "0.3.0"


def test_linux_download_and_link(inst: TestClient) -> None:
    zip_data = put(inst, "Orbit-Agent-Installer-0.2.5.zip")
    tar_data = put(inst, "Orbit-Agent-Linux-0.3.0.tar.gz")
    r = inst.get("/api/agent-installer/download", params={"os": "linux"})
    assert r.status_code == 200 and r.content == tar_data
    assert r.headers["content-type"] == "application/gzip"
    assert 'filename="Orbit-Agent-Linux-0.3.0.tar.gz"' in r.headers["content-disposition"]
    assert inst.get("/api/agent-installer/download").content == zip_data  # the default stays the Windows zip
    row = audit_rows(inst, "agent.installer_download")[-2]
    assert row["os"] == "linux" and row["filename"] == "Orbit-Agent-Linux-0.3.0.tar.gz"

    link = inst.post("/api/agent-installer/link", json={"os": "linux"}).json()
    assert link["filename"] == "Orbit-Agent-Linux-0.3.0.tar.gz" and link["version"] == "0.3.0"
    anon = new_client(inst)
    d = anon.get(link["url"])
    assert d.status_code == 200 and d.content == tar_data
    # A newer tarball doesn't change the link; the zip link still serves the zip.
    put(inst, "Orbit-Agent-Linux-0.3.1.tar.gz")
    assert anon.get(link["url"]).content == tar_data
    zip_link = inst.post("/api/agent-installer/link", json={}).json()
    assert anon.get(zip_link["url"]).content == zip_data
    # Gone from the server: a plain 404.
    (Path(inst.app.state.settings.agent_installer_dir) / "Orbit-Agent-Linux-0.3.0.tar.gz").unlink()  # type: ignore[attr-defined]
    gone = anon.get(link["url"])
    assert gone.status_code == 404 and "Linux installer 0.3.0" in gone.json()["detail"]
    # Super admins may pick a version; a missing one is a 404 that names it.
    r = inst.get("/api/agent-installer/download", params={"os": "linux", "version": "0.2.0"})
    assert r.status_code == 404 and "Linux installer 0.2.0" in r.json()["detail"]
    assert inst.get("/api/agent-installer/download", params={"os": "mac"}).status_code == 422


def test_linux_installer_rights(inst: TestClient) -> None:
    put(inst, "Orbit-Agent-Linux-0.3.0.tar.gz")
    viewer = staff_client(inst, "viewer", ["devices.view"], {"all": True, "branch_ids": [], "room_ids": []})
    assert viewer.get("/api/agent-installer/download", params={"os": "linux"}).status_code == 403
    assert viewer.post("/api/agent-installer/link", json={"os": "linux"}).status_code == 403
    assert new_client(inst).get("/api/agent-installer/download", params={"os": "linux"}).status_code == 401
    installer = staff_client(
        inst, "installer", ["devices.view", "devices.install"], {"all": True, "branch_ids": [], "room_ids": []}
    )
    assert installer.get("/api/agent-installer/download", params={"os": "linux"}).status_code == 200
    r = installer.get("/api/agent-installer/download", params={"os": "linux", "version": "0.3.0"})
    assert r.status_code == 403  # another version: super admins only


# ---- the Zabbix template and the auto-registration action ---------------------------------------------------


def _template_keys(path: Path, name: str) -> tuple[dict[str, Any], set[str]]:
    yaml = pytest.importorskip("yaml")
    doc = yaml.safe_load(path.read_text("utf-8"))
    tpl = next(t for t in doc["zabbix_export"]["templates"] if t["template"] == name)
    return tpl, {i["key"] for i in tpl.get("items", [])}


def test_linux_template_has_the_windows_keys() -> None:
    zbx = REPO / "infra" / "zabbix"
    lt, lkeys = _template_keys(zbx / "orbit-linux-template.yaml", "Orbit Linux")
    wt, wkeys = _template_keys(zbx / "orbit-windows-template.yaml", "Orbit Windows")
    # Phase 3 restrictions (Windows policy engine); work hours / app usage and PC events (the Windows session helper
    # and event logs), and the copy-paste report (the Windows tray app): the Linux agent has none of them
    # (agent/linux/zabbix/zabbix_agent2.d/orbit-linux.conf). Wake readiness (orbit.power) reads Windows' network card
    # and power settings; T11: antivirus versus PC Helper (Windows Security).
    windows_only = {"orbit.policy", "orbit.activity", "orbit.events", "orbit.clipboard", "orbit.power", "orbit.antivirus"}
    assert lkeys == wkeys - windows_only
    witems = {i["key"]: i for i in wt["items"]}
    for i in lt["items"]:  # same intervals, timeouts and value types as on Windows
        w = witems[i["key"]]
        assert (i.get("delay"), i.get("timeout"), i.get("value_type")) == (
            w.get("delay"),
            w.get("timeout"),
            w.get("value_type"),
        ), i["key"]
    [rule] = lt["discovery_rules"]
    assert rule["key"] == "net.if.discovery"
    assert {p["key"] for p in rule["item_prototypes"]} == {'net.if.in["{#IFNAME}"]', 'net.if.out["{#IFNAME}"]'}
    assert all({"tag": "interface", "value": "{#IFNAME}"} in p["tags"] for p in rule["item_prototypes"])
    text = (zbx / "orbit-linux-template.yaml").read_text("utf-8")
    assert "/Orbit Windows/" not in text and text.count("/Orbit Linux/") == 3
    uuids = re.findall(r"uuid: ([0-9a-f]{32})\b", text)
    others = "".join(p.read_text("utf-8") for p in zbx.glob("*.yaml") if p.name != "orbit-linux-template.yaml")
    assert len(uuids) == len(set(uuids))
    assert set(uuids) & set(re.findall(r"uuid: ([0-9a-f]{32})\b", others)) == {"c8cc10bdc7924314bbfe54b691bd2a1b"}
    macro = next(m["value"] for m in lt["macros"] if m["macro"] == "{$ORBIT.NET.IF.NOT_MATCHES}")
    for skipped in ("lo", "docker0", "veth12ab", "virbr0", "tun0", "wg0", "br-1a2b3c"):
        assert re.match(macro, skipped), skipped
    for kept in ("eth0", "enp3s0", "wlp2s0", "ens192", "bond0"):
        assert not re.match(macro, kept), kept
    # The Linux agent serves every orbit.* key (a UserParameter) and allows every built-in one.
    agent = REPO / "agent" / "linux" / "zabbix"
    params = agent / "zabbix_agent2.d" / "orbit-linux.conf"
    if params.exists():
        served = set(re.findall(r"^UserParameter=([^,]+),", params.read_text("utf-8"), re.MULTILINE))
        dependent = {i["key"] for i in lt["items"] if i.get("type") == "DEPENDENT"}
        assert {k for k in lkeys if k.startswith("orbit.")} - dependent <= served
        allow = re.findall(r"^AllowKey=(.+)$", (agent / "zabbix_agent2.conf.template").read_text("utf-8"), re.MULTILINE)
        builtin = (
            {k for k in lkeys if not k.startswith("orbit.")}
            | {rule["key"]}
            | {p["key"] for p in rule["item_prototypes"]}
        )
        for key in builtin:
            assert any(key == a or (a.endswith("[*]") and key.startswith(a[:-3] + "[")) for a in allow), (
                f"{key} is not allowed by the Linux agent"
            )


def _autoreg() -> ModuleType:
    spec = importlib.util.spec_from_file_location("orbit_autoreg", REPO / "infra" / "zabbix" / "orbit_autoreg.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_autoregistration_action_for_linux() -> None:
    ar = _autoreg()
    actions: dict[str, dict[str, Any]] = {
        "Orbit - PCs": {
            "actionid": "7",
            "name": "Orbit - PCs",
            "filter": {
                "evaltype": "0",
                "conditions": [{"conditiontype": "24", "operator": "2", "value": "orbit;pc", "value2": ""}],
            },
        }
    }
    calls: list[tuple[str, Any]] = []

    def call(method: str, params: Any) -> Any:
        calls.append((method, params))
        if method == "template.get":
            return [{"templateid": "501"}]
        if method == "action.get":
            names = params["filter"]["name"]
            return [a for n, a in actions.items() if n in names]
        if method == "action.create":
            actions[params["name"]] = {"actionid": "9", **params}
            return {"actionids": ["9"]}
        if method == "action.update":
            actions["Orbit - PCs"]["filter"] = params["filter"]
            return {"actionids": [params["actionid"]]}
        raise AssertionError(method)

    ar.ensure_linux_actions(call, "12", log=lambda *a: None)
    created = next(p for m, p in calls if m == "action.create")
    assert created["name"] == "Orbit - Linux" and created["eventsource"] == 2
    assert created["filter"]["conditions"] == [{"conditiontype": 24, "operator": 2, "value": "orbit;linux"}]
    ops = {o["operationtype"]: o for o in created["operations"]}
    assert ops[4]["opgroup"] == [{"groupid": "12"}] and ops[6]["optemplate"] == [{"templateid": "501"}]
    assert ops[10]["opinventory"] == {"inventory_mode": 1} and 2 in ops
    update = next(p for m, p in calls if m == "action.update")
    assert update["filter"] == {
        "evaltype": 1,
        "conditions": [
            {"conditiontype": "24", "operator": "2", "value": "orbit;pc"},
            {"conditiontype": 24, "operator": 3, "value": "orbit;linux"},
        ],
    }
    # Safe to run again: nothing new.
    calls.clear()
    ar.ensure_linux_actions(call, "12", log=lambda *a: None)
    assert [m for m, _ in calls if m in ("action.create", "action.update")] == []
    # Zabbix "contains": Linux metadata never matches a Windows role, and the Linux action matches both Linux roles.
    for meta in ("orbit;linux;pc;key=ABC", "orbit;linux;server;key=XYZ"):
        assert all(role not in meta for role in ("orbit;pc", "orbit;server", "orbit;rdp_server", "orbit;orbit_vm"))
        assert ar.LINUX_META in meta
    assert ar.LINUX_META not in "orbit;pc;key=ABC"
