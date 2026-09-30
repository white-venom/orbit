"""Software library and bulk installs (req 28): installers in Orbit's package store, downloaded by each PC once
with a one-time token and checked by SHA-256 before a silent install.

Package store (settings.package_store_dir; in the VM a named volume only the backend can read):
- Files are stored as <sha256>.<kind>. The name the admin's browser sent is shown only, never used as a path.
- Uploads are streamed into a temporary file in the store, hashed on the way, then renamed into place.

Install (control job kind "software.install", one target per PC):
1. The runner gives each PC a one-time token (Handler.needs_token) and runs INSTALL_TEMPLATE as SYSTEM through
   MeshCentral.
2. The script skips the PC when a program whose name starts with detect_name is installed (64- and 32-bit
   Uninstall keys). Otherwise it downloads {public_url}/api/agent/packages/download?token=... over HTTPS, trusting
   only the Orbit root CA pinned on the PC (C:\\Program Files\\Orbit\\orbit-root-ca.crt, the same check as the
   agent updater), into a new SYSTEM/Administrators-only folder under C:\\ProgramData\\Orbit\\cache\\.
3. It checks the SHA-256, runs msiexec /i <file> <args> or the EXE with its args, waits, deletes the file and
   prints one result line (ORBIT-INSTALL|status|exit code|message) that outcome_of() reads.
The download endpoint serves a token once, and only while that PC's target is running.
"""

from __future__ import annotations

import contextlib
import os
import re
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import Settings
from .errors import ApiError
from .jobs import OPEN_STATES, Handler, JobContext, TargetOutcome, register
from .mesh import CommandResult
from .models import ControlJob, ControlJobTarget, Device, SoftwarePackage, User

KIND = "software.install"
PackageKind = Literal["msi", "exe"]
MAX_PACKAGE_BYTES = 2 * 1024**3  # 2 GB
DEFAULT_MSI_ARGS = "/qn /norestart"
INSTALL_TIMEOUT = 45 * 60  # seconds: download + install; the installer itself gets 35 minutes
STORED_NAME_RE = re.compile(r"^[0-9a-f]{64}\.(msi|exe)$")
# First bytes of each kind: an MSI is an OLE compound file, an EXE starts with "MZ".
MAGIC: dict[str, bytes] = {"msi": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "exe": b"MZ"}
KIND_NAME = {"msi": "an MSI installer", "exe": "a Windows program (EXE)"}
RESULT_PREFIX = "ORBIT-INSTALL|"
# PowerShell treats these as single quotes too, so each is doubled inside a single-quoted string.
PS_QUOTES = "'\u2018\u2019\u201a\u201b"
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")

# Well-known Windows Installer exit codes (plain English for the job page).
MSI_CODES = {
    1601: "the Windows Installer service could not be accessed",
    1602: "the install was cancelled",
    1603: "fatal error during installation",
    1618: "another installation is already in progress",
    1619: "the installer file could not be opened",
    1620: "the installer file is not valid",
    1624: "the install arguments are not valid",
    1625: "installs are blocked by a Windows policy",
    1633: "this installer is not for this kind of PC (32/64-bit)",
    1638: "another version of this program is already installed",
    1639: "the install arguments are not valid",
}


# ---- the package store -----------------------------------------------------------------------------------------


def store_dir(settings: Settings) -> Path:
    return Path(settings.package_store_dir).resolve()


def ensure_store(settings: Settings) -> Path:
    path = store_dir(settings)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def stored_path(settings: Settings, stored_name: str) -> Path | None:
    """The file of a package in the store, or None for a name that isn't one of ours (never a path outside it)."""
    if not STORED_NAME_RE.fullmatch(stored_name or ""):
        return None
    store = store_dir(settings)
    path = (store / stored_name).resolve()
    return path if path.parent == store else None


def file_present(settings: Settings, p: SoftwarePackage) -> bool:
    path = stored_path(settings, p.stored_name)
    return path is not None and path.is_file()


def unlink_quietly(path: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)


def remove_file_if_unused(db: Session, settings: Settings, stored_name: str) -> None:
    """Deletes a stored file that no package row uses any more (two rows can share one file: same content)."""
    if db.scalar(select(SoftwarePackage.id).where(SoftwarePackage.stored_name == stored_name).limit(1)) is not None:
        return
    path = stored_path(settings, stored_name)
    if path is not None and path.is_file():
        path.unlink()


def display_file_name(name: str, kind: str) -> str:
    """The uploaded file's name for display only: no folders, no control characters, at most 255 characters."""
    base = re.split(r"[\\/]", name or "")[-1]
    base = CONTROL_CHARS.sub("", base).strip()[:255]
    return base or f"installer.{kind}"


def clean_text(value: str | None, field: str, max_len: int) -> str:
    """Trimmed single-line text; 422 for control characters (they could break the install command line)."""
    text = (value or "").strip()
    if CONTROL_CHARS.search(text):
        raise ApiError(422, "validation_error", f"{field}: must be one line of plain text")
    if len(text) > max_len:
        raise ApiError(422, "validation_error", f"{field}: at most {max_len} characters")
    return text


def install_args_for(kind: str, args: str) -> str:
    if args:
        return args
    if kind == "msi":
        return DEFAULT_MSI_ARGS
    raise ApiError(422, "validation_error", "install_args: give the silent-install arguments for an EXE (e.g. /S)")


def looks_like(kind: str, head: bytes) -> bool:
    return head.startswith(MAGIC[kind])


def open_jobs_with(db: Session, package_id: int) -> int:
    """Jobs with this package that still have a device queued, waiting or running."""
    return len(
        db.scalars(
            select(ControlJob.id)
            .join(ControlJobTarget, ControlJobTarget.job_id == ControlJob.id)
            .where(
                ControlJob.kind == KIND,
                ControlJob.params["package_id"].as_integer() == package_id,
                ControlJobTarget.status.in_(OPEN_STATES),
            )
            .distinct()
        ).all()
    )


# ---- jobs --------------------------------------------------------------------------------------------------------


def job_params(p: SoftwarePackage) -> dict[str, Any]:
    """The snapshot a job installs (a later edit of the arguments doesn't change a queued job)."""
    return {
        "package_id": p.id,
        "name": p.name,
        "version": p.version,
        "kind": p.kind,
        "file_name": p.file_name,
        "stored_name": p.stored_name,
        "size_bytes": p.size_bytes,
        "sha256": p.sha256,
        "install_args": p.install_args,
        "detect_name": p.detect_name or "",
    }


def job_title(p: SoftwarePackage) -> str:
    return f"Install {p.name} {p.version}".strip()


def audit_detail(params: dict[str, Any]) -> dict[str, Any]:
    return {
        "package": {
            "id": params.get("package_id"),
            "name": params.get("name"),
            "version": params.get("version"),
            "sha256": params.get("sha256"),
        }
    }


def ps_quote(value: str) -> str:
    """A PowerShell single-quoted string literal: nothing inside is expanded or run."""
    text = CONTROL_CHARS.sub(" ", str(value))
    for q in PS_QUOTES:
        text = text.replace(q, q + q)
    return f"'{text}'"


INSTALL_TEMPLATE = r"""# Orbit: install one package from the software library (runs as SYSTEM through MeshCentral).
# Every value below comes from the Orbit server. The file runs only after its SHA-256 matched.
$ErrorActionPreference = 'Stop'
$Url = __URL__
$Sha256 = __SHA256__
$Size = [long]__SIZE__
$Kind = __KIND__
$InstallArgs = __ARGS__
$Detect = __DETECT__
$FileName = __FILE__

Add-Type -TypeDefinition @'
using System;
using System.IO;
using System.Net;
using System.Net.Security;
using System.Security.Cryptography.X509Certificates;
public static class OrbitPackageHttp {
    public static X509Certificate2 Ca;
    public static string TlsError;
    // Accepts only a certificate for the requested host name that chains to the pinned Orbit root CA.
    public static bool Validate(object sender, X509Certificate cert, X509Chain chain, SslPolicyErrors errors) {
        TlsError = null;
        if (cert == null || Ca == null) { TlsError = "no server certificate or no pinned CA"; return false; }
        if ((errors & SslPolicyErrors.RemoteCertificateNameMismatch) != 0) {
            TlsError = "certificate is for another host name"; return false;
        }
        using (X509Chain own = new X509Chain()) {
            own.ChainPolicy.RevocationMode = X509RevocationMode.NoCheck;
            own.ChainPolicy.VerificationFlags = X509VerificationFlags.AllowUnknownCertificateAuthority;
            own.ChainPolicy.ExtraStore.Add(Ca);
            if (chain != null) {
                foreach (X509ChainElement e in chain.ChainElements) { own.ChainPolicy.ExtraStore.Add(e.Certificate); }
            }
            own.Build(new X509Certificate2(cert));
            foreach (X509ChainStatus s in own.ChainStatus) {
                if (s.Status != X509ChainStatusFlags.NoError && s.Status != X509ChainStatusFlags.UntrustedRoot) {
                    TlsError = "certificate chain: " + s.Status; return false;
                }
            }
            int n = own.ChainElements.Count;
            string root = n < 2 ? "" : own.ChainElements[n - 1].Certificate.Thumbprint;
            if (!string.Equals(root, Ca.Thumbprint, StringComparison.OrdinalIgnoreCase)) {
                TlsError = "certificate is not issued by the pinned Orbit root CA"; return false;
            }
            return true;
        }
    }
    public static string Download(string url, string path, long size) {
        try {
            HttpWebRequest req = (HttpWebRequest)WebRequest.Create(url);
            req.Proxy = null; req.AllowAutoRedirect = false; req.KeepAlive = false;
            req.Timeout = 60000; req.ReadWriteTimeout = 120000; req.UserAgent = "OrbitInstall";
            req.ServerCertificateValidationCallback = Validate;
            using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse()) {
                if ((int)resp.StatusCode != 200) { return "HTTP " + (int)resp.StatusCode; }
                using (Stream s = resp.GetResponseStream())
                using (FileStream f = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None)) {
                    byte[] buf = new byte[1048576]; int n; long total = 0;
                    while ((n = s.Read(buf, 0, buf.Length)) > 0) {
                        total += n;
                        if (total > size) { return "the download is larger than the package"; }
                        f.Write(buf, 0, n);
                    }
                    if (total != size) {
                        return "the download is incomplete (" + total + " of " + size + " bytes)";
                    }
                }
            }
            return null;
        } catch (WebException e) {
            HttpWebResponse r = e.Response as HttpWebResponse;
            if (r != null) { int code = (int)r.StatusCode; r.Close(); return "HTTP " + code; }
            return e.Status + (TlsError != null ? " (" + TlsError + ")" : "");
        } catch (Exception e) { return e.GetType().Name + ": " + e.Message; }
    }
}
'@

function Install-OrbitPackage([string]$Work) {
    if ($Detect) {
        $uninstall = 'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall'
        foreach ($view in 'Registry64', 'Registry32') {
            $key = [Microsoft.Win32.RegistryKey]::OpenBaseKey('LocalMachine', $view).OpenSubKey($uninstall)
            if (-not $key) { continue }
            foreach ($sub in $key.GetSubKeyNames()) {
                $k = $key.OpenSubKey($sub)
                $name = if ($k) { [string]$k.GetValue('DisplayName') } else { '' }
                if ($name -and $name.StartsWith($Detect, [StringComparison]::OrdinalIgnoreCase)) {
                    return 'skipped', '-', "Already installed: $name"
                }
            }
        }
    }
    $pf = if ($env:ProgramW6432) { $env:ProgramW6432 } else { $env:ProgramFiles }
    $caPath = Join-Path $pf 'Orbit\orbit-root-ca.crt'
    if (-not (Test-Path -LiteralPath $caPath)) {
        return 'failed', '-', "No pinned Orbit root CA on this PC ($caPath); reinstall the Orbit agent"
    }
    $ca = New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList $caPath
    $installed = Join-Path $env:ProgramData 'Orbit\installed.json'
    if (Test-Path -LiteralPath $installed) {
        $pin = [string]([IO.File]::ReadAllText($installed) | ConvertFrom-Json).ca_thumbprint
        if ($pin -and $pin -ne $ca.Thumbprint) {
            return 'failed', '-', 'The pinned Orbit root CA does not match installed.json'
        }
    }
    [OrbitPackageHttp]::Ca = $ca
    $tls = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    [Net.ServicePointManager]::SecurityProtocol = $tls

    # A new folder only SYSTEM and Administrators can open (created with its ACL, no inherited rights).
    [void][IO.Directory]::CreateDirectory((Split-Path -Parent $Work))
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($sid in 'S-1-5-18', 'S-1-5-32-544') {
        $id = New-Object Security.Principal.SecurityIdentifier($sid)
        $inherit = [Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit'
        $rule = New-Object Security.AccessControl.FileSystemAccessRule($id, 'FullControl', $inherit, 'None', 'Allow')
        $acl.AddAccessRule($rule)
    }
    [void][IO.Directory]::CreateDirectory($Work, $acl)
    $file = Join-Path $Work $FileName

    $err = [OrbitPackageHttp]::Download($Url, $file, $Size)
    if ($err) { return 'failed', '-', "Download failed: $err" }
    $hash = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($hash -ne $Sha256) {
        return 'failed', '-', 'The downloaded file does not match the package checksum; it was not run'
    }

    $psi = New-Object Diagnostics.ProcessStartInfo
    if ($Kind -eq 'msi') {
        $psi.FileName = Join-Path $env:SystemRoot 'System32\msiexec.exe'
        $psi.Arguments = '/i "' + $file + '" ' + $InstallArgs
    } else {
        $psi.FileName = $file
        $psi.Arguments = $InstallArgs
    }
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.WorkingDirectory = $Work
    $p = [Diagnostics.Process]::Start($psi)
    if (-not $p.WaitForExit(35 * 60 * 1000)) {
        try { $p.Kill() } catch { }
        return 'failed', '-', 'The installer did not finish within 35 minutes and was stopped'
    }
    $code = $p.ExitCode
    if ($code -eq 0) { return 'ok', '0', 'Installed' }
    if ($code -eq 3010 -or $code -eq 1641) {
        return 'restart', [string]$code, 'Installed; a restart is needed to finish'
    }
    return 'failed', [string]$code, "The installer ended with exit code $code"
}

$work = Join-Path $env:ProgramData ('Orbit\cache\install-' + [guid]::NewGuid().ToString('N'))
try { $r = @(Install-OrbitPackage $work) }
catch { $r = @('failed', '-', ('Orbit install error: ' + $_.Exception.Message)) }
finally {
    if (Test-Path -LiteralPath $work) { Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue }
}
$msg = ([string]$r[2]) -replace '\s+', ' '
Write-Output $msg
Write-Output ('ORBIT-INSTALL|' + $r[0] + '|' + $r[1] + '|' + $msg)
"""


def install_script(
    *, url: str, sha256: str, size_bytes: int, kind: str, install_args: str, detect_name: str, file_name: str
) -> str:
    """The install script for one PC. Every value is inserted as a single-quoted literal (or a checked number)."""
    values = {
        "__URL__": ps_quote(url),
        "__SHA256__": ps_quote(sha256.lower()),
        "__SIZE__": str(int(size_bytes)),
        "__KIND__": ps_quote("msi" if kind == "msi" else "exe"),
        "__ARGS__": ps_quote(install_args),
        "__DETECT__": ps_quote(detect_name),
        "__FILE__": ps_quote(file_name),
    }
    out = INSTALL_TEMPLATE
    for placeholder, value in values.items():
        out = out.replace(placeholder, value)
    return out


def download_url(settings: Settings, token: str) -> str:
    return f"{settings.public_url.rstrip('/')}/api/agent/packages/download?token={token}"


def outcome_of(result: CommandResult) -> TargetOutcome:
    """Reads the script's ORBIT-INSTALL result line: ok, ok + "restart needed", skipped (already installed) or
    failed with the installer's exit code."""
    lines = (result.output or "").splitlines()
    marker = next((ln.strip() for ln in reversed(lines) if ln.strip().startswith(RESULT_PREFIX)), None)
    output = "\n".join(ln for ln in lines if not ln.strip().startswith(RESULT_PREFIX)).strip() or None
    if marker is None:
        if result.ok and (result.output or "").startswith("(demo) "):
            return TargetOutcome("ok", None, result.output, result.exit_code)  # demo mode: nothing really ran
        return TargetOutcome("failed", result.error or "The install script gave no result", output, result.exit_code)
    _, status, code_text, message = [*marker.split("|", 3), "", "", ""][:4]
    code = int(code_text) if code_text.lstrip("-").isdigit() else None
    if status == "skipped":
        return TargetOutcome("skipped", message or "Already installed", output)
    if status == "ok":
        return TargetOutcome("ok", None, output, code)
    if status == "restart":
        return TargetOutcome("ok", "Installed; a restart is needed to finish", output, code)
    if code is not None:
        reason = f"Installer exit code {code}" + (f": {MSI_CODES[code]}" if code in MSI_CODES else "")
    else:
        reason = message or "The install failed"
    return TargetOutcome("failed", reason, output, code)


def _run(ctx: JobContext) -> TargetOutcome:
    if not ctx.token:
        return TargetOutcome("failed", "No download token for this PC")
    p = ctx.params
    stored = str(p.get("stored_name") or "")
    if not STORED_NAME_RE.fullmatch(stored):
        return TargetOutcome("failed", "The package record is damaged")
    script = install_script(
        url=download_url(ctx.settings, ctx.token),
        sha256=str(p.get("sha256") or ""),
        size_bytes=int(p.get("size_bytes") or 0),
        kind=str(p.get("kind") or ""),
        install_args=str(p.get("install_args") or ""),
        detect_name=str(p.get("detect_name") or ""),
        file_name=stored,
    )
    result = ctx.mesh.run_command(
        ctx.node_id, script, shell="powershell", as_user=False, timeout_seconds=INSTALL_TIMEOUT
    )
    return outcome_of(result)


def _retry_check(db: Session, job: ControlJob, devices: list[Device], user: User, **_: object) -> dict[int, str]:
    """A retry installs the same package again, so only while it is still in the library and turned on."""
    p = job.params or {}
    pkg = db.get(SoftwarePackage, int(p.get("package_id") or 0))
    if pkg is None or pkg.sha256 != p.get("sha256"):
        raise ApiError(409, "package_missing", "This package is no longer in the software library")
    if not pkg.is_active:
        raise ApiError(409, "package_inactive", "This package is turned off, so it can't be installed")
    return {}


register(
    KIND,
    Handler(run=_run, needs_token=True, timeout_seconds=INSTALL_TIMEOUT, extra={"retry": _retry_check}),
)
