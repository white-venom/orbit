#Requires -Version 5.1
<#
.SYNOPSIS
    Orbit's uninstaller (request 147, PC Helper 0.7.4): the Uninstall button of the single "Orbit PC Helper" entry in
    Programs and Features runs this. It removes everything Orbit installed, but only after a reason, the one-time code
    when Orbit asks for one, and a report to Orbit.

.DESCRIPTION
    1. Runs as administrator (asks Windows for it; the name of the person who clicked Uninstall goes along).
    2. Asks for the reason (required, at least 10 characters).
    3. Asks Orbit (POST /api/agent/uninstall/check, with the updater's identity and the pinned Orbit root CA) whether
       an approval is needed. "Allow PC Helper uninstall without approval" off (the default): asks for the one-time
       uninstall code from the PC's page in Orbit and checks it.
    4. Reports "removed by <Windows user> on <PC>: <reason>" (POST /api/agent/uninstall/report). Orbit raises a
       critical alert and shows it on the PC's page. Nothing is removed when Orbit refuses the report.
    5. Removes Orbit: Install-Orbit.ps1 -Uninstall next to this script (the restrictions are undone first; both
       services, the \Orbit\ tasks, the program and data folders, the hosts line, the root CA only if Orbit added it,
       the Programs and Features entries; the hidden Zabbix / MeshCentral entries are shown again before they go).
    Orbit can't be reached: nothing is removed (with -Silent -Force an administrator removes it anyway, unreported).

.PARAMETER Silent
    No windows (scripted removal by an administrator): -Reason is required, -Code when Orbit asks for one.
.PARAMETER Force
    With -Silent only: remove even when Orbit can't be reached or refuses (logged as not reported). For a PC whose
    Orbit server is gone; Orbit then shows "PC Helper missing" for it if the network still sees it.
.PARAMETER ByUser
    Who asked for the removal (set by the first, not elevated run; scripts may set it). Default: the current account.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File "C:\Program Files\Orbit\installer\Uninstall-Orbit.ps1" -Silent -Reason "PC sold to a staff member" -Code K7P-4QX-M2
#>
[CmdletBinding()]
param(
    [switch]$Silent,
    [string]$Reason,
    [string]$Code,
    [string]$ByUser,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2

$script:ReasonMin = 10
$script:DataDir = Join-Path $env:ProgramData 'Orbit'
$script:ProgramDir = Join-Path $env:ProgramFiles 'Orbit'
$script:PowerShellExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$script:LogFile = Join-Path $env:TEMP 'orbit-uninstall.log'

# Exit codes: 0 removed, 1 cancelled, 2 bad arguments, 3 the removal stopped (restrictions could not be undone),
# 4 Orbit can't be reached, 5 not administrator, 6 refused by Orbit (code), 7 removal failed.

$script:HttpSource = @'
using System;
using System.IO;
using System.Net;
using System.Net.Security;
using System.Security.Cryptography.X509Certificates;
namespace OrbitUninstall {
    public class Result { public int Status; public string Body; public string Error; }
    public static class Http {
        public static X509Certificate2 PinnedCa;
        static bool Validate(object s, X509Certificate c, X509Chain chain, SslPolicyErrors e) {
            if (c == null || PinnedCa == null) { return false; }
            if ((e & SslPolicyErrors.RemoteCertificateNameMismatch) != 0) { return false; }
            X509Chain own = new X509Chain();
            own.ChainPolicy.RevocationMode = X509RevocationMode.NoCheck;
            own.ChainPolicy.VerificationFlags = X509VerificationFlags.AllowUnknownCertificateAuthority;
            own.ChainPolicy.ExtraStore.Add(PinnedCa);
            // The server sends its intermediate certificate in the handshake: add what it sent, or the chain can't
            // reach the pinned root (23 Oct 2026, LAB-05: every call failed with "could not establish trust").
            if (chain != null) { foreach (X509ChainElement el in chain.ChainElements) { own.ChainPolicy.ExtraStore.Add(el.Certificate); } }
            own.Build(new X509Certificate2(c));
            int n = own.ChainElements.Count;
            if (n < 2) { return false; }
            return string.Equals(own.ChainElements[n - 1].Certificate.Thumbprint, PinnedCa.Thumbprint, StringComparison.OrdinalIgnoreCase);
        }
        public static Result Post(string url, string auth, byte[] body, int timeoutMs) {
            Result r = new Result();
            try {
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(url);
                req.Method = "POST"; req.Proxy = null; req.AllowAutoRedirect = false; req.KeepAlive = false;
                req.Timeout = timeoutMs; req.ReadWriteTimeout = timeoutMs; req.UserAgent = "OrbitUninstall";
                req.ServerCertificateValidationCallback = Validate;
                req.Headers["Authorization"] = auth;
                req.ContentType = "application/json"; req.ContentLength = body.Length;
                using (Stream s = req.GetRequestStream()) { s.Write(body, 0, body.Length); }
                HttpWebResponse resp;
                try { resp = (HttpWebResponse)req.GetResponse(); }
                catch (WebException we) { resp = we.Response as HttpWebResponse; if (resp == null) { r.Error = we.Status + ": " + we.Message; return r; } }
                using (resp) using (StreamReader sr = new StreamReader(resp.GetResponseStream())) {
                    r.Status = (int)resp.StatusCode; char[] buf = new char[65536]; int k = sr.Read(buf, 0, buf.Length); r.Body = new string(buf, 0, k);
                }
            } catch (Exception ex) { r.Error = ex.GetType().Name + ": " + ex.Message; }
            return r;
        }
    }
}
'@

function Write-UnLog {
    param([string]$Message, [string]$Level = 'INFO')
    $line = '{0} [{1}] {2}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Level, $Message
    Write-Host $line
    try { [IO.File]::AppendAllText($script:LogFile, $line + "`r`n") } catch { }
}

function Test-OrbitUnAdmin {
    $p = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-OrbitUnWho {
    # "<who asked> (admin: <elevated account>)" when they differ; the current account otherwise.
    param([string]$Asked, [string]$Current = [Security.Principal.WindowsIdentity]::GetCurrent().Name)
    $a = ([string]$Asked).Trim()
    if ($a -and $a -ne $Current) { return ('{0} (admin: {1})' -f $a, $Current) }
    return $Current
}

function Test-OrbitUnReason {
    # The reason in one line, or $null when it is too short.
    param([string]$Text)
    $t = (([string]$Text) -replace '\s+', ' ').Trim()
    if ($t.Length -lt $script:ReasonMin) { return $null }
    if ($t.Length -gt 500) { $t = $t.Substring(0, 500) }
    return $t
}

function Read-OrbitUnIdentity {
    # {device_key; dashboard; auth; ca} from installed.json, update-id.txt and the pinned root CA, or $null.
    param([string]$DataDir = $script:DataDir, [string]$ProgramDir = $script:ProgramDir)
    $inst = Join-Path $DataDir 'installed.json'
    $idf = Join-Path $DataDir 'update-id.txt'
    if (-not (Test-Path -LiteralPath $inst) -or -not (Test-Path -LiteralPath $idf)) { return $null }
    $j = [IO.File]::ReadAllText($inst) | ConvertFrom-Json
    $key = if ($j.PSObject.Properties['device_key']) { [string]$j.device_key } else { '' }
    $dash = if ($j.PSObject.Properties['dashboard']) { [string]$j.dashboard } else { '' }
    $id = ([IO.File]::ReadAllText($idf)).Trim()
    if (-not $key -or $dash -notmatch '^https://[A-Za-z0-9.-]+(:\d{1,5})?$' -or $id -notmatch '^[0-9a-f]{64}$') { return $null }
    $version = ''
    $vf = Join-Path $ProgramDir 'version.txt'
    if (Test-Path -LiteralPath $vf) { $version = ([IO.File]::ReadAllText($vf)).Trim() }
    return [pscustomobject]@{ DeviceKey = $key; Dashboard = $dash; Auth = "Orbit-Agent $id"; Ca = (Join-Path $ProgramDir 'orbit-root-ca.crt'); Version = $version }
}

function Invoke-OrbitUnCall {
    # POST to Orbit. Returns @{Status; Json; Error}. The tests replace this function.
    param([Parameter(Mandatory = $true)]$Identity, [Parameter(Mandatory = $true)][string]$Path, [Parameter(Mandatory = $true)][hashtable]$Body)
    if (-not ('OrbitUninstall.Http' -as [type])) { Add-Type -TypeDefinition $script:HttpSource -Language CSharp }
    if (-not (Test-Path -LiteralPath $Identity.Ca)) { return @{ Status = 0; Json = $null; Error = 'no pinned Orbit root CA' } }
    [OrbitUninstall.Http]::PinnedCa = New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList $Identity.Ca
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $bytes = (New-Object Text.UTF8Encoding($false)).GetBytes((ConvertTo-Json -InputObject $Body -Compress))
    $r = [OrbitUninstall.Http]::Post(($Identity.Dashboard + $Path), $Identity.Auth, $bytes, 20000)
    $json = $null
    if ($r.Body) { try { $json = $r.Body | ConvertFrom-Json } catch { } }
    return @{ Status = $r.Status; Json = $json; Error = $r.Error }
}

function Get-OrbitUnErrorCode {
    param($Result)
    if ($Result.Json -and $Result.Json.PSObject.Properties['code']) { return [string]$Result.Json.code }
    return ''
}

function Show-OrbitUnPrompt {
    # A small window with one text box. Returns the text, or $null for Cancel. The tests replace this function.
    param([string]$Title, [string]$Message, [switch]$Short)
    Add-Type -AssemblyName System.Windows.Forms, System.Drawing
    $f = New-Object Windows.Forms.Form
    $f.Text = $Title; $f.StartPosition = 'CenterScreen'; $f.FormBorderStyle = 'FixedDialog'; $f.MaximizeBox = $false; $f.MinimizeBox = $false
    $f.TopMost = $true; $f.ClientSize = New-Object Drawing.Size(460, $(if ($Short) { 150 } else { 230 }))
    $l = New-Object Windows.Forms.Label
    $l.Text = $Message; $l.SetBounds(12, 10, 436, 60)
    $t = New-Object Windows.Forms.TextBox
    if ($Short) { $t.SetBounds(12, 75, 200, 24); $t.Font = New-Object Drawing.Font('Consolas', 11) }
    else { $t.Multiline = $true; $t.SetBounds(12, 75, 436, 100) }
    $ok = New-Object Windows.Forms.Button
    $ok.Text = 'Continue'; $ok.DialogResult = 'OK'; $ok.SetBounds(282, $f.ClientSize.Height - 38, 80, 28)
    $no = New-Object Windows.Forms.Button
    $no.Text = 'Cancel'; $no.DialogResult = 'Cancel'; $no.SetBounds(368, $f.ClientSize.Height - 38, 80, 28)
    $f.Controls.AddRange(@($l, $t, $ok, $no)); $f.AcceptButton = $(if ($Short) { $ok } else { $null }); $f.CancelButton = $no
    $res = $f.ShowDialog()
    $text = $t.Text
    $f.Dispose()
    if ($res -ne 'OK') { return $null }
    return $text
}

function Show-OrbitUnMessage {
    # The tests replace this function.
    param([string]$Text, [switch]$IsError)
    Add-Type -AssemblyName System.Windows.Forms
    [void][Windows.Forms.MessageBox]::Show($Text, 'Orbit PC Helper', 'OK', $(if ($IsError) { 'Error' } else { 'Information' }))
}

function Invoke-OrbitUnRemoval {
    # The full removal: Install-Orbit.ps1 -Uninstall next to this script, in its own process. Returns its exit code.
    # The tests replace this function.
    $inst = Join-Path $PSScriptRoot 'Install-Orbit.ps1'
    if (-not (Test-Path -LiteralPath $inst)) { Write-UnLog "Install-Orbit.ps1 not found next to the uninstaller ($inst)" 'ERROR'; return 7 }
    Set-Location -LiteralPath $env:TEMP   # never inside the folder that is removed
    $p = Start-Process -FilePath $script:PowerShellExe -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ('"{0}"' -f $inst), '-Uninstall') -Wait -PassThru -WindowStyle Hidden
    return [int]$p.ExitCode
}

function Invoke-OrbitUninstallFlow {
    # The whole flow without the elevation step. Returns the exit code (see the top of this file).
    param([switch]$Silent, [string]$Reason, [string]$Code, [string]$ByUser, [switch]$Force)
    $tell = { param($t, $e) if (-not $Silent) { Show-OrbitUnMessage -Text $t -IsError:$e } ; Write-UnLog $t $(if ($e) { 'ERROR' } else { 'INFO' }) }
    # 1. The reason.
    $why = Test-OrbitUnReason $Reason
    if (-not $why) {
        if ($Silent) { Write-UnLog "-Reason is required (at least $script:ReasonMin characters)" 'ERROR'; return 2 }
        while (-not $why) {
            $in = Show-OrbitUnPrompt -Title 'Remove Orbit PC Helper' -Message "Why is Orbit PC Helper being removed from this PC? (required, at least $script:ReasonMin characters). The office IT team sees your name and this reason."
            if ($null -eq $in) { Write-UnLog 'Cancelled at the reason; nothing removed'; return 1 }
            $why = Test-OrbitUnReason $in
            if (-not $why) { Show-OrbitUnMessage -Text "Please write a reason of at least $script:ReasonMin characters." -IsError }
        }
    }
    $who = Get-OrbitUnWho -Asked $ByUser
    # 2. Ask Orbit.
    $idn = Read-OrbitUnIdentity
    $reach = $false
    $need = $true
    if ($idn) {
        $r = Invoke-OrbitUnCall -Identity $idn -Path '/api/agent/uninstall/check' -Body @{ device_key = $idn.DeviceKey }
        if ($r.Status -eq 200 -and $r.Json) { $reach = $true; $need = [bool]$r.Json.approval_needed }
        else { Write-UnLog "Orbit check failed: HTTP $($r.Status) $($r.Error) $(Get-OrbitUnErrorCode $r)" 'WARN' }
    } else { Write-UnLog 'This PC has no Orbit identity (installed.json / update-id.txt)' 'WARN' }
    if (-not $reach) {
        if ($Silent -and $Force) { Write-UnLog "Orbit can't be reached; -Force: removing without a report (by $who`: $why)" 'WARN'; return (Invoke-OrbitUnRemoval) }
        & $tell "Orbit can't be reached, so PC Helper can't be removed now. Nothing was changed. Try again when the PC is on the office network, or ask IT." $true
        return 4
    }
    # 3. The one-time code.
    $useCode = $null
    if ($need) {
        $tries = 0
        $c = $Code
        while ($true) {
            if (-not $c) {
                if ($Silent) { Write-UnLog 'Orbit needs a one-time uninstall code (-Code), from the PC''s page in Orbit' 'ERROR'; return 6 }
                $c = Show-OrbitUnPrompt -Short -Title 'Uninstall code' -Message 'Removing PC Helper needs approval from IT. Enter the one-time uninstall code from this PC''s page in Orbit (for example K7P-4QX-M2).'
                if ($null -eq $c) { Write-UnLog 'Cancelled at the code; nothing removed'; return 1 }
            }
            $r = Invoke-OrbitUnCall -Identity $idn -Path '/api/agent/uninstall/check' -Body @{ device_key = $idn.DeviceKey; code = ([string]$c).Trim() }
            if ($r.Status -eq 200 -and $r.Json -and $r.Json.code_ok -eq $true) { $useCode = ([string]$c).Trim(); break }
            $tries++
            if ($Silent -or $tries -ge 3) { & $tell 'The uninstall code is not valid for this PC (wrong, already used, or older than 24 hours). Nothing was changed.' $true; return 6 }
            Show-OrbitUnMessage -Text 'This code is not valid for this PC. Check it, or ask IT for a new one.' -IsError
            $c = $null
        }
    }
    # 4. Report first; nothing is removed when Orbit refuses it.
    $body = @{ device_key = $idn.DeviceKey; user = $who; reason = $why; version = $idn.Version }
    if ($useCode) { $body.code = $useCode }
    $r = Invoke-OrbitUnCall -Identity $idn -Path '/api/agent/uninstall/report' -Body $body
    if ($r.Status -ne 200) {
        $code = Get-OrbitUnErrorCode $r
        Write-UnLog "Orbit refused the report: HTTP $($r.Status) $code $($r.Error)" 'WARN'
        if (-not ($Silent -and $Force)) { & $tell "Orbit did not accept the removal ($(if ($code) { $code } else { 'no answer' })). Nothing was changed." $true; return $(if ($r.Status -eq 0) { 4 } else { 6 }) }
    } else { Write-UnLog "Reported to Orbit: removed by $who`: $why" }
    # 5. Remove.
    $rc = Invoke-OrbitUnRemoval
    if ($rc -eq 0) { & $tell 'Orbit PC Helper was removed from this PC.' $false; return 0 }
    if ($rc -eq 3) { & $tell 'The removal stopped: some Orbit restrictions could not be undone, so Orbit stays installed. See C:\ProgramData\Orbit\install.log, or ask IT.' $true; return 3 }
    & $tell "The removal failed (exit $rc). See C:\ProgramData\Orbit\install.log." $true
    return 7
}

# ---------------------------------------------------------------- main
# Dot-sourced (agent\tests\Test-Uninstall.ps1): the functions only.
if ($MyInvocation.InvocationName -eq '.') { return }

if (-not (Test-OrbitUnAdmin)) {
    if ($Silent) { Write-UnLog 'Run Uninstall-Orbit.ps1 as Administrator (or SYSTEM).' 'ERROR'; exit 5 }
    # The Uninstall button: Windows asks for an administrator; the person who clicked goes along as -ByUser.
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $args2 = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden', '-File', ('"{0}"' -f $PSCommandPath), '-ByUser', ('"{0}"' -f ($me -replace '"', '')))
    try { Start-Process -FilePath $script:PowerShellExe -ArgumentList $args2 -Verb RunAs | Out-Null; exit 0 }
    catch { Show-OrbitUnMessage -Text 'Removing Orbit PC Helper needs an administrator of this PC. Nothing was changed.' -IsError; exit 5 }
}
try {
    $rc = Invoke-OrbitUninstallFlow -Silent:$Silent -Reason $Reason -Code $Code -ByUser $ByUser -Force:$Force
    exit $rc
} catch {
    Write-UnLog "FAILED: $($_.Exception.Message)" 'ERROR'
    if (-not $Silent) { try { Show-OrbitUnMessage -Text "The uninstaller failed: $($_.Exception.Message). Nothing more was changed." -IsError } catch { } }
    exit 7
}
