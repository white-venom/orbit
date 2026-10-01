"""Windows Update install (app/windows_updates.py, routers/updates.py): the script (only a checked scope goes in),
the result per PC read from its output, the market-hours rule for trading PCs (refused, super-admin force, staff
force refused, checked again on the PC's turn and on retry), "restart after install" through the power rules, the
page's device list, rights and the audit trail."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from conftest import STAFF_PASSWORD, staff_client
from control_helpers import audit_rows, dev_id, link_devices, node_of, run_jobs, step_up
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import windows_updates as core
from app.app_settings import set_setting
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.mesh import CommandResult
from app.models import ControlJob

WED_MARKET = datetime(2026, 9, 30, 5, 30, tzinfo=UTC)  # Wednesday 11:00 IST: NSE, BSE and MCX open
SATURDAY = datetime(2026, 10, 3, 6, 0, tzinfo=UTC)  # no market
TRADING = "HO-R1-TRD01"  # the demo's dealer PC on the trading LAN
OFFICE = "HO-R1-PC01"

INSTALLED_RESTART = (
    "ORBIT-WU|installed|KB5043064|2024-09 Cumulative Update for Windows 10|\n"
    "ORBIT-WU|installed|KB890830|Windows Malicious Software Removal Tool|\n"
    "ORBIT-WU|skipped|KB123|Some driver tool|needs someone at the PC\n"
    "ORBIT-WU-RESULT|done|2|0|1|1|\n"
)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Callable[[datetime], None]:
    def set_now(now: datetime) -> None:
        monkeypatch.setattr(core, "utcnow", lambda: now)

    set_now(SATURDAY)
    return set_now


def outcome(output: str, ok: bool = True) -> tuple[str, str | None, str | None]:
    o = core.outcome_of(CommandResult(ok=ok, output=output, exit_code=0 if ok else 1))
    return o.status, o.reason, o.output


def test_script_has_no_user_input() -> None:
    sec = core.update_script("security")
    assert "$SecurityOnly = $true" in sec and "0fa1201d-4330-4fa8-8ae9-b877473b6441" in sec
    assert "IsInstalled=0 and Type='Software' and IsHidden=0" in sec
    assert "Restart-Computer" not in sec and "shutdown" not in sec.lower()
    assert "$SecurityOnly = $false" in core.update_script("all")
    assert "__" not in sec  # every placeholder filled


def test_outcomes() -> None:
    status, reason, output = outcome(INSTALLED_RESTART)
    assert (status, reason) == ("ok", "Installed; a restart is needed to finish")
    assert output is not None
    lines = output.splitlines()
    assert lines[0] == "Installed 2 updates, 1 left out; a restart is needed to finish"
    assert "Installed: KB5043064 2024-09 Cumulative Update for Windows 10" in lines
    assert "Left out: KB123 Some driver tool (needs someone at the PC)" in lines
    assert core.needs_restart(reason)

    no_restart = "ORBIT-WU|installed|KB1|A|\nORBIT-WU-RESULT|done|1|0|0|0|\n"
    assert outcome(no_restart)[:2] == ("ok", None)
    assert outcome(no_restart)[2].startswith("Installed 1 update; no restart needed")  # type: ignore[union-attr]

    partial = "ORBIT-WU|installed|KB1|A|\nORBIT-WU|failed|KB2|B|0x80070643\nORBIT-WU-RESULT|done|1|1|0|1|\n"
    status, reason, output = outcome(partial)
    assert (status, reason) == ("failed", "1 of 2 updates failed; a restart is needed to finish")
    assert "Failed: KB2 B (0x80070643: an update's installer failed" in (output or "")

    assert outcome("ORBIT-WU-RESULT|none|0|0|0|0|")[:2] == ("skipped", "No pending updates")
    assert outcome("ORBIT-WU-RESULT|none|0|0|3|0|")[:2] == ("skipped", "No pending updates (3 left out)")
    assert outcome("ORBIT-WU-RESULT|none|0|0|0|1|")[:2] == ("ok", "No new updates, but a restart is needed to finish")
    status, reason, _ = outcome("ORBIT-WU-RESULT|failed|0|0|0|0|0x8024402C Exception from HRESULT")
    assert status == "failed"
    assert (
        reason
        == "Windows Update error 0x8024402C: the PC can't reach Windows Update (no internet, or a proxy blocks it)"
    )
    assert outcome("nothing useful", ok=False)[0] == "failed"
    assert outcome("(demo) ran: # Orbit")[0] == "ok"


def test_market_hours_refusal_and_force(admin: TestClient, clock: Callable[[datetime], None]) -> None:
    link_devices(admin, [TRADING, OFFICE])
    ids = [dev_id(admin, TRADING), dev_id(admin, OFFICE)]
    step_up(admin, DEV_ADMIN_PASSWORD)
    clock(WED_MARKET)
    r = admin.post("/api/windows-updates", json={"device_ids": ids, "scope": "security"})
    assert r.status_code == 201, r.text
    job = r.json()
    assert job["kind"] == "windows.update" and job["title"] == "Windows security updates on 2 devices"
    assert job["forced"] is False and job["counts"]["refused"] == 1 and job["counts"]["queued"] == 1
    detail = admin.get(f"/api/jobs/{job['id']}").json()
    trd = next(t for t in detail["targets"] if t["hostname"] == TRADING)
    assert trd["status"] == "refused" and trd["reason"] == "Trading PC during market hours (MCX open until 23:30)"
    entries = {e["target"]["name"]: e for e in audit_rows(admin, "windows.update") if e.get("job_id") == job["id"]}
    assert entries[TRADING]["result"] == "refused" and entries[OFFICE]["result"] == "ok"
    assert entries[OFFICE]["scope"] == "security"

    # A super admin can force it; the job says so and the audit names the rule it overrode.
    r = admin.post("/api/windows-updates", json={"device_ids": ids, "force": True})
    forced = r.json()
    assert forced["forced"] is True and forced["counts"]["queued"] == 2
    entry = next(
        e
        for e in audit_rows(admin, "windows.update")
        if e.get("job_id") == forced["id"] and e["target"]["name"] == TRADING
    )
    assert entry["forced"] is True and entry["overrode"].startswith("Trading PC during market hours")

    # Staff can't force.
    staff = staff_client(admin, "patcher", ["devices.view", "updates.install"], {"all": True})
    step_up(staff, STAFF_PASSWORD)
    r = staff.post("/api/windows-updates", json={"device_ids": ids, "force": True})
    assert r.status_code == 403 and r.json()["detail"] == core.FORCE_DENIED
    assert audit_rows(admin, "windows.update")[-1]["reason"] == "force_not_allowed"

    # The rule can be switched off.
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        set_setting(db, core.GUARD_SETTING, False, None)
        db.commit()
    assert admin.post("/api/windows-updates", json={"device_ids": ids}).json()["counts"]["queued"] == 2


def test_the_rule_is_checked_again_on_the_pcs_turn(admin: TestClient, clock: Callable[[datetime], None]) -> None:
    mesh = link_devices(admin, [TRADING, OFFICE])
    mesh.outputs[node_of(admin, OFFICE)] = CommandResult(ok=True, output=INSTALLED_RESTART)
    step_up(admin, DEV_ADMIN_PASSWORD)
    job = admin.post(
        "/api/windows-updates", json={"device_ids": [dev_id(admin, TRADING), dev_id(admin, OFFICE)]}
    ).json()
    assert job["counts"]["queued"] == 2  # Saturday: allowed now
    clock(WED_MARKET)  # ...but the PCs only run it when the market is open
    run_jobs(admin)
    targets = {t["hostname"]: t for t in admin.get(f"/api/jobs/{job['id']}").json()["targets"]}
    assert targets[TRADING]["status"] == "refused"
    assert targets[TRADING]["reason"] == "Trading PC during market hours (MCX open until 23:30)"
    assert targets[OFFICE]["status"] == "ok" and targets[OFFICE]["reason"] == "Installed; a restart is needed to finish"
    call = mesh.calls_of("run_command")[-1]
    assert call.node_ids == [node_of(admin, OFFICE)] and call.args["timeout"] == core.INSTALL_TIMEOUT


def test_retry_rechecks_the_market(admin: TestClient, clock: Callable[[datetime], None]) -> None:
    mesh = link_devices(admin, [TRADING, OFFICE])
    for h in (TRADING, OFFICE):
        mesh.outputs[node_of(admin, h)] = CommandResult(ok=True, output="ORBIT-WU-RESULT|failed|0|0|0|0|0x80072EE2 x")
    step_up(admin, DEV_ADMIN_PASSWORD)
    job = admin.post(
        "/api/windows-updates", json={"device_ids": [dev_id(admin, TRADING), dev_id(admin, OFFICE)]}
    ).json()
    run_jobs(admin)
    assert admin.get(f"/api/jobs/{job['id']}").json()["counts"]["failed"] == 2
    clock(WED_MARKET)
    r = admin.post(f"/api/jobs/{job['id']}/retry", json={"which": "failed"})
    assert r.status_code == 201, r.text
    retry = r.json()
    assert retry["counts"]["refused"] == 1 and retry["counts"]["queued"] == 1


def _finished_at(c: TestClient, job_id: int, when: datetime) -> None:
    """Moves an update job (and its devices' results) to `when`, so the follow-up can run at a chosen market time."""
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        job = db.get(ControlJob, job_id)
        assert job is not None
        job.created_at = when - timedelta(minutes=30)
        for t in job.targets:
            t.finished_at = when - timedelta(minutes=5)
        db.commit()


def test_restart_after_install_follows_the_power_rules(admin: TestClient, clock: Callable[[datetime], None]) -> None:
    mesh = link_devices(admin, [TRADING, OFFICE, "HO-R1-PC02"])
    for h in (TRADING, OFFICE):
        mesh.outputs[node_of(admin, h)] = CommandResult(ok=True, output=INSTALLED_RESTART)
    mesh.outputs[node_of(admin, "HO-R1-PC02")] = CommandResult(ok=True, output="ORBIT-WU-RESULT|done|1|0|0|0|")
    step_up(admin, DEV_ADMIN_PASSWORD)
    ids = [dev_id(admin, h) for h in (TRADING, OFFICE, "HO-R1-PC02")]
    job = admin.post("/api/windows-updates", json={"device_ids": ids, "restart_after": True}).json()
    assert job["title"] == "Windows updates on 3 devices + restart" and job["params"]["restart_after"] is True
    run_jobs(admin)
    _finished_at(admin, job["id"], SATURDAY)

    sm = admin.app.state.sessionmaker  # type: ignore[attr-defined]
    with sm() as db:
        started = core.restart_followups(db, None, now=SATURDAY)
    assert len(started) == 1
    restart = admin.get(f"/api/jobs/{started[0]}").json()
    assert restart["kind"] == "power.restart" and restart["params"]["after_update_job"] == job["id"]
    assert restart["title"].startswith("Restart after Windows updates: 2 devices")
    # PC02 needed no restart; the others do. Saturday: nothing refuses them, they get the usual warning.
    assert {t["hostname"]: t["status"] for t in restart["targets"]} == {TRADING: "queued", OFFICE: "queued"}
    assert restart["params"]["warn_minutes"] == 5 and restart["created_by"] == "admin"
    with sm() as db:
        assert core.restart_followups(db, None, now=SATURDAY) == []  # only once per device
        # A result older than the follow-up window never restarts a PC later.
        assert core.restart_followups(db, None, now=SATURDAY + timedelta(hours=2)) == []
    entries = [e for e in audit_rows(admin, "power.restart") if e.get("after_update_job") == job["id"]]
    assert len(entries) == 2 and all(e["result"] == "ok" for e in entries)


def test_restart_follow_up_refuses_trading_pcs_in_market_hours(
    admin: TestClient, clock: Callable[[datetime], None]
) -> None:
    mesh = link_devices(admin, [TRADING])
    mesh.outputs[node_of(admin, TRADING)] = CommandResult(ok=True, output=INSTALLED_RESTART)
    step_up(admin, DEV_ADMIN_PASSWORD)
    job = admin.post(
        "/api/windows-updates", json={"device_ids": [dev_id(admin, TRADING)], "restart_after": True}
    ).json()
    run_jobs(admin)
    assert admin.get(f"/api/jobs/{job['id']}").json()["targets"][0]["reason"].endswith(core.RESTART_SUFFIX)
    _finished_at(admin, job["id"], WED_MARKET)
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        (new,) = core.restart_followups(db, None, now=WED_MARKET)
    target = admin.get(f"/api/jobs/{new}").json()["targets"][0]
    assert target["status"] == "refused" and target["reason"] == "Trading PC during market hours (MCX open until 23:30)"
    entry = next(e for e in audit_rows(admin, "power.restart") if e.get("after_update_job") == job["id"])
    assert entry["result"] == "refused" and entry["reason"].startswith("Trading PC during market hours")


def test_restart_after_needs_power_control(admin: TestClient, clock: Callable[[datetime], None]) -> None:
    link_devices(admin, [OFFICE])
    staff = staff_client(admin, "patcher2", ["devices.view", "updates.install"], {"all": True})
    step_up(staff, STAFF_PASSWORD)
    body = {"device_ids": [dev_id(admin, OFFICE)], "restart_after": True}
    r = staff.post("/api/windows-updates", json=body)
    assert r.status_code == 403 and r.json()["detail"] == core.RESTART_NEEDS_POWER
    assert staff.post("/api/windows-updates", json={**body, "restart_after": False}).status_code == 201
    none = staff_client(admin, "nopatch", ["devices.view"], {"all": True})
    assert none.get("/api/windows-updates").status_code == 403
    r = none.post("/api/windows-updates", json={"device_ids": [dev_id(admin, OFFICE)]})
    assert r.status_code == 403 and r.json()["detail"] == "Missing permission: updates.install"


def test_page_lists_pcs_with_their_update_status(admin: TestClient, clock: Callable[[datetime], None]) -> None:
    clock(WED_MARKET)
    body = admin.get("/api/windows-updates").json()
    assert body["market"] == {"open": True, "segments": ["MCX"], "until": "23:30"}
    assert body["guard"] is True and body["can_force"] is True and body["can_restart"] is True
    t = body["totals"]
    assert sum(t.values()) == len(body["items"]) and t["pending"] + t["overdue"] > 0
    trd = next(i for i in body["items"] if i["hostname"] == TRADING)
    assert trd["trading"] is True and trd["refusal"] == "Trading PC during market hours (MCX open until 23:30)"
    office = next(i for i in body["items"] if i["hostname"] == OFFICE)
    assert office["trading"] is False and office["refusal"] is None
    assert office["state"] in ("up_to_date", "pending", "overdue", "unknown")
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        kinds = set(db.scalars(select(ControlJob.kind)))
    assert "windows.update" not in kinds  # reading the page starts nothing
    clock(SATURDAY)
    assert admin.get("/api/windows-updates").json()["market"] == {"open": False, "segments": [], "until": None}


def test_without_trading_lines_every_segment_counts(admin: TestClient) -> None:
    """Same rule as the power guard: with no trading line entered, MCX's evening session still protects trading PCs."""
    from app.models import Line

    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        for ln in db.scalars(select(Line).where(Line.kind == "exchange")):
            db.delete(ln)
        db.flush()
        evening = datetime(2026, 9, 30, 16, 0, tzinfo=UTC)  # Wednesday 21:30 IST: only MCX trades
        assert core.open_now(core.market_sessions(db), evening) == (["MCX"], "23:30")
        db.rollback()
