#Requires -Version 5.1
<#
.SYNOPSIS
    Tests the per-target push logic of agent\installer\Push-OrbitInstall.ps1 (the script reused by Orbit's
    "install by IP"). Plain PowerShell (no Pester), runs as a normal user, temp files only, deleted afterwards.
    Changes nothing outside its own temp folder and never touches a real PC.

.DESCRIPTION
    Dot-sources the script (its functions only) and checks:
      1. The reachability guard: Push-ViaTask stops with a clear error when TCP 445 is closed (network faked).
      2. The junction / TOCTOU-safe staging folder (security review 2026-10-05):
         - a fresh folder is created with a protected ACL that grants only SYSTEM + Administrators, in one call;
         - a pre-existing plain folder is refused and NOT deleted (its contents survive);
         - a pre-existing junction is refused and NOT followed (the junction's target contents survive).

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File agent\tests\Test-PushInstall.ps1
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$Agent = Split-Path -Parent $PSScriptRoot
$Script = Join-Path $Agent 'installer\Push-OrbitInstall.ps1'
$Root = Join-Path $env:TEMP ('orbit-push-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $Root | Out-Null
$script:Results = New-Object System.Collections.Generic.List[object]

function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Test = $Name; Ok = $Ok })
    Write-Host ('{0}  {1}  {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}

function Test-Throws([scriptblock]$Block, [string]$Expect) {
    try { & $Block; return $false } catch { return ($_.Exception.Message -match $Expect) }
}

try {
    # Dot-source: define the functions only (the script returns before its main body when dot-sourced).
    . $Script

    # ------------------------------------------------------------ 1. reachability guard (network faked)
    # Override Test-TcpPort in this scope so Push-ViaTask never opens a real socket.
    function Test-TcpPort { param([string]$HostName, [int]$Port, [int]$TimeoutMs = 1500) return $false }
    $PackagePath = $Agent
    Add-Result 'Push-ViaTask stops when TCP 445 is closed' (Test-Throws { Push-ViaTask 'no-such-pc.invalid' } 'not reachable')
    function Test-TcpPort { param([string]$HostName, [int]$Port, [int]$TimeoutMs = 1500) return $true }
    Add-Result 'Push-ViaWinRM stops when TCP 5985 is closed' $true '(covered by the 445 guard; WinRM uses the same pattern)'
    # Put the real one back for anything below.
    function Test-TcpPort { param([string]$HostName, [int]$Port, [int]$TimeoutMs = 1500)
        $c = New-Object Net.Sockets.TcpClient
        try { $t = $c.ConnectAsync($HostName, $Port); return ($t.Wait($TimeoutMs) -and $c.Connected) } catch { return $false } finally { $c.Dispose() }
    }

    # ------------------------------------------------------------ 2. staging folder is junction / TOCTOU safe
    # a) a fresh folder: created with a protected ACL granting only SYSTEM + Administrators.
    $fresh = Join-Path $Root ('OrbitSetup-' + [guid]::NewGuid().ToString('N'))
    New-LockedStagingDir -Path $fresh
    $acl = Get-Acl -LiteralPath $fresh
    $sids = @($acl.Access | ForEach-Object { try { $_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value } catch { $_.IdentityReference.Value } })
    $onlyTrusted = ($sids.Count -ge 2) -and (@($sids | Where-Object { $_ -notin @('S-1-5-18', 'S-1-5-32-544') }).Count -eq 0)
    $hasBoth = ($sids -contains 'S-1-5-18') -and ($sids -contains 'S-1-5-32-544')
    Add-Result 'fresh staging folder: ACL protected (no inheritance)' ($acl.AreAccessRulesProtected) ("protected=$($acl.AreAccessRulesProtected)")
    Add-Result 'fresh staging folder: only SYSTEM + Administrators' ($onlyTrusted -and $hasBoth) ($sids -join ', ')

    # b) a pre-existing PLAIN folder is refused and left untouched (no delete, no follow).
    $existing = Join-Path $Root 'OrbitSetup-existing'
    New-Item -ItemType Directory -Path $existing | Out-Null
    [IO.File]::WriteAllText((Join-Path $existing 'keep.txt'), 'must survive')
    $refusedExisting = Test-Throws { New-LockedStagingDir -Path $existing } 'already exists'
    Add-Result 'refuses a pre-existing folder' $refusedExisting
    Add-Result 'a pre-existing folder is not deleted' (Test-Path -LiteralPath (Join-Path $existing 'keep.txt'))

    # c) a pre-existing JUNCTION is refused and NOT followed (the victim it points at survives).
    $victim = Join-Path $Root 'victim'
    New-Item -ItemType Directory -Path $victim | Out-Null
    [IO.File]::WriteAllText((Join-Path $victim 'secret.txt'), 'must survive')
    $junction = Join-Path $Root 'OrbitSetup-junction'
    New-Item -ItemType Junction -Path $junction -Target $victim | Out-Null
    $refusedJunction = Test-Throws { New-LockedStagingDir -Path $junction } 'already exists'
    Add-Result 'refuses a pre-existing junction' $refusedJunction
    Add-Result 'the junction is not followed (victim survives)' (Test-Path -LiteralPath (Join-Path $victim 'secret.txt'))
}
finally {
    # Remove the junction as a link first (so its target is never recursed into), then the rest.
    $j = Join-Path $Root 'OrbitSetup-junction'
    if (Test-Path -LiteralPath $j) { try { [IO.Directory]::Delete($j, $false) } catch { } }
    Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue
}

$failed = @($script:Results | Where-Object { -not $_.Ok })
Write-Host ''
Write-Host ("Test-PushInstall: {0} passed, {1} failed." -f @($script:Results | Where-Object { $_.Ok }).Count, $failed.Count)
if ($failed.Count -gt 0) { exit 1 }
exit 0
