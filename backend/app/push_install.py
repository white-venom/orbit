"""Install Orbit on a PC by its IP, without touching that PC ("Install Orbit by IP").

The admin gives one or more target IPs / hostnames, a Windows admin account on those PCs (typed each time,
never stored), and a **relay**: an approved Windows PC that already runs the Orbit agent, has a MeshCentral link
and can reach the targets over the LAN. Orbit makes a control job on the relay (one ControlJobTarget = the relay).
Its handler sends one SYSTEM PowerShell to the relay through MeshCentral (mesh.run_command). That script, per
target: tests TCP 445 + 135, downloads the installer zip from Orbit over HTTPS pinned to the Orbit root CA (a
one-time, 15-minute token, like the screenshot job's token pattern), maps \\target\\ADMIN$ with the given
credentials, drops the agent into a locked staging folder, creates and runs a one-time SYSTEM scheduled task
(schtasks /S /U /P) that runs Install-Orbit.ps1, waits for the result, deletes the task and the copy, and reports
per target: ok / unreachable / access_denied / install_failed. A PC that installs then lands on Pending by itself
(normal agent auto-registration). The logic is a port of agent/installer/Push-OrbitInstall.ps1 (-Method Task).

Credentials never touch the database, the audit log, the job params/output or the server log:
- the endpoint stores a *redacted* copy in the job params (username kept, password never) and stashes the real
  credentials only in memory on the job runner (JobRunner.put_job_secret), which the handler reads for this one run;
- the script carries them base64-encoded inside the MeshCentral run-command (never logged by mesh/client.py), prints
  them nowhere, and scrubs the password from any schtasks error before echoing it;
- the handler scrubs the password from the script's output and error a second time before anything is stored.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import Settings
from .jobs import Handler, JobContext, TargetOutcome, register
from .models import ControlJob, Device
from .security import make_purpose_token, read_purpose_token

KIND = "agent.push_install"
MAX_TARGETS = 50
# A relay PC that already runs the Orbit agent and has a MeshCentral link (the device types the agent runs on).
RELAY_TYPES = ("pc", "server", "rdp_server", "shared_pc", "rdp_client")

# The one-time installer-download token (served by GET /api/agent/push-installer).
TOKEN_PURPOSE = "push-install"
TOKEN_TTL = timedelta(minutes=15)
# One download per token (checked in the router with the in-memory rate limiter): (count, window seconds).
DOWNLOAD_ONCE = (1, TOKEN_TTL.total_seconds())

# Per-target install wait inside the relay script, and the whole-job time budget.
INSTALL_WAIT_SECONDS = 240
MAX_JOB_SECONDS = 3300  # a batch larger than this budget allows finishes the rest in a second push
# How long the real credentials stay in the runner's memory (the relay is picked online, so the job runs at once).
SECRET_TTL = timedelta(minutes=35)
JOB_EXPIRES = timedelta(minutes=30)

# Per-target line the relay script prints: ORBIT-PUSH::<status>::<host>::<detail> (status and host have no "::";
# the script keeps the detail on one line and strips "::" from it).
_RESULT_RE = re.compile(r"^ORBIT-PUSH::([a-z_]+)::(.*?)::(.*)$")
_HOSTNAME_RE = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9_](?:[A-Za-z0-9_-]{0,62})\.?)+$")

UAC_HINT = (
    "wrong password, or remote UAC blocked it. In a workgroup use the built-in Administrator account, "
    "or set LocalAccountTokenFilterPolicy=1 on that PC once."
)
STATUS_LABEL = {
    "ok": "OK — Orbit installed",
    "unreachable": "Unreachable",
    "access_denied": "Access denied",
    "install_failed": "Install failed",
    "skipped": "Not reached (time budget)",
    "error": "Error",
}


# ---- targets and relays ---------------------------------------------------------------------------------------


class TargetError(Exception):
    """A bad target list (plain English, safe to show)."""


def normalize_target(value: str) -> str:
    """One IPv4/IPv6 address or hostname, trimmed. Raises TargetError when it is neither."""
    text = value.strip().rstrip(".")
    if not text or len(text) > 253:
        raise TargetError(f"Not a valid IP or hostname: {value.strip()[:60]!r}")
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        pass
    if _HOSTNAME_RE.fullmatch(text) and not text.replace(".", "").isdigit():
        return text
    raise TargetError(f"Not a valid IP or hostname: {text[:60]!r}")


def parse_targets(values: list[str]) -> list[str]:
    """Clean, de-duplicated target list. Raises TargetError (empty / too many / a bad entry)."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in values:
        for part in re.split(r"[\s,;]+", raw or ""):
            if not part.strip():
                continue
            t = normalize_target(part)
            key = t.lower()
            if key not in seen:
                seen.add(key)
                out.append(t)
    if not out:
        raise TargetError("Give at least one PC IP or hostname")
    if len(out) > MAX_TARGETS:
        raise TargetError(f"At most {MAX_TARGETS} PCs in one push (you gave {len(out)})")
    return out


def _addresses(d: Device) -> set[str]:
    raw = {d.primary_ip} | {str(i.get("ip")) for i in (d.ips or []) if isinstance(i, dict) and i.get("ip")}
    return {a for a in raw if a}


def _slash24(addr: str) -> str | None:
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return None
    if ip.version != 4:
        return None
    return str(ipaddress.ip_network(f"{addr}/24", strict=False).network_address)


def same_subnet(device: Device, target: str) -> bool:
    """True when the device has an IPv4 address in the target's /24 (best-effort; hostnames never match)."""
    net = _slash24(target)
    if net is None:
        return False
    return any(_slash24(a) == net for a in _addresses(device))


def suggest_relay(relays: list[Device], first_target: str) -> Device | None:
    """An online relay in the same /24 as the first target, else the first online one, else None."""
    online = [d for d in relays if getattr(d, "_push_online", False)]
    pool = online or relays
    return next((d for d in pool if same_subnet(d, first_target)), pool[0] if pool else None)


def active_push_relay_ids(db: Session) -> set[int]:
    """Relay device ids with a push job still queued or running (one push per relay at a time)."""
    rows = db.scalars(select(ControlJob).where(ControlJob.kind == KIND, ControlJob.status.in_(("queued", "running"))))
    ids: set[int] = set()
    for job in rows:
        rid = (job.params or {}).get("relay_device_id")
        if isinstance(rid, int):
            ids.add(rid)
    return ids


# ---- the one-time installer-download token --------------------------------------------------------------------


def make_installer_token(
    settings: Settings, version: str, job_id: int, relay_id: int, now: datetime | None = None
) -> str:
    claims = {"ver": version, "job": job_id, "relay": relay_id, "jti": secrets.token_urlsafe(12)}
    return make_purpose_token(settings, TOKEN_PURPOSE, claims, TOKEN_TTL, now)


def read_installer_token(settings: Settings, token: str) -> dict[str, Any] | None:
    """Claims of a valid download token; None when broken/tampered. Raises TokenExpiredError when expired."""
    return read_purpose_token(settings, TOKEN_PURPOSE, token, ["ver", "jti"])


# ---- parsing the relay script's per-target results ------------------------------------------------------------


@dataclass
class TargetResult:
    status: str
    host: str
    detail: str


def parse_results(output: str | None) -> list[TargetResult]:
    out: list[TargetResult] = []
    for line in (output or "").splitlines():
        m = _RESULT_RE.match(line.strip())
        if m:
            status = m.group(1) if m.group(1) in STATUS_LABEL else "error"
            out.append(TargetResult(status=status, host=m.group(2)[:128], detail=m.group(3)[:400]))
    return out


def render_report(results: list[TargetResult]) -> str:
    lines = []
    for r in results:
        label = STATUS_LABEL.get(r.status, "Error")
        lines.append(f"{r.host}: {label}{(' — ' + r.detail) if r.detail else ''}")
    return "\n".join(lines)


def summarize(results: list[TargetResult]) -> tuple[str, str]:
    """(target status for the job, a one-line reason)."""
    if not results:
        return "failed", "The relay PC reported no results"
    ok = sum(1 for r in results if r.status == "ok")
    if ok == len(results):
        return "ok", f"Installed Orbit on {ok} PC(s)"
    return "failed", f"{ok} of {len(results)} installed; {len(results) - ok} had problems (see the results)"


def redact(text: str | None, password: str | None) -> str | None:
    """Remove the password from text before it is stored or shown. Never raises."""
    if not text:
        return text
    if password:
        text = text.replace(password, "***")
    return text


# ---- the relay SYSTEM PowerShell ------------------------------------------------------------------------------

# ruff: noqa: E501 - the embedded relay script keeps its own line lengths.
_PUSH_SCRIPT = r"""
#Requires -Version 5.1
# Orbit "install by IP": runs as SYSTEM on the relay PC through MeshCentral. Installs the Orbit agent on each
# target PC over SMB + a one-time SYSTEM scheduled task, without anyone touching that PC. Prints one
# ORBIT-PUSH::<status>::<host>::<detail> line per target; Orbit reads those. Credentials are decoded in memory
# only and printed nowhere.
$ErrorActionPreference = 'Stop'
$Base       = '__ORBIT_BASE__'
$Token      = '__ORBIT_TOKEN__'
$CaPath     = Join-Path $env:ProgramFiles 'Orbit\orbit-root-ca.crt'
$User       = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__USER_B64__'))
$Pass       = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__PASS_B64__'))
$Targets    = @(ConvertFrom-Json ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__TARGETS_B64__'))))
$Sha256     = '__SHA256__'
$InstallWait = __INSTALL_WAIT__
$Budget     = __BUDGET__
$InstallArgs = '__INSTALL_ARGS__'

function Write-Result([string]$Status, [string]$HostName, [string]$Detail) {
    $d = ($Detail -replace '\r?\n', ' ') -replace '::', ':'
    if ($Pass) { $d = $d.Replace($Pass, '***') }
    Write-Output ("ORBIT-PUSH::{0}::{1}::{2}" -f $Status, $HostName, $d.Trim())
}

function Test-Tcp([string]$HostName, [int]$Port) {
    $c = New-Object Net.Sockets.TcpClient
    try { $t = $c.ConnectAsync($HostName, $Port); return ($t.Wait(2000) -and $c.Connected) } catch { return $false } finally { $c.Dispose() }
}

function New-StagingDir([string]$Path) {
    # The staging folder is a fresh, random name (OrbitSetup-<guid>) under ADMIN$\Temp. A standard user on the
    # target PC must not be able to turn it into a junction we then follow, or keep write access in the gap between
    # creating the folder and locking it. So: refuse if it already exists (never follow / delete a pre-existing
    # path), and create it WITH its SYSTEM+Administrators-only ACL in one call (no window). We later remove only the
    # folder we created.
    if (Test-Path -LiteralPath $Path) { throw "staging folder already exists; not following it: $Path" }
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($sid in @('S-1-5-18', 'S-1-5-32-544')) {
        $id = New-Object Security.Principal.SecurityIdentifier($sid)
        $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($id, 'FullControl', 'ContainerInherit, ObjectInherit', 'None', 'Allow')))
    }
    [void][IO.Directory]::CreateDirectory($Path, $acl)
}

# Download + extract the installer once, over HTTPS pinned to the Orbit root CA.
function Get-Installer {
    if (-not (Test-Path -LiteralPath $CaPath)) { throw "the Orbit root CA is missing on this relay PC ($CaPath)" }
    $ca = New-Object Security.Cryptography.X509Certificates.X509Certificate2 $CaPath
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
            # it anywhere else (the same bug stopped every Repair PC Helper until 24 Oct 2026).
            if ($chain) { foreach ($el in $chain.ChainElements) { [void]$ch.ChainPolicy.ExtraStore.Add($el.Certificate) } }
            [void]$ch.Build($c2)
            $n = $ch.ChainElements.Count
            if ($n -lt 2) { return $false }
            return ($ch.ChainElements[$n - 1].Certificate.Thumbprint -eq $ca.Thumbprint)
        } catch { return $false }
    }
    $work = Join-Path $env:TEMP ('orbit-push-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $work | Out-Null
    $zip = Join-Path $work 'orbit.zip'
    try {
        $wc = New-Object Net.WebClient
        try { $wc.DownloadFile(('{0}/api/agent/push-installer?token={1}' -f $Base, [uri]::EscapeDataString($Token)), $zip) } finally { $wc.Dispose() }
        if ($Sha256) {
            $have = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($have -ne $Sha256.ToLowerInvariant()) { throw "the installer download did not match its checksum" }
        }
        $ex = Join-Path $work 'x'
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [IO.Compression.ZipFile]::ExtractToDirectory($zip, $ex)
        $agent = Join-Path $ex 'agent'
        if (-not (Test-Path -LiteralPath (Join-Path $agent 'installer\Install-Orbit.ps1'))) { throw "the installer zip has no agent\installer\Install-Orbit.ps1" }
        Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue
        return [pscustomobject]@{ Work = $work; Agent = $agent }
    } catch {
        Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
        [Net.ServicePointManager]::ServerCertificateValidationCallback = $prev
        throw
    } finally {
        [Net.ServicePointManager]::ServerCertificateValidationCallback = $prev
    }
}

function Install-One([string]$HostName, [string]$AgentDir, [System.Management.Automation.PSCredential]$Cred) {
    if (-not (Test-Tcp $HostName 445)) { Write-Result 'unreachable' $HostName 'TCP 445 (File and Printer Sharing) is closed or the PC is off'; return }
    if (-not (Test-Tcp $HostName 135)) { Write-Result 'unreachable' $HostName 'TCP 135 (Remote Scheduled Tasks) is closed'; return }
    $drive = 'OrbitPush'
    $root = "\\$HostName\ADMIN$"
    try { New-PSDrive -Name $drive -PSProvider FileSystem -Root $root -Credential $Cred -ErrorAction Stop | Out-Null }
    catch {
        $m = $_.Exception.Message
        if ($m -match 'denied|password|logon|credential|not permitted') { Write-Result 'access_denied' $HostName $m } else { Write-Result 'unreachable' $HostName $m }
        return
    }
    try {
        $folder = 'OrbitSetup-' + [guid]::NewGuid().ToString('N')
        $remoteDir = Join-Path $root "Temp\$folder"
        New-StagingDir -Path $remoteDir
        foreach ($sub in @('collectors', 'helper', 'updater', 'policy', 'zabbix', 'installer', 'VERSION')) {
            $src = Join-Path $AgentDir $sub
            if (Test-Path -LiteralPath $src) { Copy-Item -LiteralPath $src -Destination $remoteDir -Recurse -Force }
        }
        $localDir = "C:\Windows\Temp\$folder"
        $cmd = "@echo off`r`n`"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe`" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$localDir\installer\Install-Orbit.ps1`" $InstallArgs > `"$localDir\run.log`" 2>&1`r`necho %ERRORLEVEL% > `"$localDir\result.txt`"`r`n"
        [IO.File]::WriteAllText((Join-Path $remoteDir 'run.cmd'), $cmd, [Text.Encoding]::ASCII)

        $task = 'Orbit-' + $folder
        $base = @('/S', $HostName, '/U', $User, '/P', $Pass)
        $out = & schtasks.exe @base '/Create' '/TN' $task '/TR' "$localDir\run.cmd" '/SC' 'ONCE' '/ST' '23:59' '/RU' 'SYSTEM' '/RL' 'HIGHEST' '/F' 2>&1
        if ($LASTEXITCODE -ne 0) {
            $m = (($out -join ' ') -replace [regex]::Escape($Pass), '***')
            if ($m -match 'denied|password|logon') { Write-Result 'access_denied' $HostName $m } else { Write-Result 'install_failed' $HostName "could not create the install task: $m" }
            return
        }
        & schtasks.exe @base '/Run' '/TN' $task 2>&1 | Out-Null

        $resultFile = Join-Path $remoteDir 'result.txt'
        $deadline = (Get-Date).AddSeconds($InstallWait)
        while (-not (Test-Path -LiteralPath $resultFile) -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds 5 }
        $code = $null
        if (Test-Path -LiteralPath $resultFile) { $code = ([IO.File]::ReadAllText($resultFile)).Trim() }
        $log = Join-Path $remoteDir 'run.log'
        $tail = if (Test-Path -LiteralPath $log) { ((Get-Content -LiteralPath $log -Tail 3) -join ' | ') } else { '' }

        try { & schtasks.exe @base '/Delete' '/TN' $task '/F' 2>&1 | Out-Null } catch { }
        if ($null -eq $code) { Write-Result 'install_failed' $HostName "no result after $InstallWait s (the install may still be running)"; return }
        try { Remove-Item -LiteralPath $remoteDir -Recurse -Force } catch { }
        if ($code -eq '0') { Write-Result 'ok' $HostName 'the installer finished OK' } else { Write-Result 'install_failed' $HostName ("exit code {0}. {1}" -f $code, $tail) }
    } catch {
        Write-Result 'install_failed' $HostName $_.Exception.Message
    } finally {
        Remove-PSDrive -Name $drive -Force -ErrorAction SilentlyContinue
    }
}

$sec = ConvertTo-SecureString $Pass -AsPlainText -Force
$cred = New-Object System.Management.Automation.PSCredential($User, $sec)
$pkg = $null
try {
    $pkg = Get-Installer
    $stop = (Get-Date).AddSeconds($Budget)
    foreach ($t in $Targets) {
        $h = [string]$t.host
        if ((Get-Date) -ge $stop) { Write-Result 'skipped' $h 'the job time budget was reached; push this PC again'; continue }
        try { Install-One -HostName $h -AgentDir $pkg.Agent -Cred $cred } catch { Write-Result 'error' $h $_.Exception.Message }
    }
} catch {
    foreach ($t in $Targets) { Write-Result 'error' ([string]$t.host) ("could not prepare the installer: " + $_.Exception.Message) }
} finally {
    if ($pkg) { Remove-Item -LiteralPath $pkg.Work -Recurse -Force -ErrorAction SilentlyContinue }
}
Write-Output ("Orbit push finished: {0} PC(s)." -f $Targets.Count)
"""


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def build_push_script(
    *,
    base_url: str,
    token: str,
    username: str,
    password: str,
    targets: list[str],
    sha256: str,
    install_args: str = "",
    install_wait: int = INSTALL_WAIT_SECONDS,
    budget: int = MAX_JOB_SECONDS,
) -> str:
    """The SYSTEM PowerShell sent to the relay. User, password and target list travel base64-encoded."""
    targets_json = json.dumps([{"host": t} for t in targets], separators=(",", ":"))
    return (
        _PUSH_SCRIPT.replace("__ORBIT_BASE__", base_url.rstrip("/"))
        .replace("__ORBIT_TOKEN__", token)
        .replace("__USER_B64__", _b64(username))
        .replace("__PASS_B64__", _b64(password))
        .replace("__TARGETS_B64__", _b64(targets_json))
        .replace("__SHA256__", (sha256 or "").lower())
        .replace("__INSTALL_WAIT__", str(int(install_wait)))
        .replace("__BUDGET__", str(int(budget)))
        .replace("__INSTALL_ARGS__", install_args.replace("'", "''"))
    )


def job_budget(n_targets: int) -> int:
    """How long the relay script may run for `n_targets` PCs, capped at MAX_JOB_SECONDS."""
    return min(MAX_JOB_SECONDS, 90 + n_targets * (INSTALL_WAIT_SECONDS + 30))


# ---- the control-job handler --------------------------------------------------------------------------------


def _run(ctx: JobContext) -> TargetOutcome:
    creds = ctx.secrets or {}
    password = str(creds.get("password") or "")
    username = str(creds.get("username") or "")
    if not password or not username:
        return TargetOutcome(
            "failed",
            "The admin credentials for this push are no longer in memory (Orbit may have restarted). Start the push again.",
        )
    p = ctx.params
    targets = [str(t) for t in (p.get("targets") or [])]
    version = str(p.get("installer_version") or "")
    sha256 = str(p.get("installer_sha256") or "")
    if not targets:
        return TargetOutcome("failed", "This push has no target PCs")
    token = make_installer_token(ctx.settings, version, ctx.job_id, ctx.device_id)
    script = build_push_script(
        base_url=ctx.settings.public_url,
        token=token,
        username=username,
        password=password,
        targets=targets,
        sha256=sha256,
        budget=job_budget(len(targets)),
    )
    result = ctx.mesh.run_command(
        ctx.node_id, script, shell="powershell", as_user=False, timeout_seconds=job_budget(len(targets)) + 120
    )
    output = redact(result.output, password)
    error = redact(result.error, password)
    if not result.ok and not parse_results(output):
        return TargetOutcome("failed", (error or "The push script failed on the relay PC")[:255], output=output)
    results = parse_results(output)
    status, reason = summarize(results)
    report = render_report(results) or (output or "").strip() or None
    return TargetOutcome(status, reason[:255], output=report)  # type: ignore[arg-type]


register(KIND, Handler(run=_run, needs_online=True, timeout_seconds=MAX_JOB_SECONDS + 300))
