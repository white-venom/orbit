"""Staff scope: which branches and rooms a user may see.

Two levels for devices:
- **manage** (`manages_device`, `manage_filter`): the device's own room is in scope. Needed for every
  write (approve, edit, move, retire, place, import/export).
- **see** (`sees_device`, `device_filter`): everything the user manages, plus servers that *serve* one
  of the user's branches (`Device.serves_branch_id`), read-only. Such a server usually sits in the
  head office server room, but the staff of the branch it serves see it, its sessions and its users
  in lists, detail pages, RDP views and overview counts.

A serving server is seen when its `serves_branch_id` is one of the user's `branch_ids`, or its
`serves_room_id` (the default room for its clients) is one of the user's `room_ids`.

A pending PC has no room yet. When Orbit Setup asked for a room in the user's scope (`asked_ids`), the user
manages it like a device in that room, so branch staff who made the install code can approve the PC. Only rooms
chosen in Orbit Setup (with an install code) by the identity the device has count, or the room IT chose since on the
Pending page for such a request (only a room in that user's scope, so branch staff keep a PC they move within their
branches): not a room chosen on the PC itself (the tray's "Change details" offers every room) and not an enrollment
sent from another installation.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import ColumnElement, and_, false, or_, select
from sqlalchemy.orm import Session

from .errors import ApiError, forbidden
from .models import Device, Room, User
from .permissions import effective_scope

# Device types that can serve a branch.
SERVING_TYPES = ("rdp_server", "server")


@dataclass(frozen=True)
class Scope:
    all: bool
    branch_ids: frozenset[int]
    room_ids: frozenset[int]
    room_branch_ids: frozenset[int]  # branches that hold one of room_ids
    asked_ids: frozenset[int] = frozenset()  # pending PCs whose Orbit Setup asked for a room in scope

    @classmethod
    def for_user(cls, db: Session, user: User) -> Scope:
        raw = effective_scope(user)
        room_ids = frozenset(raw["room_ids"])
        room_branch_ids: frozenset[int] = frozenset()
        if raw["all"]:
            return cls(True, frozenset(raw["branch_ids"]), room_ids, room_branch_ids)
        if room_ids:
            room_branch_ids = frozenset(db.scalars(select(Room.branch_id).where(Room.id.in_(room_ids))).all())
        scope = cls(False, frozenset(raw["branch_ids"]), room_ids, room_branch_ids)
        asked = scope._asked_ids(db)
        return cls(scope.all, scope.branch_ids, room_ids, room_branch_ids, asked) if asked else scope

    def _asked_ids(self, db: Session) -> frozenset[int]:
        if not self.branch_ids and not self.room_ids:
            return frozenset()
        from .setup import requested_rooms  # setup imports this module

        waiting = db.scalars(
            select(Device).where(Device.state == "pending", Device.room_id.is_(None), Device.discovered_by == "agent")
        ).all()
        asked = requested_rooms(db, waiting, verified_only=True)
        if not asked:
            return frozenset()
        rooms = {room_id for room_id, _ in asked.values()}
        branch_of = dict(db.execute(select(Room.id, Room.branch_id).where(Room.id.in_(rooms))).tuples().all())
        return frozenset(
            device_id for device_id, (room_id, _) in asked.items() if self.sees_room(room_id, branch_of.get(room_id))
        )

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

    def manages_device(self, device: Device) -> bool:
        """The device's own room is in scope: the user may change it (with devices.manage)."""
        if self.all:
            return True
        if device.room is None:
            return device.state == "pending" and device.id in self.asked_ids
        return self.sees_room(device.room_id, device.room.branch_id)

    def sees_served(self, device: Device) -> bool:
        """The device is a server that serves one of the user's branches (or default rooms)."""
        if self.all:
            return True
        if device.type not in SERVING_TYPES or device.serves_branch_id is None:
            return False
        return device.serves_branch_id in self.branch_ids or (
            device.serves_room_id is not None and device.serves_room_id in self.room_ids
        )

    def sees_device(self, device: Device) -> bool:
        return self.manages_device(device) or self.sees_served(device)

    def view_only(self, device: Device) -> bool:
        """Seen only because the server serves one of the user's branches: no changes allowed."""
        return not self.manages_device(device) and self.sees_served(device)

    def manage_filter(self) -> ColumnElement[bool] | None:
        """SQL condition on Device for the devices this user manages, or None for everything."""
        if self.all:
            return None
        conds: list[ColumnElement[bool]] = []
        if self.branch_ids:
            conds.append(Device.room_id.in_(select(Room.id).where(Room.branch_id.in_(self.branch_ids))))
        if self.room_ids:
            conds.append(Device.room_id.in_(self.room_ids))
        if self.asked_ids:
            conds.append(and_(Device.state == "pending", Device.id.in_(self.asked_ids)))
        if not conds:
            return false()
        return or_(*conds)

    def device_filter(self) -> ColumnElement[bool] | None:
        """SQL condition on Device for the devices this user sees (read), or None for everything."""
        if self.all:
            return None
        manage = self.manage_filter()
        served: list[ColumnElement[bool]] = []
        if self.branch_ids:
            served.append(Device.serves_branch_id.in_(self.branch_ids))
        if self.room_ids:
            served.append(Device.serves_room_id.in_(self.room_ids))
        if not served:
            return manage
        serving = and_(Device.type.in_(SERVING_TYPES), or_(*served))
        return or_(manage, serving) if manage is not None else serving


FULL_SCOPE = Scope(True, frozenset(), frozenset(), frozenset())


def outside_scope() -> ApiError:
    return forbidden("This is outside the branches and rooms you can manage")


def require_all_scope(scope: Scope) -> None:
    if not scope.all:
        raise forbidden("Only users who can see all branches can do this")


def require_branch(scope: Scope, branch_id: int | None) -> None:
    if not scope.owns_branch(branch_id):
        raise outside_scope()


def require_manage(scope: Scope, device: Device) -> None:
    """403 for a device the user sees only read-only (a server serving one of their branches)."""
    if not scope.manages_device(device):
        raise forbidden("You can view this server because it serves your branch, but you can't change it")
