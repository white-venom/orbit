"""Locations: move devices between rooms in bulk, place them by the naming rule, and CSV import/export.

These routes live under /devices but are registered before the devices router, so that
`/devices/export-layout` is not read as `/devices/{device_id}`.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Any, Literal, get_args

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select

from .. import audit
from ..deps import DbDep, ScopeDep, require_permission
from ..errors import ApiError
from ..models import Branch, Device, Room, User
from ..schemas import (
    BulkUpdateIn,
    BulkUpdateOut,
    DeviceType,
    ImportLayoutIn,
    ImportLayoutOut,
    ImportRowOut,
    PlaceByNameIn,
    PlaceByNameOut,
    PlaceMove,
    PlaceUnmatched,
    SkippedOut,
    TypeChange,
)
from ..scope import Scope
from ..views import device_query
from .devices import NAMING_RULE

router = APIRouter(prefix="/devices", tags=["locations"])
ManageDep = Annotated[User, Depends(require_permission("devices.manage"))]

MAX_IMPORT_ROWS = 2000
MAX_NOTES = 2000
DEVICE_TYPES: frozenset[str] = frozenset(get_args(DeviceType))
TYPE_ALIASES = {
    "rdp_connected_pc": "rdp_client",
    "rdp_pc": "rdp_client",
    "rdp_client_pc": "rdp_client",
    "shared": "shared_pc",
    "shared_desktop": "shared_pc",
    "multi_user_pc": "shared_pc",
}
REQUIRED_COLUMNS = ("hostname", "branch_code", "room_code")
OPTIONAL_COLUMNS = ("type", "notes", "ip")  # ip is written by the export and ignored on import
EXPORT_COLUMNS = ("hostname", "branch_code", "room_code", "type", "ip", "notes")
# A spreadsheet runs a cell that starts with one of these as a formula.
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def room_label(room: Room | None) -> str | None:
    if room is None:
        return None
    return f"{room.branch.name} → {room.name}"


def _visible_approved(db: DbDep, scope: Scope, ids: list[int] | None = None) -> list[Device]:
    q = device_query().where(Device.state == "approved")
    cond = scope.manage_filter()  # writes and the layout export: only devices the user manages
    if cond is not None:
        q = q.where(cond)
    if ids is not None:
        q = q.where(Device.id.in_(ids))
    return list(db.scalars(q.order_by(Device.hostname, Device.id)).unique().all())


def _rooms_by_code(db: DbDep) -> dict[tuple[str, str], Room]:
    rows = db.execute(select(Room, Branch.code).join(Branch)).tuples().all()
    return {(b_code.upper(), r.code.upper()): r for r, b_code in rows}


def _visible_branch_codes(db: DbDep, scope: Scope) -> set[str]:
    """Codes of the branches this user can see; other codes are reported as unknown."""
    return {b.code.upper() for b in db.scalars(select(Branch)).all() if scope.sees_branch(b.id)}


# ---- Bulk move / change type ----------------------------------------------------------------------


@router.post("/bulk-update", response_model=BulkUpdateOut)
def bulk_update(body: BulkUpdateIn, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep) -> BulkUpdateOut:
    if body.room_id is None and body.type is None:
        raise ApiError(422, "validation_error", "Choose a room or a type")
    room: Room | None = None
    if body.room_id is not None:
        room = db.get(Room, body.room_id)
        if room is None or not scope.sees_room(room.id, room.branch_id):
            raise ApiError(404, "room_not_found", "Room not found")
    updated: list[dict[str, Any]] = []
    skipped: list[SkippedOut] = []
    for device_id in dict.fromkeys(body.ids):
        d = db.get(Device, device_id)
        if d is None or not scope.manages_device(d):
            skipped.append(SkippedOut(id=device_id, reason="not_found"))
            continue
        if d.state != "approved":
            skipped.append(SkippedOut(id=device_id, reason="not_approved"))
            continue
        change: dict[str, Any] = {}
        if room is not None and d.room_id != room.id:
            change["from_room_id"] = d.room_id
            d.room_id = room.id
        if body.type is not None and d.type != body.type:
            change["from_type"] = d.type
            d.type = body.type
        if not change:
            skipped.append(SkippedOut(id=device_id, reason="no_change"))
            continue
        updated.append({"id": d.id, "hostname": d.hostname, **change})
    audit.record(
        db,
        request,
        user,
        "device.bulk_update",
        "device",
        None,
        {
            "room_id": body.room_id,
            "room": room_label(room),
            "type": body.type,
            "updated": updated,
            "skipped": [s.model_dump() for s in skipped],
        },
        commit=False,
    )
    db.commit()
    return BulkUpdateOut(updated=len(updated), skipped=skipped)


# ---- Naming rule --------------------------------------------------------------------------------------


@router.post("/place-by-name", response_model=PlaceByNameOut)
def place_by_name(body: PlaceByNameIn, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep) -> PlaceByNameOut:
    ids = list(dict.fromkeys(body.ids)) if body.ids is not None else None
    devices = _visible_approved(db, scope, ids)
    rooms = _rooms_by_code(db)
    visible_branches = _visible_branch_codes(db, scope)

    moves: list[PlaceMove] = []
    unmatched: list[PlaceUnmatched] = []
    already = 0
    if ids is not None:
        found = {d.id for d in devices}
        unmatched.extend(PlaceUnmatched(id=i, hostname="", reason="not_found") for i in ids if i not in found)
    for d in devices:
        m = NAMING_RULE.match(d.hostname.strip().upper())
        if not m:
            unmatched.append(PlaceUnmatched(id=d.id, hostname=d.hostname, reason="no_pattern"))
            continue
        b_code, r_code = m.group("branch"), m.group("room")
        if b_code not in visible_branches:
            unmatched.append(PlaceUnmatched(id=d.id, hostname=d.hostname, reason="unknown_branch"))
            continue
        room = rooms.get((b_code, r_code))
        if room is None or not scope.sees_room(room.id, room.branch_id):
            unmatched.append(PlaceUnmatched(id=d.id, hostname=d.hostname, reason="unknown_room"))
            continue
        if d.room_id == room.id:
            already += 1
            continue
        moves.append(
            PlaceMove(
                id=d.id,
                hostname=d.hostname,
                from_room_id=d.room_id,
                from_label=room_label(d.room),
                to_room_id=room.id,
                to_label=room_label(room) or "",
            )
        )

    applied = False
    if not body.dry_run:
        by_id = {d.id: d for d in devices}
        for mv in moves:
            by_id[mv.id].room_id = mv.to_room_id
        audit.record(
            db,
            request,
            user,
            "device.place_by_name",
            "device",
            None,
            {
                "moves": [
                    {"id": mv.id, "hostname": mv.hostname, "from_room_id": mv.from_room_id, "to_room_id": mv.to_room_id}
                    for mv in moves
                ],
                "unmatched": len(unmatched),
            },
            commit=False,
        )
        db.commit()
        applied = True
    return PlaceByNameOut(moves=moves, unmatched=unmatched, already_placed=already, applied=applied)


# ---- CSV import / export --------------------------------------------------------------------------


def csv_safe(value: str) -> str:
    """Stops a spreadsheet from running a cell as a formula (CSV injection)."""
    return "'" + value if value.startswith(FORMULA_START) else value


def csv_unescape(value: str) -> str:
    """Undoes csv_safe, so an exported file imports unchanged."""
    if len(value) > 1 and value[0] == "'" and value[1:].startswith(FORMULA_START):
        return value[1:]
    return value


def _norm_type(raw: str) -> str | None:
    key = raw.strip().lower().replace(" ", "_").replace("-", "_")
    key = TYPE_ALIASES.get(key, key)
    return key if key in DEVICE_TYPES else None


def _parse_csv(text: str) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """Header (normalised) and data rows with their line numbers. Raises 422 for a file that can't be used."""
    text = text.lstrip("﻿")
    reader = csv.reader(io.StringIO(text), strict=True)
    header: list[str] | None = None
    rows: list[tuple[int, list[str]]] = []
    try:
        for cells in reader:
            if not any(c.strip() for c in cells):
                continue
            if header is None:
                header = [c.strip().lower().replace(" ", "_") for c in cells]
                continue
            rows.append((reader.line_num, cells))
            if len(rows) > MAX_IMPORT_ROWS:
                raise ApiError(422, "too_many_rows", f"The file has more than {MAX_IMPORT_ROWS} rows. Split it up.")
    except csv.Error as exc:
        raise ApiError(422, "bad_csv", f"Line {reader.line_num}: the file is not valid CSV ({exc})") from exc
    if header is None:
        raise ApiError(422, "bad_csv", "The file is empty. The first line must be the header.")
    allowed = set(REQUIRED_COLUMNS) | set(OPTIONAL_COLUMNS)
    unknown = [h for h in header if h not in allowed]
    if unknown:
        raise ApiError(
            422,
            "bad_header",
            f"Unknown column '{unknown[0]}'. Allowed columns: {', '.join((*REQUIRED_COLUMNS, *OPTIONAL_COLUMNS))}",
        )
    dupes = sorted({h for h in header if header.count(h) > 1})
    if dupes:
        raise ApiError(422, "bad_header", f"Column '{dupes[0]}' appears twice")
    missing = [c for c in REQUIRED_COLUMNS if c not in header]
    if missing:
        raise ApiError(
            422, "bad_header", f"Missing column '{missing[0]}'. The first line must be: hostname,branch_code,room_code"
        )
    if not rows:
        raise ApiError(422, "bad_csv", "The file has a header but no rows")
    return header, rows


class _RowError(Exception):
    def __init__(self, msg: str, device_id: int | None = None) -> None:
        super().__init__(msg)
        self.msg = msg
        self.device_id = device_id


@dataclass
class _Plan:
    device: Device
    room: Room
    moving: bool
    type_change: TypeChange | None
    notes_change: bool
    notes: str | None


def _plan_row(
    d: Device, values: dict[str, str], rooms: dict[tuple[str, str], Room], visible_branches: set[str], scope: Scope
) -> _Plan:
    b_code = values["branch_code"].upper()
    r_code = values["room_code"].upper()
    if not b_code or not r_code:
        raise _RowError("Branch code and room code are both required", d.id)
    if b_code not in visible_branches:
        raise _RowError(f"Unknown branch code '{b_code}'", d.id)
    room = rooms.get((b_code, r_code))
    if room is None or not scope.sees_room(room.id, room.branch_id):
        raise _RowError(f"Branch {b_code} has no room with code '{r_code}'", d.id)
    type_change: TypeChange | None = None
    raw_type = values.get("type", "")
    if raw_type:
        new_type = _norm_type(raw_type)
        if new_type is None:
            raise _RowError(f"Unknown type '{raw_type}'. Use one of: {', '.join(sorted(DEVICE_TYPES))}", d.id)
        if new_type != d.type:
            type_change = TypeChange.model_validate({"from_type": d.type, "to_type": new_type})
    notes: str | None = None
    notes_change = False
    if "notes" in values:  # the column is there: its value (even empty) is the new note
        if len(values["notes"]) > MAX_NOTES:
            raise _RowError(f"Notes are longer than {MAX_NOTES} characters", d.id)
        notes = values["notes"] or None
        notes_change = (d.notes or None) != notes
    return _Plan(d, room, d.room_id != room.id, type_change, notes_change, notes)


@router.post("/import-layout", response_model=ImportLayoutOut)
def import_layout(
    body: ImportLayoutIn, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep
) -> ImportLayoutOut:
    header, raw_rows = _parse_csv(body.csv)
    col = {name: i for i, name in enumerate(header)}
    devices = _visible_approved(db, scope)
    by_host: dict[str, list[Device]] = {}
    for d in devices:
        by_host.setdefault(d.hostname.strip().lower(), []).append(d)
    rooms = _rooms_by_code(db)
    visible_branches = _visible_branch_codes(db, scope)

    out: list[ImportRowOut] = []
    seen: dict[str, int] = {}
    planned: list[_Plan] = []

    for line, cells in raw_rows:
        # Spreadsheets sometimes add empty cells at the end of a row.
        if len(cells) > len(header) and not any(c.strip() for c in cells[len(header) :]):
            cells = cells[: len(header)]
        hi = col["hostname"]
        hostname = csv_unescape(cells[hi].strip()) if hi < len(cells) else ""
        try:
            if len(cells) != len(header):
                raise _RowError(f"Expected {len(header)} columns, found {len(cells)}")
            values = {name: csv_unescape(cells[i].strip()) for name, i in col.items()}
            if not hostname:
                raise _RowError("Hostname is empty")
            key = hostname.lower()
            if key in seen:
                raise _RowError(f"This hostname is already on line {seen[key]}")
            seen[key] = line
            matches = by_host.get(key, [])
            if not matches:
                raise _RowError("No approved device has this hostname")
            if len(matches) > 1:
                raise _RowError(f"{len(matches)} devices have this hostname; move them one by one instead")
            d = matches[0]
            plan = _plan_row(d, values, rooms, visible_branches, scope)
        except _RowError as e:
            out.append(ImportRowOut(line=line, hostname=hostname, device_id=e.device_id, action="error", error=e.msg))
            continue
        action: Literal["move", "update", "no_change"] = (
            "move" if plan.moving else ("update" if plan.type_change or plan.notes_change else "no_change")
        )
        out.append(
            ImportRowOut(
                line=line,
                hostname=d.hostname,
                device_id=d.id,
                action=action,
                from_label=room_label(d.room) if plan.moving else None,
                to_label=room_label(plan.room),
                type_change=plan.type_change,
                notes_change=plan.notes_change,
            )
        )
        if action != "no_change":
            planned.append(plan)

    applied = False
    if not body.dry_run:
        changes = []
        for p in planned:
            d = p.device
            entry: dict[str, Any] = {"id": d.id, "hostname": d.hostname}
            if p.moving:
                entry.update(from_room_id=d.room_id, to_room_id=p.room.id)
                d.room_id = p.room.id
            if p.type_change is not None:
                entry.update(from_type=d.type, to_type=p.type_change.to_type)
                d.type = p.type_change.to_type
            if p.notes_change:
                entry["notes_changed"] = True
                d.notes = p.notes
            changes.append(entry)
        audit.record(
            db,
            request,
            user,
            "device.import_layout",
            "device",
            None,
            {"rows": len(out), "errors": sum(1 for r in out if r.action == "error"), "changes": changes},
            commit=False,
        )
        db.commit()
        applied = True
    return ImportLayoutOut(rows=out, applied=applied)


@router.get("/export-layout")
def export_layout(request: Request, db: DbDep, scope: ScopeDep, user: ManageDep) -> Response:
    devices = _visible_approved(db, scope)

    def sort_key(d: Device) -> tuple[int, str, str, str]:
        if d.room is None:
            return (1, "", "", d.hostname.lower())
        return (0, d.room.branch.code, d.room.code, d.hostname.lower())

    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(EXPORT_COLUMNS)
    for d in sorted(devices, key=sort_key):
        row = [
            d.hostname,
            d.room.branch.code if d.room else "",
            d.room.code if d.room else "",
            d.type,
            d.primary_ip or "",
            d.notes or "",
        ]
        w.writerow([csv_safe(v) for v in row])
    audit.record(db, request, user, "device.export_layout", "device", None, {"devices": len(devices)})
    filename = f"orbit-layout-{date.today().isoformat()}.csv"
    # BOM so Excel opens the file as UTF-8.
    return Response(
        content="﻿" + buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
