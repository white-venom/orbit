"""Trading lines (API kind "exchange"): leased circuits from the office to a trading member's / exchange
network (e.g. Share India over Airtel and Tata, a BSE colo line). Line state from the probe IPs,
redundant groups and their events.

A trading line is not an internet line: there is no outside check. What matters is reachability,
latency and packet loss of the gateway / exchange-side IPs, above all during the market hours of the
segments it carries (NSE, BSE, MCX, NCDEX). Lines of one member (e.g. Airtel + Tata) form a redundant
group; a group may also have a single line.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

from . import market_hours as mhours
from .models import Event, Line

KIND = "exchange"
DEFAULT_LATENCY_THRESHOLD_MS = 50
DEGRADED_LOSS_PCT = 2.0
MAX_PROBE_IPS = 8
CHECK_METHODS = ("agent", "server")
SEGMENTS = ("NSE", "BSE", "MCX", "NCDEX")

# Group states: ok (every line up), degraded (all lines work, one is slow or lossy), backup (one line
# down, another still works), lost (every line down), unknown (no data yet).
PAIR_STATES = ("ok", "degraded", "backup", "lost", "unknown")


@dataclass
class ProbeResult:
    """One probe IP of a trading line. ok: at least one echo reply in the last check."""

    ip: str
    ok: bool | None = None
    latency_ms: float | None = None  # average round trip
    max_ms: float | None = None
    loss_pct: float | None = None
    source: str | None = None  # "server" (Zabbix simple check) | "agent" (orbit.linecheck) | "demo"


def is_exchange(ln: Line) -> bool:
    return ln.kind == KIND


def threshold_ms(ln: Line) -> int:
    return ln.latency_threshold_ms or DEFAULT_LATENCY_THRESHOLD_MS


def segments(ln: Line) -> list[str]:
    """The segments the line carries, in the fixed order NSE, BSE, MCX, NCDEX (legacy: its one exchange)."""
    raw = list(ln.segments or []) or ([ln.exchange] if ln.exchange else [])
    return [s for s in SEGMENTS if s in raw]


def group_key(ln: Line) -> str:
    """Lines with the same key are one redundant group. Default: the member, else the segments."""
    return (ln.pair_group or "").strip() or (ln.member or "").strip() or ("+".join(segments(ln)) or "Other")


def check_method(ln: Line) -> str:
    """agent (a PC on the trading network pings; the default) or server (Zabbix simple checks)."""
    return ln.check_method if ln.check_method in CHECK_METHODS else "agent"


def market(ln: Line) -> mhours.MarketHours:
    return mhours.effective(segments(ln), ln.market_hours)


def provider_name(ln: Line) -> str:
    return (ln.isp or "").strip() or ln.name


def line_state(probes: list[ProbeResult], threshold: float) -> tuple[str, float | None, float | None]:
    """(state, latency_ms, loss_pct) of a line from its probe IPs.
    down: no probe IP answers. degraded: some probe IP fails, average loss > 2 %, or average latency
    above the line's threshold. unknown: no data for any probe IP."""
    known = [p for p in probes if p.ok is not None]
    if not known:
        return "unknown", None, None
    answering = [p for p in known if p.ok]
    lats = [p.latency_ms for p in answering if p.latency_ms is not None]
    latency = round(sum(lats) / len(lats), 1) if lats else None
    losses = [p.loss_pct if p.loss_pct is not None else (0.0 if p.ok else 100.0) for p in known]
    loss = round(sum(losses) / len(losses), 1)
    if not answering:
        return "down", None, loss
    if len(answering) < len(known) or loss > DEGRADED_LOSS_PCT or (latency or 0) > threshold:
        return "degraded", latency, loss
    return "up", latency, loss


# ---- Groups -------------------------------------------------------------------------------------


@dataclass
class PairStatus:
    group: str
    member: str | None
    segments: list[str]
    label: str  # "Share India — primary Tata, backup Airtel"
    state: str  # PAIR_STATES
    title: str  # "Share India running on backup (Airtel)"
    line_ids: list[int] = field(default_factory=list)
    market_open: bool = False


def ordered(lines: Iterable[Line]) -> list[Line]:
    """Primary first, then backup, then the rest; ties by id."""
    rank = {"primary": 0, "backup": 1}
    return sorted(lines, key=lambda ln: (rank.get(ln.pair_role or "", 2), ln.id or 0))


def pair_label(group: str, lines: list[Line]) -> str:
    if len(lines) == 1:
        return f"{group} — {provider_name(lines[0])} (single line, no backup)"
    parts = []
    for ln in ordered(lines):
        role = ln.pair_role if ln.pair_role in ("primary", "backup") else None
        parts.append(f"{role} {provider_name(ln)}" if role else provider_name(ln))
    return f"{group} — {', '.join(parts)}" if parts else group


def pair_state(group: str, lines: list[Line], states: dict[int, str]) -> tuple[str, str]:
    """(state, title) of one group from each line's state (up / degraded / down / unknown)."""
    lines = ordered(lines)
    st = {ln.id: states.get(ln.id, "unknown") for ln in lines}
    down = [ln for ln in lines if st[ln.id] == "down"]
    working = [ln for ln in lines if st[ln.id] in ("up", "degraded")]
    if not down and not working:
        return "unknown", f"{group}: no data yet"
    if down and not working:
        if len(down) == len(lines):
            return "lost", f"{group} connectivity lost"
        return "unknown", f"{group}: {', '.join(provider_name(x) for x in down)} down, other lines have no data"
    if down:
        if all(ln.pair_role == "backup" for ln in down):
            names = ", ".join(provider_name(x) for x in down)
            return "backup", f"{group} backup line down ({names}), running on {provider_name(working[0])}"
        return "backup", f"{group} running on backup ({provider_name(working[0])})"
    if any(st[ln.id] == "degraded" for ln in working):
        slow = ", ".join(provider_name(x) for x in working if st[x.id] == "degraded")
        return "degraded", f"{group}: {slow} degraded (high latency or packet loss)"
    if len(lines) == 1:
        return "ok", f"{group}: line up"
    return "ok", f"{group}: all {len(lines)} lines up"


def groups(lines: Iterable[Line]) -> dict[str, list[Line]]:
    out: dict[str, list[Line]] = {}
    for ln in lines:
        if is_exchange(ln):
            out.setdefault(group_key(ln), []).append(ln)
    return out


def pair_statuses(lines: Iterable[Line], states: dict[int, str], now: datetime) -> list[PairStatus]:
    """One entry per group: groups with two or more lines first, then single lines; by name."""
    out: list[PairStatus] = []
    for group, members in sorted(groups(lines).items(), key=lambda kv: (len(kv[1]) < 2, kv[0].lower())):
        state, title = pair_state(group, members, states)
        carried = {s for ln in members for s in segments(ln)}
        members_named = {(ln.member or "").strip() for ln in members} - {""}
        out.append(
            PairStatus(
                group=group,
                member=members_named.pop() if len(members_named) == 1 else None,
                segments=[s for s in SEGMENTS if s in carried],
                label=pair_label(group, members),
                state=state,
                title=title,
                line_ids=[ln.id for ln in ordered(members)],
                market_open=any(mhours.is_open(market(ln), now) for ln in members),
            )
        )
    return out


# ---- Events -----------------------------------------------------------------------------------


def exchange_events(lines: list[Line], prev: dict[int, str | None], new: dict[int, str], now: datetime) -> list[Event]:
    """Events for trading lines whose state changed in this refresh. Inside the market hours of the
    carried segments a failure is critical (every line of the group down) or a warning (running on the
    other line); outside market hours the same changes are info. A single-line group reports its own
    line down / up. No events on the first refresh after start (a previous state is unknown)."""
    out: list[Event] = []
    for group, members in groups(lines).items():
        if any(prev.get(ln.id) is None for ln in members):
            continue
        before = {ln.id: prev[ln.id] or "unknown" for ln in members}
        after = {ln.id: new.get(ln.id, "unknown") for ln in members}
        if before == after:
            continue
        in_market = any(mhours.is_open(market(ln), now) for ln in members)
        changed = [ln for ln in ordered(members) if before[ln.id] != after[ln.id]]
        line_id = next((ln.id for ln in changed if after[ln.id] == "down"), changed[0].id)
        if len(members) == 1:
            ln = members[0]
            if after[ln.id] == "down" and before[ln.id] != "down":
                out.append(_event(now, "critical" if in_market else "info", "line_down", f"{ln.name} is down", ln.id))
            elif before[ln.id] == "down" and after[ln.id] in ("up", "degraded"):
                out.append(_event(now, "info", "line_up", f"{ln.name} is up again", ln.id))
            continue
        old_state, _ = pair_state(group, members, before)
        new_state, title = pair_state(group, members, after)
        if new_state == old_state:
            continue
        if new_state == "lost":
            out.append(_event(now, "critical" if in_market else "info", "exchange_lost", title, line_id))
        elif new_state == "backup":
            out.append(_event(now, "warning" if in_market else "info", "exchange_on_backup", title, line_id))
        elif new_state in ("ok", "degraded") and old_state in ("lost", "backup"):
            out.append(_event(now, "info", "exchange_restored", f"{group} connectivity restored", line_id))
    return out


def _event(now: datetime, severity: str, kind: str, title: str, line_id: int) -> Event:
    return Event(at=now, severity=severity, kind=kind, title=title[:255], line_id=line_id)


# ---- Line checker targets -----------------------------------------------------------------------


def checker_targets(lines: Iterable[Line], device_id: int) -> list[str]:
    """Every probe IP the checker device must ping: all agent-method trading lines assigned to it."""
    out: list[str] = []
    for ln in lines:
        if is_exchange(ln) and check_method(ln) == "agent" and ln.check_device_id == device_id:
            out.extend(ip for ip in ln.probe_ips or [] if ip not in out)
    return out
