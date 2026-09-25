"""Locations page: bulk moves, naming rule, CSV layout import/export, branch/room management."""

from __future__ import annotations

import csv
import io
from typing import Any

from conftest import branch_id, room_id, staff_client
from fastapi.testclient import TestClient


def _device(c: TestClient, hostname: str) -> dict[str, Any]:
    items = c.get(f"/api/devices?q={hostname}&limit=500").json()["items"]
    return next(d for d in items if d["hostname"] == hostname)


def _audit(c: TestClient, action: str) -> list[dict[str, Any]]:
    return c.get(f"/api/audit?action={action}&limit=500").json()["items"]  # type: ignore[no-any-return]


# ---- bulk-update -------------------------------------------------------------------------------------------


def test_bulk_move_and_type(admin: TestClient) -> None:
    a, b = _device(admin, "BR1-R1-PC01"), _device(admin, "BR1-R1-PC02")
    target = room_id(admin, "BR1", "R2")
    r = admin.post("/api/devices/bulk-update", json={"ids": [a["id"], b["id"], 999999, a["id"]], "room_id": target})
    assert r.status_code == 200, r.text
    assert r.json() == {"updated": 2, "skipped": [{"id": 999999, "reason": "not_found"}]}
    assert _device(admin, "BR1-R1-PC01")["room_id"] == target

    # Same room again: nothing changes. Type only: works without a room.
    r = admin.post("/api/devices/bulk-update", json={"ids": [a["id"]], "room_id": target}).json()
    assert r == {"updated": 0, "skipped": [{"id": a["id"], "reason": "no_change"}]}
    r = admin.post("/api/devices/bulk-update", json={"ids": [a["id"]], "type": "pc"}).json()
    assert r["updated"] == 1 and _device(admin, "BR1-R1-PC01")["type"] == "pc"

    entries = _audit(admin, "device.bulk_update")
    assert len(entries) == 3  # one entry per call, the no-change call included
    moved = next(e for e in entries if e["detail"]["room_id"] == target and e["detail"]["updated"])
    assert {u["id"] for u in moved["detail"]["updated"]} == {a["id"], b["id"]}
    assert moved["detail"]["room"] == "Branch 1 → Stores"


def test_bulk_update_validation(admin: TestClient) -> None:
    a = _device(admin, "BR1-R1-PC01")
    r = admin.post("/api/devices/bulk-update", json={"ids": [a["id"]]})
    assert r.status_code == 422
    r = admin.post("/api/devices/bulk-update", json={"ids": [a["id"]], "room_id": 999999})
    assert r.status_code == 404 and r.json()["code"] == "room_not_found"
    r = admin.post("/api/devices/bulk-update", json={"ids": [a["id"]], "type": "toaster"})
    assert r.status_code == 422
    r = admin.post("/api/devices/bulk-update", json={"ids": [], "type": "pc"})
    assert r.status_code == 422
    pending = admin.get("/api/devices/pending").json()["items"][0]
    r = admin.post("/api/devices/bulk-update", json={"ids": [pending["id"]], "type": "pc"}).json()
    assert r["skipped"] == [{"id": pending["id"], "reason": "not_approved"}]


def test_bulk_update_scope(admin: TestClient) -> None:
    br1 = branch_id(admin, "BR1")
    c = staff_client(
        admin, "br1mgr", ["devices.view", "devices.manage"], {"all": False, "branch_ids": [br1], "room_ids": []}
    )
    mine = _device(admin, "BR1-R1-PC03")
    other = _device(admin, "HO-R1-PC01")
    # Target room outside the scope: refused as a whole.
    r = c.post("/api/devices/bulk-update", json={"ids": [mine["id"]], "room_id": room_id(admin, "HO", "R2")})
    assert r.status_code == 404
    # A device outside the scope is skipped as not found; the own one moves.
    r = c.post(
        "/api/devices/bulk-update", json={"ids": [mine["id"], other["id"]], "room_id": room_id(admin, "BR1", "R2")}
    )
    assert r.json() == {"updated": 1, "skipped": [{"id": other["id"], "reason": "not_found"}]}
    assert _device(admin, "HO-R1-PC01")["room_id"] == other["room_id"]

    viewer = staff_client(admin, "viewer1", ["devices.view"], {"all": True})
    for path in ("bulk-update", "place-by-name", "import-layout"):
        assert viewer.post(f"/api/devices/{path}", json={}).status_code == 403
    assert viewer.get("/api/devices/export-layout").status_code == 403


# ---- place-by-name --------------------------------------------------------------------------------------


def test_place_by_name_dry_run_and_apply(admin: TestClient) -> None:
    a = _device(admin, "BR2-R1-PC01")
    b = _device(admin, "BR2-R1-PC02")
    wrong = room_id(admin, "HO", "R3")
    assert (
        admin.post("/api/devices/bulk-update", json={"ids": [a["id"], b["id"]], "room_id": wrong}).json()["updated"]
        == 2
    )
    # One name that matches no room and one with no pattern.
    admin.patch(f"/api/devices/{_device(admin, 'BR3-R1-PC01')['id']}", json={"hostname": "BR3-R9-PC01"})
    admin.patch(f"/api/devices/{_device(admin, 'BR3-R1-PC02')['id']}", json={"hostname": "ZZ9-R1-PC02"})
    admin.patch(f"/api/devices/{_device(admin, 'BR3-R1-PC03')['id']}", json={"hostname": "RECEPTION"})
    audits_before = len(_audit(admin, "device.place_by_name"))

    r = admin.post("/api/devices/place-by-name", json={"dry_run": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["applied"] is False
    assert {m["hostname"] for m in body["moves"]} == {"BR2-R1-PC01", "BR2-R1-PC02"}
    mv = next(m for m in body["moves"] if m["hostname"] == "BR2-R1-PC01")
    assert mv["from_room_id"] == wrong and mv["from_label"] == "Head Office → IT"
    assert mv["to_room_id"] == room_id(admin, "BR2", "R1") and mv["to_label"] == "Branch 2 → Billing"
    reasons = {u["hostname"]: u["reason"] for u in body["unmatched"]}
    assert reasons == {"BR3-R9-PC01": "unknown_room", "ZZ9-R1-PC02": "unknown_branch", "RECEPTION": "no_pattern"}
    assert body["already_placed"] > 100
    # Dry run changed nothing and wrote no audit entry.
    assert _device(admin, "BR2-R1-PC01")["room_id"] == wrong
    assert len(_audit(admin, "device.place_by_name")) == audits_before

    # Apply only one of the two.
    r = admin.post("/api/devices/place-by-name", json={"dry_run": False, "ids": [a["id"], 999999]}).json()
    assert r["applied"] is True and [m["id"] for m in r["moves"]] == [a["id"]]
    assert r["unmatched"] == [{"id": 999999, "hostname": "", "reason": "not_found"}]
    assert _device(admin, "BR2-R1-PC01")["room_id"] == room_id(admin, "BR2", "R1")
    assert _device(admin, "BR2-R1-PC02")["room_id"] == wrong
    entry = _audit(admin, "device.place_by_name")[0]
    assert entry["detail"]["moves"][0]["id"] == a["id"]


def test_place_by_name_scope(admin: TestClient) -> None:
    br1 = branch_id(admin, "BR1")
    pc = _device(admin, "BR1-R1-PC05")
    # Name points at another branch the manager cannot see.
    admin.patch(f"/api/devices/{pc['id']}", json={"hostname": "HO-R1-PC99"})
    c = staff_client(
        admin, "br1mgr2", ["devices.view", "devices.manage"], {"all": False, "branch_ids": [br1], "room_ids": []}
    )
    body = c.post("/api/devices/place-by-name", json={"dry_run": False}).json()
    assert body["moves"] == []
    assert {u["hostname"]: u["reason"] for u in body["unmatched"]} == {"HO-R1-PC99": "unknown_branch"}
    assert _device(admin, "HO-R1-PC99")["room_id"] == pc["room_id"]


# ---- import / export -------------------------------------------------------------------------------------


def test_export_layout(admin: TestClient) -> None:
    pc = _device(admin, "HO-R1-PC01")
    admin.patch(f"/api/devices/{pc['id']}", json={"notes": '=HYPERLINK("http://x")'})
    r = admin.get("/api/devices/export-layout")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"] and ".csv" in r.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(r.text.lstrip("\ufeff"))))
    assert rows[0] == ["hostname", "branch_code", "room_code", "type", "ip", "notes"]
    row = next(x for x in rows if x[0] == "HO-R1-PC01")
    assert row[1:4] == ["HO", "R1", pc["type"]]
    assert row[5] == '\'=HYPERLINK("http://x")'  # formula neutralised
    assert len(rows) - 1 == admin.get("/api/devices?limit=500").json()["total"]
    assert _audit(admin, "device.export_layout")

    # Export is limited to the manager's scope.
    br1 = branch_id(admin, "BR1")
    c = staff_client(
        admin, "br1exp", ["devices.view", "devices.manage"], {"all": False, "branch_ids": [br1], "room_ids": []}
    )
    rows = list(csv.reader(io.StringIO(c.get("/api/devices/export-layout").text.lstrip("\ufeff"))))
    assert rows[1:] and all(x[1] == "BR1" for x in rows[1:])


def test_export_then_import_is_a_no_op(admin: TestClient) -> None:
    pc = _device(admin, "HO-R1-PC01")
    admin.patch(f"/api/devices/{pc['id']}", json={"notes": "-5 dB, @desk"})
    text = admin.get("/api/devices/export-layout").text
    r = admin.post("/api/devices/import-layout", json={"csv": text, "dry_run": True})
    assert r.status_code == 200, r.text
    rows = r.json()["rows"]
    assert rows and {x["action"] for x in rows} == {"no_change"}


def test_import_preview_and_apply(admin: TestClient) -> None:
    a, b = _device(admin, "BR1-R1-PC01"), _device(admin, "BR1-R1-PC02")
    csv_text = (
        "\ufeffHostname,Branch_Code,Room_Code,Type,Notes\r\n"
        "br1-r1-pc01,br2,r2,server,Moved for audit\r\n"  # case-insensitive, move + type + notes
        "BR1-R1-PC02,BR1,R1,,\r\n"  # no change (notes column empty, notes already empty)
        "BR1-R1-PC03,BR1,R1,RDP connected PC,\r\n"  # alias -> rdp_client, same as now
        "NOPE-HOST,BR1,R1,,\r\n"
        "BR1-R1-PC04,BR9,R1,,\r\n"
        "BR1-R1-PC05,BR1,R7,,\r\n"
        "BR1-R1-PC06,BR1,R2,toaster,\r\n"
        "BR1-R1-PC07,,,,\r\n"
        "BR1-R1-PC01,BR1,R1,,\r\n"  # repeated hostname
        "BR1-R1-PC08,BR1\r\n"  # too few columns
        "\r\n"
        "BR1-R1-PC09,BR1,R1,pc,\r\n"  # type-only update
    )
    before = len(_audit(admin, "device.import_layout"))
    r = admin.post("/api/devices/import-layout", json={"csv": csv_text, "dry_run": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["applied"] is False
    rows = {x["line"]: x for x in body["rows"]}
    assert rows[2]["action"] == "move" and rows[2]["device_id"] == a["id"]
    assert rows[2]["from"] == "Branch 1 → Billing" and rows[2]["to"] == "Branch 2 → Dispatch"
    assert rows[2]["type_change"] == {"from": "rdp_client", "to": "server"} and rows[2]["notes_change"] is True
    assert rows[3]["action"] == "no_change" and rows[3]["device_id"] == b["id"]
    assert rows[4]["action"] == "no_change"
    assert rows[5]["error"] == "No approved device has this hostname" and rows[5]["device_id"] is None
    assert "Unknown branch code 'BR9'" in rows[6]["error"]
    assert "no room with code 'R7'" in rows[7]["error"]
    assert "Unknown type 'toaster'" in rows[8]["error"]
    assert "both required" in rows[9]["error"]
    assert "already on line 2" in rows[10]["error"]
    assert "Expected 5 columns, found 2" in rows[11]["error"]
    assert rows[13]["action"] == "update" and rows[13]["type_change"] == {"from": "rdp_client", "to": "pc"}
    # Dry run: nothing changed, nothing audited.
    assert _device(admin, "BR1-R1-PC01")["room_id"] == room_id(admin, "BR1", "R1")
    assert len(_audit(admin, "device.import_layout")) == before

    r = admin.post("/api/devices/import-layout", json={"csv": csv_text, "dry_run": False}).json()
    assert r["applied"] is True
    moved = admin.get(f"/api/devices/{a['id']}").json()
    assert moved["room_id"] == room_id(admin, "BR2", "R2") and moved["type"] == "server"
    assert moved["notes"] == "Moved for audit"
    assert _device(admin, "BR1-R1-PC09")["type"] == "pc"
    entry = _audit(admin, "device.import_layout")[0]
    assert entry["detail"]["errors"] == 7
    assert {c["id"] for c in entry["detail"]["changes"]} == {a["id"], _device(admin, "BR1-R1-PC09")["id"]}


def test_import_rejects_bad_files(admin: TestClient) -> None:
    def post(text: str) -> Any:
        return admin.post("/api/devices/import-layout", json={"csv": text, "dry_run": True})

    r = post("")
    assert r.status_code == 422 and r.json()["code"] == "bad_csv"
    r = post("hostname,branch_code\nX,BR1\n")
    assert r.status_code == 422 and r.json()["code"] == "bad_header" and "room_code" in r.json()["detail"]
    r = post("hostname,branch_code,room_code,colour\nX,BR1,R1,red\n")
    assert r.status_code == 422 and "colour" in r.json()["detail"]
    r = post("hostname,branch_code,room_code,type,type\nX,BR1,R1,pc,pc\n")
    assert r.status_code == 422 and "twice" in r.json()["detail"]
    r = post("hostname,branch_code,room_code\n")
    assert r.status_code == 422 and r.json()["code"] == "bad_csv"
    r = post('hostname,branch_code,room_code\n"unclosed,BR1,R1\n')
    assert r.status_code == 422 and r.json()["code"] == "bad_csv"
    many = "hostname,branch_code,room_code\n" + "".join(f"H{i},BR1,R1\n" for i in range(2001))
    r = post(many)
    assert r.status_code == 422 and r.json()["code"] == "too_many_rows"
    ok = "hostname,branch_code,room_code\n" + "".join(f"H{i},BR1,R1\n" for i in range(2000))
    assert post(ok).status_code == 200


def test_import_scope(admin: TestClient) -> None:
    br1 = branch_id(admin, "BR1")
    c = staff_client(
        admin, "br1imp", ["devices.view", "devices.manage"], {"all": False, "branch_ids": [br1], "room_ids": []}
    )
    text = "hostname,branch_code,room_code\nBR1-R1-PC10,HO,R1\nHO-R1-PC02,BR1,R1\nBR1-R1-PC11,BR1,R2\n"
    rows = c.post("/api/devices/import-layout", json={"csv": text, "dry_run": False}).json()["rows"]
    assert "Unknown branch code 'HO'" in rows[0]["error"]
    assert rows[1]["error"] == "No approved device has this hostname"
    assert rows[2]["action"] == "move"
    assert _device(admin, "HO-R1-PC02")["room_id"] == room_id(admin, "HO", "R1")
    assert _device(admin, "BR1-R1-PC11")["room_id"] == room_id(admin, "BR1", "R2")


# ---- branches and rooms ------------------------------------------------------------------------------------


def test_unassigned_filter(admin: TestClient) -> None:
    r = admin.get("/api/devices?unassigned=true")
    assert r.status_code == 200 and r.json()["total"] == 0
    # Deleting a room with only retired devices leaves them without a room; approved ones cannot get there.
    new_room = admin.post(
        "/api/rooms", json={"branch_id": branch_id(admin, "BR3"), "name": "Store", "code": "R5"}
    ).json()
    pc = _device(admin, "BR3-R1-PC04")
    admin.post("/api/devices/bulk-update", json={"ids": [pc["id"]], "room_id": new_room["id"]})
    assert admin.delete(f"/api/rooms/{new_room['id']}").status_code == 409
    admin.delete(f"/api/devices/{pc['id']}")
    assert admin.delete(f"/api/rooms/{new_room['id']}").status_code == 204
    retired = admin.get("/api/devices?unassigned=true&state=retired").json()["items"]
    assert [d["id"] for d in retired] == [pc["id"]]


def test_room_move_between_branches(admin: TestClient) -> None:
    rid = room_id(admin, "BR3", "R1")
    br2 = branch_id(admin, "BR2")
    # BR2 already has R1: the code clashes.
    r = admin.patch(f"/api/rooms/{rid}", json={"branch_id": br2})
    assert r.status_code == 409 and r.json()["code"] == "code_exists"
    r = admin.patch(f"/api/rooms/{rid}", json={"branch_id": br2, "code": "R3", "name": "Office"})
    assert r.status_code == 200 and r.json()["branch_id"] == br2
    assert _device(admin, "BR3-R1-PC01")["branch_id"] == br2
    assert _audit(admin, "room.update")[0]["detail"]["branch_id"] == br2


def test_branch_delete_with_empty_rooms(admin: TestClient) -> None:
    b = admin.post("/api/branches", json={"name": "Branch 4", "code": "br4", "is_head_office": False}).json()
    assert b["code"] == "BR4"
    r1 = admin.post("/api/rooms", json={"branch_id": b["id"], "name": "Front", "code": "R1"}).json()
    admin.post("/api/rooms", json={"branch_id": b["id"], "name": "Back", "code": "R2"})
    pc = _device(admin, "BR3-R1-PC05")
    admin.post("/api/devices/bulk-update", json={"ids": [pc["id"]], "room_id": r1["id"]})

    r = admin.delete(f"/api/branches/{b['id']}?with_empty_rooms=true")
    assert r.status_code == 409 and r.json()["code"] == "not_empty"
    assert "1 devices in: Front (1)" in r.json()["detail"]
    admin.post("/api/devices/bulk-update", json={"ids": [pc["id"]], "room_id": room_id(admin, "BR3", "R1")})
    r = admin.delete(f"/api/branches/{b['id']}")
    assert r.status_code == 409 and "2 rooms" in r.json()["detail"]
    assert admin.delete(f"/api/branches/{b['id']}?with_empty_rooms=true").status_code == 204
    assert all(x["code"] != "BR4" for x in admin.get("/api/tree").json())
    entry = _audit(admin, "branch.delete")[0]
    assert {r["code"] for r in entry["detail"]["rooms"]} == {"R1", "R2"}


def test_branch_writes_need_all_scope(admin: TestClient) -> None:
    br1 = branch_id(admin, "BR1")
    c = staff_client(
        admin, "br1only", ["devices.view", "devices.manage"], {"all": False, "branch_ids": [br1], "room_ids": []}
    )
    assert c.post("/api/branches", json={"name": "X", "code": "X1"}).status_code == 403
    assert c.patch(f"/api/branches/{br1}", json={"name": "Renamed"}).status_code == 403
    assert c.delete(f"/api/branches/{br1}?with_empty_rooms=true").status_code == 403
    # Rooms inside the own branch are fine.
    r = c.post("/api/rooms", json={"branch_id": br1, "name": "Pantry", "code": "R9"})
    assert r.status_code == 201
    assert c.patch(f"/api/rooms/{r.json()['id']}", json={"name": "Kitchen"}).status_code == 200
    assert c.delete(f"/api/rooms/{r.json()['id']}").status_code == 204
