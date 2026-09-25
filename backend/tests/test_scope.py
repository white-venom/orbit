from __future__ import annotations

from conftest import branch_id, room_id, staff_client
from fastapi.testclient import TestClient


def test_branch_scope_filters_lists(admin: TestClient) -> None:
    br1 = branch_id(admin, "BR1")
    c = staff_client(
        admin,
        "br1staff",
        ["devices.view", "rdp.view", "lines.view", "firewalls.view", "networks.view"],
        {"all": False, "branch_ids": [br1], "room_ids": []},
    )

    devices = c.get("/api/devices?limit=500").json()
    assert devices["total"] > 0
    # Own devices, plus the head office RDP servers that serve Branch 1 (demo: HO-SR-RDP01..05).
    served = [d for d in devices["items"] if d["branch_id"] != br1]
    assert sorted(d["hostname"] for d in served) == [f"HO-SR-RDP0{n}" for n in range(1, 6)]
    assert all(d["serves_branch_id"] == br1 and d["type"] == "rdp_server" for d in served)

    tree = c.get("/api/tree").json()
    assert [b["code"] for b in tree] == ["BR1"]

    ov = c.get("/api/overview").json()
    assert [b["code"] for b in ov["branches"]] == ["BR1"]
    assert ov["systems"]["total"] == devices["total"] - 2  # BR1 also has 1 switch and 1 printer
    assert ov["pending_devices"] == 0 and ov["unknown_devices"] == 0
    assert ov["lines"]["total"] == 1 and ov["firewalls"]["total"] == 1

    # Out-of-scope object -> 404
    ho_pc = admin.get("/api/devices?q=HO-R1-PC01").json()["items"][0]
    r = c.get(f"/api/devices/{ho_pc['id']}")
    assert r.status_code == 404
    assert c.get("/api/devices/pending").json()["total"] == 0

    # RDP sessions: sessions whose client PC is in BR1, plus every session on a server that serves BR1.
    served_ids = {d["id"] for d in served}
    sessions = c.get("/api/rdp/sessions").json()["items"]
    assert sessions and all(s["client_branch_name"] == "Branch 1" or s["server_id"] in served_ids for s in sessions)
    assert {s["id"] for s in c.get("/api/rdp/servers").json()["items"]} == served_ids
    hist = c.get("/api/rdp/history?limit=500").json()["items"]
    assert hist and all(s["client_name"].startswith("BR1-") or s["server_id"] in served_ids for s in hist)

    lines = c.get("/api/lines").json()["items"]
    assert [ln["name"] for ln in lines] == ["BR1 Broadband"]
    ho_line = admin.get("/api/lines").json()["items"][0]
    assert c.get(f"/api/lines/{ho_line['id']}").status_code == 404
    assert [f["name"] for f in c.get("/api/firewalls").json()["items"]] == ["BR1-FGT-01"]
    assert all(n["branch_id"] == br1 for n in c.get("/api/networks").json()["items"])


def test_room_scope(admin: TestClient) -> None:
    rid = room_id(admin, "HO", "R3")
    c = staff_client(admin, "itroom", ["devices.view"], {"all": False, "branch_ids": [], "room_ids": [rid]})
    items = c.get("/api/devices?limit=500").json()["items"]
    assert items and all(d["room_id"] == rid for d in items)
    tree = c.get("/api/tree").json()
    assert len(tree) == 1 and [r["id"] for r in tree[0]["rooms"]] == [rid]


def test_empty_scope_sees_nothing(admin: TestClient) -> None:
    c = staff_client(admin, "nobody", ["devices.view"], {"all": False, "branch_ids": [], "room_ids": []})
    assert c.get("/api/devices").json()["total"] == 0
    assert c.get("/api/tree").json() == []


def test_permission_403s(admin: TestClient) -> None:
    c = staff_client(admin, "limited", ["devices.view"], {"all": True})
    checks = [
        ("get", "/api/rdp/sessions"),
        ("get", "/api/rdp/history"),
        ("get", "/api/rdp/servers"),
        ("get", "/api/lines"),
        ("get", "/api/firewalls"),
        ("get", "/api/networks"),
        ("get", "/api/audit"),
        ("post", "/api/devices/1/approve"),
        ("post", "/api/devices/approve-bulk"),
        ("post", "/api/devices"),
        ("patch", "/api/devices/1"),
        ("delete", "/api/devices/1"),
        ("post", "/api/branches"),
        ("post", "/api/rooms"),
        ("post", "/api/lines"),
        ("post", "/api/firewalls"),
        ("post", "/api/networks"),
    ]
    for method, path in checks:
        kwargs = {"json": {}} if method in ("post", "patch") else {}
        r = getattr(c, method)(path, **kwargs)
        assert r.status_code == 403, (method, path, r.status_code, r.text)
        assert r.json()["code"] == "forbidden"
    assert c.get("/api/devices").status_code == 200
    assert c.get("/api/overview").status_code == 200
    assert c.get("/api/tree").status_code == 200
