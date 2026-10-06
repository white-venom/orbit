"""Screenshots (req 17): one picture per signed-in user session.

Design (option a, chosen because it needs no agent update): the control job's handler runs one SYSTEM script on
the PC through MeshCentral (`run_command`). That script enumerates the Windows sessions (WTSEnumerateSessions),
captures each active session's screen from inside the session (a child started with the session's own user token,
CreateProcessAsUser), downscales it to a JPEG and uploads each picture itself to Orbit with a one-time token
(POST /api/agent/screenshots). The child's script and picture live in a new folder per run and session under
C:\\Windows\\Temp whose ACL (set in the create call) admits SYSTEM, Administrators and that session's user only: the
agent's C:\\ProgramData\\Orbit is admin-only, so a standard user's capture could not use it (no picture at all on PCs
whose user is not an admin). The folder is removed afterwards, without following links or recursing. One picture
per session; a disconnected session has no rendered desktop, so it is
reported as "no picture". The session helper is not involved (its old screenshot TODO is gone).

The handler returns "running"; the PC finishes the job by posting `done=1` once every picture is uploaded (the job
also times out after two minutes). Uploads are validated only by the one-time token, kept a short time
(app_settings "screenshots.keep_days") and pruned on every new upload. The stored width and height are read from the
picture itself (picture_size: the JPEG frame header or the PNG IHDR).

Demo mode has no PC, so the take-screenshot endpoint makes a placeholder picture per session itself (see
`make_demo_screenshots`); the job runner and the real handler are never reached.
"""

# ruff: noqa: E501 - the embedded SYSTEM capture script (PowerShell + C#) keeps its own line lengths.
from __future__ import annotations

import struct
import zlib
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from .app_settings import get_setting
from .jobs import Handler, JobContext, TargetOutcome, finish_target, register
from .models import ControlJob, ControlJobTarget, Device, Screenshot
from .timeutil import utcnow

# One upload is at most this many bytes; the PC keeps JPEGs at quality ~70 and 1600 px wide, so it stays well below.
MAX_IMAGE_BYTES = 2_000_000
# One picture per session, and never more than this many per job (a busy RDP server with many sessions).
MAX_PER_TOKEN = 20
ALLOWED_MIME = {"image/jpeg": "image/jpeg", "image/png": "image/png"}
# The kind that a running screenshot job's one-time token is valid for.
KIND = "screenshot"
# How long the PC may take to enumerate sessions, capture and upload.
TIMEOUT_SECONDS = 120


# ---- the SYSTEM capture script (sent to the PC through MeshCentral) --------------------------------------------

# Placeholders (never user input): the base URL is settings.public_url, the token is a random one-time secret.
_CAPTURE_SCRIPT = r"""
#Requires -Version 5.1
# Orbit screenshot capture. Runs as SYSTEM through MeshCentral. Takes one downscaled JPEG of every active user
# session and uploads it to Orbit over HTTPS pinned to the Orbit root CA. No agent files are changed.
$ErrorActionPreference = 'Stop'
$Base  = '__ORBIT_BASE__'
$Token = '__ORBIT_TOKEN__'
$ProgramDir = Join-Path $env:ProgramFiles 'Orbit'
$CaPath = Join-Path $ProgramDir 'orbit-root-ca.crt'
$MaxWidth = 1600
$Quality  = 70

$src = @'
using System;
using System.IO;
using System.Net;
using System.Net.Security;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Cryptography.X509Certificates;
using System.Security.Principal;
using System.Text;

namespace OrbitShot {
  public static class Native {
    [DllImport("kernel32.dll", SetLastError=true, CharSet=CharSet.Unicode)]
    public static extern bool CreateDirectory(string path, ref SECURITY_ATTRIBUTES sa);
    [DllImport("wtsapi32.dll", SetLastError=true)]
    public static extern bool WTSEnumerateSessions(IntPtr h, int reserved, int version, out IntPtr info, out int count);
    [DllImport("wtsapi32.dll")] public static extern void WTSFreeMemory(IntPtr p);
    [DllImport("wtsapi32.dll", SetLastError=true)] public static extern bool WTSQueryUserToken(uint id, out IntPtr token);
    [DllImport("kernel32.dll", SetLastError=true)] public static extern bool CloseHandle(IntPtr h);
    [DllImport("kernel32.dll", SetLastError=true)] public static extern uint WaitForSingleObject(IntPtr h, uint ms);
    [DllImport("kernel32.dll", SetLastError=true)] public static extern bool GetExitCodeProcess(IntPtr h, out uint code);
    [DllImport("kernel32.dll", SetLastError=true)] public static extern bool TerminateProcess(IntPtr h, uint code);
    [DllImport("userenv.dll", SetLastError=true)] public static extern bool CreateEnvironmentBlock(out IntPtr env, IntPtr token, bool inherit);
    [DllImport("userenv.dll", SetLastError=true)] public static extern bool DestroyEnvironmentBlock(IntPtr env);
    [DllImport("advapi32.dll", SetLastError=true, CharSet=CharSet.Unicode)]
    public static extern bool CreateProcessAsUser(IntPtr token, string app, string cmd, IntPtr pa, IntPtr ta,
      bool inherit, uint flags, IntPtr env, string dir, ref STARTUPINFO si, out PROCESS_INFORMATION pi);

    [StructLayout(LayoutKind.Sequential)]
    public struct WTS_SESSION_INFO { public uint SessionId; public IntPtr pWinStationName; public int State; }
    [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)]
    public struct STARTUPINFO { public int cb; public string res1; public string desktop; public string title;
      public int x, y, xs, ys, xcc, ycc, fill, flags; public short show, res2; public IntPtr res3, si, so, se; }
    [StructLayout(LayoutKind.Sequential)]
    public struct PROCESS_INFORMATION { public IntPtr hProcess, hThread; public int pid, tid; }
    [StructLayout(LayoutKind.Sequential)]
    public struct SECURITY_ATTRIBUTES { public int nLength; public IntPtr lpSecurityDescriptor; public int bInheritHandle; }

    public const uint CREATE_UNICODE_ENVIRONMENT = 0x400;
    public const uint CREATE_NO_WINDOW = 0x08000000;
    public const int WTSActive = 0;
    public const int WTSDisconnected = 4;

    // The SID of the user signed in to session `id`, read from that session's own token; null when there is none.
    public static string SessionUserSid(uint id) {
      IntPtr token; if (!WTSQueryUserToken(id, out token)) return null;
      try { using (WindowsIdentity wi = new WindowsIdentity(token)) { return wi.User == null ? null : wi.User.Value; } }
      finally { CloseHandle(token); }
    }

    // Creates a NEW folder with its ACL set in the create call itself (no moment with inherited rights, nothing
    // inherited from the parent): SYSTEM and Administrators full control; the one user `userSid` may list the folder
    // and add files to it, but not delete, rename or re-point it (no folders or links of their own), and may change
    // the files in it. Returns 0, or the Win32 error: 183 when the path already exists, so a folder, file or link
    // someone made first is never used.
    public static int CreatePrivateDir(string path, string userSid) {
      string sid = new SecurityIdentifier(userSid).Value;
      string sddl = "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;;0x1200ab;;;" + sid + ")(A;OIIO;0x1301bf;;;" + sid + ")";
      RawSecurityDescriptor sd = new RawSecurityDescriptor(sddl);
      byte[] bin = new byte[sd.BinaryLength]; sd.GetBinaryForm(bin, 0);
      GCHandle pin = GCHandle.Alloc(bin, GCHandleType.Pinned);
      try {
        SECURITY_ATTRIBUTES sa = new SECURITY_ATTRIBUTES();
        sa.nLength = Marshal.SizeOf(typeof(SECURITY_ATTRIBUTES)); sa.lpSecurityDescriptor = pin.AddrOfPinnedObject();
        return CreateDirectory(path, ref sa) ? 0 : Marshal.GetLastWin32Error();
      } finally { pin.Free(); }
    }

    // Runs a command line as the user of session `id`, in that session's own desktop (working folder `dir`), and
    // waits for it.
    public static int RunInSession(uint id, string cmd, string dir, int waitMs) {
      IntPtr token; if (!WTSQueryUserToken(id, out token)) return -100;
      IntPtr env = IntPtr.Zero;
      try {
        CreateEnvironmentBlock(out env, token, false);
        STARTUPINFO si = new STARTUPINFO(); si.cb = Marshal.SizeOf(si); si.desktop = "winsta0\\default";
        PROCESS_INFORMATION pi;
        bool ok = CreateProcessAsUser(token, null, cmd, IntPtr.Zero, IntPtr.Zero, false,
          CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW, env, dir, ref si, out pi);
        if (!ok) return -Marshal.GetLastWin32Error();
        // Wait on the process handle itself: a Process object from GetProcessById can't read the exit code of a
        // process it didn't start ("Process was not started by this object"), so every picture counted as failed.
        CloseHandle(pi.hThread);
        if (WaitForSingleObject(pi.hProcess, (uint)waitMs) != 0) { TerminateProcess(pi.hProcess, 1); CloseHandle(pi.hProcess); return -200; }
        uint code; bool got = GetExitCodeProcess(pi.hProcess, out code); CloseHandle(pi.hProcess);
        return got ? (int)code : -300;
      } finally { if (env != IntPtr.Zero) DestroyEnvironmentBlock(env); CloseHandle(token); }
    }
  }

  public class Session { public uint Id; public int State; public string WinStation; }

  public static class Wts {
    public static Session[] List() {
      IntPtr info; int count; System.Collections.Generic.List<Session> outp = new System.Collections.Generic.List<Session>();
      if (!Native.WTSEnumerateSessions(IntPtr.Zero, 0, 1, out info, out count)) return outp.ToArray();
      try {
        int size = Marshal.SizeOf(typeof(Native.WTS_SESSION_INFO)); IntPtr cur = info;
        for (int i = 0; i < count; i++) {
          Native.WTS_SESSION_INFO s = (Native.WTS_SESSION_INFO)Marshal.PtrToStructure(cur, typeof(Native.WTS_SESSION_INFO));
          string name = s.pWinStationName != IntPtr.Zero ? Marshal.PtrToStringAnsi(s.pWinStationName) : "";
          outp.Add(new Session { Id = s.SessionId, State = s.State, WinStation = name });
          cur = (IntPtr)((long)cur + size);
        }
      } finally { Native.WTSFreeMemory(info); }
      return outp.ToArray();
    }
  }

  public static class Http {
    public static X509Certificate2 PinnedCa;
    public static bool Validate(object s, X509Certificate c, X509Chain ch, SslPolicyErrors e) {
      if (c == null || PinnedCa == null) return false;
      if ((e & SslPolicyErrors.RemoteCertificateNameMismatch) != 0) return false;
      using (X509Chain own = new X509Chain()) {
        own.ChainPolicy.RevocationMode = X509RevocationMode.NoCheck;
        own.ChainPolicy.VerificationFlags = X509VerificationFlags.AllowUnknownCertificateAuthority;
        own.ChainPolicy.ExtraStore.Add(PinnedCa);
        if (ch != null) foreach (X509ChainElement el in ch.ChainElements) own.ChainPolicy.ExtraStore.Add(el.Certificate);
        own.Build(new X509Certificate2(c));
        foreach (X509ChainStatus st in own.ChainStatus)
          if (st.Status != X509ChainStatusFlags.NoError && st.Status != X509ChainStatusFlags.UntrustedRoot) return false;
        int n = own.ChainElements.Count; if (n < 2) return false;
        return string.Equals(own.ChainElements[n-1].Certificate.Thumbprint, PinnedCa.Thumbprint, StringComparison.OrdinalIgnoreCase);
      }
    }
    // POST bytes (image) or an empty body; returns the HTTP status, or 0 on a transport error.
    public static int Post(string url, byte[] body, string contentType, int timeoutMs) {
      try {
        HttpWebRequest r = (HttpWebRequest)WebRequest.Create(url);
        r.Method = "POST"; r.Proxy = null; r.AllowAutoRedirect = false; r.KeepAlive = false;
        r.Timeout = timeoutMs; r.ReadWriteTimeout = timeoutMs; r.UserAgent = "OrbitScreenshot";
        r.ServerCertificateValidationCallback = Validate;
        byte[] b = body == null ? new byte[0] : body;
        if (b.Length > 0) { r.ContentType = contentType; }
        r.ContentLength = b.Length;
        using (Stream s = r.GetRequestStream()) { s.Write(b, 0, b.Length); }
        using (HttpWebResponse resp = (HttpWebResponse)r.GetResponse()) { return (int)resp.StatusCode; }
      } catch (WebException we) {
        HttpWebResponse resp = we.Response as HttpWebResponse; return resp != null ? (int)resp.StatusCode : 0;
      } catch { return 0; }
    }
  }
}
'@

Add-Type -TypeDefinition $src -Language CSharp -ReferencedAssemblies System.dll
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
[OrbitShot.Http]::PinnedCa = New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList $CaPath

function Send-Meta {
    param([int]$Session, [string]$User, [string]$Status)
    $u = '{0}/api/agent/screenshots?token={1}&session={2}&user={3}&status={4}' -f $Base,
        [uri]::EscapeDataString($Token), $Session, [uri]::EscapeDataString($User), [uri]::EscapeDataString($Status)
    [void][OrbitShot.Http]::Post($u, $null, 'application/octet-stream', 15000)
}

# Every session's capture gets its own new folder, made for this run only and OUTSIDE C:\ProgramData\Orbit (that one
# is SYSTEM + Administrators only, so a standard user's capture could neither read its script nor save the picture
# there: "no picture" on every PC whose user is not an admin). The folder's ACL is set in the create call: SYSTEM,
# Administrators and that session's user, nothing inherited. C:\ProgramData\Orbit itself is never opened to users.
$TempRoot = Join-Path $env:SystemRoot 'Temp'

function New-ShotDir {
    param([Parameter(Mandatory = $true)][string]$UserSid)
    $path = Join-Path $TempRoot ('OrbitShot-' + [guid]::NewGuid().ToString('N'))
    $err = [OrbitShot.Native]::CreatePrivateDir($path, $UserSid)
    if ($err -ne 0) { throw ('could not create {0} (error {1})' -f $path, $err) }
    return $path
}

function Remove-ShotDir {
    # Removes only the folder this run made: its own entries (files; a link is removed as a link) and then the folder,
    # never walking into anything below it and never following a link. The session's user can add files but no
    # folders, so nothing deeper can exist.
    param([string]$Path)
    if (-not $Path) { return }
    $di = New-Object IO.DirectoryInfo($Path)
    if (-not $di.Exists) { return }
    foreach ($e in @($di.GetFileSystemInfos())) {
        try { if ($e -is [IO.DirectoryInfo]) { [IO.Directory]::Delete($e.FullName, $false) } else { [IO.File]::Delete($e.FullName) } } catch {}
    }
    try { [IO.Directory]::Delete($di.FullName, $false) } catch {}
}

# The child capture: runs inside each user session, saves one downscaled JPEG of the virtual screen.
# Exit 3/4: no screen to capture (lock screen, secure desktop); 5: the picture could not be saved.
$child = @'
$ErrorActionPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Drawing, System.Windows.Forms
$out = $args[0]; $maxW = [int]$args[1]; $q = [int]$args[2]
$b = [Windows.Forms.SystemInformation]::VirtualScreen
if ($b.Width -le 0 -or $b.Height -le 0) { exit 3 }
$bmp = New-Object Drawing.Bitmap $b.Width, $b.Height
$g = [Drawing.Graphics]::FromImage($bmp)
try { $g.CopyFromScreen($b.X, $b.Y, 0, 0, $bmp.Size) } catch { exit 4 } finally { $g.Dispose() }
$img = $bmp
if ($b.Width -gt $maxW) {
    $h = [int]($b.Height * $maxW / $b.Width)
    $small = New-Object Drawing.Bitmap $maxW, $h
    $gg = [Drawing.Graphics]::FromImage($small)
    $gg.InterpolationMode = 'HighQualityBicubic'; $gg.DrawImage($bmp, 0, 0, $maxW, $h); $gg.Dispose()
    $img = $small; $bmp.Dispose()
}
$enc = [Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object { $_.MimeType -eq 'image/jpeg' } | Select-Object -First 1
$ps = New-Object Drawing.Imaging.EncoderParameters 1
$ps.Param[0] = New-Object Drawing.Imaging.EncoderParameter ([Drawing.Imaging.Encoder]::Quality), ([long]$q)
try { $img.Save($out, $enc, $ps) } catch { exit 5 } finally { $img.Dispose() }
if (-not (Test-Path -LiteralPath $out)) { exit 5 }
exit 0
'@

$psExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$sent = 0
$skips = New-Object System.Collections.Generic.List[string]
$signed = 0
foreach ($s in [OrbitShot.Wts]::List()) {
    if ($sent -ge __ORBIT_MAX__) { break }
    if ($s.Id -eq 0) { continue }   # session 0 is the non-interactive services session
    $user = ''
    # The user name for this session (best effort; the server also has it from Zabbix).
    try {
        $ex = (& query user 2>$null) | Where-Object { $_ -match ('\s{0}\s' -f $s.Id) }
        if ($ex) { $user = ($ex.Trim() -split '\s+')[0].TrimStart('>') }
    } catch {}
    # A session with nobody signed in (Listen, Idle, Init, Down, the sign-in screen) is skipped silently.
    $hasUser = [bool]$user
    if (-not $hasUser) { try { $hasUser = [bool][OrbitShot.Native]::SessionUserSid([uint32]$s.Id) } catch {} }
    if (-not $hasUser) { continue }
    $signed++
    if ($s.State -ne [OrbitShot.Native]::WTSActive) {
        # Only a disconnected session (WTSDisconnected, state 4) with a user is worth a note.
        if ($s.State -eq [OrbitShot.Native]::WTSDisconnected) {
            Send-Meta -Session $s.Id -User $user -Status 'disconnected'
            $skips.Add(('session {0}{1}: disconnected, no picture' -f $s.Id, $(if ($user) { ' (' + $user + ')' } else { '' }))); continue
        }
        continue
    }
    # -100: no user token for the session; -400: the private folder or the script could not be made.
    $code = -100; $bytes = $null; $dir = $null
    try {
        $sid = [OrbitShot.Native]::SessionUserSid([uint32]$s.Id)
        if ($sid) {
            $code = -400
            $dir = New-ShotDir -UserSid $sid
            $childFile = Join-Path $dir 'capture.ps1'
            $jpg = Join-Path $dir 'shot.jpg'
            [IO.File]::WriteAllText($childFile, $child, (New-Object Text.UTF8Encoding($false)))
            $cmd = '"{0}" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{1}" "{2}" {3} {4}' -f $psExe, $childFile, $jpg, $MaxWidth, $Quality
            $code = -999
            $code = [OrbitShot.Native]::RunInSession([uint32]$s.Id, $cmd, $dir, 30000)
            if ($code -eq 0) {
                $fi = New-Object IO.FileInfo($jpg)
                if (-not $fi.Exists -or ($fi.Attributes -band [IO.FileAttributes]::ReparsePoint)) { $code = 5 }
                elseif ($fi.Length -gt __ORBIT_MAXBYTES__) { $code = 6 }
                else { $bytes = [IO.File]::ReadAllBytes($jpg) }
            }
        }
    } catch {
    } finally { Remove-ShotDir $dir }
    if ($code -eq 0 -and $null -eq $bytes) { $code = 5 }
    if ($code -ne 0) {
        # The lock-screen note only for a real capture failure; the other causes get their own note.
        if ($code -eq 3 -or $code -eq 4) { $meta = 'no_desktop'; $why = 'could not capture the screen (lock screen or secure desktop)' }
        elseif ($code -eq 5 -or $code -eq -400) { $meta = 'not_saved'; $why = 'the picture could not be saved' }
        elseif ($code -eq 6) { $meta = 'too_large'; $why = 'picture too large' }
        elseif ($code -eq -200) { $meta = 'timeout'; $why = 'the capture took longer than 30 seconds' }
        else { $meta = 'failed'; $why = ('the capture could not run in the session (code {0})' -f $code) }
        Send-Meta -Session $s.Id -User $user -Status $meta
        $skips.Add(('session {0}: {1}' -f $s.Id, $why)); continue
    }
    $u = '{0}/api/agent/screenshots?token={1}&session={2}&user={3}' -f $Base, [uri]::EscapeDataString($Token), $s.Id, [uri]::EscapeDataString($user)
    $st = [OrbitShot.Http]::Post($u, $bytes, 'image/jpeg', 30000)
    if ($st -ge 200 -and $st -lt 300) { $sent++ } else { $skips.Add(('session {0}: upload failed (HTTP {1})' -f $s.Id, $st)) }
}
if ($signed -eq 0) { $skips.Add('nobody is signed in') }
# Tell Orbit the run is finished (skipped sessions travel as repeated skip params, no body).
$done = '{0}/api/agent/screenshots?token={1}&done=1' -f $Base, [uri]::EscapeDataString($Token)
foreach ($k in $skips) { $done += '&skip=' + [uri]::EscapeDataString($k) }
[void][OrbitShot.Http]::Post($done, $null, 'application/octet-stream', 15000)
Write-Output ("Orbit screenshot: {0} picture(s) uploaded, {1} skipped." -f $sent, $skips.Count)
"""


def build_capture_script(public_url: str, token: str) -> str:
    """The SYSTEM PowerShell that captures and uploads one picture per active session."""
    base = public_url.rstrip("/")
    return (
        _CAPTURE_SCRIPT.replace("__ORBIT_BASE__", base)
        .replace("__ORBIT_TOKEN__", token)
        .replace("__ORBIT_MAXBYTES__", str(MAX_IMAGE_BYTES))
        .replace("__ORBIT_MAX__", str(MAX_PER_TOKEN))
    )


# ---- the control-job handler (zabbix mode) --------------------------------------------------------------------


def _run(ctx: JobContext) -> TargetOutcome:
    """Sends the capture script to the PC. The PC uploads the pictures and posts `done=1`, which finishes the
    target from the upload endpoint; if it never does, the runner times the target out after TIMEOUT_SECONDS."""
    if not ctx.token:
        return TargetOutcome("failed", "No one-time token for this screenshot job")
    script = build_capture_script(ctx.settings.public_url, ctx.token)
    result = ctx.mesh.run_command(ctx.node_id, script, shell="powershell", as_user=False, timeout_seconds=90)
    if not result.ok:
        return TargetOutcome("failed", (result.error or "The capture script failed on the PC")[:255])
    # The PC keeps uploading and will post done=1; stay "running" until then (or a timeout).
    return TargetOutcome("running", output=(result.output or "").strip() or None)


register(KIND, Handler(run=_run, needs_online=True, needs_token=True, timeout_seconds=TIMEOUT_SECONDS))


# ---- upload bookkeeping ---------------------------------------------------------------------------------------

# JPEG start-of-frame markers (baseline, progressive, ...): every 0xC0-0xCF except DHT (C4), JPG (C8) and DAC (CC).
_SOF_MARKERS = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
# Markers without a length: TEM, RST0-7, SOI, EOI.
_BARE_MARKERS = frozenset({0x01, *range(0xD0, 0xDA)})
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_MAX_SIDE = 100_000


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    """(width, height) from a JPEG's start-of-frame segment; None when there is none before the image data."""
    if not data.startswith(b"\xff\xd8"):
        return None
    i, n = 2, len(data)
    while i + 4 <= n:
        if data[i] != 0xFF:
            return None  # not at a marker: a broken file
        marker = data[i + 1]
        if marker == 0xFF:  # fill byte before a marker
            i += 1
            continue
        if marker in _BARE_MARKERS:
            i += 2
            continue
        if marker == 0xDA:  # start of scan: the image data follows, no frame header came first
            return None
        length = int.from_bytes(data[i + 2 : i + 4], "big")
        if length < 2:
            return None
        if marker in _SOF_MARKERS:
            if i + 9 > n:
                return None
            height = int.from_bytes(data[i + 5 : i + 7], "big")
            width = int.from_bytes(data[i + 7 : i + 9], "big")
            return width, height
        i += 2 + length
    return None


def picture_size(data: bytes, width: int | None = None, height: int | None = None) -> tuple[int, int]:
    """The picture's real size, read from its bytes (JPEG frame header, PNG IHDR); else the size the PC sent; else
    (0, 0). Lab bug L8: the capture script sends no size, so every picture was stored as 0 x 0."""
    size: tuple[int, int] | None = None
    if data.startswith(_PNG_SIGNATURE) and len(data) >= 24 and data[12:16] == b"IHDR":
        size = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    else:
        size = _jpeg_size(data)
    if size is not None and 0 < size[0] <= _MAX_SIDE and 0 < size[1] <= _MAX_SIDE:
        return size
    w, h = int(width or 0), int(height or 0)
    return (w, h) if w > 0 and h > 0 else (0, 0)


def keep_days(db: Session) -> int:
    try:
        return int(get_setting(db, "screenshots.keep_days"))
    except (TypeError, ValueError):
        return 7


def prune_old(db: Session) -> int:
    """Deletes screenshots older than the keep-days setting. Returns how many were removed."""
    cutoff = utcnow() - timedelta(days=keep_days(db))
    rows = db.scalars(select(Screenshot).where(Screenshot.taken_at < cutoff)).all()
    for r in rows:
        db.delete(r)
    return len(rows)


def count_for_job(db: Session, job_id: int) -> int:
    return len(db.scalars(select(Screenshot.id).where(Screenshot.job_id == job_id)).all())


def has_session_shot(db: Session, job_id: int, session_id: int | None) -> bool:
    if session_id is None:
        return False
    return (
        db.scalar(select(Screenshot.id).where(Screenshot.job_id == job_id, Screenshot.session_id == session_id))
        is not None
    )


# ---- demo (no PC) ---------------------------------------------------------------------------------------------

_BANDS = [(37, 99, 235), (16, 185, 129), (245, 158, 11), (99, 102, 241)]


def make_placeholder_png(width: int = 640, height: int = 400, seed: int = 0) -> bytes:
    """A small, valid PNG built without any image library (demo screenshots have no real PC)."""
    top = _BANDS[seed % len(_BANDS)]
    bottom = (30, 41, 59)
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # filter type 0 for this row
        t = y / max(1, height - 1)
        r = int(top[0] + (bottom[0] - top[0]) * t)
        g = int(top[1] + (bottom[1] - top[1]) * t)
        b = int(top[2] + (bottom[2] - top[2]) * t)
        raw.extend(bytes([r, g, b]) * width)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)  # 8-bit RGB
    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")
    )


def make_demo_screenshots(db: Session, device: Device, job: ControlJob, target: ControlJobTarget, taken_by: str) -> int:
    """Demo mode has no PC: make one placeholder picture per signed-in user (or one for the console), save them and
    finish the job's target. Returns how many pictures were made."""
    now = utcnow()
    # One session for a normal PC, two for an RDP host (a picture per signed-in user), so the demo viewer shows
    # the "one per session" layout. Real RDP servers get one per live session from the PC itself.
    who = device.hardware.get("logged_in_user") if isinstance(device.hardware, dict) else None
    first_user = str(who) if who else "At the machine"
    sessions: list[tuple[int, str]] = [(1, first_user)]
    if device.type in ("rdp_server", "shared_pc"):
        sessions.append((2, "branch-user"))
    width, height = 640, 400
    for i, (sid, user) in enumerate(sessions):
        data = make_placeholder_png(width, height, i)
        db.add(
            Screenshot(
                device_id=device.id,
                job_id=job.id,
                session_id=sid,
                username=user[:128],
                taken_at=now,
                taken_by=taken_by[:64],
                width=width,
                height=height,
                mime="image/png",
                data=data,
                # Set here: the session doesn't autoflush, so a query for the new rows would find none (sizes were 0).
                size_bytes=len(data),
            )
        )
    prune_old(db)
    finish_target(db, target, "ok", output=f"{len(sessions)} picture(s) (demo)")
    return len(sessions)
