"""Request 161: the Devices list's "PC specs" line and the antivirus product + risk."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import pc_specs
from app.antivirus_guides import list_brief


@pytest.mark.parametrize(
    ("raw", "short"),
    [
        ("Intel(R) Core(TM) i5-10400 CPU @ 2.90GHz", "Core i5-10400"),
        ("13th Gen Intel(R) Core(TM) i7-13700", "Core i7-13700"),
        ("AMD Ryzen 5 5600G with Radeon Graphics", "Ryzen 5 5600G"),
        ("Intel(R) Xeon(R) CPU E5-2650 v4 @ 2.20GHz", "Xeon E5-2650 v4"),
        ("Intel(R) Pentium(R) CPU G4560 @ 3.50GHz", "Pentium G4560"),
        ("", None),
        (None, None),
    ],
)
def test_cpu_short(raw: Any, short: str | None) -> None:
    assert pc_specs.cpu_short(raw) == short


@pytest.mark.parametrize(
    ("gb", "label"),
    [(237.9, "256 GB"), (476.9, "512 GB"), (931.5, "1 TB"), (1862.6, "2 TB"), (465.8, "500 GB"), (0, None), ("x", None)],
)
def test_disk_size_label(gb: Any, label: str | None) -> None:
    assert pc_specs.disk_size_label(gb) == label


def test_ram_and_os_labels() -> None:
    assert pc_specs.ram_label(7.8) == "8 GB"
    assert pc_specs.ram_label(15.9) == "16 GB"
    assert pc_specs.ram_label(None) is None
    assert pc_specs.os_short("Microsoft Windows 10 Pro") == "Windows 10 Pro"
    assert pc_specs.os_short("Windows Server 2022 Standard") == "Windows Server 2022"
    assert pc_specs.os_short("Ubuntu 24.04.1 LTS") == "Ubuntu 24.04"
    assert pc_specs.os_short(None) is None


def test_build_full_inventory() -> None:
    hw = {
        "cpu": "Intel(R) Core(TM) i5-10400 CPU @ 2.90GHz",
        "cpu_cores": 6,
        "ram_gb": 7.8,
        "disks": [{"name": "C:", "size_gb": 237.9, "media": "SSD"}, {"name": "D:", "size_gb": 931.5, "media": "HDD"}],
        "physical_disks": [
            {"model": "Samsung SSD 870", "size_gb": 237.9, "media": "ssd"},
            {"model": "Seagate", "size_gb": 931.5, "media": "hdd"},
        ],
    }
    out = pc_specs.build(hw, {"name": "Microsoft Windows 10 Pro", "version": "22H2"}, "Dell OptiPlex 3080")
    assert out is not None
    assert out["line"] == "Core i5-10400 · 8 GB RAM · 1 TB HDD · Windows 10 Pro"  # the biggest disk is the main one
    assert out["details"][0] == "Machine: Dell OptiPlex 3080"
    assert any("6 cores" in x for x in out["details"])
    assert sum(x.startswith("Disk:") for x in out["details"]) == 2


def test_build_with_missing_fields() -> None:
    assert pc_specs.build(None, None) is None
    assert pc_specs.build({}, {}) is None
    out = pc_specs.build({"ram_gb": 4, "disks": [{"size_gb": 465.8}]}, {})
    assert out is not None and out["line"] == "4 GB RAM · 500 GB"  # no media known: size only
    only_os = pc_specs.build(None, {"name": "Windows 11 Pro"})
    assert only_os is not None and only_os["line"] == "Windows 11 Pro"


def _dev(name: str | None, enabled: bool = True, other: list[dict[str, Any]] | None = None) -> Any:
    sec: dict[str, Any] = {"antivirus": {"name": name, "enabled": enabled, "up_to_date": True} if name else None}
    if other is not None:
        sec["orbit_av"] = {"other_av": other}
    return SimpleNamespace(security=sec)


def test_list_brief_cases() -> None:
    assert list_brief(_dev("Microsoft Defender Antivirus")) == ("Microsoft Defender Antivirus", "none")
    assert list_brief(_dev("360 Total Security")) == ("360 Total Security", "may_block")
    assert list_brief(_dev("Quick Heal Total Security")) == ("Quick Heal Total Security", "may_block")
    # Windows reports Defender but another product is the one that is on.
    both = _dev("Microsoft Defender Antivirus", other=[{"name": "Quick Heal Total Security", "enabled": True}])
    assert list_brief(both) == ("Quick Heal Total Security", "may_block")
    assert list_brief(_dev(None)) == (None, "none")


def test_list_has_specs_and_antivirus_risk(admin: TestClient) -> None:
    items = {d["hostname"]: d for d in admin.get("/api/devices?limit=500").json()["items"]}
    pc = items["HO-R1-PC02"]
    assert pc["specs"]["line"].count(" · ") >= 2
    assert pc["antivirus"]["risk"] == "none"
    assert items["BR1-R2-PC08"]["antivirus"] == {"state": "ok", "name": "360 Total Security", "risk": "may_block"} or (
        items["BR1-R2-PC08"]["antivirus"]["risk"] == "may_block"
        and items["BR1-R2-PC08"]["antivirus"]["name"] == "360 Total Security"
    )
    assert items["HO-R2-PC15"]["antivirus"]["name"] == "Quick Heal Total Security"


def test_may_block_filter(admin: TestClient) -> None:
    r = admin.get("/api/devices?limit=500&av_risk=may_block")
    assert r.status_code == 200
    names = {d["hostname"] for d in r.json()["items"]}
    assert {"BR1-R2-PC08", "HO-R2-PC15"} <= names
    assert all(d["antivirus"]["risk"] == "may_block" for d in r.json()["items"])
    assert admin.get("/api/devices?av_risk=blocked").status_code == 422
