"""Login history rows on the real events of 28 Sep 2026 (tests/live_office.py, audit 2026-09-28):
a. two RDP reconnects 17 s apart are one row ("Reconnected · 2 times");
b. a logon and logoff in the same second while the user already works on that PC is a password check, not a login;
c. a failed console-type logon of a user who works over Remote Desktop there is a failed unlock in that session."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from live_office import E7, SERVER, TRADER, OfficeProvider, office_client, t

Env = tuple[TestClient, OfficeProvider, Any, dict[str, int]]


@pytest.fixture
def env(tmp_path: Path) -> Iterator[Env]:
    yield from office_client(tmp_path)


def _z(real: str) -> str:
    return t(real).strftime("%Y-%m-%dT%H:%M:%SZ")


def _rows(c: TestClient, device_id: int, **q: Any) -> tuple[list[dict[str, Any]], int]:
    params = {"device_id": device_id, "limit": 500, "from": "2000-01-01T00:00:00Z", **q}
    body = c.get("/api/logons", params=params).json()
    assert body["total"] == len(body["items"])
    return body["items"], body["total"]


def test_reconnects_within_a_minute_are_one_row(env: Env) -> None:
    c, _p, _f, ids = env
    rows, _ = _rows(c, ids[SERVER], username="SUJEET")
    at = {r["at"]: r for r in rows}
    run = at[_z("2026-09-28 10:41:53")]
    assert run["event"] == "logon" and run["reconnect"] is True
    assert run["repeat_count"] == 2 and run["first_at"] == _z("2026-09-28 10:41:36")
    assert _z("2026-09-28 10:41:36") not in at  # merged into the row above
    assert _z("2026-09-28 10:41:37") not in at  # the check logoffs are not real logoffs
    # A single reconnect stays one row with a count of 1.
    single = at[_z("2026-09-28 04:56:20")]
    assert single["reconnect"] is True and single["repeat_count"] == 1 and single["first_at"] is None
    # A real session start is not a reconnect.
    start = at[_z("2026-09-24 16:11:29")]
    assert start["reconnect"] is False and start["repeat_count"] == 1

    # A list that ends between the two keeps the first one (the row it shows is inside the range).
    until, _ = _rows(c, ids[SERVER], username="SUJEET", to=_z("2026-09-28 10:41:40"))
    kept = {r["at"]: r for r in until}[_z("2026-09-28 10:41:36")]
    assert kept["reconnect"] is True and kept["repeat_count"] == 1


def test_password_check_is_one_quiet_row_and_not_a_login(env: Env) -> None:
    c, _p, _f, ids = env
    rows, total = _rows(c, ids[TRADER])
    # 7 stored: the session logon, the check logon + its two logoffs (linked sessions), a failed logon, a logoff,
    # the next logon. Shown: the two logons, the check once, the failed logon and the real logoff.
    assert total == 5, [(r["at"], r["event"], r["logon_type"], r["password_check"]) for r in rows]
    at = {(r["at"], r["event"]): r for r in rows}
    check = at[(_z("2026-09-28 04:55:41"), "logon")]
    assert check["password_check"] is True and check["reconnect"] is False
    assert (_z("2026-09-28 04:55:41"), "logoff") not in at
    session = at[(_z("2026-09-28 04:55:01"), "logon")]
    assert session["password_check"] is False
    assert at[(_z("2026-09-28 10:37:23"), "logoff")]["password_check"] is False

    # "Logged on" only lists real sign-ins.
    logons, n = _rows(c, ids[TRADER], event="logon")
    assert n == 2 and [r["at"] for r in logons] == [_z("2026-09-28 10:37:58"), _z("2026-09-28 04:55:01")]


def test_failed_unlock_in_an_rdp_session(env: Env) -> None:
    c, _p, _f, ids = env
    c.get("/api/rdp/sessions")  # the live refresh records the sessions on the shared PC
    rows, _ = _rows(c, ids[SERVER], event="failed")
    at = {(r["at"], r["username"]): r for r in rows}
    # SUJEET works on the shared PC over Remote Desktop from the trader PC: a wrong password inside that session (its
    # lock screen or an admin prompt), not someone at the shared PC's keyboard.
    for real in ("2026-09-28 06:36:08", "2026-09-28 06:36:31", "2026-09-28 12:28:06", "2026-09-28 13:09:49"):
        r = at[(_z(real), "SUJEET")]
        assert r["in_rdp_session"] == {
            "client_name": TRADER,
            "client_ip": "192.168.5.68",
            "client_device_id": ids[TRADER],
        }
        assert r["logon_type"] == 2 and r["logon_type_label"] == "Password prompt"
    # Administrator's session is from DESKTOP-E7RVTJK, whose connections come from 192.168.72.5.
    admin = at[(_z("2026-09-28 07:13:40"), "Administrator")]["in_rdp_session"]
    assert admin["client_name"] == E7 and admin["client_ip"] == "192.168.72.5"
    # Before SUJEET's session started (24 Sep 16:11) Orbit knows no session: it stays a plain failed logon.
    early = at[(_z("2026-09-24 11:44:45"), "SUJEET")]
    assert early["in_rdp_session"] is None and early["logon_type_label"] == "Console"

    # On the trader PC nobody works over Remote Desktop: a real failed logon at the machine.
    trader, _ = _rows(c, ids[TRADER], event="failed")
    assert len(trader) == 1 and trader[0]["in_rdp_session"] is None

    # The device page's latest logins carry the same flags.
    last = c.get(f"/api/devices/{ids[SERVER]}").json()["last_logons"]
    assert last[0]["at"] == _z("2026-09-28 13:09:49") and last[0]["in_rdp_session"]["client_name"] == TRADER
