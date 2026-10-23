from __future__ import annotations

import pytest
from conftest import room_id
from fastapi.testclient import TestClient

SUMMARY_KEYS = {
    "id",
    "specs",  # request 161: the PC specs line and its details for the Devices list
    "hostname",
    "serial",
    "type",
    "state",
    "online",
    "monitoring_missing",  # request 117: online only through MeshCentral (app/orbit_health.py)
    "internet",
    "health",
    "branch_id",
    "room_id",
    "branch_name",
    "room_name",
    "primary_ip",
    "os_name",
    "os_family",  # windows | linux | null (test_linux_devices.py)
    "logged_in_user",
    "user_name",  # request 103: assigned_user, else the signed-in user (app/pc_user.py)
    "uptime_seconds",
    "last_seen_at",
    "last_input_at",
    "rx_bps",
    "tx_bps",
    "sessions_count",
    "users_count",
    "guessed_kind",
    "discovered_by",
    "serves_branch_id",
    "serves_branch_name",
    "serves_room_id",
    "serves_room_name",
    "rdp_multi_branch",
    "placement_note",
    "first_report_wait_minutes",  # a late first report on Pending (test_leftover_host.py)
    "leftover_of_id",
    "leftover_of_name",
    "suggested_room_id",  # room carried over from an RDP-connected PC record (test_rdp_clients_carryover.py)
    "internet_expected",
    "type_guess",
    "type_guess_reason",
    # Optional device-list columns (test_device_columns.py)
    "manufacturer",
    "model",
    "cpu",
    "ram_gb",
    "storage_total_gb",
    "storage_free_gb",
    "antivirus",
    "windows_activation",
    "monitors_count",  # the "Monitors" column and the 2+ monitors filter (test_monitors_count.py)
    # Data used (test_data_usage.py)
    "data_today",
    "data_7d",
    "data_30d",
    "data_first_day",
    # Phase 2b: Orbit Setup's details and the one-time consent (test_device_details.py)
    "alias",
    "assigned_user",
    "department",
    "asset_tag",
    "consent",
    "requested_at",
    "discovery_listed_at",
    "category",  # what the PC is used for (test_device_categories.py)
    # Pending only (null elsewhere): the newest request's code name and versions (test_access_history.py)
    "request_code",
    "request_agent_version",
    "request_setup_version",
    "setup_request",  # what the PC sent in Orbit Setup (test_pending_request.py)
    "agent_version",  # T1b: the Devices list's "Orbit agent" column and filter (test_agent_auto.py)
}
DETAIL_KEYS = SUMMARY_KEYS | {
    "orbit_doctor",  # request 142: PC Helper 0.7.3's Orbit Doctor report (None before 0.7.3)
    "av_risk",  # request 157: the antivirus on the PC and what it may do to PC Helper
    "hardware",
    "os",
    "ips",
    "open_ports",
    "software",
    "security",
    "risky_ports",
    "risky_software",
    "security_issues",
    "sessions",
    "session_history",
    "session_host",
    "users",
    "users_totals",
    "last_logons",
    "remote",
    "remote_link",  # T7 (test_remote_link.py)
    "zabbix_host_id",
    "agent_version",
    "notes",
    "switch",
    "connected_switch_port",
    "view_only",
    "retired_at",
    "replaced_by",
    "identity_claims",
    "enrollment",  # Phase 2b (test_device_details.py)
    "wake",  # can Orbit wake it from sleep (test_wake.py)
}


def _pending(admin: TestClient) -> dict[str, dict]:
    return {d["hostname"]: d for d in admin.get("/api/devices/pending").json()["items"]}


def test_list_shape_and_filters(admin: TestClient) -> None:
    body = admin.get("/api/devices").json()
    assert set(body) == {"items", "total", "as_of"}
    assert body["as_of"].endswith("Z")
    assert body["total"] >= 170
    assert len(body["items"]) == 100
    assert set(body["items"][0]) == SUMMARY_KEYS
    assert all(d["state"] == "approved" for d in body["items"])

    page2 = admin.get("/api/devices?limit=50&offset=50").json()
    assert page2["items"][0]["id"] == body["items"][50]["id"]

    rdp = admin.get("/api/devices?type=rdp_server&limit=500").json()
    assert rdp["total"] == 20
    assert all(d["sessions_count"] is not None for d in rdp["items"])

    br1 = room_id(admin, "BR1", "R2")
    in_room = admin.get(f"/api/devices?room_id={br1}&limit=500").json()["items"]
    assert in_room and all(d["room_id"] == br1 and d["branch_name"] == "Branch 1" for d in in_room)

    online = admin.get("/api/devices?online=online&limit=500").json()
    offline = admin.get("/api/devices?online=offline&limit=500").json()
    assert online["total"] + offline["total"] <= body["total"]
    assert online["total"] > offline["total"]
    assert all(d["online"] == "offline" for d in offline["items"])

    q = admin.get("/api/devices?q=ho-sr-rdp0").json()
    assert q["total"] == 9

    assert admin.get("/api/devices?limit=501").status_code == 422
    assert admin.get("/api/devices?type=toaster").status_code == 422


def test_detail_and_metrics(admin: TestClient) -> None:
    server = admin.get("/api/devices?q=HO-SR-RDP01").json()["items"][0]
    d = admin.get(f"/api/devices/{server['id']}").json()
    assert set(d) == DETAIL_KEYS
    assert d["type"] == "rdp_server"
    assert d["hardware"]["bios_serial"] == d["serial"]
    assert d["os"]["name"].startswith("Windows Server")
    assert d["ips"][0]["ip"] == d["primary_ip"]
    assert d["remote"]["rdp_address"] == d["primary_ip"]
    assert isinstance(d["sessions"], list)
    assert any(p["port"] == 3389 for p in d["open_ports"])

    for metric, unit in (("cpu", "%"), ("ram", "%"), ("rx", "bps"), ("tx", "bps"), ("latency", "ms")):
        m = admin.get(f"/api/devices/{server['id']}/metrics?metric={metric}&range=1h").json()
        assert m["metric"] == metric and m["unit"] == unit
        assert len(m["points"]) == 60
        ts, value = m["points"][0]
        assert ts.endswith("Z") and isinstance(value, float)
    assert len(admin.get(f"/api/devices/{server['id']}/metrics?metric=cpu&range=24h").json()["points"]) == 144
    assert len(admin.get(f"/api/devices/{server['id']}/metrics?metric=cpu&range=7d").json()["points"]) == 168
    assert admin.get(f"/api/devices/{server['id']}/metrics?metric=disk").status_code == 422

    r = admin.get("/api/devices/999999")
    assert r.status_code == 404 and r.json()["code"] == "not_found"


def test_rdp_client_detail_lists_its_sessions(admin: TestClient) -> None:
    sessions = admin.get("/api/rdp/sessions").json()["items"]
    s = sessions[0]
    d = admin.get(f"/api/devices/{s['client_device_id']}").json()
    assert d["type"] == "rdp_client"
    assert any(x["id"] == s["id"] for x in d["sessions"])


def test_pending_list(admin: TestClient) -> None:
    body = admin.get("/api/devices/pending").json()
    assert set(body) == {"items", "total"}
    assert body["total"] == 10  # 7 agent devices + 3 unknown from the scan
    assert all(d["state"] == "pending" and d["room_id"] is None for d in body["items"])
    assert sum(1 for d in body["items"] if d["type"] == "unknown") == 3
    # Every request shows when it was made (Orbit Setup's details, else when Orbit first saw the device).
    assert all(d["requested_at"] for d in body["items"])
    # The device list doesn't carry it (Pending only).
    assert all(d["requested_at"] is None for d in admin.get("/api/devices").json()["items"])


def test_approve_single(admin: TestClient) -> None:
    pend = _pending(admin)
    dev = pend["DESKTOP-7GH2K1Q"]
    room = room_id(admin, "HO", "R2")
    r = admin.post(f"/api/devices/{dev['id']}/approve", json={"room_id": room, "type": "pc"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == SUMMARY_KEYS
    assert body["state"] == "approved" and body["room_id"] == room and body["room_name"] == "Sales"
    r = admin.post(f"/api/devices/{dev['id']}/approve", json={"room_id": room})
    assert r.status_code == 409 and r.json()["code"] == "not_pending"
    r = admin.post(f"/api/devices/{pend['LAPTOP-SALES04']['id']}/approve", json={"room_id": 99999})
    assert r.status_code == 404
    assert admin.get("/api/audit?action=device.approve").json()["total"] >= 1


def test_approve_bulk_with_naming_rule(admin: TestClient) -> None:
    pend = _pending(admin)
    ids = [d["id"] for d in pend.values()] + [999999]
    r = admin.post("/api/devices/approve-bulk", json={"ids": ids, "use_naming_rule": True})
    assert r.status_code == 200, r.text
    body = r.json()
    # HO-R2-PC26, BR1-R2-PC19, BR3-R1-PC16, HO-R3-PC16 match branch+room codes.
    assert body["approved"] == 4
    reasons = {s["id"]: s["reason"] for s in body["skipped"]}
    assert reasons[999999] == "not_found"
    assert reasons[pend["DESKTOP-7GH2K1Q"]["id"]] == "naming_rule_no_match"
    assert reasons[pend["LAPTOP-SALES04"]["id"]] == "naming_rule_no_match"

    pc = admin.get(f"/api/devices/{pend['BR1-R2-PC19']['id']}").json()
    assert pc["room_id"] == room_id(admin, "BR1", "R2")

    # Fallback room for what the rule could not place.
    fallback = room_id(admin, "HO", "R3")
    r = admin.post(
        "/api/devices/approve-bulk",
        json={
            "ids": [pend["DESKTOP-7GH2K1Q"]["id"], pend["HO-R2-PC26"]["id"]],
            "use_naming_rule": True,
            "room_id": fallback,
        },
    ).json()
    assert r["approved"] == 1
    assert r["skipped"] == [{"id": pend["HO-R2-PC26"]["id"], "reason": "not_pending"}]

    r = admin.post(
        "/api/devices/approve-bulk", json={"ids": [pend["LAPTOP-SALES04"]["id"]], "use_naming_rule": False}
    ).json()
    assert r == {"approved": 0, "skipped": [{"id": pend["LAPTOP-SALES04"]["id"], "reason": "no_room"}]}


def test_manual_add_patch_retire(admin: TestClient) -> None:
    room = room_id(admin, "BR2", "R2")
    r = admin.post(
        "/api/devices",
        json={
            "hostname": "BR2-R2-SW01",
            "type": "switch",
            "ip": "10.10.2.3",
            "room_id": room,
            "notes": "Unmanaged 16-port",
        },
    )
    assert r.status_code == 201, r.text
    d = r.json()
    assert set(d) == DETAIL_KEYS
    assert d["state"] == "approved" and d["type"] == "switch" and d["serial"].startswith("MANUAL-")
    assert d["ips"][0]["prefix"] == 24 and d["ips"][0]["gateway"] == "10.10.2.1"

    r = admin.post("/api/devices", json={"hostname": "X", "type": "printer", "ip": "not-an-ip", "room_id": room})
    assert r.status_code == 422
    r = admin.post(
        "/api/devices",
        json={"hostname": "X", "type": "printer", "ip": "10.10.2.9", "room_id": room, "serial": d["serial"]},
    )
    assert r.status_code == 409 and r.json()["code"] == "serial_exists"

    r = admin.patch(f"/api/devices/{d['id']}", json={"hostname": "BR2-R2-SW02", "notes": None})
    assert r.status_code == 200
    assert r.json()["hostname"] == "BR2-R2-SW02" and r.json()["notes"] is None

    assert admin.delete(f"/api/devices/{d['id']}").status_code == 204
    after = admin.get(f"/api/devices/{d['id']}").json()
    assert after["state"] == "retired"
    retired = admin.get("/api/devices?state=retired").json()
    assert any(x["id"] == d["id"] for x in retired["items"])
    assert all(x["id"] != d["id"] for x in admin.get("/api/devices?limit=500").json()["items"])
    actions = {a["action"] for a in admin.get("/api/audit?action=device").json()["items"]}
    assert {"device.create", "device.update", "device.retire"} <= actions


def test_retire_reason_and_undo_within_a_minute(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Request 120: Retire takes a reason (audit + device history); Undo brings the device back as it was (1 minute)."""
    room = room_id(admin, "BR2", "R2")
    r = admin.post(
        "/api/devices", json={"hostname": "BR2-R2-PRN01", "type": "printer", "ip": "10.10.2.31", "room_id": room}
    )
    assert r.status_code == 201, r.text
    d = r.json()

    # Nothing to undo before a retire
    assert admin.post(f"/api/devices/{d['id']}/undo-retire").json()["code"] == "not_retired"

    r = admin.request("DELETE", f"/api/devices/{d['id']}", json={"reason": "  Clicked by mistake  "})
    assert r.status_code == 204
    retire = next(a for a in admin.get("/api/audit?action=device.retire").json()["items"] if a["target_id"] == d["id"])
    assert retire["detail"]["reason"] == "Clicked by mistake"

    r = admin.post(f"/api/devices/{d['id']}/undo-retire")
    assert r.status_code == 200, r.text
    back = admin.get(f"/api/devices/{d['id']}").json()
    assert back["state"] == "approved" and back["room_id"] == room
    actions = {a["action"] for a in admin.get("/api/audit?action=device").json()["items"]}
    assert "device.retire_undo" in actions

    # A pending device goes back to Pending; a retire without a body still works
    pending = admin.get("/api/devices?state=pending&limit=500").json()["items"]
    p = next(x for x in pending if x["type"] != "unknown")
    assert admin.delete(f"/api/devices/{p['id']}").status_code == 204
    assert admin.post(f"/api/devices/{p['id']}/undo-retire").status_code == 200
    assert admin.get(f"/api/devices/{p['id']}").json()["state"] == "pending"

    # After the minute, Undo is refused
    import app.routers.devices as devices_router

    monkeypatch.setattr(devices_router, "UNDO_RETIRE_SECONDS", -1)
    assert admin.delete(f"/api/devices/{d['id']}").status_code == 204
    r = admin.post(f"/api/devices/{d['id']}/undo-retire")
    assert r.status_code == 409 and r.json()["code"] == "undo_expired"
    assert admin.get(f"/api/devices/{d['id']}").json()["state"] == "retired"

    # The reason is limited to 300 characters
    r = admin.request("DELETE", f"/api/devices/{p['id']}", json={"reason": "x" * 301})
    assert r.status_code == 422


def test_room_delete_blocked_when_devices(admin: TestClient) -> None:
    room = room_id(admin, "HO", "R1")
    r = admin.delete(f"/api/rooms/{room}")
    assert r.status_code == 409 and r.json()["code"] == "not_empty"
