"""Install Orbit on a PC by its IP (app/push_install.py, routers/agent_push.py).

Covers: the job is made on the relay and the typed Windows password never reaches the database, the audit log,
the job output or the server log (scrubbing); rights and scope; the step-up; the relay list / suggestion / busy /
offline / none-online cases; and the one-time, 15-minute installer-download token.
"""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from conftest import branch_id, login, make_settings, staff_client
from control_helpers import audit_rows, dev_id, link_devices, node_of, run_jobs, step_up
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import push_install as push
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.config import Settings
from app.main import create_app
from app.mesh import CommandResult
from app.models import AuditLog, ControlJob, ControlJobTarget, Device
from app.timeutil import utcnow

PW = "Sup3rSecret!PushPw#2026"  # a distinctive value, so a leak anywhere is easy to find
RELAY = "BR1-R1-PC01"
RELAY2 = "HO-R1-PC01"
ZIP_VERSION = "0.2.6"


@pytest.fixture
def push_settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path, agent_installer_dir=str(tmp_path / "installer"))


@pytest.fixture
def c(push_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(push_settings), base_url="http://testserver") as client:
        assert login(client).status_code == 200
        d = Path(push_settings.agent_installer_dir)
        d.mkdir(parents=True, exist_ok=True)
        (d / f"Orbit-Agent-Installer-{ZIP_VERSION}.zip").write_bytes(b"PK-fake-installer" * 1000)
        yield client


def primary_ip(c: TestClient, hostname: str) -> str:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        ip = db.scalar(select(Device.primary_ip).where(Device.hostname == hostname, Device.state != "retired"))
    assert ip, hostname
    return str(ip)


def same_subnet_targets(ip: str, *last: int) -> list[str]:
    net = ip.rsplit(".", 1)[0]
    return [f"{net}.{n}" for n in last]


def all_db_text(c: TestClient) -> str:
    """Everything stored for the control job + audit + targets, as one string (to search for a leak)."""
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        jobs = db.scalars(select(ControlJob)).all()
        targets = db.scalars(select(ControlJobTarget)).all()
        audits = db.scalars(select(AuditLog)).all()
        parts = [json.dumps(j.params) + (j.title or "") for j in jobs]
        parts += [(t.output or "") + (t.reason or "") for t in targets]
        parts += [json.dumps(a.detail) for a in audits]
    return "\n".join(parts)


# ---------------------------------------------------------------------------------------------- job + scrubbing


def test_push_creates_a_job_and_never_stores_the_password(c: TestClient) -> None:
    link_devices(c, [RELAY])  # online, linked
    relay_id = dev_id(c, RELAY)
    targets = same_subnet_targets(primary_ip(c, RELAY), 201, 202)
    step_up(c, DEV_ADMIN_PASSWORD)
    r = c.post(
        "/api/agent-push",
        json={"targets": targets, "username": "Administrator", "password": PW, "relay_id": relay_id},
    )
    assert r.status_code == 201, r.text
    job = r.json()
    assert job["kind"] == "agent.push_install"
    assert PW not in r.text  # never echoed back

    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.get(ControlJob, job["id"])
        assert row is not None
        params = row.params
    # The redacted copy keeps the username and targets but no password at all.
    assert params["username"] == "Administrator"
    assert params["targets"] == targets
    assert params["relay_device_id"] == relay_id
    assert "password" not in params and PW not in json.dumps(params)

    rows = audit_rows(c, push.KIND)
    assert len(rows) == 1 and rows[0]["targets"] == targets
    assert rows[0]["relay"]["hostname"] == RELAY
    assert PW not in all_db_text(c)


def test_the_password_is_scrubbed_from_the_output_and_the_logs(c: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    mesh = link_devices(c, [RELAY])
    node = node_of(c, RELAY)
    # The relay's output carries the password (worst case): the handler must scrub it before storing.
    mesh.outputs[node] = CommandResult(
        ok=True,
        output=(
            "ORBIT-PUSH::ok::10.9.9.5::the installer finished OK\n"
            f"ORBIT-PUSH::install_failed::10.9.9.6::schtasks error with {PW} in it\n"
            "Orbit push finished: 2 PC(s)."
        ),
    )
    relay_id = dev_id(c, RELAY)
    step_up(c, DEV_ADMIN_PASSWORD)
    r = c.post(
        "/api/agent-push",
        json={"targets": ["10.9.9.5", "10.9.9.6"], "username": "Administrator", "password": PW, "relay_id": relay_id},
    )
    assert r.status_code == 201, r.text
    job_id = r.json()["id"]

    with caplog.at_level(logging.DEBUG):
        assert run_jobs(c) == 1

    # The script sent to the relay carries the credentials base64-encoded, never in plain text.
    script = mesh.calls_of("run_command")[0].args["script"]
    assert mesh.calls_of("run_command")[0].args["as_user"] is False
    assert PW not in script
    assert base64.b64encode(PW.encode()).decode() in script
    assert base64.b64encode(b"Administrator").decode() in script

    detail = c.get(f"/api/jobs/{job_id}").json()
    t = detail["targets"][0]
    assert "10.9.9.5: OK" in t["output"] and "10.9.9.6: Install failed" in t["output"]
    assert t["status"] == "failed" and "1 of 2 installed" in (t["reason"] or "")
    # The password is gone from the stored output, replaced by ***.
    assert PW not in t["output"] and "***" in t["output"]
    assert PW not in all_db_text(c)
    assert PW not in caplog.text


# ---------------------------------------------------------------------------------------------- rights + step-up


def test_staff_without_the_install_right_cannot_push(c: TestClient) -> None:
    link_devices(c, [RELAY])
    staff = staff_client(c, "viewer", ["devices.view"], {"all": True})
    r = staff.post(
        "/api/agent-push",
        json={"targets": ["10.0.0.5"], "username": "a", "password": PW, "relay_id": dev_id(c, RELAY)},
    )
    assert r.status_code == 403 and "devices.install" in r.json()["detail"]


def test_a_relay_outside_the_manage_scope_is_not_found(c: TestClient) -> None:
    link_devices(c, [RELAY2])  # an HO relay
    br1 = branch_id(c, "BR1")
    staff = staff_client(c, "br1install", ["devices.view", "devices.install"], {"all": False, "branch_ids": [br1]})
    step_up(staff, "staff-password-2")
    r = staff.post(
        "/api/agent-push",
        json={"targets": ["10.0.0.5"], "username": "a", "password": PW, "relay_id": dev_id(c, RELAY2)},
    )
    assert r.status_code == 404  # the relay is outside the branch this staff member manages


def test_the_push_needs_a_fresh_confirmation(c: TestClient) -> None:
    link_devices(c, [RELAY])
    # No step-up: the admin has the right and a relay, but must confirm it's them (checked last).
    r = c.post(
        "/api/agent-push",
        json={"targets": ["10.0.0.5"], "username": "a", "password": PW, "relay_id": dev_id(c, RELAY)},
    )
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"


# ---------------------------------------------------------------------------------------------- relay choice


def test_relays_are_listed_with_the_same_subnet_one_suggested(c: TestClient) -> None:
    link_devices(c, [RELAY, RELAY2])
    target = same_subnet_targets(primary_ip(c, RELAY), 50)[0]
    r = c.get("/api/agent-push/relays", params={"target": target})
    assert r.status_code == 200
    body = r.json()
    ids = {item["id"] for item in body["items"]}
    assert dev_id(c, RELAY) in ids and dev_id(c, RELAY2) in ids
    assert body["suggested_id"] == dev_id(c, RELAY)
    chosen = next(i for i in body["items"] if i["id"] == dev_id(c, RELAY))
    assert chosen["online"] is True and chosen["same_subnet"] is True


def test_the_relay_is_picked_automatically_when_none_is_given(c: TestClient) -> None:
    link_devices(c, [RELAY])
    targets = same_subnet_targets(primary_ip(c, RELAY), 201)
    step_up(c, DEV_ADMIN_PASSWORD)
    r = c.post("/api/agent-push", json={"targets": targets, "username": "a", "password": PW})
    assert r.status_code == 201, r.text
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert db.get(ControlJob, r.json()["id"]).params["relay_device_id"] == dev_id(c, RELAY)


def test_only_one_push_per_relay_at_a_time(c: TestClient) -> None:
    link_devices(c, [RELAY])
    relay_id = dev_id(c, RELAY)
    step_up(c, DEV_ADMIN_PASSWORD)
    first = c.post(
        "/api/agent-push", json={"targets": ["10.0.0.5"], "username": "a", "password": PW, "relay_id": relay_id}
    )
    assert first.status_code == 201
    second = c.post(
        "/api/agent-push", json={"targets": ["10.0.0.6"], "username": "a", "password": PW, "relay_id": relay_id}
    )
    assert second.status_code == 409 and second.json()["code"] == "relay_busy"


def test_no_online_relay_and_an_offline_relay(c: TestClient) -> None:
    # Nothing linked: no online relay at all.
    step_up(c, DEV_ADMIN_PASSWORD)
    r = c.post("/api/agent-push", json={"targets": ["10.0.0.5"], "username": "a", "password": PW})
    assert r.status_code == 409 and r.json()["code"] == "no_relay"
    # A relay that is linked but offline is refused by name.
    link_devices(c, [RELAY], offline={RELAY})
    r2 = c.post(
        "/api/agent-push",
        json={"targets": ["10.0.0.5"], "username": "a", "password": PW, "relay_id": dev_id(c, RELAY)},
    )
    assert r2.status_code == 409 and r2.json()["code"] == "relay_offline"


def test_bad_targets_are_rejected(c: TestClient) -> None:
    link_devices(c, [RELAY])
    step_up(c, DEV_ADMIN_PASSWORD)
    r = c.post(
        "/api/agent-push",
        json={"targets": ["not a host!!", "10.0.0.5"], "username": "a", "password": PW, "relay_id": dev_id(c, RELAY)},
    )
    assert r.status_code == 422 and "Not a valid IP or hostname" in r.json()["detail"]
    too_many = [f"10.0.0.{i}" for i in range(1, push.MAX_TARGETS + 5)]
    r2 = c.post(
        "/api/agent-push",
        json={"targets": too_many, "username": "a", "password": PW, "relay_id": dev_id(c, RELAY)},
    )
    assert r2.status_code == 422 and "At most" in r2.json()["detail"]


# ---------------------------------------------------------------------------------------------- download token


def test_the_installer_token_works_once_then_expires(c: TestClient) -> None:
    settings = c.app.state.settings  # type: ignore[attr-defined]
    token = push.make_installer_token(settings, ZIP_VERSION, job_id=7, relay_id=3)
    first = c.get("/api/agent/push-installer", params={"token": token})
    assert first.status_code == 200 and first.content.startswith(b"PK-fake-installer")
    assert first.headers["content-type"] == "application/zip"
    # One use only.
    again = c.get("/api/agent/push-installer", params={"token": token})
    assert again.status_code == 403 and again.json()["code"] == "token_used"

    expired = push.make_installer_token(settings, ZIP_VERSION, 7, 3, now=utcnow() - timedelta(hours=1))
    e = c.get("/api/agent/push-installer", params={"token": expired})
    assert e.status_code == 403 and e.json()["code"] == "token_expired"

    bad = c.get("/api/agent/push-installer", params={"token": "not-a-token"})
    assert bad.status_code == 403 and bad.json()["code"] == "invalid_token"

    gone = push.make_installer_token(settings, "9.9.9", 7, 3)
    assert c.get("/api/agent/push-installer", params={"token": gone}).status_code == 404


def test_the_download_token_cannot_pass_for_another_purpose(c: TestClient) -> None:
    settings = c.app.state.settings  # type: ignore[attr-defined]
    # A token minted for a different purpose is not accepted here, and the push token needs its own audience.
    from app.security import make_purpose_token

    other = make_purpose_token(settings, "agent-installer", {"ver": ZIP_VERSION, "jti": "x"}, timedelta(minutes=5))
    assert c.get("/api/agent/push-installer", params={"token": other}).json()["code"] == "invalid_token"


# ---------------------------------------------------------------------------------------------- pure helpers


def test_parse_targets_dedupes_and_validates() -> None:
    assert push.parse_targets(["10.0.0.5, 10.0.0.6; HOST1", "10.0.0.5\nhost1"]) == ["10.0.0.5", "10.0.0.6", "HOST1"]
    with pytest.raises(push.TargetError):
        push.parse_targets([])
    with pytest.raises(push.TargetError):
        push.parse_targets(["10.0.0.300"])  # not a valid IP, and all-numeric so not a hostname either
    with pytest.raises(push.TargetError):
        push.parse_targets([f"10.0.0.{i}" for i in range(1, push.MAX_TARGETS + 2)])


def test_parse_results_and_report() -> None:
    out = (
        "noise\n"
        "ORBIT-PUSH::ok::192.168.5.40::done\n"
        "ORBIT-PUSH::access_denied::192.168.5.41::wrong password\n"
        "ORBIT-PUSH::weird::h::x\n"  # unknown status -> error
    )
    results = push.parse_results(out)
    assert [(r.status, r.host) for r in results] == [
        ("ok", "192.168.5.40"),
        ("access_denied", "192.168.5.41"),
        ("error", "h"),
    ]
    status, reason = push.summarize(results)
    assert status == "failed" and "1 of 3 installed" in reason
    report = push.render_report(results)
    assert "192.168.5.40: OK" in report and "192.168.5.41: Access denied" in report


def test_build_script_hides_the_credentials() -> None:
    script = push.build_push_script(
        base_url="https://orbit:8443",
        token="t" * 20,
        username="PushAdminUser7",
        password=PW,
        targets=["10.0.0.5"],
        sha256="abc",
    )
    assert PW not in script and "PushAdminUser7" not in script  # both base64-encoded
    assert base64.b64encode(PW.encode()).decode() in script
    assert "OrbitSetup-" in script and "[IO.Directory]::CreateDirectory" in script  # the junction-safe staging
