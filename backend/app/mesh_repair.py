"""The "Repair remote control" button (T7): an admin asks a PC to reinstall its MeshCentral agent, and the PC's own
Orbit updater does it.

Remote control is the broken part, so MeshCentral can't carry the repair. The Orbit updater (the SYSTEM task
"\\Orbit\\Orbit Agent Update", every 15 minutes) already checks in with Orbit over TLS pinned to the Orbit root CA and
with its update identity (routers/agent_updates.py). So: no new inbound port, and no new trust.
1. At every check-in the updater declares what it can do (`caps`, e.g. "mesh_repair") and the MeshCentral node id in
   the PC's registry (`mesh_node`). Both are kept on AgentUpdateStatus (check_in). That node id is the only one that
   re-links remote control by itself (device_identity.auto_relink): it comes with the PC's own identity.
2. POST /api/devices/{id}/remote-link/repair (devices.manage + remote.control, "confirm it's you", audited, rate
   limited) stores a request here (app setting "mesh_repair:<device id>"); only for PCs whose updater declared
   "mesh_repair". "Replace anyway" (replace_unknown) is the admin's explicit choice for a MeshCentral agent whose
   settings file can't be read.
3. The PC's next check-in gets "mesh_repair": {id, version, release_url, release_signature_url, package_url, package,
   replace_unknown} and the request becomes "sent". A Trading PC gets it only after the market closes.
4. The updater checks release.json with its signature (the offline update key, exactly like an update's manifest). A
   release that names its MeshCentral agent (installer.meshagent: path, size, SHA-256; New-OrbitRelease.ps1 adds it)
   is repaired with that one program, served alone (`package` "exe"). Older releases fall back to the installer zip
   (`package` "zip"): the updater checks its size and SHA-256 and takes the one agent/installer/bin/meshagent*.exe
   out of it. It never takes a release older than its own agent, and it refuses to replace another server's agent
   (or one it can't identify, unless the admin chose "Replace anyway"). Then "-fullinstall", and a report.
5. POST /api/agent/mesh-repair: done / failed / refused, with the new node id. Accepted only while the request is open.
   The new node is linked as soon as MeshCentral lists it (the same identity-bound path), even when the old node is
   still known but offline; a done record is finalised once linked, or after 24 hours.
Nothing unsigned is run. The installer zip also holds the Zabbix key, so files go only to the device's own updater
while it has an open request for exactly that version.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import agent_installer as ai
from .agent_updates import parse_version
from .config import Settings
from .models import AgentUpdateStatus, AppSetting, Device
from .schemas import MeshRepairOut
from .timeutil import as_utc, iso, parse_ts, utcnow

KEY_PREFIX = "mesh_repair:"
OPEN = ("requested", "sent")
DONE = ("done", "failed", "refused")
SEND_FOR = timedelta(hours=24)  # an open request expires after this
REPEAT_AFTER = timedelta(minutes=30)  # a new request for the same device while one is open: only after this
LINK_FOR = timedelta(hours=24)  # a done repair links its new node (even over a known one) this long
USER_LIMIT = (10, 3600.0)  # repair requests per user and hour
FILE_LIMIT = (12, 3600.0)  # repair file downloads per device and hour (three files per try), after authentication
REPORT_LIMIT = (10, 3600.0)
FILE_TYPES = {
    "release.json": "application/json",
    "release.sig": "application/json",
    "meshagent.exe": "application/octet-stream",
    "installer.zip": "application/zip",
}
MAX_DETAIL = 300
MAX_MESHAGENT_BYTES = 50 * 1024 * 1024
MAX_CAPS = 128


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


def waits_for_close(db: Session, device: Device, now: datetime | None = None) -> str | None:
    """The close time ("15:30") while the market is open and this is a Trading PC (the market-hours rules of power and
    Windows updates: power.on_trading_network), else None. A repair never runs on a Trading PC in market hours."""
    from . import windows_updates as wu
    from .net_purpose import load_index
    from .power import on_trading_network

    market = wu.open_now(wu.market_sessions(db), now or utcnow())
    if market is None or not on_trading_network(device, load_index(db)):
        return None
    return market[1]


def repair_out(
    db: Session, device: Device, rec: dict[str, Any] | None, now: datetime | None = None
) -> MeshRepairOut | None:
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
        replace_unknown=bool(rec.get("replace_unknown")),
        waits_for_close=waits_for_close(db, device, now) if status == "requested" else None,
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


def pick_installer(db: Session, settings: Settings, min_version: str | None) -> ai.InstallerFile | None:
    """A signed Windows installer at least as new as the PC's agent (the updater refuses older ones): the one new
    installs get when it fits, else the newest that does."""
    floor = parse_version(min_version) or (0, 0, 0)

    def fits(f: ai.InstallerFile | None) -> bool:
        return f is not None and f.has_release and (parse_version(f.version) or (0, 0, 0)) >= floor

    choice = ai.chosen(db, settings).file
    if fits(choice):
        return choice
    return next((f for f in ai.list_installers(ai.installer_dirs(settings)) if fits(f)), None)


def request(
    db: Session, device: Device, username: str, installer: ai.InstallerFile, replace_unknown: bool = False
) -> dict[str, Any]:
    """Store a new request (replaces the last one). The caller audits and commits."""
    rec = {
        "id": secrets.token_hex(8),
        "status": "requested",
        "version": installer.version,
        "replace_unknown": bool(replace_unknown),
        "requested_at": iso(utcnow()),
        "requested_by": username[:64],
        "sent_at": None,
        "finished_at": None,
        "detail": None,
    }
    _put(db, device.id, rec, username)
    return rec


# ---- the signed release: its MeshCentral agent alone, else the installer zip ----------------------------------------


def _installer(settings: Settings, version: str) -> ai.InstallerFile | None:
    f = ai.by_version(ai.installer_dirs(settings), version)
    return f if f is not None and f.has_release else None


def meshagent_entry(f: ai.InstallerFile) -> dict[str, Any] | None:
    """release.json's installer.meshagent {path, size, sha256} (releases built after T7), else None. The signature is
    the PC's to check; this only decides which file is offered."""
    try:
        doc = json.loads(Path(str(f.release_json)).read_bytes().decode("utf-8-sig"))
        entry = doc["installer"]["meshagent"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(entry, dict):
        return None
    path, size, sha = entry.get("path"), entry.get("size"), str(entry.get("sha256") or "").lower()
    if not isinstance(path, str) or not isinstance(size, int) or not 0 < size <= MAX_MESHAGENT_BYTES or len(sha) != 64:
        return None
    return {"path": path, "size": size, "sha256": sha}


def file_urls(version: str, package: str) -> dict[str, str]:
    base = f"/api/agent/mesh-repair/files/{version}"
    return {
        "release_url": f"{base}/release.json",
        "release_signature_url": f"{base}/release.sig",
        "package_url": f"{base}/{'meshagent.exe' if package == 'exe' else 'installer.zip'}",
    }


def repair_file(settings: Settings, rec: dict[str, Any], name: str) -> Path | bytes | None:
    """One file of the request's signed release: release.json / .sig, the MeshCentral agent alone (when the release
    names it: read from the zip and checked against release.json), or the whole zip (only for releases that don't)."""
    f = _installer(settings, str(rec.get("version") or ""))
    if f is None:
        return None
    if name == "release.json":
        return f.release_json
    if name == "release.sig":
        return f.release_sig
    entry = meshagent_entry(f)
    if name == "installer.zip":
        return f.path if entry is None else None
    if name != "meshagent.exe" or entry is None:
        return None
    try:
        with zipfile.ZipFile(f.path) as z:
            info = z.getinfo(entry["path"])
            if info.file_size != entry["size"]:
                return None
            data = z.read(info)
    except (OSError, KeyError, zipfile.BadZipFile):
        return None
    return data if hashlib.sha256(data).hexdigest() == entry["sha256"] else None


# ---- the updater's check-in and result -------------------------------------------------------------------------------


def check_in(
    db: Session,
    device: Device,
    row: AgentUpdateStatus,
    caps: set[str],
    mesh_node: str | None,
    settings: Settings,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """What one update check (with the PC's identity) brings: its capabilities and the MeshCentral node id it vouches
    for (and a re-link to it when the rules allow, device_identity.auto_relink), and the repair to carry out, if any.
    The caller commits."""
    from .device_identity import auto_relink
    from .remote_link import REPAIR_CAP

    now = now or utcnow()
    row.caps = ",".join(sorted(caps))[:MAX_CAPS] or None
    if mesh_node:
        row.mesh_node_id, row.mesh_node_at = mesh_node, now
        if device.mesh_node_id and device.mesh_node_id != mesh_node and device.state != "retired":
            auto_relink(db, device, mesh_node, "the PC's updater at its check-in", copied=copied(device))
    if REPAIR_CAP not in caps:
        return None
    return offer(db, device, settings, now)


def copied(device: Device) -> bool:
    """The PC says it is a copy of another PC's disk image and its identity is not renewed yet."""
    hw = device.hardware if isinstance(device.hardware, dict) else {}
    return bool(hw.get("copied_from")) and not hw.get("identity_renewed")


def offer(db: Session, device: Device, settings: Settings, now: datetime | None = None) -> dict[str, Any] | None:
    """The check-in's "mesh_repair" for this device (marks the request sent), or None. A Trading PC waits for the
    market to close. The caller commits."""
    now = now or utcnow()
    rec = open_request(db, device.id, now)
    if rec is None or waits_for_close(db, device, now) is not None:
        return None
    f = _installer(settings, str(rec.get("version") or ""))
    if f is None:
        return None
    package = "exe" if meshagent_entry(f) is not None else "zip"
    if rec.get("status") == "requested":
        rec["status"], rec["sent_at"] = "sent", iso(now)
        _put(db, device.id, rec, "orbit-agent")
    return {
        "id": rec["id"],
        "version": rec["version"],
        "package": package,
        "replace_unknown": bool(rec.get("replace_unknown")),
        **file_urls(str(rec["version"]), package),
    }


def report(
    db: Session,
    device: Device,
    rid: str,
    status: str,
    detail: str | None,
    node_id: str | None = None,
    now: datetime | None = None,
) -> bool:
    """The PC's result for request `rid`, accepted only while that request is open (a late or repeated result is
    ignored: False). node_id: the new MeshCentral agent's id after a repair. The caller commits."""
    now = now or utcnow()
    rec = open_request(db, device.id, now)
    if rec is None or rec.get("id") != rid:
        return False
    rec["status"] = status
    rec["finished_at"] = iso(now)
    rec["detail"] = (detail or "").strip()[:MAX_DETAIL] or None
    rec["node_id"] = node_id if status == "done" else None
    if not rec.get("sent_at"):
        rec["sent_at"] = iso(now)
    _put(db, device.id, rec, "orbit-agent")
    return True


def repaired_node(db: Session, device: Device, now: datetime | None = None) -> str | None:
    """The node id of this device's repair that finished "done" within LINK_FOR and is not linked yet."""
    rec = get(db, device.id)
    if not rec or rec.get("status") != "done" or not rec.get("node_id"):
        return None
    done = parse_ts(str(rec.get("finished_at") or ""))
    if done is None or (now or utcnow()) - as_utc(done) > LINK_FOR:
        return None
    return str(rec["node_id"])


def finalise(db: Session, now: datetime | None = None) -> int:
    """Done repairs stop being looked at: once their node is linked, or after LINK_FOR. Returns how many changed."""
    now = now or utcnow()
    changed = 0
    for device_id, rec in all_requests(db).items():
        node = rec.get("node_id")
        if rec.get("status") != "done" or not node:
            continue
        d = db.get(Device, device_id)
        done = parse_ts(str(rec.get("finished_at") or ""))
        if d is None or d.mesh_node_id == node or done is None or now - as_utc(done) > LINK_FOR:
            rec["node_id"] = None
            rec["linked"] = d is not None and d.mesh_node_id == node
            _put(db, device_id, rec, "orbit")
            changed += 1
    return changed


def all_requests(db: Session) -> dict[int, dict[str, Any]]:
    """Every stored repair, by device id (one small row per device that was ever repaired)."""
    out: dict[int, dict[str, Any]] = {}
    for row in db.scalars(select(AppSetting).where(AppSetting.key.like(f"{KEY_PREFIX}%"))):
        try:
            out[int(row.key[len(KEY_PREFIX) :])] = dict(row.value)
        except (TypeError, ValueError):
            continue
    return out
