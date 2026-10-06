"""Exchange market hours (IST) and uptime counted only inside them.

India has no daylight saving time, so IST is a fixed UTC+05:30 offset (no tz database needed). MCX's evening close
still moves with the US one: 23:30 IST while the US is on summer time, 23:55 IST in the US winter (`winter_end`).
Exchange holidays are not known here: a holiday on a weekday counts as a market day.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta, timezone
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30), "IST")
WEEKDAYS = [0, 1, 2, 3, 4]  # Monday = 0

EXCHANGES = ("NSE", "BSE", "MCX", "NCDEX", "other")
# Default trading sessions (IST, Monday to Friday). MCX runs into the evening; NCDEX agri until 17:00.
EXCHANGE_DEFAULTS: dict[str, tuple[str, str]] = {
    "NSE": ("09:00", "15:30"),
    "BSE": ("09:00", "15:30"),
    "MCX": ("09:00", "23:30"),
    "NCDEX": ("09:00", "17:00"),
    "other": ("09:00", "15:30"),
}
# The close while US daylight saving is off (early November to mid March): MCX trades until 23:55.
WINTER_ENDS: dict[str, str] = {"MCX": "23:55"}


@dataclass(frozen=True)
class MarketHours:
    start: str  # "HH:MM" IST
    end: str  # "HH:MM" IST, after start (a session never crosses midnight)
    days: list[int] = field(default_factory=lambda: list(WEEKDAYS))
    # The close while US daylight saving is off (MCX: 23:55); None = `end` all year. Not part of equality, so a
    # line saved with its segments' default hours still counts as "not set".
    winter_end: str | None = field(default=None, compare=False)

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"start": self.start, "end": self.end, "days": list(self.days)}
        if self.winter_end:
            out["winter_end"] = self.winter_end
        return out


def parse_hhmm(text: str) -> time:
    hh, mm = str(text).split(":")
    h, m = int(hh), int(mm)
    if not (0 <= h <= 23 and 0 <= m <= 59) or len(hh) != 2 or len(mm) != 2:
        raise ValueError(f"not a HH:MM time: {text!r}")
    return time(h, m)


def validate(data: dict[str, Any]) -> MarketHours:
    """Check a {start, end, days} dict. Raises ValueError with a plain-English message."""
    start, end = str(data.get("start") or ""), str(data.get("end") or "")
    try:
        t0, t1 = parse_hhmm(start), parse_hhmm(end)
    except ValueError as exc:
        raise ValueError("market hours: use 24-hour HH:MM times, e.g. 09:00 and 15:30") from exc
    if t1 <= t0:
        raise ValueError("market hours: the end time must be after the start time (same day)")
    days = sorted({int(d) for d in (data.get("days") or [])})
    if not days or any(d < 0 or d > 6 for d in days):
        raise ValueError("market hours: choose at least one day (0 = Monday … 6 = Sunday)")
    winter = str(data.get("winter_end") or "") or None
    if winter is not None:
        try:
            tw = parse_hhmm(winter)
        except ValueError as exc:
            raise ValueError("market hours: use 24-hour HH:MM times, e.g. 09:00 and 15:30") from exc
        if tw <= t0:
            raise ValueError("market hours: the winter close must be after the start time (same day)")
    return MarketHours(start=start, end=end, days=days, winter_end=winter)


def default_for(segments: str | list[str] | None) -> MarketHours:
    """Default hours of one exchange, or of several segments carried by one line: the union of their
    sessions (earliest open, latest close), e.g. NSE + MCX = 09:00-23:30 (23:55 in the US winter)."""
    names = [segments] if isinstance(segments, str) else list(segments or [])
    sessions = [EXCHANGE_DEFAULTS.get(n, EXCHANGE_DEFAULTS["other"]) for n in names] or [EXCHANGE_DEFAULTS["other"]]
    end = max(e for _, e in sessions)
    winter = max([WINTER_ENDS.get(n, EXCHANGE_DEFAULTS.get(n, EXCHANGE_DEFAULTS["other"])[1]) for n in names] or [end])
    return MarketHours(
        start=min(s for s, _ in sessions), end=end, days=list(WEEKDAYS), winter_end=winter if winter > end else None
    )


def effective(segments: str | list[str] | None, custom: dict[str, Any] | None) -> MarketHours:
    """The line's own hours when saved and valid, else the default of its segments. Own hours that keep the
    default close keep its winter shift too (e.g. MCX Monday to Saturday still closes at 23:55 in the US winter)."""
    default = default_for(segments)
    if custom:
        try:
            own = validate(custom)
        except (ValueError, TypeError):
            return default
        if own.winter_end is None and default.winter_end and own.end == default.end:
            return replace(own, winter_end=default.winter_end)
        return own
    return default


def _nth_sunday(year: int, month: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(6 - first.weekday()) % 7 + 7 * (n - 1))


def us_summer_time(day: date) -> bool:
    """True while the US is on daylight saving time: from the second Sunday of March to the first Sunday of
    November. Exchanges switch on the Monday after, and Sundays have no session, so the date alone is enough."""
    return _nth_sunday(day.year, 3, 2) <= day < _nth_sunday(day.year, 11, 1)


def close_on(mh: MarketHours, day: date) -> str:
    """The session's close ("HH:MM" IST) on that IST day: the winter close while US daylight saving is off."""
    return mh.winter_end if mh.winter_end and not us_summer_time(day) else mh.end


def _window_on(mh: MarketHours, day: date) -> tuple[datetime, datetime] | None:
    if day.weekday() not in mh.days:
        return None
    start = datetime.combine(day, parse_hhmm(mh.start), IST).astimezone(UTC)
    end = datetime.combine(day, parse_hhmm(close_on(mh, day)), IST).astimezone(UTC)
    return start, end


def is_open(mh: MarketHours, now: datetime) -> bool:
    win = _window_on(mh, now.astimezone(IST).date())
    return win is not None and win[0] <= now < win[1]


def windows(mh: MarketHours, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    """Market sessions (UTC) that overlap [start, end), clipped to it, oldest first."""
    out: list[tuple[datetime, datetime]] = []
    day = start.astimezone(IST).date()
    last = end.astimezone(IST).date()
    while day <= last:
        win = _window_on(mh, day)
        if win is not None:
            a, b = max(win[0], start), min(win[1], end)
            if a < b:
                out.append((a, b))
        day += timedelta(days=1)
    return out


def today_window(mh: MarketHours, now: datetime) -> tuple[datetime, datetime] | None:
    """Today's session so far (IST date of `now`); None when today has no session or it has not started."""
    win = _window_on(mh, now.astimezone(IST).date())
    if win is None or now <= win[0]:
        return None
    return win[0], min(win[1], now)


def overlap_seconds(a0: datetime, a1: datetime, wins: Iterable[tuple[datetime, datetime]]) -> float:
    return sum(max(0.0, (min(a1, w1) - max(a0, w0)).total_seconds()) for w0, w1 in wins)


def uptime_from_samples(
    samples: Iterable[tuple[datetime, float]], wins: list[tuple[datetime, datetime]]
) -> float | None:
    """Share (percent) of samples inside the windows that are up (value 0..1). None without samples."""
    vals = [v for ts, v in samples if any(w0 <= ts < w1 for w0, w1 in wins)]
    if not vals:
        return None
    return round(sum(vals) / len(vals) * 100, 2)


def uptime_from_buckets(
    buckets: Iterable[tuple[datetime, float, float]], wins: list[tuple[datetime, datetime]]
) -> float | None:
    """Buckets (start, seconds, up share 0..1), e.g. Zabbix hourly trends, weighted by their overlap
    with the windows. None when no bucket overlaps."""
    num = den = 0.0
    for start, seconds, value in buckets:
        w = overlap_seconds(start, start + timedelta(seconds=seconds), wins)
        if w > 0:
            num += w * max(0.0, min(1.0, value))
            den += w
    return round(num / den * 100, 2) if den > 0 else None
