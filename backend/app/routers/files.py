"""Orbit's file explorer (Remote -> Files): browse, upload, download, rename and delete files on one PC through
MeshCentral's relay (app/mesh/files.py, app/remote_files.py). See docs/api-contract.md "Files".

- POST   /devices/{id}/files/sessions                      open a file session (remote.control, guard rails, step-up)
- DELETE /devices/{id}/files/sessions/{sid}                close it
- GET    /devices/{id}/files/sessions/{sid}/list?path=     a folder ("" = the drives on Windows, "/" on Linux)
- POST   /devices/{id}/files/sessions/{sid}/folders        {path, name}             new folder
- POST   /devices/{id}/files/sessions/{sid}/rename         {path, name, new_name}
- POST   /devices/{id}/files/sessions/{sid}/delete         {path, names, recursive}
- POST   /devices/{id}/files/sessions/{sid}/upload?path=&name=&overwrite=   the file as application/octet-stream
- GET    /devices/{id}/files/sessions/{sid}/download?path=  the file, streamed

Opening checks everything a remote session checks (remote.control, device visible, approved, manage scope, "Confirm
it's you") and uses the device's consent mode. Every later call checks the right and the scope again (no new
step-up: the session is the confirmation, like a remote link) and that the session is the caller's own. Every write
and every download is audited with its path (and size).
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from starlette.requests import ClientDisconnect

from ..control import _check_permission, _refusal, record_control, require_device_control
from ..deps import DbDep, ScopeDep, UserDep
from ..errors import ApiError, not_found
from ..linux import is_linux
from ..mesh import Consent, MeshApi, MeshError, MeshUnavailableError, MeshUnknownNodeError
from ..mesh.files import FilesError, RemoteFileEntry
from ..models import Device, User
from ..remote import consent_for, guest_name, mesh_link, session_minutes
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
    consent = consent_for(db, d)
    minutes = session_minutes(db)
    users = signed_in_users(db, d)
    detail: dict[str, Any] = {"consent": consent, "minutes": minutes}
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
) -> tuple[FilesSession, Device, str, str]:
    s, d = _use(device_id, session_id, request, db, user, scope, "files.upload")
    folder = _writable_folder(s, path)
    try:
        clean = check_name(s.os_kind, name, new=True)
    except PathError as exc:
        raise _bad(exc) from exc
    existing = find(_ls(request, s, folder), s.os_kind, clean)
    if existing is not None and existing.kind == "folder":
        raise ApiError(409, "exists", f'There is a folder named "{clean}" here: rename the file or the folder first')
    if existing is not None and not overwrite:
        raise ApiError(409, "file_exists", f'There is already a file named "{clean}" here')
    return s, d, folder, existing.name if existing is not None else clean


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
) -> FileEntryOut:
    """The file is the request body (application/octet-stream), streamed to the PC as it arrives (at most 2 GiB)."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_UPLOAD_BYTES:
        raise ApiError(413, "too_large", "Files up to 2 GB can be uploaded")
    s, d, folder, file_name = await run_in_threadpool(
        _upload_prepare, device_id, session_id, request, db, user, scope, path, name, overwrite
    )
    target = join(s.os_kind, folder, file_name)
    size = int(declared) if declared is not None and declared.isdigit() else 0
    try:
        up = await run_in_threadpool(s.channel.upload, to_agent(s.os_kind, folder), file_name, size)
    except FilesError as exc:
        _audit(db, request, user, "files.upload", d, "failed", exc.code, path=target, size=size, overwrite=overwrite)
        raise _api_error(exc) from exc
    s.busy += 1
    sent = 0
    buf = bytearray()
    try:
        try:
            async for chunk in request.stream():
                if not chunk:
                    continue
                sent += len(chunk)
                if sent > MAX_UPLOAD_BYTES:
                    raise ApiError(413, "too_large", "Files up to 2 GB can be uploaded")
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
            _audit(db, request, user, "files.upload", d, "failed", "cancelled", path=target, size=sent)
            raise ApiError(400, "upload_cancelled", "The upload was cancelled") from exc
        except ApiError:
            await run_in_threadpool(up.cancel)
            _audit(db, request, user, "files.upload", d, "failed", "too_large", path=target, size=sent)
            raise
        except FilesError as exc:
            await run_in_threadpool(up.cancel)
            if exc.code == "ended":
                _registry(request).remove(s.id)
            _audit(db, request, user, "files.upload", d, "failed", exc.code, path=target, size=sent)
            raise _api_error(exc) from exc
    finally:
        s.busy = max(0, s.busy - 1)
        s.touch()
    _audit(db, request, user, "files.upload", d, "ok", path=target, size=sent, overwrite=overwrite)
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
        raise ApiError(422, "validation_error", "Folders can't be downloaded: open the folder and pick files")
    full = join(s.os_kind, folder, entry.name)
    try:
        stream = s.channel.download(to_agent(s.os_kind, full))
    except FilesError as exc:
        if exc.code == "ended":
            _registry(request).remove(s.id)
        _audit(db, request, user, "files.download", d, "failed", exc.code, path=full, size=entry.size)
        raise _api_error(exc) from exc
    _audit(db, request, user, "files.download", d, "ok", path=full, size=entry.size)
    size = entry.size
    factory = request.app.state.sessionmaker
    s.busy += 1

    def body() -> Iterator[bytes]:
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
            stream.close()
            s.busy = max(0, s.busy - 1)
            s.touch()

    headers = {"Content-Disposition": content_disposition(entry.name)}
    if size is not None:
        headers["Content-Length"] = str(size)
    return StreamingResponse(body(), media_type="application/octet-stream", headers=headers)
