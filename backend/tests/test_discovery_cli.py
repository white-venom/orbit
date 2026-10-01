"""The one-time clean-up of a bad discovery run (python -m app.discovery_cli purge-scan-run), on a database shaped like
the live case: run 9e9de74d0a80 (2026-09-30 11:00:21-11:01:29 UTC) made 484 "Unknown device" rows behind VirtualBox
NAT; next to them a real approved device, a scan find an admin edited, a find that answered a name query and an older
row an admin ignored. Only the 484 untouched rows (and their new_device events) may go."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import db_url_for, make_settings
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app import discovery_cli
from app.db import Base, make_engine, make_sessionmaker
from app.discovery import DiscoveryRunner, HostFind, ProbeOptions, ProbeResult, save_run
from app.discovery_cli import RefusedError, plan_purge, purge_scan_run
from app.models import AuditLog, ControlJob, ControlJobTarget, Device, Event, PowerSchedule
from app.timeutil import parse_ts

RUN = "9e9de74d0a80"
T_FROM, T_TO = "2026-09-30T11:00:21Z", "2026-09-30T11:01:29Z"
CREATED = datetime.fromisoformat("2026-09-30T11:01:28+00:00")  # apply_finds' "now" of that run
BOGUS = 484


def _ip(i: int) -> str:
    # 254 addresses of 192.168.5.0/24, then 230 of 192.168.72.0/24 (the two LANs of the host PC)
    return f"192.168.5.{i + 1}" if i < 254 else f"192.168.72.{i - 253}"


def _scan_row(ip: str, **kw: Any) -> Device:
    values: dict[str, Any] = {
        "device_key": f"SCAN-{ip}",
        "serial": f"SCAN-{ip}",
        "hostname": ip,
        "type": "unknown",
        "state": "pending",
        "discovered_by": "scan",
        "primary_ip": ip,
        "notes": "Found by network scan",
        "created_at": CREATED,
        "last_seen_at": CREATED,
        "last_online_state": "unknown",
        "ips": [{"interface": "scan", "ip": ip, "prefix": 32, "mac": "", "gateway": None, "dhcp": False}],
        "open_ports": [{"proto": "tcp", "port": p, "address": ip, "process": ""} for p in (22, 80, 443, 9100)],
        "hardware": {
            "discovery": {
                "kind": "printer",
                "ports": [22, 80, 443, 9100],
                "icmp": True,
                "sources": ["probe"],
                "name_source": None,
                "last_found_at": "2026-09-30T11:01:28Z",
                "first_found_at": "2026-09-30T11:01:28Z",
            }
        },
    }
    values.update(kw)
    return Device(**values)


@pytest.fixture
def factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = make_engine(db_url_for(tmp_path, "purge.db"))
    Base.metadata.create_all(engine)
    yield make_sessionmaker(engine)
    engine.dispose()


@pytest.fixture
def live(factory: sessionmaker[Session]) -> dict[str, int]:
    """The live database after run 9e9de74d0a80. Returns the ids of the rows that must stay."""
    with factory() as db:
        real = Device(
            device_key="03FF0210-04E0-0506-9E06-850700080009",
            serial="Default string",
            hostname="DESKTOP-1SN61KF",
            type="pc",
            state="approved",
            discovered_by="agent",
            primary_ip="192.168.72.50",
            approved_at=CREATED - timedelta(days=2),
            created_at=CREATED - timedelta(days=3),
        )
        ignored = _scan_row(
            "10.10.2.240",
            state="retired",
            created_at=CREATED - timedelta(days=5),
            retired_at=CREATED - timedelta(days=4),
            hardware={"discovery": {"kind": "printer", "ignored": True, "ignored_by": "admin"}},
        )
        db.add_all([real, ignored])
        db.flush()
        rows = [_scan_row(_ip(i)) for i in range(BOGUS + 2)]
        db.add_all(rows)
        db.flush()
        edited, named = rows[-2], rows[-1]
        edited.alias = "Reception printer"
        db.add(
            AuditLog(
                at=CREATED + timedelta(minutes=30),
                username="admin",
                action="device.update",
                target_type="device",
                target_id=edited.id,
                detail={"alias": "Reception printer"},
            )
        )
        named.hostname = "HO-R2-PRN01"  # answered a NetBIOS query: a real printer
        for d in rows:
            db.add(
                Event(
                    at=CREATED,
                    severity="info",
                    kind="new_device",
                    title=f"Unknown device found: {d.primary_ip}",
                    device_id=d.id,
                )
            )
        db.add(Event(at=CREATED, severity="info", kind="device_online", title="back online", device_id=real.id))
        db.commit()
        return {"real": real.id, "ignored": ignored.id, "edited": edited.id, "named": named.id, "first": rows[0].id}


def count(db: Session, *where: Any) -> int:
    return int(db.scalar(select(func.count()).select_from(Device).where(*where)) or 0)


def events(db: Session) -> int:
    return int(db.scalar(select(func.count()).select_from(Event)) or 0)


def test_dry_run_deletes_nothing(factory: sessionmaker[Session], live: dict[str, int]) -> None:
    with factory() as db:
        before_dev, before_ev = count(db), events(db)
        out = purge_scan_run(db, RUN, T_FROM, T_TO, apply=False, skip_referenced=False)
        assert out["applied"] is False
        assert (out["in_window"], out["candidates"], out["new_device_events"], out["referenced"]) == (486, 484, 484, 0)
        assert out["kept"] == {
            "changed by someone (audit log)": 1,
            "has a name (it answered a name query, so it is probably real)": 1,
        }
    with factory() as db:
        assert (count(db), events(db)) == (before_dev, before_ev)


def test_apply_removes_only_the_untouched_finds(factory: sessionmaker[Session], live: dict[str, int]) -> None:
    with factory() as db:
        out = purge_scan_run(db, RUN, T_FROM, T_TO, apply=True, skip_referenced=False)
        assert (out["applied"], out["deleted_devices"], out["deleted_events"]) == (True, 484, 484)
    with factory() as db:
        left = {d.id for d in db.scalars(select(Device)).all()}
        assert left == {live["real"], live["ignored"], live["edited"], live["named"]}
        kinds = sorted((e.kind, e.device_id) for e in db.scalars(select(Event)).all())
        assert kinds == sorted(
            [("device_online", live["real"]), ("new_device", live["edited"]), ("new_device", live["named"])]
        )
        ign = db.get(Device, live["ignored"])
        assert ign is not None and ign.state == "retired" and ign.hardware["discovery"]["ignored"] is True


def test_a_later_good_scan_lists_the_real_device_again(
    tmp_path: Path, factory: sessionmaker[Session], live: dict[str, int]
) -> None:
    with factory() as db:
        purge_scan_run(db, RUN, T_FROM, T_TO, apply=True, skip_referenced=False)

    def prober(ips: list[str], opts: ProbeOptions) -> ProbeResult:
        return ProbeResult(finds=[HostFind(ip="192.168.5.1", ports={443}, icmp=True, sources={"probe"})])

    settings = make_settings(
        tmp_path, discovery_enabled=True, discovery_sources="active", discovery_subnets="192.168.5.0/29"
    )
    stats = DiscoveryRunner(settings, factory, prober=prober).run()
    assert stats is not None and stats.new == 1
    with factory() as db:
        d = db.scalar(select(Device).where(Device.device_key == "SCAN-192.168.5.1"))
        assert d is not None and d.state == "pending" and d.id != live["first"]


def test_references_refuse_the_purge_or_are_skipped(factory: sessionmaker[Session], live: dict[str, int]) -> None:
    with factory() as db:
        target = live["first"]
        job = ControlJob(kind="screenshot", title="Screenshot", params={})
        db.add(job)
        db.flush()
        db.add(ControlJobTarget(job_id=job.id, device_id=target, status="refused"))
        db.add(PowerSchedule(name="Night", target="devices", target_ids=[target + 1], days=["mon"]))
        db.add(Event(at=CREATED, severity="warning", kind="device_offline", title="x", device_id=target + 2))
        db.commit()
    with factory() as db:
        plan = plan_purge(db, RUN, parse_ts(T_FROM), parse_ts(T_TO), "given")  # type: ignore[arg-type]
        assert set(plan.blockers) == {target, target + 1, target + 2}
        assert any("control_job_targets.device_id" in r for r in plan.blockers[target])
        assert plan.blockers[target + 1] == ["power schedule 'Night'"]
        assert plan.blockers[target + 2] == ["event 'device_offline'"]
        with pytest.raises(RefusedError, match="referenced by other rows"):
            purge_scan_run(db, RUN, T_FROM, T_TO, apply=True, skip_referenced=False)
    with factory() as db:
        assert count(db, Device.discovered_by == "scan") == BOGUS + 3  # nothing deleted
        out = purge_scan_run(db, RUN, T_FROM, T_TO, apply=True, skip_referenced=True)
        assert (out["deleted_devices"], out["deleted_events"]) == (481, 481)
    with factory() as db:
        for i in (target, target + 1, target + 2):
            assert db.get(Device, i) is not None
        assert len(db.scalars(select(Event).where(Event.device_id == target, Event.kind == "new_device")).all()) == 1


def test_window_from_the_run_history_or_refused(factory: sessionmaker[Session], live: dict[str, int]) -> None:
    with factory() as db:
        with pytest.raises(RefusedError, match="not in Orbit's run history"):
            purge_scan_run(db, RUN, None, None, apply=False, skip_referenced=False)
        with pytest.raises(RefusedError, match="both --from and --to"):
            purge_scan_run(db, RUN, T_FROM, None, apply=False, skip_referenced=False)
        with pytest.raises(RefusedError, match="longer than 6 hours"):
            purge_scan_run(db, RUN, "2026-09-30T00:00:00Z", T_TO, apply=False, skip_referenced=False)
        from app.discovery import RunStats

        save_run(
            db,
            RunStats(
                id=RUN,
                trigger="manual",
                started_at=parse_ts(T_FROM),  # type: ignore[arg-type]
                finished_at=parse_ts(T_TO),
                found=490,
                new=484,
            ),
        )
        out = purge_scan_run(db, RUN, None, None, apply=False, skip_referenced=False)
        assert out["candidates"] == 484 and (out["from"], out["to"]) == (T_FROM, T_TO)


def test_rows_of_another_run_or_confirmed_by_a_pc_are_kept(
    factory: sessionmaker[Session], live: dict[str, int]
) -> None:
    with factory() as db:
        d = db.get(Device, live["first"])
        assert d is not None
        d.hardware = {"discovery": {**d.hardware["discovery"], "first_run_id": "0123456789ab"}}
        # The agents' neighbour tables later reported a real MAC at this address (the row became that device's).
        d2 = db.get(Device, live["first"] + 1)
        assert d2 is not None
        d2.hardware = {"discovery": {**d2.hardware["discovery"], "mac": "3C:52:82:1A:7F:02"}}
        db.commit()
        out = purge_scan_run(db, RUN, T_FROM, T_TO, apply=False, skip_referenced=False)
        assert out["candidates"] == 482 and out["kept"]["found first by another run"] == 1
        assert out["kept"]["a PC reported its MAC address (a real device)"] == 1


def test_command_line(
    tmp_path: Path,
    factory: sessionmaker[Session],
    live: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    settings = make_settings(tmp_path, database_url=db_url_for(tmp_path, "purge.db"))
    monkeypatch.setattr(discovery_cli, "get_settings", lambda: settings)
    base = ["purge-scan-run", "--run", RUN, "--from", T_FROM, "--to", T_TO]
    assert discovery_cli.main(base) == 0
    text = capsys.readouterr().out
    assert "To remove: 484 unknown devices and 484 new_device events" in text and "DRY RUN" in text
    assert json.loads(text.strip().splitlines()[-1])["applied"] is False
    assert discovery_cli.main(["purge-scan-run", "--run", RUN]) == 2
    assert "REFUSED" in capsys.readouterr().out
    assert discovery_cli.main([*base, "--apply"]) == 0
    last = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert (last["applied"], last["deleted_devices"]) == (True, 484)
    assert discovery_cli.main(["runs"]) == 0
    with factory() as db:
        assert count(db) == 4
