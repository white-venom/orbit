"""Message to PCs (Phase 2b step H): a pop-up on every signed-in session of the chosen PCs, audited per PC.

A message is a control job of kind "message" (app/jobs.py), one target per PC. On each PC a PowerShell script runs as
SYSTEM through MeshCentral:
1. no msg.exe (Windows Home editions don't have it) -> failed "This Windows edition has no msg.exe";
2. quser.exe lists no signed-in session -> skipped "Nobody is signed in";
3. otherwise `msg.exe * /TIME:<seconds> <text>`: every session gets a message box that closes after that time, or
   when the user clicks OK.
The text is inserted as a single-quoted PowerShell literal (nothing in it is run) and reaches msg.exe as one
argument. Its command line can't carry line breaks or double quotes, so normalize_text() turns line breaks into
spaces and double quotes into single quotes; the dashboard's preview uses the same rule (lib/messages.ts).
A message is only useful now: the job expires after 30 minutes, so a PC that was off never shows an old message.

Targets can be picked as devices, whole branches (the whole branch must be in the user's scope) or rooms; branches and
rooms mean their approved PCs and servers with the Orbit agent (resolve_targets, also used by Windows Update installs).
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .errors import ApiError, forbidden
from .jobs import Handler, JobContext, TargetOutcome, register
from .linux import os_family
from .mesh import CommandResult
from .models import Branch, Device, Room, User
from .scope import Scope
from .software import CONTROL_CHARS, ps_quote

KIND = "message"
MAX_TEXT = 500
MIN_MINUTES = 1
MAX_MINUTES = 60
DEFAULT_MINUTES = 5
MESSAGE_EXPIRES = timedelta(minutes=30)
COMMAND_TIMEOUT = 60
RESULT_PREFIX = "ORBIT-MESSAGE|"
NO_MSG = "This Windows edition has no msg.exe"
NOBODY = "Nobody is signed in"
# Device types with the Orbit agent that can get a message (the same as the control device picker).
TARGET_TYPES = ("pc", "rdp_client", "shared_pc", "server", "rdp_server")
MAX_BRANCHES = 200
MAX_ROOMS = 500
_BREAKS = re.compile("[\r\n\t\v\f\u2028\u2029]+")  # line and paragraph separators too
_SPACES = re.compile(r" {2,}")


def normalize_text(text: str) -> str:
    """The message as msg.exe will show it: one line, no double quotes, no control characters, no trailing
    backslash (it would swallow the closing quote of the argument)."""
    t = _BREAKS.sub(" ", text or "")
    t = CONTROL_CHARS.sub("", t).replace('"', "'")
    t = _SPACES.sub(" ", t).strip().rstrip("\\").rstrip()
    if t[:1] in ("/", "-", "@"):
        t = " " + t  # never read as a msg.exe option (a quoted argument keeps the space)
    return t


def check_text(text: str) -> str:
    t = normalize_text(text)
    if not t.strip():
        raise ApiError(422, "validation_error", "text: write a message")
    if len(t) > MAX_TEXT:
        raise ApiError(422, "validation_error", f"text: at most {MAX_TEXT} characters")
    return t


def shown_text(text: str, user: User) -> str:
    """What the PC shows: the sender first. Windows titles every msg.exe box "Message from SYSTEM", and anyone able to
    run msg.exe could imitate that, so the name says who in IT sent it (security review B13). The dashboard's
    preview builds the same line (lib/messages.ts)."""
    who = normalize_text((user.full_name or "").strip() or user.username)[:60].strip() or "IT"
    return f"Orbit message from {who}: {text}"


# ---- targets -------------------------------------------------------------------------------------------------------


def resolve_targets(
    db: Session, scope: Scope, device_ids: list[int], branch_ids: list[int], room_ids: list[int]
) -> list[int]:
    """Device ids for a request that names devices, whole branches and / or rooms. A branch counts only when the
    whole branch is in the user's scope (else 403: pick its rooms); an id that doesn't exist or isn't visible: 404.
    Branches and rooms add their approved PCs and servers that run the Orbit agent. The devices themselves are
    checked afterwards by the control guard rails (BulkControl.check)."""
    branch_ids = list(dict.fromkeys(branch_ids))
    room_ids = list(dict.fromkeys(room_ids))
    if len(branch_ids) > MAX_BRANCHES or len(room_ids) > MAX_ROOMS:
        raise ApiError(422, "validation_error", "Too many branches or rooms at once")
    ids = list(dict.fromkeys(device_ids))
    if branch_ids:
        found = {b.id: b for b in db.scalars(select(Branch).where(Branch.id.in_(branch_ids)))}
        missing = [i for i in branch_ids if i not in found or not scope.sees_branch(i)]
        if missing:
            raise ApiError(404, "not_found", f"Branches not found: {', '.join(map(str, missing[:20]))}")
        partial = [found[i].name for i in branch_ids if not scope.owns_branch(i)]
        if partial:
            raise forbidden(
                f"You can manage only some rooms of {', '.join(sorted(partial))}: pick those rooms instead of the "
                "whole branch"
            )
    if room_ids:
        rooms = {r.id: r for r in db.scalars(select(Room).where(Room.id.in_(room_ids)))}
        missing = [i for i in room_ids if i not in rooms or not scope.sees_room(i, rooms[i].branch_id)]
        if missing:
            raise ApiError(404, "not_found", f"Rooms not found: {', '.join(map(str, missing[:20]))}")
    if branch_ids or room_ids:
        place = []
        if branch_ids:
            place.append(Device.room_id.in_(select(Room.id).where(Room.branch_id.in_(branch_ids))))
        if room_ids:
            place.append(Device.room_id.in_(room_ids))
        q = (
            select(Device.id, Device.os)
            .where(
                Device.state == "approved",
                Device.type.in_(TARGET_TYPES),
                Device.discovered_by == "agent",
                or_(*place),
            )
            .order_by(Device.hostname)
        )
        # Messages and Windows updates are Windows-only: a branch or room leaves out its Linux devices (app/linux.py).
        ids.extend(i for i, os_ in db.execute(q).tuples() if i not in ids and os_family(os_) != "linux")
        if not ids:
            raise ApiError(422, "validation_error", "No PCs with the Orbit agent in the chosen branches and rooms")
    return ids


def targets_label(devices: list[Device]) -> str:
    return devices[0].hostname if len(devices) == 1 else f"{len(devices)} devices"


# ---- the job -------------------------------------------------------------------------------------------------------


def job_title(text: str, devices: list[Device]) -> str:
    short = text.strip()
    short = short if len(short) <= 60 else short[:59].rstrip() + "…"
    return f'Message to {targets_label(devices)}: "{short}"'


def job_params(text: str, minutes: int, branch_ids: list[int], room_ids: list[int]) -> dict[str, Any]:
    return {"text": text, "minutes": minutes, "branch_ids": branch_ids, "room_ids": room_ids}


def audit_detail(params: dict[str, Any]) -> dict[str, Any]:
    """The audit log keeps what was sent to each PC."""
    return {"text": params.get("text"), "minutes": params.get("minutes")}


MESSAGE_TEMPLATE = r"""# Orbit: show a message on every signed-in session of this PC (as SYSTEM, through MeshCentral).
# The text comes from the Orbit server as a single-quoted literal: nothing in it is run.
$ErrorActionPreference = 'Continue'
$Text = __TEXT__
$Seconds = __SECONDS__

function Find-Tool([string]$Name) {
    # 32-bit PowerShell on 64-bit Windows sees System32 tools only through Sysnative.
    foreach ($dir in 'System32', 'Sysnative') {
        $p = Join-Path $env:SystemRoot (Join-Path $dir $Name)
        if (Test-Path -LiteralPath $p) { return $p }
    }
    return $null
}

function Send-OrbitMessage {
    $msg = Find-Tool 'msg.exe'
    if (-not $msg) { return 'nomsg', '-', 'This Windows edition has no msg.exe' }
    $users = @()
    $quser = Find-Tool 'quser.exe'
    if ($quser) {
        $lines = @(& $quser 2>$null)
        if ($LASTEXITCODE -ne 0 -or $lines.Count -lt 2) { return 'nobody', '-', 'Nobody is signed in' }
        foreach ($line in ($lines | Select-Object -Skip 1)) {
            $name = ((([string]$line) -replace '^[\s>]+', '') -split '\s+')[0]
            if ($name) { $users += $name }
        }
    }
    $out = & $msg '*' "/TIME:$Seconds" $Text 2>&1 | Out-String
    $code = $LASTEXITCODE
    if ($code -ne 0) {
        return 'failed', [string]$code, ('msg.exe ended with exit code ' + $code + ': ' + $out.Trim())
    }
    if ($users.Count -gt 0) { return 'ok', '0', ('Shown to ' + (($users | Select-Object -Unique) -join ', ')) }
    return 'ok', '0', 'Shown on every signed-in session'
}

try { $r = @(Send-OrbitMessage) }
catch { $r = @('failed', '-', ('Orbit message error: ' + $_.Exception.Message)) }
$m = ([string]$r[2]) -replace '\s+', ' '
[Console]::Out.WriteLine($m)
[Console]::Out.WriteLine('ORBIT-MESSAGE|' + $r[0] + '|' + $r[1] + '|' + $m)
"""


def message_script(text: str, minutes: int) -> str:
    """The script for one PC. The text is a single-quoted literal, the seconds a checked number."""
    seconds = max(MIN_MINUTES, min(MAX_MINUTES, int(minutes))) * 60
    return MESSAGE_TEMPLATE.replace("__TEXT__", ps_quote(normalize_text(text))).replace("__SECONDS__", str(seconds))


def outcome_of(result: CommandResult) -> TargetOutcome:
    lines = (result.output or "").splitlines()
    marker = next((ln.strip() for ln in reversed(lines) if ln.strip().startswith(RESULT_PREFIX)), None)
    output = "\n".join(ln for ln in lines if not ln.strip().startswith(RESULT_PREFIX)).strip() or None
    if marker is None:
        if result.ok and (result.output or "").startswith("(demo) "):
            return TargetOutcome("ok", None, "(demo) Message shown", result.exit_code)  # demo mode: nothing ran
        return TargetOutcome("failed", result.error or "The message script gave no result", output, result.exit_code)
    _, status, code_text, message = [*marker.split("|", 3), "", "", ""][:4]
    code = int(code_text) if code_text.lstrip("-").isdigit() else None
    if status == "ok":
        return TargetOutcome("ok", None, message or output, code)
    if status == "nomsg":
        return TargetOutcome("failed", NO_MSG, output, code)
    if status == "nobody":
        return TargetOutcome("skipped", NOBODY, output, code)
    return TargetOutcome("failed", (message or "The message could not be shown")[:255], output, code)


def _run(ctx: JobContext) -> TargetOutcome:
    text = str(ctx.params.get("text") or "")
    if not normalize_text(text).strip():
        return TargetOutcome("failed", "The message is empty")
    minutes = int(ctx.params.get("minutes") or DEFAULT_MINUTES)
    result = ctx.mesh.run_command(
        ctx.node_id, message_script(text, minutes), shell="powershell", as_user=False, timeout_seconds=COMMAND_TIMEOUT
    )
    return outcome_of(result)


# A retry sends the same text again (e.g. to the PCs that were off) and expires as quickly as a new message.
register(
    KIND, Handler(run=_run, timeout_seconds=COMMAND_TIMEOUT + 120, extra={"retry": True, "expires_in": MESSAGE_EXPIRES})
)
