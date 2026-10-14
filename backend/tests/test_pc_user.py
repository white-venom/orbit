"""Request 103: the user name shown next to a PC's name, and finding a PC by it (app/pc_user.py)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.pc_user import bare_user, pc_user_name


def test_person_name_wins_over_the_signed_in_user() -> None:
    assert pc_user_name("Sujeet Kansal", "OFFICE\\pankaj") == "Sujeet Kansal"
    assert pc_user_name("  Sujeet Kansal ", None) == "Sujeet Kansal"


def test_signed_in_user_is_used_without_the_domain_when_no_person_is_set() -> None:
    assert pc_user_name(None, "OFFICE\\pankaj") == "pankaj"
    assert pc_user_name("", "sujeet@office") == "sujeet"
    assert pc_user_name("   ", "Asha") == "Asha"


def test_nothing_known_shows_nothing() -> None:
    assert pc_user_name(None, None) is None
    assert pc_user_name("", "") is None
    assert bare_user("NT AUTHORITY\\SYSTEM") is None
    assert bare_user("DWM-1") is None
    assert bare_user("WIN-OBU4J742GQC$") is None


def _pc(admin: TestClient) -> dict:
    items = admin.get("/api/devices", params={"limit": 500, "type": "pc"}).json()["items"]
    return next(i for i in items if not i["assigned_user"])


def test_device_list_user_name_and_search(admin: TestClient) -> None:
    pc = _pc(admin)
    # No person set: the signed-in Windows user (live), or nothing when no one is signed in.
    assert pc["user_name"] == pc_user_name(None, pc["logged_in_user"])
    r = admin.patch(f"/api/devices/{pc['id']}", json={"assigned_user": "Sujeet Kansal"})
    assert r.status_code == 200, r.text
    for needle in ("Sujeet Kansal", "sujeet kan", "KANSAL"):
        found = admin.get("/api/devices", params={"q": needle, "limit": 500}).json()["items"]
        assert [i["id"] for i in found] == [pc["id"]], needle
        assert found[0]["user_name"] == "Sujeet Kansal"


def test_device_list_search_finds_the_signed_in_user(admin: TestClient) -> None:
    items = admin.get("/api/devices", params={"limit": 500}).json()["items"]
    pc = next(i for i in items if not i["assigned_user"] and i["user_name"])
    found = admin.get("/api/devices", params={"q": pc["user_name"].upper(), "limit": 500}).json()["items"]
    ids = [i["id"] for i in found]
    assert pc["id"] in ids


def test_control_device_picker_carries_the_person_name(admin: TestClient) -> None:
    pc = _pc(admin)
    admin.patch(f"/api/devices/{pc['id']}", json={"assigned_user": "Neha Verma"})
    picked = admin.get("/api/control/devices", params={"right": "scripts.run"}).json()["items"]
    by_id = {d["id"]: d for d in picked}
    if pc["id"] in by_id:  # only PCs with the Orbit agent are listed
        assert by_id[pc["id"]]["user_name"] == "Neha Verma"
    assert all("user_name" in d for d in picked)


def test_report_tables_carry_the_person_name(admin: TestClient) -> None:
    pc = _pc(admin)
    admin.patch(f"/api/devices/{pc['id']}", json={"assigned_user": "Ravi Shah"})
    rows = admin.get("/api/reports/compliance").json()["devices"]
    mine = next(r for r in rows if r["id"] == pc["id"])
    assert mine["user_name"] == "Ravi Shah"
    assert all("user_name" in r for r in rows)
    updates = admin.get("/api/windows-updates").json()["items"]
    assert all("user_name" in r for r in updates)
    for r in updates:
        if r["id"] == pc["id"]:
            assert r["user_name"] == "Ravi Shah"
    issues = admin.get("/api/security").json()["issues"]
    assert all("user_name" in i for i in issues)
