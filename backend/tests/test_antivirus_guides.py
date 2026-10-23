"""Request 139: antivirus guides, product matching and the per-PC risk."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import antivirus_guides as ag


@pytest.mark.parametrize(
    ("name", "pid"),
    [
        ("360 Total Security", "360"),
        ("Quick Heal Total Security", "quickheal"),
        ("Seqrite Endpoint Security", "seqrite"),
        ("K7 Total Security", "k7"),
        ("Kaspersky Internet Security", "kaspersky"),
        ("ESET Endpoint Antivirus", "eset"),
        ("Avast Free Antivirus", "avast"),
        ("AVG AntiVirus", "avg"),
        ("Norton 360", "norton"),
        ("McAfee LiveSafe", "mcafee"),
        ("Bitdefender Total Security", "bitdefender"),
        ("Trend Micro Maximum Security", "trend"),
        ("Sophos Intercept X", "sophos"),
        ("Microsoft Defender Antivirus", "defender"),
    ],
)
def test_match_known_products(name: str, pid: str) -> None:
    g = ag.match(name)
    assert g is not None and g["id"] == pid


def test_unknown_product_and_empty() -> None:
    assert ag.match("Acme Shield") is None
    assert ag.match(None) is None


def test_public_guides_cover_all_with_folders_and_unchecked_flag() -> None:
    gs = ag.public_guides()
    assert len(gs) == 15
    for g in gs:
        assert g["steps_checked"] is False
        assert "patterns" not in g
        assert r"C:\Program Files\Orbit" in g["folders"]
        if g["needs_action"]:
            assert 4 <= len(g["steps"]) <= 8


def _pc(name: str | None, other: list[dict] | None = None) -> SimpleNamespace:
    sec: dict = {}
    if name:
        sec["antivirus"] = {"name": name, "enabled": True}
    if other is not None:
        sec["orbit_av"] = {"other_av": other, "collected_at": "2026-10-23T10:00:00Z"}
    return SimpleNamespace(security=sec)


def test_risk_levels() -> None:
    assert ag.assess(_pc(None), None, None) is None
    r = ag.assess(_pc("Microsoft Defender Antivirus"), None, None)
    assert r is not None and r["risk"] == "none" and r["third_party"] is False
    r = ag.assess(_pc("Microsoft Defender Antivirus", [{"name": "360 Total Security", "enabled": True}]), None, None)
    assert r is not None and r["risk"] == "may_block" and r["known_product_id"] == "360"
    assert r["seen_at"] == "2026-10-23T10:00:00Z"
    r = ag.assess(_pc("Quick Heal Total Security"), "updated", None)
    assert r is not None and r["risk"] == "may_block" and r["known_product_id"] == "quickheal"


def test_blocked_from_update_error() -> None:
    err = r"Access to the path 'C:\Program Files\Orbit\policy.new' is denied"
    r = ag.assess(_pc("Microsoft Defender Antivirus", [{"name": "360 Total Security", "enabled": True}]), "failed", err)
    assert r is not None and r["risk"] == "blocked" and "policy.new" in (r["last_error"] or "")
    # An old success or a disk-full failure is not an antivirus block.
    r = ag.assess(_pc("K7 Total Security"), "failed", "not enough space on the disk")
    assert r is not None and r["risk"] == "may_block"
    # A block on a Defender-only PC still shows as blocked.
    r = ag.assess(_pc("Microsoft Defender Antivirus"), "failed", err)
    assert r is not None and r["risk"] == "blocked"


def test_guides_endpoint(admin) -> None:  # type: ignore[no-untyped-def]
    r = admin.get("/api/antivirus/guides")
    assert r.status_code == 200
    body = r.json()
    assert len(body["guides"]) == 15 and len(body["may_affect"]) == 7

