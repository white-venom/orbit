"""Orbit's file explorer (Remote -> Files): browse, upload, download, rename and delete files on one PC through
MeshCentral's relay (app/mesh/files.py, app/remote_files.py). See docs/api-contract.md "Files".

- POST   /devices/{id}/files/sessions                      open a file session (remote.control, guard rails, step-up)
- DELETE /devices/{id}/files/sessions/{sid}                close it
- GET    /devices/{id}/files/sessions/{sid}/list?path=     a folder ("" = the drives on Windows, "/" on Linux)
- POST   /devices/{id}/files/sessions/{sid}/folders        {path, name}             new folder
- POST   /devices/{id}/files/sessions/{sid}/rename         {path, name, new_name}
- POST   /devices/{id}/files/sessions/{sid}/delete         {path, names, recursive}
- POST   /devices/{id}/files/sessions/{sid}/upload?path=&name=&overwrite=&batch=   the file as application/octet-stream
- GET    /devices/{id}/files/sessions/{sid}/download?path=  the file, streamed
- GET    /devices/{id}/files/sessions/{sid}/status          {busy, seconds_left}: one transfer at a time per tunnel
- POST   /devices/{id}/files/sessions/{sid}/zips            {path, names}  count a pick for "Download as .zip"
- GET    /devices/{id}/files/sessions/{sid}/zips/{zid}      its progress
- GET    /devices/{id}/files/sessions/{sid}/zips/{zid}/download   the .zip, streamed while the files are read
- DELETE /devices/{id}/files/sessions/{sid}/zips/{zid}      cancel it
- POST   /devices/{id}/files/sessions/{sid}/folder-uploads/check   {path, folders, files}  what is already there
- POST   /devices/{id}/files/sessions/{sid}/folder-uploads         {..., mode}  make the folders, start the batch
- POST   /devices/{id}/files/sessions/{sid}/folder-uploads/{uid}/finish   {cancelled}  its one audit entry

Opening checks everything a remote session checks (remote.control, device visible, approved, manage scope, "Confirm
it's you") and uses the device's consent mode. Every later call checks the right and the scope again (no new
step-up: the session is the confirmation, like a remote link) and that the session is the caller's own. Every write
and every download is audited with its path (and size); a .zip and a folder upload get one entry each with the file
count and the total size (the files of a folder upload also get their own upload entries).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from starlette.requests import ClientDisconnect

from .. import remote_folders as rfold
from ..audit import client_ip
from ..control import _check_permission, _refusal, record_control, require_device_control
from ..deps import DbDep, ScopeDep, UserDep
from ..errors import ApiError, not_found
from ..linux import is_linux
from ..mesh import Consent, MeshApi, MeshError, MeshUnavailableError, MeshUnknownNodeError
from ..mesh.files import FilesError, RemoteFileEntry
from ..models import AuditLog, Device, User
from ..remote import (
    COPY_NOTICE_TYPES,
    consent_for,
    files_consent,
    files_setting,
    guest_name,
    mesh_link,
    session_minutes,
)
from ..remote_files import (
    IDLE_MINUTES,
    MAX_UPLOAD_BYTES,
    FilesSession,
    FilesSessions,
    OsKind,
    PathError,
    SessionGoneError,
    SessionNotYoursError,
    TooManySessionsError,
    base_name,
    build_places,
    check_name,
    content_disposition,
    find,
    is_top,
    join,
    normalize,
    parent,
    root_of,
    same_name,
    sessions_for,
    signed_in_users,
    sort_entries,
    to_agent,
)
from ..remote_link import unknown_node_message
from ..scope import Scope
from ..timeutil import Ts, iso, utcnow

log = logging.getLogger("orbit.files")
router = APIRouter(tags=["files"])

PERMISSION = "remote.control"
DELETE_TIMEOUT = 300.0  # seconds: a big folder takes a while to delete before the PC lists the folder again
WRITE_PIECE = 256 * 1024  # bytes handed to the tunnel at a time
ENDED_TEXT = "This file session has ended (closed, unused for a while, or its time ran out). Reconnect to go on."

# FilesError code -> (HTTP status, API code)
ERRORS: dict[str, tuple[int, str]] = {
    "offline": (409, "device_offline"),
    "consent_denied": (409, "consent_denied"),
    "ended": (410, "files_session_ended"),
    "not_found": (404, "path_not_found"),
    "access_denied": (409, "windows_refused"),
    "busy": (409, "transfer_busy"),
    "timeout": (504, "pc_timeout"),
    "failed": (502, "transfer_failed"),
    "too_large": (413, "too_large"),
}


# ---- models -----------------------------------------------------------------------------------------------------


class FileEntryOut(BaseModel):
    name: str
    kind: Literal["drive", "folder", "file"]
    path: str  # the entry's own path (open it, download it)
    size: int | None  # bytes (drives: total size)
    modified: Ts | None
    free: int | None  # drives: free bytes
    drive_type: str | None


class ListingOut(BaseModel):
    path: str
    parent: str | None  # None at the top
    entries: list[FileEntryOut]
    as_of: Ts


class PlaceFolderOut(BaseModel):
    label: str  # Desktop | Documents | Downloads
    path: str


class PlaceGroupOut(BaseModel):
    user: str
    signed_in: bool  # signed in now (an open session) or only recently
    home: str
    folders: list[PlaceFolderOut]


class FilesSessionOut(BaseModel):
    session_id: str
    device_id: int
    hostname: str
    os: Literal["windows", "linux"]
    root: str  # "" (the drives) on Windows, "/" on Linux
    consent: Consent
    opened_at: Ts
    expires_at: Ts  # MeshCentral ends the session then
    idle_minutes: int  # closed after this long without use
    max_upload_bytes: int
    max_folder_files: int  # files in one .zip or one folder upload
    max_folder_bytes: int  # bytes in one .zip or one folder upload
    drives: list[FileEntryOut]  # Windows: the drives (left pane); Linux: empty
    places: list[PlaceGroupOut]  # quick folders of the people who use the PC


class FolderIn(BaseModel):
    path: str = Field(max_length=1024)
    name: str = Field(max_length=300)


class RenameIn(BaseModel):
    path: str = Field(max_length=1024)
    name: str = Field(max_length=300)
    new_name: str = Field(max_length=300)


class DeleteIn(BaseModel):
    path: str = Field(max_length=1024)
    names: list[str] = Field(min_length=1, max_length=500)
    # Folders are deleted with everything in them only when this is true (the dashboard asks first).
    recursive: bool = False


class DeleteOut(BaseModel):
    deleted: list[str]
    failed: list[str]  # still there afterwards: open in a program, or Windows refused
    missing: list[str]  # were not in the folder any more


class ZipIn(BaseModel):
    path: str = Field(max_length=1024)  # the folder the pick was made in
    names: list[str] = Field(min_length=1, max_length=500)


class ZipJobOut(BaseModel):
    zip_id: str
    name: str  # the .zip's file name
    state: Literal["ready", "running", "done", "failed", "cancelled"]
    files: int  # files counted
    folders: int
    bytes: int  # their size
    files_done: int  # read so far (in the .zip, or skipped)
    bytes_done: int
    skipped: int  # files and folders left out (listed in _skipped.txt)
    error: str | None  # why it failed or stopped
    seconds_left: int  # until the file session ends (a big .zip started late may not finish)


class FilesStatusOut(BaseModel):
    busy: bool  # a transfer uses the PC's tunnel now (one at a time)
    seconds_left: int  # until the file session ends


RelPath = Annotated[str, Field(min_length=1, max_length=1024)]


class TreeFileIn(BaseModel):
    path: RelPath  # relative, with "/" ("Reports/2026/q2.pdf")
    size: int = Field(ge=0)


class FolderTreeIn(BaseModel):
    path: str = Field(max_length=1024)  # the folder the tree goes into
    folders: list[RelPath] = Field(default_factory=list, max_length=rfold.MAX_FOLDERS)  # empty ones too
    # More than the limit is accepted here so that the answer can say the limit in plain words.
    files: list[TreeFileIn] = Field(default_factory=list, max_length=4 * rfold.MAX_FOLDER_FILES)


class FolderCheckOut(BaseModel):
    files: int
    bytes: int
    new_folders: int  # folders Orbit will make
    existing: list[str]  # files already there (their relative paths, as sent)
    blocked: list[str]  # a file where a folder goes, or the other way round
    seconds_left: int  # until the file session ends


class FolderUploadIn(FolderTreeIn):
    mode: Literal["replace", "skip"] = "skip"  # files already there: replace them all, or leave them


class FolderUploadOut(BaseModel):
    upload_id: str  # the batch: each file goes to /upload with batch=<this>
    files: int
    folders_created: int
    skip: list[str]  # files to leave out (already there and mode "skip")
    seconds_left: int  # until the file session ends


class FolderFinishIn(BaseModel):
    cancelled: bool = False


class FolderSummaryOut(BaseModel):
    files: int
    uploaded: int
    skipped: int
    failed: int
    bytes: int


# ---- helpers ----------------------------------------------------------------------------------------------------


def _mesh(request: Request) -> MeshApi:
    return request.app.state.mesh  # type: ignore[no-any-return]


def _registry(request: Request) -> FilesSessions:
    return sessions_for(request.app)


def _os_of(d: Device) -> OsKind:
    return "linux" if is_linux(d) else "windows"


def _bad(exc: PathError) -> ApiError:
    return ApiError(422, "validation_error", str(exc))


def _api_error(exc: FilesError) -> ApiError:
    status, code = ERRORS.get(exc.code, (502, "mesh_error"))
    return ApiError(status, code, str(exc))


def _entry_out(os_kind: OsKind, folder: str, e: RemoteFileEntry) -> FileEntryOut:
    return FileEntryOut(
        name=e.name,
        kind=e.kind,
        path=join(os_kind, folder, e.name),
        size=e.size,
        modified=e.modified,
        free=e.free,
        drive_type=e.drive_type,
    )


def _use(
    device_id: int, session_id: str, request: Request, db: Any, user: User, scope: Scope, action: str
) -> tuple[FilesSession, Device]:
    """The caller's own live session for this device, after the right and scope checks (no step-up)."""
    _check_permission(db, request, user, PERMISSION, action, [device_id])
    device = db.get(Device, device_id)
    refused = _refusal(device, scope, action)
    if refused is not None or device is None:
        reason, error = refused or ("not_found", not_found("Device"))
        record_control(
            db, request, user, action, device if reason != "not_found" else None, "refused", reason, device_id=device_id
        )
        raise error
    try:
        s = _registry(request).get(session_id, user.id, device_id)
    except SessionNotYoursError as exc:
        raise ApiError(404, "not_found", "File session not found") from exc
    except SessionGoneError as exc:
        raise ApiError(410, "files_session_ended", ENDED_TEXT) from exc
    s.touch()
    return s, device


def _ls(request: Request, s: FilesSession, path: str, timeout: float | None = None) -> list[RemoteFileEntry]:
    """The folder's entries; 404 when it is missing or the PC may not read it, 410 when the session ended."""
    try:
        entries = s.channel.ls(to_agent(s.os_kind, path), timeout=timeout)
    except FilesError as exc:
        if exc.code == "ended":
            _registry(request).remove(s.id)
        raise _api_error(exc) from exc
    if entries is None:
        where = path or "This PC"
        raise ApiError(404, "path_not_found", f"Folder not found, or the PC may not open it: {where}")
    return entries


def _channel_call(request: Request, s: FilesSession, fn: Any, *args: Any) -> Any:
    try:
        return fn(*args)
    except FilesError as exc:
        if exc.code == "ended":
            _registry(request).remove(s.id)
        raise _api_error(exc) from exc


def _writable_folder(s: FilesSession, path: str) -> str:
    try:
        folder = normalize(s.os_kind, path)
    except PathError as exc:
        raise _bad(exc) from exc
    if s.os_kind == "windows" and is_top(s.os_kind, folder):
        raise ApiError(422, "validation_error", "Open a drive or a folder first")
    return folder


def _audit(
    db: Any, request: Request, user: User, action: str, d: Device, result: str, reason: str | None = None, **detail: Any
) -> None:
    record_control(db, request, user, action, d, result, reason, detail=detail)  # type: ignore[arg-type]


COPY_NOTICE_EVERY = 120.0  # seconds: at most one message box per file session in this time (a pick of 20 files)
COPY_NOTICE_MINUTES = 1  # the box closes by itself after this long
COPY_NOTICE_EXPIRES = timedelta(minutes=5)  # a notice the PC can't show soon is pointless


def _copy_notice(db: Any, request: Request, user: User, d: Device, s: FilesSession, what: str) -> None:
    """Request 99: when Settings -> Remote "File access" says so, a message on the PC that IT copied a file off it
    ("Orbit message from <name>: copied q2.pdf from this PC"), as a one-PC message job (app/messages.py, msg.exe).
    PCs and RDP-connected PCs with Windows only (on a server every signed-in user would get the box); at most one per
    COPY_NOTICE_EVERY per file session. Audited as files.copy_notice. Never stops the download."""
    if not files_setting(db)["copy_notice"] or d.type not in COPY_NOTICE_TYPES or s.os_kind != "windows":
        return
    now = time.monotonic()
    if s.copy_notice_at and now - s.copy_notice_at < COPY_NOTICE_EVERY:
        return
    s.copy_notice_at = now
    try:
        from .. import messages
        from ..jobs import create_job

        text = messages.shown_text(messages.check_text(f"copied {what[:120]} from this PC"), user)
        job = create_job(
            db,
            kind=messages.KIND,
            title=f"Copy notice on {d.hostname}",
            devices=[d],
            user=user,
            params=messages.job_params(text, COPY_NOTICE_MINUTES, [], []),
            expires_in=COPY_NOTICE_EXPIRES,
            commit=False,
        )
        record_control(db, request, user, "files.copy_notice", d, "ok", detail={"what": what, "job_id": job.id})
    except Exception:  # the copy itself must go on
        db.rollback()
        log.warning("copy notice for %s not sent", d.hostname, exc_info=True)


# ---- open / close -------------------------------------------------------------------------------------------------


@router.post("/devices/{device_id}/files/sessions", response_model=FilesSessionOut, status_code=201)
def open_session(device_id: int, request: Request, db: DbDep, user: UserDep, scope: ScopeDep) -> FilesSessionOut:
    target = require_device_control(PERMISSION, "files.open")(device_id, request, db, user, scope)
    d = target.device
    link = mesh_link(db, d)
    if not link.linked or not d.mesh_node_id:
        record_control(db, request, user, "files.open", d, "refused", "no_mesh_link")
        raise ApiError(409, "no_mesh_link", link.reason or "This device has no remote-control link")
    if link.online is False:
        record_control(db, request, user, "files.open", d, "refused", "offline")
        raise ApiError(409, "device_offline", link.reason or "The device is off")
    registry = _registry(request)
    try:
        registry.room_for(user.id)
    except TooManySessionsError as exc:
        raise ApiError(
            429, "too_many_sessions", "Too many file sessions are open on Orbit right now: try again in a few minutes"
        ) from exc
    os_kind = _os_of(d)
    # Request 99: Settings -> Remote "File access" may make this user ask the person at the PC first (Allow / Deny,
    # denied by MeshCentral when nobody answers in 60 s) or show a notice; the answer is the outcome of this entry.
    consent, rule = files_consent(db, d, user, consent_for(db, d))
    minutes = session_minutes(db)
    users = signed_in_users(db, d)
    detail: dict[str, Any] = {"consent": consent, "minutes": minutes, **rule}
    channel = None
    try:
        channel = _mesh(request).open_files(
            d.mesh_node_id,
            consent=consent,
            minutes=minutes,
            guest_name=guest_name(user),
            linux=os_kind == "linux",
            users=[u for u, _ in users],
        )
        # The first listing also waits for the person at the PC to click Allow (consent "prompt").
        top = channel.ls(to_agent(os_kind, root_of(os_kind)))
        if top is None:
            raise FilesError("failed", "The PC did not list its drives")
        places = build_places(channel, os_kind, users)
    except FilesError as exc:
        if channel is not None:
            channel.close()
        if exc.code == "consent_denied":
            # The person at the PC clicked Deny, or nobody answered in time: the PC said no, Orbit refused nothing.
            detail["answer"] = "denied or no answer"
            record_control(db, request, user, "files.open", d, "refused", "consent_denied", detail=detail)
        else:
            record_control(db, request, user, "files.open", d, "failed", exc.code, detail=detail)
        raise _api_error(exc) from exc
    except MeshUnavailableError as exc:
        if channel is not None:
            channel.close()
        record_control(db, request, user, "files.open", d, "failed", str(exc)[:200], detail=detail)
        raise ApiError(503, "mesh_unavailable", str(exc)) from exc
    except MeshError as exc:
        if channel is not None:
            channel.close()
        # "Invalid node id": the device's own reason and fix (app/remote_link.py), never MeshCentral's words.
        unknown = isinstance(exc, MeshUnknownNodeError)
        why = "unknown_node" if unknown else str(exc)[:200]
        record_control(db, request, user, "files.open", d, "failed", why, detail=detail)
        raise ApiError(502, "mesh_error", unknown_node_message(db, d) if unknown else str(exc)) from exc
    now = utcnow()
    expires_at: datetime = channel.expires_at
    session = FilesSession(
        id=registry.new_id(),
        user_id=user.id,
        device_id=d.id,
        hostname=d.hostname,
        os_kind=os_kind,
        channel=channel,
        consent=consent,
        opened_at=now,
        expires_at=expires_at,
    )
    registry.add(session)
    detail |= {"expires_at": iso(expires_at), "share_id": channel.share_id}
    if consent == "prompt":
        detail["answer"] = "allowed"
    record_control(db, request, user, "files.open", d, "ok", detail=detail)
    root = root_of(os_kind)
    return FilesSessionOut(
        session_id=session.id,
        device_id=d.id,
        hostname=d.hostname,
        os=os_kind,
        root=root,
        consent=consent,
        opened_at=now,
        expires_at=expires_at,
        idle_minutes=IDLE_MINUTES,
        max_upload_bytes=MAX_UPLOAD_BYTES,
        max_folder_files=rfold.MAX_FOLDER_FILES,
        max_folder_bytes=rfold.MAX_FOLDER_BYTES,
        drives=[_entry_out(os_kind, root, e) for e in sort_entries(top) if e.kind == "drive"],
        places=[
            PlaceGroupOut(
                user=g.user,
                signed_in=g.signed_in,
                home=g.home,
                folders=[PlaceFolderOut(label=label, path=p) for label, p in g.folders],
            )
            for g in places
        ],
    )


@router.delete("/devices/{device_id}/files/sessions/{session_id}", status_code=204)
def close_session(device_id: int, session_id: str, request: Request, user: UserDep) -> Response:
    """Closes the caller's session (and its MeshCentral share). An unknown or ended session is not an error."""
    registry = _registry(request)
    try:
        registry.get(session_id, user.id, device_id)
    except SessionNotYoursError as exc:
        raise ApiError(404, "not_found", "File session not found") from exc
    except SessionGoneError:
        return Response(status_code=204)
    registry.remove(session_id)
    return Response(status_code=204)


# ---- browse -------------------------------------------------------------------------------------------------------


@router.get("/devices/{device_id}/files/sessions/{session_id}/list", response_model=ListingOut)
def list_folder(
    device_id: int,
    session_id: str,
    request: Request,
    db: DbDep,
    user: UserDep,
    scope: ScopeDep,
    path: Annotated[str, Query(max_length=1024)] = "",
) -> ListingOut:
    s, _ = _use(device_id, session_id, request, db, user, scope, "files.list")
    try:
        folder = normalize(s.os_kind, path)
    except PathError as exc:
        raise _bad(exc) from exc
    entries = _ls(request, s, folder)
    return ListingOut(
        path=folder,
        parent=parent(s.os_kind, folder),
        entries=[_entry_out(s.os_kind, folder, e) for e in sort_entries(entries)],
        as_of=utcnow(),
    )


# ---- writes -------------------------------------------------------------------------------------------------------


@router.post("/devices/{device_id}/files/sessions/{session_id}/folders", response_model=FileEntryOut, status_code=201)
def make_folder(
    device_id: int, session_id: str, body: FolderIn, request: Request, db: DbDep, user: UserDep, scope: ScopeDep
) -> FileEntryOut:
    s, d = _use(device_id, session_id, request, db, user, scope, "files.mkdir")
    folder = _writable_folder(s, body.path)
    try:
        name = check_name(s.os_kind, body.name, new=True)
    except PathError as exc:
        raise _bad(exc) from exc
    target = join(s.os_kind, folder, name)
    if find(_ls(request, s, folder), s.os_kind, name) is not None:
        raise ApiError(409, "exists", f'There is already a file or folder named "{name}" here')
    _channel_call(request, s, s.channel.mkdir, to_agent(s.os_kind, target))
    made = find(_ls(request, s, folder), s.os_kind, name)
    if made is None or made.kind != "folder":
        _audit(db, request, user, "files.mkdir", d, "failed", "not_created", path=target)
        raise ApiError(409, "windows_refused", "The PC did not create the folder: Orbit may not write in this folder")
    _audit(db, request, user, "files.mkdir", d, "ok", path=target)
    return _entry_out(s.os_kind, folder, made)


@router.post("/devices/{device_id}/files/sessions/{session_id}/rename", response_model=FileEntryOut)
def rename_item(
    device_id: int, session_id: str, body: RenameIn, request: Request, db: DbDep, user: UserDep, scope: ScopeDep
) -> FileEntryOut:
    s, d = _use(device_id, session_id, request, db, user, scope, "files.rename")
    folder = _writable_folder(s, body.path)
    try:
        old = check_name(s.os_kind, body.name, new=False)
        new = check_name(s.os_kind, body.new_name, new=True)
    except PathError as exc:
        raise _bad(exc) from exc
    entries = _ls(request, s, folder)
    item = find(entries, s.os_kind, old)
    if item is None:
        raise ApiError(404, "path_not_found", f'"{old}" is not in this folder any more')
    if item.name == new:
        return _entry_out(s.os_kind, folder, item)
    clash = find(entries, s.os_kind, new)
    if clash is not None and clash is not item:
        raise ApiError(409, "exists", f'There is already a file or folder named "{new}" here')
    _channel_call(request, s, s.channel.rename, to_agent(s.os_kind, folder), item.name, new)
    after = _ls(request, s, folder)
    renamed = next((e for e in after if e.name == new), None)
    old_left = next((e for e in after if e.name == item.name), None)
    path = join(s.os_kind, folder, item.name)
    if renamed is None or (old_left is not None and not same_name(s.os_kind, item.name, new)):
        _audit(db, request, user, "files.rename", d, "failed", "not_renamed", path=path, new_name=new)
        raise ApiError(
            409, "windows_refused", "The PC did not rename it: it may be open in a program, or Orbit may not change it"
        )
    _audit(db, request, user, "files.rename", d, "ok", path=path, new_name=new)
    return _entry_out(s.os_kind, folder, renamed)


@router.post("/devices/{device_id}/files/sessions/{session_id}/delete", response_model=DeleteOut)
def delete_items(
    device_id: int, session_id: str, body: DeleteIn, request: Request, db: DbDep, user: UserDep, scope: ScopeDep
) -> DeleteOut:
    s, d = _use(device_id, session_id, request, db, user, scope, "files.delete")
    folder = _writable_folder(s, body.path)
    try:
        names = list(dict.fromkeys(check_name(s.os_kind, n, new=False) for n in body.names))
    except PathError as exc:
        raise _bad(exc) from exc
    entries = _ls(request, s, folder)
    targets: list[RemoteFileEntry] = []
    missing: list[str] = []
    for n in names:
        e = find(entries, s.os_kind, n)
        if e is None:
            missing.append(n)
        elif all(t is not e for t in targets):
            targets.append(e)
    if not targets:
        raise ApiError(404, "path_not_found", "None of these items is in this folder any more")
    folders = [t.name for t in targets if t.kind == "folder"]
    files = [t.name for t in targets if t.kind != "folder"]
    if folders and not body.recursive:
        raise ApiError(422, "confirm_recursive", "Deleting a folder deletes everything in it: confirm that to go on")
    agent_folder = to_agent(s.os_kind, folder)
    if files:
        _channel_call(request, s, s.channel.delete, agent_folder, files, False)
    if folders:
        _channel_call(request, s, s.channel.delete, agent_folder, folders, True)
    after = _ls(request, s, folder, timeout=DELETE_TIMEOUT)
    failed = [t.name for t in targets if any(e.name == t.name for e in after)]
    deleted = [t.name for t in targets if t.name not in failed]
    _audit(
        db,
        request,
        user,
        "files.delete",
        d,
        "ok" if not failed else "failed",
        None if not failed else "not_deleted",
        path=folder,
        names=[t.name for t in targets][:50],
        count=len(targets),
        recursive=bool(folders),
        failed=failed[:50],
    )
    return DeleteOut(deleted=deleted, failed=failed, missing=missing)


# ---- upload / download -------------------------------------------------------------------------------------------


@dataclass
class _UploadTarget:
    s: FilesSession
    d: Device
    folder: str
    name: str
    overwrite: bool
    batch: rfold.FolderUpload | None = None  # the folder upload this file belongs to
    item: rfold.TreeFile | None = None


def _upload_prepare(
    device_id: int,
    session_id: str,
    request: Request,
    db: Any,
    user: User,
    scope: Scope,
    path: str,
    name: str,
    overwrite: bool,
    batch: str | None,
    declared: int | None = None,
) -> _UploadTarget:
    s, d = _use(device_id, session_id, request, db, user, scope, "files.upload")
    folder = _writable_folder(s, path)
    try:
        clean = check_name(s.os_kind, name, new=True)
    except PathError as exc:
        raise _bad(exc) from exc
    if batch:
        # A file of a folder upload: what is there was checked when the batch started (no listing per file). Its
        # size must be the one the folder's limits were checked with, and each file goes once.
        up = s.folder_uploads.get(batch)
        if up is None or up.done:
            raise ApiError(409, "upload_over", "This folder upload is over: start it again")
        item = up.file_for(folder, clean)
        if item is None:
            raise ApiError(422, "validation_error", "This file is not part of the folder upload")
        replace = up.overwrite(item)
        if replace is None:
            raise ApiError(409, "file_exists", f'There is already a file named "{clean}" here')
        if declared is None:
            raise ApiError(
                411,
                "length_required",
                "The upload did not say how big the file is (no Content-Length): a file of a folder upload needs it",
            )
        if declared != item.size:
            raise ApiError(
                422,
                "size_changed",
                f'"{item.rel}" changed since the folder was picked (its size is not the same): pick the folder again',
            )
        why = up.take(item)
        if why is not None:
            raise ApiError(409, "already_uploaded", why)
        return _UploadTarget(s, d, folder, item.name, replace, up, item)
    existing = find(_ls(request, s, folder), s.os_kind, clean)
    if existing is not None and existing.kind == "folder":
        raise ApiError(409, "exists", f'There is a folder named "{clean}" here: rename the file or the folder first')
    if existing is not None and not overwrite:
        raise ApiError(409, "file_exists", f'There is already a file named "{clean}" here')
    return _UploadTarget(s, d, folder, existing.name if existing is not None else clean, overwrite)


@router.post("/devices/{device_id}/files/sessions/{session_id}/upload", response_model=FileEntryOut, status_code=201)
async def upload_file(
    device_id: int,
    session_id: str,
    request: Request,
    db: DbDep,
    user: UserDep,
    scope: ScopeDep,
    path: Annotated[str, Query(max_length=1024)],
    name: Annotated[str, Query(max_length=300)],
    overwrite: bool = False,
    batch: Annotated[str | None, Query(max_length=64)] = None,
) -> FileEntryOut:
    """The file is the request body (application/octet-stream), streamed to the PC as it arrives (at most 2 GiB).
    `batch`: a file of a folder upload (POST .../folder-uploads); the batch decides about replacing, the size must
    be the one it was planned with, and each file goes once. Another transfer on the tunnel: 409 transfer_busy and
    nothing is written (not audited: the dashboard tries again when the tunnel is free)."""
    raw_length = request.headers.get("content-length")
    declared = int(raw_length) if raw_length is not None and raw_length.isdigit() else None
    if declared is not None and declared > MAX_UPLOAD_BYTES:
        raise ApiError(413, "too_large", "Files up to 2 GB can be uploaded")
    t = await run_in_threadpool(
        _upload_prepare, device_id, session_id, request, db, user, scope, path, name, overwrite, batch, declared
    )
    s, d, folder, file_name = t.s, t.d, t.folder, t.name
    target = join(s.os_kind, folder, file_name)
    size = declared or 0
    # A file of a folder upload may not be bigger than planned (the folder's limits were checked with it).
    limit = t.item.size if t.item is not None else MAX_UPLOAD_BYTES
    too_big = (
        f'"{t.item.rel}" is bigger than when the folder was picked: pick the folder again'
        if t.item is not None
        else "Files up to 2 GB can be uploaded"
    )
    extra: dict[str, Any] = {"folder_upload": t.batch.id} if t.batch is not None else {}

    def failed(code: str, sent: int, **more: Any) -> None:
        if t.batch is not None and t.item is not None:
            t.batch.file_failed(t.item)
        _audit(db, request, user, "files.upload", d, "failed", code, path=target, size=sent, **more, **extra)

    def dropped() -> None:
        if t.batch is not None and t.item is not None:
            t.batch.release(t.item)

    try:
        up = await run_in_threadpool(s.channel.upload, to_agent(s.os_kind, folder), file_name, size)
    except FilesError as exc:
        if exc.code == "busy":
            dropped()
            raise _api_error(exc) from exc
        failed(exc.code, size, overwrite=t.overwrite)
        raise _api_error(exc) from exc
    except BaseException:
        dropped()
        raise
    s.busy += 1
    sent = 0
    buf = bytearray()
    try:
        try:
            async for chunk in request.stream():
                if not chunk:
                    continue
                sent += len(chunk)
                if sent > limit:
                    raise ApiError(413, "too_large", too_big)
                buf += chunk
                if len(buf) >= WRITE_PIECE:
                    piece = bytes(buf)
                    buf.clear()
                    await run_in_threadpool(up.write, piece)
                    s.touch()
            if buf:
                await run_in_threadpool(up.write, bytes(buf))
            await run_in_threadpool(up.finish)
        except ClientDisconnect as exc:
            await run_in_threadpool(up.cancel)
            dropped()
            _audit(db, request, user, "files.upload", d, "failed", "cancelled", path=target, size=sent, **extra)
            raise ApiError(400, "upload_cancelled", "The upload was cancelled") from exc
        except ApiError:
            await run_in_threadpool(up.cancel)
            failed("too_large", sent)
            raise
        except FilesError as exc:
            await run_in_threadpool(up.cancel)
            if exc.code == "ended":
                _registry(request).remove(s.id)
            failed(exc.code, sent)
            raise _api_error(exc) from exc
    except BaseException:
        dropped()  # whatever stopped it, the file may go again (failed() above already counted a failure)
        raise
    finally:
        s.busy = max(0, s.busy - 1)
        s.touch()
    _audit(db, request, user, "files.upload", d, "ok", path=target, size=sent, overwrite=t.overwrite, **extra)
    if t.batch is not None and t.item is not None:
        # A folder upload sends many files: no listing after each one.
        t.batch.file_done(t.item, sent)
        return _entry_out(s.os_kind, folder, RemoteFileEntry(name=file_name, kind="file", size=sent, modified=utcnow()))
    try:
        after = await run_in_threadpool(_ls, request, s, folder)
        entry = find(after, s.os_kind, file_name)
    except ApiError:
        entry = None
    if entry is None:
        entry = RemoteFileEntry(name=file_name, kind="file", size=sent, modified=utcnow())
    return _entry_out(s.os_kind, folder, entry)


@router.get("/devices/{device_id}/files/sessions/{session_id}/download")
def download_file(
    device_id: int,
    session_id: str,
    request: Request,
    db: DbDep,
    user: UserDep,
    scope: ScopeDep,
    path: Annotated[str, Query(min_length=1, max_length=1024)],
) -> StreamingResponse:
    s, d = _use(device_id, session_id, request, db, user, scope, "files.download")
    try:
        full = normalize(s.os_kind, path)
    except PathError as exc:
        raise _bad(exc) from exc
    folder = parent(s.os_kind, full)
    if folder is None or is_top(s.os_kind, full) or (s.os_kind == "windows" and folder == ""):
        raise ApiError(422, "validation_error", "Pick a file to download")
    name = base_name(s.os_kind, full)
    entry = find(_ls(request, s, folder), s.os_kind, name)
    if entry is None:
        raise ApiError(404, "path_not_found", f'"{name}" is not in this folder any more')
    if entry.kind != "file":
        raise ApiError(422, "validation_error", "A folder downloads as a .zip: use Download as .zip")
    full = join(s.os_kind, folder, entry.name)
    try:
        stream = s.channel.download(to_agent(s.os_kind, full))
    except FilesError as exc:
        if exc.code == "ended":
            _registry(request).remove(s.id)
        if exc.code != "busy":  # busy: nothing was read; the dashboard tries again when the tunnel is free
            _audit(db, request, user, "files.download", d, "failed", exc.code, path=full, size=entry.size)
        raise _api_error(exc) from exc
    _audit(db, request, user, "files.download", d, "ok", path=full, size=entry.size)
    _copy_notice(db, request, user, d, s, entry.name)
    size = entry.size
    factory = request.app.state.sessionmaker
    s.busy += 1  # at once, so the session's status shows the tunnel taken while the browser starts saving

    def free() -> None:
        stream.close()
        s.busy = max(0, s.busy - 1)
        s.touch()

    once = _CleanUpOnce(free)

    def body() -> Iterator[bytes]:
        if not once.start():
            return  # the browser went away before the first block: the tunnel was freed already
        sent = 0
        try:
            for chunk in stream.chunks():
                if size is not None and sent + len(chunk) > size:  # the file grew: send what was announced
                    chunk = chunk[: size - sent]
                sent += len(chunk)
                s.touch()
                if chunk:
                    yield chunk
                if size is not None and sent >= size:
                    break
        except FilesError as exc:
            log.warning("file download from %s stopped after %s bytes: %s", d.hostname, sent, exc)
            with factory() as db2:
                record_control(
                    db2,
                    request,
                    user,
                    "files.download",
                    d,
                    "failed",
                    exc.code,
                    detail={"path": full, "size": size, "sent": sent},
                )
        finally:
            once.run()

    headers = {"Content-Disposition": content_disposition(entry.name)}
    if size is not None:
        headers["Content-Length"] = str(size)
    return _StreamThenCleanUp(body(), once, media_type="application/octet-stream", headers=headers)


class _CleanUpOnce:
    """Frees what a streamed download holds (the PC's tunnel, the session's busy count) exactly once: from the body
    when it ends, or from the response when the browser went away before the body's first step (Starlette never
    runs a body generator that didn't start, so its own clean-up wouldn't run)."""

    def __init__(self, fn: Any) -> None:
        self._fn = fn
        self._lock = threading.Lock()
        self._started = False
        self._done = False

    def start(self) -> bool:
        """The body begins; False when everything was freed already."""
        with self._lock:
            if self._done:
                return False
            self._started = True
            return True

    def run(self) -> None:
        with self._lock:
            if self._done:
                return
            self._done = True
        self._fn()

    def if_never_started(self) -> None:
        with self._lock:
            if self._started or self._done:
                return  # a started body frees it itself (also when it is closed later)
            self._done = True
        self._fn()


class _StreamThenCleanUp(StreamingResponse):
    """A StreamingResponse that frees its download's hold when the response is over and the body never started."""

    def __init__(self, content: Iterator[bytes], once: _CleanUpOnce, **kwargs: Any) -> None:
        super().__init__(content, **kwargs)
        self._once = once

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._once.if_never_started()


# ---- the session's state (the tunnel busy, the time left) -----------------------------------------------------------


@router.get("/devices/{device_id}/files/sessions/{session_id}/status", response_model=FilesStatusOut)
def session_status(
    device_id: int, session_id: str, request: Request, db: DbDep, user: UserDep, scope: ScopeDep
) -> FilesStatusOut:
    """Whether a transfer is using the PC's tunnel now (one at a time: the dashboard waits before the next one, also
    while the browser saves a big file itself) and how long the session has left."""
    s, _ = _use(device_id, session_id, request, db, user, scope, "files.list")
    return FilesStatusOut(busy=s.busy > 0, seconds_left=s.seconds_left())


# ---- folders: download as .zip ------------------------------------------------------------------------------------

ZIP_ACTION = "files.download_zip"
FOLDER_ACTION = "files.upload_folder"
# The ASGI server logs a .zip stopped on purpose with a traceback; the router logs one line instead.
rfold.install_quiet_zip_stops()


def _zip_out(job: rfold.ZipJob, s: FilesSession) -> ZipJobOut:
    return ZipJobOut(
        zip_id=job.id,
        name=job.name,
        state=job.shown_state,
        files=len(job.plan.files),
        folders=len(job.plan.dirs),
        bytes=job.plan.bytes,
        files_done=job.files_done,
        bytes_done=job.bytes_done,
        skipped=len(job.skipped) if job.state != "ready" else len(job.plan.skipped),
        error=job.error,
        seconds_left=s.seconds_left(),
    )


def _zip_job(s: FilesSession, zip_id: str) -> rfold.ZipJob:
    job = s.zips.get(zip_id)
    if job is None:
        raise ApiError(
            404, "not_found", "This .zip is gone (it waited too long, or the session restarted): start again"
        )
    return job  # type: ignore[no-any-return]


def _limit_error(exc: rfold.LimitError) -> ApiError:
    if isinstance(exc, rfold.TooSlowError):
        return ApiError(504, "too_slow", str(exc))
    return ApiError(413, "too_large", str(exc))


def _limit_reason(exc: rfold.LimitError) -> str:
    return "too_slow" if isinstance(exc, rfold.TooSlowError) else "too_large"


def _files_call_error(request: Request, s: FilesSession, exc: FilesError) -> ApiError:
    if exc.code == "ended":
        _registry(request).remove(s.id)
    if exc.code == "not_found":
        return ApiError(404, "path_not_found", str(exc))
    return _api_error(exc)


@router.post("/devices/{device_id}/files/sessions/{session_id}/zips", response_model=ZipJobOut, status_code=201)
def plan_zip(
    device_id: int, session_id: str, body: ZipIn, request: Request, db: DbDep, user: UserDep, scope: ScopeDep
) -> ZipJobOut:
    """Counts what goes in the .zip (the limits are checked here, before anything moves) and keeps the plan for the
    download. 413 too_large over MAX_FOLDER_FILES files or MAX_FOLDER_BYTES bytes; 504 too_slow when counting takes
    over PLAN_SECONDS; 429 when MAX_JOBS .zip downloads of this session are still running."""
    s, d = _use(device_id, session_id, request, db, user, scope, ZIP_ACTION)
    try:
        folder = normalize(s.os_kind, body.path)
        names = list(dict.fromkeys(check_name(s.os_kind, n, new=False) for n in body.names))
    except PathError as exc:
        raise _bad(exc) from exc
    entries = _ls(request, s, folder)
    picked: list[RemoteFileEntry] = []
    for n in names:
        e = find(entries, s.os_kind, n)
        if e is not None and all(p is not e for p in picked):
            picked.append(e)
    if not picked:
        raise ApiError(404, "path_not_found", "None of these items is in this folder any more")
    if any(e.kind == "drive" for e in picked):
        raise ApiError(422, "validation_error", "A whole drive can't be downloaded as a .zip: open it and pick folders")
    try:
        plan = rfold.plan_zip(s.channel, s.os_kind, folder, picked, touch=s.touch)
    except rfold.LimitError as exc:
        _audit(db, request, user, ZIP_ACTION, d, "failed", _limit_reason(exc), path=folder, names=names[:50])
        raise _limit_error(exc) from exc
    except FilesError as exc:
        raise _files_call_error(request, s, exc) from exc
    job = rfold.ZipJob(id=rfold.new_id(), name=rfold.zip_name(s.os_kind, folder, picked), plan=plan)
    try:
        rfold.remember(s.zips, job)
    except rfold.TooManyJobsError as exc:
        raise ApiError(
            429, "too_many_zips", "Other .zip downloads from this PC are still running: wait for one to finish"
        ) from exc
    return _zip_out(job, s)


@router.get("/devices/{device_id}/files/sessions/{session_id}/zips/{zip_id}", response_model=ZipJobOut)
def zip_progress(
    device_id: int, session_id: str, zip_id: str, request: Request, db: DbDep, user: UserDep, scope: ScopeDep
) -> ZipJobOut:
    """How far the .zip is: files and bytes read from the PC, files skipped, and its state."""
    s, _ = _use(device_id, session_id, request, db, user, scope, ZIP_ACTION)
    return _zip_out(_zip_job(s, zip_id), s)


@router.delete("/devices/{device_id}/files/sessions/{session_id}/zips/{zip_id}", status_code=204)
def cancel_zip(
    device_id: int, session_id: str, zip_id: str, request: Request, db: DbDep, user: UserDep, scope: ScopeDep
) -> Response:
    """Stops the .zip: the download breaks off (the browser shows it failed). A finished or unknown one: 204 too."""
    s, _ = _use(device_id, session_id, request, db, user, scope, ZIP_ACTION)
    job = s.zips.get(zip_id)
    if job is not None:
        job.expire()  # a running one stops at its next block; one that never started ends (and is audited) now
    return Response(status_code=204)


def _zip_detail(job: rfold.ZipJob) -> dict[str, Any]:
    return {
        "path": job.plan.folder,
        "names": job.plan.names[:50],
        "zip": job.name,
        "count": len(job.plan.files),
        "size": job.plan.bytes,
    }


def _start_zip_audit(db: Any, request: Request, user: User, d: Device, job: rfold.ZipJob) -> int:
    """The .zip's audit entry, written when its download starts (result "started", with the plan); completed when
    it ends (_end_zip_audit). So a backend that stops half way still leaves the record of what started to leave."""
    row = AuditLog(
        user_id=user.id,
        username=user.username,
        action=ZIP_ACTION,
        target_type="device",
        target_id=d.id,
        detail={"target": {"id": d.id, "name": d.hostname}, "result": "started", **_zip_detail(job)},
        ip=client_ip(request),
    )
    db.add(row)
    db.commit()
    return int(row.id)


def _end_zip_audit(factory: Any, row_id: int, job: rfold.ZipJob) -> None:
    ok = job.state == "done"
    with factory() as db2:
        row = db2.get(AuditLog, row_id)
        if row is None:
            return
        detail = {k: v for k, v in (row.detail or {}).items() if k != "reason"}
        detail |= {
            "result": "ok" if ok else "failed",
            **({} if ok else {"reason": job.error_code or "failed"}),
            "files_done": job.files_done,
            "sent": job.bytes_done,
            "skipped": len(job.skipped),
            "skipped_names": [n for n, _ in job.skipped][:20],
        }
        row.detail = detail  # a new dict, so the JSON column is saved
        db2.commit()


@router.get("/devices/{device_id}/files/sessions/{session_id}/zips/{zip_id}/download")
def download_zip(
    device_id: int, session_id: str, zip_id: str, request: Request, db: DbDep, user: UserDep, scope: ScopeDep
) -> StreamingResponse:
    """The .zip, built while the files are read from the PC (application/zip, no Content-Length: its size is known
    only at the end). Once per plan (409 zip_started). Another transfer on the tunnel: 409 transfer_busy, nothing
    starts (the dashboard waits and asks again). Cancelled or a session that ended: the stream breaks off, so the
    browser never keeps a .zip that looks complete. Audited when it starts, completed when it ends."""
    s, d = _use(device_id, session_id, request, db, user, scope, ZIP_ACTION)
    job = _zip_job(s, zip_id)
    if job.state != "ready" or job.claimed is not None:
        raise ApiError(409, "zip_started", "This .zip was already downloaded or cancelled: start the download again")
    if s.busy > 0:
        raise ApiError(
            409, "transfer_busy", "Another file transfer with this PC is still running: wait for it to finish"
        )
    if not job.claim():  # two requests at once: only one streams
        raise ApiError(409, "zip_started", "This .zip was already downloaded or cancelled: start the download again")
    row_id = _start_zip_audit(db, request, user, d, job)
    count = len(job.plan.files)
    _copy_notice(db, request, user, d, s, f"{count} file{'' if count == 1 else 's'} ({job.name})")
    registry = _registry(request)
    factory = request.app.state.sessionmaker
    job.on_end = lambda j: _end_zip_audit(factory, row_id, j)
    # The browser went away before the stream began: the plan ends now, audited "not_started".
    once = _CleanUpOnce(job.expire)

    def body() -> Iterator[bytes]:
        if not once.start():
            return
        s.busy += 1
        try:
            yield from rfold.stream_zip(job, s.channel, hostname=d.hostname, touch=s.touch)
        except rfold.ZipStoppedError:
            log.info("zip download from %s cancelled after %s files", d.hostname, job.files_done)
            raise
        except GeneratorExit:  # the browser went away (its download was cancelled, or the tab closed)
            log.info("zip download from %s stopped by the browser after %s files", d.hostname, job.files_done)
            raise
        except FilesError as exc:
            # Expected ends (the session ended, the PC stopped answering, the tunnel stayed busy): one line, and the
            # stream breaks off without a traceback in the log.
            log.info("zip download from %s stopped after %s files: %s", d.hostname, job.files_done, exc)
            if exc.code == "ended":
                registry.remove(s.id)
            raise rfold.ZipStoppedError(exc.code) from None
        finally:
            s.busy = max(0, s.busy - 1)
            s.touch()
            job.report()

    headers = {"Content-Disposition": content_disposition(job.name)}
    return _StreamThenCleanUp(body(), once, media_type="application/zip", headers=headers)


# ---- folders: upload a folder -------------------------------------------------------------------------------------


def _tree(s: FilesSession, body: FolderTreeIn) -> rfold.TreePlan:
    folder = _writable_folder(s, body.path)
    try:
        return rfold.parse_tree(s.os_kind, folder, body.folders, [(f.path, f.size) for f in body.files])
    except PathError as exc:
        raise _bad(exc) from exc


def _checked_tree(
    request: Request, db: Any, user: User, s: FilesSession, d: Device, body: FolderTreeIn, deadline: float
) -> rfold.TreePlan:
    """The tree, checked against the limits and what is on the PC (limits refused are audited)."""
    try:
        plan = _tree(s, body)
        return rfold.check_tree(s.channel, s.os_kind, plan, touch=s.touch, deadline=deadline)
    except rfold.LimitError as exc:
        more = {"path": body.path, "count": len(body.files), "size": sum(f.size for f in body.files)}
        _audit(db, request, user, FOLDER_ACTION, d, "failed", _limit_reason(exc), **more)
        raise _limit_error(exc) from exc
    except FilesError as exc:
        raise _files_call_error(request, s, exc) from exc


@router.post("/devices/{device_id}/files/sessions/{session_id}/folder-uploads/check", response_model=FolderCheckOut)
def check_folder_upload(
    device_id: int, session_id: str, body: FolderTreeIn, request: Request, db: DbDep, user: UserDep, scope: ScopeDep
) -> FolderCheckOut:
    """What a folder upload would meet on the PC: files already there (the dashboard asks once whether to replace
    them all or skip them) and clashes between a file and a folder. Nothing is changed."""
    s, d = _use(device_id, session_id, request, db, user, scope, FOLDER_ACTION)
    plan = _checked_tree(request, db, user, s, d, body, time.monotonic() + rfold.PLAN_SECONDS)
    return FolderCheckOut(
        files=len(plan.files),
        bytes=plan.bytes,
        new_folders=len(plan.missing),
        existing=plan.existing,
        blocked=plan.blocked,
        seconds_left=s.seconds_left(),
    )


@router.post(
    "/devices/{device_id}/files/sessions/{session_id}/folder-uploads", response_model=FolderUploadOut, status_code=201
)
def start_folder_upload(
    device_id: int, session_id: str, body: FolderUploadIn, request: Request, db: DbDep, user: UserDep, scope: ScopeDep
) -> FolderUploadOut:
    """Makes the tree's folders that are missing and starts the batch the files are uploaded with (/upload with
    batch=<upload_id>). A clash between a file and a folder: 409 exists, nothing is made. Checking and making the
    folders share one time limit (PLAN_SECONDS): over it, 504 too_slow (the folders made so far stay)."""
    s, d = _use(device_id, session_id, request, db, user, scope, FOLDER_ACTION)
    deadline = time.monotonic() + rfold.PLAN_SECONDS
    plan = _checked_tree(request, db, user, s, d, body, deadline)
    if plan.blocked:
        shown = ", ".join(plan.blocked[:5]) + (f" and {len(plan.blocked) - 5} more" if len(plan.blocked) > 5 else "")
        raise ApiError(
            409, "exists", f"A file and a folder would have the same name: {shown}. Rename one of them first."
        )
    detail: dict[str, Any] = {
        "path": plan.folder,
        "names": plan.roots[:20],
        "count": len(plan.files),
        "size": plan.bytes,
        "mode": body.mode,
    }
    try:
        not_made = rfold.make_folders(s.channel, s.os_kind, plan.missing, deadline=deadline)
    except rfold.TooSlowError as exc:
        _audit(db, request, user, FOLDER_ACTION, d, "failed", "too_slow", **detail)
        raise _limit_error(exc) from exc
    except FilesError as exc:
        _audit(db, request, user, FOLDER_ACTION, d, "failed", exc.code, **detail)
        raise _files_call_error(request, s, exc) from exc
    if not_made:
        _audit(db, request, user, FOLDER_ACTION, d, "failed", "not_created", **detail, folders_failed=not_made[:20])
        raise ApiError(
            409,
            "windows_refused",
            f'The PC did not create the folder "{not_made[0]}": Orbit may not write in this folder',
        )
    factory = request.app.state.sessionmaker

    def on_finish(result: str, reason: str | None, summary: dict[str, Any]) -> None:
        with factory() as db2:
            record_control(db2, request, user, FOLDER_ACTION, d, result, reason, summary)  # type: ignore[arg-type]

    up = rfold.FolderUpload(
        id=rfold.new_id(),
        plan=plan,
        os_kind=s.os_kind,
        mode=body.mode,
        folders_created=len(plan.missing),
        on_finish=on_finish,
    )
    rfold.remember_upload(s.folder_uploads, up)
    return FolderUploadOut(
        upload_id=up.id,
        files=len(plan.files),
        folders_created=len(plan.missing),
        skip=plan.existing if body.mode == "skip" else [],
        seconds_left=s.seconds_left(),
    )


@router.post(
    "/devices/{device_id}/files/sessions/{session_id}/folder-uploads/{upload_id}/finish",
    response_model=FolderSummaryOut,
)
def finish_folder_upload(
    device_id: int,
    session_id: str,
    upload_id: str,
    body: FolderFinishIn,
    request: Request,
    db: DbDep,
    user: UserDep,
    scope: ScopeDep,
) -> FolderSummaryOut:
    """The browser is done with the folder (or the person cancelled it): one audit entry with the file count, the
    size, what was uploaded, skipped and failed."""
    s, _ = _use(device_id, session_id, request, db, user, scope, FOLDER_ACTION)
    up = s.folder_uploads.pop(upload_id, None)
    if up is None:
        raise ApiError(404, "not_found", "This folder upload is over")
    return FolderSummaryOut(**up.finish("cancelled" if body.cancelled else None))
