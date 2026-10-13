"""Network discovery clean-up. Run inside the backend container (infra/host/Clear-OrbitScanFinds.ps1 does it over SSH):

    python -m app.discovery_cli runs
    python -m app.discovery_cli purge-scan-run --run 9e9de74d0a80 --from 2026-09-30T11:00:21Z --to 2026-09-30T11:01:29Z
    python -m app.discovery_cli purge-scan-run --run 9e9de74d0a80 --from ... --to ... --apply

purge-scan-run removes the "Unknown device" rows ONE discovery run created that nobody has touched since, plus their
new_device events, so a later good run can list the real devices again. Retiring them instead would hide their IPs
for ever (discovery.apply_finds keeps admin-removed scan rows hidden). The first live scan behind VirtualBox NAT
(run 9e9de74d0a80, 2026-09-30) made 484 such rows.

- Dry run by default: it prints what it would delete. --apply deletes (hard delete, one transaction).
- The run's time window comes from Orbit's run history (app_settings "discovery.runs"); runs from before that history
  existed need --from / --to (UTC, e.g. 2026-09-30T11:00:21Z, both inclusive).
- Only rows that look exactly like an untouched find are removed: discovered_by "scan", pending (or retired
  automatically), never approved, type "unknown", key SCAN-<ip>, host name = its IP (a find that answered a name
  query is probably real and stays), no MAC reported by a PC since (then it is real too), the default note, no room /
  alias / user / department / asset tag / consent / agent or MeshCentral link, not changed by anyone (audit log),
  and created inside the window.
- Every table that points at a device is checked. A device's new_device events are removed with it; anything else
  (another event, a job, a session, a schedule...) refuses the whole purge, or with --skip-referenced keeps those
  devices and removes the rest.

Prints plain lines, then one JSON line. Exit code 0 = OK, 2 = refused (nothing deleted).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import Column, delete, func, select
from sqlalchemy.orm import Session

from .access_history import forget_devices
from .config import get_settings
from .db import Base, make_engine, make_sessionmaker
from .device_purge import KEEP_ROWS_TABLES
from .discovery import SCAN_NOTE, load_runs
from .models import AgentRollout, AuditLog, Device, Event, PowerSchedule  # models: every table is in Base.metadata
from .timeutil import iso, parse_ts

CHUNK = 400  # ids per IN (...) list


class RefusedError(Exception):
    pass


@dataclass
class PurgePlan:
    run_id: str
    window_from: datetime
    window_to: datetime
    window_source: str  # "run history" | "given"
    in_window: int = 0
    devices: list[Device] = field(default_factory=list)
    events: list[tuple[int, int]] = field(default_factory=list)  # (event id, device id) of their new_device events
    kept: dict[str, list[int]] = field(default_factory=lambda: defaultdict(list))
    blockers: dict[int, list[str]] = field(default_factory=lambda: defaultdict(list))


def _chunks(ids: Sequence[int]) -> Iterator[list[int]]:
    for i in range(0, len(ids), CHUNK):
        yield list(ids[i : i + CHUNK])


def _info(d: Device) -> dict[str, Any]:
    hw = d.hardware if isinstance(d.hardware, dict) else {}
    info = hw.get("discovery")
    return info if isinstance(info, dict) else {}


def keep_reason(d: Device, run_id: str, audited: set[int]) -> str | None:
    """Why a scan row in the window is NOT removed (None = it looks exactly like an untouched find)."""
    info = _info(d)
    if d.state == "approved" or d.approved_at is not None:
        return "approved"
    if d.state == "retired" and not info.get("auto_retired"):
        return "removed or ignored by an admin"
    if d.state not in ("pending", "retired"):
        return f"state {d.state}"
    if info.get("first_run_id") and info.get("first_run_id") != run_id:
        return "found first by another run"
    if d.id in audited:
        return "changed by someone (audit log)"
    if info.get("mac"):
        return "a PC reported its MAC address (a real device)"
    if not d.primary_ip or d.hostname != d.primary_ip:
        return "has a name (it answered a name query, so it is probably real)"
    if d.device_key != f"SCAN-{d.primary_ip}":
        return "not an address-keyed scan find"
    if d.type != "unknown":
        return "type set by an admin"
    if (d.notes or "") not in ("", SCAN_NOTE):
        return "notes changed"
    if any(
        (
            d.room_id,
            d.alias,
            d.assigned_user,
            d.department,
            d.asset_tag,
            d.consent_at,
            d.serves_branch_id,
            d.serves_room_id,
            d.power_protect,
            d.zabbix_host_id,
            d.mesh_node_id,
            d.agent_version,
        )
    ):
        return "has a room, details or an agent link"
    return None


def _device_columns() -> Iterable[tuple[str, Column[Any]]]:
    """Every column of every table that points at a device (foreign key to devices.id, or named *device_id). Not the
    access history (device_purge.KEEP_ROWS_TABLES): its rows outlive the device (their device id is cleared), so they
    never keep a device from being deleted."""
    for table in Base.metadata.sorted_tables:
        if table.name == "devices" or table.name in KEEP_ROWS_TABLES:
            continue
        for col in table.columns:
            fk_to_devices = any(fk.column.table.name == "devices" for fk in col.foreign_keys)
            if fk_to_devices or col.name == "device_id" or col.name.endswith("_device_id"):
                yield table.name, col


def _find_references(db: Session, plan: PurgePlan) -> None:
    ids = [d.id for d in plan.devices]
    wanted = set(ids)
    for chunk in _chunks(ids):
        # Events: a device's own new_device events go with it; any other event is a reference.
        for ev_id, dev_id, kind in db.execute(
            select(Event.id, Event.device_id, Event.kind).where(Event.device_id.in_(chunk))
        ).tuples():
            if kind == "new_device":
                plan.events.append((int(ev_id), int(dev_id)))
            else:
                plan.blockers[int(dev_id)].append(f"event '{kind}'")
        for tname, col in _device_columns():
            if tname == "events" and col.name == "device_id":
                continue
            for dev_id, n in db.execute(select(col, func.count()).where(col.in_(chunk)).group_by(col)).tuples():
                plan.blockers[int(dev_id)].append(f"{tname}.{col.name} ({n})")
    # Device lists kept as JSON.
    for s in db.scalars(select(PowerSchedule)).all():
        listed = (list(s.target_ids or []) if s.target == "devices" else []) + list(s.exclude_device_ids or [])
        for dev_id in {int(x) for x in listed if isinstance(x, int)} & wanted:
            plan.blockers[dev_id].append(f"power schedule '{s.name}'")
    for r in db.scalars(select(AgentRollout).where(AgentRollout.target == "devices")).all():
        for dev_id in {int(x) for x in r.target_ids or [] if isinstance(x, int)} & wanted:
            plan.blockers[dev_id].append(f"agent rollout {r.id}")
    for other in db.scalars(select(Device)).all():
        ref = _info(other).get("superseded_by")
        if isinstance(ref, int) and ref in wanted and other.id not in wanted:
            plan.blockers[ref].append(f"device {other.id} (superseded_by)")


def plan_purge(db: Session, run_id: str, window_from: datetime, window_to: datetime, source: str) -> PurgePlan:
    plan = PurgePlan(run_id=run_id, window_from=window_from, window_to=window_to, window_source=source)
    rows = list(
        db.scalars(
            select(Device)
            .where(Device.discovered_by == "scan", Device.created_at >= window_from, Device.created_at <= window_to)
            .order_by(Device.id)
        ).all()
    )
    plan.in_window = len(rows)
    audited: set[int] = set()
    for chunk in _chunks([d.id for d in rows]):
        audited |= {
            int(x)
            for x in db.scalars(
                select(AuditLog.target_id).where(AuditLog.target_type == "device", AuditLog.target_id.in_(chunk))
            ).all()
            if x is not None
        }
    for d in rows:
        reason = keep_reason(d, run_id, audited)
        if reason:
            plan.kept[reason].append(d.id)
        else:
            plan.devices.append(d)
    _find_references(db, plan)
    return plan


def apply_purge(db: Session, plan: PurgePlan, skip_referenced: bool) -> tuple[int, int]:
    """Delete the plan's devices and their new_device events. Returns (devices, events) deleted."""
    if plan.blockers and not skip_referenced:
        raise RefusedError(
            f"{len(plan.blockers)} of the devices are referenced by other rows (listed above). Nothing was deleted. "
            "Look at them first, or run again with --skip-referenced to keep those and remove the rest."
        )
    ids = [d.id for d in plan.devices if d.id not in plan.blockers]
    events = [ev for ev, dev in plan.events if dev not in plan.blockers]
    n_ev = n_dev = 0
    for chunk in _chunks(events):
        n_ev += int(db.execute(delete(Event).where(Event.id.in_(chunk), Event.kind == "new_device")).rowcount or 0)
    for chunk in _chunks(ids):
        forget_devices(db, chunk)  # the access history stays, without the device id
    for chunk in _chunks(ids):
        n_dev += int(
            db.execute(
                delete(Device).where(Device.id.in_(chunk), Device.discovered_by == "scan", Device.approved_at.is_(None))
            ).rowcount
            or 0
        )
    if n_dev != len(ids):
        db.rollback()
        raise RefusedError(
            f"Expected to delete {len(ids)} devices but {n_dev} matched; rolled back, nothing was deleted."
        )
    db.commit()
    return n_dev, n_ev


def _window(db: Session, run_id: str, t_from: str | None, t_to: str | None) -> tuple[datetime, datetime, str]:
    rec = next((r for r in load_runs(db) if r.get("id") == run_id), None)
    if t_from or t_to:
        start, end = parse_ts(t_from), parse_ts(t_to)
        if start is None or end is None:
            raise RefusedError("Give both --from and --to as UTC times, e.g. 2026-09-30T11:00:21Z")
        if end < start:
            raise RefusedError("--to is before --from")
        if (end - start).total_seconds() > 6 * 3600:
            raise RefusedError("The window is longer than 6 hours: that is not one discovery run")
        return start, end, "given"
    if rec is None:
        raise RefusedError(
            f"Run {run_id} is not in Orbit's run history (runs before this version were kept in memory only). "
            "Give its time window with --from and --to (UTC), e.g. from the dashboard or the server log."
        )
    start = parse_ts(rec.get("started_at")) if isinstance(rec.get("started_at"), str) else None
    end = parse_ts(rec.get("finished_at")) if isinstance(rec.get("finished_at"), str) else None
    if start is None or end is None:
        raise RefusedError(f"Run {run_id} has no finish time in the history; give --from and --to")
    return start, end, "run history"


def _print_plan(plan: PurgePlan) -> None:
    print(f"Run {plan.run_id}: {iso(plan.window_from)} .. {iso(plan.window_to)} (window from {plan.window_source})")
    print(f"Scan finds created in the window: {plan.in_window}")
    for reason, ids in sorted(plan.kept.items(), key=lambda kv: -len(kv[1])):
        print(
            f"  kept, {reason}: {len(ids)} (ids {', '.join(str(i) for i in ids[:10])}{' ...' if len(ids) > 10 else ''})"
        )
    print(f"To remove: {len(plan.devices)} unknown devices and {len(plan.events)} new_device events")
    for d in plan.devices[:8]:
        print(f"  id {d.id}  {d.primary_ip}  {d.state}  created {iso(d.created_at)}")
    if len(plan.devices) > 8:
        last = plan.devices[-1]
        print(f"  ... {len(plan.devices) - 9} more ... id {last.id}  {last.primary_ip}  created {iso(last.created_at)}")
    if plan.blockers:
        print(f"Referenced by other rows ({len(plan.blockers)} devices):")
        for dev_id, refs in sorted(plan.blockers.items())[:20]:
            print(f"  id {dev_id}: {', '.join(sorted(set(refs)))}")
    else:
        print("Other rows pointing at them: none")


def purge_scan_run(
    db: Session, run_id: str, t_from: str | None, t_to: str | None, apply: bool, skip_referenced: bool
) -> dict[str, Any]:
    start, end, source = _window(db, run_id, t_from, t_to)
    plan = plan_purge(db, run_id, start, end, source)
    _print_plan(plan)
    result: dict[str, Any] = {
        "ok": True,
        "run": run_id,
        "from": iso(start),
        "to": iso(end),
        "in_window": plan.in_window,
        "candidates": len(plan.devices),
        "new_device_events": len(plan.events),
        "kept": {k: len(v) for k, v in plan.kept.items()},
        "referenced": len(plan.blockers),
        "applied": False,
        "deleted_devices": 0,
        "deleted_events": 0,
    }
    if not apply:
        print("DRY RUN: nothing was deleted. Run again with --apply to delete.")
        if plan.blockers:
            print("Note: --apply will refuse unless --skip-referenced is given (see the list above).")
        return result
    n_dev, n_ev = apply_purge(db, plan, skip_referenced)
    print(f"DELETED: {n_dev} unknown devices and {n_ev} new_device events.")
    result.update(applied=True, deleted_devices=n_dev, deleted_events=n_ev)
    return result


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.discovery_cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("runs", help="list the saved discovery runs")
    s = sub.add_parser("purge-scan-run", help="remove the untouched unknown devices one run created")
    s.add_argument("--run", required=True, help="the run id, e.g. 9e9de74d0a80")
    s.add_argument("--from", dest="t_from", help="window start, UTC (only for runs not in the history)")
    s.add_argument("--to", dest="t_to", help="window end, UTC, inclusive")
    s.add_argument("--dry-run", action="store_true", help="the default: only show what would be deleted")
    s.add_argument("--apply", action="store_true", help="delete")
    s.add_argument("--skip-referenced", action="store_true", help="keep devices other rows point at, delete the rest")
    args = p.parse_args(argv)
    if args.cmd == "purge-scan-run" and args.apply and args.dry_run:
        p.error("--apply and --dry-run together")

    settings = get_settings()
    factory = make_sessionmaker(make_engine(settings.database_url))
    with factory() as db:
        try:
            if args.cmd == "runs":
                runs = load_runs(db)
                for r in runs:
                    print(
                        f"{r.get('id')}  {r.get('started_at')} .. {r.get('finished_at')}  found {r.get('found')}, "
                        f"new {r.get('new')}{'  UNRELIABLE' if r.get('unreliable') else ''}"
                    )
                print(json.dumps({"ok": True, "runs": len(runs)}))
                return 0
            out = purge_scan_run(db, args.run, args.t_from, args.t_to, args.apply, args.skip_referenced)
            print(json.dumps(out))
            return 0
        except RefusedError as exc:
            db.rollback()
            print(f"REFUSED: {exc}")
            print(json.dumps({"ok": False, "error": str(exc)}))
            return 2


if __name__ == "__main__":
    sys.exit(main())
