"""Signing PC Helper releases from the dashboard (request 138, app/release_signing.py).

Dashboard (super admins only; Admin > Agent updates > Signing):
- GET  /agent-updates/signing                     the signer (paired, online, main's version), the newest job, lock
- POST /agent-updates/signing/pair-code           a one-time pairing code and the command to run ("confirm it's you")
- POST /agent-updates/signing/unpair              forget the signer ("confirm it's you")
- POST /agent-updates/signing/jobs                "Sign and publish" {version, notes, use_for_new_installs,
                                                   publish_setup, enc_passphrase, key_id} ("confirm it's you")
- POST /agent-updates/signing/jobs/{id}/cancel    a waiting job ends; a running one stops after its current step

The Orbit Signer on the host PC (Authorization: Orbit-Signer <token>; /api/signer/pair uses the one-time code):
- POST /signer/pair  POST /signer/heartbeat  POST /signer/unpair  POST /signer/jobs/next
- POST /signer/jobs/{id}/progress  POST /signer/jobs/{id}/release (the bundle)  POST /signer/jobs/{id}/finish

None of these is passed by the outside door (infra/caddy/Caddyfile, 8444/8445 allow lists), and every one refuses a
request marked as coming through it. The passphrase only ever exists here as RSA-OAEP ciphertext for the signer's
key; it is never written to the audit log or the server log.
"""

from __future__ import annotations

import logging
import re
import secrets
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from .. import agent_installer as ai
from .. import agent_releases as ar
from .. import audit, entrance
from .. import release_signing as rs
from ..agent_updates import compare_versions
from ..app_settings import set_setting
from ..deps import DbDep, SettingsDep, SuperAdminDep, SuperAdminStepUpDep
from ..errors import ApiError
from ..models import ReleaseSigner, ReleaseSignJob, User
from ..timeutil import Ts, utcnow
from .agent_updates import _limiter, keep_new_installs, receive_bundle, undo_keep, upload_audit, upload_message

log = logging.getLogger("orbit.signing")

router = APIRouter(prefix="/agent-updates/signing", tags=["agent-updates"])
signer_router = APIRouter(prefix="/signer", tags=["signer"])

PAIR_LIMIT = (10, 900.0)  # pairing attempts per 15 minutes (all together: one host PC)
SIGNER_LIMIT = (120, 60.0)  # signer calls per minute (heartbeat 2/min + polling 20/min + progress)
DEFAULT_SERVER = "https://orbit:8443"


def _office_only(request: Request) -> None:
    if entrance.is_outside(request):
        raise ApiError(403, "office_only", "Signing works only inside the office network")


def _err(exc: rs.SigningError) -> ApiError:
    return ApiError(exc.status, exc.code, exc.detail)


# ---------------------------------------------------------------------------------------------- shapes


class SignerOut(BaseModel):
    id: int
    key_id: str
    key_n: str  # base64 modulus: the browser encrypts the passphrase with it (RSA-OAEP SHA-256)
    key_e: str
    host_name: str
    user_name: str
    paired_at: Ts
    paired_by: str
    last_seen_at: Ts | None
    online: bool
    signer_version: str
    main_version: str | None  # agent/VERSION on origin/main, as the signer last saw it
    main_version_released: bool | None  # that version is already on the Orbit server
    suggested_notes: str
    key_has_passphrase: bool | None
    problem: str | None


class StepOut(BaseModel):
    step: str
    state: Literal["waiting", "running", "done", "failed", "skipped"]
    text: str


class JobOut(BaseModel):
    id: int
    version: str
    notes: str
    use_for_new_installs: bool
    publish_setup: bool
    state: Literal["waiting", "running", "done", "failed", "expired", "cancelled"]
    steps: list[StepOut]
    error_code: str | None
    error: str | None
    cancel_requested: bool
    created_at: Ts
    created_by: str
    picked_at: Ts | None
    updated_at: Ts
    finished_at: Ts | None
    result: dict[str, Any] | None


class SigningOut(BaseModel):
    as_of: Ts
    paired: bool
    signer: SignerOut | None
    job: JobOut | None  # the running job, else the newest one
    locked_until: Ts | None  # 5 wrong passphrases within an hour: no new job before this
    pair_code_expires_at: Ts | None  # a pairing code is waiting to be used until then
    server_url: str  # for the pairing command


class PairCodeOut(BaseModel):
    code: str
    expires_at: Ts
    command: str


class JobIn(BaseModel):
    version: str = Field(max_length=32)
    notes: str = Field(default="", max_length=2000)
    use_for_new_installs: bool = True
    publish_setup: bool = True
    enc_passphrase: str = Field(min_length=16, max_length=2048)
    key_id: str = Field(max_length=16)


def _job_out(job: ReleaseSignJob) -> JobOut:
    return JobOut(
        id=job.id,
        version=job.version,
        notes=job.notes,
        use_for_new_installs=job.use_for_new_installs,
        publish_setup=job.publish_setup,
        state=job.state,  # type: ignore[arg-type]
        steps=[StepOut(**s) for s in (job.steps or [])],
        error_code=job.error_code,
        error=job.error,
        cancel_requested=bool(job.cancel_requested),
        created_at=job.created_at,
        created_by=job.created_by,
        picked_at=job.picked_at,
        updated_at=job.updated_at,
        finished_at=job.finished_at,
        result=job.result,
    )


def _server_url(request: Request) -> str:
    """The address the signer on the host PC uses: always the name "orbit" (the dashboard certificate is issued for
    it; an IP fails with a TLS name mismatch) with the port the dashboard was opened on, else 8443."""
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").strip()
    m = re.fullmatch(r"[A-Za-z0-9.\-]+:(\d{1,5})", host)
    port = m.group(1) if m else "8443"
    return f"https://orbit:{port}"


def build_status(db: DbDep, settings: SettingsDep, request: Request) -> SigningOut:
    ended = rs.tidy(db)
    if ended:
        db.commit()
    signer = rs.active_signer(db)
    s_out = None
    if signer is not None:
        main = signer.main_version
        s_out = SignerOut(
            id=signer.id,
            key_id=signer.key_id,
            key_n=signer.key_n,
            key_e=signer.key_e,
            host_name=signer.host_name,
            user_name=signer.user_name,
            paired_at=signer.paired_at,
            paired_by=signer.paired_by,
            last_seen_at=signer.last_seen_at,
            online=rs.is_online(signer),
            signer_version=signer.signer_version,
            main_version=main,
            main_version_released=rs.already_released(db, settings, main) if main else None,
            suggested_notes=signer.suggested_notes,
            key_has_passphrase=signer.key_has_passphrase,
            problem=signer.problem,
        )
    job = rs.active_job(db) or rs.latest_job(db)
    return SigningOut(
        as_of=utcnow(),
        paired=signer is not None,
        signer=s_out,
        job=_job_out(job) if job is not None else None,
        locked_until=rs.locked_until(db),
        pair_code_expires_at=rs.code_pending(db),
        server_url=_server_url(request),
    )


# ---------------------------------------------------------------------------------------------- dashboard


@router.get("", response_model=SigningOut)
def signing_page(request: Request, db: DbDep, settings: SettingsDep, _: SuperAdminDep) -> SigningOut:
    _office_only(request)
    return build_status(db, settings, request)


@router.post("/pair-code", response_model=PairCodeOut, status_code=201)
def make_pair_code(request: Request, db: DbDep, admin: SuperAdminStepUpDep) -> PairCodeOut:
    _office_only(request)
    code, expires = rs.make_code(db, admin.username)
    audit.record(db, request, admin, "agent_update.signer_pair_code", None, None, {"expires_at": expires.isoformat()})
    server = _server_url(request)
    command = f".\\infra\\host\\signer\\Install-OrbitSigner.ps1 -PairCode {code} -Server {server}"
    return PairCodeOut(code=code, expires_at=expires, command=command)


@router.post("/unpair", response_model=SigningOut)
def unpair_signer(request: Request, db: DbDep, settings: SettingsDep, admin: SuperAdminStepUpDep) -> SigningOut:
    _office_only(request)
    signer = rs.unpair(db)
    if signer is None:
        raise ApiError(404, "not_paired", "No signer is paired")
    audit.record(db, request, admin, "agent_update.signer_unpaired", "release_signer", signer.id, {"by": "dashboard"})
    return build_status(db, settings, request)


@router.post("/jobs", response_model=JobOut, status_code=201)
def create_job(body: JobIn, request: Request, db: DbDep, settings: SettingsDep, admin: SuperAdminStepUpDep) -> JobOut:
    _office_only(request)
    try:
        job = rs.create_job(
            db,
            settings,
            version=body.version.strip(),
            notes=body.notes,
            use_for_new_installs=body.use_for_new_installs,
            publish_setup=body.publish_setup,
            enc_passphrase=body.enc_passphrase,
            key_id=body.key_id,
            user_id=admin.id,
            username=admin.username,
        )
    except rs.SigningError as exc:
        db.rollback()
        raise _err(exc) from exc
    # The audit row never holds the passphrase or its ciphertext.
    audit.record(
        db,
        request,
        admin,
        "agent_update.sign_job",
        "release_sign_job",
        job.id,
        {
            "version": job.version,
            "use_for_new_installs": job.use_for_new_installs,
            "publish_setup": job.publish_setup,
            "notes": job.notes[:200],
        },
    )
    return _job_out(job)


@router.post("/jobs/{job_id}/cancel", response_model=JobOut)
def cancel_job(job_id: int, request: Request, db: DbDep, admin: SuperAdminDep) -> JobOut:
    _office_only(request)
    job = db.get(ReleaseSignJob, job_id)
    if job is None:
        raise ApiError(404, "not_found", "No such job")
    try:
        rs.cancel(db, job)
    except rs.SigningError as exc:
        raise _err(exc) from exc
    audit.record(db, request, admin, "agent_update.sign_job_cancel", "release_sign_job", job.id, {"state": job.state})
    return _job_out(job)


# ---------------------------------------------------------------------------------------------- the signer


def _signer_limit(request: Request, key: str, limit: tuple[int, float]) -> None:
    wait = _limiter(request).hit(f"signer:{key}", *limit)
    if wait:
        raise ApiError(429, "too_many_requests", "Too many signer requests; try later", {"Retry-After": str(wait)})


def current_signer(request: Request, db: DbDep) -> ReleaseSigner:
    _office_only(request)
    _signer_limit(request, "calls", SIGNER_LIMIT)
    signer = rs.signer_for_token(db, request.headers.get("authorization", ""))
    if signer is None:
        raise ApiError(401, "signer_auth_required", "This signer is not paired (Authorization: Orbit-Signer <token>)")
    return signer


SignerDep = Annotated[ReleaseSigner, Depends(current_signer)]


class PairIn(BaseModel):
    code: str = Field(max_length=32)
    key_n: str = Field(max_length=1024)
    key_e: str = Field(max_length=16)
    host_name: str = Field(default="", max_length=64)
    user_name: str = Field(default="", max_length=64)
    signer_version: str = Field(default="", max_length=32)


class PairOut(BaseModel):
    signer_id: int
    token: str
    key_id: str


@signer_router.post("/pair", response_model=PairOut, status_code=201)
def pair(body: PairIn, request: Request, db: DbDep) -> PairOut:
    _office_only(request)
    _signer_limit(request, "pair", PAIR_LIMIT)
    try:
        paired = rs.pair(db, body.code, body.key_n, body.key_e, body.host_name, body.user_name, body.signer_version)
    except rs.SigningError as exc:
        db.rollback()
        if exc.code == "bad_pair_code":
            audit.record(db, request, None, "agent_update.signer_pair_refused", None, None, {}, username="signer")
        raise _err(exc) from exc
    audit.record(
        db,
        request,
        None,
        "agent_update.signer_paired",
        "release_signer",
        paired.signer.id,
        {
            "key_id": paired.signer.key_id,
            "host": paired.signer.host_name,
            "user": paired.signer.user_name,
            "code_by": paired.code_by,
            "replaced": paired.replaced,
        },
        username="signer",
    )
    return PairOut(signer_id=paired.signer.id, token=paired.token, key_id=paired.signer.key_id)


class HeartbeatIn(BaseModel):
    signer_version: str = Field(default="", max_length=32)
    main_version: str = Field(default="", max_length=32)
    suggested_notes: str = Field(default="", max_length=2000)
    key_has_passphrase: bool | None = None
    problem: str = Field(default="", max_length=2000)
    host_name: str = Field(default="", max_length=64)
    user_name: str = Field(default="", max_length=64)


@signer_router.post("/heartbeat", status_code=204)
def heartbeat(body: HeartbeatIn, db: DbDep, signer: SignerDep) -> Response:
    rs.heartbeat(db, signer, body.model_dump())
    db.commit()
    return Response(status_code=204)


@signer_router.post("/unpair", status_code=204)
def signer_unpair(request: Request, db: DbDep, signer: SignerDep) -> Response:
    rs.unpair(db)
    audit.record(
        db,
        request,
        None,
        "agent_update.signer_unpaired",
        "release_signer",
        signer.id,
        {"by": "signer"},
        username="signer",
    )
    return Response(status_code=204)


class SignerJobOut(BaseModel):
    id: int
    version: str
    notes: str
    use_for_new_installs: bool
    publish_setup: bool
    enc_passphrase: str


@signer_router.post("/jobs/next", response_model=SignerJobOut)
def next_job(db: DbDep, signer: SignerDep) -> Any:
    """The waiting job, now running. Its encrypted passphrase is deleted from the database in this same commit."""
    picked = rs.pick_up(db, signer)
    db.commit()
    if picked is None:
        return Response(status_code=204)
    job, enc = picked
    return SignerJobOut(
        id=job.id,
        version=job.version,
        notes=job.notes,
        use_for_new_installs=job.use_for_new_installs,
        publish_setup=job.publish_setup,
        enc_passphrase=enc,
    )


class ProgressIn(BaseModel):
    step: str = Field(max_length=32)
    state: Literal["waiting", "running", "done", "failed", "skipped"]
    text: str = Field(default="", max_length=2000)


class ProgressOut(BaseModel):
    cancel: bool  # the super admin asked to stop: the signer stops before its next step


def _signer_job(db: DbDep, signer: ReleaseSigner, job_id: int) -> ReleaseSignJob:
    try:
        return rs.signer_job(db, signer, job_id)
    except rs.SigningError as exc:
        raise _err(exc) from exc


@signer_router.post("/jobs/{job_id}/progress", response_model=ProgressOut)
def progress(job_id: int, body: ProgressIn, db: DbDep, signer: SignerDep) -> ProgressOut:
    job = _signer_job(db, signer, job_id)
    try:
        rs.report(db, job, body.step, body.state, body.text)
    except rs.SigningError as exc:
        raise _err(exc) from exc
    signer.last_seen_at = utcnow()
    db.commit()
    return ProgressOut(cancel=bool(job.cancel_requested))


class FinishIn(BaseModel):
    ok: bool
    error_code: str | None = Field(default=None, max_length=32)
    error: str | None = Field(default=None, max_length=2000)


@signer_router.post("/jobs/{job_id}/finish", response_model=ProgressOut)
def finish(job_id: int, body: FinishIn, request: Request, db: DbDep, signer: SignerDep) -> ProgressOut:
    job = _signer_job(db, signer, job_id)
    try:
        locked = rs.finish(db, job, body.ok, body.error_code, body.error)
    except rs.SigningError as exc:
        raise _err(exc) from exc
    db.commit()
    user = db.get(User, job.created_by_id) if job.created_by_id else None
    audit.record(
        db,
        request,
        user,
        "agent_update.sign_job_done" if job.state == rs.DONE else "agent_update.sign_job_failed",
        "release_sign_job",
        job.id,
        {"version": job.version, "state": job.state, "error_code": job.error_code, "error": (job.error or "")[:300]},
        username="signer",
    )
    if locked:
        audit.record(
            db,
            request,
            None,
            "agent_update.signing_locked",
            None,
            None,
            {"reason": "5 wrong passphrases within an hour", "until": str(rs.locked_until(db))},
            username="signer",
        )
    return ProgressOut(cancel=False)


class SignerUploadOut(BaseModel):
    version: str
    result: Literal["uploaded", "already_uploaded"]
    message: str
    key_id: str
    installer_sha256: str
    used_for_new_installs: bool


@signer_router.post("/jobs/{job_id}/release", response_model=SignerUploadOut, status_code=201)
async def upload(
    job_id: int, request: Request, response: Response, db: DbDep, settings: SettingsDep, signer: SignerDep
) -> SignerUploadOut:
    """The signed bundle (application/octet-stream) of a running job. The same checks as Admin > Agent updates >
    Upload release (app/agent_releases.import_release); then "use for new installs" when the job asks for it."""
    job = _signer_job(db, signer, job_id)
    if job.state != rs.RUNNING:
        raise ApiError(409, "job_ended", "This job has already ended.")
    user = db.get(User, job.created_by_id) if job.created_by_id else None
    username = job.created_by or "signer"
    root = ar.ensure_dirs(settings)
    tmp = root / f".upload-{secrets.token_hex(12)}.part"
    kept: str | None = None
    try:
        size = await receive_bundle(request, settings, tmp)
        # Request 142: without "use for new installs", the upload changes nothing on the PCs by itself (see
        # routers/agent_updates.py keep_new_installs); "Roll out to all PCs" on the Releases card does it.
        if not job.use_for_new_installs:
            kept = keep_new_installs(db, settings, user)
        try:
            result = await run_in_threadpool(ar.import_release, db, settings, tmp, username, job.version)
        except ar.ReleaseError as exc:
            db.rollback()
            if kept:
                undo_keep(db, user)
            audit.record(
                db,
                request,
                user,
                "agent_update.release_refused",
                None,
                None,
                {"code": exc.code, "reason": exc.detail[:500], "size_bytes": size, "via": "signer", "job": job.id},
                username="signer",
            )
            raise ApiError(exc.status, exc.code, exc.detail) from exc
    finally:
        tmp.unlink(missing_ok=True)
    detail = upload_audit(result, size) | {"via": "signer", "job": job.id}
    if kept and not ((result.row.platform or "windows") == "windows" and compare_versions(result.version, kept) > 0):
        undo_keep(db, user)
        kept = None
    if kept:
        detail["new_installs_kept"] = kept
    audit.record(
        db, request, user, "agent_update.release_upload", "agent_version", result.row.id, detail, username="signer"
    )
    used = False
    if job.use_for_new_installs and ai.by_version(ai.installer_dirs(settings), result.version) is not None:
        before = ai.installer_setting(db)
        if before != result.version:
            set_setting(db, ai.INSTALLER_VERSION_KEY, result.version, user)
            audit.record(
                db,
                request,
                user,
                "agent_update.installer_version",
                None,
                None,
                {"from": before or None, "to": result.version, "via": "signer"},
                username="signer",
            )
        used = True
    db.refresh(job)
    job.result = {
        "version": result.version,
        "result": "uploaded" if result.created else "already_uploaded",
        "key_id": result.key_id,
        "installer_sha256": result.doc.installer_sha256,
        "used_for_new_installs": used,
    }
    job.updated_at = utcnow()
    db.commit()
    if not result.created:
        response.status_code = 200
    return SignerUploadOut(
        version=result.version,
        result="uploaded" if result.created else "already_uploaded",
        message=upload_message(result),
        key_id=result.key_id,
        installer_sha256=result.doc.installer_sha256,
        used_for_new_installs=used,
    )
