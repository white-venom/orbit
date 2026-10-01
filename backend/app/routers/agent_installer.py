"""Agent installer download for PCs without the Orbit agent ("Install agent" on the dashboard).

- GET  /agent-installer            what new installs get now (devices.install)
- GET  /agent-installer/download   the zip: with a session (devices.install), or ?token=<1-hour link>
- POST /agent-installer/link       a 1-hour download link for a browser on the PC itself (devices.install)
The version is the one chosen for new installs (Admin > Agent updates > Releases), else the newest. Super admins
may ask for another version (?version= / {"version"}) from the release history. Every download and every link is
audited. See app/agent_installer.py for the rules. devices.install ("Install Orbit on PCs") is its own right since
Phase 2b; approving and editing devices stays devices.manage.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .. import agent_installer as ai
from .. import agent_updates as au
from .. import audit
from ..deps import DbDep, SettingsDep, current_user, require_permission, session_user
from ..errors import ApiError, forbidden, not_found
from ..models import Device, User
from ..permissions import has_permission
from ..scope import Scope
from ..timeutil import Ts, iso, utcnow
from ..views import device_query

router = APIRouter(prefix="/agent-installer", tags=["agent-installer"])
PERMISSION = "devices.install"
ManageDep = Annotated[User, Depends(require_permission(PERMISSION))]


class AgentInstallerOut(BaseModel):
    available: bool
    version: str | None = None
    filename: str | None = None
    size_bytes: int | None = None
    sha256: str | None = None
    built_at: Ts | None = None
    reason: str | None = None  # plain English, when available is false
    chosen: bool = False  # a super admin picked this version for new installs (else: the newest)
    signed: bool = False  # it comes with a signed release (Orbit Setup refuses an installer without one)
    warning: str | None = None  # the chosen version's zip is gone: new installs get the newest


class InstallerLinkIn(BaseModel):
    device_id: int | None = None  # the PC the dialog was opened for (audit only)
    version: str | None = Field(default=None, max_length=32)  # super admins: another version from the history


class InstallerLinkOut(BaseModel):
    url: str  # relative: /api/agent-installer/download?token=…  (the dashboard adds an address the PC can reach)
    expires_at: Ts
    version: str
    filename: str


def _limit(request: Request, key: str, limit: tuple[int, float]) -> None:
    lim = request.app.state.agent_limiter
    wait = lim.hit(key, *limit)
    if wait:
        raise ApiError(
            429, "too_many_requests", "Too many installer downloads; try again later", {"Retry-After": str(wait)}
        )


def _device(db: DbDep, user: User, device_id: int | None) -> Device | None:
    """The PC the dialog was opened for, when the user may see it (404 otherwise)."""
    if device_id is None:
        return None
    d = db.scalars(device_query().where(Device.id == device_id)).unique().one_or_none()
    if d is None or not Scope.for_user(db, user).sees_device(d):
        raise not_found("Device")
    return d


def _detail(f: ai.InstallerFile, d: Device | None, via: str, **extra: object) -> dict[str, object]:
    out: dict[str, object] = {"version": f.version, "filename": f.filename, "via": via, "source": f.source, **extra}
    if d is not None:
        out["hostname"] = d.hostname
    return out


def _file_response(f: ai.InstallerFile) -> FileResponse:
    # FileResponse sends Content-Length and "Content-Disposition: attachment; filename=…".
    return FileResponse(f.path, media_type="application/zip", filename=f.filename)


def _pick(db: DbDep, settings: SettingsDep, user: User, version: str | None) -> ai.InstallerFile:
    """The zip new installs get, or (super admins only) the version asked for. 404 no_installer when missing."""
    if version:
        if user.role != "super_admin":
            raise forbidden("Only a super admin can pick another installer version")
        if au.parse_version(version) is None:
            raise ApiError(422, "validation_error", "version must look like 1.2.3")
        f = ai.by_version(ai.installer_dirs(settings), version)
        if f is None:
            raise ApiError(404, "no_installer", f"The installer {version} is not on the Orbit server.")
        return f
    f = ai.chosen(db, settings).file
    if f is None:
        raise ApiError(404, "no_installer", ai.NO_INSTALLER)
    return f


@router.get("", response_model=AgentInstallerOut)
def installer_info(db: DbDep, settings: SettingsDep, _: ManageDep) -> AgentInstallerOut:
    choice = ai.chosen(db, settings)
    f = choice.file
    if f is None:
        return AgentInstallerOut(available=False, reason=ai.NO_INSTALLER, warning=choice.warning)
    return AgentInstallerOut(
        available=True,
        version=f.version,
        filename=f.filename,
        size_bytes=f.size_bytes,
        sha256=f.sha256,
        built_at=f.built_at,
        chosen=bool(choice.setting) and choice.warning is None,
        signed=f.has_release,
        warning=choice.warning,
    )


@router.post("/link", response_model=InstallerLinkOut)
def make_link(
    body: InstallerLinkIn, request: Request, db: DbDep, settings: SettingsDep, user: ManageDep
) -> InstallerLinkOut:
    d = _device(db, user, body.device_id)
    f = _pick(db, settings, user, body.version)
    _limit(request, f"installer:user:{user.id}", ai.USER_LIMIT)
    now = utcnow()
    link_id = uuid.uuid4().hex[:16]
    token = ai.make_link_token(settings, f, user.id, d.id if d else None, now, link_id)
    expires = now + ai.LINK_TTL
    audit.record(
        db,
        request,
        user,
        "agent.installer_link",
        "device" if d else None,
        d.id if d else None,
        _detail(f, d, "link", link_id=link_id, expires_at=iso(expires)),
    )
    return InstallerLinkOut(
        url=f"/api/agent-installer/download?token={token}", expires_at=expires, version=f.version, filename=f.filename
    )


@router.get("/download")
def download(
    request: Request,
    db: DbDep,
    settings: SettingsDep,
    token: Annotated[str | None, Query(max_length=4096)] = None,
    device_id: int | None = None,
    version: Annotated[str | None, Query(max_length=32)] = None,
) -> FileResponse:
    if token is not None:
        return _download_with_link(request, db, settings, token)
    # No link: a signed-in user with devices.install (the dashboard's "Download installer" button).
    user = current_user(session_user(request, db, settings))
    if not has_permission(user, PERMISSION):
        raise forbidden(f"Missing permission: {PERMISSION}")
    d = _device(db, user, device_id)
    f = _pick(db, settings, user, version)
    _limit(request, "installer:global", ai.GLOBAL_LIMIT)
    _limit(request, f"installer:user:{user.id}", ai.USER_LIMIT)
    audit.record(
        db,
        request,
        user,
        "agent.installer_download",
        "device" if d else None,
        d.id if d else None,
        _detail(f, d, "dashboard"),
    )
    return _file_response(f)


def _download_with_link(request: Request, db: DbDep, settings: SettingsDep, token: str) -> FileResponse:
    """A browser on the PC itself, without a dashboard login: the link's signature, expiry and version decide."""
    try:
        claims = ai.read_link_token(settings, token)
    except ai.LinkError as exc:
        raise ApiError(403, exc.code, exc.detail) from exc
    # The link stops working when the person who made it is disabled or loses the right.
    try:
        maker = db.get(User, int(claims["sub"]))
    except (TypeError, ValueError):
        maker = None
    if maker is None or not maker.is_active or not has_permission(maker, PERMISSION):
        raise ApiError(
            403, "link_revoked", "This download link no longer works. Make a new one on the Orbit dashboard."
        )
    f = ai.by_version(ai.installer_dirs(settings), str(claims["ver"]))
    if f is None:
        raise ApiError(
            404,
            "no_installer",
            f"The installer {claims['ver']} from this link is no longer on the Orbit server. "
            "Make a new link on the Orbit dashboard.",
        )
    _limit(request, "installer:global", ai.GLOBAL_LIMIT)
    _limit(request, f"installer:link:{claims['jti']}", ai.LINK_DOWNLOADS)
    dev = claims.get("dev")
    d = db.get(Device, dev) if isinstance(dev, int) else None
    audit.record(
        db,
        request,
        maker,
        "agent.installer_download",
        "device" if d else None,
        d.id if d else None,
        _detail(f, d, "link", link_id=str(claims["jti"])),
    )
    return _file_response(f)
