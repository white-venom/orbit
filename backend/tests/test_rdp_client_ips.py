"""RDP-connected PCs from the login history (audit 2026-09-28, real rows in tests/live_office.py):
- a session's client address is the one the server's logons came from (DESKTOP-E7RVTJK reports 192.168.0.70, its
  unlocks come from 192.168.72.5), never taken from another user, kept as reported when unsure;
- an agentless PC's "last seen" / "last used" follow logons from its address (DESKTOP-EGCKPSS showed "3d ago" while
  Pankaj unlocked from it today)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from live_office import E7, EGC, SERVER, TRADER, OfficeProvider, office_client, t
from sqlalchemy import delete, select

from app.models import Device, LogonEvent, RdpSession
from app.providers.base import DeviceLive, LiveSession
from app.rdp_clients import ClientIp, client_ips
from app.timeutil import utcnow

Env = tuple[TestClient, OfficeProvider, Any, dict[str, int]]


@pytest.fixture
def env(tmp_path: Path) -> Iterator[Env]:
    yield from office_client(tmp_path)


def _by_user(c: TestClient) -> dict[str, dict[str, Any]]:
    return {s["username"]: s for s in c.get("/api/rdp/sessions").json()["items"]}


def test_session_prefers_the_address_of_the_users_own_logons(env: Env) -> None:
    c, _provider, factory, ids = env
    rows = _by_user(c)
    admin = rows["Administrator"]
    # The unlocks of Administrator on this server came from 192.168.72.5; the client itself says 192.168.0.70.
    assert admin["client_name"] == E7 and admin["client_ip"] == "192.168.72.5"
    assert admin["client_ip_reported"] == "192.168.0.70"
    # SUJEET's reconnects come from the address the client reports: nothing to add.
    assert rows["SUJEET"]["client_ip"] == "192.168.5.68" and rows["SUJEET"]["client_ip_reported"] is None
    assert rows["SUJEET"]["client_device_id"] == ids[TRADER]
    # A disconnected session has no client at all.
    assert rows["Pankaj"]["client_ip"] is None and rows["Pankaj"]["client_ip_reported"] is None
    # Search finds a session by either address.
    assert [s["username"] for s in c.get("/api/rdp/sessions?q=192.168.0.70").json()["items"]] == ["Administrator"]
    assert [s["username"] for s in c.get("/api/rdp/sessions?q=192.168.72.5").json()["items"]] == ["Administrator"]

    # The agentless PC record uses that address, so "Install agent" picks the Orbit address of 192.168.72.x.
    with factory() as db:
        e7 = db.get(Device, ids[E7])
        assert e7 is not None and e7.primary_ip == "192.168.72.5"
        assert [i["ip"] for i in e7.ips or []] == ["192.168.72.5"]
        stored = db.scalar(select(RdpSession).where(RdpSession.username == "Administrator"))
        assert stored is not None and stored.client_ip == "192.168.0.70"  # the stored row keeps what the client said
    # The device pages show the same.
    detail = c.get(f"/api/devices/{ids[SERVER]}").json()
    assert {s["username"]: s["client_ip"] for s in detail["sessions"]}["Administrator"] == "192.168.72.5"
    assert c.get(f"/api/devices/{ids[E7]}").json()["primary_ip"] == "192.168.72.5"


def test_never_guesses_across_users(env: Env) -> None:
    c, _provider, factory, _ids = env
    with factory() as db:
        # Without Administrator's own unlocks only Pankaj's logons came from 192.168.72.5: not Administrator's PC.
        db.execute(delete(LogonEvent).where(LogonEvent.username == "Administrator", LogonEvent.logon_type == 7))
        db.commit()
    admin = _by_user(c)["Administrator"]
    assert admin["client_ip"] == "192.168.0.70" and admin["client_ip_reported"] is None


def test_unsure_keeps_the_reported_address(env: Env) -> None:
    c, provider, factory, _ids = env
    # The same user with a second session from another PC on that server: whose unlock was it?
    provider.host_sessions[SERVER] = [
        *provider.host_sessions[SERVER],
        LiveSession(7, "Administrator", "idle", t("2026-09-27 09:00:00"), "BR1-R1-PC01", "10.10.1.10", 900),
    ]
    rows = [s for s in c.get("/api/rdp/sessions").json()["items"] if s["username"] == "Administrator"]
    assert sorted((s["client_name"], s["client_ip"], s["client_ip_reported"]) for s in rows) == [
        ("BR1-R1-PC01", "10.10.1.10", None),
        (E7, "192.168.0.70", None),
    ]

    # An agent PC with another name has that address: the logon came from that PC, not from the session's client.
    provider.host_sessions[SERVER] = [s for s in provider.host_sessions[SERVER] if s.session_id != 7]
    c.get("/api/rdp/sessions")  # the second session ends
    with factory() as db:
        db.execute(delete(RdpSession).where(RdpSession.session_id == 7))  # forget it (it overlapped)
        db.add(
            Device(
                device_key="AGENT-72-5",
                serial="AGENT-72-5",
                hostname="TRADING-DESK-2",
                type="pc",
                state="approved",
                discovered_by="agent",
                primary_ip="192.168.72.5",
            )
        )
        db.commit()
    admin = _by_user(c)["Administrator"]
    assert admin["client_ip"] == "192.168.0.70" and admin["client_ip_reported"] is None


def test_ended_session_counts_only_logons_inside_it(env: Env) -> None:
    _c, _provider, factory, ids = env
    now = utcnow()
    with factory() as db:
        ended = RdpSession(
            server_id=ids[SERVER],
            session_id=9,
            username="Administrator",
            state="disconnected",
            client_name=E7,
            client_ip="192.168.0.70",
            logon_at=t("2026-09-24 13:00:00"),
            ended_at=t("2026-09-24 15:00:00"),
        )
        later = RdpSession(
            server_id=ids[SERVER],
            session_id=11,
            username="Administrator",
            state="active",
            client_name=E7,
            client_ip="192.168.0.70",
            logon_at=t("2026-09-26 00:00:00"),
        )
        db.add_all([ended, later])
        db.commit()
        got = client_ips(db, [ended, later], now)
        # 24 Sep 14:07 (inside the ended one) came from 192.168.72.5; so did the ones after 26 Sep.
        assert got == [ClientIp("192.168.72.5", "192.168.0.70"), ClientIp("192.168.72.5", "192.168.0.70")]
        # Loopback / missing addresses never replace the reported one.
        db.execute(delete(LogonEvent).where(LogonEvent.username == "Administrator", LogonEvent.logon_type == 7))
        db.add(
            LogonEvent(
                device_id=ids[SERVER],
                at=t("2026-09-24 14:30:00"),
                event="logon",
                username="Administrator",
                logon_type=7,
                source_ip="127.0.0.1",
                logon_id="0x1",
            )
        )
        db.commit()
        assert client_ips(db, [ended], now) == [ClientIp("192.168.0.70")]


def test_agentless_pc_last_seen_follows_logons_from_its_address(env: Env) -> None:
    c, provider, factory, ids = env
    pcs = {d["hostname"]: d for d in c.get("/api/devices?limit=500").json()["items"]}
    egc = pcs[EGC]
    # Pankaj unlocked a session on the shared PC from 192.168.5.101 today (type 7): last seen and last used.
    assert egc["last_seen_at"] == t("2026-09-28 06:15:40").strftime("%Y-%m-%dT%H:%M:%SZ")
    assert egc["last_input_at"] == egc["last_seen_at"]
    assert egc["online"] == "unknown"  # a logon alone never makes it "online": only an open session does
    detail = c.get(f"/api/devices/{ids[EGC]}").json()
    assert detail["last_seen_at"] == egc["last_seen_at"] and detail["online"] == "unknown"
    with factory() as db:  # the live refresh stored it
        stored = db.get(Device, ids[EGC])
        assert stored is not None and stored.last_seen_at == t("2026-09-28 06:15:40")

    # An agent device never takes it from logons: its agent is the truth.
    provider.live[TRADER] = DeviceLive(online="offline", last_seen_at=t("2026-09-28 09:00:00"))
    with factory() as db:
        trader = db.get(Device, ids[TRADER])
        assert trader is not None
        trader.last_seen_at = t("2026-09-28 09:00:00")
        db.commit()
    trader_row = {d["hostname"]: d for d in c.get("/api/devices?limit=500").json()["items"]}[TRADER]
    assert trader_row["last_seen_at"] == t("2026-09-28 09:00:00").strftime("%Y-%m-%dT%H:%M:%SZ")


def test_shared_address_gives_no_last_seen(env: Env) -> None:
    c, _provider, factory, ids = env
    with factory() as db:
        db.add(
            Device(
                device_key="SCAN-AA",
                serial="SCAN-AA",
                hostname="192.168.5.101",
                type="unknown",
                state="pending",
                discovered_by="scan",
                primary_ip="192.168.5.101",
            )
        )
        db.commit()
    egc = c.get(f"/api/devices/{ids[EGC]}").json()
    # Another device has 192.168.5.101 too: whose logon was it? The stored time stays.
    assert egc["last_seen_at"] == t("2026-09-25 09:59:40").strftime("%Y-%m-%dT%H:%M:%SZ")
    assert egc["last_input_at"] is None
