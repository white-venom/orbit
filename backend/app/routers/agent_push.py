"""Install Orbit on a PC by its IP, without touching that PC ("Install Orbit by IP", app/push_install.py).

- GET  /agent-push/relays?target=<ip>   relay PCs that can push for the first target (devices.install)
- POST /agent-push                       make the push job (devices.install + "Confirm it's you")
- GET  /agent/push-installer?token=      the installer zip, for the relay's SYSTEM script (one-time, 15-minute token)

The relay is an approved Windows PC with the Orbit agent and a MeshCentral link, online now, in the user's manage
scope. The target PCs are raw IPs / hostnames (they have no Orbit device yet, so the job's single device is the
relay; the per-PC results are in that job's output). The Windows admin credentials are typed each time and never
stored (see app/push_install.py).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import agent_installer as ai
from .. import audit
from .. import push_install as push
from ..control import record_control
from ..deps import DbDep, ScopeDep, SettingsDep, UserDep, check_step_up
from ..errors import ApiError, forbidden, not_found
from ..jobs import create_job
from ..linux import is_linux
from ..models import Device, MeshNode, User
from ..permissions import has_permission
from ..security import TokenExpiredError
from ..timeutil import Ts, utcnow
from ..views import device_list_query
from .jobs import JobOut, job_out

router = APIRouter(tags=["agent-push"])
agent_router = APIRouter(tags=["agent-push"])
PERMISSION = "devices.install"

# One global cap on installer downloads for pushes (behind NAT every PC shares an IP, so never per IP).
GLOBAL_DOWNLOAD_LIMIT = (300, 600.0)


class RelayOut(BaseModel):
    id: int
    hostname: str
    primary_ip: str | None
    branch_name: str | None
    room_name: str | None
    online: bool
    same_subnet: bool  # it has an address in the first target's /24


class RelayListOut(BaseModel):
    items: list[RelayOut]
    suggested_id: int | None
    as_of: Ts


class PushIn(BaseModel):
    targets: list[str] = Field(min_length=1)
    username: str = Field(min_length=1, max_length=256)
    password: str = Field(min_length=1, max_length=256)
    relay_id: int | None = None


def _require_install(user: User) -> None:
    if not has_permission(user, PERMISSION):
        raise forbidden(f"Missing permission: {PERMISSION}")


def _eligible_relays(db: DbDep, scope: ScopeDep) -> list[Device]:
    """Approved Windows PCs with the Orbit agent, a MeshCentral link and in the user's manage scope."""
    q = device_list_query().where(
        Device.state == "approved",
        Device.type.in_(push.RELAY_TYPES),
        Device.discovered_by == "agent",
        Device.mesh_node_id.is_not(None),
    )
    mf = scope.manage_filter()
    if mf is not None:
        q = q.where(mf)
    devices = [d for d in db.scalars(q.order_by(Device.hostname)).unique() if not is_linux(d)]
    nodes = [d.mesh_node_id for d in devices if d.mesh_node_id]
    online: dict[str, bool] = {}
    if nodes:
        online = {n.node_id: n.online for n in db.scalars(select(MeshNode).where(MeshNode.node_id.in_(nodes)))}
    for d in devices:
        d._push_online = bool(d.mesh_node_id and online.get(d.mesh_node_id, False))  # type: ignore[attr-defined]
    return devices


@router.get("/agent-push/relays", response_model=RelayListOut)
def list_relays(
    db: DbDep, user: UserDep, scope: ScopeDep, target: Annotated[str, Query(max_length=253)] = ""
) -> RelayListOut:
    _require_install(user)
    first = ""
    if target.strip():
        try:
            first = push.normalize_target(target)
        except push.TargetError:
            first = ""
    relays = _eligible_relays(db, scope)
    online = [d for d in relays if getattr(d, "_push_online", False)]
    suggested = push.suggest_relay(online, first) if first and online else (online[0] if online else None)
    items = [
        RelayOut(
            id=d.id,
            hostname=d.hostname,
            primary_ip=d.primary_ip,
            branch_name=d.room.branch.name if d.room is not None else None,
            room_name=d.room.name if d.room is not None else None,
            online=bool(getattr(d, "_push_online", False)),
            same_subnet=bool(first) and push.same_subnet(d, first),
        )
        for d in relays
    ]
    # Online, same-subnet relays first, so the picker shows the best choice at the top.
    items.sort(key=lambda r: (not r.online, not r.same_subnet, r.hostname.lower()))
    return RelayListOut(items=items, suggested_id=suggested.id if suggested else None, as_of=utcnow())


@router.post("/agent-push", response_model=JobOut, status_code=201)
def push_install_by_ip(body: PushIn, request: Request, db: DbDep, user: UserDep, scope: ScopeDep) -> JobOut:
    _require_install(user)
    try:
        targets = push.parse_targets(body.targets)
    except push.TargetError as exc:
        raise ApiError(422, "validation_error", str(exc)) from exc
    username = body.username.strip()
    if not username:
        raise ApiError(422, "validation_error", "Give the Windows admin username")

    relays = {d.id: d for d in _eligible_relays(db, scope)}
    if body.relay_id is not None:
        relay = relays.get(body.relay_id)
        if relay is None:
            # Distinguish "can't use this one" from "doesn't exist / outside your scope".
            exists = db.get(Device, body.relay_id)
            if exists is None or not scope.sees_device(exists):
                raise not_found("Relay PC")
            raise ApiError(
                409,
                "bad_relay",
                "That PC can't be a relay: it needs the Orbit agent, a remote-control link and your manage rights.",
            )
    else:
        relay = push.suggest_relay([d for d in relays.values() if getattr(d, "_push_online", False)], targets[0])
        if relay is None:
            raise ApiError(
                409, "no_relay", "No online Orbit PC can reach those targets. Pick a relay PC on their network."
            )

    if not getattr(relay, "_push_online", False):
        raise ApiError(409, "relay_offline", f"{relay.hostname} is not connected right now; pick an online relay PC.")
    busy = push.active_push_relay_ids(db)
    if relay.id in busy:
        raise ApiError(409, "relay_busy", f"{relay.hostname} is already running a push. Wait for it to finish.")

    choice = ai.chosen(db, request.app.state.settings)
    installer = choice.file
    if installer is None:
        raise ApiError(404, "no_installer", ai.NO_INSTALLER)

    # Confirm it's you (step-up), last, like every control action.
    check_step_up(request, user)

    redacted = {
        "targets": targets,
        "relay_device_id": relay.id,
        "relay_hostname": relay.hostname,
        "username": username,
        "installer_version": installer.version,
        "installer_sha256": installer.sha256,
        "credentials": "typed each time; never stored",
    }
    title = f"Install Orbit on {len(targets)} PC(s) via {relay.hostname}"
    job = create_job(
        db,
        kind=push.KIND,
        title=title,
        devices=[relay],
        user=user,
        params=redacted,
        expires_in=push.JOB_EXPIRES,
        commit=False,
    )
    # The real credentials live only in the runner's memory for this one job; never in the DB, audit or logs.
    request.app.state.jobs.put_job_secret(job.id, {"username": username, "password": body.password}, push.SECRET_TTL)
    # Audit the intent (targets + relay), never the credentials or the password.
    record_control(
        db,
        request,
        user,
        push.KIND,
        relay,
        "ok",
        detail={
            "job_id": job.id,
            "targets": targets,
            "relay": {"id": relay.id, "hostname": relay.hostname},
            "installer_version": installer.version,
        },
        commit=False,
    )
    db.commit()
    return job_out(db, job, scope)


@agent_router.get("/agent/push-installer")
def push_installer_download(
    request: Request, db: DbDep, settings: SettingsDep, token: Annotated[str, Query(max_length=4096)]
) -> FileResponse:
    """The installer zip for a relay's SYSTEM script. Authorised only by the one-time, 15-minute token."""
    try:
        claims = push.read_installer_token(settings, token)
    except TokenExpiredError as exc:
        raise ApiError(403, "token_expired", "This install link has expired. Start the push again.") from exc
    if claims is None:
        raise ApiError(403, "invalid_token", "This install link is not valid.")
    limiter = request.app.state.agent_limiter
    if limiter.hit("push-installer:global", *GLOBAL_DOWNLOAD_LIMIT):
        raise ApiError(429, "too_many_requests", "Too many installer downloads; try again shortly")
    # One download per token.
    if limiter.hit(f"push-installer:{claims['jti']}", *push.DOWNLOAD_ONCE):
        raise ApiError(403, "token_used", "This install link has already been used.")
    f = ai.by_version(ai.installer_dirs(settings), str(claims["ver"]))
    if f is None:
        raise ApiError(404, "no_installer", "That installer version is no longer on the Orbit server.")
    audit.record(
        db,
        request,
        None,
        "agent.push_install_download",
        "control_job",
        int(claims["job"]) if isinstance(claims.get("job"), int) else None,
        {"version": f.version, "relay_device_id": claims.get("relay")},
        username="agent:push-install",
    )
    return FileResponse(f.path, media_type="application/zip", filename=f.filename)
