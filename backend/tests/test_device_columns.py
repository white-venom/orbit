"""Device list columns: brand, model, CPU, RAM, storage, antivirus and Windows activation (+ filters, Security)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import risk
from app.db import make_sessionmaker
from app.models import Device
from app.providers.demo import DEMO_SHARED_PC
from app.providers.zabbix import map_inventory, map_windows_activation
from app.seed import demo_activation

NOT_ACTIVATED = {"HO-R3-PC11", "BR3-R1-PC03", "HO-R2-PC19", DEMO_SHARED_PC}  # the demo's not-activated devices


def _inv_items(inv: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {"orbit.inventory": {"key_": "orbit.inventory", "lastvalue": json.dumps(inv)}}


def _devices(c: TestClient, query: str = "") -> dict[str, dict[str, Any]]:
    r = c.get(f"/api/devices?limit=500{query}")
    assert r.status_code == 200, r.text
    return {d["hostname"]: d for d in r.json()["items"]}


# ---- Agent mapping ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "status"),
    [(0, "unlicensed"), (1, "licensed"), (2, "grace"), (3, "grace"), (4, "grace"), (5, "notification"), (6, "grace")],
)
def test_status_codes(code: int, status: str) -> None:
    assert map_windows_activation({"status_code": code})["status"] == status


def test_map_licensed_keeps_details() -> None:
    raw = {
        "status": "licensed",
        "status_code": 1,
        "channel": " Retail\u0000",
        "product": "Windows(R), Professional edition",
        "partial_key": "7vcxy",
    }
    assert map_windows_activation(raw) == {
        "status": "licensed",
        "status_code": 1,
        "channel": "Retail",
        "product": "Windows(R), Professional edition",
        "partial_key": "7VCXY",
    }


def test_map_code_wins_over_text_and_text_alone_works() -> None:
    assert map_windows_activation({"status": "licensed", "status_code": 5})["status"] == "notification"
    assert map_windows_activation({"status": "Grace"})["status"] == "grace"
    assert map_windows_activation({"status": "unlicensed", "status_code": None})["status"] == "unlicensed"


@pytest.mark.parametrize(
    "raw",
    [None, "licensed", 42, [], {}, {"status": "activated"}, {"status_code": 9}, {"status_code": True}, {"status": 1}],
)
def test_map_garbage_is_unknown(raw: Any) -> None:
    out = map_windows_activation(raw)
    assert out["status"] == "unknown"
    assert out["status_code"] is None


def test_map_never_keeps_a_full_product_key() -> None:
    full = "ABCDE-FGHIJ-KLMNO-PQRST-UVWXY"
    out = map_windows_activation({"status_code": 1, "partial_key": full, "product": f"Windows {full}", "channel": full})
    assert out["partial_key"] is None
    assert full not in json.dumps(out)
    assert out["product"] == "Windows"
    assert out["channel"] is None
    assert map_windows_activation({"partial_key": "AB-12"})["partial_key"] is None


def test_map_inventory_stores_activation_under_os() -> None:
    inv = {"hostname": "PC1", "os": {"name": "Windows 11 Pro"}, "windows_activation": {"status_code": 0}}
    out = map_inventory(_inv_items(inv))
    assert out["os"]["windows_activation"]["status"] == "unlicensed"
    # An older agent (no windows_activation key) leaves it out: "not reported", not "unknown".
    del inv["windows_activation"]
    assert "windows_activation" not in map_inventory(_inv_items(inv))["os"]
    # A garbage value from the agent is "unknown".
    inv["windows_activation"] = "oops"
    assert map_inventory(_inv_items(inv))["os"]["windows_activation"]["status"] == "unknown"


def test_antivirus_state_rule() -> None:
    wu = {"pending_count": 0, "last_installed_at": None}
    assert risk.antivirus_state(None) == "not_reported"
    assert risk.antivirus_state({}) == "not_reported"
    assert risk.antivirus_state({"antivirus": None, "windows_update": wu}) == "none"
    av = {"name": "Microsoft Defender Antivirus", "enabled": True, "up_to_date": True}
    assert risk.antivirus_state({"antivirus": av}) == "ok"
    assert risk.antivirus_state({"antivirus": {**av, "up_to_date": False}}) == "outdated"
    assert risk.antivirus_state({"antivirus": {**av, "enabled": False, "up_to_date": False}}) == "off"


def test_activation_group_and_issue() -> None:
    assert risk.activation_group("licensed") == "licensed"
    assert {risk.activation_group(s) for s in ("unlicensed", "grace", "notification")} == {"not_licensed"}
    assert risk.activation_group("unknown") == risk.activation_group(None) == "unknown"
    now = datetime(2026, 9, 28, tzinfo=UTC)
    issues = risk.security_issues("pc", [], None, None, now, {"status": "notification", "channel": "Retail"})
    assert [(i["kind"], i["severity"]) for i in issues] == [("windows_not_activated", "warning")]
    assert "Settings → System → Activation" in issues[0]["detail"] and "Retail" in issues[0]["detail"]
    assert risk.security_issues("pc", [], None, None, now, {"status": "licensed"}) == []
    assert risk.security_issues("pc", [], None, None, now, {"status": "unknown"}) == []
    assert risk.security_issues("pc", [], None, None, now) == []


def test_demo_activation_values() -> None:
    pc = demo_activation("HO-R1-PC01", False, "Windows 10 Pro")
    assert pc["status"] == "licensed" and pc["channel"] in ("OEM", "Retail")
    assert len(pc["partial_key"]) == 5 and pc == demo_activation("HO-R1-PC01", False, "Windows 10 Pro")
    server = demo_activation("HO-SR-RDP01", True, "Windows Server 2022 Standard")
    assert server["channel"] == "Volume MAK" and server["product"] == "Windows(R), ServerStandard edition"
    assert demo_activation("HO-R3-PC11", False, "Windows 10 Pro")["status"] == "unlicensed"


# ---- API ----------------------------------------------------------------------------------------


def test_list_has_the_new_columns(admin: TestClient) -> None:
    devs = _devices(admin)
    pc = devs["HO-R1-PC01"]
    assert pc["manufacturer"] and pc["model"] and pc["cpu"]
    assert pc["ram_gb"] in (8, 16)
    assert pc["storage_total_gb"] > pc["storage_free_gb"] > 0
    assert pc["antivirus"]["name"] == "Microsoft Defender Antivirus"
    assert pc["antivirus"]["state"] in ("ok", "outdated", "off")
    assert pc["windows_activation"]["status"] == "licensed" and pc["windows_activation"]["channel"] in ("OEM", "Retail")
    assert set(pc["windows_activation"]) == {"status", "channel"}  # details only on the device page

    # Storage = the sum of the fixed disks (demo servers have C: + E:).
    server = devs["HO-SR-RDP01"]
    detail = admin.get(f"/api/devices/{server['id']}").json()
    disks = detail["hardware"]["disks"]
    assert len(disks) == 2
    assert server["storage_total_gb"] == round(sum(d["size_gb"] for d in disks), 1)
    assert server["storage_free_gb"] == round(sum(d["free_gb"] for d in disks), 1)
    assert server["windows_activation"] == {"status": "licensed", "channel": "Volume MAK"}

    assert devs["HO-R2-PC15"]["antivirus"]["state"] == "off"
    assert devs["HO-R3-PC11"]["windows_activation"]["status"] == "unlicensed"
    assert devs[DEMO_SHARED_PC]["windows_activation"]["status"] == "notification"


def test_devices_without_the_agent_get_null(admin: TestClient) -> None:
    devs = _devices(admin)
    for host in ("HO-SR-SW01", "HO-R1-PRN01"):  # switch and printer added by hand
        d = devs[host]
        assert d["antivirus"] is None and d["windows_activation"] is None
        assert d["manufacturer"] is None and d["ram_gb"] is None and d["storage_total_gb"] is None
    rdp_only = [d for d in devs.values() if d["discovered_by"] == "rdp"]
    assert rdp_only
    assert all(d["antivirus"] is None and d["windows_activation"] is None and d["cpu"] is None for d in rdp_only)
    pending_scan = [d for d in admin.get("/api/devices/pending").json()["items"] if d["discovered_by"] == "scan"]
    assert pending_scan and all(d["antivirus"] is None and d["manufacturer"] is None for d in pending_scan)


def test_activation_filter(admin: TestClient) -> None:
    not_licensed = _devices(admin, "&activation=not_licensed")
    assert set(not_licensed) == NOT_ACTIVATED
    assert {d["windows_activation"]["status"] for d in not_licensed.values()} == {"unlicensed", "grace", "notification"}
    licensed = _devices(admin, "&activation=licensed")
    assert licensed and not (set(licensed) & NOT_ACTIVATED)
    assert all(d["windows_activation"]["status"] == "licensed" for d in licensed.values())
    assert "HO-SR-SW01" not in licensed  # switches never match
    assert _devices(admin, "&activation=unknown") == {}
    assert admin.get("/api/devices?activation=yes").status_code == 422


def test_older_agent_is_unknown_and_not_reported(admin: TestClient) -> None:
    session = make_sessionmaker(admin.app.state.engine)()  # type: ignore[attr-defined]
    try:
        d = session.scalars(select(Device).where(Device.hostname == "HO-R1-PC02")).one()
        d.os = {k: v for k, v in (d.os or {}).items() if k != "windows_activation"}
        d.security = None
        session.commit()
    finally:
        session.close()
    row = _devices(admin)["HO-R1-PC02"]
    assert row["windows_activation"] is None
    assert row["antivirus"] == {"state": "not_reported", "name": None, "risk": "none"}
    assert set(_devices(admin, "&activation=unknown")) == {"HO-R1-PC02"}
    assert set(_devices(admin, "&antivirus=not_reported")) == {"HO-R1-PC02"}
    assert "HO-R1-PC02" in _devices(admin, "&not_reported=antivirus")  # same rule as the Security page
    detail = admin.get(f"/api/devices/{row['id']}").json()
    assert detail["windows_activation"] is None
    assert not [i for i in detail["security_issues"] if i["kind"] == "windows_not_activated"]


def test_antivirus_filter(admin: TestClient) -> None:
    off = _devices(admin, "&antivirus=off")
    assert {"HO-R2-PC15", "BR1-R2-PC08"} <= set(off)
    assert all(d["antivirus"]["state"] == "off" for d in off.values())
    ok = _devices(admin, "&antivirus=ok")
    assert ok and all(d["antivirus"]["state"] == "ok" for d in ok.values())
    assert _devices(admin, "&antivirus=none") == {}
    assert admin.get("/api/devices?antivirus=maybe").status_code == 422
    # Filters combine with the others.
    both = _devices(admin, "&antivirus=ok&activation=not_licensed&type=pc")
    assert set(both) <= NOT_ACTIVATED and all(d["type"] == "pc" for d in both.values())


def test_detail_has_activation_details_and_issue(admin: TestClient) -> None:
    dev = _devices(admin)["HO-R3-PC11"]
    d = admin.get(f"/api/devices/{dev['id']}").json()
    wa = d["windows_activation"]
    assert wa["status"] == "unlicensed" and wa["status_code"] == 0
    assert wa["product"] == "Windows(R), Professional edition"
    assert len(wa["partial_key"]) == 5
    issue = next(i for i in d["security_issues"] if i["kind"] == "windows_not_activated")
    assert issue["severity"] == "warning" and issue["title"] == "Windows is not activated"
    assert "Settings → System → Activation" in issue["detail"]
    ok = admin.get(f"/api/devices/{_devices(admin)['HO-R1-PC01']['id']}").json()
    assert not [i for i in ok["security_issues"] if i["kind"] == "windows_not_activated"]
    assert ok["windows_activation"]["status_code"] == 1


def test_security_page_counts_activation(admin: TestClient) -> None:
    body = admin.get("/api/security").json()
    act = body["activation"]
    assert sum(act.values()) == body["totals"]["devices"]
    assert act["not_licensed"] == len(NOT_ACTIVATED) and act["unknown"] == 0
    flagged = {i["hostname"] for i in body["issues"] if i["kind"] == "windows_not_activated"}
    assert flagged == NOT_ACTIVATED
    grace = next(i for i in body["issues"] if i["hostname"] == "HO-R2-PC19" and i["kind"] == "windows_not_activated")
    assert grace["title"] == "Windows activation grace period" and grace["severity"] == "warning"
    # The antivirus numbers still come from the same rule as the device list.
    states = [d["antivirus"]["state"] for d in _devices(admin).values() if d["antivirus"]]
    assert body["antivirus"]["off"] == states.count("off")
    assert body["antivirus"]["outdated"] == states.count("outdated")
