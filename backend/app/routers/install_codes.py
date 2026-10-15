"""Install codes for Orbit Setup (Phase 2b, app/setup.py): make, list, revoke, and the public download page address.

- GET   /install-codes            the codes the user can see, plus the public page address (devices.install)
- POST  /install-codes            a new code, shown once (devices.install, branch / room in the manage scope). A code
                                  unlocks the installer package (Zabbix PSK, MeshCentral agent): staff codes work for
                                  at most 7 days and 50 PCs, super admins' for 30 days and 500 PCs (B6)
- POST  /install-codes/{id}/revoke
- POST  /install-codes/{id}/reveal the code again (who can see the code, after "Confirm it's you"; working codes made
                                  since migration 0018 only; audited as install_code.reveal). Lists never carry it
- GET   /install-codes/{id}/pcs   the PCs that joined with the code
- GET   /install-codes/settings   the public page address and the install code switch (devices.install)
- PATCH /install-codes/settings   the public Vercel page address (super admin); the install code switch (super admin
                                  after "Confirm it's you"; switching it off raises one warning event)
Every write is audited.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from .. import audit
from .. import setup as st
from ..deps import DbDep, ScopeDep, SuperAdminDep, check_step_up, require_permission
from ..errors import ApiError, not_found
from ..models import Branch, InstallCode, Room, User
from ..pc_user import pc_user_name
from ..scope import outside_scope
from ..timeutil import Ts, iso, utcnow

router = APIRouter(prefix="/install-codes", tags=["install codes"])
InstallDep = Annotated[User, Depends(require_permission(st.INSTALL_RIGHT))]
CodeState = Literal["active", "expired", "used_up", "revoked"]


class InstallCodeOut(BaseModel):
    id: int
    label: str
    hint: str  # the code's last 2 characters, to tell codes apart ("…M2")
    branch_id: int | None
    branch_name: str | None
    room_id: int | None
    room_name: str | None
    max_uses: int
    uses: int
    uses_left: int
    downloads: int = 0  # installer package downloads with this code (at most max_uses x 3)
    expires_at: Ts
    revoked: bool
    state: CodeState
    created_by: str
    created_at: Ts
    last_used_at: Ts | None
    pcs: int = 0  # PCs whose enrollment came from this code (GET /install-codes/{id}/pcs)
    stored: bool = False  # kept encrypted: "Show code" works while the code is active (false: made before 0018)


class InstallCodeCreatedOut(InstallCodeOut):
    code: str  # "K7P-4QX-M2": only in this answer and in /reveal; Orbit keeps its SHA-256 and the code encrypted


JoinedState = Literal["waiting", "pending", "approved", "retired"]


class CodePcOut(BaseModel):
    enrollment_id: int
    device_id: int | None  # set when the user can open the device page
    alias: str | None
    hostname: str  # the Windows name
    user_name: str | None = None  # the person at the PC (request 103)
    room: str | None  # "Branch → Room" asked for in Orbit Setup (or later on the PC)
    enrolled_at: Ts
    state: JoinedState  # waiting: Orbit hasn't seen its agent yet


class CodePcList(BaseModel):
    items: list[CodePcOut]
    total: int


class InstallCodeList(BaseModel):
    items: list[InstallCodeOut]
    total: int
    public_url: str | None  # the public download page (Vercel), when a super admin set it
    can_edit_public_url: bool


class InstallCodeIn(BaseModel):
    label: str = Field(min_length=1, max_length=120)
    valid_hours: int = Field(default=st.DEFAULT_HOURS, ge=st.MIN_HOURS, le=st.MAX_HOURS)
    max_uses: int = Field(default=st.DEFAULT_USES, ge=st.MIN_USES, le=st.MAX_USES)
    branch_id: int | None = None
    room_id: int | None = None


class SetupSettingsIn(BaseModel):
    # Only the fields sent change (a missing public_url keeps the address; null or "" removes it).
    public_url: str | None = Field(default=None, max_length=400)
    require_code: bool | None = None  # Orbit Setup asks for an install code


class SetupSettingsOut(BaseModel):
    public_url: str | None
    require_code: bool


def _api_error(exc: st.SetupError) -> ApiError:
    return ApiError(exc.status, exc.code, exc.detail)


def _rooms_and_branches(db: DbDep) -> tuple[dict[int, Room], dict[int, Branch]]:
    rooms = {r.id: r for r in db.scalars(select(Room).options(joinedload(Room.branch))).all()}
    branches = {b.id: b for b in db.scalars(select(Branch)).all()}
    return rooms, branches


def _out(c: InstallCode, rooms: dict[int, Room], branches: dict[int, Branch], pcs: int = 0) -> InstallCodeOut:
    room = rooms.get(c.room_id) if c.room_id is not None else None
    branch = branches.get(c.branch_id) if c.branch_id is not None else (room.branch if room is not None else None)
    return InstallCodeOut(
        id=c.id,
        label=c.label,
        hint=c.hint,
        branch_id=branch.id if branch is not None else None,
        branch_name=branch.name if branch is not None else None,
        room_id=room.id if room is not None else None,
        room_name=room.name if room is not None else None,
        max_uses=c.max_uses,
        uses=c.uses,
        uses_left=max(0, c.max_uses - c.uses),
        downloads=c.downloads or 0,
        expires_at=c.expires_at,
        revoked=c.revoked,
        state=st.code_state(c),  # type: ignore[arg-type]
        created_by=c.created_by,
        created_at=c.created_at,
        last_used_at=c.last_used_at,
        pcs=pcs,
        stored=bool(c.code_secret),
    )


def _visible_code(db: DbDep, scope: ScopeDep, user: User, code_id: int) -> InstallCode:
    c = db.get(InstallCode, code_id)
    room = db.get(Room, c.room_id) if c is not None and c.room_id is not None else None
    if c is None or not st.code_visible(c, user, scope, room):
        raise not_found("Install code")
    return c


@router.get("", response_model=InstallCodeList)
def list_codes(db: DbDep, scope: ScopeDep, user: InstallDep) -> InstallCodeList:
    rooms, branches = _rooms_and_branches(db)
    codes = db.scalars(select(InstallCode).order_by(InstallCode.created_at.desc(), InstallCode.id.desc())).all()
    pcs = st.pcs_per_code(db)
    items = [
        _out(c, rooms, branches, pcs.get(c.id, 0))
        for c in codes
        if st.code_visible(c, user, scope, rooms.get(c.room_id) if c.room_id is not None else None)
    ]
    return InstallCodeList(
        items=items,
        total=len(items),
        public_url=st.public_url(db),
        can_edit_public_url=user.role == "super_admin",
    )


@router.post("", response_model=InstallCodeCreatedOut, status_code=201)
def create_code(
    body: InstallCodeIn, request: Request, db: DbDep, scope: ScopeDep, user: InstallDep
) -> InstallCodeCreatedOut:
    try:
        label = st.clean_text(body.label, "label")
    except st.SetupError as exc:
        raise _api_error(exc) from exc
    if label is None:
        raise ApiError(422, "validation_error", "label: give the code a name, e.g. Accounts room PCs")
    max_hours, max_uses = st.code_limits(user)
    if body.valid_hours > max_hours or body.max_uses > max_uses:
        raise ApiError(
            422,
            "code_limit",
            f"Your codes can work for at most {max_hours // 24} days and {max_uses} PCs. Make a smaller code, or ask "
            "a super admin for a bigger one.",
        )
    room = db.get(Room, body.room_id) if body.room_id is not None else None
    if body.room_id is not None and room is None:
        raise ApiError(404, "room_not_found", "Room not found")
    branch = db.get(Branch, body.branch_id) if body.branch_id is not None else None
    if body.branch_id is not None and branch is None:
        raise not_found("Branch")
    if room is not None and branch is not None and room.branch_id != branch.id:
        raise ApiError(422, "room_not_in_branch", "The room must be in the chosen branch")
    if room is not None:
        branch = room.branch
        if not scope.sees_room(room.id, room.branch_id):
            raise outside_scope()
    elif branch is not None and not scope.sees_branch(branch.id):
        raise outside_scope()

    now = utcnow()
    for _ in range(5):  # a clash of two 40-bit codes is very unlikely; try again if it happens
        normalized = st.new_code()
        if st.find_code(db, normalized) is None:
            break
    else:  # pragma: no cover - practically impossible
        raise ApiError(503, "try_again", "Could not make a code; try again")
    c = InstallCode(
        code_hash=st.hash_code(normalized),
        hint=st.code_hint(normalized),
        label=label,
        branch_id=branch.id if branch is not None else None,
        room_id=room.id if room is not None else None,
        max_uses=body.max_uses,
        uses=0,
        expires_at=now + timedelta(hours=body.valid_hours),
        revoked=False,
        created_by=user.username,
        created_at=now,
        code_secret=request.app.state.secret_box.encrypt(normalized),  # for "Show code" later
    )
    if not st.offered_rooms(db, c, user):
        raise ApiError(
            422,
            "no_rooms",
            "This code would offer no room to choose. Add rooms in Locations first, or pick a branch you manage.",
        )
    db.add(c)
    db.flush()
    audit.record(
        db,
        request,
        user,
        "install_code.create",
        "install_code",
        c.id,
        {
            "label": c.label,
            "hint": c.hint,
            "branch_id": c.branch_id,
            "room_id": c.room_id,
            "max_uses": c.max_uses,
            "expires_at": iso(c.expires_at),
        },
        commit=False,
    )
    db.commit()
    rooms, branches = _rooms_and_branches(db)
    return InstallCodeCreatedOut(**_out(c, rooms, branches).model_dump(), code=st.format_code(normalized))


@router.post("/{code_id}/revoke", response_model=InstallCodeOut)
def revoke_code(code_id: int, request: Request, db: DbDep, scope: ScopeDep, user: InstallDep) -> InstallCodeOut:
    c = _visible_code(db, scope, user, code_id)
    if not c.revoked:
        c.revoked = True
        audit.record(
            db,
            request,
            user,
            "install_code.revoke",
            "install_code",
            c.id,
            {"label": c.label, "hint": c.hint, "uses": c.uses, "max_uses": c.max_uses},
            commit=False,
        )
        db.commit()
    rooms, branches = _rooms_and_branches(db)
    return _out(c, rooms, branches, st.pcs_per_code(db).get(c.id, 0))


@router.post("/{code_id}/reveal", response_model=InstallCodeCreatedOut)
def reveal(code_id: int, request: Request, db: DbDep, scope: ScopeDep, user: InstallDep) -> InstallCodeCreatedOut:
    """The code again, for the people who see it on the Install codes page (its creator, users whose manage scope holds
    its room or branch, super admins), after "Confirm it's you". Only a working code made since migration 0018."""
    c = _visible_code(db, scope, user, code_id)
    try:
        st.check_revealable(c)  # before "Confirm it's you": no confirmation asked for nothing
    except st.SetupError as exc:
        raise _api_error(exc) from exc
    check_step_up(request, user)
    try:
        code = st.reveal_code(c, request.app.state.secret_box.decrypt)
    except st.SetupError as exc:
        raise _api_error(exc) from exc
    audit.record(
        db, request, user, "install_code.reveal", "install_code", c.id, {"label": c.label, "hint": c.hint}, commit=False
    )
    db.commit()
    rooms, branches = _rooms_and_branches(db)
    out = _out(c, rooms, branches, st.pcs_per_code(db).get(c.id, 0))
    return InstallCodeCreatedOut(**out.model_dump(), code=code)


@router.get("/{code_id}/pcs", response_model=CodePcList)
def code_pcs(code_id: int, db: DbDep, scope: ScopeDep, user: InstallDep) -> CodePcList:
    """The PCs that joined with a code: the ones whose Orbit Setup enrollment came from it, newest first."""
    c = _visible_code(db, scope, user, code_id)
    items = [
        CodePcOut(
            enrollment_id=e.id,
            device_id=d.id if d is not None and scope.sees_device(d) else None,
            alias=(d.alias if d is not None else None) or e.alias or None,
            hostname=d.hostname if d is not None else e.hostname,
            user_name=pc_user_name(d.assigned_user) if d is not None else None,
            room=st.room_label(room),
            enrolled_at=e.created_at,
            state=st.joined_state(d),  # type: ignore[arg-type]
        )
        for e, d, room in st.joined_pcs(db, c.id)
    ]
    return CodePcList(items=items, total=len(items))


def _settings_out(db: DbDep) -> SetupSettingsOut:
    return SetupSettingsOut(public_url=st.public_url(db), require_code=st.require_code(db))


@router.get("/settings", response_model=SetupSettingsOut)
def get_settings(db: DbDep, user: InstallDep) -> SetupSettingsOut:
    """For the Install codes page and the "Install agent" dialog (is an install code needed in Orbit Setup?)."""
    return _settings_out(db)


@router.patch("/settings", response_model=SetupSettingsOut)
def update_settings(body: SetupSettingsIn, request: Request, db: DbDep, admin: SuperAdminDep) -> SetupSettingsOut:
    changes: dict[str, dict[str, object]] = {}
    value: str | None = None
    if "public_url" in body.model_fields_set:
        try:
            value = st.clean_public_url(body.public_url)
        except st.SetupError as exc:
            raise _api_error(exc) from exc
        before = st.public_url(db)
        if value != before:
            changes["public_url"] = {"from": before, "to": value}
    was = st.require_code(db)
    if body.require_code is not None and body.require_code != was:
        # Off lets anyone on the office network put a PC on Pending: confirm it's you first (either way).
        check_step_up(request, admin)
        changes["require_code"] = {"from": was, "to": body.require_code}
    if changes:
        if "public_url" in changes:
            st.set_public_url(db, value, admin)
        if "require_code" in changes and body.require_code is not None:
            st.set_require_code(db, body.require_code, admin, utcnow())
        audit.record(db, request, admin, "setup.settings", None, None, changes, commit=False)
        db.commit()
    return _settings_out(db)
