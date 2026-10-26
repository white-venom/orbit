"""Request 139: antivirus guides, product matching and the per-PC risk."""

from __future__ import annotations

from pathlib import Path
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


def test_public_guides_cover_all_with_folders() -> None:
    gs = ag.public_guides()
    assert len(gs) == 15
    for g in gs:
        assert "patterns" not in g
        assert r"C:\Program Files\Orbit" in g["folders"]
        assert len(g["step_images"]) == len(g["steps"])
        if g["needs_action"]:
            assert 4 <= len(g["steps"]) <= 8
        if g["steps_checked"]:
            assert g["checked_on"] and g["checked_version"] and g["checked_on"] in g["checked_note"]
        else:
            assert g["checked_on"] is None and g["checked_note"]


PUBLIC = Path(__file__).resolve().parents[2] / "frontend" / "public"


def test_screenshots_and_videos_exist_and_links_are_https() -> None:
    if not PUBLIC.is_dir():
        pytest.skip("frontend/ is not next to backend/ here")
    checked = 0
    for g in ag.public_guides():
        files = [x["src"] for shots in g["step_images"] for x in shots]
        if g["video"]:
            files.append(g["video"])
        for src in files:
            assert src.startswith(f"/av-guides/{g['id']}/"), src
            f = PUBLIC / src.lstrip("/")
            assert f.is_file(), f"missing {f}"
            assert f.stat().st_size <= (3_500_000 if src.endswith(".webm") else 260_000), f"too big: {f}"
        for shots in g["step_images"]:
            assert all(x["caption"].strip() for x in shots)
        if g["vendor_help_url"]:
            assert g["vendor_help_url"].startswith("https://")
        if g["steps_checked"]:
            checked += 1
            assert files, f"{g['id']} is checked but has no screenshots"
            assert g["vendor_help_url"]
    assert checked >= 1
    # Every file in the folder belongs to a guide (no forgotten leftovers in the build).
    named = {x["src"] for g in ag.public_guides() for s in g["step_images"] for x in s} | {
        g["video"] for g in ag.public_guides() if g["video"]
    }
    # av-guides/orbit/ is the Orbit-side walkthrough (frontend antivirus-orbit-flow.tsx and its own test), not a guide.
    on_disk = {
        "/" + p.relative_to(PUBLIC).as_posix()
        for p in (PUBLIC / "av-guides").rglob("*")
        if p.is_file() and p.relative_to(PUBLIC / "av-guides").parts[0] != "orbit"
    }
    assert on_disk == named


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

