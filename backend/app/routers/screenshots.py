"""Phase 2 control API: screenshots (req 17).

- POST /devices/{id}/screenshot   take a picture of every signed-in session (control action; audited; step-up)
- GET  /devices/{id}/screenshots  the pictures of a device, newest first (+ one job's live status)
- GET  /screenshots/{id}/image    one picture's bytes (audited on every view; never cached)
- POST /agent/screenshots         the PC uploads a picture with the job's one-time token (no user session)
"""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import select

from .. import screenshots as shots
from ..control import ControlTarget, record_control, require_device_control
from ..deps import DbDep, ScopeDep, SettingsDep, require_permission
from ..errors import ApiError, not_found
from ..jobs import create_job, finish_target, target_by_token
from ..models import ControlJob, ControlJobTarget, Device, Screenshot, User
from ..schemas import ScreenshotJobOut, ScreenshotListOut, ScreenshotOut, TakeScreenshotOut
from ..scope import Scope
from ..timeutil import utcnow
from ..views import device_query

router = APIRouter(tags=["screenshots"])

TakeDep = Annotated[ControlTarget, Depends(require_device_control("remote.screenshot"))]
ViewDep = Annotated[User, Depends(require_permission("remote.screenshot"))]


def _seen_device(db: DbDep, scope: Scope, device_id: int) -> Device:
    """The device if the user may see it (remote.screenshot users still follow the normal view scope)."""
    d = db.scalars(device_query().where(Device.id == device_id)).unique().one_or_none()
    if d is None or not scope.sees_device(d):
        raise not_found("Device")
    return d


def _skip_notes(output: str | None) -> list[str]:
    """The PC's skip notes from a finished target's output ("0 picture(s). session 1: …; session 3: …")."""
    if not output or ". " not in output:
        return []
    return [s.strip() for s in output.split(". ", 1)[1].split("; ") if s.strip()]


def _row_out(r: Screenshot) -> ScreenshotOut:
    return ScreenshotOut(
        id=r.id,
        job_id=r.job_id,
        session_id=r.session_id,
        username=r.username,
        taken_at=r.taken_at,
        taken_by=r.taken_by or None,
        width=r.width,
        height=r.height,
        size_bytes=r.size_bytes,
        mime=r.mime,
    )


# ---- take (control action) ------------------------------------------------------------------------------------


@router.post("/devices/{device_id}/screenshot", response_model=TakeScreenshotOut)
def take_screenshot(target: TakeDep, request: Request, db: DbDep, settings: SettingsDep) -> TakeScreenshotOut:
    device = target.device
    record_control(db, request, target.user, "remote.screenshot", device, "ok", commit=False)
    title = f"Screenshot of {device.hostname}"[:255]
    if settings.data_source == "demo":
        # No PC in demo mode: make a placeholder picture per session and finish the job at once.
        job = create_job(db, kind=shots.KIND, title=title, devices=[device], user=target.user, commit=False)
        t = job.targets[0]
        t.status, t.started_at = "running", utcnow()
        shots.make_demo_screenshots(db, device, job, t, target.user.username)
        db.commit()
        return TakeScreenshotOut(job_id=job.id)
    job = create_job(
        db, kind=shots.KIND, title=title, devices=[device], user=target.user, expires_in=timedelta(minutes=10)
    )
    return TakeScreenshotOut(job_id=job.id)


# ---- view -----------------------------------------------------------------------------------------------------


@router.get("/devices/{device_id}/screenshots", response_model=ScreenshotListOut)
def list_screenshots(
    device_id: int,
    db: DbDep,
    scope: ScopeDep,
    _: ViewDep,
    job_id: Annotated[int | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 60,
) -> ScreenshotListOut:
    device = _seen_device(db, scope, device_id)
    rows = db.scalars(
        select(Screenshot)
        .where(Screenshot.device_id == device.id)
        .order_by(Screenshot.taken_at.desc(), Screenshot.id.desc())
        .limit(limit)
    ).all()
    job = None
    if job_id is not None:
        j = db.get(ControlJob, job_id)
        if j is not None and j.kind == shots.KIND:
            t = db.scalar(
                select(ControlJobTarget).where(ControlJobTarget.job_id == j.id, ControlJobTarget.device_id == device.id)
            )
            if t is not None:
                job = ScreenshotJobOut(
                    id=j.id,
                    status=j.status,
                    target_status=t.status,
                    reason=t.reason,
                    taken=shots.count_for_job(db, j.id),
                    skipped=_skip_notes(t.output) if t.status == "ok" else [],
                )
    return ScreenshotListOut(as_of=utcnow(), items=[_row_out(r) for r in rows], job=job)


@router.get("/screenshots/{shot_id}/image")
def screenshot_image(shot_id: int, request: Request, db: DbDep, scope: ScopeDep, user: ViewDep) -> Response:
    shot = db.get(Screenshot, shot_id)
    if shot is None:
        raise not_found("Screenshot")
    device = db.get(Device, shot.device_id)
    if device is None or not scope.sees_device(device):
        raise not_found("Screenshot")
    record_control(db, request, user, "remote.screenshot_view", device, "ok", detail={"screenshot_id": shot.id})
    # no-store is already added by the API middleware; the correct type + nosniff keep the browser honest.
    return Response(content=bytes(shot.data or b""), media_type=shot.mime or "image/jpeg")


# ---- the PC uploads its pictures (one-time token, no user session) --------------------------------------------


@router.post("/agent/screenshots", status_code=204)
async def upload_screenshot(
    request: Request,
    db: DbDep,
    token: Annotated[str, Query(min_length=8, max_length=200)],
    session: Annotated[int | None, Query()] = None,
    user: Annotated[str | None, Query(max_length=128)] = None,
    status: Annotated[str | None, Query(max_length=32)] = None,
    done: Annotated[int | None, Query()] = None,
    w: Annotated[int | None, Query(ge=0, le=100000)] = None,
    h: Annotated[int | None, Query(ge=0, le=100000)] = None,
    skip: Annotated[list[str], Query()] = [],  # noqa: B006 (FastAPI reads the default; it is never mutated)
) -> Response:
    t = target_by_token(db, token, [shots.KIND])
    if t is None:
        # A used-up, wrong or expired token: nothing to attach the upload to.
        raise ApiError(403, "invalid_token", "This screenshot upload link is not valid any more")

    if done:
        n = shots.count_for_job(db, t.job_id)
        summary = f"{n} picture(s)."
        notes = [s.strip() for s in skip if s.strip()][:MAX_SKIP_NOTES]
        if notes:
            summary += " " + "; ".join(notes)
        finish_target(db, t, "ok", output=summary[:8000])
        db.commit()
        return Response(status_code=204)

    if status and status.lower() != "captured":
        # A session with no picture (disconnected, lock screen, secure desktop): recorded in the done summary.
        return Response(status_code=204)

    ctype = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if ctype not in shots.ALLOWED_MIME:
        raise ApiError(415, "unsupported_media_type", "Upload the picture as image/jpeg or image/png")
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > shots.MAX_IMAGE_BYTES:
        raise ApiError(413, "payload_too_large", "The picture is larger than 2 MB")
    body = await request.body()
    if not body:
        raise ApiError(422, "validation_error", "No picture in the upload")
    if len(body) > shots.MAX_IMAGE_BYTES:
        raise ApiError(413, "payload_too_large", "The picture is larger than 2 MB")

    if shots.count_for_job(db, t.job_id) >= shots.MAX_PER_TOKEN:
        finish_target(db, t, "ok", output=f"{shots.MAX_PER_TOKEN} pictures (upload limit reached)")
        db.commit()
        return Response(status_code=204)
    if shots.has_session_shot(db, t.job_id, session):
        # One picture per session: ignore a repeat instead of failing the PC's run.
        return Response(status_code=204)

    width, height = shots.picture_size(body, w, h)  # from the picture itself (lab bug L8: was always 0 x 0)
    db.add(
        Screenshot(
            device_id=t.device_id,
            job_id=t.job_id,
            session_id=session,
            username=(user or None) and user[:128],
            taken_at=utcnow(),
            taken_by=(t.job.created_by or "")[:64],
            width=width,
            height=height,
            size_bytes=len(body),
            mime=shots.ALLOWED_MIME[ctype],
            data=body,
        )
    )
    shots.prune_old(db)
    db.commit()
    return Response(status_code=204)


MAX_SKIP_NOTES = 20
