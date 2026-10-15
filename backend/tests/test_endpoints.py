from __future__ import annotations

from conftest import branch_id, room_id
from fastapi.testclient import TestClient

from app import __version__
from app.models import Firewall


def test_health(client: TestClient) -> None:
    r = client.get("/api/health")
    assert r.json() == {"status": "ok", "version": __version__, "data_source": "demo", "db": "ok"}


def test_overview_shape(admin: TestClient) -> None:
    ov = admin.get("/api/overview").json()
    assert set(ov) == {
        "as_of",
        "systems",
        "rdp_servers",
        "internet",
        "lines",
        "firewalls",
        "pending_devices",
        "rdp_pending_devices",
        "unknown_devices",
        "branches",
        "recent_events",
    }
    assert set(ov["systems"]) == {"total", "online", "offline"}
    assert set(ov["rdp_servers"]) == {
        "total",
        "online",
        "offline",
        "sessions_active",
        "sessions_idle",
        "sessions_disconnected",
        "hosts_by_type",
    }
    # RDP hosts: the 20 rack RDP servers and the demo shared PC (a server while someone works on it over RDP).
    by_type = ov["rdp_servers"]["hosts_by_type"]
    assert by_type["rdp_server"] == 20 and by_type["shared_pc"] == 1
    assert sum(by_type.values()) == ov["rdp_servers"]["total"]
    assert set(ov["internet"]) == {"internet_ok", "lan_only", "offline", "unknown", "lan_only_expected"}
    assert set(ov["lines"]) == {"total", "up", "degraded", "down", "exchange", "internet"}
    assert set(ov["firewalls"]) == {"total", "ok", "warning", "critical", "unknown"}
    s = ov["systems"]
    assert s["total"] == 150 + 20 + 2 + 2  # + the shared PC and the trading-LAN PC
    # Agentless RDP clients without a session are "unknown", never offline.
    assert s["online"] + s["offline"] <= s["total"]
    assert s["online"] / s["total"] > 0.8
    # 20 RDP servers + the shared PC, + a demo server while the IT admin works on it over RDP.
    assert ov["rdp_servers"]["total"] in (21, 22, 23)
    assert ov["rdp_servers"]["sessions_active"] > 0
    assert sum(ov["internet"].values()) == s["total"]
    # 5 trading lines (Member A + B over Tata/Airtel, a BSE colo line; Member A Airtel degraded)
    # + 5 internet lines (Jio degraded).
    assert ov["lines"] == {
        "total": 10,
        "up": 8,
        "degraded": 2,
        "down": 0,
        "exchange": {"total": 5, "up": 4, "degraded": 1, "down": 0},
        "internet": {"total": 5, "up": 4, "degraded": 1, "down": 0},
    }
    assert ov["firewalls"]["total"] == 4 and ov["firewalls"]["warning"] == 1
    # The banner counts split like the Pending page: asked to join / seen only through Remote Desktop / scan finds.
    pend = admin.get("/api/devices/pending").json()["items"]
    asked = [d for d in pend if d["type"] != "unknown" and d["discovered_by"] != "rdp"]
    rdp_only = [d for d in pend if d["type"] != "unknown" and d["discovered_by"] == "rdp"]
    assert ov["pending_devices"] == len(asked) and ov["rdp_pending_devices"] == len(rdp_only)
    assert ov["pending_devices"] + ov["rdp_pending_devices"] == 7 and ov["unknown_devices"] == 3
    # The trading-LAN PC reports LAN only, which is normal there: counted apart, not as a warning.
    assert ov["internet"]["lan_only_expected"] >= 1
    assert [b["code"] for b in ov["branches"]] == ["HO", "BR1", "BR2", "BR3"]
    assert set(ov["branches"][0]) == {"id", "name", "code", "online", "total"}
    assert 0 < len(ov["recent_events"]) <= 20
    ev = ov["recent_events"][0]
    assert set(ev) == {"id", "at", "severity", "kind", "title", "device_id", "line_id", "firewall_id", "outcome"}
    ats = [e["at"] for e in ov["recent_events"]]
    assert ats == sorted(ats, reverse=True)


def test_tree_and_branch_room_crud(admin: TestClient) -> None:
    tree = admin.get("/api/tree").json()
    assert [b["code"] for b in tree] == ["HO", "BR1", "BR2", "BR3"]
    ho = tree[0]
    assert ho["is_head_office"] is True
    assert [r["code"] for r in ho["rooms"]] == ["R1", "R2", "R3", "SR"]
    assert set(ho["rooms"][0]) == {"id", "branch_id", "name", "code", "online", "total", "offline", "kind", "ip_ranges"}
    assert ho["total"] == sum(r["total"] for r in ho["rooms"])
    # Really offline only: never more than total - online (the rest is "unknown", e.g. agentless PCs).
    for b in tree:
        assert b["offline"] == sum(r["offline"] for r in b["rooms"])
        assert all(0 <= r["offline"] <= r["total"] - r["online"] for r in b["rooms"])

    r = admin.post("/api/branches", json={"name": "Branch 4", "code": "br4", "is_head_office": False})
    assert r.status_code == 201
    b4 = r.json()
    assert b4["code"] == "BR4"
    assert admin.post("/api/branches", json={"name": "Dup", "code": "BR4"}).json()["code"] == "code_exists"
    r = admin.post("/api/rooms", json={"branch_id": b4["id"], "name": "Front", "code": "R1"})
    assert r.status_code == 201
    room = r.json()
    assert admin.patch(f"/api/rooms/{room['id']}", json={"name": "Front Desk"}).json()["name"] == "Front Desk"
    assert admin.delete(f"/api/branches/{b4['id']}").status_code == 409
    assert admin.delete(f"/api/rooms/{room['id']}").status_code == 204
    assert admin.patch(f"/api/branches/{b4['id']}", json={"name": "Branch Four"}).json()["name"] == "Branch Four"
    assert admin.delete(f"/api/branches/{b4['id']}").status_code == 204
    assert admin.delete("/api/branches/99999").status_code == 404


def test_rdp_endpoints(admin: TestClient) -> None:
    live = admin.get("/api/rdp/sessions").json()
    assert set(live) == {"items", "total", "as_of"}
    assert live["total"] > 20
    s = live["items"][0]
    assert set(s) == {
        "id",
        "server_id",
        "server_name",
        "session_id",
        "username",
        "state",
        "client_name",
        "client_ip",
        "client_ip_reported",
        "client_device_id",
        "client_branch_name",
        "client_room_name",
        "client_user_name",
        "logon_at",
        "connect_at",
        "disconnect_at",
        "last_input_at",
        "idle_seconds",
        "ended_at",
        "processes",
    }
    assert s["ended_at"] is None
    assert s["server_name"].startswith("HO-SR-RDP")
    assert s["client_device_id"] is not None and s["client_branch_name"]
    names = {p["name"] for x in live["items"] for p in x["processes"]}
    assert {"Tally.exe", "chrome.exe"} <= names

    server_id = s["server_id"]
    only = admin.get(f"/api/rdp/sessions?server_id={server_id}").json()["items"]
    assert only and all(x["server_id"] == server_id for x in only)
    br2 = branch_id(admin, "BR2")
    by_branch = admin.get(f"/api/rdp/sessions?branch_id={br2}").json()["items"]
    assert by_branch and all(x["client_branch_name"] == "Branch 2" for x in by_branch)
    tally = admin.get("/api/rdp/sessions?q=tally").json()["items"]
    assert tally and all(any("tally" in p["name"].lower() for p in x["processes"]) for x in tally)

    hist = admin.get("/api/rdp/history?limit=10").json()
    assert set(hist) == {"items", "total"}
    assert hist["total"] > 100 and len(hist["items"]) == 10
    assert all(x["ended_at"] is not None for x in hist["items"])
    client = hist["items"][0]["client_name"]
    filtered = admin.get(f"/api/rdp/history?client_name={client}&limit=500").json()
    assert filtered["total"] >= 1 and all(x["client_name"] == client for x in filtered["items"])
    ranged = admin.get("/api/rdp/history?from=2000-01-01T00:00:00Z&to=2000-01-02T00:00:00Z").json()
    assert ranged["total"] == 0

    servers = admin.get("/api/rdp/servers").json()
    assert set(servers) == {"items", "as_of"}
    assert len([s for s in servers["items"] if s["type"] == "rdp_server"]) == 20
    assert "shared_pc" in {s["type"] for s in servers["items"]}  # RDP hosts, not only rack servers
    srv = servers["items"][0]
    for key in (
        "sessions_active",
        "sessions_idle",
        "sessions_disconnected",
        "cpu_pct",
        "ram_pct",
        "hostname",
        "online",
    ):
        assert key in srv
    assert (
        sum(x["sessions_active"] + x["sessions_idle"] + x["sessions_disconnected"] for x in servers["items"])
        == live["total"]
    )


def test_lines(admin: TestClient) -> None:
    body = admin.get("/api/lines").json()
    assert set(body) == {"items", "pairs", "as_of"}
    assert len(body["items"]) == 10
    # Trading lines come first, then internet lines, then broadband.
    assert [x["kind"] for x in body["items"]] == ["exchange"] * 5 + ["internet"] * 3 + ["broadband"] * 2
    assert [p["group"] for p in body["pairs"]] == ["Member A", "Member B", "BSE colo"]
    ln = next(x for x in body["items"] if x["kind"] == "internet")
    assert set(ln) == {
        "member",
        "segments",
        "check_method",
        "check_device_id",
        "check_device_name",
        "probe_ips",
        "latency_threshold_ms",
        "market_hours",
        "market_hours_custom",
        "market_open",
        "pair_group",
        "pair_role",
        "probe_checks",
        "market_uptime_today_pct",
        "market_uptime_30d_pct",
        "id",
        "name",
        "kind",
        "isp",
        "circuit_id",
        "speed_mbps",
        "branch_id",
        "branch_name",
        "gateway_ip",
        "static_ips",
        "firewall_id",
        "firewall_port",
        "support_phone",
        "state",
        "latency_ms",
        "loss_pct",
        "rx_bps",
        "tx_bps",
        "inside_ok",
        "outside_ok",
        "static_ip_checks",
        "uptime_pct_30d",
        "last_change_at",
    }
    assert ln["segments"] == [] and ln["probe_ips"] == [] and ln["market_hours"] is None and ln["check_method"] is None
    leased = [x for x in body["items"] if x["kind"] == "internet"]
    assert len(leased) == 3 and all(len(x["static_ips"]) == 5 for x in leased)
    assert all(len(x["static_ip_checks"]) == 5 for x in leased)
    assert sum(1 for x in body["items"] if x["state"] == "degraded") == 2

    one = admin.get(f"/api/lines/{ln['id']}").json()
    assert one["id"] == ln["id"]
    m = admin.get(f"/api/lines/{ln['id']}/metrics?metric=latency&range=24h").json()
    assert m["unit"] == "ms" and len(m["points"]) == 144

    br3 = branch_id(admin, "BR3")
    r = admin.post(
        "/api/lines",
        json={"name": "BR3 Broadband", "kind": "broadband", "isp": "BSNL", "branch_id": br3, "static_ips": []},
    )
    assert r.status_code == 201
    new = r.json()
    assert new["branch_name"] == "Branch 3"
    r = admin.patch(f"/api/lines/{new['id']}", json={"speed_mbps": 100, "static_ips": ["192.0.2.50"]})
    assert r.json()["speed_mbps"] == 100 and r.json()["static_ips"] == ["192.0.2.50"]
    assert admin.patch(f"/api/lines/{new['id']}", json={"static_ips": ["nope"]}).status_code == 422
    assert admin.delete(f"/api/lines/{new['id']}").status_code == 204
    assert admin.get(f"/api/lines/{new['id']}").status_code == 404


def test_firewalls_and_secrets(admin: TestClient) -> None:
    body = admin.get("/api/firewalls").json()
    assert set(body) == {"items", "as_of", "intake"}  # intake: the log receivers' counters (test_log_intake.py)
    assert len(body["items"]) == 4
    fw = body["items"][0]
    assert set(fw) == {
        "id",
        "name",
        "brand",
        "model",
        "mgmt_ip",
        "branch_id",
        "branch_name",
        "firmware",
        "health",
        "online",
        "cpu_pct",
        "mem_pct",
        "sessions",
        "uptime_seconds",
        "wan",
        "vpn_tunnels",
        "threats_24h",
        "api_connected",
        "snmp_connected",
        "snmp_saved",
        "api_saved",
        "snmp_error",
        "api_error",
    }
    assert {f["brand"] for f in body["items"]} == {"fortigate", "sophos"}
    assert fw["wan"] and set(fw["wan"][0]) == {"name", "line_id", "state", "rx_bps", "tx_bps"}

    r = admin.post(
        "/api/firewalls",
        json={
            "name": "BR3-FGT-01",
            "brand": "fortigate",
            "mgmt_ip": "10.10.3.1",
            "branch_id": branch_id(admin, "BR3"),
            "snmp": {
                "version": "v3",
                "username": "orbit",
                "auth_password": "s3cret-auth",
                "priv_password": "s3cret-priv",
            },
            "api_token": "tok-123456",
        },
    )
    assert r.status_code == 201, r.text
    new = r.json()
    raw = r.text + admin.get(f"/api/firewalls/{new['id']}").text + admin.get("/api/audit?action=firewall").text
    for secret in ("s3cret-auth", "s3cret-priv", "tok-123456"):
        assert secret not in raw

    # Stored encrypted in the DB.
    factory = admin.app.state.sessionmaker  # type: ignore[attr-defined]
    with factory() as db:
        row = db.get(Firewall, new["id"])
        assert row.api_token_secret and "tok-123456" not in row.api_token_secret
        assert row.snmp_secret and "s3cret" not in row.snmp_secret
        box = admin.app.state.secret_box  # type: ignore[attr-defined]
        assert box.decrypt(row.api_token_secret) == "tok-123456"

    t = admin.post(f"/api/firewalls/{new['id']}/test").json()
    assert set(t) == {"snmp_ok", "api_ok", "message", "firmware", "model", "snmp_message", "api_message"}
    assert admin.post("/api/firewalls", json={"name": "x", "brand": "cisco", "mgmt_ip": "10.0.0.1"}).status_code == 422
    assert admin.delete(f"/api/firewalls/{new['id']}").status_code == 204


def test_networks(admin: TestClient) -> None:
    body = admin.get("/api/networks").json()
    assert set(body) == {"items", "purposes"}
    cidrs = {n["cidr"] for n in body["items"]}
    assert cidrs == {
        "192.168.5.0/24",
        "192.168.72.0/24",
        "192.168.10.0/24",
        "10.10.1.0/24",
        "10.10.2.0/24",
        "10.10.3.0/24",
    }
    n = next(x for x in body["items"] if x["cidr"] == "192.168.72.0/24")
    assert set(n) == {
        "id",
        "cidr",
        "name",
        "source",
        "firewall_id",
        "branch_id",
        "room_id",
        "gateway",
        "vlan",
        "purpose",
        "devices_total",
        "devices_online",
        "devices_lan_only",
    }
    assert n["devices_total"] == 22 + 2  # + the shared PC and the trading-LAN PC
    assert n["purpose"] == "trading"

    r = admin.post("/api/networks", json={"cidr": "10.20.0.7/16", "name": "Lab", "room_id": room_id(admin, "HO", "R3")})
    assert r.status_code == 201
    assert r.json()["cidr"] == "10.20.0.0/16"
    assert admin.post("/api/networks", json={"cidr": "10.20.0.0/16"}).json()["code"] == "cidr_exists"
    assert admin.post("/api/networks", json={"cidr": "banana"}).status_code == 422
    nid = r.json()["id"]
    assert admin.patch(f"/api/networks/{nid}", json={"vlan": 20}).json()["vlan"] == 20
    assert admin.delete(f"/api/networks/{nid}").status_code == 204


def test_audit_list(admin: TestClient) -> None:
    admin.post("/api/networks", json={"cidr": "10.30.0.0/24"})
    body = admin.get("/api/audit?limit=5").json()
    assert set(body) == {"items", "total"}
    item = body["items"][0]
    keys = {"id", "at", "user_id", "username", "action", "target_type", "target_id", "target_name", "detail", "ip"}
    assert set(item) == keys
    assert item["action"] == "network.create"
    me = admin.get("/api/auth/me").json()
    assert admin.get(f"/api/audit?user_id={me['id']}").json()["total"] >= 2
    assert admin.get("/api/audit?from=2099-01-01T00:00:00Z").json()["total"] == 0


def test_error_shape_for_unknown_route(admin: TestClient) -> None:
    r = admin.get("/api/nope")
    assert r.status_code == 404
    assert set(r.json()) == {"detail", "code"}
