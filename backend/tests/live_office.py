"""The live office of 28 Sep 2026 as test data: the shared PC WIN-OBU4J742GQC (an RDP host), the agent PC
DESKTOP-1SN61KF (the trader PC, also an RDP client), the agentless RDP clients DESKTOP-EGCKPSS and DESKTOP-E7RVTJK,
the sessions on the shared PC and the logon events the agents sent. The times keep their real gaps (a reconnect 17 s
later, a logon and logoff in the same second) but are moved so the last one is an hour ago."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from conftest import login, make_settings
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.main import create_app
from app.models import Device, LogonEvent
from app.providers.base import DeviceLive, LiveSession, LiveUsers
from app.providers.demo import DemoProvider
from app.timeutil import utcnow

REAL_LAST = datetime(2026, 9, 28, 13, 10, tzinfo=UTC)
SHIFT = (utcnow() - timedelta(hours=1)) - REAL_LAST

SERVER = "WIN-OBU4J742GQC"
TRADER = "DESKTOP-1SN61KF"
EGC = "DESKTOP-EGCKPSS"
E7 = "DESKTOP-E7RVTJK"


def t(real: str) -> datetime:
    """A real UTC time from the live data ("2026-09-28 10:41:36"), moved like all the others."""
    return datetime.fromisoformat(real).replace(tzinfo=UTC) + SHIFT


# (machine, at UTC, event, user, logon type, source ip, source host, logon id): the real rows (ids 1-48).
EVENTS: list[tuple[str, str, str, str, int | None, str | None, str | None, str]] = [
    (SERVER, "2026-09-24 11:44:09", "logon", "SUJEET", 10, "192.168.5.68", SERVER, "0x29ed7cf6"),
    (SERVER, "2026-09-24 11:44:45", "failed", "SUJEET", 2, None, SERVER, ""),
    (SERVER, "2026-09-24 12:53:33", "logoff", "SUJEET", None, None, None, "0x29ed7cf6"),
    (SERVER, "2026-09-24 14:07:54", "logon", "Administrator", 7, "192.168.72.5", SERVER, "0x2e8d0994"),
    (SERVER, "2026-09-24 15:42:47", "logon", "Pankaj", 7, "192.168.72.5", SERVER, "0x312dc423"),
    (SERVER, "2026-09-24 16:11:29", "logon", "SUJEET", 10, "192.168.5.68", SERVER, "0x32120706"),
    (SERVER, "2026-09-24 16:37:38", "logon", "SUJEET", 10, "192.168.5.68", SERVER, "0x336bd4c3"),
    (SERVER, "2026-09-24 16:37:38", "logoff", "SUJEET", 10, None, None, "0x336bd4c3"),
    (SERVER, "2026-09-25 03:24:06", "logon", "Pankaj", 7, "192.168.5.101", SERVER, "0x487e6a21"),
    (SERVER, "2026-09-25 04:45:52", "logon", "SUJEET", 10, "192.168.5.68", SERVER, "0x4b3c5779"),
    (SERVER, "2026-09-25 04:45:52", "logoff", "SUJEET", 10, None, None, "0x4b3c5779"),
    (SERVER, "2026-09-25 05:25:40", "failed", "Administrator", 2, None, SERVER, ""),
    (SERVER, "2026-09-25 05:25:43", "failed", "Administrator", 2, None, SERVER, ""),
    (SERVER, "2026-09-25 05:35:50", "logon", "SUJEET", 10, "192.168.5.68", SERVER, "0x4dcedf84"),
    (SERVER, "2026-09-25 05:35:50", "logoff", "SUJEET", 10, None, None, "0x4dcedf84"),
    (SERVER, "2026-09-25 06:41:52", "failed", "SUJEET", 2, None, SERVER, ""),
    (SERVER, "2026-09-25 06:52:05", "failed", "Administrator", 2, None, SERVER, ""),
    (SERVER, "2026-09-25 06:52:18", "logon", "Administrator", 2, None, SERVER, "0x520dcba5"),
    (SERVER, "2026-09-25 08:27:26", "logon", "Administrator", 2, None, SERVER, "0x584177f1"),
    (SERVER, "2026-09-25 09:48:28", "logon", "Administrator", 2, None, SERVER, "0x60cb7b19"),
    (SERVER, "2026-09-25 12:08:26", "logon", "SUJEET", 10, "192.168.5.68", SERVER, "0x67db9f81"),
    (SERVER, "2026-09-25 12:08:27", "logoff", "SUJEET", 10, None, None, "0x67db9f81"),
    (SERVER, "2026-09-28 04:09:16", "logon", "Pankaj", 7, "192.168.5.101", SERVER, "0xf2a76b88"),
    (TRADER, "2026-09-28 04:55:01", "logon", "BSM", 2, None, TRADER, "0x21620"),
    (TRADER, "2026-09-28 04:55:41", "logon", "BSM", 2, None, TRADER, "0x148549"),
    (TRADER, "2026-09-28 04:55:41", "logoff", "BSM", 2, None, None, "0x14856d"),
    (TRADER, "2026-09-28 04:55:41", "logoff", "BSM", 2, None, None, "0x148549"),
    (SERVER, "2026-09-28 04:56:20", "logon", "SUJEET", 10, "192.168.5.68", SERVER, "0xf4b194d0"),
    (SERVER, "2026-09-28 04:56:20", "logoff", "SUJEET", 10, None, None, "0xf4b194d0"),
    (SERVER, "2026-09-28 05:17:50", "logon", "Pankaj", 10, "192.168.72.5", SERVER, "0xf6691243"),
    (SERVER, "2026-09-28 05:17:51", "logoff", "Pankaj", 10, None, None, "0xf6691243"),
    (SERVER, "2026-09-28 06:15:40", "logon", "Pankaj", 7, "192.168.5.101", SERVER, "0xffe71c1c"),
    (SERVER, "2026-09-28 06:36:08", "failed", "SUJEET", 2, None, SERVER, ""),
    (SERVER, "2026-09-28 06:36:31", "failed", "SUJEET", 2, None, SERVER, ""),
    (SERVER, "2026-09-28 06:57:01", "logon", "Administrator", 2, None, SERVER, "0x10210dfe9"),
    (TRADER, "2026-09-28 07:01:52", "failed", "BSM", 2, None, TRADER, ""),
    (SERVER, "2026-09-28 07:13:40", "failed", "Administrator", 2, None, SERVER, ""),
    (SERVER, "2026-09-28 07:13:46", "logon", "Administrator", 2, None, SERVER, "0x102c624c6"),
    (SERVER, "2026-09-28 08:05:56", "logon", "Administrator", 7, "192.168.72.5", SERVER, "0x10510620d"),
    (TRADER, "2026-09-28 10:37:23", "logoff", "BSM", None, None, None, "0x2175b"),
    (TRADER, "2026-09-28 10:37:58", "logon", "BSM", 2, None, TRADER, "0x6f607"),
    (SERVER, "2026-09-28 10:41:36", "logon", "SUJEET", 10, "192.168.5.68", SERVER, "0x110796ab9"),
    (SERVER, "2026-09-28 10:41:37", "logoff", "SUJEET", 10, None, None, "0x110796ab9"),
    (SERVER, "2026-09-28 10:41:53", "logon", "SUJEET", 10, "192.168.5.68", SERVER, "0x1107cd0a3"),
    (SERVER, "2026-09-28 10:41:53", "logoff", "SUJEET", 10, None, None, "0x1107cd0a3"),
    (SERVER, "2026-09-28 11:23:24", "logon", "Administrator", 7, "192.168.72.5", SERVER, "0x112597555"),
    (SERVER, "2026-09-28 12:28:06", "failed", "SUJEET", 2, None, SERVER, ""),
    (SERVER, "2026-09-28 13:09:49", "failed", "SUJEET", 2, None, SERVER, ""),
]


def sessions() -> list[LiveSession]:
    """The sessions on the shared PC (its orbit.users item): the client reports its own address."""
    return [
        LiveSession(1, "Administrator", "active", t("2026-09-22 22:07:36"), E7, "192.168.0.70", 20),
        LiveSession(3, "Pankaj", "disconnected", t("2026-09-22 22:18:17"), None, None, 4000),
        LiveSession(5, "SUJEET", "active", t("2026-09-24 16:11:29"), TRADER, "192.168.5.68", 5),
    ]


class OfficeProvider(DemoProvider):
    """Only what the test sets: live state per host name and sessions per RDP host (no demo data)."""

    def __init__(self) -> None:
        super().__init__()
        self.live: dict[str, DeviceLive] = {}
        self.host_sessions: dict[str, list[LiveSession]] = {SERVER: sessions()}

    def device_live(self, devices: list[Device]) -> dict[int, DeviceLive]:
        return {d.id: self.live.get(d.hostname, DeviceLive()) for d in devices}

    def sessions(self, servers: list[Device]) -> dict[int, list[LiveSession]]:
        return {d.id: list(self.host_sessions[d.hostname]) for d in servers if d.hostname in self.host_sessions}

    def users(self, devices: list[Device]) -> dict[int, LiveUsers]:
        return {}


def _device(hostname: str, **kw: Any) -> Device:
    base: dict[str, Any] = {
        "device_key": kw.pop("key", hostname),
        "serial": kw.pop("serial", hostname),
        "hostname": hostname,
        "state": "approved",
        "discovered_by": "agent",
    }
    base.update(kw)
    ip = base.get("primary_ip")
    if ip and "ips" not in base:
        base["ips"] = [{"interface": "Ethernet", "ip": ip, "prefix": 24, "mac": "", "gateway": None, "dhcp": False}]
    return Device(**base)


def add_office(db: Session) -> dict[str, int]:
    """The devices and logon events; returns device ids by host name (the retired record as "<name> (retired)")."""
    now = utcnow()
    devices = {
        SERVER: _device(
            SERVER, type="shared_pc", primary_ip="192.168.5.67", last_seen_at=now, last_online_state="online"
        ),
        EGC: _device(
            EGC,
            key="RDP-" + EGC,
            type="rdp_client",
            discovered_by="rdp",
            primary_ip="192.168.5.101",
            last_seen_at=t("2026-09-25 09:59:40"),
            last_online_state="unknown",
        ),
        TRADER + " (retired)": _device(
            TRADER,
            key="RDP-" + TRADER,
            type="rdp_client",
            discovered_by="rdp",
            state="retired",
            primary_ip="192.168.5.68",
            last_seen_at=t("2026-09-25 09:59:40"),
        ),
        TRADER: _device(TRADER, key="BIOS-TRADER", type="rdp_client", primary_ip="192.168.5.68", last_seen_at=now),
        E7: _device(
            E7,
            key="RDP-" + E7,
            type="rdp_client",
            discovered_by="rdp",
            state="pending",
            primary_ip="192.168.0.70",
            last_seen_at=t("2026-09-28 12:27:49"),
        ),
    }
    db.add_all(devices.values())
    db.flush()
    ids = {name: d.id for name, d in devices.items()}
    for host, at, event, user, ltype, ip, src, lid in EVENTS:
        db.add(
            LogonEvent(
                device_id=ids[host],
                at=t(at),
                event=event,
                username=user,
                domain=host,
                logon_type=ltype,
                source_ip=ip,
                source_host=src,
                logon_id=lid,
            )
        )
    db.commit()
    return ids


def office_client(tmp_path: Path) -> Iterator[tuple[TestClient, OfficeProvider, Any, dict[str, int]]]:
    """An Orbit with only the live office in it (no demo seed), logged in as the admin."""
    app = create_app(make_settings(tmp_path, auto_seed=False))
    with TestClient(app, base_url="http://testserver") as c:
        provider = OfficeProvider()
        app.state.provider = provider
        with app.state.sessionmaker() as db:
            ids = add_office(db)
        assert login(c).status_code == 200
        yield c, provider, app.state.sessionmaker, ids
