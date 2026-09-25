from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.bootstrap import DEV_ADMIN_PASSWORD, DEV_ADMIN_USER
from app.config import Settings
from app.main import create_app


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
        "secret_key": "test-secret-key-that-is-long-enough-123456",
        "auto_migrate": False,
        "auto_seed": True,
        "data_source": "demo",
        "refresh_seconds": 0,
        "bootstrap_admin_user": None,
        "bootstrap_admin_password": None,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    app = create_app(settings)
    with TestClient(app, base_url="http://testserver") as c:
        yield c


def login(c: TestClient, username: str = DEV_ADMIN_USER, password: str = DEV_ADMIN_PASSWORD, **extra: Any) -> Any:
    return c.post("/api/auth/login", json={"username": username, "password": password, **extra})


@pytest.fixture
def admin(client: TestClient) -> TestClient:
    r = login(client)
    assert r.status_code == 200, r.text
    return client


def new_client(c: TestClient) -> TestClient:
    """A second client (separate cookie jar) on the same app."""
    other = TestClient(c.app, base_url="http://testserver")
    return other


def make_staff(
    admin_client: TestClient, username: str, permissions: list[str], scope: dict[str, Any], role: str = "staff"
) -> dict[str, Any]:
    r = admin_client.post(
        "/api/users",
        json={
            "username": username,
            "full_name": username.title(),
            "designation": "IT Staff",
            "role": role,
            "password": "staff-password-1",
            "permissions": permissions,
            "scope": scope,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()  # type: ignore[no-any-return]


def staff_client(admin_client: TestClient, username: str, permissions: list[str], scope: dict[str, Any]) -> TestClient:
    make_staff(admin_client, username, permissions, scope)
    c = new_client(admin_client)
    r = login(c, username, "staff-password-1")
    assert r.status_code == 200, r.text
    return c


def branch_id(c: TestClient, code: str) -> int:
    for b in c.get("/api/tree").json():
        if b["code"] == code:
            return int(b["id"])
    raise AssertionError(code)


def room_id(c: TestClient, branch_code: str, room_code: str) -> int:
    for b in c.get("/api/tree").json():
        if b["code"] == branch_code:
            for r in b["rooms"]:
                if r["code"] == room_code:
                    return int(r["id"])
    raise AssertionError(f"{branch_code}-{room_code}")
