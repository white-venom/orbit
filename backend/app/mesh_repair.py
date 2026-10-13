"""The "Repair remote control" button (T7): an admin asks a PC to reinstall its MeshCentral agent, and the PC's own
Orbit updater does it.

Remote control is the broken part, so MeshCentral can't carry the repair. The Orbit updater (the SYSTEM task
"\\Orbit\\Orbit Agent Update", every 15 minutes) already checks in with Orbit over TLS pinned to the Orbit root CA and
with its update identity (routers/agent_updates.py). So: no new inbound port, and no new trust.
1. POST /api/devices/{id}/remote-link/repair (devices.manage + remote.control, "confirm it's you", audited, rate
   limited) stores a request here (app setting "mesh_repair:<device id>").
2. The PC's next update check gets "mesh_repair": {id, version, release_url, release_signature_url, package_url}
   (updaters of agent 0.3.3+; older ones ignore the field). The request is then "sent".
3. The updater downloads the signed release of an Orbit agent installer (release.json + release.sig, signed with the
   offline update key exactly like every update package; release.json holds the zip's SHA-256 and size) and the zip,
   checks all of it, takes the one agent/installer/bin/meshagent*.exe out of it (the MeshCentral agent made for
   Orbit's device group: mesh.orbit and MeshCentral's certificate pin are inside) and runs it with -fullinstall. A PC
   whose MeshCentral agent belongs to another server refuses (it would remove another tool's agent).
4. It reports done / failed / refused (POST /api/agent/mesh-repair). The new MeshCentral agent connects, MeshCentral
   lists it, and the link follows by itself (device_identity.auto_relink: the old id is unknown to MeshCentral).
Nothing unsigned is run: the same trust as an agent update. The zip also holds the Zabbix key, so it is served only to
the device's own updater (its identity) while that device has an open request, never to anyone else.
"""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import agent_installer as ai
from .config import Settings
from .models import AppSetting, Device
from .schemas import MeshRepairOut
from .timeutil import as_utc, iso, parse_ts, utcnow

KEY_PREFIX = "mesh_repair:"
OPEN = ("requested", "sent")
DONE = ("done", "failed", "refused")
SEND_FOR = timedelta(hours=24)  # an open request expires after this
REPEAT_AFTER = timedelta(minutes=30)  # a new request for the same device while one is open: only after this
USER_LIMIT = (10, 3600.0)  # repair requests per user and hour
FILE_LIMIT = (12, 3600.0)  # repair file downloads per device and hour (three files per try)
REPORT_LIMIT = (10, 3600.0)
FILES = {
    "release.json": "release_json",
    "release.sig": "release_sig",
    "installer.zip": "zip",
}
MAX_DETAIL = 300


def _key(device_id: int) -> str:
    return f"{KEY_PREFIX}{device_id}"


def get(db: Session, device_id: int) -> dict[str, Any] | None:
    row = db.get(AppSetting, _key(device_id))
    value = row.value if row is not None else None
    return dict(value) if isinstance(value, dict) else None


def _put(db: Session, device_id: int, rec: dict[str, Any], by: str) -> None:
    row = db.get(AppSetting, _key(device_id))
    if row is None:
        row = AppSetting(key=_key(device_id))
        db.add(row)
    row.value = rec
    row.updated_by = by[:64]
    row.updated_at = utcnow()
    db.flush()


def _expired(rec: dict[str, Any], now: datetime) -> bool:
    at = parse_ts(str(rec.get("requested_at") or ""))
    return rec.get("status") in OPEN and (at is None or now - as_utc(at) > SEND_FOR)


def repair_out(rec: dict[str, Any] | None, now: datetime | None = None) -> MeshRepairOut | None:
    if not rec or rec.get("status") not in (*OPEN, *DONE):
        return None
    now = now or utcnow()
    requested = parse_ts(str(rec.get("requested_at") or ""))
    if requested is None:
        return None
    status = "expired" if _expired(rec, now) else rec["status"]
    detail = (str(rec.get("detail") or "") or None) if status != "expired" else "The PC did not pick it up in 24 hours"
    return MeshRepairOut(
        status=status,
        requested_at=requested,
        requested_by=str(rec.get("requested_by") or ""),
        sent_at=parse_ts(str(rec.get("sent_at") or "")),
        finished_at=parse_ts(str(rec.get("finished_at") or "")),
        detail=detail,
    )


def open_request(db: Session, device_id: int, now: datetime | None = None) -> dict[str, Any] | None:
    rec = get(db, device_id)
    if rec is None or rec.get("status") not in OPEN or _expired(rec, now or utcnow()):
        return None
    return rec


def too_soon(db: Session, device_id: int, now: datetime | None = None) -> int:
    """Seconds until a new request may be made for this device (0 = now): while one is open, REPEAT_AFTER after it."""
    now = now or utcnow()
    rec = open_request(db, device_id, now)
    if rec is None:
        return 0
    at = parse_ts(str(rec.get("requested_at") or ""))
    if at is None:
        return 0
    left = (as_utc(at) + REPEAT_AFTER - now).total_seconds()
    return max(0, int(left) + 1) if left > 0 else 0


def pick_installer(db: Session, settings: Settings) -> ai.InstallerFile | None:
    """A signed Windows installer zip: the one new installs get when it is signed, else the newest signed one."""
    choice = ai.chosen(db, settings).file
    if choice is not None and choice.has_release:
        return choice
    return next((f for f in ai.list_installers(ai.installer_dirs(settings)) if f.has_release), None)


def request(db: Session, device: Device, username: str, installer: ai.InstallerFile) -> dict[str, Any]:
    """Store a new request (replaces the last one). The caller audits and commits."""
    rec = {
        "id": secrets.token_hex(8),
        "status": "requested",
        "version": installer.version,
        "requested_at": iso(utcnow()),
        "requested_by": username[:64],
        "sent_at": None,
        "finished_at": None,
        "detail": None,
    }
    _put(db, device.id, rec, username)
    return rec


def file_urls(version: str) -> dict[str, str]:
    base = f"/api/agent/mesh-repair/files/{version}"
    return {
        "release_url": f"{base}/release.json",
        "release_signature_url": f"{base}/release.sig",
        "package_url": f"{base}/installer.zip",
    }


def offer(db: Session, device: Device, now: datetime | None = None) -> dict[str, Any] | None:
    """The update check's "mesh_repair" for this device (marks the request sent), or None. The caller commits."""
    now = now or utcnow()
    rec = open_request(db, device.id, now)
    if rec is None:
        return None
    if rec.get("status") == "requested":
        rec["status"], rec["sent_at"] = "sent", iso(now)
        _put(db, device.id, rec, "orbit-agent")
    return {"id": rec["id"], "version": rec["version"], **file_urls(str(rec["version"]))}


def file_for(settings: Settings, rec: dict[str, Any], name: str) -> Path | None:
    """The path of one repair file of the request's installer version, or None."""
    f = ai.by_version(ai.installer_dirs(settings), str(rec.get("version") or ""))
    if f is None or not f.has_release:
        return None
    return {"release_json": f.release_json, "release_sig": f.release_sig, "zip": f.path}[FILES[name]]


def report(
    db: Session,
    device: Device,
    rid: str,
    status: str,
    detail: str | None,
    node_id: str | None = None,
    now: datetime | None = None,
) -> bool:
    """The PC's result for request `rid`. False when it is not this device's last request. node_id: the new
    MeshCentral agent's id after a repair (linked once MeshCentral lists it: device_identity.relink_after_repairs).
    The caller commits."""
    rec = get(db, device.id)
    if rec is None or rec.get("id") != rid:
        return False
    now = now or utcnow()
    rec["status"] = status
    rec["finished_at"] = iso(now)
    rec["detail"] = (detail or "").strip()[:MAX_DETAIL] or None
    rec["node_id"] = node_id if status == "done" else None
    if not rec.get("sent_at"):
        rec["sent_at"] = iso(now)
    _put(db, device.id, rec, "orbit-agent")
    return True


def all_requests(db: Session) -> dict[int, dict[str, Any]]:
    """Every stored repair, by device id (one small row per device that was ever repaired)."""
    out: dict[int, dict[str, Any]] = {}
    for row in db.scalars(select(AppSetting).where(AppSetting.key.like(f"{KEY_PREFIX}%"))):
        try:
            out[int(row.key[len(KEY_PREFIX) :])] = dict(row.value)
        except (TypeError, ValueError):
            continue
    return out
