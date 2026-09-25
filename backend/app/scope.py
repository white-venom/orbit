"""Staff scope: which branches and rooms a user may see."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import ColumnElement, false, or_, select
from sqlalchemy.orm import Session

from .errors import ApiError, forbidden
from .models import Device, Room, User
from .permissions import effective_scope


@dataclass(frozen=True)
class Scope:
    all: bool
    branch_ids: frozenset[int]
    room_ids: frozenset[int]
    room_branch_ids: frozenset[int]  # branches that hold one of room_ids

    @classmethod
    def for_user(cls, db: Session, user: User) -> Scope:
        raw = effective_scope(user)
        room_ids = frozenset(raw["room_ids"])
        room_branch_ids: frozenset[int] = frozenset()
        if room_ids and not raw["all"]:
            room_branch_ids = frozenset(db.scalars(select(Room.branch_id).where(Room.id.in_(room_ids))).all())
        return cls(raw["all"], frozenset(raw["branch_ids"]), room_ids, room_branch_ids)

    def sees_branch(self, branch_id: int | None) -> bool:
        if self.all:
            return True
        if branch_id is None:
            return False
        return branch_id in self.branch_ids or branch_id in self.room_branch_ids

    def sees_room(self, room_id: int | None, branch_id: int | None) -> bool:
        if self.all:
            return True
        if room_id is None:
            return False
        return room_id in self.room_ids or (branch_id is not None and branch_id in self.branch_ids)

    def owns_branch(self, branch_id: int | None) -> bool:
        """The whole branch is in scope. Needed to add, move or change branch-level objects
        (rooms, lines, firewalls, networks). Objects with no branch need the "all" scope."""
        if self.all:
            return True
        return branch_id is not None and branch_id in self.branch_ids

    def sees_device(self, device: Device) -> bool:
        if self.all:
            return True
        if device.room is None:
            return False
        return self.sees_room(device.room_id, device.room.branch_id)

    def device_filter(self) -> ColumnElement[bool] | None:
        """SQL condition on Device for this scope, or None for everything."""
        if self.all:
            return None
        conds: list[ColumnElement[bool]] = []
        if self.branch_ids:
            conds.append(Device.room_id.in_(select(Room.id).where(Room.branch_id.in_(self.branch_ids))))
        if self.room_ids:
            conds.append(Device.room_id.in_(self.room_ids))
        if not conds:
            return false()
        return or_(*conds)


FULL_SCOPE = Scope(True, frozenset(), frozenset(), frozenset())


def outside_scope() -> ApiError:
    return forbidden("This is outside the branches and rooms you can manage")


def require_all_scope(scope: Scope) -> None:
    if not scope.all:
        raise forbidden("Only users who can see all branches can do this")


def require_branch(scope: Scope, branch_id: int | None) -> None:
    if not scope.owns_branch(branch_id):
        raise outside_scope()
