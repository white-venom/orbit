"""Repair PC Helper (request 142): reinstall Orbit's PC Helper on one Windows PC through MeshCentral, as SYSTEM, for a PC
whose own updater is broken or missing (PRIYANSHU-IT's updater never checked in; WIN-4MAVCETH9KR still runs 0.2.6,
whose updater went silent on 13 Oct; WIN-LPVG9A2P1IB's update failed every try). "PC Helper is installed only once
per PC": after that, Orbit repairs it itself.

How (the "install by IP" pattern, app/push_install.py, but on the PC itself):
1. A control job (kind agent.repair_helper) for the device. The button (routers/helper_repair.py: devices.manage +
   remote.control + "confirm it's you", audited) and the autofix ladder (app/monitoring_autofix.py) make it.
2. The handler mints a one-time, 15-minute token (own purpose "helper-repair", bound to the installer version, the job
   and the device) and sends one SYSTEM PowerShell through MeshCentral. The script:
   - stops at once when an Orbit install runs on the PC (install.lock younger than an hour, or the task "Orbit Install"
     running), or when the system drive has less than MIN_FREE_MB free;
   - downloads the installer zip from GET /api/agent/repair-installer?token= over HTTPS pinned to the Orbit root CA
     (the CA is taken from the installer zip itself and travels inside the script, so a PC whose own copy is gone still
     pins it), and checks its SHA-256 (also in the script);
   - unpacks it into a fresh folder only SYSTEM and Administrators can use;
   - runs Install-Orbit.ps1 from a one-time SYSTEM task ("\\Orbit\\Orbit Repair"), so a restart of the remote-control
     agent during the install can't cut it off: -Upgrade when C:\\ProgramData\\Orbit\\installed.json exists, else a
     fresh install with the device's own role (pc / server / rdp_server) and -SkipMesh (remote control is what
     carries this repair: it is never replaced here);
   - waits up to INSTALL_WAIT_SECONDS and prints one line ORBIT-REPAIR|<status>|<detail>.
3. Never a reboot (Install-Orbit never restarts the PC). Trading PCs: refused in market hours (agent_updates.market_hold;
   the button says when), the autofix waits for the close. Never while Orbit itself sees an install running
   (orbit_health.updating_ids).
The status words: ok | started (still running when the wait ended; the PC reports its version when done) | busy |
disk_full | antivirus | download_failed | failed.
"""

from __future__ import annotations

import base64
import re
import secrets
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .config import Settings
from .jobs import Handler, JobContext, TargetOutcome, register
from .security import make_purpose_token, read_purpose_token

KIND = "agent.repair_helper"
ACTION = "agent.repair_helper"
TOKEN_PURPOSE = "helper-repair"
TOKEN_TTL = timedelta(minutes=15)
DOWNLOAD_ONCE = (1, TOKEN_TTL.total_seconds())
INSTALL_WAIT_SECONDS = 420  # an -Upgrade takes 1-4 minutes; a fresh install with the Zabbix MSI up to 6
JOB_EXPIRES = timedelta(minutes=30)  # the PC is online when the job is made; a PC that went off meanwhile: not later
MIN_FREE_MB = 500
CA_MEMBER = "agent/installer/bin/orbit-root-ca.crt"
MARK = "ORBIT-REPAIR|"
STATUSES = ("ok", "started", "busy", "disk_full", "antivirus", "download_failed", "failed")
ROLES = {"rdp_server": "rdp_server", "server": "server"}  # anything else installs as "pc"

STATUS_TEXT = {
    "ok": "PC Helper repaired",
    "started": "PC Helper repair started; it was still running when Orbit stopped waiting",
    "busy": "Not repaired: an Orbit install runs on the PC now",
    "disk_full": "Not repaired: the PC's system drive is full",
    "antivirus": "Not repaired: an antivirus or a permission blocked a file",
    "download_failed": "Not repaired: the PC could not download the installer from Orbit",
    "failed": "PC Helper repair failed",
}


def role_of(device_type: str) -> str:
    return ROLES.get(device_type, "pc")


def make_token(settings: Settings, version: str, job_id: int, device_id: int, now: datetime | None = None) -> str:
    claims = {"ver": version, "job": job_id, "dev": device_id, "jti": secrets.token_urlsafe(12)}
    return make_purpose_token(settings, TOKEN_PURPOSE, claims, TOKEN_TTL, now)


def read_token(settings: Settings, token: str) -> dict[str, Any] | None:
    """Claims of a valid download token; None when broken / tampered. Raises TokenExpiredError when expired."""
    return read_purpose_token(settings, TOKEN_PURPOSE, token, ["ver", "jti"])


def root_ca_from_zip(path: Any) -> bytes | None:
    """The Orbit root CA the installer zip carries (agent/installer/bin/orbit-root-ca.crt), or None."""
    try:
        with zipfile.ZipFile(path) as z:
            names = {n.replace("\\", "/"): n for n in z.namelist()}
            name = names.get(CA_MEMBER)
            if name is None:
                return None
            info = z.getinfo(name)
            if info.file_size <= 0 or info.file_size > 64 * 1024:
                return None
            return z.read(name)
    except (OSError, KeyError, zipfile.BadZipFile):
        return None


@dataclass
class RepairResult:
    status: str
    detail: str


_LINE = re.compile(r"^ORBIT-REPAIR\|([a-z_]+)\|(.*)$")


def parse(output: str | None) -> RepairResult | None:
    for line in (output or "").splitlines():
        m = _LINE.match(line.strip())
        if m:
            status = m.group(1) if m.group(1) in STATUSES else "failed"
            return RepairResult(status, m.group(2).strip()[:400])
    if (output or "").startswith("(demo) "):
        return RepairResult("ok", "(demo) PC Helper repaired")
    return None


# ruff: noqa: E501 - the embedded script keeps its own line lengths.
_SCRIPT = r"""
# Orbit: Repair PC Helper (request 142). Runs as SYSTEM through MeshCentral. Prints one ORBIT-REPAIR|<status>|<detail>.
$ErrorActionPreference = 'Stop'
$Base = '__ORBIT_BASE__'
$Token = '__ORBIT_TOKEN__'
$Sha256 = '__SHA256__'
$CaB64 = '__CA_B64__'
$Role = '__ROLE__'
$Wait = __WAIT__
$MinFreeMb = __MIN_FREE_MB__
function Say([string]$Status, [string]$Detail) {
    $d = (($Detail -replace '\r?\n', ' ') -replace '\|', '/').Trim()
    if ($d.Length -gt 380) { $d = $d.Substring(0, 380) }
    [Console]::Out.WriteLine('ORBIT-REPAIR|' + $Status + '|' + $d)
}
function Test-Blocked([string]$Text) { return ($Text -match '(?i)denied|virus|unwanted software|blocked|quarantin|not have permission') }
# schtasks.exe writes "ERROR: ..." to stderr (e.g. a task that doesn't exist on an older PC Helper). Under
# $ErrorActionPreference = 'Stop', Windows PowerShell 5.1 turns that stderr line into a terminating error, which
# stopped every repair on 22 Oct 2026. Native calls run with 'Continue' and are judged by their exit code.
function Invoke-Sch([string[]]$ArgList) {
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $o = & schtasks.exe @ArgList 2>&1 | ForEach-Object { [string]$_ }
        return [pscustomobject]@{ Code = $LASTEXITCODE; Out = (@($o) -join ' ') }
    } finally { $ErrorActionPreference = $old }
}
$data = Join-Path $env:ProgramData 'Orbit'
try {
    $lock = Join-Path $data 'install.lock'
    if ((Test-Path -LiteralPath $lock) -and (((Get-Date) - (Get-Item -LiteralPath $lock).LastWriteTime).TotalMinutes -lt 60)) { Say 'busy' 'an Orbit install runs on this PC now (install.lock)'; return }
    $q = (Invoke-Sch @('/Query', '/TN', '\Orbit\Orbit Install', '/FO', 'LIST')).Out
    if ($q -match '(?i)Status:\s+Running') { Say 'busy' 'the task Orbit Install runs on this PC now'; return }
    $drive = New-Object IO.DriveInfo ($env:SystemDrive)
    $free = [math]::Floor($drive.AvailableFreeSpace / 1MB)
    if ($free -lt $MinFreeMb) { Say 'disk_full' ("only {0} MB free on {1} (needs {2} MB)" -f $free, $env:SystemDrive, $MinFreeMb); return }
    # Old repair folders (a day or more) go first.
    Get-ChildItem -LiteralPath "$env:SystemRoot\Temp" -Directory -Filter 'OrbitRepair-*' -ErrorAction SilentlyContinue | Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-1) } | ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }
    $work = Join-Path "$env:SystemRoot\Temp" ('OrbitRepair-' + [guid]::NewGuid().ToString('N'))
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($sid in @('S-1-5-18', 'S-1-5-32-544')) {
        $id = New-Object Security.Principal.SecurityIdentifier($sid)
        $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($id, 'FullControl', 'ContainerInherit, ObjectInherit', 'None', 'Allow')))
    }
    [void][IO.Directory]::CreateDirectory($work, $acl)
    # The Orbit root CA travels in this script (from the installer zip), so the download is pinned even when the PC's
    # own copy is gone.
    $caPath = Join-Path $work 'orbit-root-ca.crt'
    if ($CaB64) { [IO.File]::WriteAllBytes($caPath, [Convert]::FromBase64String($CaB64)) } else { $caPath = Join-Path $env:ProgramFiles 'Orbit\orbit-root-ca.crt' }
    if (-not (Test-Path -LiteralPath $caPath)) { Say 'download_failed' 'no Orbit root CA to check the server with'; return }
    $ca = New-Object Security.Cryptography.X509Certificates.X509Certificate2 $caPath
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $prev = [Net.ServicePointManager]::ServerCertificateValidationCallback
    [Net.ServicePointManager]::ServerCertificateValidationCallback = {
        param($s, $cert, $chain, $errors)
        try {
            if (-not $cert) { return $false }
            if (($errors -band [Net.Security.SslPolicyErrors]::RemoteCertificateNameMismatch) -ne 0) { return $false }
            $c2 = New-Object Security.Cryptography.X509Certificates.X509Certificate2 $cert
            $ch = New-Object Security.Cryptography.X509Certificates.X509Chain
            $ch.ChainPolicy.RevocationMode = 'NoCheck'
            $ch.ChainPolicy.VerificationFlags = 'AllowUnknownCertificateAuthority'
            [void]$ch.ChainPolicy.ExtraStore.Add($ca)
            # The middle certificate the server sends: a PC that doesn't trust the Orbit root system-wide can't find
            # it anywhere else (every repair failed this way until 24 Oct 2026).
            if ($chain) { foreach ($el in $chain.ChainElements) { [void]$ch.ChainPolicy.ExtraStore.Add($el.Certificate) } }
            [void]$ch.Build($c2)
            $n = $ch.ChainElements.Count
            if ($n -lt 2) { return $false }
            return ($ch.ChainElements[$n - 1].Certificate.Thumbprint -eq $ca.Thumbprint)
        } catch { return $false }
    }
    $zip = Join-Path $work 'orbit.zip'
    try {
        $wc = New-Object Net.WebClient
        try { $wc.DownloadFile(('{0}/api/agent/repair-installer?token={1}' -f $Base, [uri]::EscapeDataString($Token)), $zip) } finally { $wc.Dispose() }
    } catch {
        $m = $_.Exception.Message
        if ($_.Exception.InnerException) { $m = $m + ' ' + $_.Exception.InnerException.Message }
        if (Test-Blocked $m) { Say 'antivirus' ("the download was blocked: " + $m) } else { Say 'download_failed' $m }
        return
    } finally { [Net.ServicePointManager]::ServerCertificateValidationCallback = $prev }
    $have = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($have -ne $Sha256.ToLowerInvariant()) { Say 'download_failed' 'the installer download did not match its checksum'; return }
    $ex = Join-Path $work 'x'
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    try { [IO.Compression.ZipFile]::ExtractToDirectory($zip, $ex) } catch {
        $m = $_.Exception.Message
        if (Test-Blocked $m) { Say 'antivirus' ("unpacking was blocked: " + $m) } else { Say 'failed' ("could not unpack the installer: " + $m) }
        return
    }
    Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue
    $inst = Join-Path $ex 'agent\installer\Install-Orbit.ps1'
    if (-not (Test-Path -LiteralPath $inst)) { Say 'antivirus' 'Install-Orbit.ps1 is missing after unpacking (an antivirus may have removed it)'; return }
    if (Test-Path -LiteralPath (Join-Path $data 'installed.json')) { $mode = 'upgrade'; $args1 = '-Upgrade' } else { $mode = 'install'; $args1 = "-Role $Role -SkipMesh" }
    $cmd = "@echo off`r`n`"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe`" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$inst`" $args1 > `"$work\run.log`" 2>&1`r`necho %ERRORLEVEL% > `"$work\result.txt`"`r`n"
    [IO.File]::WriteAllText((Join-Path $work 'run.cmd'), $cmd, [Text.Encoding]::ASCII)
    $task = '\Orbit\Orbit Repair'
    $mk = Invoke-Sch @('/Create', '/TN', $task, '/TR', "`"$work\run.cmd`"", '/SC', 'ONCE', '/ST', '23:59', '/RU', 'SYSTEM', '/RL', 'HIGHEST', '/F')
    if ($mk.Code -ne 0) { Say 'failed' ("could not create the repair task: " + $mk.Out); return }
    $run = Invoke-Sch @('/Run', '/TN', $task)
    if ($run.Code -ne 0) { Say 'failed' ("could not start the repair task: " + $run.Out); return }
    $resultFile = Join-Path $work 'result.txt'
    $deadline = (Get-Date).AddSeconds($Wait)
    while (-not (Test-Path -LiteralPath $resultFile) -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds 5 }
    $log = Join-Path $work 'run.log'
    $tail = if (Test-Path -LiteralPath $log) { ((Get-Content -LiteralPath $log -Tail 4) -join ' / ') } else { '' }
    if (-not (Test-Path -LiteralPath $resultFile)) { Say 'started' ("{0} still running after {1} s; the PC reports its version when it finishes. {2}" -f $mode, $Wait, $tail); return }
    Start-Sleep -Seconds 1
    $code = ([IO.File]::ReadAllText($resultFile)).Trim()
    [void](Invoke-Sch @('/Delete', '/TN', $task, '/F'))
    if ($code -eq '0') {
        Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
        Say 'ok' ("{0} finished OK" -f $mode)
    } elseif (Test-Blocked $tail) { Say 'antivirus' ("{0} exit code {1}: {2}" -f $mode, $code, $tail) }
    elseif ($tail -match '(?i)not enough space|disk is full') { Say 'disk_full' ("{0} exit code {1}: {2}" -f $mode, $code, $tail) }
    else { Say 'failed' ("{0} exit code {1}: {2}" -f $mode, $code, $tail) }
} catch {
    $m = $_.Exception.Message
    if (Test-Blocked $m) { Say 'antivirus' $m } else { Say 'failed' $m }
}
"""


def build_script(
    *,
    base_url: str,
    token: str,
    sha256: str,
    ca_pem: bytes | None,
    role: str,
    wait: int = INSTALL_WAIT_SECONDS,
) -> str:
    """The SYSTEM PowerShell sent through MeshCentral. Only fixed words and checked values are put in."""
    if role not in ("pc", "server", "rdp_server"):
        role = "pc"
    if not re.fullmatch(r"[0-9a-fA-F]{64}", sha256 or ""):
        raise ValueError("a SHA-256 is needed")
    if not re.fullmatch(r"[A-Za-z0-9_.~-]+", token):
        raise ValueError("bad token")
    return (
        _SCRIPT.replace("__ORBIT_BASE__", base_url.rstrip("/").replace("'", ""))
        .replace("__ORBIT_TOKEN__", token)
        .replace("__SHA256__", sha256.lower())
        .replace("__CA_B64__", base64.b64encode(ca_pem).decode("ascii") if ca_pem else "")
        .replace("__ROLE__", role)
        .replace("__WAIT__", str(int(wait)))
        .replace("__MIN_FREE_MB__", str(MIN_FREE_MB))
    )


def outcome(result: RepairResult | None, error: str | None) -> TargetOutcome:
    if result is None:
        return TargetOutcome("failed", (error or "The PC gave no answer")[:255])
    text = STATUS_TEXT.get(result.status, STATUS_TEXT["failed"])
    reason = f"{text}: {result.detail}" if result.detail else text
    status = "ok" if result.status in ("ok", "started") else "failed"
    return TargetOutcome(status, reason[:255], output=f"{result.status}: {result.detail}")  # type: ignore[arg-type]


def _run(ctx: JobContext) -> TargetOutcome:
    from . import agent_installer as ai

    p = ctx.params
    version = str(p.get("installer_version") or "")
    sha256 = str(p.get("installer_sha256") or "")
    f = ai.by_version(ai.installer_dirs(ctx.settings), version)
    if f is None or f.sha256 != sha256:
        return TargetOutcome("failed", f"The installer {version} is no longer on the Orbit server")
    token = make_token(ctx.settings, version, ctx.job_id, ctx.device_id)
    script = build_script(
        base_url=ctx.settings.public_url,
        token=token,
        sha256=sha256,
        ca_pem=root_ca_from_zip(f.path),
        role=str(p.get("role") or role_of(ctx.device_type)),
    )
    result = ctx.mesh.run_command(
        ctx.node_id, script, shell="powershell", as_user=False, timeout_seconds=INSTALL_WAIT_SECONDS + 180
    )
    return outcome(parse(result.output), result.error)


register(KIND, Handler(run=_run, needs_online=True, timeout_seconds=INSTALL_WAIT_SECONDS + 300))


# ---- making the job (the button and the autofix) ----------------------------------------------------------------


class RepairRefusedError(Exception):
    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status, self.code, self.detail = status, code, detail


def check(db: Any, settings: Settings, device: Any, now: datetime) -> Any:
    """The installer for a repair of this device, or RepairRefusedError with a plain reason (shared by the button and the
    autofix). Checks: Windows, remote control linked and online, not during an Orbit install, a signed installer at
    least as new as the PC's PC Helper, and (trading PCs) not in market hours."""
    from .agent_updates import agent_version_of, market_hold, reported_versions
    from .linux import is_linux
    from .orbit_health import updating_ids
    from .remote import mesh_link

    if is_linux(device):
        raise RepairRefusedError(409, "not_windows", "Repair PC Helper is for Windows PCs")
    if device.state != "approved":
        raise RepairRefusedError(409, "device_not_approved", "Only approved devices can be repaired")
    link = mesh_link(db, device)
    if not link.linked or not device.mesh_node_id:
        raise RepairRefusedError(409, "no_mesh_link", link.reason or "This device has no remote-control link")
    if link.online is False:
        raise RepairRefusedError(409, "device_offline", "The PC is off or its remote control isn't connected")
    if device.id in updating_ids(db, [device.id], now):
        raise RepairRefusedError(409, "update_running", "A PC Helper install runs on this PC now: try again in 30 minutes")
    hold = market_hold(db, device, now)
    if hold:
        raise RepairRefusedError(409, "market_hours", hold.replace("it updates after", "repair PC Helper after"))
    from . import update_hold

    held = update_hold.hold_text(db, device, now)
    if held:
        raise RepairRefusedError(409, "update_held", f"PC Helper updates are on hold for this PC ({held}). Clear the hold on its page first.")
    current = agent_version_of(device, reported_versions(db, [device.id]).get(device.id))
    f = pick_installer(db, settings, current)
    if f is None:
        raise RepairRefusedError(
            404,
            "no_installer",
            "No signed installer at least as new as this PC's PC Helper is on the Orbit server: upload a release "
            "under Admin > Agent updates first.",
        )
    return f


def pick_installer(db: Any, settings: Settings, min_version: str | None) -> Any:
    """The installer zip a repair uses: the one new installs get when it is at least as new as the PC's PC Helper,
    else the newest that is (a repair never goes back to an older version). The zip's SHA-256 travels in the script,
    so it needs no signed release (like "Install Orbit by IP")."""
    from . import agent_installer as ai
    from .agent_updates import parse_version

    floor = parse_version(min_version) or (0, 0, 0)

    def fits(f: Any) -> bool:
        return f is not None and (parse_version(f.version) or (0, 0, 0)) >= floor

    try:
        choice = ai.chosen(db, settings).file
        if fits(choice):
            return choice
        return next((f for f in ai.list_installers(ai.installer_dirs(settings)) if fits(f)), None)
    except OSError:
        return None


def open_repair(db: Any, device_id: int, now: datetime | None = None) -> Any:
    """The repair job still open for this device, if any (one at a time per PC). A queued one past its expiry no
    longer counts (the job runner ends it as expired at its next round)."""
    from sqlalchemy import or_, select

    from .models import ControlJob, ControlJobTarget
    from .timeutil import utcnow

    return db.scalars(
        select(ControlJob)
        .join(ControlJobTarget, ControlJobTarget.job_id == ControlJob.id)
        .where(
            ControlJob.kind == KIND,
            ControlJobTarget.device_id == device_id,
            ControlJobTarget.status.in_(("queued", "waiting", "running")),
            or_(
                ControlJobTarget.status == "running",
                ControlJob.expires_at.is_(None),
                ControlJob.expires_at > (now or utcnow()),
            ),
        )
    ).first()


def make_job(db: Any, device: Any, installer: Any, user: Any, created_by: str | None = None, why: str = "") -> Any:
    """The repair job (not committed)."""
    from .jobs import create_job

    params = {
        "installer_version": installer.version,
        "installer_sha256": installer.sha256,
        "role": role_of(device.type),
        "why": why[:200],
    }
    return create_job(
        db,
        kind=KIND,
        title=f"Repair PC Helper on {device.hostname} ({installer.version})",
        devices=[device],
        user=user,
        created_by=created_by,
        params=params,
        expires_in=JOB_EXPIRES,
        commit=False,
    )
