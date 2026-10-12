#Requires -Version 5.1
<#
.SYNOPSIS
    Tests the copy-paste report's collector (collectors\clipboard.ps1, Zabbix key orbit.clipboard) and the installer's
    clip folder ACL. No admin needed; nothing on this PC changes (temp folders only, deleted at the end).

.DESCRIPTION
    Plain PowerShell (no Pester). Files are written the way the tray app writes them: one JSON line per record in
    <clip>\<session id>-<user SID>.jsonl, here with this user's own SID (so the owner check passes).
      1. Oldest first over two files, at most -Max per run, the rest next run; a fully read file is truncated, a partly
         read one keeps a bookmark; a half-written last line waits; junk lines are skipped.
      2. Trust: the user comes from the SID in the file name (never the line), a file whose owner is another SID is never
         read, a hard-linked file and a file the tray holds open are skipped (and left as they are).
      3. Only known fields, clipped; the value is the same when nothing is new (Zabbix stores it once an hour); the size
         guard ships fewer records; an empty file of an ended session is deleted after -KeepEmptyDays.
      4. Install-Orbit.ps1's clip folder ACL (on a temp folder): Users may create files and append to their own, not list
         the folder, not read, change or delete a file (CREATOR OWNER + OWNER RIGHTS).

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File agent\tests\Test-Clipboard.ps1
#>
[CmdletBinding()]
param([switch]$Keep)

$ErrorActionPreference = 'Stop'
try { Remove-TypeData -TypeName System.Array -ErrorAction Stop } catch { }
$Agent = Split-Path -Parent $PSScriptRoot
$Collector = Join-Path $Agent 'collectors\clipboard.ps1'
$Ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$Root = Join-Path $env:TEMP ('orbit-clip-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
$Clip = Join-Path $Root 'clip'
$StateFile = Join-Path $Root 'state.json'
New-Item -ItemType Directory -Path $Clip, (Join-Path $Root 'pd') -Force | Out-Null
$script:Results = New-Object System.Collections.Generic.List[object]
$Me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$MyName = ([Security.Principal.WindowsIdentity]::GetCurrent().Name -split '\\')[-1]

function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Test = $Name; Ok = $Ok })
    Write-Host ('{0}  {1}  {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}

function Invoke-Clip([string[]]$Extra = @(), [string]$Dir = $Clip) {
    $env:ORBIT_DATA_DIR = Join-Path $Root 'pd'
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $out = & $Ps -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $Collector -ClipDir $Dir -StateFile $StateFile @Extra 2>&1 } finally { $ErrorActionPreference = $old }
    $std = @($out | Where-Object { $_ -isnot [System.Management.Automation.ErrorRecord] } | ForEach-Object { "$_" }) -join "`n"
    $err = @($out | Where-Object { $_ -is [System.Management.Automation.ErrorRecord] } | ForEach-Object { "$_" }) -join "`n"
    $obj = $null
    try { $obj = $std | ConvertFrom-Json } catch { }
    return [pscustomobject]@{ Code = $LASTEXITCODE; Out = $std; Err = $err; Json = $obj }
}

function Add-Lines([string]$Name, [string[]]$Lines, [switch]$NoNewlineAtEnd) {
    $text = ($Lines -join "`n") + $(if ($NoNewlineAtEnd) { '' } else { "`n" })
    $fs = New-Object IO.FileStream((Join-Path $Clip $Name), [IO.FileMode]::Append, [IO.FileAccess]::Write, [IO.FileShare]::Read)
    try { $b = (New-Object Text.UTF8Encoding($false)).GetBytes($text); $fs.Write($b, 0, $b.Length) } finally { $fs.Dispose() }
}

function Rec([string]$At, [string]$Kind = 'text', [hashtable]$More = @{}) {
    $o = [ordered]@{ v = 1; at = $At; kind = $Kind; app = 'excel'; title = 'Book1 - Excel' }
    if ($Kind -eq 'text') { $o['len'] = 12; $o['sha256'] = ('ab' * 32) }
    foreach ($k in $More.Keys) { $o[$k] = $More[$k] }
    return (ConvertTo-Json -InputObject $o -Compress -Depth 4)
}

try {
    $a = "1-$Me.jsonl"; $b = "2-$Me.jsonl"
    # ============================================================ 1. order, -Max, bookmarks, truncate, partial line
    Add-Lines $a @((Rec '2026-10-12T10:00:01.000Z'), 'not json at all', (Rec '2026-10-12T10:00:03.000Z' 'files' @{ files = @(@{ n = 'a.pdf'; s = 10 }); count = 1; bytes = 10 }), (Rec '2026-10-12T10:00:05.000Z' 'image' @{ w = 1920; h = 1080 }))
    Add-Lines $b @((Rec '2026-10-12T10:00:02.000Z' 'excluded'), (Rec '2026-10-12T10:00:04.000Z' 'usb' @{ drive = 'E: (PEN)'; files = @(@{ n = 'x.xlsx'; s = 5 }); count = 1; bytes = 5 }))
    Add-Lines $b @('{"v":1,"at":"2026-10-12T10:00:09.000Z","kind":"te') -NoNewlineAtEnd
    $r1 = Invoke-Clip @('-Max', '3')
    $ats = @($r1.Json.records | ForEach-Object { $_.at.Substring(17, 2) })
    Add-Result 'oldest first over both files, at most -Max (3), more = true' ($r1.Code -eq 0 -and ($ats -join ',') -eq '01,02,03' -and $r1.Json.more -eq $true -and $null -eq $r1.Json.error) "$($ats -join ',') $($r1.Err)"
    $one = $r1.Json.records[0]
    Add-Result 'the user and session come from the file name (this user''s SID)' ($one.user -eq $MyName -and $one.session_id -eq 1 -and $r1.Json.records[1].session_id -eq 2 -and $one.kind -eq 'text' -and $one.len -eq 12) "$($one | ConvertTo-Json -Compress)"
    $r2 = Invoke-Clip @('-Max', '3')
    $ats2 = @($r2.Json.records | ForEach-Object { $_.at.Substring(17, 2) })
    Add-Result 'the next run ships the rest (bookmarks), nothing twice' (($ats2 -join ',') -eq '04,05') ($ats2 -join ',')
    Add-Result 'a fully read file is truncated; a file with a half-written last line keeps it' ((Get-Item -LiteralPath (Join-Path $Clip $a)).Length -eq 0 -and
        [IO.File]::ReadAllText((Join-Path $Clip $b)).EndsWith('"kind":"te') -and (Get-Item -LiteralPath (Join-Path $Clip $b)).Length -gt 0)
    Add-Lines $b @('xt","app":"notepad","len":3}')
    $r3 = Invoke-Clip
    Add-Result 'the half-written line is shipped once it is complete' (@($r3.Json.records).Count -eq 1 -and $r3.Json.records[0].app -eq 'notepad' -and (Get-Item -LiteralPath (Join-Path $Clip $b)).Length -eq 0) $r3.Out
    $q1 = Invoke-Clip; $q2 = Invoke-Clip
    Add-Result 'nothing new: the same value every time (stored once an hour by Zabbix)' ($q1.Out -eq $q2.Out -and @($q1.Json.records).Count -eq 0 -and $q1.Json.more -eq $false) $q1.Out

    # ============================================================ 2. trust
    $other = '7-S-1-5-21-1111111111-2222222222-3333333333-1001.jsonl'
    Add-Lines $other @((Rec '2026-10-12T11:00:00.000Z'))
    Add-Lines $a @((Rec '2026-10-12T11:00:01.000Z' 'text' @{ user = 'boss'; session_id = 99; domain = 'EVIL' }))
    $r = Invoke-Clip
    Add-Result 'a file named for another user''s SID (owner is not that SID) is never read' (@($r.Json.records).Count -eq 1 -and (Get-Item -LiteralPath (Join-Path $Clip $other)).Length -gt 0) $r.Out
    Add-Result 'user / session / domain in the line are ignored' ($r.Json.records[0].user -eq $MyName -and $r.Json.records[0].session_id -eq 1 -and $r.Json.records[0].domain -ne 'EVIL') $r.Out
    $r = Invoke-Clip @('-SkipOwnerCheck')
    Add-Result '-SkipOwnerCheck (tests only) reads it, with the SID from the name as the user' (@($r.Json.records).Count -eq 1 -and $r.Json.records[0].session_id -eq 7) $r.Out
    Remove-Item -LiteralPath (Join-Path $Clip $other) -Force

    Add-Lines $a @((Rec '2026-10-12T12:00:00.000Z'))
    $lock = New-Object IO.FileStream((Join-Path $Clip $a), [IO.FileMode]::Open, [IO.FileAccess]::Write, [IO.FileShare]::Read)
    try { $r = Invoke-Clip } finally { $lock.Dispose() }
    Add-Result 'a file the tray holds open is left for the next run (more = true, nothing lost)' (@($r.Json.records).Count -eq 0 -and $r.Json.more -eq $true -and (Get-Item -LiteralPath (Join-Path $Clip $a)).Length -gt 0) $r.Out
    $r = Invoke-Clip
    Add-Result '... and shipped once it is free' (@($r.Json.records).Count -eq 1)

    $target = Join-Path $Root 'outside.txt'
    [IO.File]::WriteAllText($target, ((Rec '2026-10-12T13:00:00.000Z') + "`n"))
    $linked = $false
    try { New-Item -ItemType HardLink -Path (Join-Path $Clip "3-$Me.jsonl") -Target $target -ErrorAction Stop | Out-Null; $linked = $true } catch { }
    if ($linked) {
        $r = Invoke-Clip
        Add-Result 'a hard-linked file is skipped and never truncated' (@($r.Json.records).Count -eq 0 -and (Get-Item -LiteralPath $target).Length -gt 0) $r.Out
        Remove-Item -LiteralPath (Join-Path $Clip "3-$Me.jsonl") -Force
    } else { Add-Result 'a hard-linked file is skipped' $true 'skipped: no hard links on this volume' }

    # ============================================================ 3. fields, size guard, clean-up
    $long = 'T' * 400
    Add-Lines $a @((Rec '2026-10-12T14:00:00.000Z' 'text' @{ title = $long; preview = ("line1`r`nline2" + ('p' * 300)); sha256 = 'NOT-A-HASH'; secret = 'x'; len = -5 }))
    $files = @(1..80 | ForEach-Object { @{ n = "file$_.pdf"; s = $_ } })
    Add-Lines $a @((Rec '2026-10-12T14:00:01.000Z' 'files' @{ files = $files; count = 80; bytes = 3240 }), (Rec 'yesterday'), (Rec '2026-10-12T14:00:02.000Z' 'paste'))
    $r = Invoke-Clip
    $t = $r.Json.records[0]; $f = $r.Json.records[1]
    Add-Result 'only known fields, clipped (title 160, preview 100 without line breaks), a bad hash or a negative number dropped' (@($r.Json.records).Count -eq 2 -and
        $t.title.Length -eq 160 -and $t.preview.Length -eq 100 -and $t.preview.StartsWith('line1 line2') -and -not $t.PSObject.Properties['sha256'] -and
        -not $t.PSObject.Properties['secret'] -and -not $t.PSObject.Properties['len']) ($t | ConvertTo-Json -Compress)
    Add-Result 'at most 50 file names, the count kept; a bad time or kind dropped' (@($f.files).Count -eq 50 -and $f.count -eq 80 -and $f.files[0].n -eq 'file1.pdf' -and $f.files[0].s -eq 1)
    Add-Lines $a @(1..40 | ForEach-Object { Rec ('2026-10-12T15:00:{0:00}.000Z' -f $_) 'text' @{ title = ('W' * 150) } })
    $r = Invoke-Clip @('-MaxBytes', '4000')
    $n1 = @($r.Json.records).Count
    Add-Result 'size guard: fewer records when the value would be too big; the rest next run' ($n1 -ge 1 -and $n1 -lt 40 -and $r.Out.Length -le 4000 -and $r.Json.more -eq $true) "$n1 records, $($r.Out.Length) chars"
    $sum = $n1; for ($i = 0; $i -lt 40 -and $sum -lt 40; $i++) { $sum += @((Invoke-Clip @('-MaxBytes', '4000')).Json.records).Count }
    Add-Result '... all 40 arrive over the next runs, none twice' ($sum -eq 40) "$sum"

    $old = Join-Path $Clip "4-$Me.jsonl"
    [IO.File]::WriteAllText($old, '')
    [IO.File]::SetLastWriteTimeUtc($old, [datetime]::UtcNow.AddDays(-5))
    $fresh = Join-Path $Clip "5-$Me.jsonl"
    [IO.File]::WriteAllText($fresh, '')
    $foreign = Join-Path $Clip 'notes.txt'
    [IO.File]::WriteAllText($foreign, 'x')
    $r = Invoke-Clip
    Add-Result 'an empty file of an ended session (older than 2 days) is deleted; a fresh one and other names stay' (-not (Test-Path -LiteralPath $old) -and (Test-Path -LiteralPath $fresh) -and (Test-Path -LiteralPath $foreign) -and $r.Code -eq 0)
    $r = Invoke-Clip -Dir (Join-Path $Root 'missing')
    Add-Result 'no clip folder (old installer): an empty value, no error' ($r.Code -eq 0 -and @($r.Json.records).Count -eq 0 -and $null -eq $r.Json.error) $r.Out

    # ============================================================ 4. the installer's clip folder ACL
    $probe = Join-Path $Root 'acl-probe.ps1'
    [IO.File]::WriteAllText($probe, @'
param($Installer, $Dir)
$ErrorActionPreference = 'Stop'
. $Installer
New-Item -ItemType Directory -Path $Dir -Force | Out-Null
$acl = New-OrbitClipDirAcl
$rules = @($acl.GetAccessRules($true, $false, [Security.Principal.SecurityIdentifier]))
function Has($sid, $rights, $inh) { @($rules | Where-Object { $_.IdentityReference.Value -eq $sid -and $_.FileSystemRights -eq [Security.AccessControl.FileSystemRights]$rights -and $_.InheritanceFlags -eq [Security.AccessControl.InheritanceFlags]$inh }).Count -eq 1 }
$users = @($rules | Where-Object { $_.IdentityReference.Value -eq 'S-1-5-32-545' })
$ok = $acl.AreAccessRulesProtected -and $rules.Count -eq 5 -and (Has 'S-1-5-18' 'FullControl' 'ContainerInherit, ObjectInherit') -and (Has 'S-1-5-32-544' 'FullControl' 'ContainerInherit, ObjectInherit') -and
    (Has 'S-1-5-32-545' 'CreateFiles, ReadAttributes, Synchronize, Traverse' 'None') -and (Has 'S-1-3-0' 'AppendData, ReadAttributes, Synchronize' 'ObjectInherit') -and (Has 'S-1-3-4' 'AppendData, ReadAttributes, Synchronize' 'ObjectInherit') -and
    -not (($users[0].FileSystemRights -band [Security.AccessControl.FileSystemRights]'ListDirectory, ReadData, DeleteSubdirectoriesAndFiles, Delete') -ne 0)
'acl=' + [int]$ok
'@, (New-Object Text.UTF8Encoding($true)))
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $out = & $Ps -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $probe (Join-Path $Agent 'installer\Install-Orbit.ps1') (Join-Path $Root 'aclclip') 2>&1 } finally { $ErrorActionPreference = $old }
    $txt = ($out | ForEach-Object { "$_" }) -join ' '
    Add-Result 'installer: clip folder ACL (Users create + append to their own files only; no list, read or delete)' ($txt -match 'acl=1') $txt
} catch {
    Add-Result 'test run' $false ("{0} (line {1})" -f $_.Exception.Message, $_.InvocationInfo.ScriptLineNumber)
} finally {
    Remove-Item Env:\ORBIT_DATA_DIR -ErrorAction SilentlyContinue
    if (-not $Keep) { Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue } else { Write-Host "Kept: $Root" }
}

$fail = @($script:Results | Where-Object { -not $_.Ok }).Count
Write-Host ''
Write-Host ('Result: {0} passed, {1} failed' -f ($script:Results.Count - $fail), $fail) -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
if ($fail) { exit 1 }
exit 0
