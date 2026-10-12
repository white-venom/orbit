"""Device categories (app/device_categories.py, routers/device_categories.py, migration 0022): the defaults, the
Admin > Categories API (rights, step-up, audit, delete rules, the built-in "Trading"), a device's category (PATCH,
filter, Pending approval), "protected during market hours" as the only source of "trading PC" (the power rule sees
the same trading PCs, the Power menu's "Trading PC" switch moves the category), Orbit Setup's enroll and the tray's
"Change details" with a category, and the migration up / down / up."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from alembic.config import Config
from conftest import db_url_for, login, make_settings, new_client, room_id, staff_client
from control_helpers import audit_rows, dev_id, step_up
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select, text
from sqlalchemy.orm import Session

from alembic import command
from app import device_categories as dc
from app import power
from app import setup as st
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.db import BACKEND_DIR, make_engine
from app.main import create_app
from app.models import AppSetting, Device, DeviceCategory, Event
from app.net_purpose import load_index
from app.providers.demo import DEMO_TRADING_PC

WED_MARKET = datetime(2026, 9, 30, 5, 30, tzinfo=UTC)  # Wednesday 11:00 IST: the market is open
REFUSED = "Trading PC during market hours (MCX open until 23:30)"
DEFAULT_NAMES = [
    "Trading",
    "Dealer desk",
    "Back office",
    "Accounts",
    "KYC",
    "Risk",
    "IT",
    "Server",
    "Development",
    "Management",
    "Front desk",
]
AGENT = {"Authorization": "Orbit-Agent " + "c4" * 32}
ALL = {"all": True, "branch_ids": [], "room_ids": []}


def _db(c: TestClient) -> Session:
    return c.app.state.sessionmaker()  # type: ignore[attr-defined, no-any-return]


def cat_id(c: TestClient, name: str) -> int:
    with _db(c) as db:
        found = db.scalar(select(DeviceCategory.id).where(DeviceCategory.name == name))
        assert found is not None, name
        return int(found)


def category_of(c: TestClient, device_id: int) -> str | None:
    d = c.get(f"/api/devices/{device_id}").json()
    return d["category"]["name"] if d["category"] else None


def guard_events(c: TestClient) -> list[str]:
    with _db(c) as db:
        return [e.title for e in db.scalars(select(Event).where(Event.kind == dc.GUARD_EVENT).order_by(Event.id))]


def refused_now(c: TestClient, device_id: int) -> str | None:
    with _db(c) as db:
        d = db.get(Device, device_id)
        assert d is not None
        return power.power_refusals(db, [d], "shutdown", forced=False, user=None, now=WED_MARKET).get(device_id)


def assert_copy_matches(c: TestClient) -> None:
    """The old column trading_pc (Device.trading_pc_copy) equals the category's protection on every device."""
    with _db(c) as db:
        rows = db.execute(
            select(Device.hostname, Device.trading_pc_copy, DeviceCategory.market_hours_guard).outerjoin(
                DeviceCategory, Device.category_id == DeviceCategory.id
            )
        ).all()
    assert rows and [h for h, copy, guard in rows if bool(copy) != bool(guard)] == []


# ---- defaults -----------------------------------------------------------------------------------------------------


def test_first_start_makes_the_default_list_once(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, auto_seed=False)
    with TestClient(create_app(settings)) as c, _db(c) as db:
        cats = dc.ordered(db)
        assert [x.name for x in cats] == DEFAULT_NAMES
        assert {x.name for x in cats if x.market_hours_guard} == {"Trading", "Dealer desk"}
        assert all(x.color in dc.COLORS for x in cats) and [x.sort for x in cats] == list(range(len(cats)))
        assert db.get(AppSetting, dc.SEEDED_KEY) is not None
        # Deleted categories never come back; the built-in "Trading" does (and is protected again).
        for x in cats:
            db.delete(x)
        db.commit()
        assert dc.ensure_defaults(db) is False
        assert [(x.name, x.market_hours_guard) for x in dc.ordered(db)] == [("Trading", True)]


def test_demo_data_has_the_trading_pc_in_trading(admin: TestClient) -> None:
    trd = admin.get(f"/api/devices/{dev_id(admin, DEMO_TRADING_PC)}").json()
    assert trd["category"] == {
        "id": cat_id(admin, "Trading"),
        "name": "Trading",
        "color": "blue",
        "market_hours_guard": True,
    }
    office = admin.get(f"/api/devices/{dev_id(admin, 'HO-R1-PC01')}").json()
    assert office["category"] is None
    assert_copy_matches(admin)


# ---- Admin > Categories -------------------------------------------------------------------------------------------


def test_categories_crud_rights_step_up_and_audit(admin: TestClient) -> None:
    viewer = staff_client(admin, "viewer", ["devices.view"], ALL)
    r = viewer.get("/api/device-categories")
    assert r.status_code == 200
    body = r.json()
    assert [x["name"] for x in body["items"]] == DEFAULT_NAMES and body["colors"] == list(dc.COLORS)
    trading = next(x for x in body["items"] if x["name"] == "Trading")
    assert trading["devices"] == 1 and trading["market_hours_guard"] is True  # the demo dealer PC
    assert [x["name"] for x in body["items"] if x["built_in"]] == ["Trading"]
    assert viewer.post("/api/device-categories", json={"name": "X"}).status_code == 403
    assert viewer.patch(f"/api/device-categories/{trading['id']}", json={"name": "X"}).status_code == 403

    # Add: trimmed, inner spaces collapsed, at the end of the list; names are unique (any case); palette colours only.
    r = admin.post("/api/device-categories", json={"name": "  Call   centre ", "color": "pink"})
    assert r.status_code == 201, r.text
    call = r.json()
    assert (call["name"], call["color"], call["market_hours_guard"], call["devices"]) == (
        "Call centre",
        "pink",
        False,
        0,
    )
    assert call["sort"] == len(DEFAULT_NAMES) and call["built_in"] is False
    assert admin.post("/api/device-categories", json={"name": "call CENTRE"}).json()["code"] == "category_exists"
    assert admin.post("/api/device-categories", json={"name": "Y", "color": "red"}).status_code == 422
    assert admin.post("/api/device-categories", json={"name": "a\tb"}).status_code == 422
    assert admin.post("/api/device-categories", json={"name": "x" * 41}).status_code == 422

    # Rename and recolour: no step-up. "Protect during market hours" and delete: "Confirm it's you" first.
    r = admin.patch(f"/api/device-categories/{call['id']}", json={"name": "Call center", "color": "teal"})
    assert r.status_code == 200 and (r.json()["name"], r.json()["color"]) == ("Call center", "teal")
    assert admin.patch(f"/api/device-categories/{call['id']}", json={"name": "Trading"}).status_code == 409
    r = admin.patch(f"/api/device-categories/{call['id']}", json={"market_hours_guard": True})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    r = admin.delete(f"/api/device-categories/{call['id']}")
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(admin, DEV_ADMIN_PASSWORD)
    assert admin.patch(f"/api/device-categories/{call['id']}", json={"market_hours_guard": True}).json()[
        "market_hours_guard"
    ]

    # The built-in "Trading": recolour yes; rename, unprotect and delete never (even with step-up).
    tid = trading["id"]
    assert admin.patch(f"/api/device-categories/{tid}", json={"color": "teal"}).json()["color"] == "teal"
    assert admin.patch(f"/api/device-categories/{tid}", json={"name": " Trading "}).status_code == 200
    for patch in ({"name": "Dealing"}, {"market_hours_guard": False}):
        r = admin.patch(f"/api/device-categories/{tid}", json=patch)
        assert r.status_code == 409 and r.json()["code"] == "category_built_in", patch
    for params in ({}, {"reassign": "none"}):
        r = admin.delete(f"/api/device-categories/{tid}", params=params)
        assert r.status_code == 409 and r.json()["code"] == "category_built_in"
    assert refused_now(admin, dev_id(admin, DEMO_TRADING_PC)) == REFUSED

    # The order: the given ids first, the rest after them.
    r = admin.post("/api/device-categories/order", json={"ids": [call["id"], cat_id(admin, "IT")]})
    assert [x["name"] for x in r.json()["items"]][:3] == ["Call center", "IT", "Trading"]

    # A protected category with devices: 409 unless its devices may be left without one; then a warning event.
    office = dev_id(admin, "HO-R1-PC01")
    assert admin.patch(f"/api/devices/{office}", json={"category_id": call["id"]}).status_code == 200
    assert refused_now(admin, office) == REFUSED
    assert_copy_matches(admin)
    # The protection of a category with devices goes off and on again: its devices follow (and the copy with them).
    assert admin.patch(f"/api/device-categories/{call['id']}", json={"market_hours_guard": False}).status_code == 200
    assert refused_now(admin, office) is None
    assert_copy_matches(admin)
    assert admin.patch(f"/api/device-categories/{call['id']}", json={"market_hours_guard": True}).status_code == 200
    assert refused_now(admin, office) == REFUSED
    assert_copy_matches(admin)
    r = admin.delete(f"/api/device-categories/{call['id']}")
    assert r.status_code == 409 and r.json()["code"] == "category_in_use"
    assert admin.delete(f"/api/device-categories/{call['id']}", params={"reassign": "none"}).status_code == 204
    assert category_of(admin, office) is None and refused_now(admin, office) is None
    assert any('Category "Call center" no longer protected' in t for t in guard_events(admin))
    assert "Call center" not in [x["name"] for x in admin.get("/api/device-categories").json()["items"]]

    assert [a["name"] for a in audit_rows(admin, "device_category.create")] == ["Call centre"]
    updates = audit_rows(admin, "device_category.update")
    assert [a.get("result") for a in updates] == [None, "refused", None, None, None, None]
    assert updates[2]["changes"] == {"market_hours_guard": {"from": False, "to": True}}
    assert updates[4]["changes"] == {"market_hours_guard": {"from": True, "to": False}} and updates[4]["devices"] == 1
    deletes = audit_rows(admin, "device_category.delete")
    assert [(a["name"], a.get("result")) for a in deletes] == [("Call center", "refused"), ("Call center", None)]
    assert deletes[1]["devices_cleared"] == 1
    assert audit_rows(admin, "device_category.reorder")[0]["order"][:2] == ["Call center", "IT"]


# ---- a device's category ------------------------------------------------------------------------------------------


def test_device_category_patch_filter_and_the_market_hours_guard(admin: TestClient) -> None:
    office = dev_id(admin, "HO-R1-PC01")
    accounts, trading = cat_id(admin, "Accounts"), cat_id(admin, "Trading")

    assert refused_now(admin, office) is None  # an office PC: no market-hours rule
    r = admin.patch(f"/api/devices/{office}", json={"category_id": accounts})
    assert r.status_code == 200 and r.json()["category"]["name"] == "Accounts"
    ids = {x["id"] for x in admin.get("/api/devices", params={"category_id": accounts, "limit": 500}).json()["items"]}
    assert office in ids and dev_id(admin, DEMO_TRADING_PC) not in ids
    none = {x["id"] for x in admin.get("/api/devices", params={"category_id": 0, "limit": 500}).json()["items"]}
    assert office not in none and dev_id(admin, "HO-R1-PC02") in none
    assert admin.patch(f"/api/devices/{office}", json={"category_id": 99999}).json()["code"] == "invalid_category"

    # A protected category is a trading PC for the market-hours rules, like the old "Trading PC" mark.
    assert admin.patch(f"/api/devices/{office}", json={"category_id": trading}).status_code == 200
    assert refused_now(admin, office) == REFUSED
    power_info = admin.get(f"/api/devices/{office}/power").json()
    assert power_info["trading_pc"] is True and power_info["category"] == "Trading"

    # Taking the protection away lowers the power rules: "Confirm it's you", and a warning event (B10).
    r = admin.patch(f"/api/devices/{office}", json={"category_id": accounts, "alias": "Desk 1"})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    d = admin.get(f"/api/devices/{office}").json()
    assert d["category"]["name"] == "Trading" and d["alias"] != "Desk 1"  # nothing of the request was saved
    step_up(admin, DEV_ADMIN_PASSWORD)
    assert admin.patch(f"/api/devices/{office}", json={"category_id": accounts}).status_code == 200
    assert refused_now(admin, office) is None
    assert admin.get(f"/api/devices/{office}/power").json()["trading_pc"] is False
    assert any('category "Trading" changed to "Accounts"' in t for t in guard_events(admin))
    rows = [a for a in audit_rows(admin, "device.update") if a["target_id"] == office]
    assert rows[-1]["category"] == {"from": "Trading", "to": "Accounts"} and rows[-2]["result"] == "refused"
    # null clears it (no protection to lose: no step-up needed).
    assert admin.patch(f"/api/devices/{office}", json={"category_id": None}).json()["category"] is None


def test_the_trading_pc_switch_and_the_category_never_disagree(admin: TestClient) -> None:
    """The Power menu's "Trading PC" switch (POST /devices/{id}/trading-pc) moves the device category; the category
    alone says "trading PC" everywhere (power rule, Power menu, device page)."""
    office = dev_id(admin, "HO-R1-PC01")
    assert admin.patch(f"/api/devices/{office}", json={"category_id": cat_id(admin, "Accounts")}).status_code == 200

    def state() -> tuple[bool, str | None, bool]:
        return (
            admin.get(f"/api/devices/{office}/power").json()["trading_pc"],
            category_of(admin, office),
            refused_now(admin, office) == REFUSED,
        )

    assert state() == (False, "Accounts", False)
    r = admin.post(f"/api/devices/{office}/trading-pc", json={"on": True})
    assert r.status_code == 200 and r.json()["trading_pc"] is True
    assert state() == (True, "Trading", True)
    assert audit_rows(admin, "power.trading_pc")[-1]["category"] == {"from": "Accounts", "to": "Trading"}
    # Already protected (Dealer desk): "on" keeps its category.
    step_up(admin, DEV_ADMIN_PASSWORD)
    dealer = cat_id(admin, "Dealer desk")
    assert admin.patch(f"/api/devices/{office}", json={"category_id": dealer}).status_code == 200
    assert admin.post(f"/api/devices/{office}/trading-pc", json={"on": True}).json()["trading_pc"] is True
    assert state() == (True, "Dealer desk", True)
    # "off" leaves it without a category (one warning event, from the switch), and the rule no longer applies.
    before = len(guard_events(admin))
    assert admin.post(f"/api/devices/{office}/trading-pc", json={"on": False}).json()["trading_pc"] is False
    assert state() == (False, None, False)
    assert len(guard_events(admin)) == before + 1 and '"Trading PC" cleared by' in guard_events(admin)[-1]
    # "off" on a device that isn't protected changes nothing.
    assert admin.patch(f"/api/devices/{office}", json={"category_id": cat_id(admin, "IT")}).status_code == 200
    assert admin.post(f"/api/devices/{office}/trading-pc", json={"on": False}).json()["trading_pc"] is False
    assert category_of(admin, office) == "IT"

    # Older code that sets Device.trading_pc moves the category the same way.
    with _db(admin) as db:
        d = db.get(Device, office)
        assert d is not None
        d.trading_pc = True
        db.commit()
    assert state() == (True, "Trading", True)
    # Code that sets only the id: the copy follows too.
    with _db(admin) as db:
        d = db.get(Device, office)
        assert d is not None
        d.category_id = cat_id(admin, "Risk")
        db.commit()
    assert state() == (False, "Risk", False)
    assert_copy_matches(admin)


def test_moving_out_of_a_protected_category_needs_power_control(admin: TestClient) -> None:
    """Like clearing the old "Trading PC" mark: staff with devices.manage but without power.control may give a PC a
    protected category, but not take it away."""
    pc = dev_id(admin, "HO-R1-PC02")
    staff = staff_client(admin, "it1", ["devices.view", "devices.manage"], ALL)
    r = staff.patch(f"/api/devices/{pc}", json={"category_id": cat_id(admin, "IT")})
    assert r.status_code == 200 and r.json()["category"]["name"] == "IT"
    assert staff.patch(f"/api/devices/{pc}", json={"category_id": cat_id(admin, "Trading")}).status_code == 200
    r = staff.patch(f"/api/devices/{pc}", json={"category_id": cat_id(admin, "IT")})
    assert r.status_code == 403 and r.json()["code"] == "forbidden"
    assert staff.patch(f"/api/devices/{pc}", json={"category_id": None}).status_code == 403
    assert category_of(admin, pc) == "Trading" and refused_now(admin, pc) == REFUSED
    refused = [a for a in audit_rows(admin, "device.update") if a.get("result") == "refused"]
    assert [a["reason"] for a in refused] == ["power_control_required", "power_control_required"]
    viewer = staff_client(admin, "v1", ["devices.view"], ALL)
    assert viewer.patch(f"/api/devices/{pc}", json={"category_id": None}).status_code == 403
    assert login(new_client(admin)).status_code == 200


def test_category_on_approval(admin: TestClient) -> None:
    pending = [x for x in admin.get("/api/devices/pending").json()["items"] if x["type"] != "unknown"]
    first, second = pending[0]["id"], pending[1]["id"]
    room = room_id(admin, "HO", "R2")
    r = admin.post(f"/api/devices/{first}/approve", json={"room_id": room, "category_id": cat_id(admin, "KYC")})
    assert r.status_code == 200 and r.json()["category"]["name"] == "KYC"
    assert audit_rows(admin, "device.approve")[-1]["category"] == {"from": None, "to": "KYC"}
    assert admin.post(f"/api/devices/{second}/approve", json={"room_id": room, "category_id": 99999}).status_code == 422
    r = admin.post(
        "/api/devices/approve-bulk",
        json={"ids": [second], "room_id": room, "categories": {str(second): cat_id(admin, "Dealer desk")}},
    )
    assert r.status_code == 200 and r.json()["approved"] == 1, r.text
    assert category_of(admin, second) == "Dealer desk"
    [bulk] = audit_rows(admin, "device.approve_bulk")
    assert bulk["categories"] == {str(second): {"from": None, "to": "Dealer desk"}}
    assert guard_events(admin) == []  # nothing was protected before
    assert_copy_matches(admin)


# ---- Orbit Setup and the tray -------------------------------------------------------------------------------------


def test_setup_enroll_and_change_details_with_a_category(admin: TestClient) -> None:
    anon = new_client(admin)
    code = admin.post("/api/install-codes", json={"label": "New PCs"}).json()["code"]
    info = anon.get("/api/setup/info", params={"code": code}).json()
    assert [x["name"] for x in info["categories"]] == DEFAULT_NAMES
    assert set(info["categories"][0]) == {"id", "name", "color"}  # the protection is IT's business
    pc = dev_id(admin, "HO-R3-PC16")  # pending
    with _db(admin) as db:
        key = db.get(Device, pc).device_key  # type: ignore[union-attr]
    body: dict[str, Any] = {
        "code": code,
        "device_key": key,
        "hostname": "HO-R3-PC16",
        "alias": "KYC desk",
        "branch_id": info["branches"][0]["id"],
        "room_id": info["branches"][0]["rooms"][0]["id"],
        "consent": {"accepted": True, "name": "Neha Verma", "version": st.CONSENT_VERSION},
    }
    r = anon.post("/api/setup/enroll", json={**body, "category_id": 99999}, headers=AGENT)
    assert r.status_code == 422 and r.json()["code"] == "invalid_category"
    r = anon.post("/api/setup/enroll", json={**body, "category_id": cat_id(admin, "KYC")}, headers=AGENT)
    assert r.status_code == 200 and r.json()["state"] == "pending", r.text
    assert category_of(admin, pc) == "KYC"
    # The Pending list shows what Setup asked for (the approve dialog preselects it).
    row = next(x for x in admin.get("/api/devices/pending").json()["items"] if x["id"] == pc)
    assert row["category"]["name"] == "KYC"
    assert [a["category"] for a in audit_rows(admin, "setup.enroll") if a["target_id"] == pc] == ["KYC"]
    # An older Setup sends no category: the PC keeps the one it has.
    assert anon.post("/api/setup/enroll", json=body, headers=AGENT).status_code == 200
    assert category_of(admin, pc) == "KYC"

    # The tray: GET shows the category and the list; POST without it keeps it (older trays), null clears it.
    got = anon.get("/api/agent/details", params={"device_key": key}, headers=AGENT).json()
    assert got["category_id"] == cat_id(admin, "KYC") and len(got["categories"]) == len(DEFAULT_NAMES)
    details = {"device_key": key, "alias": "KYC desk"}
    assert anon.post("/api/agent/details", json=details, headers=AGENT).json()["category_id"] == cat_id(admin, "KYC")
    assert (
        anon.post("/api/agent/details", json={**details, "category_id": None}, headers=AGENT).json()["category_id"]
        is None
    )
    bad = anon.post("/api/agent/details", json={**details, "category_id": 99999}, headers=AGENT)
    assert bad.status_code == 422 and bad.json()["code"] == "invalid_category"

    # Approved: the PC may move itself into a protected category, never out of one (IT does that on the dashboard).
    assert admin.post(f"/api/devices/{pc}/approve", json={"room_id": room_id(admin, "HO", "R3")}).status_code == 200
    trading = cat_id(admin, "Trading")
    r = anon.post("/api/agent/details", json={**details, "category_id": trading}, headers=AGENT)
    assert r.status_code == 200 and r.json()["category_id"] == trading
    r = anon.post(
        "/api/agent/details", json={**details, "alias": "Renamed", "category_id": cat_id(admin, "IT")}, headers=AGENT
    )
    assert r.status_code == 409 and r.json()["code"] == "category_locked"
    assert '"Trading"' in r.json()["detail"]
    d = admin.get(f"/api/devices/{pc}").json()
    assert d["category"]["name"] == "Trading" and d["alias"] == "KYC desk"  # nothing of it was saved
    assert anon.post("/api/agent/details", json={**details, "category_id": None}, headers=AGENT).status_code == 409
    assert refused_now(admin, pc) == REFUSED and guard_events(admin) == []
    pc_rows = [a for a in audit_rows(admin, "device.update") if a["target_id"] == pc and a.get("via") == "pc"]
    assert pc_rows[-1]["result"] == "refused" and pc_rows[-1]["reason"] == "category_locked"
    assert any(a.get("changes", {}).get("category") == {"from": None, "to": "Trading"} for a in pc_rows)
    # Setup again on the approved PC never replaces the category it has.
    r = anon.post("/api/setup/enroll", json={**body, "category_id": cat_id(admin, "IT")}, headers=AGENT)
    assert r.status_code == 200 and r.json()["state"] == "approved"
    assert category_of(admin, pc) == "Trading"
    assert_copy_matches(admin)


# ---- migration 0022 ------------------------------------------------------------------------------------------------


def _cfg(url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    cfg.attributes["configure_logger"] = False
    return cfg


def _insert_device(conn: Any, hostname: str, trading: bool) -> None:
    conn.execute(
        text(
            "INSERT INTO devices (device_key, serial, hostname, type, state, discovered_by, created_at, power_protect, "
            "trading_pc) VALUES (:k, :k, :h, 'pc', 'approved', 'agent', CURRENT_TIMESTAMP, false, :t)"
        ),
        {"k": f"KEY-{hostname}", "h": hostname, "t": trading},
    )


def test_migration_0022_up_down_up_keeps_the_trading_pcs(tmp_path: Path) -> None:
    url = db_url_for(tmp_path, "m22.db")
    cfg = _cfg(url)
    command.upgrade(cfg, "0021")
    engine = make_engine(url)
    with engine.begin() as conn:
        _insert_device(conn, "DEALER-1", True)
        _insert_device(conn, "OFFICE-1", False)
    engine.dispose()

    command.upgrade(cfg, "0022")
    engine = make_engine(url)
    with engine.connect() as conn:
        names = conn.execute(text("SELECT name, market_hours_guard FROM device_categories ORDER BY sort")).all()
        assert [n for n, _ in names] == DEFAULT_NAMES and [bool(g) for _, g in names][:3] == [True, True, False]
        rows = dict(
            conn.execute(
                text("SELECT d.hostname, c.name FROM devices d LEFT JOIN device_categories c ON c.id = d.category_id")
            ).all()
        )
        assert rows == {"DEALER-1": "Trading", "OFFICE-1": None}
        assert conn.execute(text("SELECT key FROM app_settings WHERE key = :k"), {"k": dc.SEEDED_KEY}).scalar_one()
        # Additive: the old column stays, and already equals the category.
        flags = {h: bool(t) for h, t in conn.execute(text("SELECT hostname, trading_pc FROM devices")).all()}
        assert flags == {"DEALER-1": True, "OFFICE-1": False}
    with engine.begin() as conn:
        # Later moves (written straight to the database here, so the copy is left behind on purpose): the downgrade
        # sets the flag from the categories, not from the copy.
        conn.execute(
            text(
                "UPDATE devices SET category_id = (SELECT id FROM device_categories WHERE name = 'Dealer desk') "
                "WHERE hostname = 'OFFICE-1'"
            )
        )
        conn.execute(
            text(
                "UPDATE devices SET trading_pc = :t, "
                "category_id = (SELECT id FROM device_categories WHERE name = 'IT') WHERE hostname = 'DEALER-1'"
            ),
            {"t": True},
        )
    engine.dispose()

    command.downgrade(cfg, "0021")
    engine = make_engine(url)
    assert "device_categories" not in inspect(engine).get_table_names()
    assert "category_id" not in {c["name"] for c in inspect(engine).get_columns("devices")}
    assert "category_id" not in {c["name"] for c in inspect(engine).get_columns("enrollments")}
    with engine.begin() as conn:
        flags = {h: bool(t) for h, t in conn.execute(text("SELECT hostname, trading_pc FROM devices")).all()}
        assert flags == {"DEALER-1": False, "OFFICE-1": True}  # the mark follows the categories
        assert (
            conn.execute(text("SELECT count(*) FROM app_settings WHERE key = :k"), {"k": dc.SEEDED_KEY}).scalar() == 0
        )
        conn.execute(text("UPDATE devices SET trading_pc = (hostname = 'DEALER-1')"))
    engine.dispose()

    command.upgrade(cfg, "head")
    command.check(cfg)  # the models need no new migration
    engine = make_engine(url)
    with Session(engine) as db:
        dealer = db.scalar(select(Device).where(Device.hostname == "DEALER-1"))
        office = db.scalar(select(Device).where(Device.hostname == "OFFICE-1"))
        assert dealer is not None and office is not None
        assert dealer.category is not None and dealer.category.name == "Trading" and dealer.trading_pc is True
        index = load_index(db)
        assert power.on_trading_network(dealer, index) is True  # the same trading PC as before
        assert power.on_trading_network(office, index) is False
    engine.dispose()
