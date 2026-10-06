"""Multiple monitors: session screens (orbit.users `screens`) and DeviceSummary.monitors_count."""

from __future__ import annotations

import json
import time
from typing import Any

from app.device_users import user_out
from app.providers.zabbix import KEY_USERS, map_screens, map_users, screens_max_from
from app.timeutil import utcnow
from app.views import monitors_count

EDID = [{"manufacturer": "Dell", "model": "P2419H", "serial": f"S{i}", "year": 2021} for i in range(3)]
S2 = [{"w": 1920, "h": 1080, "primary": True}, {"w": 2560, "h": 1440, "primary": False}]


def _users(*sessions: dict[str, Any]) -> str:
    rows = [
        {"session_id": i + 1, "username": f"u{i}", "state": "active", "logon_at": "2026-10-05T03:00:00Z", **s}
        for i, s in enumerate(sessions)
    ]
    return json.dumps({"v": 1, "collected_at": "2026-10-05T08:00:00Z", "users": rows})


def test_map_screens_is_tolerant() -> None:
    assert map_screens(None) is None and map_screens("x") is None and map_screens([]) is None
    got = map_screens([*S2, "bad", {"w": 0, "h": 5}, {"w": "1280", "h": "720"}, {"h": 5}])
    assert got is not None and [(s.w, s.h, s.primary) for s in got] == [
        (1920, 1080, True),
        (2560, 1440, False),
        (1280, 720, False),
    ]
    assert len(map_screens([{"w": 800, "h": 600}] * 40) or []) == 16


def test_old_agents_send_no_screens() -> None:
    lu = map_users(_users({}))
    assert lu is not None and lu.users[0].screens is None


def test_session_screens_reach_the_user_out() -> None:
    lu = map_users(_users({"screens": S2}, {"screens": None}))
    assert lu is not None
    out = user_out(lu.users[0], None, None)
    assert [(s.w, s.h, s.primary) for s in out.screens or []] == [(1920, 1080, True), (2560, 1440, False)]
    assert user_out(lu.users[1], None, None).screens is None


def test_screens_max_from_the_freshest_value() -> None:
    now = utcnow()
    clock = str(int(time.time()))

    def items(value: str) -> dict[str, dict[str, Any]]:
        return {KEY_USERS: {"key_": KEY_USERS, "lastvalue": value, "lastclock": clock}}

    three = [{"w": 1920, "h": 1080, "primary": i == 0} for i in range(3)]
    assert screens_max_from(items(_users({"screens": S2}, {"screens": three})), now) == 3
    assert screens_max_from(items(_users({})), now) is None  # an older agent
    assert screens_max_from({}, now) is None
    stale = {KEY_USERS: {"key_": KEY_USERS, "lastvalue": _users({"screens": S2}), "lastclock": "1"}}
    assert screens_max_from(stale, now) is None


def test_monitors_count_rules() -> None:
    # EDID count wins, even when a session reports more.
    assert monitors_count({"monitors": EDID}, 5) == 3
    # No EDID entries (empty list, not reported, or no hardware): the largest session screen count.
    assert monitors_count({"monitors": []}, 4) == 4
    assert monitors_count({}, 2) == 2
    assert monitors_count(None, 2) == 2
    # Nothing known.
    assert monitors_count({"monitors": []}, None) is None
    assert monitors_count({"monitors": None}, 0) is None
    assert monitors_count(None, None) is None
    # Junk entries are not monitors.
    assert monitors_count({"monitors": ["x", {"model": "A"}]}, None) == 1
