"""Logged-in users and their resources (orbit.users): Zabbix mapping, demo data and the API."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi.testclient import TestClient

from app.models import Device
from app.providers.base import LiveApp, LiveUser, LiveUsers, users_to_sessions
from app.providers.zabbix import ZabbixClient, ZabbixProvider, map_device_live, map_users, users_count_from

NOW = int(time.time())

USERS = {
    "v": 1,
    "collected_at": "2026-09-25T08:51:03Z",
    "cpu_count": 20,
    "mem_total_mb": 32535,
    "gpu": True,
    "users": [
        {
            "session_id": 3,
            "username": "Pankaj",
            "domain": "WIN",
            "state": "active",
            "winstation": "RDP-Tcp#12",
            "client_name": "BR1-R1-PC01",
            "client_ip": "10.10.1.100",
            "logon_at": "2026-09-25T03:10:02Z",
            "connect_at": "2026-09-25T03:10:01Z",
            "last_input_at": "2026-09-25T08:50:35Z",
            "idle_seconds": 28,
            "cpu_pct": 12.5,
            "mem_mb": 4096.4,
            "process_count": 61,
            "disk_read_bps": 51366576,
            "disk_write_bps": -5,  # never negative
            "gpu_pct": 2.0,
            "connections": 14,
            "top_apps": [{"name": f"app{i}", "count": 1, "cpu_pct": 10 - i, "mem_mb": 100} for i in range(10)],
            "processes": [{"name": "chrome", "title": "Gmail - Google Chrome", "cpu_pct": 1.2, "mem_mb": 1859.3}],
        },
        {
            "session_id": 1,
            "username": "Administrator",
            "state": "disconnected",
            "logon_at": "2026-09-22T22:07:36Z",
            "disconnect_at": "2026-09-23T01:00:00Z",
            "idle_seconds": None,
            "cpu_pct": None,
            "mem_mb": 13108.2,
            "process_count": 100,
            "disk_read_bps": None,
            "disk_write_bps": None,
            "gpu_pct": None,
            "connections": None,
            "top_apps": [{"name": "chrome", "count": 28, "cpu_pct": None, "mem_mb": 5312.2}],
            "processes": [],  # trimmed by the size guard: the RDP view falls back to top_apps
        },
        {"session_id": 7, "username": "nologon", "state": "weird"},  # no logon time: not an RDP session row
        {"username": "no session id"},  # skipped
    ],
}


def item(hostid: str, key: str, value: Any, clock: int = NOW) -> dict[str, Any]:
    return {
        "itemid": f"{hostid}-{key}",
        "hostid": hostid,
        "key_": key,
        "lastvalue": value if isinstance(value, str) else json.dumps(value),
        "lastclock": str(clock),
        "value_type": "4",
    }


def test_map_users_shape_and_limits() -> None:
    lu = map_users(json.dumps(USERS))
    assert lu is not None
    assert lu.cpu_count == 20 and lu.mem_total_mb == 32535 and lu.gpu_available is True
    assert lu.collected_at == datetime(2026, 9, 25, 8, 51, 3, tzinfo=UTC)
    assert [u.session_id for u in lu.users] == [3, 1, 7]
    p = lu.users[0]
    assert (p.username, p.domain, p.state, p.client_name, p.client_ip) == (
        "Pankaj",
        "WIN",
        "active",
        "BR1-R1-PC01",
        "10.10.1.100",
    )
    assert p.cpu_pct == 12.5 and p.mem_mb == 4096.4 and p.process_count == 61 and p.connections == 14
    assert p.disk_read_bps == 51366576 and p.disk_write_bps == 0 and p.gpu_pct == 2.0
    assert len(p.top_apps) == 8 and p.top_apps[0].name == "app0"
    assert p.processes[0].title == "Gmail - Google Chrome"
    admin = lu.users[1]
    assert admin.cpu_pct is None and admin.connections is None and admin.idle_seconds is None
    assert lu.users[2].state == "active" and lu.users[2].logon_at is None
    # Not an orbit.users object
    assert map_users("[1, 2]") is None
    assert map_users("not json") is None
    assert map_users(None) is None
    empty = map_users(json.dumps({"cpu_count": 0, "mem_total_mb": -1, "users": []}))
    assert empty is not None and empty.users == [] and empty.cpu_count is None and empty.mem_total_mb is None


def test_session_times_pass_through() -> None:
    """Request 108: connect / disconnect / last input reach the user list and the RDP session list."""
    lu = map_users(json.dumps(USERS))
    assert lu is not None
    p, gone = lu.users[0], lu.users[1]
    assert p.connect_at == datetime(2026, 9, 25, 3, 10, 1, tzinfo=UTC) and p.disconnect_at is None
    assert p.last_input_at == datetime(2026, 9, 25, 8, 50, 35, tzinfo=UTC)
    assert gone.disconnect_at == datetime(2026, 9, 23, 1, 0, tzinfo=UTC) and gone.connect_at is None
    sessions = users_to_sessions(lu)
    assert sessions[0].connect_at == p.connect_at and sessions[0].last_input_at == p.last_input_at
    assert sessions[1].disconnect_at == gone.disconnect_at


def test_users_to_sessions_falls_back_to_top_apps() -> None:
    lu = map_users(json.dumps(USERS))
    assert lu is not None
    sessions = users_to_sessions(lu)
    assert [s.session_id for s in sessions] == [3, 1]  # the user without a logon time is left out
    assert sessions[0].processes[0].name == "chrome" and sessions[0].processes[0].title == "Gmail - Google Chrome"
    assert [p.name for p in sessions[1].processes] == ["chrome"] and sessions[1].processes[0].mem_mb == 5312.2
    assert sessions[1].state == "disconnected"


def test_users_count_from_items() -> None:
    now = datetime.fromtimestamp(NOW, UTC)
    items = {"orbit.users": item("1", "orbit.users", USERS), "orbit.users.count": item("1", "orbit.users.count", "4")}
    assert users_count_from(items, now) == 4  # the dependent count item wins
    assert users_count_from({"orbit.users": items["orbit.users"]}, now) == 3  # else the list length
    stale = {"orbit.users": item("1", "orbit.users", USERS, clock=NOW - 3600)}
    assert users_count_from(stale, now) is None
    assert users_count_from({}, now) is None
    live = map_device_live(
        {"agent.ping": item("1", "agent.ping", "1"), "orbit.users": item("1", "orbit.users", {"users": []})}, now
    )
    assert live.online == "online" and live.users_count == 0


def _provider(items: list[dict[str, Any]]) -> ZabbixProvider:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["method"] == "item.get":
            hostids = body["params"].get("hostids") or []
            result: Any = [i for i in items if not hostids or i["hostid"] in hostids]
        else:
            result = []
        return httpx.Response(200, json={"jsonrpc": "2.0", "result": result, "id": body["id"]})

    client = ZabbixClient("http://zabbix.local/zabbix", "T", transport=httpx.MockTransport(handler))
    return ZabbixProvider(client, cache_seconds=0)


def _device(id_: int, hostid: str, dtype: str = "rdp_server") -> Device:
    return Device(id=id_, hostname=f"H{id_}", device_key=f"K{id_}", serial=f"S{id_}", type=dtype, state="approved",
                  discovered_by="agent", zabbix_host_id=hostid)  # fmt: skip


def test_zabbix_provider_prefers_orbit_users() -> None:
    legacy = [{"session_id": 9, "username": "old", "state": "active", "logon_at": "2026-09-25T01:00:00Z"}]
    # The provider judges freshness by the real clock: stamp the values now, not when this file was imported (the
    # full suite reaches this test many minutes after collection).
    fresh = int(time.time())
    provider = _provider(
        [
            item("1", "orbit.users", USERS, clock=fresh),
            item("1", "orbit.sessions", legacy, clock=fresh),
            item("2", "orbit.sessions", legacy, clock=fresh),  # older agent: only orbit.sessions
            item("3", "orbit.users", USERS, clock=fresh - 3600),  # stale
        ]
    )
    servers = [_device(1, "1"), _device(2, "2"), _device(3, "3")]
    sessions = provider.sessions(servers)
    assert [s.session_id for s in sessions[1]] == [3, 1]
    assert [s.username for s in sessions[2]] == ["old"]
    assert 3 not in sessions
    users = provider.users(servers)
    assert set(users) == {1}  # no fresh orbit.users -> unknown, not "nobody"
    assert len(users[1].users) == 3


def test_demo_rdp_server_users(admin: TestClient) -> None:
    servers = [s for s in admin.get("/api/rdp/servers").json()["items"] if s["type"] == "rdp_server"]
    online = [s for s in servers if s["online"] == "online"]
    assert online
    heavy_seen = 0
    for s in online:
        d = admin.get(f"/api/devices/{s['id']}").json()
        users, totals = d["users"], d["users_totals"]
        assert totals is not None and totals["cpu_count"] > 0 and totals["mem_total_mb"] > 0
        assert totals["gpu_available"] is False
        # Same data as the RDP session list and the counts.
        assert len(users) == d["users_count"] == s["users_count"] == len(d["sessions"]) == d["sessions_count"]
        assert {u["session_id"] for u in users} == {x["session_id"] for x in d["sessions"]}
        assert len({u["session_id"] for u in users}) == len(users)  # unique per machine, like Windows
        cpus = [u["cpu_pct"] for u in users]
        assert cpus == sorted(cpus, reverse=True)  # busiest first
        assert sum(cpus) <= (s["cpu_pct"] or 0) + 0.5  # never more than the machine uses
        assert sum(u["mem_mb"] for u in users) <= totals["mem_total_mb"]
        for u in users:
            assert u["mem_pct"] == round(u["mem_mb"] / totals["mem_total_mb"] * 100, 1)
            assert u["connections"] is not None and u["gpu_pct"] is None
            assert len(u["top_apps"]) <= 8
            assert u["client_name"] and u["client_device_id"] is not None  # matched like RDP sessions
            assert u["client_branch_name"] and u["client_room_name"]
        # Exactly one clearly heavy user (big Chrome) on every server with an active user.
        heavy = [u for u in users if any(a["name"] == "chrome.exe" and a["count"] >= 24 for a in u["top_apps"])]
        if any(u["state"] == "active" for u in users):
            assert len(heavy) == 1 and heavy[0]["state"] == "active"
            heavy_seen += 1
        # Per-user bars on the RDP page: the same users in the same order. The demo's per-user load changes every
        # minute and these are two requests, so a pair that straddles a minute is asked again (at most twice).
        same_order = False
        for _ in range(3):
            loads = [x["session_id"] for x in s["user_loads"]]
            if loads == [u["session_id"] for u in users]:
                same_order = True
                break
            s = {x["id"]: x for x in admin.get("/api/rdp/servers").json()["items"]}[s["id"]]
            users = admin.get(f"/api/devices/{s['id']}").json()["users"]
        assert same_order, (loads, [u["session_id"] for u in users])
        assert s["mem_total_mb"] == totals["mem_total_mb"]
    assert heavy_seen > 0
    for s in servers:
        if s["online"] != "online":
            assert s["user_loads"] == [] and s["mem_total_mb"] is None


def test_demo_pc_users_and_counts(admin: TestClient) -> None:
    pcs = admin.get("/api/devices?type=pc&limit=500").json()["items"]
    online = [p for p in pcs if p["online"] == "online"]
    assert online and all(p["users_count"] is not None for p in online)
    assert all(p["users_count"] is None for p in pcs if p["online"] == "offline")
    counts = {p["users_count"] for p in online}
    assert counts <= {0, 1, 2} and 1 in counts
    nobody = [p for p in online if p["users_count"] == 0]
    assert all(p["logged_in_user"] is None for p in nobody)

    two = next((p for p in online if p["users_count"] == 2), None)
    one = next(p for p in online if p["users_count"] == 1)
    d = admin.get(f"/api/devices/{one['id']}").json()
    assert d["users_totals"]["gpu_available"] is True and len(d["users"]) == 1
    u = d["users"][0]
    assert u["session_id"] == 1 and u["client_name"] is None and u["client_device_id"] is None
    assert u["username"] == d["logged_in_user"]
    assert u["cpu_pct"] is not None and u["mem_pct"] is not None and u["process_count"] > 0
    assert u["disk_read_bps"] is not None and u["gpu_pct"] is not None
    if two is not None:
        d2 = admin.get(f"/api/devices/{two['id']}").json()
        assert [x["state"] for x in d2["users"]][-1] == "disconnected"
    if nobody:
        d0 = admin.get(f"/api/devices/{nobody[0]['id']}").json()
        assert d0["users"] == [] and d0["users_totals"] is not None  # data, but no one logged in


def test_users_absent_for_non_windows_and_agentless(admin: TestClient) -> None:
    for t in ("switch", "printer"):
        items = admin.get(f"/api/devices?type={t}&limit=50").json()["items"]
        assert items and all(x["users_count"] is None for x in items)
        d = admin.get(f"/api/devices/{items[0]['id']}").json()
        assert d["users"] == [] and d["users_totals"] is None
    clients = admin.get("/api/devices?type=rdp_client&limit=500").json()["items"]
    rdp_only = [c for c in clients if c["discovered_by"] == "rdp"]
    assert rdp_only and all(c["users_count"] is None for c in rdp_only)
    d = admin.get(f"/api/devices/{rdp_only[0]['id']}").json()
    assert d["users"] == [] and d["users_totals"] is None
    # Branch PCs with the agent: the console user runs the Remote Desktop client.
    agent = next(c for c in clients if c["discovered_by"] == "agent" and c["online"] == "online" and c["users_count"])
    d = admin.get(f"/api/devices/{agent['id']}").json()
    assert any(a["name"] == "mstsc" for a in d["users"][0]["top_apps"])


def test_demo_server_admin_session_client_resolved(admin: TestClient) -> None:
    servers = admin.get("/api/devices?type=server&limit=50").json()["items"]
    seen_admin = False
    for s in servers:
        if s["online"] != "online":
            continue
        d = admin.get(f"/api/devices/{s['id']}").json()
        assert d["users_totals"]["gpu_available"] is False
        for u in d["users"]:
            if u["username"] == "administrator":
                seen_admin = True
                assert u["state"] == "disconnected"
            if u["username"] == "it.admin":
                assert u["client_name"] == "HO-R3-PC01" and u["client_device_id"] is not None
                assert u["client_branch_name"] == "Head Office"
    assert seen_admin


def test_live_user_dataclass_defaults() -> None:
    lu = LiveUsers(users=[LiveUser(session_id=1, username="a", state="active", top_apps=[LiveApp("x")])])
    assert users_to_sessions(lu) == []  # no logon time
    assert lu.users[0].top_apps[0].count == 1
