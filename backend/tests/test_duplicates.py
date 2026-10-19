"""Request 119: likely duplicate device records (app/duplicates.py, GET /duplicates)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from conftest import staff_client
from control_helpers import audit_rows
from fastapi.testclient import TestClient

from app.duplicates import find_groups
from app.models import Device


def _d(i: int, name: str, by: str = "agent", state: str = "approved", **kw: Any) -> Any:
    return SimpleNamespace(
        id=i,
        hostname=name,
        discovered_by=by,
        state=state,
        type="pc",
        primary_ip=kw.get("ip"),
        ips=kw.get("ips"),
        mesh_node_id=kw.get("mesh"),
        last_seen_at=None,
    )


def test_priyanshu_three_records_one_group_keeps_the_agent() -> None:
    agent = _d(30, "PRIYANSHU-IT", ips=[{"ip": "192.168.5.40", "mac": "AA-BB-CC-DD-EE-01"}])
    rdp = _d(20, "priyanshu-it", by="rdp", ip="192.168.5.40")
    scan = _d(10, "192.168.5.40", by="scan", ips=[{"ip": "192.168.5.40", "mac": "aa:bb:cc:dd:ee:01"}])
    (g,) = find_groups([scan, rdp, agent])
    assert g.keep_id == 30 and [d.id for d in g.devices] == [30, 10, 20]
    assert "same name" in g.reasons[20] and "same MAC address" in g.reasons[10]


def test_two_agent_pcs_sharing_an_ip_are_not_duplicates() -> None:
    a = _d(1, "PC-A", ip="192.168.5.50")
    b = _d(2, "PC-B", ip="192.168.5.50")
    assert find_groups([a, b]) == []


def test_mesh_node_and_netbios_name_match_retired_ignored() -> None:
    long_name = _d(1, "DESKTOP-ACCOUNTS-01", mesh="node//x")
    short = _d(2, "DESKTOP-ACCOUNTS", by="rdp")  # the first 15 characters, as an RDP client reports it
    other = _d(3, "SOMETHING", mesh="node//x", state="pending")
    gone = _d(4, "DESKTOP-ACCOUNTS-01", state="retired")
    (g,) = find_groups([long_name, short, other, gone])
    assert {d.id for d in g.devices} == {1, 2, 3} and g.keep_id == 1


def _add(c: TestClient, key: str, name: str, by: str, state: str = "approved") -> int:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = Device(device_key=key, serial=key, hostname=name, type="pc", state=state, discovered_by=by)
        db.add(d)
        db.commit()
        return int(d.id)


def test_merge_keeps_the_agent_record(admin: TestClient) -> None:
    keep = _add(admin, "DUP-AGENT", "DUP-PC-77", "agent")
    rdp = _add(admin, "DUP-RDP", "DUP-PC-77", "rdp")
    other = _add(admin, "DUP-OTHER", "UNRELATED-PC-78", "scan")
    staff = staff_client(admin, "dup.viewer", ["devices.view"], {"all": True})
    assert staff.post("/api/duplicates/merge", json={"keep_id": keep, "merge_ids": [rdp]}).status_code == 403
    r = admin.post("/api/duplicates/merge", json={"keep_id": keep, "merge_ids": [other]})
    assert r.status_code == 409 and r.json()["code"] == "not_duplicates"
    assert admin.post("/api/duplicates/merge", json={"keep_id": keep, "merge_ids": [keep]}).status_code == 422
    r = admin.post("/api/duplicates/merge", json={"keep_id": keep, "merge_ids": [rdp]})
    assert r.status_code == 200, r.text
    assert r.json() == {"keep_id": keep, "merged": [rdp]}
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        gone = db.get(Device, rdp)
        assert gone.state == "retired" and gone.hardware["discovery"]["superseded_by"] == keep
        assert db.get(Device, keep).state == "approved"
    row = audit_rows(admin, "device.merge")[-1]
    assert row["merged"][0]["id"] == rdp and row["hostname"] == "DUP-PC-77"
    # Already merged: retired, so not again.
    assert admin.post("/api/duplicates/merge", json={"keep_id": keep, "merge_ids": [rdp]}).status_code == 409


def test_api_lists_groups(admin: TestClient) -> None:
    r = admin.get("/api/duplicates")
    assert r.status_code == 200, r.text
    for g in r.json()["groups"]:
        assert len(g["devices"]) >= 2 and g["devices"][0]["id"] == g["keep_id"]
