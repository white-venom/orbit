"""Data kept (app/retention.py, routers/retention.py): rows older than each kind's days go and newer ones stay, finished
jobs go with their per-device rows (kept: open ones, ones a screenshot points at, a schedule's newest), deletes come
in batches with the rest left for the next night, the nightly window, the settings (limits, step-up, audit) and the
rights (super admins only)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from conftest import staff_client
from control_helpers import audit_rows, dev_id, step_up
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app import pc_data, retention
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.models import (
    AppUsageDay,
    AuditLog,
    ControlJob,
    ControlJobTarget,
    DeviceEvent,
    Event,
    LogonEvent,
    PowerSchedule,
    RdpSession,
    RestrictionRequest,
    RestrictionUnlock,
    Screenshot,
    UserActivityDay,
)

NOW = datetime(2026, 10, 4, 20, 30, tzinfo=UTC)  # 02:00 IST on 5 Oct
TODAY_IST = date(2026, 10, 5)


def ago(days: float) -> datetime:
    return NOW - timedelta(days=days)


def _sm(c: TestClient) -> sessionmaker[Session]:
    return c.app.state.sessionmaker  # type: ignore[attr-defined,no-any-return]


def _job(
    db: Session, pc: int, title: str, created: datetime, status: str = "done", target: str = "ok", **kw: Any
) -> int:
    job = ControlJob(kind="script.run", title=title, status=status, created_at=created, **kw)
    db.add(job)
    db.flush()
    db.add(ControlJobTarget(job_id=job.id, device_id=pc, status=target))
    db.flush()
    return job.id


def seed_old_and_new(c: TestClient) -> dict[str, int]:
    """For every kind one row just past its default limit ("old") and one just inside it ("new")."""
    pc = dev_id(c, "HO-R1-PC01")
    rdp = dev_id(c, "HO-SR-RDP01")
    jobs: dict[str, int] = {}
    with _sm(c)() as db:
        for tag, extra in (("old", 1), ("new", -1)):
            db.add(LogonEvent(device_id=pc, at=ago(365 + extra), event="logon", username=f"ret-{tag}", logon_id=tag))
            db.add(Event(at=ago(365 + extra), kind="test", title=f"ret-{tag}"))
            db.add(AuditLog(at=ago(730 + extra), username=f"ret-{tag}", action=f"ret.{tag}"))
            db.add(
                RdpSession(
                    server_id=rdp,
                    session_id=900,
                    username=f"ret-{tag}",
                    logon_at=ago(400),
                    ended_at=ago(365 + extra),
                    updated_at=ago(365 + extra),
                )
            )
            db.add(DeviceEvent(device_id=pc, at=ago(365 + extra), kind="usb_connected", title="USB", key=f"ret-{tag}"))
            day = TODAY_IST - timedelta(days=400 + extra)
            db.add(UserActivityDay(device_id=pc, day=day, username=f"ret-{tag}", active_seconds=60, idle_seconds=0))
            db.add(AppUsageDay(device_id=pc, day=day, username=f"ret-{tag}", app="excel", seconds=60))
            jobs[tag] = _job(db, pc, f"ret-{tag}", ago(180 + extra))
        # An RDP session that is still open is never touched, however old.
        db.add(RdpSession(server_id=rdp, session_id=901, username="ret-open", logon_at=ago(900), updated_at=NOW))
        # Old jobs that stay: a device still waiting, not finished yet, a screenshot points at it, a schedule's newest.
        jobs["waiting"] = _job(db, pc, "ret-waiting", ago(300), status="done", target="waiting")
        jobs["queued"] = _job(db, pc, "ret-queued", ago(300), status="queued", target="queued")
        jobs["shot"] = _job(db, pc, "ret-shot", ago(300))
        db.add(Screenshot(device_id=pc, job_id=jobs["shot"], taken_at=NOW - timedelta(hours=1), data=b"x"))
        sched = PowerSchedule(name="ret-night", days=["mon"], target_ids=[], exclude_device_ids=[])
        db.add(sched)
        db.flush()
        jobs["sched_older"] = _job(db, pc, "ret-sched-older", ago(301), schedule_id=sched.id)
        jobs["sched_newest"] = _job(db, pc, "ret-sched-newest", ago(300), schedule_id=sched.id)
        db.commit()
    return jobs


def _left(c: TestClient) -> dict[str, set[str]]:
    with _sm(c)() as db:
        return {
            "logons": set(db.scalars(select(LogonEvent.username).where(LogonEvent.username.like("ret-%")))),
            "events": set(db.scalars(select(Event.title).where(Event.title.like("ret-%")))),
            "audit": set(db.scalars(select(AuditLog.username).where(AuditLog.username.like("ret-%")))),
            "rdp": set(db.scalars(select(RdpSession.username).where(RdpSession.username.like("ret-%")))),
            "device_events": set(db.scalars(select(DeviceEvent.key).where(DeviceEvent.key.like("ret-%")))),
            "work": set(db.scalars(select(UserActivityDay.username).where(UserActivityDay.username.like("ret-%")))),
            "apps": set(db.scalars(select(AppUsageDay.username).where(AppUsageDay.username.like("ret-%")))),
            "jobs": set(db.scalars(select(ControlJob.title).where(ControlJob.title.like("ret-%")))),
        }


def test_old_rows_go_and_newer_ones_stay(admin: TestClient) -> None:
    jobs = seed_old_and_new(admin)
    with _sm(admin)() as db:
        res = retention.prune(db, NOW)
    assert res.removed["logons"] >= 1 and res.removed["jobs"] >= 2 and res.more == []
    left = _left(admin)
    for kind in ("logons", "events", "audit", "device_events", "work", "apps"):
        assert left[kind] == {"ret-new"}, kind
    assert left["rdp"] == {"ret-new", "ret-open"}
    assert left["jobs"] == {"ret-new", "ret-waiting", "ret-queued", "ret-shot", "ret-sched-newest"}
    with _sm(admin)() as db:
        gone = [jobs["old"], jobs["sched_older"]]
        assert db.scalar(select(func.count()).where(ControlJobTarget.job_id.in_(gone))) == 0
        assert db.scalar(select(func.count()).where(ControlJobTarget.job_id == jobs["new"])) == 1


def test_old_usb_requests_and_ended_unlocks_go(admin: TestClient) -> None:
    pc = dev_id(admin, "HO-R1-PC01")

    def unlock(db: Session, tag: str, until: datetime) -> int:
        u = RestrictionUnlock(
            device_id=pc, setting="usb_storage", starts_at=until - timedelta(hours=1), until=until, reason=f"ret-{tag}"
        )
        db.add(u)
        db.flush()
        return u.id

    def request(db: Session, tag: str, at: datetime, unlock_id: int | None = None) -> None:
        db.add(
            RestrictionRequest(
                device_id=pc,
                username=f"ret-{tag}",
                reason="copy",
                minutes=30,
                state="approved" if unlock_id else "expired",
                created_at=at,
                expires_at=at + timedelta(hours=1),
                unlock_id=unlock_id,
            )
        )

    with _sm(admin)() as db:
        request(db, "old", ago(366))
        request(db, "new", ago(364))
        unlock(db, "old", ago(366))
        unlock(db, "new", ago(364))
        unlock(db, "running", NOW + timedelta(hours=1))
        # An old unlock that a newer request still points at stays (the request list links it).
        request(db, "linked", ago(300), unlock(db, "linked", ago(366)))
        # An old request with its old unlock: both go (the request first).
        request(db, "pair", ago(370), unlock(db, "pair", ago(370)))
        db.commit()
        res = retention.prune(db, NOW, kinds=("restrictions",))
        assert res.removed["restrictions"] == 4 and res.more == []
        names = set(db.scalars(select(RestrictionRequest.username).where(RestrictionRequest.username.like("ret-%"))))
        assert names == {"ret-new", "ret-linked"}
        reasons = set(db.scalars(select(RestrictionUnlock.reason).where(RestrictionUnlock.reason.like("ret-%"))))
        assert reasons == {"ret-new", "ret-running", "ret-linked"}


def test_the_settings_decide_and_screenshots_free_their_job(admin: TestClient) -> None:
    pc = dev_id(admin, "HO-R1-PC01")
    with _sm(admin)() as db:
        for days in (500, 380):
            db.add(AuditLog(at=ago(days), username=f"ret-{days}", action="ret.audit"))
        # A screenshot past screenshots.keep_days (7) goes at night, and then its old job can go too.
        job = _job(db, pc, "ret-old-shot", ago(200))
        db.add(Screenshot(device_id=pc, job_id=job, taken_at=ago(10), data=b"x"))
        retention.set_days(db, {"audit": 400, "jobs": 30}, None)
        db.commit()
        res = retention.prune(db, NOW)
        assert set(db.scalars(select(AuditLog.username).where(AuditLog.action == "ret.audit"))) == {"ret-380"}
        assert db.scalar(select(func.count()).where(Screenshot.job_id == job)) == 0
        assert db.get(ControlJob, job) is None
        assert res.removed["screenshots"] >= 1


def test_deletes_go_in_batches_and_the_rest_waits_for_the_next_night(admin: TestClient) -> None:
    with _sm(admin)() as db:
        db.add_all(Event(at=ago(400 + i), kind="test", title="ret-batch") for i in range(23))
        db.commit()
        count = lambda: db.scalar(select(func.count()).where(Event.title == "ret-batch"))  # noqa: E731
        first = retention.prune(db, NOW, kinds=("events",), batch=5, max_batches=2)
        assert first.removed["events"] >= 10 and first.more == ["events"] and count() == 13
        second = retention.prune(db, NOW, kinds=("events",), batch=5, max_batches=2)
        assert second.more == ["events"] and count() == 3
        third = retention.prune(db, NOW, kinds=("events",), batch=5, max_batches=2)
        assert third.more == [] and count() == 0
        # A stop request ends the run between batches.
        db.add_all(Event(at=ago(400), kind="test", title="ret-batch") for _ in range(4))
        db.commit()
        stopped = retention.prune(db, NOW, kinds=("events",), batch=2, stop=lambda: True)
        assert stopped.stopped and count() == 4


def test_pc_data_clean_up_follows_the_settings(admin: TestClient) -> None:
    pc = dev_id(admin, "HO-R1-PC01")
    with _sm(admin)() as db:
        old_day = TODAY_IST - timedelta(days=200)
        db.add(UserActivityDay(device_id=pc, day=old_day, username="ret-pc", active_seconds=1, idle_seconds=0))
        db.add(DeviceEvent(device_id=pc, at=ago(200), kind="bsod", title="Blue screen", key="ret-pc"))
        db.add(Event(at=ago(4000), kind="test", title="ret-not-pc-data"))
        retention.set_days(db, {"pc_activity": 100, "device_events": 300}, None)
        db.commit()
        assert pc_data.prune(db, NOW) >= 1
        assert db.scalar(select(func.count()).where(UserActivityDay.username == "ret-pc")) == 0
        assert db.scalar(select(func.count()).where(DeviceEvent.key == "ret-pc")) == 1  # 200 < 300 days
        assert db.scalar(select(func.count()).where(Event.title == "ret-not-pc-data")) == 1  # only its own kinds


def test_the_nightly_window_runs_once_a_night(admin: TestClient) -> None:
    ist = lambda h, m, d=5: datetime(2026, 10, d, h, m, tzinfo=UTC) - timedelta(hours=5, minutes=30)  # noqa: E731
    assert not retention.in_night(ist(1, 29)) and retention.in_night(ist(1, 30))
    assert retention.in_night(ist(5, 59)) and not retention.in_night(ist(6, 0)) and not retention.in_night(ist(14, 0))
    with _sm(admin)() as db:
        assert not retention.ran_today(db, ist(1, 35))
        db.add(Event(at=ist(1, 0) - timedelta(days=500), kind="test", title="ret-night"))
        db.commit()
        res = retention.run_nightly(db, ist(1, 35))
        assert res.removed.get("events", 0) >= 1
        assert retention.ran_today(db, ist(3, 0)) and not retention.ran_today(db, ist(1, 40, d=6))
    body = admin.get("/api/settings/retention").json()
    assert body["last_run"]["removed"] >= 1 and body["last_run"]["more"] is False and body["run_at"] == "01:30"


def test_settings_limits_step_up_and_audit(admin: TestClient) -> None:
    body = admin.get("/api/settings/retention").json()
    kinds = {k["key"]: k for k in body["kinds"]}
    assert {k: v["days"] for k, v in kinds.items()} == {
        "logons": 365,
        "events": 365,
        "audit": 730,
        "rdp_sessions": 365,
        "jobs": 180,
        "device_events": 365,
        "pc_activity": 400,
        "restrictions": 365,
        "clipboard": 90,
    }
    assert kinds["audit"]["min_days"] == 365 and kinds["logons"]["min_days"] == 30 and kinds["jobs"]["max_days"] == 3650
    assert {f["label"]: f["days"] for f in body["fixed"]}["Screenshots"] == 7 and body["last_run"] is None

    change = {"days": {"logons": 90, "jobs": 180}}
    r = admin.patch("/api/settings/retention", json=change)
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(admin, DEV_ADMIN_PASSWORD)
    r = admin.patch("/api/settings/retention", json=change)
    assert r.status_code == 200, r.text
    assert {k["key"]: k["days"] for k in r.json()["kinds"]}["logons"] == 90
    assert audit_rows(admin, "retention.settings")[-1]["logons"] == {"from": 365, "to": 90}
    assert "jobs" not in audit_rows(admin, "retention.settings")[-1]  # unchanged: not in the entry

    for bad in (
        {"audit": 364},
        {"logons": 29},
        {"events": 3651},
        {"events": "90"},
        {"events": True},
        {"events": 90.5},
        {"history": 90},
        {},
    ):
        r = admin.patch("/api/settings/retention", json={"days": bad})
        assert r.status_code == 422, bad
    assert (
        "Audit log: a whole number of days from 365 to 3650"
        in admin.patch("/api/settings/retention", json={"days": {"audit": 100}}).json()["detail"]
    )
    # Nothing changed by the refused requests.
    assert {k["key"]: k["days"] for k in admin.get("/api/settings/retention").json()["kinds"]}["audit"] == 730


def test_only_super_admins(admin: TestClient) -> None:
    staff = staff_client(admin, "retstaff", ["devices.view", "audit.view"], {"all": True})
    assert staff.get("/api/settings/retention").status_code == 403
    assert staff.patch("/api/settings/retention", json={"days": {"logons": 90}}).status_code == 403


def test_nightly_run_writes_one_audit_row_with_counts_per_kind(admin: TestClient) -> None:
    """C21.17: every nightly run leaves one audit row with the rows deleted per kind."""
    seed_old_and_new(admin)
    with _sm(admin)() as db:
        before = db.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "retention.run")) or 0
        res = retention.run_nightly(db, NOW)
        rows = db.scalars(select(AuditLog).where(AuditLog.action == "retention.run")).all()
    assert res.total > 0 and len(rows) == before + 1
    row = rows[-1]
    assert row.username == "system" and row.detail["removed"] == res.removed and row.detail["total"] == res.total
    assert row.detail["more"] == [] and set(res.removed) >= {"logons", "events"}
    with _sm(admin)() as db:  # a second run on an empty backlog still leaves its own row
        retention.run_nightly(db, NOW + timedelta(days=1))
        assert db.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "retention.run")) == before + 2


def test_lowering_a_retention_value_raises_a_warning_event(admin: TestClient) -> None:
    """C21.17: fewer days kept = a warning event; raising a value or leaving it alone raises none."""
    step_up(admin, DEV_ADMIN_PASSWORD)
    assert admin.patch("/api/settings/retention", json={"days": {"logons": 400, "jobs": 180}}).status_code == 200
    with _sm(admin)() as db:
        assert db.scalar(select(func.count(Event.id)).where(Event.kind == "retention_lowered")) == 0
    assert admin.patch("/api/settings/retention", json={"days": {"logons": 90, "events": 200}}).status_code == 200
    with _sm(admin)() as db:
        events = db.scalars(select(Event).where(Event.kind == "retention_lowered")).all()
    assert len(events) == 2 and {e.severity for e in events} == {"warning"}
    titles = " | ".join(e.title for e in events)
    assert "Login history is now kept 90 days instead of 400" in titles and "Events is now kept 200 days" in titles
