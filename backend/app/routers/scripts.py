"""Phase 2 control API: the script library and script runs (req 28).

- GET    /scripts               the library: staff with scripts.run see the active scripts (with their body: they
                                must see what they run); super admins see all
- GET    /scripts/{id}
- POST   /scripts               super admin
- PATCH  /scripts/{id}          super admin; a change to the script bumps its version and recomputes the SHA-256
- DELETE /scripts/{id}          super admin; a script that jobs used is turned off instead (the history keeps it)
- POST   /scripts/{id}/run      {device_ids} -> a "script.run" job (scripts.run, guard rails, step-up); shell
                                "bash" runs only on Linux devices, "powershell" / "cmd" only on Windows ones
                                (409 wrong_os naming the others)
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import audit
from .. import scripts as core
from ..control import BulkControl, record_control, require_bulk_control
from ..deps import DbDep, ScopeDep, SuperAdminDep, UserDep
from ..errors import ApiError, forbidden, not_found
from ..jobs import create_job
from ..linux import shell_fits
from ..models import Script, User
from ..permissions import has_permission
from ..software import CONTROL_CHARS
from ..timeutil import Ts, utcnow
from .jobs import JobOut, job_out

router = APIRouter(tags=["scripts"])
RunDep = Annotated[BulkControl, Depends(require_bulk_control("scripts.run", core.KIND))]
CONTENT_FIELDS = ("name", "description", "shell", "body", "run_as", "timeout_seconds")


class ScriptOut(BaseModel):
    id: int
    name: str
    description: str
    shell: core.ScriptShell
    body: str
    run_as: core.RunAs
    timeout_seconds: int
    sha256: str
    version: int
    is_active: bool
    created_by: str
    created_at: Ts
    updated_by: str
    updated_at: Ts


class ScriptList(BaseModel):
    items: list[ScriptOut]
    total: int


class ScriptIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field("", max_length=2000)
    shell: core.ScriptShell = "powershell"
    body: str = Field(min_length=1, max_length=core.MAX_BODY)
    run_as: core.RunAs = "system"
    timeout_seconds: int = Field(300, ge=core.MIN_TIMEOUT, le=core.MAX_TIMEOUT)


class ScriptPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    description: str | None = Field(None, max_length=2000)
    shell: core.ScriptShell | None = None
    body: str | None = Field(None, min_length=1, max_length=core.MAX_BODY)
    run_as: core.RunAs | None = None
    timeout_seconds: int | None = Field(None, ge=core.MIN_TIMEOUT, le=core.MAX_TIMEOUT)
    is_active: bool | None = None


class DeleteOut(BaseModel):
    deleted: bool  # false: jobs used it, so it was turned off instead


class RunIn(BaseModel):
    device_ids: list[int]


def _out(s: Script) -> ScriptOut:
    return ScriptOut.model_validate(s, from_attributes=True)


def _require_reader(user: User) -> None:
    if not has_permission(user, "scripts.run"):
        raise forbidden("Missing permission: scripts.run")


def _get(db: Session, user: User, script_id: int) -> Script:
    s = db.get(Script, script_id)
    if s is None or (not s.is_active and user.role != "super_admin"):
        raise not_found("Script")
    return s


def _clean_name(name: str) -> str:
    text = name.strip()
    if not text or CONTROL_CHARS.search(text):
        raise ApiError(422, "validation_error", "name: give a one-line name")
    return text


def _check_body(body: str) -> str:
    if not body.strip():
        raise ApiError(422, "validation_error", "body: the script is empty")
    if "\x00" in body:
        raise ApiError(422, "validation_error", "body: must be plain text")
    return body


def _name_taken(db: Session, name: str, except_id: int | None = None) -> bool:
    q = select(Script.id).where(func.lower(Script.name) == name.lower())
    if except_id is not None:
        q = q.where(Script.id != except_id)
    return db.scalar(q.limit(1)) is not None


def _summary(s: Script) -> dict[str, object]:
    return {"name": s.name, "version": s.version, "sha256": s.sha256, "shell": s.shell, "run_as": s.run_as}


@router.get("/scripts", response_model=ScriptList)
def list_scripts(db: DbDep, user: UserDep) -> ScriptList:
    _require_reader(user)
    q = select(Script).order_by(func.lower(Script.name))
    if user.role != "super_admin":
        q = q.where(Script.is_active.is_(True))
    rows = list(db.scalars(q))
    return ScriptList(items=[_out(s) for s in rows], total=len(rows))


@router.get("/scripts/{script_id}", response_model=ScriptOut)
def get_script(script_id: int, db: DbDep, user: UserDep) -> ScriptOut:
    _require_reader(user)
    return _out(_get(db, user, script_id))


@router.post("/scripts", response_model=ScriptOut, status_code=201)
def create_script(body: ScriptIn, request: Request, db: DbDep, user: SuperAdminDep) -> ScriptOut:
    name = _clean_name(body.name)
    if _name_taken(db, name):
        raise ApiError(409, "name_exists", f"A script called {name} already exists")
    text = _check_body(body.body)
    now = utcnow()
    s = Script(
        name=name,
        description=body.description.strip(),
        shell=body.shell,
        body=text,
        run_as=body.run_as,
        timeout_seconds=body.timeout_seconds,
        sha256=core.body_sha256(text),
        version=1,
        is_active=True,
        created_by=user.username,
        created_at=now,
        updated_by=user.username,
        updated_at=now,
    )
    db.add(s)
    db.flush()
    audit.record(db, request, user, "script.create", "script", s.id, _summary(s), commit=False)
    db.commit()
    return _out(s)


@router.patch("/scripts/{script_id}", response_model=ScriptOut)
def update_script(script_id: int, body: ScriptPatch, request: Request, db: DbDep, user: SuperAdminDep) -> ScriptOut:
    s = _get(db, user, script_id)
    new = body.model_dump(exclude_unset=True)
    if new.get("name") is not None:
        new["name"] = _clean_name(new["name"])
        if _name_taken(db, new["name"], except_id=s.id):
            raise ApiError(409, "name_exists", f"A script called {new['name']} already exists")
    if new.get("body") is not None:
        new["body"] = _check_body(new["body"])
    if new.get("description") is not None:
        new["description"] = new["description"].strip()
    changed = [k for k in CONTENT_FIELDS if new.get(k) is not None and new[k] != getattr(s, k)]
    active_changed = new.get("is_active") is not None and new["is_active"] != s.is_active
    if not changed and not active_changed:
        return _out(s)
    for k in changed:
        setattr(s, k, new[k])
    if changed:
        s.version += 1
        s.sha256 = core.body_sha256(s.body)
    if active_changed:
        s.is_active = bool(new["is_active"])
    s.updated_by, s.updated_at = user.username, utcnow()
    detail: dict[str, object] = {**_summary(s), "changed": changed}
    if active_changed:
        detail["is_active"] = s.is_active
    audit.record(db, request, user, "script.update", "script", s.id, detail, commit=False)
    db.commit()
    return _out(s)


@router.delete("/scripts/{script_id}", response_model=DeleteOut)
def delete_script(script_id: int, request: Request, db: DbDep, user: SuperAdminDep) -> DeleteOut:
    s = _get(db, user, script_id)
    if core.used_by_jobs(db, s.id):
        s.is_active = False
        s.updated_by, s.updated_at = user.username, utcnow()
        audit.record(db, request, user, "script.deactivate", "script", s.id, _summary(s), commit=False)
        db.commit()
        return DeleteOut(deleted=False)
    audit.record(db, request, user, "script.delete", "script", s.id, _summary(s), commit=False)
    db.delete(s)
    db.commit()
    return DeleteOut(deleted=True)


@router.post("/scripts/{script_id}/run", response_model=JobOut, status_code=201)
def run_script(script_id: int, body: RunIn, request: Request, db: DbDep, bulk: RunDep, scope: ScopeDep) -> JobOut:
    s = db.get(Script, script_id)
    if s is None:
        raise not_found("Script")
    if not s.is_active:
        raise ApiError(409, "script_inactive", "This script is turned off")
    devices = bulk.check(body.device_ids)
    try:
        core.check_os(s.shell, devices)  # bash on Linux devices, PowerShell / cmd on Windows ones (409 wrong_os)
    except ApiError:
        for d in devices:
            if not shell_fits(s.shell, d):
                record_control(db, request, bulk.user, core.KIND, d, "refused", "wrong_os", commit=False)
        db.commit()
        raise
    params = core.job_params(s)
    job = create_job(
        db, kind=core.KIND, title=core.job_title(s), devices=devices, user=bulk.user, params=params, commit=False
    )
    detail = {**core.audit_detail(params), "job_id": job.id}
    for d in devices:
        record_control(db, request, bulk.user, core.KIND, d, "ok", detail=detail, commit=False)
    db.commit()
    return job_out(db, job, scope)
