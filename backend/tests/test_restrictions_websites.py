"""The `websites` restriction (docs/policy-contract.md section 1, PHASE3-PLAN 9a): site pattern rules, profile and
exception validation, the always-allowed list in the policy, loosening rules and migration 0026."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from conftest import db_url_for
from control_helpers import audit_rows, dev_id, step_up
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select

from alembic import command
from app import restrictions as rx
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.db import BACKEND_DIR, make_engine
from app.models import Device
from app.text_rules import normalize_site, site_problem
from app.timeutil import utcnow


def _until(days: float) -> str:
    return (utcnow() + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _db(c: TestClient) -> Any:
    return c.app.state.sessionmaker()  # type: ignore[attr-defined]


def _policy(c: TestClient, hostname: str) -> dict[str, Any]:
    with _db(c) as db:
        ctx = rx.PolicyContext.load(db, utcnow())
        d = db.scalar(select(Device).where(Device.hostname == hostname))
        return rx.device_policy(ctx, d)


# ---- the pattern rules --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "saved"),
    [
        ("youtube.com", "youtube.com"),
        ("  YouTube.COM ", "youtube.com"),
        ("*.facebook.com", "facebook.com"),
        ("https://*.Example.com/Path/A", "https://example.com/Path/A"),
        (".exact.example.com", ".exact.example.com"),
        ("portal.broker.in:8443/login", "portal.broker.in:8443/login"),
        ("192.168.10.20", "192.168.10.20"),
        ("orbit", "orbit"),
    ],
)
def test_site_patterns_accepted(raw: str, saved: str) -> None:
    site = normalize_site(raw)
    assert site == saved and site_problem(site) is None


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "*",
        "a*b.com",
        "exa mple.com",
        "http://",
        "ftp://example.com",
        "example.com:99999",
        "x.com\nevil.com",  # a line break inside (one at the end is trimmed)
        "x.com\tevil.com",
        "-bad.com",
        'a"b.com',
    ],
)
def test_site_patterns_refused(raw: str) -> None:
    assert site_problem(normalize_site(raw)) is not None


def test_clean_entry_websites() -> None:
    e = rx.clean_entry(
        "websites", {"mode": "enforce", "value": "block", "sites": ["Youtube.com", "*.youtube.com", "x.in"]}
    )
    assert e == {"mode": "enforce", "value": "block", "sites": ["youtube.com", "x.in"]}
    with pytest.raises(ValueError, match="at least one site"):
        rx.clean_entry("websites", {"mode": "enforce", "value": "allow", "sites": []})
    # An empty block list is harmless; report mode may have an empty allow list (nothing is applied).
    rx.clean_entry("websites", {"mode": "enforce", "value": "block", "sites": []})
    rx.clean_entry("websites", {"mode": "report", "value": "allow", "sites": []})
    with pytest.raises(ValueError, match="refused"):
        rx.clean_entry("websites", {"mode": "enforce", "value": "block", "sites": ["*"]})
    with pytest.raises(ValueError, match="at most"):
        rx.clean_entry("websites", {"mode": "report", "value": "block", "sites": [f"s{i}.com" for i in range(901)]})
    full = rx.clean_settings({})
    assert full["websites"] == {"mode": "off", "value": "block", "sites": []}
    assert "sites" not in rx.clean_entry("usb_storage", {"mode": "off", "value": "blocked", "sites": ["a.com"]})


def test_loosening_rules() -> None:
    def w(mode: str, value: str, *sites: str) -> dict[str, Any]:
        return {"mode": mode, "value": value, "sites": list(sites)}

    blk = w("enforce", "block", "a.com", "b.com")
    assert rx.is_looser("websites", blk, w("enforce", "block", "a.com"))  # fewer blocked sites
    assert not rx.is_looser("websites", blk, w("enforce", "block", "a.com", "b.com", "c.com"))
    assert rx.is_looser("websites", w("enforce", "allow", "a.com"), w("enforce", "block", "a.com"))  # allow -> block
    assert rx.is_looser("websites", w("enforce", "allow", "a.com"), w("enforce", "allow", "a.com", "b.com"))
    assert not rx.is_looser("websites", w("enforce", "allow", "a.com", "b.com"), w("enforce", "allow", "a.com"))
    assert rx.is_looser("websites", blk, w("report", "block", "a.com", "b.com"))
    # Block list -> allow only: looser only when a blocked site (or a subdomain of it) is now allowed.
    assert not rx.is_looser("websites", blk, w("enforce", "allow", "news.com"))
    assert rx.is_looser("websites", blk, w("enforce", "allow", "m.a.com"))
    assert rx.is_looser("websites", blk, w("enforce", "allow", "https://b.com/page"))
    assert not rx.is_looser("websites", blk, w("enforce", "allow", "ba.com"))
    # An enforced empty block list blocks nothing, so dropping it loosens nothing; adding sites to it is stricter.
    assert not rx.is_looser("websites", w("enforce", "block"), w("off", "block"))
    assert not rx.is_looser("websites", w("enforce", "block"), w("enforce", "block", "a.com"))
    assert rx.sites_overlap(["portal.broker.in:8443/login"], [".broker.in"])


# ---- profiles, exceptions, policy ---------------------------------------------------------------------------------


def test_profile_exception_and_policy(admin: TestClient) -> None:
    step_up(admin, DEV_ADMIN_PASSWORD)
    bad = {"websites": {"mode": "enforce", "value": "allow", "sites": []}}
    r = admin.post("/api/restrictions/profiles", json={"name": "Web", "settings": bad})
    assert r.status_code == 422 and "at least one site" in r.text
    good = {"websites": {"mode": "enforce", "value": "block", "sites": ["YouTube.com", "*.facebook.com"]}}
    r = admin.post("/api/restrictions/profiles", json={"name": "Web", "settings": good})
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    assert r.json()["settings"]["websites"]["sites"] == ["youtube.com", "facebook.com"]
    pc = dev_id(admin, "BR2-R1-PC02")
    admin.post("/api/restrictions/assignments", json={"target": "device", "target_id": pc, "profile_id": pid})

    admin.patch("/api/restrictions/settings", json={"never_block": ["Portal.Broker.in", "*.nse.com"]})
    summary = admin.get("/api/restrictions/summary").json()
    assert summary["never_block"] == ["portal.broker.in", "nse.com"]
    assert any(c["key"] == "websites" for c in summary["catalog"])
    assert audit_rows(admin, "restrictions.settings")[0]["never_block"]["to"] == ["portal.broker.in", "nse.com"]
    r = admin.patch("/api/restrictions/settings", json={"never_block": ["bad host"]})
    assert r.status_code == 422

    web = _policy(admin, "BR2-R1-PC02")["settings"]["websites"]
    assert web == {
        "mode": "enforce",
        "value": "block",
        "sites": ["youtube.com", "facebook.com"],
        "always_allow": ["orbit", "mesh.orbit", "portal.broker.in", "nse.com"],
    }
    # A device exception replaces the list for that PC only.
    body = {
        "setting": "websites",
        "mode": "enforce",
        "value": "block",
        "sites": ["facebook.com"],
        "note": "Dealer may open YouTube news",
        "until": _until(5),
    }
    r = admin.post(f"/api/restrictions/devices/{pc}/exceptions", json=body)
    assert r.status_code == 201, r.text
    assert r.json()["sites"] == ["facebook.com"]
    assert _policy(admin, "BR2-R1-PC02")["settings"]["websites"]["sites"] == ["facebook.com"]
    detail = admin.get(f"/api/restrictions/devices/{pc}").json()
    row = next(s for s in detail["settings"] if s["key"] == "websites")
    assert row["source"] == "exception" and row["sites"] == ["facebook.com"]
    # The change of the list changes the policy version (the agent re-applies).
    v1 = _policy(admin, "BR2-R1-PC02")["policy_version"]
    admin.delete(f"/api/restrictions/devices/{pc}/exceptions/websites")
    assert _policy(admin, "BR2-R1-PC02")["policy_version"] != v1
    # Other PCs (default profile, websites off) get no websites entry.
    assert "websites" not in _policy(admin, "BR1-R1-PC01")["settings"]


def test_migration_0026_adds_sites(tmp_path: Path) -> None:
    url = db_url_for(tmp_path, "m26.db")
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "0026")
    engine = make_engine(url)
    assert "sites" in {c["name"] for c in inspect(engine).get_columns("restriction_exceptions")}
    engine.dispose()
    command.downgrade(cfg, "0021")
    engine = make_engine(url)
    assert "sites" not in {c["name"] for c in inspect(engine).get_columns("restriction_exceptions")}
    engine.dispose()
