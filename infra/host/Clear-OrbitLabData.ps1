#Requires -Version 5.1
<#
.SYNOPSIS
    Remove Orbit TEST (lab) data through the dashboard API only. A preview unless -Apply is given.

.DESCRIPTION
    Logs in to the dashboard as an admin, reads the lists, and picks only what is clearly lab data:
      - devices named ORBIT-LAB-<letters/digits> or orbit-lab-*, or sitting in the room "Lab (test PCs)" (code LAB);
        they are retired (the API has no hard delete, so the rows stay as "retired");
      - unknown devices found by the network scan (discovered_by scan) with an IP in a lab network;
      - install codes whose label starts with "Ops test lab PCs" (revoked; the API has no delete);
      - the software package "7-Zip" whose notes contain "Lab test package";
      - networks 10.0.2.0/24, 10.0.3.0/24 and 10.77.*.0/24 (never one that comes from a firewall);
      - the room "Lab (test PCs)", only when no non-retired device is left in it.
    Everything else is never touched.

    Kept on purpose: the audit log, and the jobs, screenshots and events of the lab devices (the API has no delete
    for them; they stay with the retired device rows).

    Default mode only lists what would be removed and changes nothing. With -Apply the same list is shown, then you
    must type CLEAN LAB. Only the dashboard API is used (login, step-up when asked, the delete/revoke routes).
    Nothing is called on logout, so other admin sessions stay signed in.

    The password is read with Read-Host -AsSecureString, or from a DPAPI file (-PasswordFile, the same kind of file
    the other infra\host scripts use: ConvertFrom-SecureString output, made by the same Windows user).
    The dashboard's certificate is checked against the pinned Orbit root CA (-CaPath, default the agent installer's
    orbit-root-ca.crt): the chain must end in that CA and the host name must match, or the script stops before the
    password is sent. Use the dashboard's name (for example https://orbit:8443) in -BaseUrl if the IP does not match.

.EXAMPLE
    .\infra\host\Clear-OrbitLabData.ps1
    (preview: lists what would be removed)
.EXAMPLE
    .\infra\host\Clear-OrbitLabData.ps1 -Apply -LogBoard
#>
[CmdletBinding()]
param(
    [string]$BaseUrl = 'https://192.168.5.67:8443',
    [string]$User = 'admin',
    [string]$PasswordFile,
    [string]$CaPath = 'C:\Users\SUJEET\Downloads\Orbit\agent\installer\bin\orbit-root-ca.crt',
    [switch]$Apply,
    [switch]$LogBoard
)
$ErrorActionPreference = 'Stop'
$Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)

$ConfirmWord = 'CLEAN LAB'
$LabRoomName = 'Lab (test PCs)'
$LabRoomCode = 'LAB'
$LabCodeLabel = 'Ops test lab PCs'
$LabPackageName = '7-Zip'
$LabPackageNote = 'Lab test package'

# ---------------------------------------------------------------------------------------------------------------
# Selection logic (pure functions: they take the API data as objects and return the plan; no network).
# ---------------------------------------------------------------------------------------------------------------

function Test-OrbitLabHostname([string]$Hostname) {
    if (-not $Hostname) { return $false }
    return ($Hostname -cmatch '^ORBIT-LAB-[0-9A-Z]+$') -or ($Hostname -cmatch '^orbit-lab-')
}

function Test-OrbitLabCidr([string]$Cidr) {
    if (-not $Cidr) { return $false }
    $c = $Cidr.Trim()
    return ($c -ceq '10.0.2.0/24') -or ($c -ceq '10.0.3.0/24') -or ($c -match '^10\.77\.(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.0/24$')
}

function Test-OrbitLabIp([string]$Ip) {
    if (-not $Ip) { return $false }
    return ($Ip.Trim() -match '^(10\.0\.2|10\.0\.3|10\.77\.(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d))\.(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)$')
}

function Test-OrbitLabRoom($Room) {
    return $null -ne $Room -and ([string]$Room.name -ceq $LabRoomName) -and ([string]$Room.code -ceq $LabRoomCode)
}

function Test-OrbitLabCode($Code) {
    return $null -ne $Code -and ([string]$Code.label).StartsWith($LabCodeLabel, [StringComparison]::Ordinal)
}

function Test-OrbitLabPackage($Pkg) {
    return $null -ne $Pkg -and ([string]$Pkg.name -ceq $LabPackageName) -and ([string]$Pkg.notes).Contains($LabPackageNote)
}

# Why a device counts as lab data, or $null when it does not.
function Get-OrbitLabDeviceReason($Device, $LabRoomIds) {
    if (Test-OrbitLabHostname $Device.hostname) { return 'lab host name' }
    if ($null -ne $Device.room_id -and @($LabRoomIds) -contains [int]$Device.room_id) { return 'in the room Lab (test PCs)' }
    if ($Device.discovered_by -ceq 'scan' -and (Test-OrbitLabIp $Device.primary_ip)) {
        return 'unknown / scan device in a lab network'
    }
    return $null
}

# $Devices: approved + pending device summaries. $Rooms: flat room list (id, name, code). $Codes, $Packages, $Networks:
# the items of the matching list routes. Returns the removal plan.
function Get-OrbitLabPlan($Devices, $Rooms, $Codes, $Packages, $Networks) {
    $plan = [pscustomobject]@{
        Devices = New-Object System.Collections.ArrayList
        Codes = New-Object System.Collections.ArrayList
        Packages = New-Object System.Collections.ArrayList
        Networks = New-Object System.Collections.ArrayList
        Rooms = New-Object System.Collections.ArrayList
        Refused = New-Object System.Collections.ArrayList
        Links = New-Object System.Collections.ArrayList
        Kept = New-Object System.Collections.ArrayList
    }
    $labRooms = @($Rooms | Where-Object { Test-OrbitLabRoom $_ })
    $labRoomIds = @($labRooms | ForEach-Object { [int]$_.id })

    foreach ($d in @($Devices)) {
        if ($d.state -eq 'retired') { continue }
        $why = Get-OrbitLabDeviceReason $d $labRoomIds
        if ($why) {
            [void]$plan.Devices.Add([pscustomobject]@{ Id = [int]$d.id; Hostname = [string]$d.hostname; Ip = [string]$d.primary_ip; State = [string]$d.state; Why = $why })
        }
    }
    foreach ($c in @($Codes)) {
        if (-not (Test-OrbitLabCode $c)) { continue }
        if ($c.revoked) {
            [void]$plan.Kept.Add("Install code #$($c.id) '$($c.label)': already revoked (the API has no delete)")
        }
        else {
            [void]$plan.Codes.Add([pscustomobject]@{ Id = [int]$c.id; Label = [string]$c.label })
        }
    }
    foreach ($p in @($Packages)) {
        if (Test-OrbitLabPackage $p) {
            [void]$plan.Packages.Add([pscustomobject]@{ Id = [int]$p.id; Name = [string]$p.name; Version = [string]$p.version })
        }
        elseif ([string]$p.name -ceq $LabPackageName) {
            [void]$plan.Refused.Add([pscustomobject]@{ Kind = 'package'; Id = [int]$p.id; Name = "$($p.name) $($p.version)"; Reason = "its notes do not contain '$LabPackageNote', so it is not the lab package" })
        }
    }
    foreach ($n in @($Networks)) {
        if (-not (Test-OrbitLabCidr $n.cidr)) { continue }
        if ($n.source -eq 'firewall') {
            [void]$plan.Refused.Add([pscustomobject]@{ Kind = 'network'; Id = [int]$n.id; Name = [string]$n.cidr; Reason = 'it comes from a firewall; Orbit cannot remove it' })
        }
        else {
            [void]$plan.Networks.Add([pscustomobject]@{ Id = [int]$n.id; Cidr = [string]$n.cidr; Devices = [int]$n.devices_total })
        }
    }
    $planIds = @($plan.Devices | ForEach-Object { $_.Id })
    foreach ($r in $labRooms) {
        $left = @(@($Devices) | Where-Object { $_.state -ne 'retired' -and $null -ne $_.room_id -and [int]$_.room_id -eq [int]$r.id -and $planIds -notcontains [int]$_.id })
        if ($left.Count -gt 0) {
            [void]$plan.Refused.Add([pscustomobject]@{ Kind = 'room'; Id = [int]$r.id; Name = [string]$r.name; Reason = "$($left.Count) non-lab device(s) are still in it" })
        }
        else {
            [void]$plan.Rooms.Add([pscustomobject]@{ Id = [int]$r.id; Name = [string]$r.name; Code = [string]$r.code })
            # What deleting the room clears (tree.py delete_room): serves_room_id of servers, room_id of networks, room of install codes.
            foreach ($d in @(@($Devices) | Where-Object { $_.state -ne 'retired' -and $null -ne $_.serves_room_id -and [int]$_.serves_room_id -eq [int]$r.id })) {
                [void]$plan.Links.Add("Server #$($d.id) $($d.hostname): its default room (serves room) '$($r.name)' is cleared")
            }
            foreach ($n in @(@($Networks) | Where-Object { $null -ne $_.room_id -and [int]$_.room_id -eq [int]$r.id })) {
                [void]$plan.Links.Add("Network #$($n.id) $($n.cidr): its room is cleared (the network stays unless it is a lab network)")
            }
            foreach ($c in @(@($Codes) | Where-Object { $null -ne $_.room_id -and [int]$_.room_id -eq [int]$r.id -and -not (Test-OrbitLabCode $_) })) {
                [void]$plan.Links.Add("Install code #$($c.id) '$($c.label)': its preselected room is cleared")
            }
            [void]$plan.Links.Add('Retired devices still pointing at the room (not listed by the API) lose their room too')
        }
    }
    if ($plan.Devices.Count -gt 0) {
        [void]$plan.Kept.Add("Jobs, screenshots and events of the $($plan.Devices.Count) lab device(s): kept (no API to delete them)")
        [void]$plan.Kept.Add('Audit log: kept on purpose')
    }
    return $plan
}

function Get-OrbitLabPlanCount($Plan) {
    return $Plan.Devices.Count + $Plan.Codes.Count + $Plan.Packages.Count + $Plan.Networks.Count + $Plan.Rooms.Count
}

function Write-OrbitLabPlan($Plan) {
    $groups = @(
        @{ Title = 'Devices (retired)'; Items = $Plan.Devices; Text = { param($i) "#$($i.Id)  $($i.Hostname)  $($i.Ip)  [$($i.State)]  - $($i.Why)" } },
        @{ Title = 'Install codes (revoked)'; Items = $Plan.Codes; Text = { param($i) "#$($i.Id)  $($i.Label)" } },
        @{ Title = "Software packages (deleted only because the notes contain '$LabPackageNote'; a 7-Zip without that note is kept)"; Items = $Plan.Packages; Text = { param($i) "#$($i.Id)  $($i.Name) $($i.Version)" } },
        @{ Title = 'Networks (deleted)'; Items = $Plan.Networks; Text = { param($i) "#$($i.Id)  $($i.Cidr)  ($($i.Devices) device(s) counted)" } },
        @{ Title = 'Rooms (deleted)'; Items = $Plan.Rooms; Text = { param($i) "#$($i.Id)  $($i.Name) [$($i.Code)]" } }
    )
    foreach ($g in $groups) {
        Write-Host ("{0}: {1}" -f $g.Title, @($g.Items).Count) -ForegroundColor Cyan
        foreach ($i in @($g.Items)) { Write-Host ('  ' + (& $g.Text $i)) }
    }
    if ($Plan.Links.Count -gt 0) {
        Write-Host 'Links cleared by deleting the lab room:' -ForegroundColor Yellow
        foreach ($l in $Plan.Links) { Write-Host "  $l" }
    }
    if ($Plan.Refused.Count -gt 0) {
        Write-Host "Refused: $($Plan.Refused.Count)" -ForegroundColor Yellow
        foreach ($i in $Plan.Refused) { Write-Host "  $($i.Kind) #$($i.Id) $($i.Name): $($i.Reason)" -ForegroundColor Yellow }
    }
    if ($Plan.Kept.Count -gt 0) {
        Write-Host 'Kept:' -ForegroundColor Cyan
        foreach ($k in $Plan.Kept) { Write-Host "  $k" }
    }
}

# True only for the exact word (case-sensitive, no spaces around it).
function Test-OrbitLabConfirmation([string]$Typed) {
    return $Typed -ceq $ConfirmWord
}

# Removes what the plan lists, one call each, through $Call (a scriptblock taking Method and Path and returning an
# object with Status and Raw). Refuses without the exact typed word. Every item is checked again before its call.
# Returns the result rows (Kind, Id, Name, Ok, Note).
function Invoke-OrbitLabRemoval($Plan, [string]$Typed, [scriptblock]$Call) {
    if (-not (Test-OrbitLabConfirmation $Typed)) { throw "Not confirmed: type $ConfirmWord exactly. Nothing was removed." }
    $rows = New-Object System.Collections.ArrayList
    $do = {
        param($Kind, $Id, $Name, $Method, $Path)
        $r = & $Call $Method $Path
        $ok = ($r.Status -ge 200 -and $r.Status -lt 300)
        $note = if ($ok) { 'done' } else { "HTTP $($r.Status) $($r.Raw)" }
        [void]$rows.Add([pscustomobject]@{ Kind = $Kind; Id = $Id; Name = $Name; Ok = $ok; Note = $note })
    }
    foreach ($i in $Plan.Devices) {
        if (-not (Test-OrbitLabHostname $i.Hostname) -and $i.Why -notlike 'in the room*' -and $i.Why -notlike 'unknown*') { continue }
        & $do 'device' $i.Id $i.Hostname 'DELETE' "/api/devices/$($i.Id)"
    }
    foreach ($i in $Plan.Codes) {
        if (-not $i.Label.StartsWith($LabCodeLabel, [StringComparison]::Ordinal)) { continue }
        & $do 'install code' $i.Id $i.Label 'POST' "/api/install-codes/$($i.Id)/revoke"
    }
    foreach ($i in $Plan.Packages) {
        if ($i.Name -cne $LabPackageName) { continue }
        & $do 'package' $i.Id "$($i.Name) $($i.Version)" 'DELETE' "/api/software/$($i.Id)"
    }
    foreach ($i in $Plan.Networks) {
        if (-not (Test-OrbitLabCidr $i.Cidr)) { continue }
        & $do 'network' $i.Id $i.Cidr 'DELETE' "/api/networks/$($i.Id)"
    }
    foreach ($i in $Plan.Rooms) {
        if ($i.Name -cne $LabRoomName -or $i.Code -cne $LabRoomCode) { continue }
        & $do 'room' $i.Id $i.Name 'DELETE' "/api/rooms/$($i.Id)"
    }
    return $rows
}

# Adds one log line under "## Log" after the table header (| When | ... then |---|). Returns the new text, or $null
# when the header is not found. Everything else is kept exactly as it was.
function Add-OrbitLabLogLine([string]$Text, [string]$Line) {
    $nl = if ($Text.Contains("`r`n")) { "`r`n" } else { "`n" }
    $lines = [System.Collections.ArrayList]@($Text -split "`r?`n", -1)
    $h = -1
    for ($k = 0; $k -lt $lines.Count; $k++) { if ($lines[$k] -match '^## Log') { $h = $k; break } }
    if ($h -lt 0) { return $null }
    for ($k = $h + 1; $k -lt [Math]::Min($lines.Count, $h + 6); $k++) {
        if ($lines[$k] -match '^\|[-| ]+\|\s*$') {
            $lines.Insert($k + 1, $Line)
            return ($lines -join $nl)
        }
    }
    return $null
}

# ---------------------------------------------------------------------------------------------------------------
# API access (HttpWebRequest: the certificate is pinned to the Orbit root CA for each request, no global setting).
# ---------------------------------------------------------------------------------------------------------------

function New-OrbitLabSession {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $s = [pscustomobject]@{ Base = $BaseUrl.TrimEnd('/'); Cookies = New-Object System.Net.CookieContainer; Trust = $null; Password = $null }
    if ($s.Base -notmatch '^https://') { throw 'BaseUrl must be https://. The password is never sent over plain HTTP.' }
    if (-not (Test-Path -LiteralPath $CaPath)) { throw "Orbit root CA not found: $CaPath (use -CaPath)." }
    if (-not ('OrbitLabTrust' -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.Net.Security;
using System.Security.Cryptography.X509Certificates;
public static class OrbitLabTrust {
    public static X509Certificate2 PinnedCa;
    // Accepts only a certificate for the requested host name whose chain ends in the pinned Orbit root CA.
    public static bool Accept(object sender, X509Certificate cert, X509Chain chain, SslPolicyErrors errors) {
        if (cert == null || PinnedCa == null) return false;
        if ((errors & SslPolicyErrors.RemoteCertificateNotAvailable) != 0) return false;
        if ((errors & SslPolicyErrors.RemoteCertificateNameMismatch) != 0) return false;
        using (X509Chain own = new X509Chain()) {
            own.ChainPolicy.RevocationMode = X509RevocationMode.NoCheck;
            own.ChainPolicy.VerificationFlags = X509VerificationFlags.AllowUnknownCertificateAuthority;
            own.ChainPolicy.ExtraStore.Add(PinnedCa);
            if (chain != null) { foreach (X509ChainElement e in chain.ChainElements) own.ChainPolicy.ExtraStore.Add(e.Certificate); }
            own.Build(new X509Certificate2(cert));
            foreach (X509ChainStatus st in own.ChainStatus) {
                if (st.Status != X509ChainStatusFlags.NoError && st.Status != X509ChainStatusFlags.UntrustedRoot) return false;
            }
            int n = own.ChainElements.Count;
            if (n < 2) return false;
            return string.Equals(own.ChainElements[n - 1].Certificate.Thumbprint, PinnedCa.Thumbprint, StringComparison.OrdinalIgnoreCase);
        }
    }
}
'@
    }
    [OrbitLabTrust]::PinnedCa = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2($CaPath)
    $s.Trust = [Delegate]::CreateDelegate([System.Net.Security.RemoteCertificateValidationCallback], [OrbitLabTrust].GetMethod('Accept'))
    return $s
}

# One request. Never throws for an HTTP error: returns Status (0 = no answer), Raw (body text) and Json (parsed or null).
function Invoke-OrbitLabApi($Session, [string]$Method, [string]$Path, $Body) {
    $req = [System.Net.HttpWebRequest][System.Net.WebRequest]::Create($Session.Base + $Path)
    $req.Method = $Method
    $req.CookieContainer = $Session.Cookies
    $req.Accept = 'application/json'
    $req.Timeout = 60000
    $req.Headers.Add('Origin', $Session.Base)
    if ($Session.Trust) { $req.ServerCertificateValidationCallback = $Session.Trust }
    if ($null -ne $Body -or $Method -eq 'POST') {
        $req.ContentType = 'application/json'
        $bytes = [Text.Encoding]::UTF8.GetBytes($(if ($null -ne $Body) { $Body | ConvertTo-Json -Compress } else { '{}' }))
        $req.ContentLength = $bytes.Length
        $st = $req.GetRequestStream(); $st.Write($bytes, 0, $bytes.Length); $st.Close()
    }
    $status = 0; $raw = ''
    try {
        $resp = $req.GetResponse()
        $status = [int]$resp.StatusCode
    }
    catch [System.Net.WebException] {
        $resp = $_.Exception.Response
        if ($null -eq $resp) { return [pscustomobject]@{ Status = 0; Raw = $_.Exception.Message; Json = $null } }
        $status = [int]$resp.StatusCode
    }
    try {
        $rd = New-Object System.IO.StreamReader($resp.GetResponseStream())
        $raw = $rd.ReadToEnd(); $rd.Close()
    }
    finally { $resp.Close() }
    $json = $null
    if ($raw) { try { $json = $raw | ConvertFrom-Json } catch { $json = $null } }
    return [pscustomobject]@{ Status = $status; Raw = $raw; Json = $json }
}

function Confirm-OrbitLabStepUp($Session) {
    $r = Invoke-OrbitLabApi $Session 'POST' '/api/auth/step-up' @{ password = $Session.Password }
    if ($r.Status -ne 200) { throw "Step-up failed (HTTP $($r.Status)): $($r.Raw)" }
}

# A write call that redoes the step-up once when the server asks for it.
function Invoke-OrbitLabWrite($Session, [string]$Method, [string]$Path) {
    $r = Invoke-OrbitLabApi $Session $Method $Path $null
    if ($r.Status -eq 403 -and $r.Raw -match 'step_up_required') {
        Confirm-OrbitLabStepUp $Session
        $r = Invoke-OrbitLabApi $Session $Method $Path $null
    }
    return $r
}

function Get-OrbitLabJson($Session, [string]$Path) {
    $r = Invoke-OrbitLabApi $Session 'GET' $Path $null
    if ($r.Status -ne 200) { throw "GET $Path failed (HTTP $($r.Status)): $($r.Raw)" }
    return $r.Json
}

function Get-OrbitLabDevices($Session, [string]$State) {
    $all = New-Object System.Collections.ArrayList
    $offset = 0
    do {
        $page = Get-OrbitLabJson $Session "/api/devices?state=$State&limit=500&offset=$offset"
        foreach ($d in @($page.items)) { [void]$all.Add($d) }
        $offset += 500
    } while ($offset -lt [int]$page.total)
    return , $all
}

# ---------------------------------------------------------------------------------------------------------------
# Main (skipped when the file is dot-sourced, e.g. by the test).
# ---------------------------------------------------------------------------------------------------------------
if ($MyInvocation.InvocationName -eq '.') { return }

$session = New-OrbitLabSession
if ($PasswordFile) {
    $sec = ConvertTo-SecureString -String (Get-Content -LiteralPath $PasswordFile -Raw).Trim()
}
else {
    $sec = Read-Host -Prompt "Password for '$User' on $BaseUrl" -AsSecureString
}
$b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
try { $session.Password = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }

try {
    $login = Invoke-OrbitLabApi $session 'POST' '/api/auth/login' @{ username = $User; password = $session.Password }
    if ($login.Status -ne 200) { throw "Login failed (HTTP $($login.Status)): $($login.Raw)" }
    Write-Host "Signed in as $User on $BaseUrl." -ForegroundColor Green

    $devices = @(Get-OrbitLabDevices $session 'approved') + @(Get-OrbitLabDevices $session 'pending')
    $rooms = @((Get-OrbitLabJson $session '/api/tree') | ForEach-Object { $_.rooms })
    $codes = (Get-OrbitLabJson $session '/api/install-codes').items
    $packages = (Get-OrbitLabJson $session '/api/software').items
    $networks = (Get-OrbitLabJson $session '/api/networks').items

    $plan = Get-OrbitLabPlan $devices $rooms $codes $packages $networks
    Write-Host ''
    Write-OrbitLabPlan $plan
    Write-Host ''
    $total = Get-OrbitLabPlanCount $plan

    if (-not $Apply) {
        Write-Host "Preview only: nothing changed. $total item(s) would be removed. Add -Apply to remove them." -ForegroundColor Yellow
        return
    }
    if ($total -eq 0) { Write-Host 'Nothing to remove.' -ForegroundColor Green; return }

    $typed = Read-Host -Prompt "Type $ConfirmWord to remove the $total item(s) above"
    if (-not (Test-OrbitLabConfirmation $typed)) { throw "Not confirmed: type $ConfirmWord exactly. Nothing was removed." }

    $call = { param($Method, $Path) Invoke-OrbitLabWrite $session $Method $Path }
    $rows = Invoke-OrbitLabRemoval $plan $typed $call
    foreach ($r in $rows) {
        $color = if ($r.Ok) { 'Green' } else { 'Red' }
        Write-Host ("  {0} #{1} {2}: {3}" -f $r.Kind, $r.Id, $r.Name, $r.Note) -ForegroundColor $color
    }

    $okRows = @($rows | Where-Object { $_.Ok })
    $failRows = @($rows | Where-Object { -not $_.Ok })
    $summary = 'Lab clean-up: ' + (@('device', 'install code', 'package', 'network', 'room' | ForEach-Object {
                $k = $_; $n = @($okRows | Where-Object { $_.Kind -eq $k }).Count
                if ($n) { "$n $k$(if ($n -ne 1) { 's' })" }
            }) -join ', ')
    if ($okRows.Count -eq 0) { $summary = 'Lab clean-up: nothing removed' }
    Write-Host ''
    Write-Host "Summary: $($okRows.Count) removed, $($failRows.Count) failed, $($plan.Refused.Count) refused, $($plan.Kept.Count) kept note(s)." -ForegroundColor Cyan
    Write-Host 'Kept on purpose: the audit log; jobs, screenshots and events of the lab devices (no delete API).'

    if ($LogBoard) {
        $path = Join-Path $Repo 'docs\project\COORDINATION.md'
        $line = '| {0} | ops (Clear-OrbitLabData.ps1) | {1} through the dashboard API; {2} failed. |' -f (Get-Date -Format 'yyyy-MM-dd HH:mm'), $summary, $failRows.Count
        $text = [IO.File]::ReadAllText($path)
        $new = Add-OrbitLabLogLine $text $line
        if ($null -eq $new) { Write-Warning 'COORDINATION.md: the Log table was not found; no line added.' }
        else {
            [IO.File]::WriteAllText($path, $new, (New-Object System.Text.UTF8Encoding($false)))
            Write-Host 'Board log line added.' -ForegroundColor Green
        }
    }
    if ($failRows.Count -gt 0) { throw "$($failRows.Count) removal(s) failed. See the red lines above." }
    Write-Host 'Done.' -ForegroundColor Green
}
finally {
    $session.Password = $null   # no logout call on purpose: other admin sessions must stay signed in
}
