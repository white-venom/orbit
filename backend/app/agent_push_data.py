"""What an agent's push may carry besides USB events (docs/live-updates.md; the route is routers/live.py).

- "logons": the PC's lock and unlock at once (Windows Orbit Live watches the Security log for 4800 / 4801), in the
  orbit.logons shape. Parsed and stored by the same code as the Zabbix item's values (providers/zabbix.py map_logons,
  logons.store_logons, deduplicated by device, second, event, user and logon type), so the item's copy of the same
  event a few minutes later is stored once. Only lock / unlock come this way: sign-ins and sign-outs keep coming
  through orbit.logons (their pushes only tell the dashboards to refresh).
- "clipboard": copy records of the Linux agent (its X11 recorder, through its root live service), in the
  orbit.clipboard shape: clipboard.store_pushed applies the same checks, clipboard_log level and dedupe as the Windows
  records that come through Zabbix.

The caller has verified the PC's update identity and its rate limits. New rows publish their live messages by
themselves (app/live_events.py: "logons" for the login lists and the Users tab).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import clipboard
from .logons import store_logons
from .models import Device
from .timeutil import utcnow

PUSH_LOGON_EVENTS = ("lock", "unlock")
MAX_PUSH_LOGONS = 50


def store_logon_events(db: Session, device_id: int, raw: Any) -> int:
    """Lock / unlock events of one push (the orbit.logons shape). Commits. Returns how many were new."""
    from .providers.zabbix import map_logons

    events = [e for e in map_logons(raw) if e.event in PUSH_LOGON_EVENTS][:MAX_PUSH_LOGONS]
    if not events:
        return 0
    for attempt in (1, 2):
        try:
            added = store_logons(db, device_id, events)
            db.commit()
            return added
        except IntegrityError:
            # The Zabbix item's copy of the same event was stored a moment earlier: read again, skip it.
            db.rollback()
            if attempt == 2:
                raise
    return 0


def store(db: Session, d: Device, kinds: list[str], logons: Any, clip: Any) -> dict[str, int]:
    """The "logons" and "clipboard" parts of one push, each committed on its own. {"logons": n, "clipboard": n}."""
    out = {"logons": 0, "clipboard": 0}
    device_id = d.id
    if "logons" in kinds and logons:
        out["logons"] = store_logon_events(db, device_id, logons)
    if "clipboard" in kinds and clip is not None:
        dev = db.get(Device, device_id)
        if dev is not None:
            out["clipboard"] = clipboard.store_pushed(db, dev, clip, utcnow())
    return out
