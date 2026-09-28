"""Regression tests for the 2026-09-28 security review (backend part; the login lockout is in test_login_lockout.py)."""

from __future__ import annotations

from conftest import branch_id, staff_client
from fastapi.testclient import TestClient


def _device_id(admin: TestClient, hostname: str) -> int:
    items = admin.get("/api/devices", params={"q": hostname}).json()["items"]
    return int(next(d["id"] for d in items if d["hostname"] == hostname))


def test_line_checker_must_be_a_device_the_user_manages(admin: TestClient) -> None:
    """Choosing a line's checker PC makes Orbit change that PC's monitoring in Zabbix (template + ping
    targets), so a branch manager may only pick a PC of their own branch."""
    br1 = branch_id(admin, "BR1")
    c = staff_client(admin, "br1lines", ["devices.view", "devices.manage", "lines.view"], {"branch_ids": [br1]})
    body = {
        "name": "BR1 member line",
        "kind": "exchange",
        "member": "Member C",
        "segments": ["NSE"],
        "branch_id": br1,
        "probe_ips": ["192.0.2.10"],
    }
    other = _device_id(admin, "HO-SR-APP01")  # head office: outside BR1
    r = c.post("/api/lines", json={**body, "check_device_id": other})
    assert r.status_code == 404, r.text
    own = _device_id(admin, "BR1-R1-PC01")
    r = c.post("/api/lines", json={**body, "check_device_id": own})
    assert r.status_code == 201, r.text
    line = r.json()
    assert c.patch(f"/api/lines/{line['id']}", json={"check_device_id": other}).status_code == 404

    # A checker an all-branch admin picked stays when the branch manager edits something else.
    assert admin.patch(f"/api/lines/{line['id']}", json={"check_device_id": other}).status_code == 200
    r = c.patch(f"/api/lines/{line['id']}", json={"name": "Renamed", "check_device_id": other})
    assert r.status_code == 200, r.text
