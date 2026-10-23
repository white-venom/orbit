#Requires -Version 5.1
<#
.SYNOPSIS
    Request 147 (PC Helper 0.7.4): the single "Orbit PC Helper" entry in Programs and Features and Orbit's uninstaller.
    Changes nothing on this PC.

.DESCRIPTION
    Plain PowerShell (no Pester), runs as a normal user; a temp HKCU key and temp folders only, deleted afterwards.
      1. installer\OrbitArp.ps1 on a temp registry root: which entries are Orbit's parts (the Zabbix MSI, the
         MeshCentral agent in Program Files\Mesh Agent; another tool's agent and other programs are left alone),
         hiding them records the old SystemComponent once, restoring puts it back; the Orbit entry's values; removing
         it; the uninstaller copied to <ProgramDir>\installer.
      2. installer\Uninstall-Orbit.ps1 (dot-sourced) with a faked Orbit server, windows and removal: the reason is
         required, the code flow (needed / wrong / right / open setting), the report goes before the removal and a
         refused report removes nothing, Orbit unreachable removes nothing (unless -Silent -Force).
      3. Install-Orbit.ps1 and the package script: the steps are wired in (text checks).

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File agent\tests\Test-Uninstall.ps1
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$Agent = Split-Path -Parent $PSScriptRoot
$RepoRoot = Split-Path -Parent $Agent
$Root = Join-Path $env:TEMP ('orbit-uninstall-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $Root | Out-Null
$RegRoot = 'HKCU:\Software\OrbitUninstallTest-' + [guid]::NewGuid().ToString('N').Substring(0, 8)
$script:Results = New-Object System.Collections.Generic.List[object]

function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Test = $Name; Ok = $Ok })
    Write-Host ('{0}  {1}  {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}

function New-FakeEntry([string]$Name, [hashtable]$Values) {
    $k = Join-Path $RegRoot $Name
    New-Item -Path $k -Force | Out-Null
    foreach ($n in $Values.Keys) {
        $v = $Values[$n]
        $t = if ($v -is [int]) { 'DWord' } else { 'String' }
        New-ItemProperty -LiteralPath $k -Name $n -Value $v -PropertyType $t -Force | Out-Null
    }
    return $k
}

function Get-Sc([string]$Path) { $p = Get-ItemProperty -LiteralPath $Path -Name SystemComponent -ErrorAction SilentlyContinue; if ($p) { return $p.SystemComponent } ; return $null }

try {
    # ------------------------------------------------------------ 1. Programs and Features entries
    . (Join-Path $Agent 'installer\OrbitArp.ps1')
    $zbx = New-FakeEntry '{11111111-2222-3333-4444-555555555555}' @{ DisplayName = 'Zabbix Agent 2 (64-bit)'; Publisher = 'Zabbix SIA'; UninstallString = 'MsiExec.exe /X{11111111-2222-3333-4444-555555555555}'; SystemComponent = 0 }
    $mesh = New-FakeEntry 'MeshCentralAgent' @{ DisplayName = 'Mesh Agent'; UninstallString = '"C:\Program Files\Mesh Agent\MeshAgent.exe" -fulluninstall' }
    $other = New-FakeEntry 'OtherMesh' @{ DisplayName = 'Mesh Agent'; UninstallString = '"C:\Tools\Vendor Mesh\MeshAgent.exe" -fulluninstall' }
    $np = New-FakeEntry 'Notepad++' @{ DisplayName = 'Notepad++'; UninstallString = 'C:\Program Files\Notepad++\uninstall.exe' }

    $found = @(Find-OrbitComponentEntries -Roots @($RegRoot))
    Add-Result 'finds the Zabbix MSI and Orbit''s MeshCentral agent only' ($found.Count -eq 2 -and (@($found.Kind) -join ',') -match 'monitor' -and (@($found.Kind) -join ',') -match 'remote') (($found | ForEach-Object { $_.Name }) -join '; ')

    $state = Join-Path $Root 'arp-hidden.json'
    $n = Hide-OrbitComponentEntries -StateFile $state -Roots @($RegRoot)
    Add-Result 'hides both entries' ($n -eq 2 -and (Get-Sc $zbx) -eq 1 -and (Get-Sc $mesh) -eq 1) "hidden $n"
    Add-Result 'leaves other entries alone' ($null -eq (Get-Sc $other) -and $null -eq (Get-Sc $np))
    $rec = Read-OrbitArpState -StateFile $state
    $rz = $rec | Where-Object { $_.path -eq $zbx }
    $rm = $rec | Where-Object { $_.path -eq $mesh }
    Add-Result 'records what was there before' ($rec.Count -eq 2 -and $rz.had -eq $true -and $rz.old -eq 0 -and $rm.had -eq $false)
    $n2 = Hide-OrbitComponentEntries -StateFile $state -Roots @($RegRoot)
    $rec2 = Read-OrbitArpState -StateFile $state
    Add-Result 'a second install keeps the first record (never "hidden" as the original)' ($n2 -eq 0 -and $rec2.Count -eq 2 -and ($rec2 | Where-Object { $_.path -eq $zbx }).old -eq 0)
    $back = Restore-OrbitComponentEntries -StateFile $state
    Add-Result 'restore puts the old values back' ($back -eq 2 -and (Get-Sc $zbx) -eq 0 -and $null -eq (Get-Sc $mesh) -and -not (Test-Path -LiteralPath $state))
    # One entry only (PS 5.1 one-element array) and an entry already gone with its program.
    Remove-Item -LiteralPath $mesh -Recurse -Force
    [void](Hide-OrbitComponentEntries -StateFile $state -Roots @($RegRoot))
    $one = [IO.File]::ReadAllText($state)
    Remove-Item -LiteralPath $zbx -Recurse -Force
    $back1 = Restore-OrbitComponentEntries -StateFile $state
    Add-Result 'one recorded entry is kept as a list; a removed program is skipped' ($one.TrimStart().StartsWith('[') -and $back1 -eq 0) $one

    $pd = Join-Path $Root 'Program Files\Orbit'
    New-Item -ItemType Directory -Path $pd -Force | Out-Null
    $key = Register-OrbitArpEntry -ProgramDir $pd -Version '0.7.4' -Root $RegRoot
    $v = Get-ItemProperty -LiteralPath $key
    $okVals = $v.DisplayName -eq 'Orbit PC Helper' -and $v.DisplayVersion -eq '0.7.4' -and $v.NoModify -eq 1 -and $v.NoRepair -eq 1 -and $v.InstallLocation -eq $pd -and $v.Publisher
    Add-Result 'the Orbit entry has its name, version, NoModify / NoRepair' ([bool]$okVals)
    Add-Result 'its Uninstall runs Orbit''s uninstaller from Program Files' ($v.UninstallString -like '*powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "*\installer\Uninstall-Orbit.ps1"') $v.UninstallString
    Add-Result 'Find never lists the Orbit entry itself' (@(Find-OrbitComponentEntries -Roots @($RegRoot)).Count -eq 0)
    Add-Result 'remove deletes the Orbit entry' ((Remove-OrbitArpEntry -Root $RegRoot) -and -not (Test-Path -LiteralPath $key) -and -not (Remove-OrbitArpEntry -Root $RegRoot))
    $nc = Copy-OrbitUninstaller -FromDir (Join-Path $Agent 'installer') -ProgramDir $pd
    $copied = @('Install-Orbit.ps1', 'OrbitArp.ps1', 'Uninstall-Orbit.ps1' | Where-Object { Test-Path -LiteralPath (Join-Path $pd "installer\$_") })
    Add-Result 'the uninstaller and the installer go to <ProgramDir>\installer' ($nc -eq 3 -and $copied.Count -eq 3)

    # ------------------------------------------------------------ 2. the uninstaller flow (faked server, windows, removal)
    . (Join-Path $Agent 'installer\Uninstall-Orbit.ps1')
    $script:LogFile = Join-Path $Root 'uninstall.log'
    $script:Calls = New-Object System.Collections.Generic.List[object]
    $script:Removed = 0
    $script:Server = @{ reach = $true; need = $true; code = 'K7P4QXM2'; refuse = '' }
    $script:Prompts = New-Object System.Collections.Generic.Queue[object]
    function Read-OrbitUnIdentity { return [pscustomobject]@{ DeviceKey = 'KEY-1'; Dashboard = 'https://orbit:8443'; Auth = 'Orbit-Agent x'; Ca = 'none'; Version = '0.7.4' } }
    function Invoke-OrbitUnCall {
        param($Identity, [string]$Path, [hashtable]$Body)
        $script:Calls.Add([pscustomobject]@{ Path = $Path; Body = $Body })
        if (-not $script:Server.reach) { return @{ Status = 0; Json = $null; Error = 'ConnectFailure' } }
        $codeOk = $null
        if ($Body.ContainsKey('code')) { $codeOk = (($Body.code -replace '-', '').ToUpper() -eq $script:Server.code) }
        if ($Path -like '*/check') { return @{ Status = 200; Json = [pscustomobject]@{ approval_needed = $script:Server.need; code_ok = $codeOk }; Error = $null } }
        if ($script:Server.refuse) { return @{ Status = 403; Json = [pscustomobject]@{ code = $script:Server.refuse }; Error = $null } }
        if ($script:Server.need -and -not $codeOk) { return @{ Status = 403; Json = [pscustomobject]@{ code = 'code_invalid' }; Error = $null } }
        return @{ Status = 200; Json = [pscustomobject]@{ ok = $true }; Error = $null }
    }
    function Invoke-OrbitUnRemoval { $script:Removed++; return $script:RemovalRc }
    function Show-OrbitUnPrompt { param([string]$Title, [string]$Message, [switch]$Short) if ($script:Prompts.Count) { return $script:Prompts.Dequeue() } ; return $null }
    function Show-OrbitUnMessage { param([string]$Text, [switch]$IsError) }
    function Reset-Fake([bool]$Need = $true) { $script:Calls.Clear(); $script:Removed = 0; $script:RemovalRc = 0; $script:Server = @{ reach = $true; need = $Need; code = 'K7P4QXM2'; refuse = '' }; $script:Prompts.Clear() }
    function Get-Reports { return @($script:Calls | Where-Object { $_.Path -like '*/report' }) }

    Reset-Fake
    $rc = Invoke-OrbitUninstallFlow -Silent
    Add-Result 'silent: a reason is required' ($rc -eq 2 -and $script:Calls.Count -eq 0 -and $script:Removed -eq 0) "exit $rc"
    Reset-Fake
    $rc = Invoke-OrbitUninstallFlow -Silent -Reason 'short'
    Add-Result 'silent: a reason of a few words, not one' ($rc -eq 2 -and $script:Removed -eq 0) "exit $rc"
    Reset-Fake
    $rc = Invoke-OrbitUninstallFlow -Silent -Reason 'PC sold to a staff member'
    Add-Result 'approval needed and no code: refused, nothing reported or removed' ($rc -eq 6 -and @(Get-Reports).Count -eq 0 -and $script:Removed -eq 0) "exit $rc"
    Reset-Fake
    $rc = Invoke-OrbitUninstallFlow -Silent -Reason 'PC sold to a staff member' -Code 'AAA-BBB-CC'
    Add-Result 'a wrong code: refused, nothing reported or removed' ($rc -eq 6 -and @(Get-Reports).Count -eq 0 -and $script:Removed -eq 0) "exit $rc"
    Reset-Fake
    $rc = Invoke-OrbitUninstallFlow -Silent -Reason '  PC sold   to a staff member ' -Code 'k7p-4qx-m2' -ByUser 'OFFICE\ramesh'
    $rep = @(Get-Reports)
    $idxReport = [array]::IndexOf(@($script:Calls | ForEach-Object { $_.Path }), '/api/agent/uninstall/report')
    Add-Result 'the right code: reported (who, reason, code), then removed' ($rc -eq 0 -and $rep.Count -eq 1 -and $rep[0].Body.reason -eq 'PC sold to a staff member' -and $rep[0].Body.code -eq 'k7p-4qx-m2' -and $rep[0].Body.user -like 'OFFICE\ramesh*' -and $script:Removed -eq 1 -and $idxReport -ge 0) "exit $rc, user $($rep[0].Body.user)"
    Reset-Fake -Need $false
    $rc = Invoke-OrbitUninstallFlow -Silent -Reason 'Allowed by the setting today'
    $rep = @(Get-Reports)
    Add-Result 'setting "without approval" on: no code asked, still reported' ($rc -eq 0 -and $rep.Count -eq 1 -and -not $rep[0].Body.ContainsKey('code') -and $script:Removed -eq 1) "exit $rc"
    Reset-Fake -Need $false
    $script:Server.refuse = 'approval_needed'
    $rc = Invoke-OrbitUninstallFlow -Silent -Reason 'The report is refused here'
    Add-Result 'a refused report removes nothing' ($rc -eq 6 -and $script:Removed -eq 0) "exit $rc"
    Reset-Fake
    $script:Server.reach = $false
    $rc = Invoke-OrbitUninstallFlow -Silent -Reason 'Orbit server is switched off'
    Add-Result 'Orbit unreachable: nothing removed' ($rc -eq 4 -and $script:Removed -eq 0) "exit $rc"
    $rc = Invoke-OrbitUninstallFlow -Silent -Force -Reason 'Orbit server is switched off'
    Add-Result 'Orbit unreachable with -Silent -Force: removed, unreported' ($rc -eq 0 -and $script:Removed -eq 1 -and @(Get-Reports).Count -eq 0) "exit $rc"
    Reset-Fake
    $script:Prompts.Enqueue($null)
    $rc = Invoke-OrbitUninstallFlow
    Add-Result 'window: Cancel at the reason changes nothing' ($rc -eq 1 -and $script:Calls.Count -eq 0 -and $script:Removed -eq 0) "exit $rc"
    Reset-Fake
    foreach ($p in @('too short', 'Moving the PC to the branch', 'WRONG-CODE', 'K7P-4QX-M2')) { $script:Prompts.Enqueue($p) }
    $rc = Invoke-OrbitUninstallFlow
    Add-Result 'window: asks again for a short reason and a wrong code, then removes' ($rc -eq 0 -and @(Get-Reports).Count -eq 1 -and $script:Removed -eq 1 -and $script:Prompts.Count -eq 0) "exit $rc"
    Reset-Fake
    $script:RemovalRc = 3
    $rc = Invoke-OrbitUninstallFlow -Silent -Reason 'Restrictions stay in force' -Code 'K7P4QXM2'
    Add-Result 'a removal stopped by the restrictions is passed on (exit 3)' ($rc -eq 3) "exit $rc"
    Add-Result 'who: the person who clicked and the admin account' ((Get-OrbitUnWho -Asked 'OFFICE\ramesh' -Current 'PC1\Administrator') -eq 'OFFICE\ramesh (admin: PC1\Administrator)' -and (Get-OrbitUnWho -Asked '' -Current 'PC1\it') -eq 'PC1\it')

    # ------------------------------------------------------------ 3. wired in
    $inst = [IO.File]::ReadAllText((Join-Path $Agent 'installer\Install-Orbit.ps1'))
    $un = $inst.Substring($inst.IndexOf('function Invoke-Uninstall {'))
    $un = $un.Substring(0, $un.IndexOf("`n}") + 2)
    Add-Result 'install registers the entry at the end' ($inst -match "Invoke-OrbitArpStep\s+#[^\n]*\n\s+Write-Log '=== Orbit install finished OK ==='")
    Add-Result 'uninstall shows the hidden entries again before removing the agents' ($un.IndexOf('Invoke-OrbitArpUninstall') -gt 0 -and $un.IndexOf('Invoke-OrbitArpUninstall') -lt $un.IndexOf('Uninstall-MeshAgent') -and $un.IndexOf('Invoke-OrbitArpUninstall') -lt $un.IndexOf('msiexec.exe'))
    $list = @('Invoke-OrbitPolicyRestore', 'Unregister-ScheduledTask', 'Uninstall-MeshAgent', 'Remove-OrbitMonitorService', "'/x'", 'Remove-Item -LiteralPath $ProgramDir', 'Set-HostsEntry -Ip $null', 'Uninstall-OrbitRootCa', 'Remove-OrbitArpEntry')
    $missing = @($list | Where-Object { $un.IndexOf($_) -lt 0 })
    Add-Result 'the removal list: restrictions, tasks, both agents, folders, hosts, root CA, the entry' ($missing.Count -eq 0) ($missing -join ', ')
    Add-Result 'the Orbit entry goes last' ($un.IndexOf('Remove-OrbitArpEntry') -gt $un.IndexOf('Remove-Item -LiteralPath $ProgramDir'))
    $pkg = [IO.File]::ReadAllText((Join-Path $RepoRoot 'infra\tools\New-OrbitAgentPackage.ps1'))
    Add-Result 'the package carries OrbitArp.ps1 and Uninstall-Orbit.ps1' ($pkg -match "installer/OrbitArp\.ps1" -and $pkg -match "installer/Uninstall-Orbit\.ps1")
    $nonAscii = @('installer\OrbitArp.ps1', 'installer\Uninstall-Orbit.ps1') | Where-Object { [IO.File]::ReadAllText((Join-Path $Agent $_)) -match '[^\x00-\x7F]' }
    Add-Result 'the new scripts are ASCII only' (@($nonAscii).Count -eq 0) ($nonAscii -join ', ')
} catch {
    Add-Result 'test run' $false "$($_.Exception.Message) (line $($_.InvocationInfo.ScriptLineNumber))"
} finally {
    Remove-Item -LiteralPath $RegRoot -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue
}

$fail = @($script:Results | Where-Object { -not $_.Ok }).Count
Write-Host ('Result: {0} passed, {1} failed' -f ($script:Results.Count - $fail), $fail) -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
if ($fail) { exit 1 }
exit 0
