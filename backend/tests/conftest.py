from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, make_url, text
from sqlalchemy.pool import NullPool

from app.bootstrap import DEV_ADMIN_PASSWORD, DEV_ADMIN_USER
from app.config import Settings
from app.main import create_app

# Set ORBIT_TEST_DATABASE_URL (e.g. postgresql+psycopg://orbit:pw@127.0.0.1:55432/orbit_test) to run the
# suite on PostgreSQL. Each test database is then a fresh schema, dropped after the test. Default: SQLite files.
PG_TEST_URL = os.environ.get("ORBIT_TEST_DATABASE_URL", "").strip()
_pg_admin: Engine | None = None
_pg_schemas: dict[str, str] = {}  # "<tmp_path>/<name>" -> schema
# Every connection of this test run carries this name, so the clean-up below only closes its own connections and
# several runs (parallel shards, another worktree) can share one test database.
_PG_APP_NAME = f"orbit-tests-{os.getpid()}"


def _admin_engine() -> Engine:
    global _pg_admin
    if _pg_admin is None:
        _pg_admin = create_engine(
            PG_TEST_URL,
            poolclass=NullPool,
            isolation_level="AUTOCOMMIT",
            connect_args={"application_name": _PG_APP_NAME},
        )
    return _pg_admin


def db_url_for(tmp_path: Path, name: str = "test.db") -> str:
    """Database URL for one test database. The same (tmp_path, name) gives the same database."""
    if not PG_TEST_URL:
        return f"sqlite:///{(tmp_path / name).as_posix()}"
    key = f"{tmp_path.as_posix()}/{name}"
    schema = _pg_schemas.get(key)
    if schema is None:
        schema = f"t_{uuid.uuid4().hex[:16]}"
        with _admin_engine().connect() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        _pg_schemas[key] = schema
    url = make_url(PG_TEST_URL).update_query_dict(
        {"options": f"-csearch_path={schema}", "application_name": _PG_APP_NAME}
    )
    return url.render_as_string(hide_password=False)


@pytest.fixture(autouse=True)
def _drop_pg_schemas() -> Iterator[None]:
    yield
    if not _pg_schemas:
        return
    with _admin_engine().connect() as conn:
        # Close connections the test left open (e.g. a session never closed), so DROP SCHEMA cannot block. Only this
        # run's own connections: another run on the same database keeps its connections.
        conn.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = current_database() AND usename = current_user AND application_name = :app "
                "AND pid <> pg_backend_pid()"
            ),
            {"app": _PG_APP_NAME},
        )
        for schema in _pg_schemas.values():
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
    _pg_schemas.clear()


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": db_url_for(tmp_path),
        "secret_key": "test-secret-key-that-is-long-enough-123456",
        "auto_migrate": False,
        "auto_seed": True,
        "data_source": "demo",
        "refresh_seconds": 0,
        # The MeshCentral sync / job runner / schedule loops: tests call them directly (app.state.jobs.run_due).
        "control_loops": False,
        "bootstrap_admin_user": None,
        "bootstrap_admin_password": None,
        "policy_key_dir": str(tmp_path / "policy-key"),
        # The outside door's CA and its loop (tests/test_door*.py call the loop's steps directly).
        "door_ca_dir": str(tmp_path / "door-ca"),
        "door_pub_dir": str(tmp_path / "door-pub"),
        "door_loop": False,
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
    if r.json()["user"].get("must_change_password"):
        # New accounts get a temporary password; replace it so the client can use the API.
        body = {"current_password": "staff-password-1", "new_password": STAFF_PASSWORD}
        assert c.post("/api/auth/change-password", json=body).status_code == 204
    return c


# The password staff_client users have after replacing their temporary one.
STAFF_PASSWORD = "staff-password-2"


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
