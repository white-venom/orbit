"""Plain titles for the USB and peripheral events of the agent's orbit.usb item (collectors/usb.ps1,
docs/usb-events.md).

The agent sends a title too, but the dashboard's wording lives here, so a wording change needs no agent update:

    Pen drive SanDisk Cruzer Blade 32 GB plugged in (user ravi)
    Keyboard Logitech K120 unplugged
    Storage SanDisk Cruzer Blade 32 GB was plugged in while the PC was off - seen at boot 09:02
    Pen drive SanDisk Cruzer Blade 32 GB was plugged in while the PC was asleep - seen after sleep 13:00
    Pen drive Acme Quick stick was plugged in and removed while Orbit was not watching (10:41 to 10:42)

A usb_at_boot event's detail["power_on"] says how the PC came back: "boot" (a real start), "fast_startup" (Windows
"Shut down" with Fast Startup on: also "off"), "hibernate" or "sleep". Rows from older agents have none (read as "off").
Times are India time (IST), like the rest of the dashboard.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

USB_KINDS = ("usb_connected", "usb_removed", "usb_at_boot", "usb_unseen")

CLASS_LABEL = {
    "phone": "Phone",
    "keyboard": "Keyboard",
    "mouse": "Mouse",
    "printer": "Printer",
    "camera": "Camera",
    "audio": "Audio device",
    "network": "USB network adapter",
    "hub": "USB hub",
}
BIG_DISK_BYTES = 128e9

# detail["power_on"] -> (the PC was ..., seen ...). Anything else (boot, fast_startup, missing) is "off" / "at boot".
POWER_ON_WORDS = {
    "sleep": ("asleep", "after sleep"),
    "hibernate": ("hibernating", "after hibernate"),
}
OFF_WORDS = ("off", "at boot")


def _text(v: Any) -> str:
    return str(v).strip() if v is not None else ""


# O79 (22 Oct 2026): SERVER had 25+ open "USB device plugged in" alerts for its own hubs, raised again at every reboot.
# Hubs and composite parents are part of the PC, not something a person plugged in: no alert for them (the device's
# Events tab still lists them). Storage and phones are never treated as hubs.
_HUB_NAME = re.compile(r"(?i)\b(root hub|usb hub|generic (usb )?hub|usb composite device|host controller)\b|\bhub\b")
HUB_CLEANUP_SETTING = "alerts.usb_hub_cleanup"
HUB_CLEANUP_REASON = "USB hubs are not reported any more"


def is_hub(detail: dict[str, Any], title: str | None = None) -> bool:
    """A USB hub or a composite parent device ("USB Root Hub", "Generic USB Hub", "Intel(R) USB 3.0 eXtensible Host
    Controller", "USB Composite Device", class hub). Never true for storage or a phone."""
    cls = _text(detail.get("class")).lower()
    if cls in ("storage", "phone"):
        return False
    if cls == "hub":
        return True
    name = " ".join(_text(detail.get(k)) for k in ("name", "product", "model")) or _text(title)
    return bool(_HUB_NAME.search(name))


def class_label(detail: dict[str, Any]) -> str:
    cls = _text(detail.get("class"))
    if cls == "storage":
        size = detail.get("size_bytes")
        return "USB disk" if isinstance(size, (int, float)) and size > BIG_DISK_BYTES else "Pen drive"
    return CLASS_LABEL.get(cls, "USB device")


def power_on_words(detail: dict[str, Any]) -> tuple[str, str]:
    """("asleep", "after sleep") for a plug seen after a sleep; ("off", "at boot") after a start or Fast Startup."""
    return POWER_ON_WORDS.get(_text(detail.get("power_on")), OFF_WORDS)


def usb_at_boot_headline(detail: dict[str, Any]) -> str:
    """A usb_at_boot event in a few words, for any device class: "Pen drive was plugged in while the PC was asleep"."""
    state, _ = power_on_words(detail)
    return f"{class_label(detail)} was plugged in while the PC was {state}"


def _hhmm(at: datetime | None) -> str:
    if at is None:
        return ""
    from .market_hours import IST
    from .timeutil import as_utc

    return as_utc(at).astimezone(IST).strftime("%H:%M")


def _what(detail: dict[str, Any], label: str | None = None) -> str:
    name = _text(detail.get("name")) or " ".join(_text(detail.get(k)) for k in ("vendor", "product")).strip()
    size = detail.get("size_bytes")
    sized = isinstance(size, (int, float)) and not isinstance(size, bool) and size > 0
    gb = f" {round(size / 1e9, 1):g} GB" if sized else ""
    return f"{label or class_label(detail)} {name or 'device'}{gb}"


def usb_title(kind: str, detail: dict[str, Any], at: datetime | None = None) -> str | None:
    """The dashboard title of one USB event, or None when `kind` is not a USB kind or the detail is not the new
    shape."""
    if kind not in USB_KINDS or not isinstance(detail, dict) or not detail.get("class"):
        return None
    user = _text(detail.get("user")).split("\\")[-1]
    if kind == "usb_connected":
        return f"{_what(detail)} plugged in" + (f" (user {user})" if user else "")
    if kind == "usb_removed":
        return f"{_what(detail)} unplugged" + (f" (user {user})" if user else "")
    if kind == "usb_at_boot":
        label = "Storage" if detail.get("class") == "storage" else class_label(detail)
        state, seen = power_on_words(detail)
        when = f" {_hhmm(at)}" if at is not None else ""
        return f"{_what(detail, label)} was plugged in while the PC was {state} — seen {seen}{when}"
    from .timeutil import parse_ts

    a = parse_ts(detail["window_from"]) if isinstance(detail.get("window_from"), str) else None
    b = parse_ts(detail["window_to"]) if isinstance(detail.get("window_to"), str) else None
    span = f" ({_hhmm(a)} to {_hhmm(b)})" if a and b else (f" ({_hhmm(a)})" if a else "")
    return f"{_what(detail)} was plugged in and removed while Orbit was not watching{span}"
