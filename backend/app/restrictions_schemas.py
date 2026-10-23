"""Request and response models of the restrictions API (routers/restrictions.py; docs/api-contract.md,
"Restrictions")."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from .timeutil import Ts

Mode = Literal["off", "report", "enforce"]
Target = Literal["default", "rdp_hosts", "branch", "room", "device"]
DeviceState = Literal[
    "silent",  # the agent stopped reporting after a drift (restrictions.check_silent)
    "drift",
    "error",
    "pending",
    "not_supported",
    "not_reported",
    "paused",
    "report_only",
    "compliant",
    "off",
]
SettingState = Literal[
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
    "not_reported",
]


# ---- the agent's policy (contract §2) ----------------------------------------------------------------------------


class CustomProgram(BaseModel):
    """An admin's own program for Remote tools / Cloud drives (request 143): checked by restriction_programs."""

    name: str = Field(max_length=200)
    exe: str = Field(max_length=200)


class AgentSettingOut(BaseModel):
    mode: Mode
    value: str
    ssids: list[str] | None = None  # Wi-Fi only
    sites: list[str] | None = None  # websites only
    always_allow: list[str] | None = None  # websites only: Orbit itself and the never-block sites
    items: list[str] | None = None  # remote_tools / cloud_drives: the ticked programs (left out = all of them)
    custom: list[CustomProgram] | None = None  # remote_tools / cloud_drives: the admin's own programs


class AgentUnlockOut(BaseModel):
    id: int
    setting: str
    until: str  # "2026-10-04T12:30:00Z"


class AgentPolicyOut(BaseModel):
    format: int
    policy_version: str
    generated_at: str
    profile: str
    paused: bool
    settings: dict[str, AgentSettingOut]
    unlocks: list[AgentUnlockOut]
    stricter_allowed: bool
    # The tray's "Ask IT for USB access" token (64 hex, fresh each answer; contract §5). Left out of all-off answers.
    request_token: str | None = None


class AgentSignedPolicyOut(BaseModel):
    """What GET /api/agent/policy answers (contract section 2): the policy as one JSON text and its signature."""

    policy: str  # the AgentPolicyOut as compact JSON; `sig` covers exactly these UTF-8 bytes
    sig: str  # base64, RSASSA-PKCS1-v1_5 SHA-256
    key_id: str


# ---- catalog, summary, settings --------------------------------------------------------------------------------------


class CatalogValue(BaseModel):
    value: str
    label: str


class CatalogProgram(BaseModel):
    key: str
    label: str
    group: str  # remote | torrent | cloud
    group_label: str


class CatalogSetting(BaseModel):
    key: str
    label: str
    help: str
    rdp_only: bool
    values: list[CatalogValue]
    programs: list[CatalogProgram] | None = None  # remote_tools / cloud_drives: the programs one can tick
    max_custom: int | None = None  # remote_tools / cloud_drives: at most this many own programs


class WindowModel(BaseModel):
    start: str = Field(min_length=5, max_length=5)  # "23:45" IST
    end: str = Field(min_length=5, max_length=5)  # "08:00"
    weekends: bool = True


class PauseOut(BaseModel):
    on: bool
    by: str | None = None
    at: str | None = None
    reason: str | None = None


class MarketOut(BaseModel):
    open: bool
    segments: list[str]
    until: str | None


class RightsOut(BaseModel):
    view: bool
    assign: bool
    unlock: bool
    edit_profiles: bool  # super admins: profiles, pause, change window, unlock limit


class SummaryOut(BaseModel):
    as_of: Ts
    paused: PauseOut
    window: WindowModel
    in_window: bool
    unlock_max_minutes: int
    never_block: list[str]  # sites no website list can block
    market: MarketOut
    catalog: list[CatalogSetting]
    rights: RightsOut


class PauseIn(BaseModel):
    on: bool
    reason: str = Field(default="", max_length=500)


class PauseResultOut(BaseModel):
    paused: PauseOut
    job_id: int | None  # the "apply now" job for the online PCs (pause on)
    devices: int


class SettingsIn(BaseModel):
    window: WindowModel | None = None
    unlock_max_minutes: int | None = Field(default=None, ge=5, le=24 * 60)
    never_block: list[str] | None = Field(default=None, max_length=200)


# ---- profiles -----------------------------------------------------------------------------------------------------


class SettingIn(BaseModel):
    mode: Mode
    value: str = Field(max_length=32)
    ssids: list[str] = Field(default_factory=list, max_length=50)
    sites: list[str] = Field(default_factory=list, max_length=1100)
    items: list[str] | None = Field(default=None, max_length=200)  # remote_tools / cloud_drives; None = every program
    custom: list[CustomProgram] = Field(default_factory=list, max_length=60)  # checked: at most 50


class SettingOut(BaseModel):
    mode: Mode
    value: str
    ssids: list[str] = Field(default_factory=list)
    sites: list[str] = Field(default_factory=list)
    items: list[str] | None = None  # remote_tools / cloud_drives: the ticked programs; None = all of them
    custom: list[CustomProgram] = Field(default_factory=list)


class ProfileIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)
    settings: dict[str, SettingIn] = Field(default_factory=dict)


class ProfilePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    settings: dict[str, SettingIn] | None = None


class ProfileOut(BaseModel):
    id: int
    name: str
    description: str
    settings: dict[str, SettingOut]
    version: int
    created_by: str
    created_at: Ts
    updated_by: str
    updated_at: Ts
    used_by: list[str]  # "Everyone (default)", "Room: Head Office → IT", ... (those the user can see)
    devices: int  # devices (in the user's view) that have this profile now


class ProfileList(BaseModel):
    items: list[ProfileOut]
    catalog: list[CatalogSetting]


# ---- assignments --------------------------------------------------------------------------------------------------


class AssignmentIn(BaseModel):
    target: Target
    target_id: int | None = None  # branch / room / device id; none for default and rdp_hosts
    profile_id: int | None = None  # null clears (not for default)


class EffectiveOut(BaseModel):
    profile_id: int | None
    profile_name: str | None
    source: str  # device | rdp_hosts | room | branch | default | none


class RoomNodeOut(BaseModel):
    id: int
    name: str
    code: str
    profile_id: int | None  # set on this room
    effective: EffectiveOut
    devices: int
    can_assign: bool


class BranchNodeOut(BaseModel):
    id: int
    name: str
    code: str
    profile_id: int | None
    effective: EffectiveOut
    can_assign: bool
    rooms: list[RoomNodeOut]


class DeviceAssignmentOut(BaseModel):
    device_id: int
    hostname: str
    user_name: str | None = None  # the person at the PC (request 103)
    type: str
    branch_name: str | None
    room_name: str | None
    profile_id: int
    profile_name: str | None
    can_assign: bool


class AssignmentsOut(BaseModel):
    default: EffectiveOut
    rdp_hosts: EffectiveOut
    can_assign_base: bool  # default and RDP hosts: super admins
    branches: list[BranchNodeOut]
    devices: list[DeviceAssignmentOut]
    profiles: list[dict[str, Any]]  # [{id, name}]


# ---- exceptions, unlocks ----------------------------------------------------------------------------------------


class ExceptionIn(BaseModel):
    setting: str = Field(max_length=32)
    mode: Mode
    value: str = Field(max_length=32)
    ssids: list[str] = Field(default_factory=list, max_length=50)
    sites: list[str] = Field(default_factory=list, max_length=1100)
    items: list[str] | None = Field(default=None, max_length=200)  # remote_tools / cloud_drives; None = every program
    custom: list[CustomProgram] = Field(default_factory=list, max_length=60)
    note: str = Field(min_length=1, max_length=255)
    until: Ts | None = None  # when the exception ends (at most 30 days from now); then the profile applies again
    always: bool = False  # no end (request 159): it stays until someone removes it


class ExceptionOut(BaseModel):
    id: int
    device_id: int
    hostname: str
    branch_name: str | None
    room_name: str | None
    setting: str
    setting_label: str
    mode: Mode
    value: str
    value_label: str
    ssids: list[str]
    sites: list[str]
    items: list[str] | None = None  # remote_tools / cloud_drives: the ticked programs; None = all of them
    custom: list[CustomProgram] = Field(default_factory=list)
    note: str
    created_by: str  # who set it
    created_at: Ts
    until: Ts
    active: bool  # false: it has ended (history); the profile applies again
    can_change: bool


class UnlockIn(BaseModel):
    setting: str = Field(max_length=32)
    minutes: int | None = Field(default=None, ge=1, le=24 * 60)
    until: Ts | None = None  # instead of minutes: an end time
    always: bool = False  # no end (request 159): unlocked until someone ends it
    reason: str = Field(min_length=1, max_length=500)


class UnlockOut(BaseModel):
    id: int
    device_id: int
    hostname: str
    user_name: str | None = None  # the person at the PC (request 103)
    branch_name: str | None
    room_name: str | None
    setting: str
    setting_label: str
    starts_at: Ts
    until: Ts
    reason: str
    created_by: str
    created_at: Ts
    ended_at: Ts | None
    ended_by: str | None
    active: bool
    can_end: bool
    job_id: int | None = None  # the "apply now" job that took it to the PC at once (create / end only)


class UnlockList(BaseModel):
    items: list[UnlockOut]
    as_of: Ts


# ---- compliance ---------------------------------------------------------------------------------------------------


class ComplianceSettingOut(BaseModel):
    mode: str
    required: str | None
    actual: str | None
    state: str
    detail: str | None


class ComplianceItemOut(BaseModel):
    device_id: int
    hostname: str
    alias: str | None
    user_name: str | None = None  # the person at the PC (request 103)
    type: str
    branch_id: int | None
    branch_name: str | None
    room_id: int | None
    room_name: str | None
    profile_id: int | None
    profile: str | None
    profile_source: str
    state: DeviceState
    settings: dict[str, ComplianceSettingOut]  # what the PC reported, per setting
    checked_at: Ts | None
    policy_current: bool  # the PC applied the policy it should have now
    agent_version: str | None
    unlocks: int
    trading: bool
    can_manage: bool
    silent_since: Ts | None = None  # state "silent": its last report (it went quiet after a drift)


class ComplianceOut(BaseModel):
    as_of: Ts
    items: list[ComplianceItemOut]
    totals: dict[str, int]


class DeviceSettingOut(BaseModel):
    key: str
    label: str
    mode: Mode
    value: str
    ssids: list[str]
    sites: list[str]
    items: list[str] | None = None  # remote_tools / cloud_drives: the ticked programs; None = all of them
    custom: list[CustomProgram] = Field(default_factory=list)
    source: str
    source_label: str
    note: str | None
    exception_id: int | None
    exception_until: Ts | None = None  # source "exception": when it ends
    exception_by: str | None = None  # source "exception": who set it
    required: str | None  # what the PC last reported
    actual: str | None
    state: SettingState
    detail: str | None
    checked_at: Ts | None
    unlock_id: int | None
    unlocked_until: Ts | None
    held: bool = False  # the profile says Enforce; this PC reports only (it is not switched to enforce)


class HistoryOut(BaseModel):
    at: Ts
    setting: str
    setting_label: str
    from_state: str | None
    to_state: str
    required: str | None
    actual: str | None
    detail: str | None


class BlockedOut(BaseModel):
    id: int
    device_id: int
    hostname: str
    user_name: str | None = None  # the person at the PC (request 103)
    branch_name: str | None
    room_name: str | None
    at: Ts
    setting: str
    setting_label: str
    what: str
    would: bool  # report mode: it would have been blocked


class BlockedList(BaseModel):
    items: list[BlockedOut]
    as_of: Ts


class DeviceRestrictionsOut(BaseModel):
    device_id: int
    hostname: str
    applies: bool
    reason: str | None  # why nothing applies (not approved, no Orbit agent...)
    profile_id: int | None
    profile: str | None
    profile_source: str
    profile_source_label: str
    state: DeviceState
    reported: bool
    agent_version: str | None
    edition: str | None
    checked_at: Ts | None
    last_fetch_at: Ts | None
    policy_version: str
    applied_version: str | None
    policy_current: bool
    paused: bool
    trading: bool
    stricter_allowed: bool
    settings: list[DeviceSettingOut]
    unlocks: list[UnlockOut]  # active
    unlock_history: list[UnlockOut]  # the last 20 ended ones
    exceptions: list[ExceptionOut]
    history: list[HistoryOut]  # the last 50 state changes
    blocked: list[BlockedOut]  # the last 20
    usb_devices: list[dict[str, Any]]  # [{name, class, storage, vid_pid}] present on the PC now
    errors: list[str]
    unlock_max_minutes: int
    can_assign: bool
    can_unlock: bool
    silent_since: Ts | None = None  # state "silent": its last report (it went quiet after a drift)
    silent_detail: str | None = None  # what that means and what to do, in plain English
    enforce: EnforceOut | None = None  # "Enforce the blocks on this PC": on (None: report only)
    can_enforce: bool = False  # a super admin may switch it


class EnforceIn(BaseModel):
    reason: str = Field(max_length=500)
    until: Ts | None = None  # optional end: then the PC reports only again


class EnforceOut(BaseModel):
    device_id: int
    hostname: str
    on: bool  # switched on and its end not reached
    profile_id: int | None = None
    profile: str | None = None
    held: list[str] = Field(default_factory=list)  # the settings it enforces (or would enforce when switched on)
    reason: str | None = None
    until: Ts | None = None
    set_by: str | None = None
    set_at: Ts | None = None


class EnforceList(BaseModel):
    items: list[EnforceOut]


class ApplyIn(BaseModel):
    device_ids: list[int] = Field(default_factory=list, max_length=2000)
    branch_ids: list[int] = Field(default_factory=list, max_length=200)
    room_ids: list[int] = Field(default_factory=list, max_length=500)
