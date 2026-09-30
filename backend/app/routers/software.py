"""Phase 2 control API: the software library and installs (req 28).

- GET    /software                       the library (software.install: active packages; super admins: all)
- POST   /software/upload?name=&version=&kind=msi|exe&install_args=&detect_name=&file_name=&notes=
                                         super admin; the file as application/octet-stream (streamed, at most 2 GB)
- PATCH  /software/{id}                  super admin: metadata, turn on / off
- DELETE /software/{id}                  super admin: the package and its file, when no job is installing it
- POST   /software/{id}/install          {device_ids} -> a "software.install" job (software.install, guard rails,
                                         step-up)
- GET    /agent/packages/download?token= no session: the PC of a running install downloads its package once
"""

from __future__ import annotations

import hashlib
import os
import secrets
import shutil
from typing import Annotated, Any, BinaryIO

from fastapi import APIRouter, Depends, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.requests import ClientDisconnect

from .. import audit
from .. import jobs as jobs_core
from .. import software as core
from ..config import Settings
from ..control import BulkControl, record_control, require_bulk_control
from ..deps import DbDep, ScopeDep, SettingsDep, SuperAdminDep, UserDep
from ..errors import ApiError, forbidden, not_found
from ..models import SoftwarePackage, User
from ..permissions import has_permission
from ..timeutil import Ts, utcnow
from .jobs import JobOut, job_out

router = APIRouter(tags=["software"])
InstallDep = Annotated[BulkControl, Depends(require_bulk_control("software.install", core.KIND))]
WRITE_CHUNK = 1024 * 1024  # bytes gathered before each write to disk (in a worker thread)
FREE_SPACE_MARGIN = 512 * 1024 * 1024  # keep this much free in the package store after an upload


class PackageOut(BaseModel):
    id: int
    name: str
    version: str
    kind: core.PackageKind
    file_name: str
    size_bytes: int
    sha256: str
    install_args: str
    detect_name: str | None
    notes: str
    is_active: bool
    created_by: str
    created_at: Ts
    file_present: bool  # false: the file is missing from the package store (installs would fail)


class PackageList(BaseModel):
    items: list[PackageOut]
    total: int


class PackagePatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    version: str | None = Field(None, min_length=1, max_length=64)
    install_args: str | None = Field(None, max_length=500)
    detect_name: str | None = Field(None, max_length=255)
    notes: str | None = Field(None, max_length=2000)
    is_active: bool | None = None


class InstallIn(BaseModel):
    device_ids: list[int]


def _out(settings: Settings, p: SoftwarePackage) -> PackageOut:
    return PackageOut(
        id=p.id,
        name=p.name,
        version=p.version,
        kind="exe" if p.kind == "exe" else "msi",
        file_name=p.file_name,
        size_bytes=p.size_bytes,
        sha256=p.sha256,
        install_args=p.install_args,
        detect_name=p.detect_name,
        notes=p.notes,
        is_active=p.is_active,
        created_by=p.created_by,
        created_at=p.created_at,
        file_present=core.file_present(settings, p),
    )


def _get(db: Session, user: User, package_id: int) -> SoftwarePackage:
    p = db.get(SoftwarePackage, package_id)
    if p is None or (not p.is_active and user.role != "super_admin"):
        raise not_found("Package")
    return p


def _duplicate(db: Session, name: str, version: str, except_id: int | None = None) -> bool:
    q = select(SoftwarePackage.id).where(
        func.lower(SoftwarePackage.name) == name.lower(), func.lower(SoftwarePackage.version) == version.lower()
    )
    if except_id is not None:
        q = q.where(SoftwarePackage.id != except_id)
    return db.scalar(q.limit(1)) is not None


def _exists_error(name: str, version: str) -> ApiError:
    return ApiError(409, "package_exists", f"{name} {version} is already in the software library")


def _too_large() -> ApiError:
    gb = core.MAX_PACKAGE_BYTES / 1024**3
    return ApiError(413, "too_large", f"The file is too large: at most {gb:g} GB")


def _summary(p: SoftwarePackage) -> dict[str, object]:
    return {"name": p.name, "version": p.version, "kind": p.kind, "sha256": p.sha256, "size_bytes": p.size_bytes}


@router.get("/software", response_model=PackageList)
def list_packages(db: DbDep, user: UserDep, settings: SettingsDep) -> PackageList:
    if not has_permission(user, "software.install"):
        raise forbidden("Missing permission: software.install")
    q = select(SoftwarePackage).order_by(func.lower(SoftwarePackage.name), SoftwarePackage.created_at.desc())
    if user.role != "super_admin":
        q = q.where(SoftwarePackage.is_active.is_(True))
    rows = list(db.scalars(q))
    return PackageList(items=[_out(settings, p) for p in rows], total=len(rows))


def _write(f: BinaryIO, digest: Any, data: bytes) -> None:
    f.write(data)
    digest.update(data)


@router.post("/software/upload", response_model=PackageOut, status_code=201)
async def upload_package(
    request: Request,
    db: DbDep,
    settings: SettingsDep,
    user: SuperAdminDep,
    name: Annotated[str, Query(min_length=1, max_length=120)],
    version: Annotated[str, Query(min_length=1, max_length=64)],
    kind: core.PackageKind,
    install_args: Annotated[str, Query(max_length=500)] = "",
    detect_name: Annotated[str, Query(max_length=255)] = "",
    file_name: Annotated[str, Query(max_length=255)] = "",
    notes: Annotated[str, Query(max_length=2000)] = "",
) -> PackageOut:
    # Everything that can be checked before the file arrives is checked first.
    name = core.clean_text(name, "name", 120)
    version = core.clean_text(version, "version", 64)
    if not name or not version:
        raise ApiError(422, "validation_error", "Give the name and the version of the software")
    args = core.install_args_for(kind, core.clean_text(install_args, "install_args", 500))
    detect = core.clean_text(detect_name, "detect_name", 255)
    note = (notes or "").strip()
    shown_name = core.display_file_name(file_name, kind)
    if _duplicate(db, name, version):
        raise _exists_error(name, version)
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > core.MAX_PACKAGE_BYTES:
        raise _too_large()

    store = core.ensure_store(settings)
    if declared is not None and declared.isdigit():
        free = shutil.disk_usage(store).free
        if int(declared) + FREE_SPACE_MARGIN > free:
            raise ApiError(507, "not_enough_space", "Not enough free disk space on the Orbit server for this file")
    tmp = store / f".upload-{secrets.token_hex(12)}.part"
    digest = hashlib.sha256()
    size = 0
    head = b""
    placed = False
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "wb") as f:
            buf = bytearray()
            try:
                async for chunk in request.stream():
                    if not chunk:
                        continue
                    size += len(chunk)
                    if size > core.MAX_PACKAGE_BYTES:
                        raise _too_large()
                    if len(head) < 8:
                        head = (head + chunk)[:8]
                    buf += chunk
                    if len(buf) >= WRITE_CHUNK:
                        await run_in_threadpool(_write, f, digest, bytes(buf))
                        buf.clear()
            except ClientDisconnect as exc:
                raise ApiError(400, "upload_cancelled", "The upload was cancelled") from exc
            if buf:
                await run_in_threadpool(_write, f, digest, bytes(buf))
        if size == 0:
            raise ApiError(422, "validation_error", "The file is empty")
        if not core.looks_like(kind, head):
            raise ApiError(422, "wrong_file_type", f"This file is not {core.KIND_NAME[kind]}")
        sha = digest.hexdigest()
        stored = f"{sha}.{kind}"
        final = core.stored_path(settings, stored)
        if final is None:  # pragma: no cover - the name is built from a hex digest
            raise ApiError(500, "server_error", "Could not store the file")
        created_file = not final.exists()
        if created_file:
            os.replace(tmp, final)  # same folder: an atomic rename
            placed = True
        pkg = SoftwarePackage(
            name=name,
            version=version,
            kind=kind,
            file_name=shown_name,
            stored_name=stored,
            size_bytes=size,
            sha256=sha,
            install_args=args,
            detect_name=detect or None,
            notes=note,
            is_active=True,
            created_by=user.username,
            created_at=utcnow(),
        )
        db.add(pkg)
        try:
            db.flush()
        except IntegrityError as exc:  # the same name and version uploaded at the same moment
            db.rollback()
            if created_file:
                core.remove_file_if_unused(db, settings, stored)
            raise _exists_error(name, version) from exc
        audit.record(
            db,
            request,
            user,
            "software.upload",
            "software_package",
            pkg.id,
            {**_summary(pkg), "file_name": shown_name},
            commit=False,
        )
        db.commit()
        return _out(settings, pkg)
    finally:
        if not placed:
            core.unlink_quietly(tmp)


@router.patch("/software/{package_id}", response_model=PackageOut)
def update_package(
    package_id: int, body: PackagePatch, request: Request, db: DbDep, settings: SettingsDep, user: SuperAdminDep
) -> PackageOut:
    p = _get(db, user, package_id)
    new = body.model_dump(exclude_unset=True)
    changes: dict[str, object] = {}
    for field, limit in (("name", 120), ("version", 64), ("install_args", 500), ("detect_name", 255)):
        if new.get(field) is not None:
            value = core.clean_text(new[field], field, limit)
            if field in ("name", "version") and not value:
                raise ApiError(422, "validation_error", f"{field}: can't be empty")
            if field == "install_args":
                value = core.install_args_for(p.kind, value)
            if value != (getattr(p, field) or ""):
                changes[field] = (value or None) if field == "detect_name" else value
    if new.get("notes") is not None and new["notes"].strip() != p.notes:
        changes["notes"] = new["notes"].strip()
    if new.get("is_active") is not None and new["is_active"] != p.is_active:
        changes["is_active"] = bool(new["is_active"])
    if not changes:
        return _out(settings, p)
    name = str(changes.get("name", p.name))
    version = str(changes.get("version", p.version))
    if ("name" in changes or "version" in changes) and _duplicate(db, name, version, except_id=p.id):
        raise _exists_error(name, version)
    for field, value in changes.items():
        setattr(p, field, value)
    audit.record(
        db,
        request,
        user,
        "software.update",
        "software_package",
        p.id,
        {**_summary(p), "changed": sorted(changes)},
        commit=False,
    )
    db.commit()
    return _out(settings, p)


@router.delete("/software/{package_id}", status_code=204)
def delete_package(package_id: int, request: Request, db: DbDep, settings: SettingsDep, user: SuperAdminDep) -> None:
    p = _get(db, user, package_id)
    if core.open_jobs_with(db, p.id):
        raise ApiError(409, "package_in_use", "A job is still installing this package: wait for it or cancel it first")
    stored = p.stored_name
    audit.record(db, request, user, "software.delete", "software_package", p.id, _summary(p), commit=False)
    db.delete(p)
    db.commit()
    core.remove_file_if_unused(db, settings, stored)


@router.post("/software/{package_id}/install", response_model=JobOut, status_code=201)
def install_package(
    package_id: int,
    body: InstallIn,
    request: Request,
    db: DbDep,
    settings: SettingsDep,
    bulk: InstallDep,
    scope: ScopeDep,
) -> JobOut:
    p = db.get(SoftwarePackage, package_id)
    if p is None:
        raise not_found("Package")
    if not p.is_active:
        raise ApiError(409, "package_inactive", "This package is turned off")
    # Demo mode has no files: the stand-in MeshCentral runs nothing.
    if settings.data_source != "demo" and not core.file_present(settings, p):
        raise ApiError(409, "package_missing", "The installer file is missing on the Orbit server: upload it again")
    devices = bulk.check(body.device_ids)
    params = core.job_params(p)
    job = jobs_core.create_job(
        db,
        kind=core.KIND,
        title=core.job_title(p),
        devices=devices,
        user=bulk.user,
        params=params,
        expires_in=jobs_core.DEFAULT_EXPIRES,
        commit=False,
    )
    detail = {**core.audit_detail(params), "job_id": job.id}
    for d in devices:
        record_control(db, request, bulk.user, core.KIND, d, "ok", detail=detail, commit=False)
    db.commit()
    return job_out(db, job, scope)


@router.get("/agent/packages/download")
def download_package(
    request: Request,
    db: DbDep,
    settings: SettingsDep,
    token: Annotated[str, Query(max_length=200)] = "",
) -> FileResponse:
    """For the PC only: its one-time token from a running install (no session). The token works once."""
    t = jobs_core.target_by_token(db, token, [core.KIND])
    if t is None:
        raise ApiError(
            403, "token_invalid", "This download link is not valid: it was used already, has ended or is wrong"
        )
    job = t.job
    params = job.params or {}
    p = db.get(SoftwarePackage, int(params.get("package_id") or 0))
    path = core.stored_path(settings, p.stored_name) if p is not None else None
    if p is None or p.sha256 != params.get("sha256") or path is None or not path.is_file():
        raise ApiError(404, "package_missing", "This package is no longer on the Orbit server")
    t.token_hash = None  # works once
    maker = db.get(User, job.created_by_id) if job.created_by_id is not None else None
    audit.record(
        db,
        request,
        maker,
        "software.download",
        "device",
        t.device_id,
        {
            "target": {"id": t.device_id, "name": t.device.hostname},
            "result": "ok",
            "job_id": job.id,
            "via": "pc",
            **core.audit_detail(params),
        },
        username=job.created_by,
        commit=False,
    )
    db.commit()
    return FileResponse(path, media_type="application/octet-stream", filename=p.stored_name)
