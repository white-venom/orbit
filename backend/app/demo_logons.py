"""Deterministic demo login history (req 24) for the last 14 days, written by the demo seed.

Office PCs: logon between 9 and 10 am IST, a lunch lock/unlock, logoff in the evening, Sundays off,
a few absent days, a few failed logons, now and then a password check (a program asking for the
user's password: a logon and logoff in the same second). RDP servers: Remote Desktop logons from the
branch PCs (source IP + host), and the odd failed "administrator" attempt. Shared PCs: see
_shared_pc_day."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from .models import Device
from .providers.demo import RDP_SERVER_COUNT, _h, branch_clients, rdp_server_name, user_for

IST = timedelta(hours=5, minutes=30)
DAYS = 14


def _logon_id(*parts: object) -> str:
    return f"0x{0x10000 + int(_h(*parts, 'lid') * 0xFFFFFF):x}"


def _row(device: Device, at: datetime, event: str, user: str, **extra: Any) -> dict[str, Any]:
    return {
        "device_id": device.id,
        "at": at,
        "event": event,
        "username": user,
        "domain": extra.get("domain", device.hostname),
        "logon_type": extra.get("logon_type"),
        "source_ip": extra.get("source_ip"),
        "source_host": extra.get("source_host"),
        "logon_id": extra.get("logon_id", ""),
    }


def _at(midnight: datetime, key: tuple[object, ...], start_min: int, span_min: int) -> datetime:
    minutes = start_min + int(_h(*key, "m") * span_min)
    return midnight + timedelta(minutes=minutes, seconds=int(_h(*key, "s") * 60))


def _office_day(d: Device, day: object, midnight: datetime) -> list[dict[str, Any]]:
    h = d.hostname
    if _h(h, "absent", day) < 0.08:
        return []
    user = user_for(h)
    rows: list[dict[str, Any]] = []
    logon = _at(midnight, (h, "in", day), 9 * 60, 60)
    if _h(h, "fail", day) < 0.06:
        rows.append(_row(d, logon - timedelta(seconds=40 + int(_h(h, "fs", day) * 120)), "failed", user, logon_type=2))
    lid = _logon_id(h, day)
    logon_type = 11 if _h(h, "cached", day) < 0.05 else 2
    rows.append(_row(d, logon, "logon", user, logon_type=logon_type, logon_id=lid))
    if _h(h, "lunch", day) < 0.85:
        lock = _at(midnight, (h, "lock", day), 13 * 60, 40)
        rows.append(_row(d, lock, "lock", user, logon_id=lid))
        unlock = lock + timedelta(minutes=25 + int(_h(h, "back", day) * 30), seconds=int(_h(h, "bs", day) * 60))
        rows.append(_row(d, unlock, "unlock", user, logon_id=lid))
    if _h(h, "uac", day) < 0.1:
        # A program asked for the user's password (UAC, a login prompt): Windows logs a logon that ends at once.
        at = _at(midnight, (h, "uac", day), 11 * 60, 90)
        cid = _logon_id(h, "uac", day)
        rows.append(_row(d, at, "logon", user, logon_type=2, logon_id=cid))
        rows.append(_row(d, at, "logoff", user, logon_type=2, logon_id=cid))
    rows.append(_row(d, _at(midnight, (h, "out", day), 18 * 60, 90), "logoff", user, logon_id=lid))
    return rows


def _rdp_day(server: Device, client: str, ip: str, day: object, midnight: datetime) -> list[dict[str, Any]]:
    if _h(client, "absent", day) < 0.08:
        return []
    user = user_for(client)
    src = {"source_ip": ip, "source_host": client, "domain": server.hostname}
    rows: list[dict[str, Any]] = []
    logon = _at(midnight, (client, "rdp", day), 9 * 60 + 15, 60)
    if _h(client, "rfail", day) < 0.04:
        rows.append(
            _row(
                server,
                logon - timedelta(seconds=30 + int(_h(client, "rfs", day) * 90)),
                "failed",
                user,
                logon_type=10,
                **src,
            )
        )
    lid = _logon_id(client, server.hostname, day)
    rows.append(_row(server, logon, "logon", user, logon_type=10, logon_id=lid, **src))
    rows.append(
        _row(
            server,
            _at(midnight, (client, "rdpout", day), 17 * 60 + 45, 75),
            "logoff",
            user,
            logon_type=10,
            logon_id=lid,
            **src,
        )
    )
    return rows


def _shared_pc_day(
    d: Device, client: Device | None, day: object, midnight: datetime, today: bool = False
) -> list[dict[str, Any]]:
    """A shared PC (Windows Server desktop): what the real agent sends there. The console logon's WorkstationName is
    the PC itself; an administrator's logon comes as two linked logon sessions (same second); a colleague works
    over Remote Desktop and later reconnects (a check logon that is logged off in the same second), on some days
    twice within a minute (a shaky connection). Today the colleague also mistypes the password on the session's lock
    screen once: Windows logs that as a failed console-type logon without a source."""
    h = d.hostname
    user = user_for(h)
    rows: list[dict[str, Any]] = []
    logon = _at(midnight, (h, "in", day), 9 * 60, 30)
    for n in range(2):  # linked logon sessions: filtered + elevated token
        rows.append(_row(d, logon, "logon", user, logon_type=2, source_host=h, logon_id=_logon_id(h, day, n)))
    if client is None:
        return rows
    src = {"source_ip": client.primary_ip, "source_host": h}
    rdp_user = "pankaj.ho"
    start = _at(midnight, (h, "rdp", day), 9 * 60 + 30, 30)
    rows.append(_row(d, start, "logon", rdp_user, logon_type=10, logon_id=_logon_id(h, "rdp", day), **src))
    back = _at(midnight, (h, "back", day), 14 * 60, 60)
    check = _logon_id(h, "back", day)
    rows.append(_row(d, back, "logon", rdp_user, logon_type=10, logon_id=check, **src))
    rows.append(_row(d, back, "logoff", rdp_user, logon_type=10, logon_id=check))
    if _h(h, "again", day) < 0.5:
        again = back + timedelta(seconds=10 + int(_h(h, "ag", day) * 40))
        check2 = _logon_id(h, "again", day)
        rows.append(_row(d, again, "logon", rdp_user, logon_type=10, logon_id=check2, **src))
        rows.append(_row(d, again, "logoff", rdp_user, logon_type=10, logon_id=check2))
    if today:
        wrong = midnight + timedelta(hours=11, minutes=10, seconds=int(_h(h, "wrong", day) * 60))
        rows.append(_row(d, wrong, "failed", rdp_user, logon_type=2, source_host=h))
    return rows


def demo_logon_rows(devices: list[Device], now: datetime, days: int = DAYS) -> list[dict[str, Any]]:
    by_name = {d.hostname: d for d in devices}
    agent = [d for d in devices if d.state == "approved" and d.discovered_by == "agent" and d.id is not None]
    it_pc = by_name.get("HO-R3-PC01")
    today = (now + IST).date()
    rows: list[dict[str, Any]] = []
    for back in range(days - 1, -1, -1):
        date = today - timedelta(days=back)
        if date.weekday() == 6:  # Sunday: office closed
            continue
        day = date.isoformat()
        midnight = datetime(date.year, date.month, date.day, tzinfo=UTC) - IST
        for d in agent:
            if d.type in ("pc", "rdp_client"):
                rows.extend(_office_day(d, day, midnight))
            elif d.type == "shared_pc":
                rows.extend(_shared_pc_day(d, by_name.get("HO-R3-PC02"), day, midnight, today=back == 0))
            elif d.type == "server" and _h(d.hostname, "admin", day) < 0.3:
                # IT admin connects to a head office server over Remote Desktop.
                src = {
                    "source_ip": it_pc.primary_ip if it_pc else None,
                    "source_host": it_pc.hostname if it_pc else None,
                    "domain": d.hostname,
                }
                start = _at(midnight, (d.hostname, "adm", day), 11 * 60, 300)
                lid = _logon_id(d.hostname, "adm", day)
                rows.append(_row(d, start, "logon", "administrator", logon_type=10, logon_id=lid, **src))
                end = start + timedelta(minutes=20 + int(_h(d.hostname, "admd", day) * 70))
                rows.append(_row(d, end, "logoff", "administrator", logon_type=10, logon_id=lid, **src))
        for k, (client, ip) in enumerate(branch_clients()):
            server = by_name.get(rdp_server_name(k % RDP_SERVER_COUNT + 1))
            if server is not None and server.id is not None and client in by_name:
                rows.extend(_rdp_day(server, client, ip, day, midnight))
        for n in range(1, RDP_SERVER_COUNT + 1):
            server = by_name.get(rdp_server_name(n))
            if server is not None and server.id is not None and _h(server.hostname, "brute", day) < 0.1:
                at = _at(midnight, (server.hostname, "brute", day), 60, 300)
                rows.append(_row(server, at, "failed", "administrator", logon_type=10, source_ip="10.10.3.177"))
    return [r for r in rows if r["at"] <= now]
