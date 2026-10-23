"""Request 152: "Dashboard PCs": Windows PCs whose users open the Orbit dashboard.

A staff member's PC opens https://orbit:8443 and the remote view only when (a) the hosts file maps the Orbit names
(the office has no DNS server) and (b) the Orbit root CA is in Local Computer > Trusted Root. PC Helper writes (a) on
every PC; (b) is only for PCs of people who open the dashboard (security review 2026-09-28, installer -TrustRootCa).

A per-PC setting (table dashboard_pcs, 0041). On: Orbit runs, through MeshCentral as SYSTEM, the same steps as
agent/tools/Set-OrbitDashboardPC.ps1:
1. the hosts line: kept when PC Helper's tagged line already maps all four names; else written for the address in that
   line, or (no line) the office address that answers (192.168.72.67 first on a PC only on 192.168.72.x, else
   192.168.5.67), through PC Helper's own updater\\OrbitHosts.ps1 when present;
2. the Orbit root CA: only the one certificate the PC Helper installer zip carries (agent/installer/bin/orbit-root-ca.crt,
   the CA Orbit's certificates come from). Its DER and SHA-1 thumbprint travel in the script; the PC checks the
   thumbprint before it adds the certificate to LocalMachine\\Root;
3. a check that the dashboard answers from the PC (a note only).
Off: the same script removes that root CA only; the hosts line stays (PC Helper needs it).

States: waiting (PC off, no answer, or not tried yet) -> ready | off; failed (with the PC's reason). Waiting and failed PCs
are tried again by the autofix loop (monitoring_autofix.autofix_loop) when online, at most once per RETRY. Never a
restart or a service change, so not held in market hours. Every try is audited (device.dashboard_ready / _undo).
"""

from __future__ import annotations

import base64
import hashlib
import logging
import re
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import Settings
from .helper_repair import root_ca_from_zip
from .linux import is_linux
from .linux_setup_script import ca_pem
from .mesh import MeshError
from .models import AuditLog, DashboardPc, Device
from .timeutil import utcnow

log = logging.getLogger(__name__)

ACTION = "device.dashboard_ready"
UNDO_ACTION = "device.dashboard_ready_undo"
SET_ACTION = "device.dashboard_pc"
RETRY = timedelta(minutes=30)
STATES = ("waiting", "ready", "failed", "off")
NO_CA = (
    "The Orbit root certificate was not found on the Orbit server (it comes from the PC Helper installer): upload "
    "an installer under Admin > Agent updates first."
)
OFFLINE = "Waiting: the PC is off or its remote control isn't connected"

# ruff: noqa: E501 - the embedded script keeps its own line lengths.
_SCRIPT = r"""
# Orbit: make this PC ready for the dashboard (request 152). Runs as SYSTEM through MeshCentral.
# Prints one line ORBIT-READY|<ok|failed>|<hosts line 1/0>|<root CA trusted 1/0>|<what was done>.
$ErrorActionPreference = 'Stop'
$Mode = '__MODE__'
$CaB64 = '__CA_B64__'
$Thumb = '__THUMB__'
$CheckUrl = '__CHECK_URL__'
$Names = @('orbit', 'mesh.orbit', 'zabbix.orbit', 'n8n.orbit')
$Tag = '# orbit-agent'
$HostsFile = Join-Path $env:SystemRoot 'System32\drivers\etc\hosts'
$notes = @()
function Say([string]$Status, [int]$HostsOk, [int]$Trusted, [string]$Detail) {
    $d = (($Detail -replace '\r?\n', ' ') -replace '\|', '/').Trim()
    if ($d.Length -gt 380) { $d = $d.Substring(0, 380) }
    [Console]::Out.WriteLine('ORBIT-READY|' + $Status + '|' + $HostsOk + '|' + $Trusted + '|' + $d)
}
function Get-OrbitLine {
    if (-not (Test-Path -LiteralPath $HostsFile)) { return $null }
    foreach ($l in [IO.File]::ReadAllLines($HostsFile)) {
        if ($l -match [regex]::Escape($Tag)) {
            $tok = @(($l -replace '#.*$', '').Trim() -split '\s+')
            if ($tok.Count -ge 2 -and $tok -contains 'orbit') { return ,$tok }
        }
    }
    return $null
}
function Open-Root {
    $s = New-Object Security.Cryptography.X509Certificates.X509Store('Root', 'LocalMachine')
    $s.Open([Security.Cryptography.X509Certificates.OpenFlags]::ReadWrite)
    return $s
}
function Find-Orbit($Store) {
    return @($Store.Certificates.Find([Security.Cryptography.X509Certificates.X509FindType]::FindByThumbprint, $Thumb, $false))
}
function Test-Tcp([string]$Ip, [int]$Port) {
    $c = New-Object Net.Sockets.TcpClient
    try { return ($c.BeginConnect($Ip, $Port, $null, $null).AsyncWaitHandle.WaitOne(1500) -and $c.Connected) } catch { return $false } finally { $c.Close() }
}
$hostsOk = 0
$trusted = 0
try {
    if ($Mode -eq 'undo') {
        $s = Open-Root
        try { $found = Find-Orbit $s; foreach ($c in $found) { $s.Remove($c) } } finally { $s.Close() }
        if (Get-OrbitLine) { $hostsOk = 1 }
        $what = if ($found.Count -gt 0) { 'Orbit root certificate removed' } else { 'the Orbit root certificate was not trusted' }
        Say 'ok' $hostsOk 0 ($what + '; the hosts line stays (PC Helper needs it)')
        return
    }
    # 1. The hosts line.
    $tok = Get-OrbitLine
    $ip = $null
    if ($tok) { $ip = $tok[0] }
    if ($ip -and @($Names | Where-Object { $tok -notcontains $_ }).Count -eq 0) {
        $hostsOk = 1
        $notes += "hosts line already there ($ip)"
    } else {
        if (-not $ip) {
            $mine = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | ForEach-Object { $_.IPAddress })
            $only72 = ($mine | Where-Object { $_ -like '192.168.72.*' }) -and -not ($mine | Where-Object { $_ -like '192.168.5.*' })
            $cands = if ($only72) { @('192.168.72.67', '192.168.5.67') } else { @('192.168.5.67', '192.168.72.67') }
            $ip = $cands[0]
            foreach ($c in $cands) { if (Test-Tcp $c 8443) { $ip = $c; break } }
        }
        $lib = Join-Path $env:ProgramFiles 'Orbit\updater\OrbitHosts.ps1'
        if (Test-Path -LiteralPath $lib) {
            . $lib
            [void](Set-OrbitHostsLine -HostsFile $HostsFile -Ip $ip -Why 'added from the Orbit dashboard')
        } else {
            $keep = @()
            if (Test-Path -LiteralPath $HostsFile) { $keep = @([IO.File]::ReadAllLines($HostsFile) | Where-Object { $_ -notmatch [regex]::Escape($Tag) }) }
            $keep += ("{0}`t{1}`t{2} (added from the Orbit dashboard)" -f $ip, ($Names -join ' '), $Tag)
            [IO.File]::WriteAllText($HostsFile, (($keep -join "`r`n").TrimEnd() + "`r`n"), [Text.Encoding]::ASCII)
            try { Clear-DnsClientCache -ErrorAction Stop } catch { }
        }
        $hostsOk = 1
        $notes += "hosts line set ($ip)"
    }
    # 2. The Orbit root CA: only this one certificate, checked by its thumbprint first.
    $x = [Security.Cryptography.X509Certificates.X509Certificate2]::new([Convert]::FromBase64String($CaB64))
    if ($x.Thumbprint -ne $Thumb) {
        Say 'failed' $hostsOk 0 (($notes + 'the certificate from Orbit did not match its thumbprint: nothing was trusted') -join '; ')
        return
    }
    $s = Open-Root
    try {
        if ((Find-Orbit $s).Count -gt 0) { $notes += 'Orbit root certificate already trusted' }
        else { $s.Add($x); $notes += 'Orbit root certificate now trusted' }
    } finally { $s.Close() }
    $trusted = 1
    # 3. Does the dashboard answer from this PC? (a note only)
    if ($CheckUrl) {
        try {
            [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
            $r = Invoke-WebRequest -Uri $CheckUrl -UseBasicParsing -TimeoutSec 10
            $notes += ('the dashboard answered (' + [int]$r.StatusCode + ')')
        } catch { $notes += ('the dashboard did not answer from this PC: ' + $_.Exception.Message) }
    }
    Say 'ok' $hostsOk $trusted ($notes -join '; ')
} catch {
    Say 'failed' $hostsOk $trusted (($notes + $_.Exception.Message) -join '; ')
}
"""


def orbit_root_ca(db: Any, settings: Settings) -> tuple[bytes, str] | None:
    """(DER, SHA-1 thumbprint upper-case) of the Orbit root CA the PC Helper installer pins: the installer new PCs get
    first, then any other installer zip on the server. None when none carries exactly one clean certificate."""
    from . import agent_installer as ai

    files: list[Any] = []
    try:
        choice = ai.chosen(db, settings).file
        if choice is not None:
            files.append(choice)
        files += [f for f in ai.list_installers(ai.installer_dirs(settings)) if f not in files]
    except OSError:
        return None
    for f in files:
        raw = root_ca_from_zip(f.path)
        pem = ca_pem(raw) if raw else None
        if not pem:
            continue
        try:
            der = base64.b64decode("".join(pem.splitlines()[1:-1]), validate=True)
        except ValueError:
            continue
        return der, hashlib.sha1(der).hexdigest().upper()
    return None


def check_url(public_url: str) -> str:
    base = public_url.rstrip("/")
    return f"{base}/api/health" if re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d{1,5})?", base) else ""


def build_script(mode: Literal["make", "undo"], der: bytes, thumb: str, url: str = "") -> str:
    """The SYSTEM PowerShell sent through MeshCentral. Only checked values are put in."""
    if mode not in ("make", "undo"):
        raise ValueError("bad mode")
    if not re.fullmatch(r"[0-9A-F]{40}", thumb) or hashlib.sha1(der).hexdigest().upper() != thumb:
        raise ValueError("the thumbprint does not match the certificate")
    if url and not re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d{1,5})?/api/health", url):
        url = ""
    return (
        _SCRIPT.replace("__MODE__", mode)
        .replace("__CA_B64__", base64.b64encode(der).decode("ascii"))
        .replace("__THUMB__", thumb)
        .replace("__CHECK_URL__", url)
    )


class Answer(BaseModel):
    ok: bool
    ready: bool | None  # hosts line there and the root CA trusted, as the PC said; None: no answer
    message: str


_LINE = re.compile(r"^ORBIT-READY\|(ok|failed)\|([01])\|([01])\|(.*)$")


def parse(output: str | None, error: str | None, mode: str) -> Answer:
    if (output or "").startswith("(demo) "):
        undo = mode == "undo"
        return Answer(ok=True, ready=not undo, message="(demo) " + ("certificate removed" if undo else "ready"))
    for line in (output or "").splitlines():
        m = _LINE.match(line.strip())
        if m:
            ready = m.group(2) == "1" and m.group(3) == "1"
            return Answer(ok=m.group(1) == "ok", ready=ready, message=m.group(4).strip()[:390])
    return Answer(ok=False, ready=None, message=(error or "The PC gave no answer")[:390])


def blocker(device: Device) -> str | None:
    """Why this device can't be a Dashboard PC, or None."""
    if is_linux(device):
        return "Dashboard PCs are Windows PCs"
    if device.state != "approved" or device.retired_at is not None:
        return "Only approved PCs can be Dashboard PCs"
    if not device.mesh_node_id:
        return "This PC has no remote-control link"
    return None


def set_pc(
    db: Session, device: Device, on: bool, *, by: str, for_user: Any = None, now: datetime | None = None
) -> DashboardPc | None:
    """Turns the setting on / off (not committed). A change (or a failed PC set on again) waits for the next try."""
    now = now or utcnow()
    row = db.get(DashboardPc, device.id)
    if row is None:
        if not on:
            return None
        row = DashboardPc(device_id=device.id, on=True, state="waiting")
        db.add(row)
    elif on != row.on or row.state in ("failed", "waiting"):
        row.state = "waiting" if on or row.state != "off" else "off"
        row.tried_at = None
    row.on = on
    row.set_by, row.set_at = by[:64], now
    if on and for_user is not None:
        row.for_user_id, row.for_username = for_user.id, str(for_user.username)[:64]
    if row.state == "waiting":
        row.detail = None
    db.flush()
    return row


def attempt(
    db: Session, mesh: Any, settings: Settings, row: DashboardPc, device: Device, now: datetime | None = None
) -> None:
    """One try for one PC (not committed): runs the script when the PC is online and records the answer."""
    from .remote import mesh_link

    now = now or utcnow()
    why = blocker(device)
    if why is None:
        link = mesh_link(db, device)
        if not link.linked:
            why = link.reason or "This PC has no remote-control link"
        elif link.online is False:
            row.state, row.detail = "waiting", OFFLINE
            return
    ca = orbit_root_ca(db, settings) if why is None else None
    if why is None and ca is None:
        why = NO_CA
    mode: Literal["make", "undo"] = "make" if row.on else "undo"
    row.tried_at = now
    if why is not None or ca is None:
        row.state, row.detail = "failed", (why or NO_CA)[:400]
        return
    try:
        script = build_script(mode, ca[0], ca[1], check_url(settings.public_url))
        result = mesh.run_command(device.mesh_node_id, script, shell="powershell", as_user=False, timeout_seconds=60)
        answer = parse(result.output, result.error, mode)
    except MeshError as exc:
        answer = Answer(ok=False, ready=None, message=str(exc)[:390])
    if answer.ok:
        row.state, row.done_at = ("ready" if row.on else "off"), now
    else:
        row.state = "failed" if answer.ready is not None else "waiting"
    row.detail = answer.message[:400] or None
    db.add(
        AuditLog(
            at=now,
            user_id=None,
            username="orbit",
            action=ACTION if mode == "make" else UNDO_ACTION,
            target_type="device",
            target_id=device.id,
            detail={
                "target": {"id": device.id, "name": device.hostname},
                "result": "ok" if answer.ok else "failed",
                "output": answer.message or None,
                "ready": answer.ready,
                "thumbprint": ca[1],
                "set_by": row.set_by,
            },
        )
    )


def due(db: Session, now: datetime, device_ids: list[int] | None = None) -> list[DashboardPc]:
    q = select(DashboardPc).where(DashboardPc.state.in_(("waiting", "failed")))
    if device_ids is not None:
        q = q.where(DashboardPc.device_id.in_(device_ids))
    return [r for r in db.scalars(q).all() if r.tried_at is None or now - r.tried_at >= RETRY]


def run_once(
    db: Session, mesh: Any, settings: Settings, now: datetime | None = None, device_ids: list[int] | None = None
) -> int:
    """Tries every waiting / failed PC that is due (the autofix loop; and right after a bulk change). Returns the tries."""
    now = now or utcnow()
    n = 0
    for row in due(db, now, device_ids):
        device = db.get(Device, row.device_id)
        if device is None:
            continue
        try:
            attempt(db, mesh, settings, row, device, now)
            db.commit()
            n += 1
        except Exception:
            db.rollback()
            log.exception("Dashboard PC %s: the try failed", row.device_id)
    return n


def view(row: DashboardPc | None) -> dict[str, Any]:
    if row is None:
        return {
            "on": False,
            "state": "off",
            "detail": None,
            "for_username": None,
            "set_by": None,
            "set_at": None,
            "tried_at": None,
            "done_at": None,
        }
    return {
        "on": row.on,
        "state": row.state,
        "detail": row.detail,
        "for_username": row.for_username,
        "set_by": row.set_by,
        "set_at": row.set_at,
        "tried_at": row.tried_at,
        "done_at": row.done_at,
    }
