"""The outside door (request 71): PCs on other networks reach Orbit through ONE port the office firewall forwards to
this host (8444), and only with a certificate Orbit signed for that PC. docs/setup/outside-door-safety.md explains it
for the firewall team; this module is the server's half.

The pieces:
- Door guard (infra/host/Orbit-DoorGuard.ps1, on the Windows host): owns port 8444, refuses blocked addresses and
  floods before any TLS, and hands every connection to Caddy with the PC's real address first (PROXY protocol; the
  VM's NAT would otherwise show one address for everybody).
- Caddy's door site (infra/caddy/Caddyfile, :8444): mutual TLS with this module's CA (app/door_ca.py). No certificate:
  only Orbit Setup's enrollment calls and the certificate request answer. With a certificate: one tunnel endpoint.
- The tunnel (app/door_tunnel.py, WebSocket /api/door/tunnel): carries the PC's own connections to Caddy's inside-only
  agent site (Orbit API + MeshCentral agents) or to the Zabbix server, so Zabbix needs no second port.
- This module: who gets a certificate, who may open a tunnel, Revoke, automatic revoke, attempt counts, automatic
  blocks (longer on repeat), the Alerts entries and the status the Firewalls page shows.

A certificate is signed when the PC asks with its update identity (the same identity its updater uses) and either
Orbit knows the device (pending or approved, same identity) or the PC enrolled through Orbit Setup with an install
code in the last ENROLL_MAX_AGE. Before approval a tunnel reaches only Zabbix (that is how a new PC shows up on
Pending); after approval everything. A Revoke stops every tunnel of the PC at once and no new certificate is signed
for it until a super admin allows it again.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import ipaddress
import json
import logging
import re
import threading
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from . import alerts
from .agent_updates import find_device, sanitize_key
from .app_settings import get_setting, set_setting
from .config import Settings
from .door_ca import BadCsrError, DoorCa, DoorCaError, Issued, load_ca, sign_csr
from .door_models import DoorAttempt, DoorBlock, DoorCertificate, DoorDevice
from .models import AgentUpdateStatus, AppSetting, Device, Enrollment, User
from .timeutil import as_utc, iso, utcnow

log = logging.getLogger("orbit.door")

# ---- rules ------------------------------------------------------------------------------------------------------
RENEW_DAYS = 30  # the PC asks for a new certificate this long before the end (agent side; shown on the page)
MAX_ACTIVE_PER_PC = 3  # older certificates of the same PC are revoked as "replaced"
ENROLL_MAX_AGE = timedelta(days=14)  # a PC Orbit doesn't know yet: Orbit Setup with an install code this recently
FAIL_WINDOW = timedelta(minutes=10)
FAIL_LIMIT = 20  # refused attempts from one address within FAIL_WINDOW -> blocked
BLOCK_STEPS = (timedelta(minutes=15), timedelta(hours=1), timedelta(hours=6), timedelta(days=1), timedelta(days=7))
REPEAT_WINDOW = timedelta(days=7)  # a new block within this time of the last one is one step longer
GUARD_STALE = timedelta(minutes=3)  # the guard asks every 10 s; no word for this long = the door is closed
ATTEMPT_KEEP = timedelta(days=30)
TUNNEL_RECHECK_SECONDS = 30.0
LOOP_SECONDS = 10.0
SWEEP_SECONDS = 30.0
MAX_TUNNELS_PER_CERT = 64
MAX_TUNNELS = 1000
TUNNEL_LIMIT = (600, 60.0)  # tunnel opens per certificate per minute (Zabbix opens one every few seconds)
CERT_LIMIT = (10, 600.0)  # certificate requests per PC per 10 minutes
CERT_GLOBAL_LIMIT = (120, 60.0)
LOG_READ_MAX = 4 * 1024 * 1024  # bytes per log file per pass
LOG_MAX_AGE = timedelta(hours=1)  # a first read never counts older lines
# The guard's limits per source address. Zabbix agent 2 opens one connection per send (about 20 a minute per PC), so
# a branch of ~60 PCs behind one public address needs ~1200 new connections a minute: the rate limit leaves room.
# Addresses on the never-block list (the branches' fixed IPs; a required rollout step) are exempt from the rate limit
# and get the higher open-connection cap (one MeshCentral agent connection stays open per PC).
GUARD_PER_IP_OPEN = 50  # open connections from one unlisted address (slowloris: a few addresses must not fill the door)
GUARD_PER_IP_PER_MINUTE = 3000
GUARD_NEVER_BLOCK_OPEN = 500
GUARD_TOTAL_OPEN = 2000
GUARD_LIMITS = {
    "per_ip_open": GUARD_PER_IP_OPEN,
    "per_ip_per_minute": GUARD_PER_IP_PER_MINUTE,
    "never_block_open": GUARD_NEVER_BLOCK_OPEN,
    "total_open": GUARD_TOTAL_OPEN,
}
# Refusals caused by a PC Orbit knows (its certificate was revoked, its identity is wrong) count per PC, never per
# address: a few of them behind one branch's shared public address must not block the other PCs there.
PER_PC_REASONS = frozenset({"revoked_certificate", "identity"})
# Certificate requests for a PC key nobody enrolled: their own small per-address limit (so one address cannot use up
# the global limit that real PCs need), and each one counts toward the address's block.
CERT_UNKNOWN_LIMIT = (6, 600.0)
USE_WRITE_SECONDS = 60.0  # a certificate's last-used time and use count reach the database at most this often

TARGETS = ("web", "zabbix")
SCOPE_FULL = "full"  # approved PC: Orbit API, MeshCentral agents, Zabbix
SCOPE_MONITORING = "monitoring"  # before approval: Zabbix only

SETTING_ENABLED = "door.enabled"  # app_settings (default off, 23 Oct 2026): the whole door; Settings > Outside door
SETTING_NEVER_BLOCK = "door.never_block"  # app_settings: addresses / CIDRs never blocked (the branches' fixed IPs)
SETTING_GUARD = "door.guard"  # the door guard's last report
SETTING_LOG_POS = "door.log_pos"

REASONS: dict[str, str] = {
    "bad_certificate": "Wrong, expired or self-made certificate",
    "wrong_name": "Wrong server name",
    "not_tls": "Not an Orbit program (scan)",
    "handshake": "Broken secure connection",
    "refused": "Refused request",
    "not_found": "Unknown address",
    "bad_request": "Bad request",
    "too_many": "Too many requests",
    "revoked_certificate": "Revoked PC",
    "unknown_certificate": "Certificate Orbit doesn't know",
    "not_allowed": "PC not allowed",
    "unknown_pc": "Certificate request for an unknown PC",
    "identity": "Wrong PC identity",
    "guard": "Too many connections (door guard)",
}
# Counted and shown, but never a reason to block: the guard's own numbers (any local process could send them), PCs
# that wait for Orbit Setup's details or for approval ("not allowed yet"), and certificates Orbit no longer knows
# (after a database restore every PC outside sends one once). A branch shares one public address: one PC's normal
# waiting must not block the others.
NO_BLOCK_REASONS = frozenset({"guard", "not_allowed", "unknown_certificate"})

ALERT_RULES = (
    alerts.Rule("door.refused", "Outside door: refused attempts (daily summary)", "info", "Network"),
    alerts.Rule("door.blocked", "Outside door: an address was blocked", "warning", "Network"),
    alerts.Rule("door.revoked_use", "Outside door: a revoked PC tried to connect", "critical", "Network"),
)


OFF_DETAIL = "The outside door is switched off."
OFF_ALERT_REASON = "Outside door switched off"


class DoorRefusedError(Exception):
    """A certificate request or a tunnel the door refuses: HTTP status, API code, plain-English detail, and the
    reason counted for the address (None: not counted)."""

    def __init__(
        self, status: int, code: str, detail: str, reason: str | None = None, pc: str | None = None
    ) -> None:
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail
        self.reason = reason
        self.pc = pc  # the device key when a PC Orbit knows caused the refusal (counted per PC, not per address)


# ---- runtime state (app.state.door) ---------------------------------------------------------------------------


@dataclass
class _Tunnel:
    cert_id: int
    loop: asyncio.AbstractEventLoop
    stop: asyncio.Event
    target: str
    ip: str
    opened: float = field(default_factory=time.monotonic)


class DoorRuntime:
    """What the door keeps in memory (one backend worker): the CA, the open tunnels, the sliding failure windows and
    the log reading positions. Everything that must survive a restart is in the database."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._ca: DoorCa | None = None
        self.ca_error: str | None = None
        self._lock = threading.Lock()
        self._tunnels: dict[int, _Tunnel] = {}
        self._next_id = 0
        self._fails: dict[str, deque[tuple[float, int]]] = {}
        self.ignore_nets = parse_nets(settings.door_ignore_nets)
        self.log_pos: dict[str, dict[str, int]] | None = None
        self.opened_total = 0
        # Tunnel opens counted in memory (cert id -> opens not yet in the database, and when it was last written): a
        # branch's Zabbix opens one tunnel per send, which must not become one database write each.
        self._uses: dict[int, int] = {}
        self._use_written: dict[int, tuple[float, str]] = {}

    # -- CA
    def ca(self) -> DoorCa | None:
        """The door CA, only ever READ here. Exactly one place makes it: the one-shot job (`python -m app.door_ca
        init`, service door-ca in infra/docker-compose.yml). Until it exists (or if it is damaged) the door reports
        "door CA not ready" and signs nothing; this is tried again on the next call."""
        if self._ca is None:
            try:
                self._ca = load_ca(self.settings.door_ca_dir)
                self.ca_error = None
            except DoorCaError as exc:
                self.ca_error = f"door CA not ready: {exc}"
                log.error("outside door: %s", self.ca_error)
        return self._ca

    # -- tunnels
    def add_tunnel(self, cert_id: int, target: str, ip: str, stop: asyncio.Event) -> int | None:
        """Registers an open tunnel; None when the caps are reached (per certificate and in total)."""
        with self._lock:
            if len(self._tunnels) >= MAX_TUNNELS:
                return None
            if sum(1 for t in self._tunnels.values() if t.cert_id == cert_id) >= MAX_TUNNELS_PER_CERT:
                return None
            self._next_id += 1
            self._tunnels[self._next_id] = _Tunnel(cert_id, asyncio.get_running_loop(), stop, target, ip)
            self.opened_total += 1
            return self._next_id

    def remove_tunnel(self, tunnel_id: int) -> None:
        with self._lock:
            self._tunnels.pop(tunnel_id, None)

    def close_cert(self, cert_ids: Iterable[int]) -> int:
        """Ends every open tunnel of these certificates now (thread-safe). Returns how many."""
        wanted = set(cert_ids)
        with self._lock:
            hit = [t for t in self._tunnels.values() if t.cert_id in wanted]
        for t in hit:
            with contextlib.suppress(RuntimeError):  # the loop has ended (shutdown)
                t.loop.call_soon_threadsafe(t.stop.set)
        return len(hit)

    def close_all_tunnels(self) -> int:
        """Ends every open tunnel now (the door was switched off). Returns how many."""
        with self._lock:
            hit = list(self._tunnels.values())
        for t in hit:
            with contextlib.suppress(RuntimeError):
                t.loop.call_soon_threadsafe(t.stop.set)
        return len(hit)

    def open_tunnels(self) -> list[_Tunnel]:
        with self._lock:
            return list(self._tunnels.values())

    # -- failure windows
    def add_failures(self, ip: str, n: int, now_mono: float | None = None) -> int:
        """Adds n failures for ip; returns the failures inside FAIL_WINDOW."""
        now_mono = time.monotonic() if now_mono is None else now_mono
        window = FAIL_WINDOW.total_seconds()
        with self._lock:
            q = self._fails.setdefault(ip, deque())
            q.append((now_mono, n))
            while q and now_mono - q[0][0] > window:
                q.popleft()
            if len(self._fails) > 50000:  # bound the memory: drop addresses with nothing recent
                for k in [k for k, v in self._fails.items() if not v or now_mono - v[-1][0] > window]:
                    del self._fails[k]
            return sum(c for _, c in q)

    def clear_failures(self, ip: str) -> None:
        with self._lock:
            self._fails.pop(ip, None)

    # -- tunnel use counters
    def note_use(self, cert_id: int, ip: str, now_mono: float | None = None) -> int | None:
        """Counts one tunnel open for the certificate in memory. Returns how many opens to write to the database now
        (the pending ones), or None when nothing is due yet (a write at most every USE_WRITE_SECONDS per certificate,
        sooner when the address changed)."""
        now_mono = time.monotonic() if now_mono is None else now_mono
        with self._lock:
            self._uses[cert_id] = self._uses.get(cert_id, 0) + 1
            last = self._use_written.get(cert_id)
            if last is not None and now_mono - last[0] < USE_WRITE_SECONDS and last[1] == ip:
                return None
            self._use_written[cert_id] = (now_mono, ip)
            return self._uses.pop(cert_id, 0)

    def take_uses(self) -> dict[int, int]:
        """The opens counted in memory and not yet written (the door loop writes them every pass)."""
        with self._lock:
            out, self._uses = self._uses, {}
            return out


def runtime(state: Any) -> DoorRuntime:
    rt = getattr(state, "door", None)
    if rt is None:
        rt = DoorRuntime(state.settings)
        state.door = rt
    return rt  # type: ignore[no-any-return]


# ---- addresses --------------------------------------------------------------------------------------------------


def parse_nets(text: str | Iterable[str]) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    items = text.split(",") if isinstance(text, str) else list(text)
    out = []
    for raw in items:
        s = str(raw).strip()
        if not s:
            continue
        with contextlib.suppress(ValueError):
            out.append(ipaddress.ip_network(s, strict=False))
    return out


def clean_ip(value: str | None) -> str | None:
    """A plain address ("203.0.113.9", "2001:db8::1"), or None."""
    if not value:
        return None
    s = value.strip().strip("[]")
    try:
        return str(ipaddress.ip_address(s))
    except ValueError:
        return None


def _in(ip: str, nets: Iterable[ipaddress.IPv4Network | ipaddress.IPv6Network]) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(a.version == n.version and a in n for n in nets)


def enabled(db: Session) -> bool:
    """The outside door is switched on (Settings > Outside door, super admins). Off by default: the office networks
    reach Orbit by LAN cable (request 137). Off: no certificates, no tunnels, no log reading, no new attempt counts,
    blocks or alerts; the code and the data stay, so one switch brings it back."""
    return bool(get_setting(db, SETTING_ENABLED))


def close_alerts(db: Session, reason: str = OFF_ALERT_REASON) -> int:
    """Closes every open outside door alert (rules door.*). Returns how many."""
    now = utcnow()
    n = 0
    rules = [r.id for r in ALERT_RULES]
    for a in db.scalars(select(alerts.Alert).where(alerts.Alert.rule.in_(rules), alerts.Alert.status.in_(alerts.OPEN))):
        a.status, a.resolved_at, a.resolved_by = "resolved", now, "auto"
        a.resolve_reason = reason[:500]
        n += 1
    db.flush()
    return n


def set_enabled(db: Session, rt: DoorRuntime | None, on: bool, user: User | None) -> bool:
    """Switches the door. Off: open alerts close once with a reason and open tunnels end. Returns the old value."""
    before = enabled(db)
    if on == before:
        return before
    set_setting(db, SETTING_ENABLED, on, user)
    if not on:
        close_alerts(db)
        if rt is not None:
            rt.close_all_tunnels()
    return before


def never_block(db: Session) -> list[str]:
    row = db.get(AppSetting, SETTING_NEVER_BLOCK)
    v = row.value if row is not None else None
    return [str(x) for x in v] if isinstance(v, list) else []


def set_never_block(db: Session, values: list[str], username: str) -> list[str]:
    """Stores the list (each an address or a CIDR range). Raises ValueError for an entry that is neither."""
    clean: list[str] = []
    for raw in values:
        s = str(raw).strip()
        if not s:
            continue
        try:
            n = ipaddress.ip_network(s, strict=False)
        except ValueError as exc:
            raise ValueError(f"'{s}' is not an address or a range like 203.0.113.0/28") from exc
        text = str(n.network_address) if n.num_addresses == 1 else str(n)
        if text not in clean:
            clean.append(text)
    if len(clean) > 100:
        raise ValueError("At most 100 addresses or ranges")
    _put_setting(db, SETTING_NEVER_BLOCK, clean, username)
    return clean


def _put_setting(db: Session, key: str, value: Any, username: str) -> None:
    row = db.get(AppSetting, key)
    if row is None:
        row = AppSetting(key=key)
        db.add(row)
    row.value = value
    row.updated_by = username[:64]
    row.updated_at = utcnow()


def _setting(db: Session, key: str) -> Any:
    row = db.get(AppSetting, key)
    return row.value if row is not None else None


# ---- devices and identities -------------------------------------------------------------------------------------


def device_for_key(db: Session, device_key: str) -> Device | None:
    """The device with this key, retired ones included (find_device skips them)."""
    d = db.scalar(select(Device).where(Device.device_key == device_key))
    return d if d is not None else find_device(db, device_key)


def _known_identity(db: Session, device: Device) -> str | None:
    return db.scalar(select(AgentUpdateStatus.secret_hash).where(AgentUpdateStatus.device_id == device.id))


def _identity_confirmed(db: Session, device: Device) -> bool:
    """The PC's own updater has already checked in with this identity (not only an enrollment claimed it)."""
    return (
        db.scalar(
            select(AgentUpdateStatus.last_check_at).where(
                AgentUpdateStatus.device_id == device.id, AgentUpdateStatus.secret_hash.is_not(None)
            )
        )
        is not None
    )


def _enrollment(db: Session, device_key: str) -> Enrollment | None:
    from .setup import find_enrollment

    return find_enrollment(db, device_key)


def _same(a: str | None, b: str | None) -> bool:
    return a is not None and b is not None and hmac.compare_digest(a, b)


def door_device(db: Session, device_key: str) -> DoorDevice | None:
    row = db.get(DoorDevice, device_key)
    if row is not None:
        return row
    want = sanitize_key(device_key)
    if not want:
        return None
    for r in db.scalars(select(DoorDevice).where(DoorDevice.blocked.is_(True))):
        if sanitize_key(r.device_key) == want:
            return r
    return None


@dataclass(frozen=True)
class Standing:
    """What the door thinks of a PC right now."""

    scope: str | None  # SCOPE_FULL | SCOPE_MONITORING | None (refused)
    device: Device | None
    code: str = ""
    detail: str = ""
    reason: str | None = None


def standing(db: Session, device_key: str, identity_hash: str, now: datetime, *, for_issue: bool) -> Standing:
    """May this PC (key + identity) use the door, and how far? for_issue: a new certificate (an enrollment without a
    known device must be recent); else an open tunnel with an existing certificate."""
    dd = door_device(db, device_key)
    if dd is not None and dd.blocked:
        return Standing(
            None,
            None,
            "door_revoked",
            "An admin revoked this PC's access through the outside door. A super admin can allow it again on the "
            "PC's page in Orbit.",
            "revoked_certificate",
        )
    d = device_for_key(db, device_key)
    if d is not None:
        if d.discovered_by != "agent" or d.state not in ("pending", "approved"):
            return Standing(
                None,
                d,
                "door_not_allowed",
                "This PC is retired in Orbit. An admin has to bring it back first.",
                "not_allowed",
            )
        known = _known_identity(db, d)
        if known is None:
            e = _enrollment(db, device_key)
            if e is None or e.install_code_id is None or not _same(e.identity_hash, identity_hash):
                return Standing(
                    None,
                    d,
                    "agent_identity_unknown",
                    "Orbit has no identity for this PC yet. Run Orbit Setup with an install code.",
                    "identity",
                )
        elif not _same(known, identity_hash):
            return Standing(
                None,
                d,
                "agent_identity_mismatch",
                "This PC's Orbit identity does not match. An admin can reset it on the Agent updates page; then run "
                "Orbit Setup again.",
                "identity",
            )
        # FULL (remote control through the tunnel) only for an approved PC whose update identity already existed and
        # was confirmed by its own updater. An identity that only an install-code enrollment claimed (device key +
        # code are not secret enough to take over an approved PC) gets monitoring only.
        full = d.state == "approved" and _identity_confirmed(db, d)
        return Standing(SCOPE_FULL if full else SCOPE_MONITORING, d)
    e = _enrollment(db, device_key)
    ok = e is not None and e.install_code_id is not None and _same(e.identity_hash, identity_hash)
    if ok and for_issue and e is not None:
        ok = as_utc(e.updated_at) >= now - ENROLL_MAX_AGE
    if not ok:
        return Standing(
            None,
            None,
            "door_not_allowed",
            "Orbit doesn't know this PC. Run Orbit Setup with an install code first.",
            # No device and no enrollment at all: a made-up key, counted toward the address's block. A PC that did
            # enroll (and waits, or has no code yet) only shows as "not allowed yet" and never blocks a branch.
            "not_allowed" if e is not None else "unknown_pc",
        )
    return Standing(SCOPE_MONITORING, None)


def key_known(db: Session, device_key: str) -> bool:
    """Does Orbit know this PC key at all (a device, a door record or an enrollment)? Made-up keys get their own small
    per-address limit before the global one."""
    return (
        door_device(db, device_key) is not None
        or device_for_key(db, device_key) is not None
        or _enrollment(db, device_key) is not None
    )


# ---- certificates -----------------------------------------------------------------------------------------------


def _active(q: Any, now: datetime) -> Any:
    return q.where(DoorCertificate.revoked_at.is_(None), DoorCertificate.not_after > now)


def revoke_cert(row: DoorCertificate, by: str, reason: str, now: datetime) -> bool:
    if row.revoked_at is not None:
        return False
    row.revoked_at = now
    row.revoked_by = by[:64]
    row.revoked_reason = reason[:255]
    return True


def issue(
    db: Session,
    rt: DoorRuntime,
    *,
    device_key: str,
    identity_hash: str,
    csr: str,
    ip: str,
    now: datetime | None = None,
) -> tuple[DoorCertificate, Issued, str]:
    """Signs a door certificate for this PC (rules: standing(..., for_issue=True)). Returns (row, certificate, scope).
    Raises DoorRefusedError. Flushes; the caller commits."""
    now = now or utcnow()
    st = standing(db, device_key, identity_hash, now, for_issue=True)
    if st.scope is None:
        raise DoorRefusedError(403, st.code, st.detail, st.reason, device_key)
    ca = rt.ca()
    if ca is None:
        raise DoorRefusedError(503, "door_unavailable", "The outside door is not ready on the Orbit server (no CA).")
    host = (st.device.hostname if st.device is not None else None) or ""
    if not host:
        e = _enrollment(db, device_key)
        host = (e.hostname if e is not None else "") or device_key
    try:
        cert = sign_csr(ca, csr, device_key=device_key, hostname=host, days=rt.settings.door_cert_days, now=now)
    except BadCsrError as exc:
        raise DoorRefusedError(422, "bad_csr", str(exc)) from exc
    row = DoorCertificate(
        serial=cert.serial,
        fingerprint=cert.fingerprint,
        device_key=device_key,
        for_device_id=st.device.id if st.device is not None else None,
        had_device=st.device is not None,
        identity_hash=identity_hash,
        hostname=host[:128],
        subject=cert.subject[:255],
        key_type=cert.key_type,
        not_before=cert.not_before,
        not_after=cert.not_after,
        issued_at=now,
        issued_ip=ip[:64],
        uses=0,
    )
    db.add(row)
    db.flush()
    # At most MAX_ACTIVE_PER_PC at a time (a renewal overlaps the old one until the PC switches).
    active = list(
        db.scalars(
            _active(select(DoorCertificate).where(DoorCertificate.device_key == device_key), now).order_by(
                DoorCertificate.issued_at.desc(), DoorCertificate.id.desc()
            )
        )
    )
    old = [r for r in active[MAX_ACTIVE_PER_PC:] if r.id != row.id]
    for r in old:
        revoke_cert(r, "auto", "Replaced by a newer certificate", now)
    if old:
        db.flush()
        rt.close_cert(r.id for r in old)
    return row, cert, st.scope


@dataclass(frozen=True)
class Grant:
    cert_id: int
    device_id: int | None
    device_key: str
    hostname: str
    scope: str


def admit(
    db: Session, rt: DoorRuntime, *, fingerprint: str, target: str, ip: str, now: datetime | None = None
) -> Grant:
    """May the PC with this certificate open a tunnel to `target`? Raises DoorRefusedError. A certificate whose PC was
    retired, deleted or got another identity is revoked here (automatic revoke), and its other tunnels end."""
    now = now or utcnow()
    if target not in TARGETS:
        raise DoorRefusedError(400, "bad_target", "Unknown tunnel target.", "bad_request")
    fp = (fingerprint or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", fp):
        raise DoorRefusedError(403, "door_certificate_required", "A door certificate is needed.", "refused")
    if is_blocked(db, ip, now) is not None:
        raise DoorRefusedError(403, "door_blocked", "This address is blocked for a while after refused attempts.")
    row = db.scalar(select(DoorCertificate).where(DoorCertificate.fingerprint == fp))
    if row is None:
        raise DoorRefusedError(
            403,
            "door_unknown_certificate",
            "Orbit doesn't know this certificate. The PC asks for a new one.",
            "unknown_certificate",
        )
    if row.revoked_at is not None:
        note_revoked_use(db, row.device_key, row.hostname, row.for_device_id, ip, now)
        raise DoorRefusedError(
            403, "door_revoked", "This PC's door certificate was revoked.", "revoked_certificate", row.device_key
        )
    if as_utc(row.not_after) <= now:
        raise DoorRefusedError(
            403, "door_expired", "This PC's door certificate has expired. The PC asks for a new one."
        )
    why = auto_revoke_reason(db, row)
    if why is not None:
        revoke_cert(row, "auto", why, now)
        db.flush()
        rt.close_cert([row.id])
        raise DoorRefusedError(
            403,
            "door_revoked",
            f"This PC's door certificate was revoked: {why}.",
            "revoked_certificate",
            row.device_key,
        )
    st = standing(db, row.device_key, row.identity_hash, now, for_issue=False)
    if st.scope is None:
        if st.code == "door_revoked":
            note_revoked_use(db, row.device_key, row.hostname, row.for_device_id, ip, now)
        raise DoorRefusedError(403, st.code, st.detail, st.reason, row.device_key)
    if target == "web" and st.scope != SCOPE_FULL:
        raise DoorRefusedError(
            403,
            "door_waiting_for_approval",
            "This PC waits for approval in Orbit (Pending). Until then only its monitoring data goes through.",
        )
    if st.device is not None and row.for_device_id != st.device.id:
        row.for_device_id = st.device.id
        row.had_device = True
    # In memory first: a database write (last use + the opens counted so far) only about once a minute per certificate.
    due = rt.note_use(row.id, ip)
    if due is not None or row.last_used_at is None:
        row.last_used_at = now
        row.last_ip = ip[:64]
        row.uses = (row.uses or 0) + (due or 0)
    return Grant(row.id, row.for_device_id, row.device_key, row.hostname, st.scope)


def still_open(db: Session, cert_id: int, now: datetime | None = None) -> bool:
    """A tunnel's own re-check every TUNNEL_RECHECK_SECONDS: the certificate is still valid and not revoked."""
    now = now or utcnow()
    row = db.get(DoorCertificate, cert_id)
    return row is not None and row.revoked_at is None and as_utc(row.not_after) > now


def auto_revoke_reason(db: Session, row: DoorCertificate) -> str | None:
    """Why this certificate must go now (None: it may stay): the PC was retired, deleted, or has another identity."""
    d: Device | None = None
    if row.for_device_id is not None:
        d = db.get(Device, row.for_device_id)
    elif row.had_device:
        return "the PC was deleted from Orbit"
    if d is None:
        d = device_for_key(db, row.device_key)
        if d is None:
            return None  # not on Pending yet (only an enrollment): standing() decides
    if d.state == "retired":
        return "the PC was retired"
    if sanitize_key(d.device_key).lower() != sanitize_key(row.device_key).lower():
        return "the PC's identity changed"
    known = _known_identity(db, d)
    if known is not None and not _same(known, row.identity_hash):
        return "the PC's Orbit identity changed"
    return None


def sweep(db: Session, rt: DoorRuntime, now: datetime | None = None) -> list[int]:
    """Automatic revoke for every active certificate (retired, deleted, identity changed) and the device link for
    certificates signed before the PC reached Pending. Returns the revoked ids; their tunnels end at once."""
    now = now or utcnow()
    gone: list[int] = []
    for row in db.scalars(_active(select(DoorCertificate), now)):
        why = auto_revoke_reason(db, row)
        if why is not None:
            revoke_cert(row, "auto", why, now)
            gone.append(row.id)
            log.warning("outside door: certificate %s of %s revoked: %s", row.serial, row.hostname, why)
            continue
        if row.for_device_id is None:
            d = device_for_key(db, row.device_key)
            if d is not None and d.state in ("pending", "approved"):
                row.for_device_id, row.had_device = d.id, True
    db.flush()
    if gone:
        rt.close_cert(gone)
    return gone


def revoke_device(db: Session, rt: DoorRuntime, device: Device, *, by: str, reason: str) -> int:
    """The Revoke button: every certificate of this PC is revoked, its tunnels end now, and no new certificate is
    signed for it until a super admin allows it again. Returns the number of certificates revoked."""
    now = utcnow()
    rows = list(
        db.scalars(
            select(DoorCertificate).where(
                DoorCertificate.revoked_at.is_(None),
                (DoorCertificate.for_device_id == device.id) | (DoorCertificate.device_key == device.device_key),
            )
        )
    )
    for r in rows:
        revoke_cert(r, by, reason or "Revoked by an admin", now)
    dd = db.get(DoorDevice, device.device_key)
    if dd is None:
        dd = DoorDevice(device_key=device.device_key)
        db.add(dd)
    dd.blocked = True
    dd.blocked_at = now
    dd.blocked_by = by[:64]
    dd.blocked_reason = (reason or "Revoked by an admin")[:255]
    db.flush()
    rt.close_cert(r.id for r in rows)
    return len(rows)


def allow_device(db: Session, device: Device, *, by: str) -> bool:
    """ "Allow again" after a Revoke: the PC may ask for a new certificate (it does within 5 minutes). False = it was
    not blocked."""
    dd = door_device(db, device.device_key)
    if dd is None or not dd.blocked:
        return False
    dd.blocked = False
    dd.allowed_at = utcnow()
    dd.allowed_by = by[:64]
    db.flush()
    return True


def device_door(db: Session, device: Device, now: datetime | None = None) -> dict[str, Any]:
    """The device page's "Outside door" card."""
    now = now or utcnow()
    rows = list(
        db.scalars(
            select(DoorCertificate)
            .where((DoorCertificate.for_device_id == device.id) | (DoorCertificate.device_key == device.device_key))
            .order_by(DoorCertificate.issued_at.desc(), DoorCertificate.id.desc())
            .limit(20)
        )
    )
    dd = door_device(db, device.device_key)
    active = [r for r in rows if r.revoked_at is None and as_utc(r.not_after) > now]
    last = max((as_utc(r.last_used_at) for r in rows if r.last_used_at is not None), default=None)
    last_ip = next(
        (r.last_ip for r in sorted(rows, key=lambda r: r.last_used_at or r.issued_at, reverse=True) if r.last_ip), None
    )
    if dd is not None and dd.blocked:
        state = "revoked"
    elif active:
        state = "active"
    elif rows:
        state = "expired" if all(r.revoked_at is None for r in rows) else "revoked_auto"
    else:
        state = "none"
    return {
        "state": state,
        "blocked": bool(dd is not None and dd.blocked),
        "blocked_at": dd.blocked_at if dd is not None and dd.blocked else None,
        "blocked_by": dd.blocked_by if dd is not None and dd.blocked else None,
        "blocked_reason": dd.blocked_reason if dd is not None and dd.blocked else None,
        "last_used_at": last,
        "last_ip": last_ip,
        "tunnels_open": 0,  # the router fills it in (open tunnels live in the runtime)
        "certificates": [cert_out(r, now) for r in rows],
    }


def cert_out(r: DoorCertificate, now: datetime) -> dict[str, Any]:
    if r.revoked_at is not None:
        state = "revoked"
    elif as_utc(r.not_after) <= now:
        state = "expired"
    else:
        state = "active"
    return {
        "id": r.id,
        "serial": r.serial,
        "fingerprint": r.fingerprint,
        "hostname": r.hostname,
        "device_id": r.for_device_id,
        "key_type": r.key_type,
        "state": state,
        "issued_at": r.issued_at,
        "not_after": r.not_after,
        "renew_from": as_utc(r.not_after) - timedelta(days=RENEW_DAYS),
        "revoked_at": r.revoked_at,
        "revoked_by": r.revoked_by,
        "revoked_reason": r.revoked_reason,
        "last_used_at": r.last_used_at,
        "last_ip": r.last_ip,
        "uses": r.uses or 0,
    }


# ---- refused attempts and blocks ---------------------------------------------------------------------------------


def _hour(at: datetime) -> datetime:
    return as_utc(at).replace(minute=0, second=0, microsecond=0)


def is_blocked(db: Session, ip: str | None, now: datetime | None = None) -> DoorBlock | None:
    if not ip:
        return None
    row = db.get(DoorBlock, ip)
    if row is None or as_utc(row.blocked_until) <= (now or utcnow()):
        return None
    return row


def active_blocks(db: Session, now: datetime | None = None) -> list[DoorBlock]:
    now = now or utcnow()
    return list(db.scalars(select(DoorBlock).where(DoorBlock.blocked_until > now).order_by(DoorBlock.blocked_until)))


def _count(db: Session, ip: str, reason: str, n: int, at: datetime) -> None:
    hour = _hour(at)
    for _ in range(2):  # a concurrent insert of the same hour row: retry as an update
        row = db.scalar(
            select(DoorAttempt).where(DoorAttempt.ip == ip, DoorAttempt.reason == reason, DoorAttempt.hour == hour)
        )
        if row is not None:
            row.count = (row.count or 0) + n
            row.last_at = max(as_utc(row.last_at), as_utc(at))
            return
        try:
            with db.begin_nested():
                db.add(DoorAttempt(ip=ip, reason=reason, hour=hour, count=n, first_at=at, last_at=at))
            return
        except IntegrityError:
            continue


def record_attempt(
    db: Session,
    rt: DoorRuntime,
    ip: str | None,
    reason: str,
    *,
    n: int = 1,
    at: datetime | None = None,
    pc: str | None = None,
) -> DoorBlock | None:
    """Counts n refused attempts from ip; blocks the address when it reached FAIL_LIMIT within FAIL_WINDOW (unless it
    is on the never-block list or an inside address). Returns the new block, if one was made now. Flushes.
    A refusal caused by a known PC (reason in PER_PC_REASONS, `pc` = its device key) is counted per PC and never
    blocks the address: a branch's shared public address must survive a few revoked or reset PCs."""
    ip = clean_ip(ip)
    if ip is None or n <= 0 or _in(ip, rt.ignore_nets) or not enabled(db):
        return None
    at = at or utcnow()
    reason = reason if reason in REASONS else "refused"
    _count(db, ip, reason, n, at)
    db.flush()
    if reason in NO_BLOCK_REASONS:
        return None
    if reason in PER_PC_REASONS and pc:
        key = f"pc:{sanitize_key(pc).lower()}"
        before = rt.add_failures(key, 0, None)
        if before < FAIL_LIMIT <= rt.add_failures(key, n):
            log.warning("outside door: PC %s keeps being refused (%s) from %s", pc, reason, ip)
        return None
    total = rt.add_failures(ip, n)
    if total < FAIL_LIMIT or _in(ip, parse_nets(never_block(db))):
        return None
    if is_blocked(db, ip, at) is not None:
        return None
    rt.clear_failures(ip)
    return _block(
        db,
        ip,
        f"{total} refused attempts in {int(FAIL_WINDOW.total_seconds() // 60)} minutes ({REASONS[reason].lower()})",
        at,
    )


def _block(db: Session, ip: str, reason: str, now: datetime) -> DoorBlock:
    row = db.get(DoorBlock, ip)
    if row is None:
        row = DoorBlock(ip=ip, level=0, times=0, first_blocked_at=now)
        db.add(row)
    elif as_utc(row.last_blocked_at) >= now - REPEAT_WINDOW and row.times:
        row.level = min((row.level or 0) + 1, len(BLOCK_STEPS) - 1)
    else:
        row.level = 0
    row.times = (row.times or 0) + 1
    row.last_blocked_at = now
    row.blocked_until = now + BLOCK_STEPS[row.level]
    row.reason = reason[:255]
    row.unblocked_at = None
    row.unblocked_by = None
    db.flush()
    log.warning("outside door: %s blocked until %s (%s)", ip, iso(row.blocked_until), reason)
    _block_alert(db, row, now)
    return row


def unblock(db: Session, rt: DoorRuntime, ip: str, *, by: str) -> bool:
    row = db.get(DoorBlock, ip)
    now = utcnow()
    if row is None or as_utc(row.blocked_until) <= now:
        return False
    row.blocked_until = now
    row.unblocked_at = now
    row.unblocked_by = by[:64]
    rt.clear_failures(ip)
    db.flush()
    return True


def block_out(b: DoorBlock) -> dict[str, Any]:
    return {
        "ip": b.ip,
        "until": b.blocked_until,
        "level": b.level,
        "duration_minutes": int(BLOCK_STEPS[min(b.level, len(BLOCK_STEPS) - 1)].total_seconds() // 60),
        "reason": b.reason,
        "times": b.times,
        "first_blocked_at": b.first_blocked_at,
        "last_blocked_at": b.last_blocked_at,
    }


# ---- alerts -----------------------------------------------------------------------------------------------------


def _ist_date(at: datetime) -> str:
    from .market_hours import IST

    return as_utc(at).astimezone(IST).date().isoformat()


def _ist_day_start(at: datetime) -> datetime:
    from .market_hours import IST

    local = as_utc(at).astimezone(IST)
    return as_utc(local.replace(hour=0, minute=0, second=0, microsecond=0))


def _duration_words(td: timedelta) -> str:
    m = int(td.total_seconds() // 60)
    if m < 60:
        return f"{m} minutes"
    if m < 1440:
        return f"{m // 60} hour{'s' if m >= 120 else ''}"
    return f"{m // 1440} day{'s' if m >= 2880 else ''}"


def _block_alert(db: Session, b: DoorBlock, now: datetime) -> None:
    a = alerts.raise_alert(
        db,
        rule="door.blocked",
        key=f"door_blocked:{b.ip}:{_ist_date(now)}",
        severity="warning",
        title=f"Outside door: {b.ip} blocked for {_duration_words(BLOCK_STEPS[b.level])}",
        summary=f"{b.reason}. Blocked {b.times} time{'s' if b.times != 1 else ''} so far. Firewalls page > "
        "Outside door shows it; Unblock ends it early.",
        detail={"ip": b.ip, "until": iso(b.blocked_until), "level": b.level, "times": b.times},
        at=now,
    )
    if a is not None:
        a.count = max(a.count or 1, 1)


def note_revoked_use(
    db: Session, device_key: str, hostname: str, device_id: int | None, ip: str, now: datetime
) -> None:
    """A revoked PC (lost or stolen?) tried the door: one critical alert per PC per day, bumped on repeats."""
    if not enabled(db):
        return
    dd = db.get(DoorDevice, device_key)
    if dd is not None:
        dd.last_refused_at = now
    room_id = None
    if device_id is not None:
        d = db.get(Device, device_id)
        room_id = d.room_id if d is not None else None
    alerts.raise_alert(
        db,
        rule="door.revoked_use",
        key=f"door_revoked:{device_key}:{_ist_date(now)}",
        severity="critical",
        title=f"Revoked PC {hostname or device_key} tried to use the outside door",
        summary=f"From {ip}. The door refused it. If the PC was lost or stolen, report the address.",
        device_id=device_id,
        room_id=room_id,
        detail={"ip": ip, "device_key": device_key},
        at=now,
    )


def refused_summary(db: Session, since: datetime) -> tuple[int, list[dict[str, Any]]]:
    """Refused attempts since `since` (hour buckets): total and per address (most first)."""
    rows = db.execute(
        select(DoorAttempt.ip, DoorAttempt.reason, func.sum(DoorAttempt.count), func.max(DoorAttempt.last_at))
        .where(DoorAttempt.hour >= _hour(since))
        .group_by(DoorAttempt.ip, DoorAttempt.reason)
    ).all()
    per: dict[str, dict[str, Any]] = {}
    total = 0
    for ip, reason, n, last in rows:
        n = int(n or 0)
        total += n
        p = per.setdefault(ip, {"ip": ip, "count": 0, "last_at": None, "reasons": {}})
        p["count"] += n
        p["reasons"][reason] = p["reasons"].get(reason, 0) + n
        last = as_utc(last) if last is not None else None
        if last is not None and (p["last_at"] is None or last > p["last_at"]):
            p["last_at"] = last
    out = sorted(per.values(), key=lambda p: (-p["count"], p["ip"]))
    return total, out


def summary_alert(db: Session, now: datetime | None = None) -> None:
    """One info alert per day: how many attempts the door refused today and from where (no alert per try)."""
    now = now or utcnow()
    total, per = refused_summary(db, _ist_day_start(now))
    if total <= 0:
        return
    key = f"door_refused:{_ist_date(now)}"
    existing = db.scalar(select(alerts.Alert).where(alerts.Alert.key == key).order_by(alerts.Alert.id.desc()))
    if existing is not None and existing.count == total:
        return
    top = []
    for p in per[:3]:
        main = max(p["reasons"].items(), key=lambda kv: kv[1])[0]
        top.append(f"{p['ip']} ({p['count']}, {REASONS.get(main, main).lower()})")
    a = alerts.raise_alert(
        db,
        rule="door.refused",
        key=key,
        severity="info",
        title=f"Outside door refused {total} attempt{'s' if total != 1 else ''} today from {len(per)} "
        f"address{'es' if len(per) != 1 else ''}",
        summary="Most from: " + ", ".join(top) + ". Nothing got in: these had no valid certificate or asked for "
        "something the door doesn't offer.",
        detail={"total": total, "addresses": len(per), "top": [{"ip": p["ip"], "count": p["count"]} for p in per[:10]]},
        at=now,
    )
    if a is not None:
        a.count = total


# ---- Caddy's door logs -------------------------------------------------------------------------------------------

_TLS_RE = re.compile(r"TLS handshake error from (\[[0-9a-fA-F:.]+\]|[0-9a-fA-F:.]+):(\d+): (.*)$")
# Handshake errors that say nothing about the client (network trouble, a closed connection): never counted.
_TLS_IGNORE = (
    "EOF",
    "connection reset",
    "broken pipe",
    "i/o timeout",
    "use of closed network connection",
    "proxyproto",
)
_SKIP_PATHS = ("/api/door/tunnel", "/api/door/certificate", "/api/door/guard", "/api/health")


def classify_tls(message: str) -> tuple[str, str] | None:
    """(ip, reason) for one Caddy "TLS handshake error" message, or None when it isn't counted. Source port 0 marks
    the tunnel's inside connections (app/door_tunnel.py): those PCs already passed the door."""
    m = _TLS_RE.search(message)
    if not m:
        return None
    ip = clean_ip(m.group(1))
    port, err = m.group(2), m.group(3)
    if ip is None or port == "0":
        return None
    low = err.lower()
    if any(s.lower() in low for s in _TLS_IGNORE):
        return None
    if "certificate" in low or "x509" in low or "unknown authority" in low or "unknown ca" in low:
        if "no certificate available for" in low:
            return ip, "wrong_name"
        return ip, "bad_certificate"
    if (
        "does not look like a tls handshake" in low
        or "unsupported" in low
        or "no cipher suite" in low
        or "no application protocol" in low
        or "protocol version" in low
    ):
        return ip, "not_tls"
    return ip, "handshake"


def classify_access(entry: dict[str, Any]) -> tuple[str, str] | None:
    """(ip, reason) for one refused request in the door's access log, or None (allowed, a server problem, or a route
    the backend counts itself)."""
    try:
        status = int(entry.get("status") or 0)
    except (TypeError, ValueError):
        return None
    if status < 400 or status in (502, 503, 504):
        return None
    req = entry.get("request") or {}
    if not isinstance(req, dict):
        return None
    ip = clean_ip(str(req.get("remote_ip") or req.get("client_ip") or ""))
    if ip is None or str(req.get("remote_port") or "") == "0":
        return None
    path = str(req.get("uri") or "").split("?", 1)[0]
    if any(path == p or path.startswith(p + "/") for p in _SKIP_PATHS):
        return None
    if status == 421:
        return ip, "wrong_name"
    if status == 429:
        return ip, "too_many"
    if status == 404:
        return ip, "not_found"
    if status in (401, 403):
        return ip, "refused"
    return ip, "bad_request"


def _entry_time(entry: dict[str, Any]) -> datetime | None:
    ts = entry.get("ts")
    if isinstance(ts, int | float):
        from datetime import UTC

        return datetime.fromtimestamp(float(ts), UTC).replace(microsecond=0)
    return None


def _read_new(path: Path, pos: dict[str, int] | None) -> tuple[list[str], dict[str, int]]:
    """New complete lines of a log file since `pos` ({ino, off}); a new file (Caddy rolled it) starts at 0."""
    try:
        st = path.stat()
    except OSError:
        return [], pos or {}
    ino = int(getattr(st, "st_ino", 0) or 0)
    off = int(pos.get("off", 0)) if pos and int(pos.get("ino", -1)) == ino else 0
    if off > st.st_size:
        off = 0
    if off == st.st_size:
        return [], {"ino": ino, "off": off}
    with path.open("rb") as f:
        f.seek(off)
        chunk = f.read(LOG_READ_MAX)
    end = chunk.rfind(b"\n")
    if end < 0:
        return [], {"ino": ino, "off": off if len(chunk) < LOG_READ_MAX else off + len(chunk)}
    lines = chunk[: end + 1].decode("utf-8", "replace").splitlines()
    return lines, {"ino": ino, "off": off + end + 1}


def read_logs(db: Session, rt: DoorRuntime, now: datetime | None = None) -> int:
    """Counts the refused attempts in Caddy's door logs since the last pass (tls.log: failed handshakes; access.log:
    refused requests). Returns how many were counted. Commits nothing."""
    d = rt.settings.door_log_dir
    if not d:
        return 0
    now = now or utcnow()
    if rt.log_pos is None:
        saved = _setting(db, SETTING_LOG_POS)
        rt.log_pos = saved if isinstance(saved, dict) else {}
    oldest = now - LOG_MAX_AGE
    before = json.dumps(rt.log_pos, sort_keys=True)
    found: dict[tuple[str, str], tuple[int, datetime]] = {}
    for name, parse in (("tls.log", "tls"), ("access.log", "access")):
        lines, pos = _read_new(Path(d) / name, rt.log_pos.get(name))
        rt.log_pos[name] = pos
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            at = _entry_time(entry) or now
            if at < oldest:
                continue
            hit = classify_tls(str(entry.get("msg") or "")) if parse == "tls" else classify_access(entry)
            if hit is None or _in(hit[0], rt.ignore_nets):  # the office site's NAT, Docker, this machine
                continue
            n, last = found.get(hit, (0, at))
            found[hit] = (n + 1, max(last, at))
    total = 0
    for (ip, reason), (n, at) in found.items():
        record_attempt(db, rt, ip, reason, n=n, at=at)
        total += n
    if json.dumps(rt.log_pos, sort_keys=True) != before:  # a write only when the logs moved on
        _put_setting(db, SETTING_LOG_POS, dict(rt.log_pos), "door")
    return total


# ---- the door guard (host) ---------------------------------------------------------------------------------------


def guard_report(db: Session, rt: DoorRuntime, params: dict[str, str], now: datetime | None = None) -> None:
    """The guard's numbers (sent with each block-list request): kept for the Firewalls page, never trusted for
    blocks."""
    now = now or utcnow()

    def num(k: str) -> int:
        try:
            return max(0, min(int(params.get(k, "0")), 10**12))
        except ValueError:
            return 0

    info = {
        "seen_at": iso(now),
        "version": re.sub(r"[^0-9A-Za-z.\-]", "", params.get("v", ""))[:16],
        "up_seconds": num("up"),
        "open": num("open"),
        "accepted": num("accepted"),
        "refused": num("refused"),
        "blocked_refused": num("blocked"),
        "listen": re.sub(r"[^0-9]", "", params.get("port", ""))[:5],
    }
    prev = _setting(db, SETTING_GUARD)
    _put_setting(db, SETTING_GUARD, info, "door-guard")
    # Per-address "too many connections" from the guard: counted for the page (never a reason to block, see above).
    for item in params.get("top", "").split(",")[:20]:
        ip, _, n = item.partition(":") if item.count(":") == 1 else item.rpartition(":")
        if clean_ip(ip) and n.isdigit() and 0 < int(n) < 10**6:
            record_attempt(db, rt, ip, "guard", n=int(n), at=now)
    if not isinstance(prev, dict) or not prev.get("seen_at"):
        log.info("outside door: the door guard reported for the first time")


def guard_text(db: Session, now: datetime | None = None) -> str:
    """The block list in the guard's plain format (one item per line; "end" proves the answer is complete)."""
    now = now or utcnow()
    lines = ["orbit-door-guard 1", f"now {int(now.timestamp())}"]
    lines += [f"limit {k} {v}" for k, v in GUARD_LIMITS.items()]
    # The branches' fixed addresses: the guard exempts them from its per-address rate limit (never blocked here either).
    lines += [f"neverblock {net}" for net in parse_nets(never_block(db))[:200]]
    for b in active_blocks(db, now):
        lines.append(f"block {b.ip} {int(as_utc(b.blocked_until).timestamp())}")
    lines.append("end")
    return "\n".join(lines) + "\n"


def guard_state(db: Session, now: datetime | None = None) -> dict[str, Any] | None:
    now = now or utcnow()
    info = _setting(db, SETTING_GUARD)
    if not isinstance(info, dict) or not info.get("seen_at"):
        return None
    from .timeutil import parse_ts

    seen = parse_ts(str(info.get("seen_at")))
    out = dict(info)
    out["running"] = bool(seen is not None and now - seen <= GUARD_STALE)
    return out


# ---- status for the Firewalls page -------------------------------------------------------------------------------


def status(db: Session, rt: DoorRuntime, now: datetime | None = None) -> dict[str, Any]:
    now = now or utcnow()
    ca = rt.ca()
    certs = list(db.scalars(select(DoorCertificate)))
    active = [c for c in certs if c.revoked_at is None and as_utc(c.not_after) > now]
    used_week = [c for c in active if c.last_used_at is not None and as_utc(c.last_used_at) > now - timedelta(days=7)]
    total24, per24 = refused_summary(db, now - timedelta(hours=24))
    tunnels = rt.open_tunnels()
    pcs = {c.device_key for c in active}
    return {
        "enabled": enabled(db),
        "ready": ca is not None,
        "ca": {
            "fingerprint": ca.fingerprint,
            "not_after": as_utc(ca.cert.not_valid_after_utc),
            "subject": ca.cert.subject.rfc4514_string(),
        }
        if ca is not None
        else None,
        "ca_error": rt.ca_error,
        "guard": guard_state(db, now),
        "tunnels_open": len(tunnels),
        "pcs_connected": len({t.cert_id for t in tunnels}),
        "certificates": {
            "active": len(active),
            "pcs": len(pcs),
            "used_7d": len(used_week),
            "revoked": sum(1 for c in certs if c.revoked_at is not None),
            "expiring_30d": sum(1 for c in active if as_utc(c.not_after) <= now + timedelta(days=RENEW_DAYS)),
        },
        "refused_24h": total24,
        "addresses_24h": len(per24),
        "top_refused": [
            {
                **p,
                "reasons": [
                    {"reason": k, "label": REASONS.get(k, k), "count": v}
                    for k, v in sorted(p["reasons"].items(), key=lambda kv: -kv[1])
                ],
            }
            for p in per24[:10]
        ],
        "blocked": [block_out(b) for b in active_blocks(db, now)],
        "never_block": never_block(db),
        "rules": {
            "block_after": FAIL_LIMIT,
            "window_minutes": int(FAIL_WINDOW.total_seconds() // 60),
            "block_steps_minutes": [int(s.total_seconds() // 60) for s in BLOCK_STEPS],
            "cert_days": rt.settings.door_cert_days,
            "renew_days": RENEW_DAYS,
        },
    }


def certificates(
    db: Session, now: datetime | None = None, *, state: str = "active", limit: int = 200
) -> list[dict[str, Any]]:
    now = now or utcnow()
    q = select(DoorCertificate).order_by(DoorCertificate.issued_at.desc(), DoorCertificate.id.desc())
    if state == "active":
        q = _active(q, now)
    elif state == "revoked":
        q = q.where(DoorCertificate.revoked_at.is_not(None))
    return [cert_out(r, now) for r in db.scalars(q.limit(limit))]


# ---- the background loop -----------------------------------------------------------------------------------------


def write_uses(db: Session, rt: DoorRuntime) -> int:
    """Writes the tunnel opens counted in memory since the last write (one update per certificate). Flushes."""
    n = 0
    for cert_id, count in rt.take_uses().items():
        row = db.get(DoorCertificate, cert_id)
        if row is not None and count > 0:
            row.uses = (row.uses or 0) + count
            n += 1
    db.flush()
    return n


def run_once(db: Session, rt: DoorRuntime, now: datetime | None = None, *, sweep_now: bool = True) -> dict[str, int]:
    """One pass: read Caddy's logs, automatic revoke, the daily summary alert, old counts away. Commits."""
    now = now or utcnow()
    out = {"counted": 0, "revoked": 0}
    if not enabled(db):  # switched off: nothing new; alerts left open (an older version, a restore) close once
        try:
            if close_alerts(db):
                db.commit()
        except Exception:
            db.rollback()
            log.exception("outside door: closing the alerts of the switched-off door failed")
        return out
    try:
        write_uses(db, rt)
        db.commit()
    except Exception:
        db.rollback()
        log.exception("outside door: saving the tunnel use counts failed")
    try:
        out["counted"] = read_logs(db, rt, now)
        db.commit()
    except Exception:
        db.rollback()
        log.exception("outside door: reading Caddy's logs failed")
    if sweep_now:
        try:
            out["revoked"] = len(sweep(db, rt, now))
            db.commit()
        except Exception:
            db.rollback()
            log.exception("outside door: the certificate sweep failed")
    try:
        summary_alert(db, now)
        db.execute(DoorAttempt.__table__.delete().where(DoorAttempt.hour < _hour(now - ATTEMPT_KEEP)))
        db.commit()
    except Exception:
        db.rollback()
        log.exception("outside door: summary / clean-up failed")
    return out


async def door_loop(factory: sessionmaker[Session], rt: DoorRuntime, stop: asyncio.Event) -> None:
    """Every LOOP_SECONDS: run_once (the sweep every SWEEP_SECONDS). The CA is made at start-up if missing."""
    await asyncio.to_thread(rt.ca)
    last_sweep = 0.0

    def once() -> None:
        nonlocal last_sweep
        do_sweep = time.monotonic() - last_sweep >= SWEEP_SECONDS
        with factory() as db:
            run_once(db, rt, sweep_now=do_sweep)
        if do_sweep:
            last_sweep = time.monotonic()

    while not stop.is_set():
        try:
            await asyncio.to_thread(once)
        except Exception:
            log.exception("outside door loop crashed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=LOOP_SECONDS)


def register_alert_rules() -> None:
    """The door's alert rules on the Alerts tab (on/off and severity like every other rule)."""
    for r in ALERT_RULES:
        if r.id not in alerts.RULE_BY_ID:
            alerts.RULES.append(r)
            alerts.RULE_BY_ID[r.id] = r


register_alert_rules()


__all__ = [
    "ALERT_RULES",
    "DoorRefusedError",
    "DoorRuntime",
    "Grant",
    "admit",
    "allow_device",
    "certificates",
    "device_door",
    "door_loop",
    "guard_report",
    "guard_text",
    "issue",
    "read_logs",
    "record_attempt",
    "revoke_device",
    "run_once",
    "runtime",
    "status",
    "still_open",
    "sweep",
    "unblock",
]
