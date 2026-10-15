"""Response shapes of the data-usage API (routers/usage.py). See docs/api-contract.md "Data used"."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from .schemas import DataTotalsOut, DeviceType, NetworkPurpose
from .timeutil import Ts

UsageRange = Literal["7d", "30d"]
SiteRange = Literal["today", "7d", "30d"]
# agent = the device's network-card counters (Zabbix); demo = made-up numbers; none = no data for this device yet
UsageSource = Literal["agent", "demo", "none"]
# firewall = firewall traffic logs have arrived (syslog); none = never (the UI explains how to turn them on)
SiteSource = Literal["firewall", "demo", "none"]


class DayUsageOut(BaseModel):
    day: date  # IST calendar day, "2026-09-28"
    rx_bytes: int | None = None  # null = no data that day (not 0)
    tx_bytes: int | None = None


class CardUsageOut(BaseModel):
    interface: str  # network card, e.g. "Ethernet 2"
    ip: str | None = None
    cidr: str | None = None  # the Orbit network the card's IP is in
    network_name: str | None = None
    purpose: NetworkPurpose | None = None  # null = the IP is in no known network
    today: DataTotalsOut | None = None
    total: DataTotalsOut  # the requested range


class PurposeTotalOut(BaseModel):
    purpose: NetworkPurpose | None  # null = cards whose network Orbit doesn't know
    rx_bytes: int
    tx_bytes: int


class DeviceDataUsageOut(BaseModel):
    device_id: int
    range: UsageRange
    source: UsageSource
    as_of: Ts
    updated_at: Ts | None = None  # when the numbers were last worked out
    # The first IST day with data for this device (null = none). Later than the first day of a period = the history
    # is shorter than that period (a new PC): "7 days" / "30 days" then really cover only the days since.
    first_day: date | None = None
    today: DataTotalsOut | None = None
    last_7d: DataTotalsOut | None = None
    last_30d: DataTotalsOut | None = None
    days: list[DayUsageOut] = Field(default_factory=list)  # every day of the range, oldest first
    cards: list[CardUsageOut] = Field(default_factory=list)  # busiest first
    purposes: list[PurposeTotalOut] = Field(default_factory=list)  # range totals per network purpose


class SiteTotalsOut(BaseModel):
    rx_bytes: int = 0
    tx_bytes: int = 0
    sessions: int = 0


class SiteOut(BaseModel):
    site: str  # registrable domain, a public IP, "(internal)", "(other)" or "(unknown)"
    app: str | None = None
    category: str | None = None
    rx_bytes: int
    tx_bytes: int
    sessions: int
    share_pct: float  # of all bytes of the list's total


class DeviceSitesOut(BaseModel):
    device_id: int
    range: SiteRange
    source: SiteSource
    as_of: Ts
    last_log_at: Ts | None = None
    total: SiteTotalsOut
    items: list[SiteOut]  # top 50 sites
    more: int = 0  # further sites (their bytes are in total)


class SiteSourceOut(BaseModel):
    device_id: int | None = None  # null = an IP no device has
    hostname: str | None = None
    ip: str | None = None  # only for unknown sources
    rx_bytes: int
    tx_bytes: int


class FleetSiteOut(SiteOut):
    devices: int  # sources (devices + unknown IPs) that used the site
    top_devices: list[SiteSourceOut]  # up to 3


class TopSourceOut(BaseModel):
    device_id: int | None = None
    hostname: str | None = None
    user_name: str | None = None  # the person at the PC (request 103)
    ip: str | None = None
    branch_name: str | None = None
    room_name: str | None = None
    rx_bytes: int
    tx_bytes: int
    sessions: int


class FleetSitesOut(BaseModel):
    range: SiteRange
    source: SiteSource
    as_of: Ts
    last_log_at: Ts | None = None
    total: SiteTotalsOut
    items: list[FleetSiteOut]
    more: int = 0
    top_devices: list[TopSourceOut]  # the biggest internet users by the firewall logs (up to 20)


class TopUserOut(BaseModel):
    device_id: int
    hostname: str
    user_name: str | None = None  # the person at the PC (request 103)
    type: DeviceType
    branch_name: str | None = None
    room_name: str | None = None
    rx_bytes: int
    tx_bytes: int
    purposes: list[PurposeTotalOut]  # the split per network purpose, biggest first


class TopUsersOut(BaseModel):
    range: SiteRange
    source: UsageSource
    as_of: Ts
    items: list[TopUserOut]
