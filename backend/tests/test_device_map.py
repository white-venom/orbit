"""Request 129: GET /map, the Map tab's branches, rooms and devices in one call, in the user's scope."""

from __future__ import annotations

from conftest import branch_id, staff_client
from fastapi.testclient import TestClient


def test_map_lists_every_approved_device_once(admin: TestClient) -> None:
    r = admin.get("/api/map")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["branches"] and body["as_of"]
    placed = [d for b in body["branches"] for room in b["rooms"] for d in room["devices"]]
    ids = [d["id"] for d in placed] + [d["id"] for d in body["unplaced"]]
    assert len(ids) == len(set(ids))
    total = admin.get("/api/devices", params={"state": "approved", "limit": 1}).json()["total"]
    assert len(ids) == total
    d = placed[0]
    assert {"id", "name", "hostname", "type", "online", "monitoring_missing", "rdp_only", "user_name", "ip"} <= set(d)
    assert d["online"] in ("online", "offline", "unknown")
    assert body["branches"][0]["is_head_office"] is True  # head office first


def test_map_follows_the_scope(admin: TestClient) -> None:
    br1 = branch_id(admin, "BR1")
    staff = staff_client(admin, "map.br1", ["devices.view"], {"all": False, "branch_ids": [br1]})
    body = staff.get("/api/map").json()
    assert [b["id"] for b in body["branches"]] == [br1]
    assert all(room["devices"] is not None for room in body["branches"][0]["rooms"])
