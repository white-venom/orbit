#Requires -Version 5.1
<#
.SYNOPSIS
    Tests the private-folder helper for Orbit secrets on the host (docs/security-review.md, C1). No admin, nothing live.

.DESCRIPTION
    Everything happens in a new folder in %TEMP% that is deleted afterwards (-Keep keeps it):
      a. New-OrbitPrivateFolder creates a missing folder (and its missing parent) locked: inheritance off, exactly the
         running account, SYSTEM (S-1-5-18) and Administrators (S-1-5-32-544), full control, passed on to new files.
      b. A folder where BUILTIN\Users (S-1-5-32-545) can read, with files inside (inherited and explicit Everyone),
         is locked by the fix, recursively; -NoFix refuses it and changes nothing; a folder whose permissions can't be
         changed (OWNER RIGHTS takes the owner's right away) makes it throw, and Pull-OrbitBackup.ps1's
         Initialize-BackupFolder then refuses that destination; links inside are refused and never followed.
      c. Test-OrbitPathIsPrivate / Get-OrbitPrivateFolderProblem report open and closed correctly (-AllowSid, -Broad),
         Test-OrbitNetworkPath, and Get-OrbitHostAccountSids ignores a host-setup.json that no admin owns.
      d. Pull-OrbitBackup.ps1 and the other scripts that write secrets parse without errors and call the helper.
    Pull-OrbitBackup.ps1 itself is never run (it would talk to the VM).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File infra\tools\Test-HostSecretAcl.ps1
#>
[CmdletBinding()]
param([switch]$Keep)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0   # the tool scripts that dot-source the helper run in strict mode
$Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$HostDir = Join-Path $Repo 'infra\host'
$ToolsDir = Join-Path $Repo 'infra\tools'
. (Join-Path $HostDir 'OrbitPrivateFolder.ps1')

$Root = Join-Path $env:TEMP ('orbit-acl-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $Root | Out-Null
$script:Results = New-Object System.Collections.Generic.List[object]
$Me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$Want = (@(Get-OrbitPrivateSids) | Sort-Object) -join ','
$Users = 'S-1-5-32-545'
$Everyone = 'S-1-1-0'
$FakeSid = 'S-1-5-21-1111111111-2222222222-3333333333-1234'   # an account that exists nowhere

function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Test = $Name; Result = $(if ($Ok) { 'PASS' } else { 'FAIL' }); Detail = $Detail })
    Write-Host ('{0}  {1}  {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}

function Get-AllowSids([string]$Path) {
    $rules = (Get-Acl -LiteralPath $Path).GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])
    return ((@($rules | Where-Object { $_.AccessControlType -eq 'Allow' } | ForEach-Object { $_.IdentityReference.Value }) | Sort-Object -Unique) -join ',')
}

function Test-Locked([string]$Path, [switch]$Protected) {
    # Exactly the 3 SIDs (full control, passed on to files for a folder); with -Protected also inheritance off.
    $acl = Get-Acl -LiteralPath $Path
    $rules = @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]) | Where-Object { $_.AccessControlType -eq 'Allow' })
    if ((Get-AllowSids $Path) -ne $Want) { return $false }
    foreach ($r in $rules) { if (($r.FileSystemRights -band [Security.AccessControl.FileSystemRights]::FullControl) -ne [Security.AccessControl.FileSystemRights]::FullControl) { return $false } }
    if ((Get-Item -LiteralPath $Path -Force).PSIsContainer) {
        foreach ($r in $rules) { if ($r.InheritanceFlags -ne [Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit') { return $false } }
    }
    if ($Protected -and -not $acl.AreAccessRulesProtected) { return $false }
    return $true
}

function Grant-Allow([string]$Path, [string]$Sid, [string]$Rights = 'ReadAndExecute') {
    # An extra allow entry, as a careless icacls /grant or an inherited C:\ entry would leave it.
    $item = Get-Item -LiteralPath $Path -Force
    $acl = Get-Acl -LiteralPath $Path
    $id = New-Object Security.Principal.SecurityIdentifier($Sid)
    if ($item.PSIsContainer) {
        $rule = New-Object Security.AccessControl.FileSystemAccessRule($id, $Rights, 'ContainerInherit, ObjectInherit', 'None', 'Allow')
    } else {
        $rule = New-Object Security.AccessControl.FileSystemAccessRule($id, $Rights, 'Allow')
    }
    $acl.AddAccessRule($rule)
    if ($item.PSIsContainer) { [IO.Directory]::SetAccessControl($item.FullName, $acl) } else { [IO.File]::SetAccessControl($item.FullName, $acl) }
}

function New-OpenFolder([string]$Name) {
    $p = Join-Path $Root $Name
    New-Item -ItemType Directory -Path $p | Out-Null
    Grant-Allow $p $Users
    [IO.File]::WriteAllText((Join-Path $p 'orbit-secrets.tar.gz'), 'not a real secret')
    return $p
}

function Get-ThrowText([scriptblock]$Block) {
    try { & $Block | Out-Null; return '' } catch { return $_.Exception.Message }
}

try {
    $usersLabel = Get-OrbitSidLabel $Users

    # ------------------------------------------------------------ a. a new folder is created locked
    $newParent = Join-Path $Root 'Orbit-Backups'
    $newDir = Join-Path $newParent 'backups'
    $r = New-OrbitPrivateFolder -Path $newDir
    Add-Result 'a1 missing folder created' ($r.Created -and -not $r.Fixed -and (Test-Path -LiteralPath $newDir -PathType Container)) $r.Message
    Add-Result 'a2 new folder: inheritance off, exactly the 3 SIDs, full control (OI)(CI)' (Test-Locked $newDir -Protected) (Get-AllowSids $newDir)
    Add-Result 'a3 missing parent created locked too' (Test-Locked $newParent -Protected) (Get-AllowSids $newParent)
    $f = Join-Path $newDir 'new-file.txt'
    [IO.File]::WriteAllText($f, 'x')
    Add-Result 'a4 a file written inside gets only the 3 SIDs' (Test-Locked $f) (Get-AllowSids $f)
    Add-Result 'a5 Test-OrbitPathIsPrivate on it (recursive)' (Test-OrbitPathIsPrivate -Path $newDir -Recurse)
    $again = New-OrbitPrivateFolder -Path $newDir -Recurse
    Add-Result 'a6 second call changes nothing' (-not $again.Created -and -not $again.Fixed -and @($again.Open).Count -eq 0)

    # ------------------------------------------------------------ b. an open folder is locked, recursively
    $open = New-OpenFolder 'open'
    $sub = Join-Path $open '2026-09-26_0131'
    New-Item -ItemType Directory -Path $sub | Out-Null
    [IO.File]::WriteAllText((Join-Path $sub 'orbit.dump'), 'not a real dump')
    $explicitFile = Join-Path $sub 'meshcentral.tar.gz'
    [IO.File]::WriteAllText($explicitFile, 'not real')
    Grant-Allow $explicitFile $Everyone 'Read'   # an explicit entry the folder fix alone would not remove
    Add-Result 'b1 open folder seen as open' (-not (Test-OrbitPathIsPrivate -Path $open))
    Add-Result 'b2 file inside inherits Users (test setup)' ((Get-AllowSids (Join-Path $open 'orbit-secrets.tar.gz')) -match [regex]::Escape($Users))

    $before = Get-AllowSids $open
    $noFix = Get-ThrowText { New-OrbitPrivateFolder -Path $open -NoFix }
    Add-Result 'b3 -NoFix refuses an open folder' ($noFix -match 'No secret is written there' -and $noFix -match [regex]::Escape($usersLabel)) $noFix
    Add-Result 'b4 -NoFix changed nothing' ((Get-AllowSids $open) -eq $before)

    $fix = New-OrbitPrivateFolder -Path $open -Recurse
    Add-Result 'b5 fix reports what was open' ($fix.Fixed -and $fix.Message -match [regex]::Escape($usersLabel) -and $fix.Message -match 'now locked') $fix.Message
    Add-Result 'b6 folder locked: inheritance off, exactly the 3 SIDs' (Test-Locked $open -Protected) (Get-AllowSids $open)
    $allInside = @(Get-ChildItem -LiteralPath $open -Recurse -Force)
    $badInside = @($allInside | Where-Object { -not (Test-Locked $_.FullName) })
    Add-Result 'b7 every file and folder inside locked' ($allInside.Count -eq 4 -and $badInside.Count -eq 0) "$($allInside.Count) item(s), open: $(@($badInside | ForEach-Object { $_.Name }) -join ', ')"
    Add-Result 'b8 explicit Everyone entry on a file inside removed' ((Get-AllowSids $explicitFile) -eq $Want -and $fix.Items -ge 1) "items locked: $($fix.Items)"
    Add-Result 'b9 Test-OrbitPathIsPrivate after the fix (recursive)' (Test-OrbitPathIsPrivate -Path $open -Recurse)

    # A folder that is open only through inheritance from its parent.
    $parentOpen = Join-Path $Root 'parent-open'
    New-Item -ItemType Directory -Path $parentOpen | Out-Null
    Grant-Allow $parentOpen $Users
    $child = Join-Path $parentOpen 'backups'
    New-Item -ItemType Directory -Path $child | Out-Null
    Add-Result 'b10 child of an open parent seen as open' (-not (Test-OrbitPathIsPrivate -Path $child))
    [void](New-OrbitPrivateFolder -Path $child)
    Add-Result 'b11 child locked with inheritance off' ((Test-Locked $child -Protected) -and (Test-OrbitPathIsPrivate -Path $child))

    # Tolerated accounts keep exactly what they have; everything else goes.
    $tol = New-OpenFolder 'tolerated'
    Grant-Allow $tol $FakeSid 'Modify'
    $t = New-OrbitPrivateFolder -Path $tol -AllowSid @($FakeSid) -Recurse
    $tolSids = Get-AllowSids $tol
    Add-Result 'b12 -AllowSid entry kept, Users removed' ($t.Fixed -and $tolSids -match [regex]::Escape($FakeSid) -and $tolSids -notmatch [regex]::Escape($Users)) $tolSids
    Add-Result 'b13 kept entry still reaches the files inside, as before; you keep full access' (@(Get-ChildItem -LiteralPath $tol -Force | Where-Object { (Get-AllowSids $_.FullName) -notmatch [regex]::Escape($FakeSid) }).Count -eq 0 -and $tolSids -match [regex]::Escape($Me))

    # A folder whose permissions can't be changed: OWNER RIGHTS removes the owner's implicit right to change them.
    $stuck = Join-Path $Root 'stuck'
    New-Item -ItemType Directory -Path $stuck | Out-Null
    $sec = New-Object Security.AccessControl.DirectorySecurity
    $sec.SetAccessRuleProtection($true, $false)
    foreach ($pair in @(@($Users, 'ReadAndExecute'), @('S-1-3-4', 'ReadAndExecute'), @($Me, 'ReadAndExecute, Write, Delete'))) {
        $sec.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule((New-Object Security.Principal.SecurityIdentifier($pair[0])), $pair[1], 'ContainerInherit, ObjectInherit', 'None', 'Allow')))
    }
    [IO.Directory]::SetAccessControl($stuck, $sec)
    $stuckBefore = Get-AllowSids $stuck
    $err = Get-ThrowText { New-OrbitPrivateFolder -Path $stuck -Recurse }
    Add-Result 'b14 fix that fails throws a clear error' ($err -match 'could not be locked' -and $err -match 'icacls' -and $err -match 'No secret was written there') $err
    Add-Result 'b15 nothing written into the folder that failed' (@(Get-ChildItem -LiteralPath $stuck -Force).Count -eq 0 -and (Get-AllowSids $stuck) -eq $stuckBefore)

    # Links inside are refused and never followed.
    $target = Join-Path $Root 'link-target'
    New-Item -ItemType Directory -Path $target | Out-Null
    Grant-Allow $target $Users
    $withLink = Join-Path $Root 'with-link'
    New-Item -ItemType Directory -Path $withLink | Out-Null
    $link = Join-Path $withLink 'jump'
    New-Item -ItemType Junction -Path $link -Target $target | Out-Null
    Add-Result 'b16 a link inside is seen with -Recurse' (-not (Test-OrbitPathIsPrivate -Path $withLink -Recurse))
    Grant-Allow $withLink $Users
    $linkErr = Get-ThrowText { New-OrbitPrivateFolder -Path $withLink -Recurse }
    Add-Result 'b17 a folder holding a link is refused' ($linkErr -match 'link') $linkErr
    Add-Result 'b18 the link target is never changed' ((Get-AllowSids $target) -match [regex]::Escape($Users))
    [IO.Directory]::Delete($link)   # only the link (PS 5.1 Remove-Item -Recurse would follow it)

    # Pull-OrbitBackup.ps1's own Initialize-BackupFolder (taken from the script, never the whole script: it talks to the VM).
    $pullAst = [Management.Automation.Language.Parser]::ParseFile((Join-Path $HostDir 'Pull-OrbitBackup.ps1'), [ref]$null, [ref]$null)
    $fn = $pullAst.Find({ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Initialize-BackupFolder' }, $true)
    if (-not $fn) { throw 'Initialize-BackupFolder not found in Pull-OrbitBackup.ps1' }
    . ([scriptblock]::Create($fn.Extent.Text))
    $script:LogLines = New-Object System.Collections.Generic.List[string]
    function Log([string]$m) { $script:LogLines.Add($m) }
    $DryRun = $false
    $hostSids = @()
    $pd = Join-Path $Root 'pull-dest\backups'
    $ok1 = Initialize-BackupFolder $pd 'Destination'
    Add-Result 'b19 Pull: missing destination created locked' ($ok1 -and (Test-Locked $pd -Protected)) (@($script:LogLines) -join ' | ')
    $script:LogLines.Clear()
    $po = New-OpenFolder 'pull-open'
    $DryRun = $true
    $okDry = Initialize-BackupFolder $po 'Destination'
    Add-Result 'b20 Pull -DryRun: open destination only reported' ($okDry -and -not (Test-OrbitPathIsPrivate -Path $po))
    $DryRun = $false
    $ok2 = Initialize-BackupFolder $po 'Destination'
    $msg = @($script:LogLines) -join ' | '
    Add-Result 'b21 Pull: open destination locked with a WARNING' ($ok2 -and $msg -match 'WARNING' -and $msg -match [regex]::Escape($usersLabel) -and (Test-OrbitPathIsPrivate -Path $po -Recurse)) $msg
    $script:LogLines.Clear()
    $ok3 = Initialize-BackupFolder $stuck '-CopyTo'
    $msg = @($script:LogLines) -join ' | '
    Add-Result 'b22 Pull: destination that can not be locked is refused' (-not $ok3 -and $msg -match 'ERROR' -and $msg -match 'could not be locked') $msg

    # ------------------------------------------------------------ c. the "is private" test
    $plain = Join-Path $Root 'plain'
    New-Item -ItemType Directory -Path $plain | Out-Null   # inherits %TEMP%: the user, SYSTEM, Administrators
    Add-Result 'c1 a folder under %TEMP% is private' (Test-OrbitPathIsPrivate -Path $plain) (Get-AllowSids $plain)
    Grant-Allow $plain $FakeSid 'Read'
    Add-Result 'c2 another account makes it open' (-not (Test-OrbitPathIsPrivate -Path $plain))
    Add-Result 'c3 ... unless -AllowSid names it' (Test-OrbitPathIsPrivate -Path $plain -AllowSid @($FakeSid))
    Add-Result 'c4 -Broad: a single account is not a broad group' (@(Get-OrbitPrivateFolderProblem -Path $plain -Broad).Count -eq 0)
    Grant-Allow $plain $Everyone 'Read'
    Add-Result 'c5 -Broad: Everyone is' (@(Get-OrbitPrivateFolderProblem -Path $plain -Broad).Count -eq 1)
    Add-Result 'c6 a missing folder is not private' (-not (Test-OrbitPathIsPrivate -Path (Join-Path $Root 'missing')))
    $broadOk = (Test-OrbitBroadSid 'S-1-5-11') -and (Test-OrbitBroadSid 'S-1-5-4') -and (Test-OrbitBroadSid 'S-1-5-21-1-2-3-513') -and -not (Test-OrbitBroadSid $Me) -and -not (Test-OrbitBroadSid 'S-1-5-18')
    Add-Result 'c7 broad groups: Authenticated Users, INTERACTIVE, Domain Users yes; you, SYSTEM no' $broadOk
    $netOk = (Test-OrbitNetworkPath '\\XEON\OrbitBackup\x') -and -not (Test-OrbitNetworkPath $plain)
    Add-Result 'c8 network paths told apart from local ones' $netOk
    $netErr = Get-ThrowText { New-OrbitPrivateFolder -Path '\\XEON\OrbitBackup\backups' }
    Add-Result 'c9 New-OrbitPrivateFolder never touches another machine' ($netErr -match 'another machine') $netErr
    $vm = Join-Path $Root 'vmroot'
    New-Item -ItemType Directory -Path (Join-Path $vm 'control') | Out-Null
    [IO.File]::WriteAllText((Join-Path $vm 'control\host-setup.json'), (ConvertTo-Json @{ operatorUser = $env:USERNAME; serviceUser = $env:USERNAME }))
    if (Test-OrbitAdminSid $Me) { Add-Result 'c10 host-setup.json that no admin owns is ignored' $true 'skipped: run as the standard operator account to test this' }
    else { Add-Result 'c10 host-setup.json that no admin owns is ignored' (@(Get-OrbitHostAccountSids -VmRoot $vm) -notcontains $Me) }

    # ------------------------------------------------------------ d. the scripts parse and call the helper
    $scripts = @(
        @('infra\host\Pull-OrbitBackup.ps1', 'Initialize-BackupFolder'),
        @('infra\host\Set-OrbitAdminPassword.ps1', 'New-OrbitPrivateFolder'),
        @('infra\host\Get-OrbitLiveStatus.ps1', 'New-OrbitPrivateFolder'),
        @('infra\host\New-OrbitVM.ps1', 'New-OrbitPrivateFolder'),
        @('infra\tools\New-OrbitRelease.ps1', 'New-OrbitPrivateFolder'),
        @('infra\tools\New-OrbitInstallerZip.ps1', 'New-OrbitPrivateFolder'),
        @('infra\tools\New-OrbitLinuxInstaller.ps1', 'New-OrbitPrivateFolder'),
        @('infra\tools\New-OrbitAgentSigningKey.ps1', 'New-OrbitPrivateFolder')
    )
    $tokens = $null; $errors = $null
    [void][Management.Automation.Language.Parser]::ParseFile((Join-Path $HostDir 'OrbitPrivateFolder.ps1'), [ref]$tokens, [ref]$errors)
    Add-Result 'd0 OrbitPrivateFolder.ps1 parses' (@($errors).Count -eq 0) (@($errors | ForEach-Object { $_.Message }) -join '; ')
    foreach ($s in $scripts) {
        $file = Join-Path $Repo $s[0]
        $tokens = $null; $errors = $null
        $ast = [Management.Automation.Language.Parser]::ParseFile($file, [ref]$tokens, [ref]$errors)
        $cmds = @($ast.FindAll({ param($n) $n -is [Management.Automation.Language.CommandAst] }, $true))
        $dot = @($cmds | Where-Object { $_.InvocationOperator -eq [Management.Automation.Language.TokenKind]::Dot -and $_.Extent.Text -match 'OrbitPrivateFolder\.ps1' })
        $calls = @($cmds | Where-Object { $_.GetCommandName() -eq $s[1] })
        $ok = @($errors).Count -eq 0 -and $dot.Count -ge 1 -and $calls.Count -ge 1
        Add-Result "d $($s[0]) parses and calls $($s[1])" $ok ("parse errors: $(@($errors).Count), dot-source: $($dot.Count), calls: $($calls.Count)")
    }
    # In Pull-OrbitBackup.ps1 the destination is made private before the VM is asked for anything.
    $pullCmds = @($pullAst.FindAll({ param($n) $n -is [Management.Automation.Language.CommandAst] }, $true))
    $initLine = @($pullCmds | Where-Object { $_.GetCommandName() -eq 'Initialize-BackupFolder' -and $_.Extent.Text -match '\$Destination' } | ForEach-Object { $_.Extent.StartLineNumber })
    $sshLine = @($pullCmds | Where-Object { $_.GetCommandName() -eq 'Invoke-Native' -and $_.Extent.Text -match '\$ssh\b' } | ForEach-Object { $_.Extent.StartLineNumber })
    $plainMkdir = @($pullCmds | Where-Object { $_.GetCommandName() -eq 'New-Item' -and $_.Extent.Text -match '\$Destination' })
    Add-Result 'd Pull: destination checked before the VM is contacted, no plain New-Item for it' ($initLine.Count -eq 1 -and $sshLine.Count -ge 1 -and $initLine[0] -lt ($sshLine | Measure-Object -Minimum).Minimum -and $plainMkdir.Count -eq 0) "init line $($initLine -join ','), ssh line $($sshLine -join ',')"
} catch {
    Add-Result 'unexpected error' $false "$($_.Exception.Message) (line $($_.InvocationInfo.ScriptLineNumber))"
} finally {
    if ($Keep) { Write-Host "Kept: $Root" }
    else {
        Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue
        if (Test-Path -LiteralPath $Root) { Write-Host "Could not delete all of $Root" -ForegroundColor Yellow }
    }
}

$failed = @($script:Results | Where-Object { $_.Result -ne 'PASS' })
Write-Host ''
Write-Host ("{0} passed, {1} failed" -f ($script:Results.Count - $failed.Count), $failed.Count) -ForegroundColor $(if ($failed.Count) { 'Red' } else { 'Green' })
if ($failed.Count) { exit 1 }
exit 0
