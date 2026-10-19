# CopyGuard.ps1 - a PC copied from a disk image with Orbit installed (lab bug L10). Functions only, dot-sourced by
# updater.ps1 (every check) and installer\Install-Orbit.ps1 (every run); both run as SYSTEM or an administrator.
# Windows PowerShell 5.1.
#
# A copy carries the original PC's Orbit identity: installed.json and the Zabbix HostMetadata key=, the random update
# identity (update-id.txt) and the MeshCentral agent's node id. OrbitCommon.ps1 (Get-OrbitCopiedFrom) tells a copy
# apart: the key it was installed with is none of this PC's own identity values. Then this PC gets its own identity:
#   - a new update-id.txt (Orbit trusts the new one on its next check-in; the old one stays with the original PC),
#   - HostMetadata key= of zabbix_agent2.conf = this PC's key, the Zabbix agent restarted,
#   - the MeshCentral agent makes a new node id: "MeshAgent.exe -resetnodeid" (sets ResetNodeId=1 under
#     HKLM\SOFTWARE\Open Source\<service>; the agent reads it at its next start and makes a new certificate, the
#     supported way of MeshCentral 1.x agents), then the service is restarted,
#   - installed.json: device_key = this PC's key, copied_from = the original's key, copied_at,
#   - the log line "This PC is a copy of <key>: new Orbit identity made".
# Tests (agent\tests\Test-CopiedPc.ps1) dot-source this file and replace the service/registry functions.

$script:OrbitMeshService = 'Mesh Agent'
$script:OrbitMeshRegistryRoot = 'HKLM:\SOFTWARE\Open Source'
$script:OrbitZabbixService = 'Zabbix Agent 2'

function New-OrbitUpdateIdText {
    $b = New-Object byte[] 32
    $rng = New-Object Security.Cryptography.RNGCryptoServiceProvider
    try { $rng.GetBytes($b) } finally { $rng.Dispose() }
    return (-join ($b | ForEach-Object { $_.ToString('x2') }))
}

function Reset-OrbitUpdateIdentity {
    # A new random update identity in <DataDir>\update-id.txt (the folder is SYSTEM + Administrators only).
    param([Parameter(Mandatory = $true)][string]$DataDir)
    $f = Join-Path $DataDir 'update-id.txt'
    $tmp = '{0}.new-{1}' -f $f, ([guid]::NewGuid().ToString('N').Substring(0, 8))
    [IO.File]::WriteAllText($tmp, (New-OrbitUpdateIdText), [Text.Encoding]::ASCII)
    if (Test-Path -LiteralPath $f) { [IO.File]::Replace($tmp, $f, [NullString]::Value) } else { [IO.File]::Move($tmp, $f) }
}

function Set-OrbitMetadataKey {
    # HostMetadata (or a whole zabbix_agent2.conf text) with key=<Key>: an existing key= is replaced, else it is added.
    # The key is cleaned the installer's way (only A-Z a-z 0-9 . _ : -).
    param([string]$Text, [string]$Key)
    $k = ($Key -replace '[^A-Za-z0-9._:-]', '')   # no '$' left, so it is safe in a replacement string
    if (-not $k -or $null -eq $Text) { return $Text }
    $start = if ($Text -match '(?m)^HostMetadata=') { '(?m)^(HostMetadata=' } else { '^(' }   # a conf, or a bare value
    $hasKey = [regex]($start + '(?:[^\r\n;]*;)*)key=[^;\r\n]*')
    if ($hasKey.IsMatch($Text)) { return $hasKey.Replace($Text, ('${1}key=' + $k), 1) }
    $noKey = [regex]($start + '[^\r\n]*?);*(?=\r?$|\r?\n)')
    return $noKey.Replace($Text, ('${1};key=' + $k), 1)
}

function Get-OrbitZabbixConfPath {
    # zabbix_agent2.conf next to the service's zabbix_agent2.exe, else the default install folder.
    # T12: after the rename the service is OrbitMonitor (OrbitMonitor.exe in the same folder).
    foreach ($n in @('OrbitMonitor', $script:OrbitZabbixService)) {
        # Request 123: a hung WMI provider must not stall the updater (15 s limit, then the default folder).
        $svc = Get-CimInstance -ClassName Win32_Service -Filter "Name='$n'" -OperationTimeoutSec 15 -ErrorAction SilentlyContinue
        if ($svc -and $svc.PathName -match '^"?([^"]+\\)(zabbix_agent2|OrbitMonitor)\.exe') { return (Join-Path $Matches[1].TrimEnd('\') 'zabbix_agent2.conf') }
    }
    return (Join-Path $env:ProgramFiles 'Zabbix Agent 2\zabbix_agent2.conf')
}

function Get-OrbitMeshAgent {
    # The installed MeshCentral agent: @{ Service; Exe } or $null.
    $svc = Get-CimInstance -ClassName Win32_Service -Filter "Name='$($script:OrbitMeshService)'" -OperationTimeoutSec 15 -ErrorAction SilentlyContinue
    if (-not $svc) { return $null }
    $exe = $null
    if ([string]$svc.PathName -match '^"?([^"]+?\.exe)') { $exe = $Matches[1] }
    if (-not $exe -or -not (Test-Path -LiteralPath $exe)) { $exe = Join-Path $env:ProgramFiles 'Mesh Agent\MeshAgent.exe' }
    return [pscustomobject]@{ Service = [string]$svc.Name; Exe = $exe }
}

function Invoke-OrbitMeshResetSwitch {
    # "MeshAgent.exe -resetnodeid": writes ResetNodeId=1 for the service; waits up to 60 s. Returns the exit code or -1.
    param([string]$Exe)
    if (-not $Exe -or -not (Test-Path -LiteralPath $Exe)) { return -1 }
    $p = Start-Process -FilePath $Exe -ArgumentList '-resetnodeid' -PassThru -WindowStyle Hidden
    if (-not $p.WaitForExit(60000)) { try { $p.Kill() } catch { }; return -1 }
    return $p.ExitCode
}

function Restart-OrbitMeshService {
    param([string]$Name)
    Restart-Service -Name $Name -Force -ErrorAction Stop
}

function Reset-OrbitMeshIdentity {
    # The MeshCentral agent of a copied PC makes a new node id (its own remote control link). Returns 'not_installed',
    # 'reset' or 'failed: <reason>'. Never throws.
    $m = Get-OrbitMeshAgent
    if ($null -eq $m) { return 'not_installed' }
    try {
        [void](Invoke-OrbitMeshResetSwitch -Exe $m.Exe)
        $key = Join-Path $script:OrbitMeshRegistryRoot $m.Service
        $flag = $null
        try { $flag = (Get-ItemProperty -LiteralPath $key -Name ResetNodeId -ErrorAction Stop).ResetNodeId } catch { }
        if ([string]$flag -ne '1') {
            # An agent without the switch: the same registry value the switch writes.
            if (-not (Test-Path -LiteralPath $key)) { New-Item -Path $key -Force | Out-Null }
            New-ItemProperty -LiteralPath $key -Name ResetNodeId -Value 1 -PropertyType DWord -Force | Out-Null
        }
        Restart-OrbitMeshService -Name $m.Service
        return 'reset'
    } catch { return "failed: $($_.Exception.Message)" }
}

function Write-OrbitStateFile {
    # installed.json (no BOM), changed fields merged into what is there.
    param([Parameter(Mandatory = $true)][string]$DataDir, [Parameter(Mandatory = $true)][hashtable]$Changes)
    $f = Join-Path $DataDir 'installed.json'
    $state = [ordered]@{}
    if (Test-Path -LiteralPath $f) {
        $o = [IO.File]::ReadAllText($f).TrimStart([char]0xFEFF) | ConvertFrom-Json
        foreach ($p in $o.PSObject.Properties) { $state[$p.Name] = $p.Value }
    }
    foreach ($k in $Changes.Keys) { $state[$k] = $Changes[$k] }
    [IO.File]::WriteAllText($f, (ConvertTo-Json -InputObject $state -Compress), (New-Object Text.UTF8Encoding($false)))
}

function Invoke-OrbitCopyHeal {
    # The updater's repair of a copied PC (the installer does the same steps in its own run): new update identity,
    # HostMetadata key, installed.json, MeshCentral node id. -OldKey: the original's key ('' when not known, e.g. the
    # server said 409 identity_in_use). -Log { param($Message, $Level) }, -RestartZabbix { }. Returns a summary.
    param(
        [Parameter(Mandatory = $true)][string]$DataDir,
        [string]$OldKey,
        [string]$NewKey,
        [string]$ConfPath,
        [scriptblock]$Log = { param($m, $l) },
        [scriptblock]$RestartZabbix = { $n = if (Get-Service -Name 'OrbitMonitor' -ErrorAction SilentlyContinue) { 'OrbitMonitor' } else { $script:OrbitZabbixService }; Restart-Service -Name $n -Force -ErrorAction Stop }
    )
    $now = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
    Reset-OrbitUpdateIdentity -DataDir $DataDir
    $changes = @{ identity_renewed_at = $now }
    if ($OldKey) { $changes.copied_from = $OldKey; $changes.copied_at = $now }
    $conf = 'unchanged'
    if ($NewKey) {
        $changes.device_key = $NewKey
        $f = Join-Path $DataDir 'installed.json'
        if (Test-Path -LiteralPath $f) {
            try {
                $meta = [string](([IO.File]::ReadAllText($f).TrimStart([char]0xFEFF) | ConvertFrom-Json).host_metadata)
                if ($meta) { $changes.host_metadata = Set-OrbitMetadataKey -Text $meta -Key $NewKey }
            } catch { }
        }
        if ($ConfPath -and (Test-Path -LiteralPath $ConfPath)) {
            try {
                $old = [IO.File]::ReadAllText($ConfPath)
                $new = Set-OrbitMetadataKey -Text $old -Key $NewKey
                if ($new -ne $old) {
                    [IO.File]::WriteAllText($ConfPath, $new, (New-Object Text.UTF8Encoding($false)))
                    $conf = 'changed'
                    try { & $RestartZabbix; $conf = 'changed, Zabbix agent restarted' }
                    catch { & $Log "Zabbix Agent 2 restart after the key change failed: $($_.Exception.Message)" 'WARN' }
                }
            } catch { $conf = "failed: $($_.Exception.Message)"; & $Log "zabbix_agent2.conf: $conf" 'WARN' }
        }
    }
    Write-OrbitStateFile -DataDir $DataDir -Changes $changes
    $mesh = Reset-OrbitMeshIdentity
    if ($mesh -like 'failed*') { & $Log "MeshCentral agent identity: $mesh" 'WARN' }
    $what = if ($OldKey) { "This PC is a copy of $OldKey" } else { "This PC's Orbit identity belongs to another PC (Orbit refused it)" }
    & $Log ("{0}: new Orbit identity made (device key {1}; Zabbix config {2}; MeshCentral agent {3})" -f $what, $(if ($NewKey) { $NewKey } else { 'unchanged' }), $conf, $mesh) 'WARN'
    return [pscustomobject]@{ OldKey = $OldKey; NewKey = $NewKey; Conf = $conf; Mesh = $mesh }
}
