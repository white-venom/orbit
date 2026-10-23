"""Phase 3 restrictions (req 27): USB storage, downloads, copy-paste in RDP sessions and the other blocks, per group,
with a compliance view. The contract with the agent is docs/policy-contract.md; the plan docs/project/PHASE3-PLAN.md.

How it fits together
- **Profiles** (super admins): every setting of SETTINGS with a mode (off = Orbit leaves it alone, report = nothing
  changes, the PC only says what would change, enforce) and a value.
- **Assignments**: one profile for everyone (default), one for RDP servers and shared PCs (rdp_hosts), and optional
  ones per branch, room and device. The effective profile of a device is the first match in PRECEDENCE: the
  device's own, then (RDP servers and shared PCs) the RDP-host profile, then its room's, its branch's, the default.
  The RDP-host profile comes before the room so a server or shared PC never takes a room profile meant for PCs;
  a device-level assignment still wins. Then **exceptions** replace single settings of one device.
- **Unlocks**: one setting of one device off until a time (reason required, at most `restrictions.unlock_max_minutes`,
  default 4 hours). The PC ends it on its own clock, even offline.
- **Emergency pause** (`restrictions.paused`): every PC gets an empty policy with `paused: true` and restores its
  before-values.
- **Change window for Trading PCs** (`restrictions.change_window`, default weeknights 23:45-08:00 IST and weekends):
  `stricter_allowed` is false for a Trading PC (the power rule: the flag or an address on a trading network) while
  a segment is open (power.market_open_now) or outside the window. The agent then applies only loosening changes.
- **Agent**: GET /api/agent/policy (routers/restrictions.py) answers `device_policy()`; the agent reports back in
  the Zabbix item orbit.policy, read by `policy_loop` (zabbix mode) into restriction_states (latest per device and
  setting), restriction_state_changes (history) and restriction_blocked. Events only on a state change:
  `restriction_drift` (warning; critical for "conflict" or the third drift in 24 hours), `usb_blocked` (info, one per
  device and run). `restriction_unlocked` (info) is raised by the unlock endpoint.
- **Not reported**: devices whose Orbit agent is older than 0.3.0, or that never sent orbit.policy.
- **Agent silent after a drift** (PHASE3-PLAN §8, §10; check_silent, run by the loop): a PC that had a drift /
  conflict or blocked something, and then sends no orbit.policy for SILENT_AFTER (30 min) while its Zabbix agent keeps
  running (the drift or block within SILENT_LOOKBACK, 24 h, before its last report), or that goes fully silent soon
  after one (within SILENT_SOON, 1 h, before its last report). One critical `restriction_drift` event per silence
  (RestrictionDeviceStatus.silent_at); the device's state becomes "silent" until its next report clears it.
- **Apply now**: a control job of kind "policy.apply" starts the PC's policy task through MeshCentral.

Safety default: on the first start (no profile yet) ensure_defaults() makes the plan's example profiles with every
setting in report mode, "Standard office" for everyone and "RDP servers / shared PCs" for RDP hosts. Nothing is
enforced until a super admin switches a setting to enforce.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from time import monotonic
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from . import market_hours as mhours
from . import restriction_programs as rp
from .app_settings import DEFAULTS, get_setting
from .config import Settings
from .jobs import Handler, JobContext, TargetOutcome, register
from .linux import is_linux
from .mesh import CommandResult
from .models import (
    Device,
    Event,
    RestrictionAssignment,
    RestrictionBlocked,
    RestrictionDeviceStatus,
    RestrictionEnforce,
    RestrictionException,
    RestrictionProfile,
    RestrictionState,
    RestrictionStateChange,
    RestrictionUnlock,
    Room,
)
from .net_purpose import NetIndex, load_index
from .pc_user import pc_user_name
from .power import market_open_now, on_trading_network
from .providers.base import Provider
from .text_rules import SITE_MAX_CHARS, normalize_site, site_problem, ssid_problem
from .timeutil import as_utc, iso, parse_ts, utcnow

log = logging.getLogger("orbit.restrictions")

# ---- the fixed list of settings (contract §1) ----------------------------------------------------------------------


@dataclass(frozen=True)
class SettingDef:
    key: str
    label: str
    values: tuple[str, ...]  # loosest first (the "stricter" order of the contract)
    value_labels: dict[str, str]
    help: str
    rdp_only: bool = False


SCREEN_LOCK_MIN = 1
SCREEN_LOCK_MAX = 120
MODES = ("off", "report", "enforce")
MODE_LABELS = {"off": "Off", "report": "Report only", "enforce": "Enforce"}
SETTINGS: tuple[SettingDef, ...] = (
    SettingDef(
        "usb_storage",
        "USB storage",
        ("allowed", "no_execute", "read_only", "company_only", "blocked"),
        {
            "allowed": "Allowed",
            "no_execute": "No programs from pendrives",
            "read_only": "Read only",
            "company_only": "Company pendrives only",
            "blocked": "Blocked",
        },
        "Pendrives and USB disks. Keyboards, mice, printers, scanners, DSC tokens and licence dongles keep working. "
        "Portable hard disks and USB SSDs are stopped only by Blocked; the other modes cover pendrives.",
    ),
    SettingDef(
        "cd_dvd", "CD and DVD", ("allowed", "blocked"), {"allowed": "Allowed", "blocked": "Blocked"}, "CD/DVD drives."
    ),
    SettingDef(
        "phones_storage",
        "Phones as storage",
        ("allowed", "blocked"),
        {"allowed": "Allowed", "blocked": "Blocked (charging only)"},
        "Phones and cameras plugged in by USB show no files; charging keeps working.",
    ),
    SettingDef(
        "autorun",
        "AutoPlay",
        ("allowed", "off"),
        {"allowed": "Allowed", "off": "Off"},
        "Programs never start by themselves from a pendrive or CD.",
    ),
    SettingDef(
        "downloads",
        "Downloads",
        ("allowed", "block_malware", "block_programs", "block_all"),
        {
            "allowed": "Allowed",
            "block_malware": "Block malware",
            "block_programs": "Block programs",
            "block_all": "Block all",
        },
        "Chrome, Edge and Brave (Firefox: block all only). Block programs still lets PDFs and Excel files download.",
    ),
    SettingDef(
        "uploads",
        "Uploads",
        ("allowed", "blocked"),
        {"allowed": "Allowed", "blocked": "Blocked"},
        "The browser's file picker is turned off: no Choose file uploads (and no Save as).",
    ),
    SettingDef(
        "rdp_clipboard",
        "RDP copy-paste",
        ("allowed", "text_in", "blocked"),
        {"allowed": "Allowed", "text_in": "Text into the server only", "blocked": "Blocked"},
        "Copy-paste between a branch PC and this RDP server. RDP servers and shared PCs only.",
        rdp_only=True,
    ),
    SettingDef(
        "rdp_drives",
        "RDP drives",
        ("allowed", "blocked"),
        {"allowed": "Allowed", "blocked": "Blocked"},
        "Branch PC drives inside RDP sessions. RDP servers and shared PCs only.",
        rdp_only=True,
    ),
    SettingDef(
        "rdp_devices",
        "RDP phones and cameras",
        ("allowed", "blocked"),
        {"allowed": "Allowed", "blocked": "Blocked"},
        "Phones and cameras passed into RDP sessions (smart cards always work). RDP servers and shared PCs only.",
        rdp_only=True,
    ),
    SettingDef(
        "clipboard_history",
        "Clipboard history",
        ("allowed", "off"),
        {"allowed": "Allowed", "off": "Off"},
        "Clipboard history and phone / cloud clipboard sync.",
    ),
    SettingDef(
        "clipboard_log",
        "Copy-paste report",
        ("off", "metadata", "preview"),
        {"off": "Not recorded", "metadata": "Recorded, no content", "preview": "Recorded with a text preview"},
        "What is copied, by whom and from which app, and files copied to USB drives (Reports > Copy-paste). Takes "
        "effect in Enforce; Off and Report only keep the default: recorded, no content. A text preview keeps the first "
        "100 characters of copied text.",
    ),
    SettingDef(
        "remote_tools",
        "Remote tools",
        ("allowed", "blocked"),
        {"allowed": "Allowed", "blocked": "Blocked"},
        "Remote-control tools (AnyDesk, TeamViewer, UltraViewer, RustDesk and more) and torrent programs: tick which "
        "ones, or add your own .exe. Renamed copies are found too. IT uses Orbit remote access.",
    ),
    SettingDef(
        "wifi_office_only",
        "Wi-Fi",
        ("off", "on"),
        {"off": "Any Wi-Fi", "on": "Office Wi-Fi only"},
        "Only the listed office networks (SSIDs). PCs with Wi-Fi only.",
    ),
    SettingDef(
        "tethering",
        "Phone tethering (USB)",
        ("allowed", "blocked"),
        {"allowed": "Allowed", "blocked": "Blocked"},
        "Internet from a phone plugged in by USB. Charging keeps working.",
    ),
    SettingDef(
        "hotspot",
        "This PC's own hotspot",
        ("allowed", "blocked"),
        {"allowed": "Allowed", "blocked": "Blocked"},
        "The PC's mobile hotspot and Internet Connection Sharing: other devices can't use this PC's connection.",
    ),
    SettingDef(
        "cloud_drives",
        "Cloud drives",
        ("allowed", "blocked"),
        {"allowed": "Allowed", "blocked": "Blocked"},
        "OneDrive sync and cloud drive apps (Google Drive, Dropbox and more): tick which ones, or add your own .exe.",
    ),
    SettingDef(
        "websites",
        "Websites",
        ("block", "allow"),
        {
            "block": "Block these sites",
            "allow": "Allow only these sites",
            "none": "No list",
            "other": "Browsers differ",
        },
        "Chrome, Edge, Brave and Firefox. Block: the listed sites never open. Allow only: nothing else opens. "
        "Orbit itself and the never-block sites always open.",
    ),
    SettingDef(
        "screen_lock",
        "Screen lock",
        ("off",),  # "off" (loosest), else minutes 1-120 as text (a smaller number is stricter)
        {"off": "No lock"},
        "The screen locks after this many minutes without keyboard or mouse.",
    ),
)
SETTING_KEYS: tuple[str, ...] = tuple(s.key for s in SETTINGS)
BY_KEY: dict[str, SettingDef] = {s.key: s for s in SETTINGS}
RDP_ONLY = frozenset(s.key for s in SETTINGS if s.rdp_only)
STORAGE_SETTINGS = frozenset({"usb_storage", "cd_dvd", "phones_storage"})  # blocked ones raise usb_blocked
# Settings that only decide what Orbit records and block nothing: never "stricter" or "looser" (a change is applied at
# once, also on a Trading PC in market hours), and sent only to agents that report them (PolicyContext.capable).
CLIPBOARD_LOG = "clipboard_log"
RECORD_ONLY = frozenset({CLIPBOARD_LOG})
CLIPBOARD_DEFAULT = "metadata"  # what the tray records without an enforced clipboard_log (docs/clipboard-report.md)
# The PC's own hotspot, apart from phone tethering (request 143, PC Helper 0.7.2). Sent only to agents that report it:
# an older one keeps the hotspot under tethering. A profile saved before the split has no hotspot entry: it takes
# tethering's (profile_entry; migration 0039 also writes it into every profile and copies tethering exceptions).
HOTSPOT = "hotspot"
# Settings only newer engines know; sent to a device only once its agent has reported them (PolicyContext.capable).
REPORTED_FIRST = RECORD_ONLY | {HOTSPOT}
PROGRAM_SETTINGS = rp.PROGRAM_SETTINGS  # remote_tools, cloud_drives: which programs (items / custom, request 143)

# Reported states (contract §3) plus "not_reported" (agent older than 0.3.0 / no report yet).
STATES = (
    "ok",
    "drift",
    "conflict",
    "restart_pending",
    "waiting_window",
    "report_only",
    "unlocked",
    "not_supported",
    "error",
    "off",
)
DRIFT_STATES = frozenset({"drift", "conflict"})
PENDING_STATES = frozenset({"restart_pending", "waiting_window"})
# A device's overall state, worst first. "silent": the agent stopped reporting after a drift (check_silent).
DEVICE_STATES = (
    "silent",
    "drift",
    "error",
    "pending",
    "not_supported",
    "not_reported",
    "paused",
    "report_only",
    "compliant",
    "off",
)

# Device types with the Orbit agent; RDP hosts get the RDP-only settings and the RDP-host profile.
AGENT_TYPES = ("pc", "server", "rdp_server", "shared_pc", "rdp_client")
RDP_HOST_TYPES = frozenset({"rdp_server", "shared_pc"})
MIN_AGENT = (0, 3, 0)
TARGETS = ("default", "rdp_hosts", "branch", "room", "device")
PRECEDENCE = ("device", "rdp_hosts", "room", "branch", "default")
SOURCE_LABELS = {
    "exception": "Exception for this device",
    "device": "Set on this device",
    "rdp_hosts": "RDP servers and shared PCs",
    "room": "Room",
    "branch": "Branch",
    "default": "Default for everyone",
    "none": "No profile",
}

# App settings (registered in app_settings.DEFAULTS here, so app_settings.py stays generic).
PAUSE_KEY = "restrictions.paused"
WINDOW_KEY = "restrictions.change_window"
UNLOCK_MAX_KEY = "restrictions.unlock_max_minutes"
DEFAULT_WINDOW = {"start": "23:45", "end": "08:00", "weekends": True}
DEFAULT_UNLOCK_MAX = 240
UNLOCK_MIN_MINUTES = 5
UNLOCK_MAX_LIMIT = 24 * 60
DEFAULTS.setdefault(PAUSE_KEY, {"on": False})
DEFAULTS.setdefault(WINDOW_KEY, dict(DEFAULT_WINDOW))
DEFAULTS.setdefault(UNLOCK_MAX_KEY, DEFAULT_UNLOCK_MAX)
NEVER_BLOCK_KEY = "restrictions.never_block"  # sites that no website list can block (broker and exchange portals)
DEFAULTS.setdefault(NEVER_BLOCK_KEY, [])
ORBIT_SITES = ("orbit", "mesh.orbit")  # Orbit itself: always open, whatever the lists say

MAX_SSIDS = 20
MAX_SITES = 900  # one list; with the always-allowed sites a browser's limit of 1000 entries is never passed
MAX_SITES_CHARS = 100_000  # all sites of one list together: the signed policy stays well under the agent's 256 KB
MAX_NEVER_BLOCK = 50
POLICY_FORMAT = 1
EXCEPTION_MAX_DAYS = 30  # an exception always ends; then the setting falls back to the profile (C21.6)
EXCEPTION_MIN_MINUTES = 5


def strictness(key: str, entry: dict[str, Any]) -> int:
    """How much a setting blocks: 0 = nothing (off, report only, the loosest value, or a record-only setting), higher
    = stricter."""
    if entry.get("mode") != "enforce" or key in RECORD_ONLY:
        return 0
    value = str(entry.get("value") or "")
    if key == "screen_lock":
        return 1000 - int(value) if value.isdigit() else 0  # a smaller number of minutes is stricter
    if key == "websites":
        # An enforced block list blocks something only when it lists a site; "allow only" blocks every other site.
        return 2 if value == "allow" else (1 if value == "block" and entry.get("sites") else 0)
    d = BY_KEY.get(key)
    if d is None or value not in d.values:
        return 0
    return d.values.index(value)


def _site_host(site: str) -> str:
    """The host of a saved site pattern: no scheme, leading dot, port or path."""
    return re.split(r"[:/]", site.split("://", 1)[-1].lstrip("."), maxsplit=1)[0]


def sites_overlap(a: Iterable[str], b: Iterable[str]) -> bool:
    """True when a site of `a` and a site of `b` can match the same page: the same host, or one host is a subdomain
    of the other (paths are ignored, so this errs on the side of "they overlap"). The agent's Test-PolSitesOverlap."""
    hosts_b = [_site_host(s) for s in b]
    for s in a:
        ha = _site_host(s)
        if any(ha == hb or ha.endswith("." + hb) or hb.endswith("." + ha) for hb in hosts_b):
            return True
    return False


def _websites_looser(before: dict[str, Any], after: dict[str, Any]) -> bool:
    sb, sa = strictness("websites", before), strictness("websites", after)
    if sb == 0:
        return False  # nothing was blocked
    if sa == 0:
        return True
    old, new = set(before.get("sites") or []), set(after.get("sites") or [])
    bv, av = before.get("value"), after.get("value")
    if bv == av == "block":
        return not old <= new  # a blocked site dropped
    if bv == av == "allow":
        return not new <= old  # a site added to the allowed ones
    if bv == "allow":
        return True  # allow only -> block list: every site not on the block list opens
    return sites_overlap(new, old)  # block list -> allow only: a blocked site opens when it is now allowed


def is_looser(key: str, before: dict[str, Any], after: dict[str, Any]) -> bool:
    """True when `after` blocks less than `before` (also: more Wi-Fi names allowed under office-Wi-Fi-only, a website
    that was blocked opens)."""
    if key == "websites":
        return _websites_looser(before, after)
    if strictness(key, after) < strictness(key, before):
        return True
    if key == "wifi_office_only" and strictness(key, after) > 0 and strictness(key, before) > 0:
        return not set(after.get("ssids") or []) <= set(before.get("ssids") or [])
    if key in PROGRAM_SETTINGS and strictness(key, after) > 0 and strictness(key, before) > 0:
        # A program unticked or an own program removed: it may run again.
        return not rp.program_set(key, before) <= rp.program_set(key, after)
    return False


def loosened(before: dict[str, dict[str, Any]], after: dict[str, dict[str, Any]]) -> list[str]:
    """Keys of the settings that `after` makes looser than `before` (both: effective settings of one device)."""
    return [k for k, a in after.items() if k in before and is_looser(k, before[k], a)]


def value_label(key: str, value: str | None) -> str:
    if value is None:
        return "—"
    if key == "screen_lock" and value != "off":
        return f"{value} min" if value.isdigit() else value
    return BY_KEY[key].value_labels.get(value, value) if key in BY_KEY else value


def check_value(key: str, value: Any) -> str:
    """The value in its stored form, or ValueError with a plain-English message."""
    d = BY_KEY.get(key)
    if d is None:
        raise ValueError(f"{key}: unknown setting")
    v = str(value if value is not None else "").strip()
    if key == "screen_lock":
        if v == "off":
            return v
        if v.isdigit() and SCREEN_LOCK_MIN <= int(v) <= SCREEN_LOCK_MAX:
            return str(int(v))
        raise ValueError(f"Screen lock: off, or {SCREEN_LOCK_MIN} to {SCREEN_LOCK_MAX} minutes")
    if v not in d.values:
        raise ValueError(f"{d.label}: one of {', '.join(d.values)}")
    return v


def clean_ssids(raw: Any) -> list[str]:
    out: list[str] = []
    for s in raw if isinstance(raw, list) else []:
        name = str(s or "").strip()
        if not name:
            continue
        problem = ssid_problem(name)  # the one rule list (app/text_rules.py), equal to the agent's Test-PolSsid
        if problem is not None:
            raise ValueError(f'Wi-Fi network "{name[:40]}" is refused: {problem}')
        if name not in out:
            out.append(name)
    if len(out) > MAX_SSIDS:
        raise ValueError(f"Wi-Fi: at most {MAX_SSIDS} office networks")
    return out


def clean_sites(raw: Any, label: str = "Websites") -> list[str]:
    """A website list, each pattern normalized (text_rules.normalize_site) and checked, duplicates dropped."""
    out: list[str] = []
    for s in raw if isinstance(raw, list) else []:
        text = str(s or "").strip()
        if not text:
            continue
        if len(text) > 2 * SITE_MAX_CHARS:  # refused before any further work on it
            raise ValueError(f'{label}: "{text[:60]}" is refused: it is longer than {SITE_MAX_CHARS} characters')
        site = normalize_site(text)
        problem = site_problem(site)
        if problem is not None:
            raise ValueError(f'{label}: "{text[:60]}" is refused: {problem}')
        if site not in out:
            out.append(site)
    return out


def clean_entry(key: str, raw: Any) -> dict[str, Any]:
    """One setting {mode, value, ssids?, sites?, items?, custom?} checked. Enforcing "office Wi-Fi only" needs at least
    one network: an empty list would cut every PC off its Wi-Fi. Enforcing "allow only these sites" needs at least one
    site (the never-block sites stay open, but an empty list would otherwise look like "no limit"). Remote tools and
    cloud drives: `items` (the ticked programs) only when not every program is ticked, `custom` only when there are
    own programs (restriction_programs.py), so an entry saved before request 143 reads back unchanged."""
    return _clean_entry(key, raw, stored=False)


def _clean_entry(key: str, raw: Any, stored: bool) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"{key}: expected {{mode, value}}")
    mode = str(raw.get("mode") or "off")
    if mode not in MODES:
        raise ValueError(f"{BY_KEY[key].label if key in BY_KEY else key}: mode must be off, report or enforce")
    value = check_value(key, raw.get("value", BY_KEY[key].values[0] if key in BY_KEY else ""))
    entry: dict[str, Any] = {"mode": mode, "value": value}
    if key == "wifi_office_only":
        entry["ssids"] = clean_ssids(raw.get("ssids"))
        if mode == "enforce" and value == "on" and not entry["ssids"]:
            raise ValueError("Wi-Fi: add at least one office network (SSID) before enforcing office Wi-Fi only")
    if key == "websites":
        entry["sites"] = clean_sites(raw.get("sites"))
        if len(entry["sites"]) > MAX_SITES:
            raise ValueError(f"Websites: at most {MAX_SITES} sites in one list")
        if sum(len(s) for s in entry["sites"]) > MAX_SITES_CHARS:
            raise ValueError(f"Websites: the list is too long ({MAX_SITES_CHARS // 1000}k characters at most)")
        if mode == "enforce" and value == "allow" and not entry["sites"]:
            raise ValueError("Websites: add at least one site before enforcing allow only")
    if key in PROGRAM_SETTINGS:
        label = BY_KEY[key].label
        items = rp.clean_items(key, raw.get("items"), stored)
        custom = rp.clean_custom(raw.get("custom"), label, stored)
        if items is not None:
            entry["items"] = items
        if custom:
            entry["custom"] = custom
    return entry


def profile_entry(raw: dict[str, Any], key: str) -> Any:
    """The stored entry of one setting in a profile's settings, or None when the profile has none (then the setting is
    off). A profile saved before request 143 has no hotspot: the PC's hotspot then follows tethering, as it did."""
    if key in raw:
        return raw[key]
    if key == HOTSPOT and isinstance(raw.get("tethering"), dict):
        return {"mode": raw["tethering"].get("mode"), "value": raw["tethering"].get("value")}
    return None


def clean_settings(raw: Any) -> dict[str, dict[str, Any]]:
    """A profile's settings, complete: every setting of SETTINGS (a missing one is mode "off"; a missing hotspot takes
    tethering's, see profile_entry)."""
    if not isinstance(raw, dict):
        raise ValueError("settings: expected an object")
    unknown = [k for k in raw if k not in BY_KEY]
    if unknown:
        raise ValueError(f"Unknown settings: {', '.join(sorted(map(str, unknown))[:10])}")
    out: dict[str, dict[str, Any]] = {}
    for d in SETTINGS:
        given = profile_entry(raw, d.key)
        if given is not None:
            out[d.key] = clean_entry(d.key, given)
        else:
            out[d.key] = {"mode": "off", "value": d.values[0]}
            if d.key == "wifi_office_only":
                out[d.key]["ssids"] = []
            if d.key == "websites":
                out[d.key]["sites"] = []
    return out


def stored_entry(key: str, raw: Any) -> dict[str, Any]:
    """A stored setting read back (never raises: an odd stored value counts as off; an odd program list of remote
    tools / cloud drives counts as every program, never as fewer)."""
    try:
        return _clean_entry(key, raw, stored=True)
    except ValueError:
        return {"mode": "off", "value": BY_KEY[key].values[0]}


def always_allow_sites(never_block: Iterable[str]) -> list[str]:
    """What the agent must keep open: Orbit itself first, then the never-block sites (no duplicates)."""
    return list(dict.fromkeys([*ORBIT_SITES, *never_block]))


def never_block_sites(db: Session) -> list[str]:
    """The sites no website list can block, from the app setting (checked; an odd stored value counts as none)."""
    try:
        return clean_sites(get_setting(db, NEVER_BLOCK_KEY), "Never-block sites")[:MAX_NEVER_BLOCK]
    except ValueError:
        return []


def catalog() -> list[dict[str, Any]]:
    out = []
    for d in SETTINGS:
        values = (
            [{"value": "off", "label": "No lock"}]
            + [{"value": str(m), "label": f"{m} min"} for m in (1, 2, 5, 10, 15, 20, 30, 45, 60, 90, 120)]
            if d.key == "screen_lock"
            else [{"value": v, "label": d.value_labels[v]} for v in d.values]
        )
        item: dict[str, Any] = {
            "key": d.key,
            "label": d.label,
            "help": d.help,
            "rdp_only": d.rdp_only,
            "values": values,
        }
        if d.key in PROGRAM_SETTINGS:
            item["programs"] = rp.catalog_programs(d.key)
            item["max_custom"] = rp.MAX_CUSTOM
        out.append(item)
    return out


# ---- default profiles (the plan's §3 table; every setting in report mode) ------------------------------------------

STANDARD = "Standard office"
RDP_PROFILE = "RDP servers / shared PCs"


def _profile_values(**values: str) -> dict[str, dict[str, Any]]:
    base = {
        "usb_storage": "read_only",
        "cd_dvd": "blocked",
        "phones_storage": "blocked",
        "autorun": "off",
        "downloads": "block_programs",
        "uploads": "allowed",
        "rdp_clipboard": "allowed",
        "rdp_drives": "allowed",
        "rdp_devices": "allowed",
        "clipboard_history": "off",
        "clipboard_log": CLIPBOARD_DEFAULT,
        "remote_tools": "blocked",
        "wifi_office_only": "on",
        "tethering": "blocked",
        "hotspot": "blocked",
        "cloud_drives": "blocked",
        "screen_lock": "10",
    }
    base.update(values)
    out: dict[str, dict[str, Any]] = {}
    for key, value in base.items():
        out[key] = {"mode": "report", "value": value}
        if key == "wifi_office_only":
            out[key]["ssids"] = []
    return out


DEFAULT_PROFILES: tuple[tuple[str, str, dict[str, dict[str, Any]]], ...] = (
    (
        "IT (open)",
        "IT staff: everything allowed, only malware downloads blocked; remote tools reported.",
        _profile_values(
            usb_storage="allowed",
            cd_dvd="allowed",
            phones_storage="allowed",
            downloads="block_malware",
            remote_tools="blocked",
            wifi_office_only="off",
            tethering="allowed",
            hotspot="allowed",
            cloud_drives="allowed",
            clipboard_history="allowed",
            screen_lock="15",
        ),
    ),
    (
        STANDARD,
        "Most PCs: pendrives read only, no phones as storage, no program downloads, no remote tools.",
        _profile_values(),
    ),
    (
        "Back office / KYC",
        "Back office and KYC: company (encrypted) pendrives only; uploads stay allowed for exchange and KRA portals.",
        _profile_values(usb_storage="company_only"),
    ),
    (
        "Dealer desk (Trading PC)",
        "Dealer desks: no pendrives, all downloads and uploads blocked; screen lock 30 minutes.",
        _profile_values(usb_storage="blocked", downloads="block_all", uploads="blocked", screen_lock="30"),
    ),
    (
        RDP_PROFILE,
        "RDP servers and shared PCs: text may be pasted in, nothing copied out, no branch drives or phones.",
        _profile_values(
            usb_storage="blocked",
            rdp_clipboard="text_in",
            rdp_drives="blocked",
            rdp_devices="blocked",
            wifi_office_only="off",
            tethering="allowed",
            hotspot="allowed",
            screen_lock="off",
        ),
    ),
)


def ensure_defaults(db: Session, by: str = "orbit") -> bool:
    """The first start: the example profiles (all report only) and the two base assignments. Returns True when it
    made them. Never touches anything once a profile exists."""
    if db.scalar(select(RestrictionProfile.id).limit(1)) is not None:
        return False
    now = utcnow()
    made: dict[str, RestrictionProfile] = {}
    for name, description, values in DEFAULT_PROFILES:
        p = RestrictionProfile(
            name=name,
            description=description,
            settings=clean_settings(values),
            version=1,
            created_by=by,
            created_at=now,
            updated_by=by,
            updated_at=now,
        )
        db.add(p)
        made[name] = p
    db.flush()
    for target, name in (("default", STANDARD), ("rdp_hosts", RDP_PROFILE)):
        db.add(
            RestrictionAssignment(target=target, target_id=0, profile_id=made[name].id, updated_by=by, updated_at=now)
        )
    db.commit()
    return True


# ---- app settings: pause, change window, unlock limit ----------------------------------------------------------


def pause_state(db: Session) -> dict[str, Any]:
    raw = get_setting(db, PAUSE_KEY)
    if not isinstance(raw, dict):
        return {"on": bool(raw), "by": None, "at": None, "reason": None}
    return {"on": bool(raw.get("on")), "by": raw.get("by"), "at": raw.get("at"), "reason": raw.get("reason")}


def check_window(raw: Any) -> dict[str, Any]:
    """{start, end, weekends}: HH:MM in IST; start after end means overnight (23:45 -> 08:00)."""
    if not isinstance(raw, dict):
        raise ValueError("window: expected {start, end, weekends}")
    try:
        start, end = mhours.parse_hhmm(str(raw.get("start"))), mhours.parse_hhmm(str(raw.get("end")))
    except ValueError as exc:
        raise ValueError("Change window: use 24-hour HH:MM times, e.g. 23:45 and 08:00") from exc
    if start == end:
        raise ValueError("Change window: start and end must differ")
    return {"start": start.strftime("%H:%M"), "end": end.strftime("%H:%M"), "weekends": bool(raw.get("weekends"))}


def window_setting(db: Session) -> dict[str, Any]:
    try:
        return check_window(get_setting(db, WINDOW_KEY))
    except ValueError:
        return dict(DEFAULT_WINDOW)


def unlock_max_minutes(db: Session) -> int:
    try:
        n = int(get_setting(db, UNLOCK_MAX_KEY))
    except (TypeError, ValueError):
        return DEFAULT_UNLOCK_MAX
    return max(UNLOCK_MIN_MINUTES, min(UNLOCK_MAX_LIMIT, n))


def in_window(window: dict[str, Any], now: datetime) -> bool:
    """True when `now` is inside the change window (IST). Weekends (Saturday, Sunday) count whole when switched on."""
    local = now.astimezone(mhours.IST)
    if window.get("weekends") and local.weekday() >= 5:
        return True
    start, end = mhours.parse_hhmm(window["start"]), mhours.parse_hhmm(window["end"])
    t = time(local.hour, local.minute)
    if start > end:  # overnight
        return t >= start or t < end
    return start <= t < end


# ---- effective policy -----------------------------------------------------------------------------------------------


@dataclass
class Assignments:
    default: int | None = None
    rdp_hosts: int | None = None
    branches: dict[int, int] = field(default_factory=dict)
    rooms: dict[int, int] = field(default_factory=dict)
    devices: dict[int, int] = field(default_factory=dict)

    @classmethod
    def load(cls, db: Session) -> Assignments:
        a = cls()
        for r in db.scalars(select(RestrictionAssignment)):
            if r.target == "default":
                a.default = r.profile_id
            elif r.target == "rdp_hosts":
                a.rdp_hosts = r.profile_id
            elif r.target == "branch":
                a.branches[r.target_id] = r.profile_id
            elif r.target == "room":
                a.rooms[r.target_id] = r.profile_id
            elif r.target == "device":
                a.devices[r.target_id] = r.profile_id
        return a

    def for_room(self, room_id: int | None, branch_id: int | None) -> tuple[int | None, str]:
        if room_id is not None and room_id in self.rooms:
            return self.rooms[room_id], "room"
        if branch_id is not None and branch_id in self.branches:
            return self.branches[branch_id], "branch"
        return self.default, "default" if self.default is not None else "none"

    def for_branch(self, branch_id: int | None) -> tuple[int | None, str]:
        return self.for_room(None, branch_id)

    def for_device(self, d: Device) -> tuple[int | None, str]:
        for level in PRECEDENCE:
            if level == "device" and d.id in self.devices:
                return self.devices[d.id], "device"
            if level == "rdp_hosts" and d.type in RDP_HOST_TYPES and self.rdp_hosts is not None:
                return self.rdp_hosts, "rdp_hosts"
            if level == "room" and d.room_id is not None and d.room_id in self.rooms:
                return self.rooms[d.room_id], "room"
            if level == "branch" and d.room is not None and d.room.branch_id in self.branches:
                return self.branches[d.room.branch_id], "branch"
            if level == "default" and self.default is not None:
                return self.default, "default"
        return None, "none"


def applies_to(d: Device) -> bool:
    """Devices that get a policy: approved Windows devices with the Orbit agent (the Linux agent has no restriction
    engine)."""
    return d.state == "approved" and d.discovered_by == "agent" and d.type in AGENT_TYPES and not is_linux(d)


def all_off_policy(now: datetime) -> dict[str, Any]:
    """What a PC gets that should have no restrictions any more (retired, or no longer approved): every setting off,
    so the agent restores its before-values. The agent keeps its cached policy on any error answer (404 too), so a
    retired PC that still checks in is answered with this instead."""
    settings: dict[str, Any] = {}
    unlocks: list[dict[str, Any]] = []
    return {
        "format": POLICY_FORMAT,
        "policy_version": policy_version(settings, unlocks, False, True),
        "generated_at": iso(now),
        "profile": "",
        "paused": False,
        "settings": settings,
        "unlocks": unlocks,
        "stricter_allowed": True,
    }


def setting_applies(key: str, d: Device) -> bool:
    return key not in RDP_ONLY or d.type in RDP_HOST_TYPES


def exception_entry(e: RestrictionException) -> dict[str, Any]:
    """An exception's setting as a raw entry (checked by stored_entry). Remote tools / cloud drives keep their program
    lists in `programs` ({items?, custom?}; request 143)."""
    raw: dict[str, Any] = {"mode": e.mode, "value": e.value, "ssids": e.ssids or [], "sites": e.sites or []}
    progs = e.programs if isinstance(e.programs, dict) else {}
    if "items" in progs:
        raw["items"] = progs["items"]
    if progs.get("custom"):
        raw["custom"] = progs["custom"]
    return raw


def exception_programs(entry: dict[str, Any]) -> dict[str, Any] | None:
    """What an exception stores in `programs` for a checked entry (None: every built-in program, none of its own)."""
    out: dict[str, Any] = {}
    if entry.get("items") is not None:
        out["items"] = list(entry["items"])
    if entry.get("custom"):
        out["custom"] = list(entry["custom"])
    return out or None


@dataclass
class Effective:
    profile_id: int | None
    profile_name: str
    source: str
    settings: dict[str, dict[str, Any]]  # every applicable setting: {mode, value, ssids?, source, held?}
    enforce_on: bool = False  # "Enforce the blocks on this PC" is on (else every Enforce setting reports only)


# "Always (until I end it)" for unlocks and exceptions (request 159): stored as this far end time, so every check
# (active now, the PC's own clock, clean-up) works unchanged and the PC gets a real time in its policy.
ALWAYS = datetime(2100, 1, 1, tzinfo=UTC)


def is_always(t: datetime | None) -> bool:
    return t is not None and as_utc(t) >= ALWAYS


def until_text(t: datetime) -> str:
    """For audit entries: "always" or the ISO time."""
    return "always" if is_always(t) else as_utc(t).isoformat()


def enforce_active(row: RestrictionEnforce | None, now: datetime) -> bool:
    """The PC is switched to enforce: a row, and its optional end not reached."""
    return row is not None and (row.until is None or as_utc(row.until) > now)


@dataclass
class PolicyContext:
    """Everything device_policy() needs, read once (also for the whole fleet)."""

    now: datetime
    assignments: Assignments
    profiles: dict[int, RestrictionProfile]
    exceptions: dict[int, list[RestrictionException]]
    unlocks: dict[int, list[RestrictionUnlock]]
    paused: dict[str, Any]
    window: dict[str, Any]
    index: NetIndex
    market: tuple[list[str], str] | None
    never_block: list[str] = field(default_factory=list)  # app setting: sites no website list may block
    # Devices whose agent reports the record-only settings (RECORD_ONLY): only they get them in their policy, so an
    # older engine never logs "unknown setting" for them. A new engine reports every setting it knows, mode off too.
    capable: dict[str, frozenset[int]] = field(default_factory=dict)
    # Report only by default (user, 23 Oct 2026): the PCs switched to "Enforce the blocks on this PC".
    enforce: dict[int, RestrictionEnforce] = field(default_factory=dict)

    @classmethod
    def load(cls, db: Session, now: datetime | None = None, device_ids: Iterable[int] | None = None) -> PolicyContext:
        now = now or utcnow()
        ids = list(device_ids) if device_ids is not None else None
        exq = select(RestrictionException)
        unq = select(RestrictionUnlock).where(RestrictionUnlock.ended_at.is_(None), RestrictionUnlock.until > now)
        capq = select(RestrictionState.device_id, RestrictionState.setting).where(
            RestrictionState.setting.in_(tuple(REPORTED_FIRST))
        )
        exceptions: dict[int, list[RestrictionException]] = {}
        unlocks: dict[int, list[RestrictionUnlock]] = {}
        capable: dict[str, set[int]] = {k: set() for k in REPORTED_FIRST}
        enforce: dict[int, RestrictionEnforce] = {}
        chunks = [ids[i : i + 500] for i in range(0, len(ids), 500)] if ids is not None else [None]
        for chunk in chunks:
            eq = exq.where(RestrictionException.device_id.in_(chunk)) if chunk is not None else exq
            uq = unq.where(RestrictionUnlock.device_id.in_(chunk)) if chunk is not None else unq
            cq = capq.where(RestrictionState.device_id.in_(chunk)) if chunk is not None else capq
            fq = select(RestrictionEnforce)
            fq = fq.where(RestrictionEnforce.device_id.in_(chunk)) if chunk is not None else fq
            for f in db.scalars(fq):
                enforce[f.device_id] = f
            for e in db.scalars(eq):
                exceptions.setdefault(e.device_id, []).append(e)
            for u in db.scalars(uq.order_by(RestrictionUnlock.until)):
                unlocks.setdefault(u.device_id, []).append(u)
            for device_id, setting in db.execute(cq):
                capable[setting].add(int(device_id))
        return cls(
            now=now,
            assignments=Assignments.load(db),
            profiles={p.id: p for p in db.scalars(select(RestrictionProfile))},
            exceptions=exceptions,
            unlocks=unlocks,
            paused=pause_state(db),
            window=window_setting(db),
            index=load_index(db),
            market=market_open_now(db, now),
            never_block=never_block_sites(db),
            capable={k: frozenset(v) for k, v in capable.items()},
            enforce=enforce,
        )

    def enforced(self, d: Device) -> bool:
        """The PC is switched to "Enforce the blocks on this PC" (and its end, if any, not reached)."""
        return enforce_active(self.enforce.get(d.id), self.now)

    def sends(self, key: str, d: Device) -> bool:
        """The setting goes into this device's policy: every one, except a record-only setting or the hotspot the
        device's agent has never reported (an older engine would log it as unknown)."""
        return key not in REPORTED_FIRST or d.id in self.capable.get(key, frozenset())

    def sends_programs(self, d: Device) -> bool:
        """The program lists (items / custom) go to engines that know them: those that report the hotspot (PC Helper
        0.7.2, request 143). An older engine blocks its whole built-in list, as before."""
        return d.id in self.capable.get(HOTSPOT, frozenset())

    def clipboard_level(self, d: Device) -> str:
        """What the tray on this device records: the enforced clipboard_log value, else the default (metadata). An
        unlock or the emergency pause brings back the default, like the agent (docs/clipboard-report.md)."""
        if self.paused.get("on"):
            return CLIPBOARD_DEFAULT
        s = self.effective(d).settings.get(CLIPBOARD_LOG)
        if s is None or s["mode"] != "enforce":
            return CLIPBOARD_DEFAULT
        if any(u.setting == CLIPBOARD_LOG and as_utc(u.until) > self.now for u in self.unlocks.get(d.id, [])):
            return CLIPBOARD_DEFAULT
        return str(s["value"])

    def effective(self, d: Device, skip_exception: str | None = None) -> Effective:
        """The device's settings now. An exception that has ended counts no more (the profile applies again);
        `skip_exception` leaves one setting's exception out (what removing it would give)."""
        profile_id, source = self.assignments.for_device(d)
        profile = self.profiles.get(profile_id) if profile_id is not None else None
        raw = profile.settings if profile is not None and isinstance(profile.settings, dict) else {}
        settings: dict[str, dict[str, Any]] = {}
        for sd in SETTINGS:
            if not setting_applies(sd.key, d):
                continue
            given = profile_entry(raw, sd.key)
            entry = stored_entry(sd.key, given) if given is not None else {"mode": "off", "value": sd.values[0]}
            settings[sd.key] = {**entry, "source": source if profile is not None else "none"}
        for e in self.exceptions.get(d.id, []):
            if e.setting not in settings or e.setting == skip_exception or as_utc(e.until) <= self.now:
                continue
            entry = stored_entry(e.setting, exception_entry(e))
            settings[e.setting] = {
                **entry,
                "source": "exception",
                "exception_id": e.id,
                "note": e.note,
                "exception_until": e.until,
                "exception_by": e.created_by,
            }
        # Report only by default (user, 23 Oct 2026): an Enforce setting enforces only on a PC switched to "Enforce
        # the blocks on this PC", whatever gives it (default, branch, room, RDP servers, its own profile or an
        # exception). Every other PC gets it as Report only with the same value; `held` marks what would enforce.
        # The policy, its version, the dashboard's "required" state and the compliance view all read this.
        on = self.enforced(d)
        if not on:
            for s in settings.values():
                if s["mode"] == "enforce":
                    s["mode"] = "report"
                    s["held"] = True
        return Effective(profile_id, profile.name if profile is not None else "", source, settings, on)

    def trading(self, d: Device) -> bool:
        return on_trading_network(d, self.index)

    def stricter_allowed(self, d: Device) -> bool:
        if not self.trading(d):
            return True
        return self.market is None and in_window(self.window, self.now)


def canonical(data: Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def policy_version(settings: dict[str, Any], unlocks: list[dict[str, Any]], paused: bool, stricter: bool) -> str:
    """First 16 hex characters of SHA-256 over the canonical JSON of what the agent acts on (contract §2)."""
    body = {"settings": settings, "unlocks": unlocks, "paused": paused, "stricter_allowed": stricter}
    return hashlib.sha256(canonical(body).encode("ascii")).hexdigest()[:16]


def device_policy(ctx: PolicyContext, d: Device) -> dict[str, Any]:
    """The answer of GET /api/agent/policy for this device (contract §2). Only settings whose mode is not "off" are
    listed; while paused the list is empty (the agent restores every before-value)."""
    eff = ctx.effective(d)
    paused = bool(ctx.paused.get("on"))
    settings: dict[str, Any] = {}
    if not paused:
        for key, s in eff.settings.items():
            if s["mode"] == "off" or not ctx.sends(key, d):
                continue
            entry: dict[str, Any] = {"mode": s["mode"], "value": s["value"]}
            if key == "wifi_office_only":
                entry["ssids"] = list(s.get("ssids") or [])
                if s["value"] == "on" and not entry["ssids"]:
                    # Nothing to check against until the office Wi-Fi names are added; the agent refuses an empty list.
                    continue
            if key == "websites":
                entry["sites"] = list(s.get("sites") or [])
                entry["always_allow"] = always_allow_sites(ctx.never_block)
            if key in PROGRAM_SETTINGS and ctx.sends_programs(d):
                # Left out: every built-in program (an entry saved before request 143 gives the same policy as before).
                if s.get("items") is not None:
                    entry["items"] = list(s["items"])
                if s.get("custom"):
                    entry["custom"] = [{"name": c["name"], "exe": c["exe"]} for c in s["custom"]]
            settings[key] = entry
    unlocks = [
        {"id": u.id, "setting": u.setting, "until": iso(u.until)}
        for u in ctx.unlocks.get(d.id, [])
        if u.setting in BY_KEY and as_utc(u.until) > ctx.now and ctx.sends(u.setting, d)
    ]
    stricter = ctx.stricter_allowed(d)
    return {
        "format": POLICY_FORMAT,
        "policy_version": policy_version(settings, unlocks, paused, stricter),
        "generated_at": iso(ctx.now),
        "profile": eff.profile_name,
        "paused": paused,
        "settings": settings,
        "unlocks": unlocks,
        "stricter_allowed": stricter,
    }


def note_fetch(db: Session, d: Device, version: str, now: datetime) -> None:
    """Remember that the PC fetched its policy (the dashboard shows "fetched 3 min ago")."""
    st = db.scalar(select(RestrictionDeviceStatus).where(RestrictionDeviceStatus.device_id == d.id))
    if st is None:
        st = RestrictionDeviceStatus(device_id=d.id, policy_version="", usb_devices=[], errors=[], updated_at=now)
        db.add(st)
    st.last_fetch_at = now
    st.served_version = version
    st.updated_at = now


# ---- the agent's report (orbit.policy, contract §3) -----------------------------------------------------------------

KEY_POLICY = "orbit.policy"
VALUE_TYPE_TEXT = 4
LOOP_SECONDS = 300
HISTORY_OVERLAP = 90
DRIFT_WINDOW = timedelta(hours=24)
DRIFT_CRITICAL_COUNT = 3
KEEP_DAYS = 400
MAX_REPORT_ITEMS = 50


def _clip(value: Any, limit: int) -> str | None:
    if value is None or isinstance(value, (dict, list)):
        return None
    text = str(value).replace("\x00", "").strip()
    return text[:limit] or None


def _version_tuple(v: str | None) -> tuple[int, int, int] | None:
    m = re.fullmatch(r"(\d{1,4})\.(\d{1,4})\.(\d{1,6})", (v or "").strip())
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def old_agent(version: str | None) -> bool:
    """True when the version is known and older than 0.3.0 (no restriction engine)."""
    v = _version_tuple(version)
    return v is not None and v < MIN_AGENT


def parse_report(value: Any) -> dict[str, Any] | None:
    """One orbit.policy value, checked and clipped, or None when it isn't one. Unknown settings are dropped,
    an unknown state becomes "error"."""
    data = value
    if isinstance(value, str):
        try:
            data = json.loads(value)
        except ValueError:
            return None
    if not isinstance(data, dict) or not isinstance(data.get("settings", {}), dict):
        return None
    try:
        if int(data.get("v") or 0) < 1:
            return None
    except (TypeError, ValueError):
        return None
    settings: dict[str, dict[str, Any]] = {}
    for key, s in (data.get("settings") or {}).items():
        if key not in BY_KEY or not isinstance(s, dict):
            continue
        state = str(s.get("state") or "")
        detail = _clip(s.get("detail"), 255)
        if state not in STATES:
            detail = detail or f"Unknown state from the agent: {state[:40]}"
            state = "error"
        mode = str(s.get("mode") or "off")
        settings[key] = {
            "mode": mode if mode in MODES else "off",
            "required": _clip(s.get("required"), 64),
            "actual": _clip(s.get("actual"), 64),
            "state": state,
            "detail": detail,
        }
    blocked = []
    for b in (data.get("blocked") or [])[:MAX_REPORT_ITEMS] if isinstance(data.get("blocked"), list) else []:
        if not isinstance(b, dict):
            continue
        at = parse_ts(b.get("at")) if isinstance(b.get("at"), str) else None
        setting = str(b.get("setting") or "")
        what = _clip(b.get("what"), 255)
        if at is None or setting not in BY_KEY or not what:
            continue
        blocked.append({"at": at, "setting": setting, "what": what})
    usb = []
    for u in (data.get("usb_devices") or [])[:MAX_REPORT_ITEMS] if isinstance(data.get("usb_devices"), list) else []:
        if isinstance(u, dict) and _clip(u.get("name"), 160):
            usb.append(
                {
                    "name": _clip(u.get("name"), 160),
                    "class": _clip(u.get("class"), 64),
                    "storage": bool(u.get("storage")),
                    "vid_pid": _clip(u.get("vid_pid"), 16),
                }
            )
    errors = (
        [e for e in (_clip(x, 255) for x in (data.get("errors") or [])[:20]) if e]
        if isinstance(data.get("errors"), list)
        else []
    )
    return {
        "agent": _clip(data.get("agent"), 32),
        "edition": _clip(data.get("edition"), 64),
        "policy_version": (_clip(data.get("policy_version"), 16) or ""),
        "fetched_at": parse_ts(data.get("fetched_at")) if isinstance(data.get("fetched_at"), str) else None,
        "applied_at": parse_ts(data.get("applied_at")) if isinstance(data.get("applied_at"), str) else None,
        "paused": bool(data.get("paused")),
        "settings": settings,
        "usb_devices": usb,
        "blocked": blocked,
        "errors": errors,
    }


def device_label(d: Device) -> str:
    return f"{d.hostname} ({d.alias})" if d.alias else d.hostname


def blocked_key(at: datetime, setting: str, what: str) -> str:
    return hashlib.sha256(f"{iso(at)}|{setting}|{what}".encode()).hexdigest()[:40]


@dataclass
class ApplyResult:
    changes: int = 0
    events: int = 0
    blocked: int = 0


def apply_report(db: Session, d: Device, report: dict[str, Any], checked_at: datetime, now: datetime) -> ApplyResult:
    """Store one parsed report of one device: its status, the state per setting (a change is logged, and a change
    into drift / conflict raises one event), the blocked items (deduped). The caller commits."""
    res = ApplyResult()
    st = db.scalar(select(RestrictionDeviceStatus).where(RestrictionDeviceStatus.device_id == d.id))
    if st is None:
        st = RestrictionDeviceStatus(device_id=d.id, policy_version="", usb_devices=[], errors=[])
        db.add(st)
    st.agent_version = report["agent"]
    st.edition = report["edition"]
    st.policy_version = report["policy_version"]
    st.fetched_at = report["fetched_at"]
    st.applied_at = report["applied_at"]
    st.paused = report["paused"]
    st.usb_devices = report["usb_devices"]
    st.errors = report["errors"]
    st.checked_at = checked_at
    st.silent_at = None  # it reports again: a silence (check_silent) is over
    st.updated_at = now

    rows = {r.setting: r for r in db.scalars(select(RestrictionState).where(RestrictionState.device_id == d.id))}
    label = device_label(d)
    for key, s in report["settings"].items():
        row = rows.pop(key, None)
        before = row.state if row is not None else None
        if row is None:
            row = RestrictionState(device_id=d.id, setting=key, changed_at=checked_at)
            db.add(row)
        row.mode, row.required, row.actual = s["mode"], s["required"], s["actual"]
        row.detail, row.checked_at = s["detail"], checked_at
        if before == s["state"]:
            continue
        row.state = s["state"]
        row.changed_at = checked_at
        db.add(
            RestrictionStateChange(
                device_id=d.id,
                setting=key,
                at=checked_at,
                from_state=before,
                to_state=s["state"],
                required=s["required"],
                actual=s["actual"],
                detail=s["detail"],
            )
        )
        res.changes += 1
        if s["state"] in DRIFT_STATES and (before not in DRIFT_STATES or s["state"] == "conflict"):
            db.flush()
            recent = (
                db.scalar(
                    select(func.count(RestrictionStateChange.id)).where(
                        RestrictionStateChange.device_id == d.id,
                        RestrictionStateChange.to_state.in_(tuple(DRIFT_STATES)),
                        RestrictionStateChange.at >= checked_at - DRIFT_WINDOW,
                    )
                )
                or 0
            )
            critical = s["state"] == "conflict" or recent >= DRIFT_CRITICAL_COUNT
            what = BY_KEY[key].label
            if s["state"] == "conflict":
                title = f"Restriction keeps changing back on {label}: {what} (a local admin or local policy changes it)"
            else:
                title = (
                    f"Restriction changed on {label}: {what} is {value_label(key, s['actual'])}, "
                    f"should be {value_label(key, s['required'])}"
                )
            db.add(
                Event(
                    at=checked_at,
                    severity="critical" if critical else "warning",
                    kind="restriction_drift",
                    title=title[:255],
                    device_id=d.id,
                )
            )
            res.events += 1
    for row in rows.values():  # settings the agent no longer reports (now off)
        db.delete(row)

    # Blocked items: stored once (by key); report mode means "would have been blocked".
    items = report["blocked"]
    if items:
        keys = {blocked_key(b["at"], b["setting"], b["what"]): b for b in items}
        have = set(
            db.scalars(
                select(RestrictionBlocked.key).where(
                    RestrictionBlocked.device_id == d.id, RestrictionBlocked.key.in_(list(keys))
                )
            )
        )
        new_storage: list[str] = []
        for k, b in keys.items():
            if k in have:
                continue
            would = report["settings"].get(b["setting"], {}).get("mode") == "report"
            db.add(
                RestrictionBlocked(
                    device_id=d.id, at=b["at"], setting=b["setting"], what=b["what"], would=would, key=k, created_at=now
                )
            )
            res.blocked += 1
            if b["setting"] in STORAGE_SETTINGS and not would:
                new_storage.append(b["what"])
        if new_storage:
            more = len(new_storage) - 1
            title = f"USB drive blocked on {label}: {new_storage[0]}" + (f" and {more} more" if more > 0 else "")
            db.add(Event(at=checked_at, severity="info", kind="usb_blocked", title=title[:255], device_id=d.id))
            res.events += 1
    return res


@dataclass
class LoopState:
    since: int | None = None
    last_run: datetime | None = None  # the last successful run
    # Since when the loop has run without a gap (Orbit restarted, the VM paused): check_silent only counts silence
    # that Orbit itself watched, so a backlog of reports that Zabbix has not passed on yet never looks like silence.
    watching_since: datetime | None = None


@dataclass
class RunResult:
    devices: int = 0
    reports: int = 0
    changes: int = 0
    events: int = 0
    blocked: int = 0
    forgotten: int = 0  # devices back on an agent older than 0.3.0 (now "not reported")
    silent: int = 0  # devices newly flagged "silent after a drift" (one critical event each)


def _clock(item: dict[str, Any]) -> int:
    try:
        return int(item.get("lastclock") or 0)
    except (TypeError, ValueError):
        return 0


def run_zabbix_policy(db: Session, client: Any, state: LoopState, now: datetime | None = None) -> RunResult:
    """One run: every orbit.policy value since the previous run (the first run: the latest only), oldest first; then
    the old-agent reset and the "silent after a drift" check."""
    now = now or utcnow()
    now_ts = int(now.timestamp())
    if state.last_run is None or state.watching_since is None or now - state.last_run > LOOP_GAP:
        state.watching_since = now
    res = RunResult()
    devices = db.scalars(
        select(Device).where(
            Device.zabbix_host_id.is_not(None), Device.state != "retired", Device.discovered_by == "agent"
        )
    ).all()
    by_host = {str(d.zabbix_host_id): d for d in devices}
    res.devices = len(by_host)
    if by_host:
        items = client.item_get(hostids=list(by_host), filter={"key_": [KEY_POLICY]})
        items = [it for it in items if it.get("key_") == KEY_POLICY and str(it.get("hostid")) in by_host]
        dev_of = {str(it["itemid"]): by_host[str(it["hostid"])] for it in items}
        if state.since is None:
            values = [(str(it["itemid"]), _clock(it), it.get("lastvalue")) for it in items if _clock(it)]
        else:
            since = state.since - HISTORY_OVERLAP
            fresh = [str(it["itemid"]) for it in items if _clock(it) >= since]
            rows = client.history_get(fresh, VALUE_TYPE_TEXT, since, now_ts) if fresh else []
            values = [(str(r.get("itemid")), int(r.get("clock") or 0), r.get("value")) for r in rows]
        for itemid, clk, value in sorted(values, key=lambda v: v[1]):
            d = dev_of.get(itemid)
            report = parse_report(value)
            if d is None or report is None:
                continue
            checked = datetime.fromtimestamp(clk, tz=now.tzinfo) if clk else now
            r = apply_report(db, d, report, checked, now)
            db.flush()
            res.reports += 1
            res.changes += r.changes
            res.events += r.events
            res.blocked += r.blocked
        state.since = now_ts
    res.forgotten = forget_old_agents(db, list(devices), now)
    res.silent = check_silent(db, list(devices), now, state.watching_since)
    db.commit()
    state.last_run = now
    return res


OLD_AGENT_GRACE = timedelta(hours=1)


def forget_old_agents(db: Session, devices: list[Device], now: datetime) -> int:
    """Marks devices whose Orbit agent (inventory) is older than 0.3.0 as not reported: their stored states go once
    the last orbit.policy value is more than an hour old (a freshly upgraded PC reports before its inventory says
    0.3.0, so a fresh report is kept). Returns how many devices were reset."""
    old = {d.id: d for d in devices if old_agent(d.agent_version)}
    if not old:
        return 0
    n = 0
    ids = list(old)
    for i in range(0, len(ids), 500):
        for st in db.scalars(
            select(RestrictionDeviceStatus).where(RestrictionDeviceStatus.device_id.in_(ids[i : i + 500]))
        ):
            if st.checked_at is None or as_utc(st.checked_at) > now - OLD_AGENT_GRACE:
                continue
            st.checked_at = None
            st.silent_at = None
            st.updated_at = now
            db.execute(delete(RestrictionState).where(RestrictionState.device_id == st.device_id))
            n += 1
    return n


# ---- "agent silent after a drift" (PHASE3-PLAN §8 and §10) ---------------------------------------------------------
# A PC whose restrictions were changed back (drift / conflict), or that blocked something, and that then stops sending
# orbit.policy may have had its policy task stopped or its agent tampered with by a local admin. Two cases:
# - its Zabbix agent keeps running (it has sent data for SILENT_AFTER since it was last back online) but no orbit.policy
#   for SILENT_AFTER, with a drift or a block in the SILENT_LOOKBACK before its last report;
# - the PC itself goes silent (offline) soon after a drift: the drift within SILENT_SOON before its last report. A block
#   alone doesn't count here: a user who plugs in a pendrive (blocked) and then shuts down is not tampering.
# One critical restriction_drift event per silence (RestrictionDeviceStatus.silent_at); the next report clears it.
# Only silence that Orbit watched itself counts (LoopState.watching_since): after an Orbit restart or a paused VM the
# reports Zabbix still has to pass on never look like silence.
SILENT_AFTER = timedelta(minutes=30)  # no orbit.policy for this long: 6 missed 5-minute reports
SILENT_LOOKBACK = timedelta(hours=24)
SILENT_SOON = timedelta(hours=1)
ALIVE_WINDOW = timedelta(minutes=10)  # the Zabbix agent counts as running when it sent data this recently
LOOP_GAP = timedelta(seconds=2 * LOOP_SECONDS)  # a longer gap between runs restarts the watch
ONLINE_EVENT = "device_online"  # live.py: raised when an approved device comes back online


def agent_running(d: Device, now: datetime) -> bool | None:
    """Is the device's Zabbix agent sending now? True / False, None when not known (no data yet)."""
    if d.last_seen_at is None:
        return None if d.last_online_state is None else False
    return d.last_online_state != "offline" and as_utc(d.last_seen_at) >= now - ALIVE_WINDOW


def _silence_causes(db: Session, ids: list[int], since: datetime) -> dict[int, list[tuple[datetime, str, bool]]]:
    """Per device: (when, what, is a drift) of every change into drift / conflict and every item really blocked (not
    "would") since `since`. A blocked item counts from when Orbit stored it (the PC's own clock may be wrong)."""
    out: dict[int, list[tuple[datetime, str, bool]]] = {}
    for i in range(0, len(ids), 500):
        chunk = ids[i : i + 500]
        drift_q = select(
            RestrictionStateChange.device_id, RestrictionStateChange.at, RestrictionStateChange.setting
        ).where(
            RestrictionStateChange.device_id.in_(chunk),
            RestrictionStateChange.to_state.in_(tuple(DRIFT_STATES)),
            RestrictionStateChange.at >= since,
        )
        for device_id, at, setting in db.execute(drift_q):
            label = BY_KEY[setting].label if setting in BY_KEY else setting
            out.setdefault(device_id, []).append((as_utc(at), f"{label} was changed on it", True))
        blocked_q = select(RestrictionBlocked.device_id, RestrictionBlocked.created_at, RestrictionBlocked.what).where(
            RestrictionBlocked.device_id.in_(chunk),
            RestrictionBlocked.would.is_(False),
            RestrictionBlocked.created_at >= since,
        )
        for device_id, at, what in db.execute(blocked_q):
            out.setdefault(device_id, []).append((as_utc(at), f"{what} was blocked", False))
    return out


def _online_since(db: Session, ids: list[int]) -> dict[int, datetime]:
    """When each device last came back online (its latest device_online event)."""
    out: dict[int, datetime] = {}
    for i in range(0, len(ids), 500):
        q = (
            select(Event.device_id, func.max(Event.at))
            .where(Event.kind == ONLINE_EVENT, Event.device_id.in_(ids[i : i + 500]))
            .group_by(Event.device_id)
        )
        for device_id, at in db.execute(q):
            if device_id is not None and at is not None:
                out[int(device_id)] = as_utc(at)
    return out


def _ist(t: datetime) -> str:
    return as_utc(t).astimezone(mhours.IST).strftime("%d %b %H:%M")


def check_silent(db: Session, devices: list[Device], now: datetime, watching_since: datetime | None) -> int:
    """Flags devices that went silent after a drift or a blocked item (see above): sets silent_at and raises one
    critical restriction_drift event per device. Returns how many were flagged now. The caller commits."""
    watched = as_utc(watching_since) if watching_since is not None else now
    by_id = {d.id: d for d in devices if applies_to(d)}
    if not by_id:
        return 0
    cands: dict[int, tuple[RestrictionDeviceStatus, datetime]] = {}  # device id -> (status, its last report)
    ids = list(by_id)
    for i in range(0, len(ids), 500):
        for st in db.scalars(
            select(RestrictionDeviceStatus).where(
                RestrictionDeviceStatus.device_id.in_(ids[i : i + 500]),
                RestrictionDeviceStatus.checked_at.is_not(None),
                RestrictionDeviceStatus.silent_at.is_(None),
            )
        ):
            if st.checked_at is None or old_agent(st.agent_version):
                continue
            last = as_utc(st.checked_at)
            if now - max(last, watched) >= SILENT_AFTER:
                cands[st.device_id] = (st, last)
    if not cands:
        return 0
    earliest = min(last for _, last in cands.values()) - SILENT_LOOKBACK
    causes = _silence_causes(db, list(cands), earliest)
    back_online = _online_since(db, list(cands))
    n = 0
    for device_id, (st, last) in cands.items():
        d = by_id[device_id]
        found = sorted(c for c in causes.get(device_id, []) if c[0] >= last - SILENT_LOOKBACK)
        if not found:
            continue
        cause = found[-1][1]
        running = agent_running(d, now)
        drifts = [c for c in found if c[2]]
        if running:
            # Sending for SILENT_AFTER since it was last back online (a PC that has just started reports soon).
            since = back_online.get(device_id)
            if since is not None and now - since < SILENT_AFTER:
                continue
            title = (
                f"Restrictions silent on {device_label(d)}: the Orbit agent runs, but no restriction report since "
                f"{_ist(last)} IST, after {cause}"
            )
        elif running is False and drifts and min(drifts[-1][0], last) >= last - SILENT_SOON:
            title = (
                f"Restrictions silent on {device_label(d)}: the PC went silent at {_ist(last)} IST, "
                f"soon after {drifts[-1][1]}"
            )
        else:
            continue
        st.silent_at = now
        st.updated_at = now
        db.add(Event(at=now, severity="critical", kind="restriction_drift", title=title[:255], device_id=device_id))
        n += 1
    return n


def prune(db: Session, now: datetime | None = None) -> int:
    cutoff = (now or utcnow()) - timedelta(days=KEEP_DAYS)
    n = 0
    for stmt in (
        delete(RestrictionStateChange).where(RestrictionStateChange.at < cutoff),
        delete(RestrictionBlocked).where(RestrictionBlocked.at < cutoff),
    ):
        n += int(db.execute(stmt).rowcount or 0)
    db.commit()
    return n


async def policy_loop(
    factory: sessionmaker[Session], provider: Provider, settings: Settings, stop: asyncio.Event
) -> None:
    """Every LOOP_SECONDS (zabbix mode): orbit.policy into Orbit's tables; once a day the clean-up. Never raises."""
    from .providers.zabbix import ZabbixError, ZabbixProvider

    zbx = provider if isinstance(provider, ZabbixProvider) else None
    if zbx is None:
        return
    state = LoopState()
    next_prune = 0.0

    def once() -> None:
        with factory() as db:
            r = run_zabbix_policy(db, zbx.client, state)
            if r.changes or r.events or r.blocked or r.silent:
                log.info(
                    "restrictions: %s reports, %s changes, %s events, %s blocked, %s silent after a drift",
                    r.reports,
                    r.changes,
                    r.events,
                    r.blocked,
                    r.silent,
                )

    def prune_once() -> None:
        with factory() as db:
            prune(db)

    while not stop.is_set():
        jobs: list[tuple[str, Any]] = [("restrictions", once)]
        if monotonic() >= next_prune:
            next_prune = monotonic() + 24 * 3600
            jobs.append(("restrictions clean-up", prune_once))
        for name, fn in jobs:
            try:
                await asyncio.to_thread(fn)
            except ZabbixError as exc:
                log.warning("%s failed: %s", name, exc)
            except Exception:
                log.exception("%s crashed", name)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=LOOP_SECONDS)


# ---- compliance (read side) -----------------------------------------------------------------------------------------


@dataclass
class DeviceCompliance:
    device: Device
    effective: Effective
    status: RestrictionDeviceStatus | None
    states: dict[str, RestrictionState]
    overall: str
    reported: bool
    version: str  # the policy version the PC should have now
    policy_current: bool
    unlocks: list[RestrictionUnlock]
    trading: bool
    stricter_allowed: bool
    silent_since: datetime | None = None  # silent after a drift (check_silent): its last report


def overall_state(
    paused: bool, reported: bool, eff: Effective, states: dict[str, RestrictionState], silent: bool = False
) -> str:
    if not reported:
        return "not_reported"
    if silent:
        return "silent"
    if paused:
        return "paused"
    active = {k: s for k, s in eff.settings.items() if s["mode"] != "off"}
    if not active:
        return "off"
    got = [states[k].state for k in active if k in states]
    if any(s in DRIFT_STATES for s in got):
        return "drift"
    if "error" in got:
        return "error"
    if any(s in PENDING_STATES for s in got):
        return "pending"
    # "Not supported" matters where something should be enforced (e.g. read-only USB on Windows Home).
    if any(states[k].state == "not_supported" for k, s in active.items() if k in states and s["mode"] == "enforce"):
        return "not_supported"
    if all(s["mode"] == "report" for s in active.values()):
        return "report_only"
    return "compliant"


def compliance_for(db: Session, devices: list[Device], now: datetime | None = None) -> list[DeviceCompliance]:
    """Compliance of these devices (devices that get no policy are left out)."""
    now = now or utcnow()
    devices = [d for d in devices if applies_to(d)]
    if not devices:
        return []
    ids = [d.id for d in devices]
    ctx = PolicyContext.load(db, now, ids)
    status: dict[int, RestrictionDeviceStatus] = {}
    states: dict[int, dict[str, RestrictionState]] = {}
    for i in range(0, len(ids), 500):
        chunk = ids[i : i + 500]
        for st in db.scalars(select(RestrictionDeviceStatus).where(RestrictionDeviceStatus.device_id.in_(chunk))):
            status[st.device_id] = st
        for row in db.scalars(select(RestrictionState).where(RestrictionState.device_id.in_(chunk))):
            states.setdefault(row.device_id, {})[row.setting] = row
    paused = bool(ctx.paused.get("on"))
    out = []
    for d in devices:
        st = status.get(d.id)
        # The report's own agent version decides; a PC that went back to an older agent is forgotten by the loop
        # (forget_old_agents) once its last report is an hour old.
        reported = st is not None and st.checked_at is not None and not old_agent(st.agent_version)
        silent = reported and st is not None and st.silent_at is not None and st.checked_at is not None
        eff = ctx.effective(d)
        policy = device_policy(ctx, d)
        dev_states = states.get(d.id, {}) if reported else {}
        out.append(
            DeviceCompliance(
                device=d,
                effective=eff,
                status=st,
                states=dev_states,
                overall=overall_state(paused, reported, eff, dev_states, silent),
                reported=reported,
                version=policy["policy_version"],
                policy_current=bool(st is not None and st.policy_version == policy["policy_version"]),
                unlocks=ctx.unlocks.get(d.id, []),
                trading=ctx.trading(d),
                stricter_allowed=policy["stricter_allowed"],
                silent_since=as_utc(st.checked_at) if silent and st is not None and st.checked_at else None,
            )
        )
    return out


def counts(items: list[DeviceCompliance]) -> dict[str, int]:
    out = dict.fromkeys(DEVICE_STATES, 0)
    for c in items:
        out[c.overall] = out.get(c.overall, 0) + 1
    out["devices"] = len(items)
    return out


def drift_rows(c: DeviceCompliance) -> list[dict[str, Any]]:
    """The settings of one device in drift or conflict, for the Security page's issues."""
    out = []
    for key, s in c.states.items():
        if s.state in DRIFT_STATES and key in BY_KEY:
            out.append(
                {
                    "setting": key,
                    "label": BY_KEY[key].label,
                    "state": s.state,
                    "required": value_label(key, s.required),
                    "actual": value_label(key, s.actual),
                }
            )
    return sorted(out, key=lambda r: SETTING_KEYS.index(r["setting"]))


def silent_detail(c: DeviceCompliance, now: datetime | None = None) -> str | None:
    """What a "silent" device's state means, in plain English (device page, Security page issue); None otherwise."""
    if c.silent_since is None:
        return None
    since = f"{_ist(c.silent_since)} IST"
    if agent_running(c.device, now or utcnow()):
        return (
            f"The Orbit agent on this PC is running, but it has sent no restriction report since {since}, shortly "
            "after a restriction was changed on it or something was blocked. Someone may have stopped the Orbit Policy "
            "task. Fix: check the PC now (Apply now starts the task again) and who is a local admin on it."
        )
    return (
        f"This PC stopped reporting at {since}, soon after a restriction was changed on it or something was blocked, "
        "and is silent now. Fix: check the PC when it is back on; if it was only switched off, its next report clears "
        "this."
    )


def security_issues(c: DeviceCompliance | None) -> list[dict[str, Any]]:
    """Security page issues of kind restriction_drift (the shape of risk.security_issues): one per setting in drift
    (warning) or conflict (critical), and one (critical) when the agent went silent after a drift."""
    if c is None or not c.reported:
        return []
    out = []
    silent = silent_detail(c)
    if silent is not None:
        out.append(
            {
                "kind": "restriction_drift",
                "severity": "critical",
                "title": "Stopped reporting restrictions after a drift",
                "detail": silent,
                "port": None,
            }
        )
    for r in drift_rows(c):
        conflict = r["state"] == "conflict"
        if conflict:
            title = f"Restriction keeps changing back: {r['label']}"
            detail = (
                f"Should be {r['required']}, found {r['actual']}. Orbit put it back 3 or more times in 24 hours and "
                "it keeps changing: a local admin or a local Group Policy changes it. Fix: find out who; staff should "
                "be standard users, not local admins."
            )
        else:
            title = f"Restriction changed on the PC: {r['label']}"
            detail = (
                f"Should be {r['required']}, found {r['actual']}. Orbit puts it back within 15 minutes. Fix: if it "
                "keeps happening, check who is a local admin on this PC."
            )
        out.append(
            {
                "kind": "restriction_drift",
                "severity": "critical" if conflict else "warning",
                "title": title,
                "detail": detail,
                "port": None,
            }
        )
    return out


def security_counts(items: Iterable[DeviceCompliance]) -> dict[str, int]:
    """The Security page's "Restrictions" tile: devices that get a policy, by overall state."""
    return counts(list(items))


# ---- the compliance report (Excel sheets Restrictions and Unlocks) -------------------------------------------------

DEVICE_STATE_TEXT = {
    "silent": "Silent after a drift (no restriction report)",
    "compliant": "Compliant",
    "drift": "Drift",
    "error": "Error",
    "pending": "Waiting (restart or change window)",
    "not_supported": "Not supported on this PC",
    "not_reported": "Not reported (agent older than 0.3.0)",
    "paused": "Paused",
    "report_only": "Report only",
    "off": "No restrictions",
}
STATE_TEXT = {
    "ok": "OK",
    "drift": "Drift",
    "conflict": "Conflict",
    "restart_pending": "Restart pending",
    "waiting_window": "Waiting for the change window",
    "report_only": "Report only",
    "unlocked": "Unlocked",
    "not_supported": "Not supported",
    "error": "Error",
    "off": "Off",
}


REPORT_DRIFT_DAYS = 30  # the compliance page counts each device's drifts over this many days
REPORT_UNLOCK_DAYS = 365  # the Unlocks sheet: the last year (SEBI cyber audit)
LINUX_TEXT = "Not applicable (Linux: no restriction engine)"


def drift_counts(db: Session, ids: list[int], since: datetime) -> dict[int, int]:
    """Per device: how often a setting changed into drift or conflict since `since`."""
    out: dict[int, int] = {}
    for i in range(0, len(ids), 500):
        q = (
            select(RestrictionStateChange.device_id, func.count(RestrictionStateChange.id))
            .where(
                RestrictionStateChange.device_id.in_(ids[i : i + 500]),
                RestrictionStateChange.to_state.in_(tuple(DRIFT_STATES)),
                RestrictionStateChange.at >= since,
            )
            .group_by(RestrictionStateChange.device_id)
        )
        for device_id, n in db.execute(q):
            out[int(device_id)] = int(n or 0)
    return out


def report_rows(db: Session, devices: list[Device], now: datetime) -> dict[str, Any]:
    """The restriction part of the compliance report (app/reports.py):
    - rows (Excel sheet Restrictions): one per device and enforced / reported setting, one "not reported" row for a
      device without a report, one "not applicable" row per Linux device;
    - unlocks (sheet Unlocks): the last REPORT_UNLOCK_DAYS days;
    - devices (the page): per device that gets a policy its profile, state, drifts in the last REPORT_DRIFT_DAYS days,
      active unlocks and last check;
    - summary: devices per overall state, plus Linux devices (not applicable), drifts, active unlocks and unlocks."""
    items = compliance_for(db, devices, now)
    drifts = drift_counts(db, [c.device.id for c in items], now - timedelta(days=REPORT_DRIFT_DAYS))
    rows: list[dict[str, Any]] = []
    page: list[dict[str, Any]] = []
    for c in items:
        d = c.device
        room = d.room
        where = f"{room.branch.name} → {room.name}" if room is not None else None
        checked = c.status.checked_at if c.status is not None and c.reported else None
        base = {
            "hostname": d.hostname,
            "where": where,
            "profile": c.effective.profile_name or None,
            "device_state": DEVICE_STATE_TEXT[c.overall],
            "checked_at": checked,
        }
        page.append(
            {
                "id": d.id,
                "hostname": d.hostname,
                "alias": d.alias,
                "user_name": pc_user_name(d.assigned_user),
                "type": d.type,
                "branch_name": room.branch.name if room is not None else None,
                "room_name": room.name if room is not None else None,
                "profile": c.effective.profile_name or None,
                "profile_source": c.effective.source,
                "state": c.overall,
                "drift_count": drifts.get(d.id, 0),
                "drifting": [r["label"] for r in drift_rows(c)],
                "active_unlocks": [
                    {
                        "setting": u.setting,
                        "setting_label": BY_KEY[u.setting].label if u.setting in BY_KEY else u.setting,
                        "until": u.until,
                    }
                    for u in c.unlocks
                ],
                "checked_at": checked,
                "silent_since": c.silent_since,
            }
        )
        active = [k for k, s in c.effective.settings.items() if s["mode"] != "off"]
        if not c.reported or not active:
            rows.append({**base, "setting": None, "mode": None, "required": None, "actual": None, "state": None})
            continue
        for key in active:
            s = c.states.get(key)
            eff = c.effective.settings[key]
            rows.append(
                {
                    **base,
                    "setting": BY_KEY[key].label,
                    "mode": MODE_LABELS[eff["mode"]],
                    "required": value_label(key, s.required if s is not None else eff["value"]),
                    "actual": value_label(key, s.actual) if s is not None else None,
                    "state": STATE_TEXT.get(s.state, s.state) if s is not None else "Not reported yet",
                }
            )
    # Linux devices of the report: listed, with no restriction rule applied to them.
    linux = [d for d in devices if is_linux(d) and d.state == "approved" and d.type in AGENT_TYPES]
    for d in linux:
        room = d.room
        rows.append(
            {
                "hostname": d.hostname,
                "where": f"{room.branch.name} → {room.name}" if room is not None else None,
                "profile": None,
                "device_state": LINUX_TEXT,
                "checked_at": None,
                "setting": None,
                "mode": None,
                "required": None,
                "actual": None,
                "state": None,
            }
        )
    ids = [c.device.id for c in items]
    host = {c.device.id: c.device for c in items}
    unlocks: list[dict[str, Any]] = []
    since = now - timedelta(days=REPORT_UNLOCK_DAYS)
    for i in range(0, len(ids), 500):
        q = select(RestrictionUnlock).where(
            RestrictionUnlock.device_id.in_(ids[i : i + 500]), RestrictionUnlock.created_at >= since
        )
        for u in db.scalars(q):
            d = host[u.device_id]
            end = as_utc(u.ended_at) if u.ended_at is not None and as_utc(u.ended_at) < as_utc(u.until) else None
            stop = end or as_utc(u.until)
            room = d.room
            unlocks.append(
                {
                    "hostname": d.hostname,
                    "where": f"{room.branch.name} → {room.name}" if room is not None else None,
                    "setting": BY_KEY[u.setting].label if u.setting in BY_KEY else u.setting,
                    "by": u.created_by,
                    "from": u.starts_at,
                    "until": u.until,
                    "ended_at": end,
                    "ended_by": u.ended_by if end is not None else None,
                    "minutes": max(0, round((stop - as_utc(u.starts_at)).total_seconds() / 60)),
                    "reason": u.reason,
                }
            )
    unlocks.sort(key=lambda r: r["from"], reverse=True)
    return {
        "rows": rows,
        "unlocks": unlocks,
        "devices": page,
        "drift_days": REPORT_DRIFT_DAYS,
        "unlock_days": REPORT_UNLOCK_DAYS,
        "summary": {
            **counts(items),
            "not_applicable": len(linux),
            "drift_changes": sum(drifts.values()),
            "active_unlocks": sum(len(c.unlocks) for c in items),
            "unlocks": len(unlocks),
        },
    }


# ---- "Apply now": a control job that starts the PC's policy task ------------------------------------------------

APPLY_KIND = "policy.apply"
APPLY_EXPIRES = timedelta(minutes=30)
APPLY_TIMEOUT = 60
APPLY_SCRIPT = (
    "$out = & schtasks.exe /run /tn '\\Orbit\\Orbit Policy' 2>&1 | Out-String\n"
    "$code = $LASTEXITCODE\n"
    "Write-Output $out.Trim()\n"
    'Write-Output "ORBIT-EXIT $code"\n'
)
_EXIT_RE = re.compile(r"ORBIT-EXIT\s+(-?\d+)")
NO_TASK = "The Orbit Policy task is not on this PC (it comes with Orbit agent 0.3.0)"
NOT_APPLICABLE = "Restrictions are for Windows PCs and servers with the Orbit agent"


def apply_outcome(result: CommandResult) -> TargetOutcome:
    m = _EXIT_RE.search(result.output or "")
    output = _EXIT_RE.sub("", result.output or "").strip() or None
    if m is None:
        if result.ok:
            return TargetOutcome("ok", None, output or "Policy task started", result.exit_code)
        return TargetOutcome("failed", result.error or "The PC did not start the policy task", output)
    code = int(m.group(1))
    if code == 0:
        return TargetOutcome("ok", None, "Policy task started: the PC fetches and applies its policy now", 0)
    return TargetOutcome("failed", NO_TASK if code == 1 else f"schtasks ended with exit code {code}", output, code)


def _run_apply(ctx: JobContext) -> TargetOutcome:
    result = ctx.mesh.run_command(ctx.node_id, APPLY_SCRIPT, shell="powershell", timeout_seconds=APPLY_TIMEOUT)
    return apply_outcome(result)


register(
    APPLY_KIND,
    Handler(run=_run_apply, timeout_seconds=APPLY_TIMEOUT + 120, extra={"retry": True, "expires_in": APPLY_EXPIRES}),
)


def apply_title(devices: list[Device], pause: bool = False) -> str:
    what = devices[0].hostname if len(devices) == 1 else f"{len(devices)} devices"
    return f"Emergency pause: restrictions off now on {what}" if pause else f"Apply restrictions now on {what}"


# ---- demo data ------------------------------------------------------------------------------------------------------


def _h(*parts: object) -> float:
    digest = hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()
    return int(digest[:8], 16) / 0xFFFFFFFF


def _edition(d: Device) -> str:
    name = str((d.os or {}).get("name") or "")
    if "server" in name.lower():
        return "ServerStandard"
    if "home" in name.lower():
        return "Core"
    return "Professional"


DEMO_ENFORCED = {STANDARD: ("usb_storage", "downloads", "autorun", "remote_tools"), "IT (open)": ("downloads",)}


def seed_demo(db: Session, now: datetime | None = None) -> None:
    """Demo mode: the default profiles, a few assignments and exceptions, believable reports per device (some
    without the new agent), drift history, blocked USB drives and unlocks. No events (the demo's event list stays
    as it was). Hash-picked: no random draws."""
    from .providers.demo import DEMO_SHARED_PC, DEMO_TRADING_PC

    now = now or utcnow()
    ensure_defaults(db, "admin")
    profiles = {p.name: p for p in db.scalars(select(RestrictionProfile))}
    # A pilot: the default profile enforces four settings, the IT room's profile one (the rest stays report only).
    for name, keys in DEMO_ENFORCED.items():
        p = profiles.get(name)
        if p is None:
            continue
        settings = {k: dict(v) for k, v in (p.settings or {}).items()}
        for k in keys:
            settings[k]["mode"] = "enforce"
        p.settings = settings
        p.version += 1
        p.updated_at = now - timedelta(days=3)
    rooms = {(r.branch.code, r.code): r for r in db.scalars(select(Room))}
    by_name = {d.hostname: d for d in db.scalars(select(Device).where(Device.state == "approved"))}
    assign = [("room", ("HO", "R3"), "IT (open)"), ("room", ("HO", "R1"), "Back office / KYC")]
    for target, key, name in assign:
        room = rooms.get(key)
        if room is not None and name in profiles:
            db.add(
                RestrictionAssignment(
                    target=target, target_id=room.id, profile_id=profiles[name].id, updated_by="admin"
                )
            )
    trader = by_name.get(DEMO_TRADING_PC)
    if trader is not None and "Dealer desk (Trading PC)" in profiles:
        db.add(
            RestrictionAssignment(
                target="device",
                target_id=trader.id,
                profile_id=profiles["Dealer desk (Trading PC)"].id,
                updated_by="admin",
            )
        )
    kyc = by_name.get("HO-R1-PC03")
    if kyc is not None:
        db.add(
            RestrictionException(
                device_id=kyc.id,
                setting="uploads",
                mode="enforce",
                value="allowed",
                ssids=[],
                note="Uploads KYC documents to the KRA portal",
                until=now + timedelta(days=20),
                created_by="admin",
                created_at=now - timedelta(days=2),
                updated_at=now - timedelta(days=2),
            )
        )
    devices = [d for d in by_name.values() if applies_to(d)]
    # The demo pilot: its PCs are switched to "Enforce the blocks on this PC" (a real install starts with none).
    for d in devices:
        db.add(RestrictionEnforce(device_id=d.id, reason="Demo pilot", set_by="admin", set_at=now - timedelta(days=3)))
    db.flush()

    ctx = PolicyContext.load(db, now)
    unlock_host = by_name.get("HO-R2-PC04")
    if unlock_host is not None:
        db.add(
            RestrictionUnlock(
                device_id=unlock_host.id,
                setting="usb_storage",
                starts_at=now - timedelta(minutes=40),
                until=now + timedelta(minutes=80),
                reason="Copy the audit files for the visiting auditor",
                created_by="admin",
                created_at=now - timedelta(minutes=40),
            )
        )
        db.add(
            RestrictionUnlock(
                device_id=unlock_host.id,
                setting="usb_storage",
                starts_at=now - timedelta(days=3, hours=2),
                until=now - timedelta(days=3),
                reason="Install the DSC token driver",
                created_by="admin",
                created_at=now - timedelta(days=3, hours=2),
                ended_at=now - timedelta(days=3, hours=1, minutes=10),
                ended_by="admin",
            )
        )
        db.flush()
        ctx = PolicyContext.load(db, now)
    silent_done = False
    for d in devices:
        if _h(d.hostname, "rx-agent") < 0.08 and d.hostname not in (DEMO_SHARED_PC, DEMO_TRADING_PC):
            continue  # still on an older agent: "not reported"
        policy = device_policy(ctx, d)
        eff = ctx.effective(d)
        checked = now - timedelta(minutes=1 + int(_h(d.hostname, "rx-min") * 9))
        # At most one problem per PC: about 1% keep changing back (conflict), 4% drift, 3% wait for a restart.
        incident = _h(d.hostname, "rx-incident")
        problem = (
            ("remote_tools", "conflict")
            if incident < 0.012
            else ("downloads", "drift")
            if incident < 0.05
            else ("usb_storage", "restart_pending")
            if incident < 0.08
            else None
        )
        # The first drifting office PC went silent after its drift: no report for 2 hours ("silent", check_silent).
        silent = (
            not silent_done
            and problem == ("downloads", "drift")
            and eff.settings.get("downloads", {}).get("mode") == "enforce"
            and d.type == "pc"
            and d.hostname not in (DEMO_SHARED_PC, DEMO_TRADING_PC, "HO-R2-PC04", "HO-R2-PC07")
        )
        if silent:
            silent_done = True
            checked = now - timedelta(hours=2)
        st = RestrictionDeviceStatus(
            device_id=d.id,
            agent_version="0.3.0",
            edition=_edition(d),
            policy_version=policy["policy_version"],
            fetched_at=checked - timedelta(minutes=3),
            applied_at=checked - timedelta(minutes=3),
            paused=False,
            usb_devices=[],
            errors=[],
            checked_at=checked,
            last_fetch_at=checked - timedelta(minutes=3),
            served_version=policy["policy_version"],
            silent_at=now - timedelta(minutes=85) if silent else None,
            updated_at=checked,
        )
        db.add(st)
        unlocked = {u.setting for u in ctx.unlocks.get(d.id, [])}
        for key, s in eff.settings.items():
            # The demo's agents are 0.3.0: they don't know the record-only settings or the hotspot (their policy leaves
            # them out; their tethering covers the hotspot).
            if s["mode"] == "off" or key in REPORTED_FIRST:
                continue
            value = s["value"]
            actual = BY_KEY[key].values[0] if key != "screen_lock" else "15"
            state = "report_only" if s["mode"] == "report" else "ok"
            detail = None
            if s["mode"] == "enforce":
                actual = value
                if key in unlocked:
                    state, actual = "unlocked", BY_KEY[key].values[0]
                elif problem == (key, "conflict"):
                    state, actual = "conflict", BY_KEY[key].values[0]
                    detail = "Put back 3 times in 24 hours; it keeps changing back"
                elif problem == (key, "drift"):
                    state, actual = "drift", BY_KEY[key].values[0]
                    detail = "Changed on the PC; Orbit puts it back within 15 minutes"
                elif problem == (key, "restart_pending"):
                    state, actual = "restart_pending", BY_KEY[key].values[0]
                    detail = "Takes full effect after the next restart"
            elif key == "screen_lock" and s["mode"] == "report":
                actual = "15" if _h(d.hostname, "rx-lock") < 0.7 else "off"
            db.add(
                RestrictionState(
                    device_id=d.id,
                    setting=key,
                    mode=s["mode"],
                    required=value,
                    actual=actual,
                    state=state,
                    detail=detail,
                    checked_at=checked,
                    changed_at=checked - timedelta(days=2) if state in ("ok", "report_only") else checked,
                )
            )
            if state in DRIFT_STATES:
                for hours, frm, to in ((30, "ok", "drift"), (29, "drift", "ok"), (0, "ok", state)):
                    db.add(
                        RestrictionStateChange(
                            device_id=d.id,
                            setting=key,
                            at=checked - timedelta(hours=hours),
                            from_state=frm,
                            to_state=to,
                            required=value,
                            actual=actual if to != "ok" else value,
                            detail=detail if to != "ok" else None,
                        )
                    )
        if eff.settings.get("usb_storage", {}).get("mode") in ("report", "enforce") and _h(d.hostname, "rx-usb") < 0.12:
            would = eff.settings["usb_storage"]["mode"] == "report"
            for n, name in enumerate(
                ("SanDisk Cruzer Blade 32 GB", "HP v236w 16 GB")[: 1 + int(_h(d.hostname, "n") * 2)]
            ):
                at = now - timedelta(hours=2 + n * 20 + int(_h(d.hostname, "rx-at", n) * 30))
                db.add(
                    RestrictionBlocked(
                        device_id=d.id,
                        at=at,
                        setting="usb_storage",
                        what=name,
                        would=would,
                        key=blocked_key(at, "usb_storage", name),
                        created_at=at,
                    )
                )
    db.flush()
