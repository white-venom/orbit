"""Small settings changed in the dashboard (table app_settings: key -> JSON). Every key has a default here, so a
fresh database needs no rows. Features read with get_setting() and change with set_setting() (audited by the
router that calls it)."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from .models import AppSetting, User
from .timeutil import utcnow

DEFAULTS: dict[str, Any] = {
    # How the person at a PC is told about a remote session, per device type (app/mesh/base.py Consent).
    # PCs: a notice + a bar while connected; the console of a server nobody sits at: nothing (never "prompt" there,
    # app/remote.py NO_PROMPT_TYPES). rdp_session: the desktop of one signed-in user's session on a server or shared
    # PC (Remote -> Screen): that user sees the notice and the bar in their own session.
    "remote.consent": {
        "pc": "notify",
        "rdp_client": "notify",
        "shared_pc": "notify",
        "server": "none",
        "rdp_server": "none",
        "rdp_session": "notify",
        "default": "notify",
    },
    # Minutes a remote-session guest link stays valid.
    "remote.session_minutes": 60,
    # File access with permission (request 99, app/remote.py files_consent): who must ask the person at the PC before
    # Remote -> Files opens (nobody | staff | everyone, super admins included), how (prompt = Allow / Deny,
    # MeshCentral denies it after its consentTimeout of 60 s; notify = only a notice and the bar); servers and RDP
    # servers always get only the notice. copy_notice: a message on the PC when IT copies a file off it.
    # Off by default: nothing changes until a super admin switches it on in Settings -> Remote.
    "remote.files": {"ask": "nobody", "mode": "prompt", "copy_notice": False},
    # Minutes of warning the logged-in user gets before a restart / shutdown (0 = at once).
    "power.warn_minutes": 5,
    # Refuse shutdown / restart of PCs on a trading network during market hours unless a super admin forces it.
    "power.market_hours_guard": True,
    # Days screenshots are kept.
    "screenshots.keep_days": 7,
    # Refuse Windows Update installs on PCs on a trading network during market hours unless a super admin forces it.
    "updates.market_hours_guard": True,
    # The firm's name at the top of the compliance report ("" = only "Orbit compliance report").
    "reports.firm_name": "",
    # The public Orbit Setup page (Vercel), shown next to install codes ("" = none). app/setup.py reads and writes it.
    "setup.public_url": "",
    # Orbit Setup asks for an install code (Admin > Install codes, super admins). Off: Setup goes without one and the
    # PC lands on Pending with its details; an admin approves it there (app/setup.py require_code).
    "setup.require_code": True,
    # Offer "Remember me on this computer" on the sign-in page (Settings > Sign-in, super admins; GET / PATCH
    # /api/auth/options). Off: the box is hidden, the server ignores it, and remembered sign-ins end (deps.py).
    "auth.allow_remember": True,
    # A remembered sign-in also ends after this many days without any request (1-30; deps.session_user). The
    # remember_days maximum (ORBIT_REMEMBER_DAYS) still applies.
    "auth.remember_idle_days": 3,
    # How long one "Confirm it's you" lasts, in minutes: 5, 15, 30 or 60 (Settings > Sign-in, super admins, "confirm
    # it's you"; security.step_up_minutes). Anything else counts as 30. A change does not stretch grants already issued.
    "auth.step_up_minutes": 30,
    # The agent installer version new installs get ("Install agent", 1-hour links, Orbit Setup); "" = the newest.
    # Set on Admin > Agent updates > Releases (app/agent_releases.py).
    "agent.installer_version": "",
    # Automatic agent updates (T1b, app/agent_auto.py; Admin > Agent updates, super admins, "confirm it's you"): the
    # version new installs get rolls out by itself in stages (pilot devices -> 25 % -> all). pilot_device_ids [] = the
    # devices in rooms named "Lab" or "Test". soak_hours: how long a stage runs before the next one; min_successes:
    # devices of a stage that must run the version first (all of them when fewer); max_failures: failed devices that
    # pause the run (any refused package pauses it at once).
    "agent.auto_update": {
        "enabled": False,
        "pilot_device_ids": [],
        "soak_hours": 24,
        "min_successes": 2,
        "max_failures": 2,
    },
    # Trading PCs (a category "protected during market hours", or an address on a trading network) get agent updates
    # only outside market hours, manual rollouts included (app/agent_updates.py market_hold).
    "agent.market_hours_guard": True,
    # Request 146: PCs an admin chose "Update to latest" for skip that hold for an hour (device id -> end time, ISO;
    # app/agent_updates.py hold_overridden). Written only by app/update_to_latest.py.
    "agent.hold_override": {},
    # Request 147: "Allow PC Helper uninstall without approval" (Settings > PC Helper, super admins, "confirm it's
    # you"). Off: Orbit's uninstaller on the PC needs a one-time code from the PC's page (app/agent_uninstall.py).
    "agent.uninstall_open": False,
    # Days each kind of history is kept before the nightly clean-up deletes it (app/retention.py; Settings > Data
    # kept, super admins). A kind missing from a stored value keeps its default.
    "retention.days": {
        "logons": 365,
        "events": 365,
        "audit": 730,
        "rdp_sessions": 365,
        "jobs": 180,
        "device_events": 365,
        "pc_activity": 400,
        "restrictions": 365,
        "clipboard": 90,
    },
    # The last nightly clean-up (app/retention.py): {at, seconds, removed: {kind: rows}, more: [kinds]}; None = never.
    "retention.last_run": None,
    # PC placement (app/placement.py): trading apps; one of them used on a PC that is not a trading PC, outside a
    # trading room, makes it "Used as a trading PC". Matched to process and product names, case ignored.
    "placement.trading_apps": ["ODIN", "NEST", "NOW", "Omnesys", "TradeX"],
    # Request 101: placement by room IP ranges (Placement page, super admins, "confirm it's you"). Off: the IP-range
    # rule raises no wrong-room alert and moves nothing; the other placement signals keep working.
    "placement.use_ip_ranges": True,
    # The outside door (request 71, app/door.py). Off since 23 Oct 2026: the firewall team refused the port-forward and
    # the office networks reach Orbit by LAN cable (request 137). Off: no door certificates or tunnels, no log reading,
    # no new attempt counts, blocks or alerts, and the panels are hidden. Settings > Outside door (super admins).
    "door.enabled": False,
}


def get_setting(db: Session, key: str) -> Any:
    row = db.get(AppSetting, key)
    if row is None or row.value is None:
        return DEFAULTS.get(key)
    return row.value


def set_setting(db: Session, key: str, value: Any, user: User | None) -> None:
    if key not in DEFAULTS:
        raise KeyError(key)
    row = db.get(AppSetting, key)
    if row is None:
        row = AppSetting(key=key)
        db.add(row)
    row.value = value
    row.updated_by = user.username if user is not None else ""
    row.updated_at = utcnow()
    db.flush()
