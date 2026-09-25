from __future__ import annotations

from fastapi.testclient import TestClient


def test_every_list_endpoint_responds(admin: TestClient) -> None:
    for path in [
        "/api/health",
        "/api/auth/me",
        "/api/overview",
        "/api/tree",
        "/api/devices",
        "/api/devices/pending",
        "/api/rdp/sessions",
        "/api/rdp/history",
        "/api/rdp/servers",
        "/api/lines",
        "/api/firewalls",
        "/api/networks",
        "/api/audit",
        "/api/users",
        "/api/permissions",
    ]:
        r = admin.get(path)
        assert r.status_code == 200, (path, r.text)
