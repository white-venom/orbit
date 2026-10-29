"""Request 142: Orbit Doctor's report (PC Helper 0.7.3, item orbit.doctor): cleaned into Device.hardware["doctor"],
shown on the device page (DeviceDetail.orbit_doctor), and the 24-hour back-off alert."""

from __future__ import annotations

import json
from types import SimpleNamespace

from app import orbit_doctor as od
from app.providers.zabbix import KEY_DOCTOR, KEY_INVENTORY, ORBIT_ITEM_PREFIXES, map_inventory
from app.schemas import OrbitDoctorOut
from app.timeutil import utcnow

RAW = {
    "doctor": True,
    "version": "0.7.3",
    "last_run_at": "2026-10-22T09:00:00Z",
    "last_result": "repaired",
    "engine": "installed",
    "checks": {"files": "repaired", "hosts": "failed", "Bad Name!": "ok"},
    # PowerShell writes a one-item array as the item alone.
    "backoff": {"check": "hosts", "fails": 2, "next_at": "2026-10-22T10:00:00Z", "detail": "no address answers"},
    "repairs": [
        {"at": "2026-10-22T08:00:00Z", "check": "files", "ok": True, "detail": "restored collectors/ips.ps1"},
        {"at": "2026-10-22T09:00:00Z", "check": "tasks", "ok": True, "detail": "Orbit Live re-created"},
    ],
    "reported": [{"at": "2026-10-22T07:00:00Z", "check": "monitor", "detail": "disabled by OFFICE\\amit"}],
    "remote_stuck": False,
    "install_run": None,
    "checked_at": "2026-10-22T09:01:00Z",
}


def test_clean_keeps_the_shape_and_drops_bad_values() -> None:
    doc = od.clean(RAW)
    assert doc is not None
    assert doc["doctor"] is True and doc["version"] == "0.7.3" and doc["last_result"] == "repaired"
    assert doc["checks"] == {"files": "repaired", "hosts": "failed"}  # a bad check name is dropped
    assert doc["backoff"] == [
        {"check": "hosts", "fails": 2, "next_at": "2026-10-22T10:00:00Z", "detail": "no address answers"}
    ]
    assert [r["check"] for r in doc["repairs"]] == ["tasks", "files"]  # newest first
    assert doc["reported"][0]["detail"] == "disabled by OFFICE\\amit"
    OrbitDoctorOut.model_validate(doc)  # always valid for the device page
    assert od.clean({"doctor": False})["doctor"] is False  # type: ignore[index]
    assert od.clean("not json") is None and od.clean({"other": 1}) is None


def test_wmi_hangs_from_pc_helper_0_7_8() -> None:
    """O139: the WMI reads that did not answer in time; a one-item array, bad values and old PC Helpers are fine."""
    raw = {
        **RAW,
        "wmi_hangs": [
            {
                "at": "2026-10-26T05:00:00Z",
                "collector": "inventory",
                "query": "root/cimv2:Win32_BIOS",
                "seconds": 8,
                "kind": "hung",
            },
            {
                "at": "2026-10-26T05:30:00Z",
                "collector": "Bad Name!",
                "query": "x" * 500,
                "seconds": "slow",
                "kind": "timeout",
            },
            {"collector": "security", "seconds": 5},  # no query: dropped
        ],
        "wmi_hangs_24h": 14,
    }
    doc = od.clean(raw)
    assert doc is not None
    first, second = doc["wmi_hangs"]  # newest first
    assert (first["collector"], len(first["query"]), first["seconds"], first["kind"]) == (None, 200, None, "timeout")
    assert second == {
        "at": "2026-10-26T05:00:00Z",
        "collector": "inventory",
        "query": "root/cimv2:Win32_BIOS",
        "seconds": 8.0,
        "kind": "hung",
    }
    assert doc["wmi_hangs_24h"] == 14
    OrbitDoctorOut.model_validate(doc)
    one = od.clean({**RAW, "wmi_hangs": {"query": "root/cimv2:Win32_Battery", "kind": "odd"}})
    assert one is not None and one["wmi_hangs"][0]["kind"] == "hung"
    old = od.clean(RAW)  # PC Helper before 0.7.8
    assert old is not None and old["wmi_hangs"] == [] and old["wmi_hangs_24h"] == 0


def test_frozen_monitor_and_clock_fields_from_pc_helper_0_7_9() -> None:
    raw = {
        **RAW,
        "checks": {**RAW["checks"], "monitor_hung": "repaired"},
        "monitor_hung_24h": 3,
        "monitor_hung_last_at": "2026-10-29T05:35:08Z",
        "clock_skew_seconds": 177.4,
        "clock_fixed_at": "2026-10-29T05:40:00Z",
    }
    doc = od.clean(raw)
    assert doc is not None and doc["checks"]["monitor_hung"] == "repaired"
    assert (doc["monitor_hung_24h"], doc["clock_skew_seconds"]) == (3, 177.4)
    assert doc["monitor_hung_last_at"] == "2026-10-29T05:35:08Z" and doc["clock_fixed_at"] == "2026-10-29T05:40:00Z"
    OrbitDoctorOut.model_validate(doc)
    assert od.CHECK_LABELS["monitor_hung"] == "a frozen monitoring agent"
    bad = od.clean({**RAW, "clock_skew_seconds": "slow", "monitor_hung_24h": -1})
    assert bad is not None and bad["clock_skew_seconds"] is None and bad["monitor_hung_24h"] == 0
    assert od.clean({**RAW, "clock_skew_seconds": 10**7})["clock_skew_seconds"] is None  # type: ignore[index]


def test_mapped_next_to_the_hardware_and_read_every_refresh() -> None:
    assert KEY_DOCTOR in ORBIT_ITEM_PREFIXES
    inv = {"device_key": "K", "hostname": "PC1"}
    out = map_inventory({KEY_INVENTORY: {"lastvalue": json.dumps(inv)}, KEY_DOCTOR: {"lastvalue": json.dumps(RAW)}})
    assert out["hardware"]["doctor"]["version"] == "0.7.3"
    assert "doctor" not in map_inventory({KEY_INVENTORY: {"lastvalue": json.dumps(inv)}})["hardware"]


def test_backoff_alert_only_at_the_day_step() -> None:
    d = SimpleNamespace(id=7, hostname="PC7", room_id=None, hardware={"doctor": od.clean(RAW)})
    assert od.backoff_alerts([d], utcnow()) == {}
    raw = {**RAW, "backoff": [{"check": "monitor", "fails": 4, "detail": "the MSI is missing"}]}
    d.hardware = {"doctor": od.clean(raw)}
    [(key, alert)] = od.backoff_alerts([d], utcnow()).items()
    assert key == "doctor_backoff:7" and "the monitoring service" in alert["title"]
    assert "the MSI is missing" in alert["summary"] and "Repair PC Helper" in alert["summary"]
