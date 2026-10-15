"""Data used: per device and network card (agent counters), per site (firewall logs), top users.

All routes need devices.view and follow the staff scope: a device outside it is 404, lists leave it out, and
sources no device has (an IP only) are shown to users with the "all branches" scope only.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query

from ..data_usage import DailyRow, NetLookup, day_range, first_day, ist_today, last_update, usage_rows
from ..deps import DbDep, ProviderDep, ScopeDep, require_permission
from ..errors import not_found
from ..models import Device, User
from ..pc_user import pc_user_name
from ..schemas import DataTotalsOut
from ..scope import Scope
from ..site_usage import SiteRow, has_firewall_data, last_log_at, site_rows, top_sites
from ..timeutil import utcnow
from ..usage_schemas import (
    CardUsageOut,
    DayUsageOut,
    DeviceDataUsageOut,
    DeviceSitesOut,
    FleetSiteOut,
    FleetSitesOut,
    PurposeTotalOut,
    SiteOut,
    SiteRange,
    SiteSourceOut,
    SiteTotalsOut,
    TopSourceOut,
    TopUserOut,
    TopUsersOut,
    UsageRange,
)
from ..views import device_list_query, device_query

router = APIRouter(tags=["usage"])
ViewDep = Annotated[User, Depends(require_permission("devices.view"))]
RANGE_DAYS = {"today": 1, "7d": 7, "30d": 30}
DEVICE_SITES_LIMIT = 50
PC_TYPES = ("pc", "shared_pc", "rdp_client")


def _is_demo(provider: Any) -> bool:
    return getattr(provider, "name", "") == "demo"


def _visible(db: DbDep, scope: Scope, device_id: int) -> Device:
    d = db.scalars(device_query().where(Device.id == device_id)).unique().one_or_none()
    if d is None or not scope.sees_device(d):
        raise not_found("Device")
    return d


def _visible_devices(db: DbDep, scope: Scope, approved_only: bool = False) -> list[Device]:
    q = device_list_query().where(Device.state == "approved") if approved_only else device_list_query()
    q = q.where(Device.state != "retired")
    cond = scope.device_filter()
    if cond is not None:
        q = q.where(cond)
    return list(db.scalars(q).unique().all())


def _first_day(today: date, range_: str) -> date:
    return today - timedelta(days=RANGE_DAYS[range_] - 1)


def _totals(rows: list[DailyRow]) -> DataTotalsOut | None:
    if not rows:
        return None
    return DataTotalsOut(rx_bytes=sum(r.rx for r in rows), tx_bytes=sum(r.tx for r in rows))


def _purposes(rows: list[DailyRow]) -> list[PurposeTotalOut]:
    acc: dict[str | None, list[int]] = defaultdict(lambda: [0, 0])
    for r in rows:
        a = acc[r.purpose]
        a[0] += r.rx
        a[1] += r.tx
    out = [PurposeTotalOut(purpose=p, rx_bytes=v[0], tx_bytes=v[1]) for p, v in acc.items()]  # type: ignore[arg-type]
    out.sort(key=lambda p: -(p.rx_bytes + p.tx_bytes))
    return out


# ---- Per device: network cards (agent counters) ------------------------------------------------------------------


@router.get("/devices/{device_id}/data-usage", response_model=DeviceDataUsageOut)
def device_data_usage(
    device_id: int,
    db: DbDep,
    provider: ProviderDep,
    scope: ScopeDep,
    _: ViewDep,
    range: UsageRange = "30d",  # noqa: A002 - contract name
) -> DeviceDataUsageOut:
    d = _visible(db, scope, device_id)
    now = utcnow()
    today = ist_today(now)
    demo = _is_demo(provider)
    rows = usage_rows(db, demo, [d], today - timedelta(days=29), today, now)
    first = _first_day(today, range)
    in_range = [r for r in rows if r.day >= first]
    out = DeviceDataUsageOut(
        device_id=d.id,
        range=range,
        source=("demo" if demo else "agent") if rows else "none",
        as_of=now,
        updated_at=(now if demo else last_update(db, d.id)) if rows else None,
        first_day=first_day(db, demo, d, rows),
        today=_totals([r for r in rows if r.day == today]),
        last_7d=_totals([r for r in rows if r.day >= today - timedelta(days=6)]),
        last_30d=_totals(rows),
    )
    if not rows:
        return out
    by_day: dict[date, list[DailyRow]] = defaultdict(list)
    for r in in_range:
        by_day[r.day].append(r)
    out.days = [
        DayUsageOut(day=day, rx_bytes=sum(r.rx for r in by_day[day]), tx_bytes=sum(r.tx for r in by_day[day]))
        if by_day.get(day)
        else DayUsageOut(day=day)
        for day in day_range(first, today)
    ]
    nets = NetLookup.load(db)
    by_card: dict[str, list[DailyRow]] = defaultdict(list)
    for r in in_range:
        by_card[r.interface].append(r)
    cards = []
    for name, rs in by_card.items():
        latest = max(rs, key=lambda r: r.day)
        info = nets.by_cidr(latest.cidr)
        cards.append(
            CardUsageOut(
                interface=name,
                ip=latest.ip,
                cidr=latest.cidr,
                network_name=info.name if info else None,
                purpose=latest.purpose,  # type: ignore[arg-type]
                today=_totals([r for r in rs if r.day == today]),
                total=_totals(rs) or DataTotalsOut(rx_bytes=0, tx_bytes=0),
            )
        )
    cards.sort(key=lambda c: -(c.total.rx_bytes + c.total.tx_bytes))
    out.cards = cards
    out.purposes = _purposes(in_range)
    return out


# ---- Top data users (agent counters) --------------------------------------------------------------------------


@router.get("/usage/top", response_model=TopUsersOut)
def top_data_users(
    db: DbDep,
    provider: ProviderDep,
    scope: ScopeDep,
    _: ViewDep,
    range: SiteRange = "today",  # noqa: A002 - contract name
    limit: Annotated[int, Query(ge=1, le=50)] = 5,
    kind: Literal["pcs", "all"] = "pcs",
) -> TopUsersOut:
    now = utcnow()
    today = ist_today(now)
    demo = _is_demo(provider)
    devices = _visible_devices(db, scope, approved_only=True)
    if kind == "pcs":  # the people's machines; servers carry everyone's traffic and would fill the list
        devices = [d for d in devices if d.type in PC_TYPES]
    rows = usage_rows(db, demo, devices, _first_day(today, range), today, now)
    by_dev: dict[int, list[DailyRow]] = defaultdict(list)
    for r in rows:
        by_dev[r.device_id].append(r)
    ranked = sorted(by_dev.items(), key=lambda kv: -sum(r.rx + r.tx for r in kv[1]))[:limit]
    devs = {d.id: d for d in devices}
    items = []
    for dev_id, rs in ranked:
        d = devs[dev_id]
        room = d.room
        items.append(
            TopUserOut(
                device_id=d.id,
                hostname=d.hostname,
                user_name=pc_user_name(d.assigned_user),
                type=d.type,  # type: ignore[arg-type]
                branch_name=room.branch.name if room else None,
                room_name=room.name if room else None,
                rx_bytes=sum(r.rx for r in rs),
                tx_bytes=sum(r.tx for r in rs),
                purposes=_purposes(rs),
            )
        )
    return TopUsersOut(range=range, source=("demo" if demo else "agent") if rows else "none", as_of=now, items=items)


# ---- Sites (firewall logs) ------------------------------------------------------------------------------------


def _site_source(db: DbDep, demo: bool) -> tuple[str, Any]:
    if demo:
        return "demo", utcnow()
    return ("firewall", last_log_at(db)) if has_firewall_data(db) else ("none", None)


def _share(bytes_: int, total: int) -> float:
    return round(100.0 * bytes_ / total, 1) if total > 0 else 0.0


@router.get("/devices/{device_id}/sites", response_model=DeviceSitesOut)
def device_sites(
    device_id: int,
    db: DbDep,
    provider: ProviderDep,
    scope: ScopeDep,
    _: ViewDep,
    range: SiteRange = "today",  # noqa: A002 - contract name
) -> DeviceSitesOut:
    d = _visible(db, scope, device_id)
    now = utcnow()
    today = ist_today(now)
    demo = _is_demo(provider)
    source, last = _site_source(db, demo)
    rows = site_rows(db, demo, [d], _first_day(today, range), today, include_unknown=False, now=now)
    ranked, total = top_sites(rows, 10**6)
    all_bytes = total["rx"] + total["tx"]
    return DeviceSitesOut(
        device_id=d.id,
        range=range,
        source=source,  # type: ignore[arg-type]
        as_of=now,
        last_log_at=last,
        total=SiteTotalsOut(rx_bytes=total["rx"], tx_bytes=total["tx"], sessions=total["sessions"]),
        items=[
            SiteOut(
                site=s["site"],
                app=s["app"],
                category=s["category"],
                rx_bytes=s["rx"],
                tx_bytes=s["tx"],
                sessions=s["sessions"],
                share_pct=_share(s["rx"] + s["tx"], all_bytes),
            )
            for s in ranked[:DEVICE_SITES_LIMIT]
        ],
        more=max(0, len(ranked) - DEVICE_SITES_LIMIT),
    )


@router.get("/sites", response_model=FleetSitesOut)
def fleet_sites(
    db: DbDep,
    provider: ProviderDep,
    scope: ScopeDep,
    _: ViewDep,
    range: SiteRange = "today",  # noqa: A002 - contract name
    limit: Annotated[int, Query(ge=1, le=200)] = 25,
) -> FleetSitesOut:
    now = utcnow()
    today = ist_today(now)
    demo = _is_demo(provider)
    source, last = _site_source(db, demo)
    devices = _visible_devices(db, scope)
    devs = {d.id: d for d in devices}
    rows = site_rows(
        db, demo, devices, _first_day(today, range), today, include_unknown=scope.all, now=now, by_day=False
    )
    # Rows of devices outside the visible set (retired, or another branch) are never shown.
    rows = [r for r in rows if r.device_id == 0 or r.device_id in devs]
    ranked, total = top_sites(rows, 10**6)
    all_bytes = total["rx"] + total["tx"]

    def source_out(key: tuple[int, str], v: list[int]) -> SiteSourceOut:
        dev = devs.get(key[0])
        return SiteSourceOut(
            device_id=dev.id if dev else None,
            hostname=dev.hostname if dev else None,
            ip=key[1] or None,
            rx_bytes=v[0],
            tx_bytes=v[1],
        )

    items = []
    for s in ranked[:limit]:
        srcs = sorted(s["sources"].items(), key=lambda kv: -(kv[1][0] + kv[1][1]))
        items.append(
            FleetSiteOut(
                site=s["site"],
                app=s["app"],
                category=s["category"],
                rx_bytes=s["rx"],
                tx_bytes=s["tx"],
                sessions=s["sessions"],
                share_pct=_share(s["rx"] + s["tx"], all_bytes),
                devices=len(srcs),
                top_devices=[source_out(k, v) for k, v in srcs[:3]],
            )
        )
    return FleetSitesOut(
        range=range,
        source=source,  # type: ignore[arg-type]
        as_of=now,
        last_log_at=last,
        total=SiteTotalsOut(rx_bytes=total["rx"], tx_bytes=total["tx"], sessions=total["sessions"]),
        items=items,
        more=max(0, len(ranked) - limit),
        top_devices=_top_sources(rows, devs),
    )


def _top_sources(rows: list[SiteRow], devs: dict[int, Device], limit: int = 20) -> list[TopSourceOut]:
    acc: dict[tuple[int, str], list[int]] = defaultdict(lambda: [0, 0, 0])
    for r in rows:
        a = acc[(r.device_id, r.src_ip if r.device_id == 0 else "")]
        a[0] += r.rx
        a[1] += r.tx
        a[2] += r.sessions
    ranked = sorted(acc.items(), key=lambda kv: -(kv[1][0] + kv[1][1]))[:limit]
    out = []
    for (dev_id, ip), v in ranked:
        d = devs.get(dev_id)
        room = d.room if d else None
        out.append(
            TopSourceOut(
                device_id=d.id if d else None,
                hostname=d.hostname if d else None,
                user_name=pc_user_name(d.assigned_user) if d else None,
                ip=ip or None,
                branch_name=room.branch.name if room else None,
                room_name=room.name if room else None,
                rx_bytes=v[0],
                tx_bytes=v[1],
                sessions=v[2],
            )
        )
    return out
