"""Agent 0.2.4 hardware and security fields, cleaned for Device.hardware / Device.security (shapes in
docs/api-contract.md, "New agent data").

orbit.inventory -> hardware: monitors, peripherals (keyboards / mice), printers, network_link (cable or Wi-Fi).
orbit.security  -> security: bitlocker, local_admins, screen_lock, firewall.

Each field is kept only when the agent sent it: a missing key means "not reported yet" (an agent older than 0.2.4),
which the Security page, the compliance report and the device page show differently from "could not be read"
(e.g. `local_admins: null`, `bitlocker.system_drive: "unknown"`). Strings are clipped, unknown enum values become
"unknown", and lists are capped, so one odd agent value can never break the device page.
"""

from __future__ import annotations

from typing import Any

HARDWARE_KEYS = ("monitors", "peripherals", "printers", "network_link")
SECURITY_KEYS = ("bitlocker", "local_admins", "screen_lock", "firewall")
LINK_KINDS = ("ethernet", "wifi", "both", "none")
PROTECTION = ("on", "off", "unknown")
BITLOCKER_REASONS = ("not_installed", "access_denied", "error")
ADMIN_KINDS = ("user", "group")
ADMIN_SOURCES = ("local", "domain", "azure", "unknown")
LOCK_SOURCES = ("policy", "user", "none", "unknown")
FIREWALL_PROFILES = ("domain", "private", "public")
MAX_ITEMS = 50


def clip(value: Any, limit: int) -> str | None:
    """A display string from agent JSON: no NUL characters, trimmed, at most `limit` characters; None when empty."""
    if value is None or isinstance(value, (dict, list)):
        return None
    text = str(value).replace("\x00", "").strip()
    return text[:limit] or None


def _int(value: Any, lo: int, hi: int) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        return None
    return n if lo <= n <= hi else None


def _float(value: Any, lo: float, hi: float) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        n = round(float(value), 1)
    except (TypeError, ValueError):
        return None
    return n if lo <= n <= hi else None


def _opt_bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)][:MAX_ITEMS] if isinstance(value, list) else []


# ---- hardware -----------------------------------------------------------------------------------------------------


def monitors(raw: Any) -> list[dict[str, Any]]:
    return [
        {
            "manufacturer": clip(m.get("manufacturer"), 64),
            "model": clip(m.get("model"), 64),
            "serial": clip(m.get("serial"), 64),
            "year": _int(m.get("year"), 1990, 2100),
        }
        for m in _dicts(raw)
    ]


def _named(raw: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for d in _dicts(raw):
        name = clip(d.get("name"), 128)
        if name and name.lower() not in seen:
            seen.add(name.lower())
            out.append({"name": name})
    return out


def peripherals(raw: Any) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    return {"keyboards": _named(raw.get("keyboards")), "mice": _named(raw.get("mice"))}


def printers(raw: Any) -> list[dict[str, Any]]:
    out = []
    for p in _dicts(raw):
        name = clip(p.get("name"), 160)
        if not name:
            continue
        out.append(
            {
                "name": name,
                "driver": clip(p.get("driver"), 128),
                "port": clip(p.get("port"), 128),
                "network": p.get("network") is True,
                "default": p.get("default") is True,
                "shared": p.get("shared") is True,
            }
        )
    return out


def network_link(raw: Any) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    kind = raw.get("kind") if raw.get("kind") in LINK_KINDS else "none"
    wifi = raw.get("wifi")
    return {
        "kind": kind,
        "wifi": (
            {
                "ssid": clip(wifi.get("ssid"), 64),
                "signal_pct": _int(wifi.get("signal_pct"), 0, 100),
                "band": clip(wifi.get("band"), 16),
                "rx_mbps": _float(wifi.get("rx_mbps"), 0, 100000),
                "tx_mbps": _float(wifi.get("tx_mbps"), 0, 100000),
            }
            if isinstance(wifi, dict) and kind in ("wifi", "both")
            else None
        ),
    }


MESH_SERVICE_STATES = ("running", "stopped", "starting", "stopping", "paused", "missing", "unknown")
MESH_START_TYPES = ("auto", "delayed", "manual", "disabled", "boot", "system")
DEFENDER_LOGS = ("ok", "missing", "denied", "error")


def _hex16(value: Any) -> str | None:
    text = clip(value, 16)
    return text.lower() if text and len(text) == 16 and all(c in "0123456789abcdefABCDEF" for c in text) else None


def mesh_agent(raw: Any) -> dict[str, Any]:
    """T7 agents: the MeshCentral agent's health (agent/collectors/MeshAgentStatus.ps1), read by app/remote_link.py.
    The PC never sends the device group id itself, only mesh_id_hash (16 hex characters)."""
    raw = raw if isinstance(raw, dict) else {}
    service = raw.get("service")
    start = raw.get("start_type")
    log = raw.get("defender_log")
    host = clip(raw.get("server_host"), 128)
    checked = clip(raw.get("checked_host"), 128)
    hit = raw.get("defender")
    return {
        "service": service if service in MESH_SERVICE_STATES else "unknown",
        "start_type": start if start in MESH_START_TYPES else None,
        "exe": raw.get("exe") is True,
        "msh": raw.get("msh") is True,
        "server_host": host.lower() if host else None,
        "server_port": _int(raw.get("server_port"), 1, 65535),
        "mesh_name": clip(raw.get("mesh_name"), 64),
        "mesh_id_hash": _hex16(raw.get("mesh_id_hash")),
        "checked_host": checked.lower() if checked else None,
        "checked_port": _int(raw.get("checked_port"), 1, 65535),
        "reachable": _opt_bool(raw.get("reachable")),
        "connect_ms": _int(raw.get("connect_ms"), 0, 600000),
        "defender": (
            {
                "threat": clip(hit.get("threat"), 120),
                "at": clip(hit.get("at"), 32),
                "action": clip(hit.get("action"), 40),
            }
            if isinstance(hit, dict)
            else None
        ),
        "defender_log": log if log in DEFENDER_LOGS else None,
        "skipped": raw.get("skipped") is True,  # installed without MeshCentral on purpose (-SkipMesh)
        "checked_at": clip(raw.get("checked_at"), 32),
    }


def hardware_fields(inv: dict[str, Any]) -> dict[str, Any]:
    """The agent 0.2.4 hardware fields present in one orbit.inventory value (and T7 agents' mesh_agent)."""
    out: dict[str, Any] = {}
    if "monitors" in inv:
        out["monitors"] = monitors(inv.get("monitors"))
    if "peripherals" in inv:
        out["peripherals"] = peripherals(inv.get("peripherals"))
    if "printers" in inv:
        out["printers"] = printers(inv.get("printers"))
    if "network_link" in inv:
        out["network_link"] = network_link(inv.get("network_link"))
    if isinstance(inv.get("mesh_agent"), dict):  # null: the agent could not read it (then "not reported")
        out["mesh_agent"] = mesh_agent(inv.get("mesh_agent"))
    return out


# ---- security -----------------------------------------------------------------------------------------------------


def bitlocker(raw: Any) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    volumes = []
    for v in _dicts(raw.get("volumes")):
        drive = clip(v.get("drive"), 16)
        if not drive:
            continue
        volumes.append(
            {
                "drive": drive.upper(),
                "protection": v.get("protection") if v.get("protection") in PROTECTION else "unknown",
                "status": clip(v.get("status"), 64),
                "method": clip(v.get("method"), 64),
            }
        )
    system = raw.get("system_drive")
    reason = raw.get("reason")
    return {
        "volumes": volumes,
        "system_drive": system if system in PROTECTION else "unknown",
        "reason": reason if reason in BITLOCKER_REASONS else None,
    }


def local_admins(raw: Any) -> list[dict[str, Any]] | None:
    """None when the agent could not read the group (it sends null then)."""
    if not isinstance(raw, list):
        return None
    out = []
    for a in raw[:200]:
        if not isinstance(a, dict):
            continue
        name = clip(a.get("name"), 128)
        if not name:
            continue
        out.append(
            {
                "name": name,
                "kind": a.get("kind") if a.get("kind") in ADMIN_KINDS else "user",
                "source": a.get("source") if a.get("source") in ADMIN_SOURCES else "unknown",
            }
        )
    return out


def screen_lock(raw: Any) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    return {
        "enabled": _opt_bool(raw.get("enabled")),
        "timeout_seconds": _int(raw.get("timeout_seconds"), 0, 7 * 86400),
        "source": raw.get("source") if raw.get("source") in LOCK_SOURCES else "unknown",
        "users_checked": _int(raw.get("users_checked"), 0, 10000),
        "users_without_lock": _int(raw.get("users_without_lock"), 0, 10000),
    }


def firewall(raw: Any) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    active = raw.get("active")
    return {
        **{p: _opt_bool(raw.get(p)) for p in FIREWALL_PROFILES},
        "active": [p for p in FIREWALL_PROFILES if isinstance(active, list) and p in active],
    }


def security_fields(sec: dict[str, Any]) -> dict[str, Any]:
    """The agent 0.2.4 security fields present in one orbit.security value."""
    out: dict[str, Any] = {}
    if "bitlocker" in sec:
        out["bitlocker"] = bitlocker(sec.get("bitlocker"))
    if "local_admins" in sec:
        out["local_admins"] = local_admins(sec.get("local_admins"))
    if "screen_lock" in sec:
        out["screen_lock"] = screen_lock(sec.get("screen_lock"))
    if "firewall" in sec:
        out["firewall"] = firewall(sec.get("firewall"))
    return out
