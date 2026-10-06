"""Orbit Setup (Phase 2b, app/setup.py). No user session on any of these routes.

For Orbit Setup.exe on a new PC (the install code is the key):
- GET  /setup/info              branch / room lists, the consent text, the installer package's version and hash, and
                                its signed release (release.json + release.sig), which Setup checks itself
- GET  /setup/package           the installer zip chosen for new installs (it carries the Zabbix PSK and the
                                MeshCentral agent); at most max_uses x 3 downloads per code (counted in the database)
- POST /setup/enroll            the PC's details and its user's consent, after the install, with the PC's update
                                identity (Authorization: Orbit-Agent <id>, from update-id.txt): it binds the
                                enrollment to the PC (app/setup.py). Without it: 426 setup_outdated (Orbit Setup
                                0.2.5 and older)
For the public /get page:
- GET  /setup/download-info     is Orbit Setup.exe on the server (version, size, SHA-256)
- GET  /setup/Orbit-Setup.exe   the file itself (it holds no secrets)
For the tray icon on an installed PC (the update identity the device already has; never a new one):
- GET / POST /agent/details     the PC's details, changed by a Windows administrator there
"""

from __future__ import annotations

import hashlib
import logging
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import FileResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError

from .. import __version__, audit, entrance
from .. import agent_installer as ai
from .. import agent_releases as ar
from .. import setup as st
from ..agent_updates import find_device
from ..deps import DbDep, SettingsDep
from ..errors import ApiError
from ..models import Device, InstallCode, Room, User
from ..schemas import DeviceConsentOut
from ..timeutil import Ts, utcnow
from .agent_updates import _agent_secret, _limit, _status_row

log = logging.getLogger("orbit.setup")

router = APIRouter(tags=["setup"])

CodeQuery = Annotated[str, Query(min_length=1, max_length=40)]
KeyQuery = Annotated[str | None, Query(max_length=128)]


# ---------------------------------------------------------------------------------------------- models


class SetupRoomOut(BaseModel):
    id: int
    name: str
    code: str


class SetupBranchOut(BaseModel):
    id: int
    name: str
    code: str
    rooms: list[SetupRoomOut]


class SetupCodeOut(BaseModel):
    label: str
    expires_at: Ts
    uses_left: int


class SetupDefaultsOut(BaseModel):
    branch_id: int | None
    room_id: int | None


class ConsentSectionOut(BaseModel):
    title: str
    items: list[str]


class ConsentTextOut(BaseModel):
    version: str
    title: str
    sections: list[ConsentSectionOut]
    text: list[str]
    agree: str


class SetupReleaseOut(BaseModel):
    json_b64: str  # release.json, base64 of the exact signed bytes
    sig: str  # release.sig: {"alg": "RSA-PKCS1-SHA256", "key_id": "...", "sig": "<base64>"}


class SetupPackageOut(BaseModel):
    version: str
    sha256: str
    size_bytes: int
    filename: str
    # The signed release that names this zip (Admin > Agent updates > Releases). Orbit Setup checks it with the update
    # key(s) built into it and refuses the installer when it is null or does not match.
    release: SetupReleaseOut | None = None


class OrbitVersionOut(BaseModel):
    version: str


class SetupInfoOut(BaseModel):
    orbit: OrbitVersionOut
    code: SetupCodeOut
    branches: list[SetupBranchOut]
    defaults: SetupDefaultsOut
    consent: ConsentTextOut
    package: SetupPackageOut | None  # null: no installer zip on the server yet
    limits: dict[str, int]


class ConsentIn(BaseModel):
    accepted: bool
    name: str = Field(min_length=1, max_length=st.LIMITS["consent_name"])  # the person who agreed
    version: str = Field(min_length=1, max_length=16)


class EnrollIn(BaseModel):
    code: str = Field(min_length=1, max_length=40)
    device_key: str = Field(min_length=1, max_length=128)
    hostname: str = Field(min_length=1, max_length=128)
    alias: str = Field(min_length=1, max_length=st.LIMITS["alias"])
    branch_id: int
    room_id: int
    assigned_user: str | None = Field(default=None, max_length=st.LIMITS["assigned_user"])
    department: str | None = Field(default=None, max_length=st.LIMITS["department"])
    asset_tag: str | None = Field(default=None, max_length=st.LIMITS["asset_tag"])
    notes: str | None = Field(default=None, max_length=st.LIMITS["notes"])
    consent: ConsentIn


class EnrollOut(BaseModel):
    enrollment_id: int
    device_id: int | None
    state: Literal["waiting", "pending", "approved"]
    counted: bool  # this enroll used one of the code's PCs (Setup again on the same PC doesn't)
    uses_left: int
    message: str


class SetupDownloadOut(BaseModel):
    available: bool
    filename: str
    version: str | None = None
    size_bytes: int | None = None
    sha256: str | None = None
    built_at: Ts | None = None


class PcDetailsOut(BaseModel):
    device_id: int
    hostname: str
    state: Literal["pending", "approved"]
    alias: str | None
    assigned_user: str | None
    department: str | None
    asset_tag: str | None
    notes: str | None
    branch_id: int | None  # pending: the requested room's branch
    room_id: int | None
    # Approved PCs: a room change asked on the PC that IT has not made yet (the PC never moves by itself).
    requested_branch_id: int | None = None
    requested_room_id: int | None = None
    branches: list[SetupBranchOut]
    consent: DeviceConsentOut | None
    limits: dict[str, int]


class PcDetailsIn(BaseModel):
    device_key: str = Field(min_length=1, max_length=128)
    alias: str = Field(min_length=1, max_length=st.LIMITS["alias"])
    assigned_user: str | None = Field(default=None, max_length=st.LIMITS["assigned_user"])
    department: str | None = Field(default=None, max_length=st.LIMITS["department"])
    asset_tag: str | None = Field(default=None, max_length=st.LIMITS["asset_tag"])
    notes: str | None = Field(default=None, max_length=st.LIMITS["notes"])
    branch_id: int | None = None  # with room_id; both null / missing = keep the room
    room_id: int | None = None


# ---------------------------------------------------------------------------------------------- helpers


def _api_error(exc: st.SetupError) -> ApiError:
    return ApiError(exc.status, exc.code, exc.detail)


def _too_many(wait: int, detail: str) -> ApiError:
    return ApiError(429, "too_many_requests", detail, {"Retry-After": str(wait)})


def _checked_code(
    request: Request, db: DbDep, raw: str, device_key: str | None = None, identity: str | None = None
) -> tuple[InstallCode, User]:
    """The install code from Orbit Setup, checked and rate-limited. Returns (code, its creator). Every call counts
    towards ALL_CALLS, which alone makes guessing a 40-bit code take centuries. Wrong codes also count towards a
    budget for all PCs together (never per IP: every PC comes from the VirtualBox NAT address); while it is used up,
    wrong codes wait but valid codes keep working (B8), and the moment it runs out raises one warning event an hour.
    device_key + identity (enroll only): a PC that already enrolled with this code may send its details again when
    the code is used up."""
    lim = entrance.limiter(request, st.limiter_for(request.app.state))  # outside: own buckets (app/entrance.py)
    wait = lim.hit("setup:all", *st.ALL_CALLS)
    if wait:
        raise _too_many(wait, "Too many tries with install codes just now. Wait a few minutes, then try again.")
    normalized = st.normalize_code(raw)
    code = st.find_code(db, normalized) if normalized else None
    if code is None:
        wait = lim.blocked("setup:wrong", *st.WRONG_GLOBAL)
        if wait:
            raise _too_many(wait, "Too many tries with install codes just now. Wait a few minutes, then try again.")
        same = hashlib.sha256((normalized or raw.strip().upper()).encode()).hexdigest()[:32]
        wait = lim.hit(f"setup:wrong:{same}", *st.WRONG_SAME)
        if wait:
            raise _too_many(wait, "This code was tried too often. Check it, wait a few minutes, then try again.")
        lim.hit("setup:wrong", *st.WRONG_GLOBAL)
        log.warning("Orbit Setup: wrong install code")
        if lim.blocked("setup:wrong", *st.WRONG_GLOBAL) and st.note_code_guessing(db, utcnow()):
            log.warning("Orbit Setup: the wrong-code budget is used up (someone may be guessing codes)")
        raise _api_error(st.unknown_code())
    wait = lim.hit(f"setup:code:{code.id}", *st.PER_CODE)
    if wait:
        raise _too_many(wait, "Too many requests with this install code. Wait a few minutes, then try again.")
    rerun = (
        code.uses >= code.max_uses
        and bool(device_key and identity)
        and st.enrolled_before(db, code, device_key or "", identity or "")
    )
    try:
        creator = st.check_code(db, code, utcnow(), rerun=rerun)
    except st.SetupError as exc:
        raise _api_error(exc) from exc
    return code, creator


SETUP_OUTDATED = (
    "This Orbit Setup is too old for this Orbit server, so the PC's details were not sent. Orbit is installed and the "
    "PC shows under Pending. Get the newest Orbit Setup from the Orbit download page and run it again."
)


def _setup_identity(request: Request) -> str:
    """The SHA-256 of the PC's update identity that Orbit Setup sends with enroll (it runs as admin after the install
    and reads update-id.txt). None sent: an Orbit Setup from before identities (0.2.5 and older): 426."""
    if not request.headers.get("authorization", "").strip():
        raise ApiError(426, "setup_outdated", SETUP_OUTDATED)
    return st.identity_hash(_agent_secret(request))


def _single_line(value: str, field: str) -> str:
    try:
        text = st.clean_text(value, field)
    except st.SetupError as exc:
        raise _api_error(exc) from exc
    if text is None:
        raise ApiError(422, "validation_error", f"{field}: must not be empty")
    return text


def _details(body: EnrollIn | PcDetailsIn) -> dict[str, str | None]:
    try:
        return {
            "alias": _single_line(body.alias, "alias"),
            "assigned_user": st.clean_text(body.assigned_user, "assigned_user"),
            "department": st.clean_text(body.department, "department"),
            "asset_tag": st.clean_text(body.asset_tag, "asset_tag"),
            "notes": st.clean_text(body.notes, "notes", multiline=True),
        }
    except st.SetupError as exc:
        raise _api_error(exc) from exc


def _invalid_room() -> ApiError:
    return ApiError(422, "invalid_room", "Choose a branch and a room from the list.")


# ---------------------------------------------------------------------------------------------- Orbit Setup.exe


@router.get("/setup/info", response_model=SetupInfoOut)
def setup_info(request: Request, db: DbDep, settings: SettingsDep, code: CodeQuery) -> SetupInfoOut:
    # A device_key (Orbit Setup again on an installed PC sends one) no longer lets a used-up code through (B6).
    c, creator = _checked_code(request, db, code)
    groups = st.offered_rooms(db, c, creator)
    f = ai.chosen(db, settings).file
    release = ar.setup_release(f) if f is not None else None
    return SetupInfoOut(
        orbit=OrbitVersionOut(version=__version__),
        code=SetupCodeOut(label=c.label, expires_at=c.expires_at, uses_left=max(0, c.max_uses - c.uses)),
        branches=[SetupBranchOut.model_validate(b) for b in st.branches_out(groups)],
        defaults=SetupDefaultsOut(**st.defaults_for(c, groups)),
        consent=ConsentTextOut.model_validate(st.consent_text()),
        package=(
            SetupPackageOut(
                version=f.version,
                sha256=f.sha256,
                size_bytes=f.size_bytes,
                filename=f.filename,
                release=SetupReleaseOut(**release) if release is not None else None,
            )
            if f is not None
            else None
        ),
        limits=dict(st.LIMITS),
    )


@router.get("/setup/package")
def setup_package(
    request: Request, db: DbDep, settings: SettingsDep, code: CodeQuery, device_key: KeyQuery = None
) -> FileResponse:
    # A used-up or expired code never downloads the package again, whatever device_key comes with it (B6).
    c, _ = _checked_code(request, db, code)
    f = ai.chosen(db, settings).file
    if f is None:
        raise ApiError(404, "no_installer", "The Orbit server has no installer package yet. Ask IT to upload it.")
    wait = entrance.limiter(request, request.app.state.agent_limiter).hit("installer:global", *ai.GLOBAL_LIMIT)
    if wait:
        raise _too_many(wait, "Too many installer downloads just now. Wait a few minutes, then try again.")
    if not st.count_download(db, c):
        db.rollback()
        raise ApiError(
            429,
            "too_many_requests",
            "This install code has downloaded the installer too often. Ask IT for a new code.",
            {"Retry-After": "3600"},
        )
    detail: dict[str, Any] = {"version": f.version, "filename": f.filename, "via": "setup", "code_id": c.id}
    if device_key and device_key.strip():
        detail["device_key"] = device_key.strip()[:128]
    audit.record(db, request, None, "agent.installer_download", None, None, detail, username=st.setup_actor(c))
    return FileResponse(f.path, media_type="application/zip", filename=f.filename)


ENROLL_MESSAGES = {
    "waiting": "Done. This PC appears on the Orbit dashboard under Pending within about 2 minutes. IT approves it "
    "there.",
    "pending": "Done. This PC is waiting on the Orbit dashboard under Pending. IT approves it there.",
    "approved": "Done. This PC was already approved on the Orbit dashboard: the consent and any missing details were "
    "saved.",
}


def _enroll_refused(
    db: DbDep, request: Request, c: InstallCode, exc: st.IdentityMismatchError, device_key: str, hostname: str
) -> None:
    """Audit an enroll refused for its identity; the device's update status shows the mismatch like the updater's."""
    if exc.device_id is not None:
        row = st.update_status(db, exc.device_id)
        if row is not None:
            row.identity_mismatch_at = utcnow()
    log.warning("Orbit Setup enroll refused for %s: identity mismatch (code …%s)", device_key, c.hint)
    audit.record(
        db,
        request,
        None,
        "setup.enroll_refused",
        "device" if exc.device_id is not None else "enrollment",
        exc.device_id if exc.device_id is not None else exc.enrollment_id,
        {
            "reason": exc.code,
            "code_id": c.id,
            "label": c.label,
            "hostname": hostname,
            "device_key": device_key,
        },
        username=st.setup_actor(c),
    )


@router.post("/setup/enroll", response_model=EnrollOut)
def setup_enroll(body: EnrollIn, request: Request, db: DbDep) -> EnrollOut:
    device_key = _single_line(body.device_key, "device_key")
    identity = _setup_identity(request)
    c, creator = _checked_code(request, db, body.code, device_key, identity)
    if not body.consent.accepted or body.consent.version != st.CONSENT_VERSION:
        raise ApiError(
            422,
            "consent_required",
            "The PC's user must read and accept the consent first."
            if not body.consent.accepted
            else "The consent text has changed. Show it again and ask the PC's user to accept it.",
        )
    consent_name = _single_line(body.consent.name, "consent_name")
    room = st.find_offered_room(st.offered_rooms(db, c, creator), body.branch_id, body.room_id)
    if room is None:
        raise _invalid_room()
    hostname = _single_line(body.hostname, "hostname")
    details = _details(body)
    code_id, room_id = c.id, room.id
    for attempt in (1, 2):
        try:
            result = st.enroll(
                db,
                c,
                device_key=device_key,
                identity=identity,
                hostname=hostname,
                room=room,
                details=details,
                consent_name=consent_name,
                now=utcnow(),
            )
            break
        except st.IdentityMismatchError as exc:
            db.rollback()
            _enroll_refused(db, request, c, exc, device_key, hostname)
            raise _api_error(exc) from exc
        except st.SetupError as exc:
            db.rollback()
            raise _api_error(exc) from exc
        except IntegrityError:
            # Two first enrolls of the same PC at once: the other one made the row; this one updates it.
            db.rollback()
            if attempt == 2:
                raise
            c = db.get(InstallCode, code_id)  # type: ignore[assignment]
            room = db.get(Room, room_id)  # type: ignore[assignment]
            if c is None or room is None:
                raise _api_error(st.unknown_code()) from None
    e, d = result.enrollment, result.device
    audit.record(
        db,
        request,
        None,
        "setup.enroll",
        "device" if d is not None else "enrollment",
        d.id if d is not None else e.id,
        {
            "code_id": c.id,
            "label": c.label,
            "hostname": hostname,
            "device_key": device_key,
            "alias": details["alias"],
            "branch_id": room.branch_id,
            "room_id": room.id,
            "room": st.room_label(room),
            "counted": result.counted,
            "state": result.state,
            "changed": result.changed,
            "consent_version": st.CONSENT_VERSION,
        },
        username=st.setup_actor(c),
        commit=False,
    )
    db.commit()
    return EnrollOut(
        enrollment_id=e.id,
        device_id=d.id if d is not None else None,
        state=result.state,  # type: ignore[arg-type]
        counted=result.counted,
        uses_left=max(0, c.max_uses - c.uses),
        message=ENROLL_MESSAGES[result.state],
    )


# ---------------------------------------------------------------------------------------------- the public /get page


@router.get("/setup/download-info", response_model=SetupDownloadOut)
def setup_download_info(settings: SettingsDep) -> SetupDownloadOut:
    f = st.latest_setup_exe(settings.agent_installer_dir)
    if f is None:
        return SetupDownloadOut(available=False, filename=st.SETUP_EXE_NAME)
    return SetupDownloadOut(
        available=True,
        filename=st.SETUP_EXE_NAME,
        version=f.version,
        size_bytes=f.size_bytes,
        sha256=f.sha256,
        built_at=f.built_at,
    )


@router.get("/setup/Orbit-Setup.exe", response_model=None)
def setup_exe(request: Request, settings: SettingsDep) -> Response:
    """The file a browser saves: plain-text errors, because a person sees them, not a program."""
    f = st.latest_setup_exe(settings.agent_installer_dir)
    if f is None:
        return PlainTextResponse(st.SETUP_EXE_MISSING, status_code=404)
    wait = st.limiter_for(request.app.state).hit("setup:exe", *st.EXE_DOWNLOADS)
    if wait:
        return PlainTextResponse(
            "Too many downloads just now. Wait a few minutes, then try again.",
            status_code=429,
            headers={"Retry-After": str(wait)},
        )
    return FileResponse(f.path, media_type="application/octet-stream", filename=st.SETUP_EXE_NAME)


# ---------------------------------------------------------------------------------------------- the tray icon


def _pc_device(request: Request, db: DbDep, device_key: str) -> Device:
    """The PC behind the update identity (401 / 403 / 404 / 429 like the update check). Only devices with the Orbit
    agent, and only with the identity the device already has (made by its updater or Orbit Setup's enroll): this
    route never claims one (B1), so a device_key alone (on a sticker, or guessable) is worth nothing here."""
    secret = _agent_secret(request)
    _limit(request, f"details:{device_key}", st.PC_DETAILS)
    d = find_device(db, device_key)
    if d is None or not st.enrollable(d):
        raise ApiError(
            404,
            "unknown_device",
            "Orbit doesn't know this PC yet. Wait a few minutes after the install, then try again.",
        )
    _status_row(db, request, d, secret, claim=False)
    return d


@router.get("/agent/details", response_model=PcDetailsOut)
def get_pc_details(
    request: Request, db: DbDep, device_key: Annotated[str, Query(min_length=1, max_length=128)]
) -> PcDetailsOut:
    d = _pc_device(request, db, device_key)
    db.commit()
    return PcDetailsOut.model_validate(st.pc_details(db, d))


@router.post("/agent/details", response_model=PcDetailsOut)
def post_pc_details(body: PcDetailsIn, request: Request, db: DbDep) -> PcDetailsOut:
    d = _pc_device(request, db, body.device_key)
    details = _details(body)
    room: Room | None = None
    if body.room_id is not None or body.branch_id is not None:
        room = db.get(Room, body.room_id) if body.room_id is not None else None
        if room is None or (body.branch_id is not None and room.branch_id != body.branch_id):
            raise _invalid_room()
    changes = st.pc_update(db, d, details, room, utcnow())
    if changes:
        audit.record(
            db,
            request,
            None,
            "device.update",
            "device",
            d.id,
            {"via": "pc", "hostname": d.hostname, "changes": changes},
            username=st.PC_ACTOR,
            commit=False,
        )
    db.commit()
    db.refresh(d)
    return PcDetailsOut.model_validate(st.pc_details(db, d))
