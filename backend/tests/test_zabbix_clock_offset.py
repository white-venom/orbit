"""Request 171 (DESKTOP-FK0LGJE, 29 Oct 2026): a PC with a clock minutes slow must not look silent. Zabbix values carry
the PC's own time; ZabbixProvider._host_now learns each host's offset from when new ping values arrive."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from app.providers.zabbix import KEY_PING, ZabbixClient, ZabbixProvider, map_device_live
from app.timeutil import utcnow


def _provider() -> ZabbixProvider:
    return ZabbixProvider(ZabbixClient("http://zabbix.local/zabbix", "T", transport=None))  # type: ignore[arg-type]


def _ping(clock: float) -> dict[str, dict[str, Any]]:
    return {KEY_PING: {"key_": KEY_PING, "lastvalue": "1", "lastclock": str(int(clock))}}


def _online(p: ZabbixProvider, items: dict[str, dict[str, Any]], now: Any) -> str:
    return map_device_live(items, p._host_now("H1", items, now)).online


def test_a_slow_clock_stays_online_and_a_stopped_agent_still_goes_offline() -> None:
    p = _provider()
    t0 = utcnow().replace(microsecond=0)
    slow = 200  # the PC's clock is 200 s behind: every value is "200 s old" on arrival
    # The first value after a backend start is only remembered (it can be old for another reason).
    assert _online(p, _ping(t0.timestamp() - slow), t0) == "offline"
    assert p.clock_offset("H1") is None
    for i in range(1, 6):  # new pings every minute: the offset is learnt, the PC is online
        now = t0 + timedelta(seconds=60 * i)
        assert _online(p, _ping(now.timestamp() - slow), now) == "online"
    assert p.clock_offset("H1") == slow
    last = (t0 + timedelta(seconds=300)).timestamp() - slow
    # The agent stops: 100 s later still online (the newest value is 100 s old), 200 s later offline.
    assert _online(p, _ping(last), t0 + timedelta(seconds=400)) == "online"
    assert _online(p, _ping(last), t0 + timedelta(seconds=500)) == "offline"


def test_a_late_batch_does_not_count_as_a_slow_clock_and_a_fast_clock_works() -> None:
    p = _provider()
    t0 = utcnow().replace(microsecond=0)
    _online(p, _ping(t0.timestamp() - 5), t0)
    for i in range(1, 4):
        now = t0 + timedelta(seconds=60 * i)
        assert _online(p, _ping(now.timestamp() - 5), now) == "online"
    late = t0 + timedelta(seconds=600)
    _online(p, _ping(late.timestamp() - 500), late)  # a buffered value delivered 500 s late
    assert p.clock_offset("H1") == 5  # the smallest delay wins: no offset applied (under 20 s)
    assert _online(p, _ping(late.timestamp() - 500), late + timedelta(seconds=1)) == "offline"
    fast = _provider()
    _online(fast, _ping(t0.timestamp() + 120), t0)
    now = t0 + timedelta(seconds=60)
    assert _online(fast, _ping(now.timestamp() + 120), now) == "online"
    assert fast.clock_offset("H1") == -120
    # Stopped with a fast clock: offline once the newest value is over 180 s old in real time.
    assert _online(fast, _ping(now.timestamp() + 120), now + timedelta(seconds=190)) == "offline"


def test_the_offset_is_capped() -> None:
    p = _provider()
    t0 = utcnow().replace(microsecond=0)
    _online(p, _ping(t0.timestamp() - 3600), t0)
    now = t0 + timedelta(seconds=60)
    # An hour behind is more than CLOCK_MAX (15 minutes): the value still looks old.
    assert _online(p, _ping(now.timestamp() - 3600), now) == "offline"
