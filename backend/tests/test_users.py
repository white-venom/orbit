from __future__ import annotations

from conftest import login, make_staff, new_client, staff_client
from fastapi.testclient import TestClient

from app.bootstrap import DEV_ADMIN_PASSWORD


def test_permission_catalog(admin: TestClient) -> None:
    cat = admin.get("/api/permissions").json()
    keys = {p["key"] for p in cat}
    assert keys == {
        "devices.view",
        "devices.manage",
        "rdp.view",
        "lines.view",
        "firewalls.view",
        "networks.view",
        "remote.view",
        "remote.control",
        "remote.screenshot",
        "power.control",
        "scripts.run",
        "software.install",
        "devices.install",
        "power.schedule",
        "messages.send",
        "updates.install",
        "reports.work_hours",
        "reports.app_usage",
        "reports.compliance",
        "reports.clipboard",
        "restrictions.view",
        "restrictions.assign",
        "restrictions.unlock",
        "firewall.control",
        "audit.view",
        "alerts.view",
        "alerts.manage",
        "placement.view",
        "placement.manage",
    }
    phases = {p["key"]: p["phase"] for p in cat}
    assert phases["devices.view"] == 1
    assert phases["remote.screenshot"] == 2
    assert phases["remote.control"] == phases["scripts.run"] == phases["software.install"] == 2
    assert phases["audit.view"] == 2
    assert phases["firewall.control"] == 4
    groups = {p["key"]: p["group"] for p in cat}
    assert groups["remote.view"] == groups["remote.control"] == groups["messages.send"] == "Remote"
    assert groups["power.control"] == groups["power.schedule"] == "Power"
    assert groups["reports.work_hours"] == groups["reports.app_usage"] == groups["reports.compliance"] == "Reports"
    assert groups["reports.clipboard"] == "Reports" and phases["reports.clipboard"] == 3
    assert groups["scripts.run"] == groups["software.install"] == "Scripts and software"
    assert all(p["label"] and p["group"] for p in cat)


def test_old_remote_connect_right_is_accepted_as_remote_control(admin: TestClient) -> None:
    u = make_staff(admin, "oldright", ["devices.view", "remote.connect"], {"all": True})
    assert u["permissions"] == ["devices.view", "remote.control"]
    r = admin.patch(f"/api/users/{u['id']}", json={"permissions": ["remote.connect", "power.control"]})
    assert r.status_code == 200 and r.json()["permissions"] == ["remote.control", "power.control"]


def test_create_and_update_staff(admin: TestClient) -> None:
    u = make_staff(admin, "ravi", ["devices.view", "rdp.view"], {"all": False, "branch_ids": [2], "room_ids": []})
    assert u["role"] == "staff"
    assert u["permissions"] == ["devices.view", "rdp.view"]
    assert u["scope"] == {"all": False, "branch_ids": [2], "room_ids": []}
    assert u["totp_enabled"] is False

    r = admin.patch(f"/api/users/{u['id']}", json={"designation": "Branch IT", "permissions": ["devices.view"]})
    assert r.status_code == 200
    assert r.json()["designation"] == "Branch IT"
    assert r.json()["permissions"] == ["devices.view"]

    users = admin.get("/api/users").json()
    assert users["total"] == 2
    assert {x["username"] for x in users["items"]} == {"admin", "ravi"}

    # Duplicate username
    r = admin.post(
        "/api/users", json={"username": "RAVI", "password": "long-enough-pass", "permissions": [], "scope": {}}
    )
    assert r.status_code == 409
    assert r.json()["code"] == "username_taken"


def test_password_rules_and_bad_permission(admin: TestClient) -> None:
    r = admin.post("/api/users", json={"username": "x1", "password": "short", "permissions": [], "scope": {}})
    assert r.status_code == 422
    r = admin.post(
        "/api/users",
        json={"username": "x2", "password": "long-enough-pass", "permissions": ["root.everything"], "scope": {}},
    )
    assert r.status_code == 422


def test_reset_password_and_deactivate(admin: TestClient) -> None:
    u = make_staff(admin, "meena", ["devices.view"], {"all": True})
    c = new_client(admin)
    assert login(c, "meena", "staff-password-1").status_code == 200
    body = {"new_password": "another-pass-99", "admin_password": DEV_ADMIN_PASSWORD}
    assert admin.post(f"/api/users/{u['id']}/reset-password", json=body).status_code == 204
    assert c.get("/api/auth/me").status_code == 401  # old session ended
    assert login(c, "meena", "another-pass-99").status_code == 200
    assert admin.patch(f"/api/users/{u['id']}", json={"is_active": False}).status_code == 200
    assert c.get("/api/auth/me").status_code == 401
    assert login(c, "meena", "another-pass-99").json()["code"] == "invalid_credentials"


def test_reset_password_needs_admin_reauth_and_not_self(admin: TestClient) -> None:
    u = make_staff(admin, "kiran", ["devices.view"], {"all": True})
    url = f"/api/users/{u['id']}/reset-password"

    # The admin's own password is required.
    r = admin.post(url, json={"new_password": "another-pass-99"})
    assert r.status_code == 422
    r = admin.post(url, json={"new_password": "another-pass-99", "admin_password": "not-my-password"})
    assert r.status_code == 400
    assert r.json()["code"] == "wrong_password"
    c = new_client(admin)
    assert login(c, "kiran", "staff-password-1").status_code == 200  # unchanged

    # Nobody resets their own password here; that goes through change-password.
    me = admin.get("/api/auth/me").json()
    r = admin.post(
        f"/api/users/{me['id']}/reset-password",
        json={"new_password": "another-pass-99", "admin_password": DEV_ADMIN_PASSWORD},
    )
    assert r.status_code == 409
    assert r.json()["code"] == "cannot_modify_self"

    # Failed attempts are audited.
    denied = admin.get("/api/audit", params={"action": "user.reset_password_denied"}).json()
    assert denied["total"] >= 1


def test_super_admin_limit(admin: TestClient) -> None:
    # Creating or changing a super admin needs a fresh "confirm it's you" (test_step_up.py covers that part).
    assert admin.post("/api/auth/step-up", json={"password": DEV_ADMIN_PASSWORD}).status_code == 200
    second = make_staff(admin, "boss2", [], {"all": True}, role="super_admin")
    assert second["role"] == "super_admin"
    assert second["scope"]["all"] is True
    r = admin.post(
        "/api/users",
        json={
            "username": "boss3",
            "role": "super_admin",
            "password": "long-enough-pass",
            "permissions": [],
            "scope": {},
        },
    )
    assert r.status_code == 409
    assert r.json()["code"] == "super_admin_limit"

    staff = make_staff(admin, "staff1", [], {"all": True})
    r = admin.patch(f"/api/users/{staff['id']}", json={"role": "super_admin"})
    assert r.status_code == 409
    assert r.json()["code"] == "super_admin_limit"

    # Deactivate the 2nd, then promotion works.
    assert admin.patch(f"/api/users/{second['id']}", json={"is_active": False}).status_code == 200
    assert admin.patch(f"/api/users/{staff['id']}", json={"role": "super_admin"}).status_code == 200
    # Re-activating the 2nd would make 3.
    r = admin.patch(f"/api/users/{second['id']}", json={"is_active": True})
    assert r.json()["code"] == "super_admin_limit"


def test_cannot_demote_or_deactivate_self(admin: TestClient) -> None:
    me = admin.get("/api/auth/me").json()
    for body in ({"is_active": False}, {"role": "staff"}):
        r = admin.patch(f"/api/users/{me['id']}", json=body)
        assert r.status_code == 409
        assert r.json()["code"] == "cannot_modify_self"
    assert admin.patch(f"/api/users/{me['id']}", json={"full_name": "Pankaj"}).status_code == 200


def test_staff_cannot_manage_users(admin: TestClient) -> None:
    c = staff_client(admin, "viewer", ["devices.view"], {"all": True})
    for method, path in (("get", "/api/users"), ("get", "/api/permissions"), ("post", "/api/users")):
        r = getattr(c, method)(path, **({"json": {}} if method == "post" else {}))
        assert r.status_code == 403, path
        assert r.json()["code"] == "forbidden"


def test_user_writes_are_audited(admin: TestClient) -> None:
    make_staff(admin, "audited", ["devices.view"], {"all": True})
    items = admin.get("/api/audit?action=user.create").json()["items"]
    assert items and items[0]["detail"]["username"] == "audited"
    assert items[0]["username"] == "admin"
