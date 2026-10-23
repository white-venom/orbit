# Orbit's single entry in Programs and Features (request 147, PC Helper 0.7.4). Functions only; dot-sourced by
# Install-Orbit.ps1 (install and -Uninstall) and by agent\tests\Test-Uninstall.ps1. ASCII only, PowerShell 5.1.
#
# - One entry "Orbit PC Helper" (key ...\Uninstall\Orbit). Its Uninstall button runs Orbit's own uninstaller
#   (C:\Program Files\Orbit\installer\Uninstall-Orbit.ps1): a reason, the one-time code when Orbit asks for one, the
#   report to Orbit, then the full removal (Install-Orbit.ps1 -Uninstall).
# - The separate entries of the Zabbix Agent 2 MSI ("Orbit Monitor") and of Orbit's MeshCentral agent ("Orbit Remote")
#   are hidden (SystemComponent = 1), so nobody removes half of Orbit from there. What was changed is kept in
#   C:\ProgramData\Orbit\arp-hidden.json and put back by -Uninstall (and by Restore-OrbitComponentEntries).
# The registry roots are parameters, so the tests run on a temp HKCU key.

$script:OrbitArpRoots = @(
    'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall',
    'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall'
)
$script:OrbitArpKeyName = 'Orbit'
$script:OrbitArpDisplayName = 'Orbit PC Helper'

function Get-OrbitArpValue {
    param([Parameter(Mandatory = $true)][string]$Path, [Parameter(Mandatory = $true)][string]$Name)
    $p = Get-ItemProperty -LiteralPath $Path -Name $Name -ErrorAction SilentlyContinue
    if ($null -eq $p) { return $null }
    return $p.$Name
}

function Read-OrbitArpState {
    # arp-hidden.json as a flat list (PS 5.1 ConvertFrom-Json passes a JSON array on as one object).
    param([Parameter(Mandatory = $true)][string]$StateFile)
    $out = @()
    if (-not (Test-Path -LiteralPath $StateFile)) { return ,$out }
    try { $x = ConvertFrom-Json -InputObject ([IO.File]::ReadAllText($StateFile)) } catch { return ,$out }
    foreach ($i in $x) { if ($null -ne $i) { $out += $i } }
    return ,$out
}

function Find-OrbitComponentEntries {
    # The uninstall keys of Orbit's parts: the Zabbix Agent 2 MSI and the MeshCentral agent in Program Files\Mesh Agent
    # (Orbit's own; another tool's MeshCentral agent elsewhere is left alone). Returns @{Path; Kind; Name}.
    param([string[]]$Roots = $script:OrbitArpRoots)
    $found = @()
    foreach ($root in $Roots) {
        if (-not (Test-Path -LiteralPath $root)) { continue }
        foreach ($k in @(Get-ChildItem -LiteralPath $root -ErrorAction SilentlyContinue)) {
            if ($k.PSChildName -eq $script:OrbitArpKeyName) { continue }
            $path = Join-Path $root $k.PSChildName
            $name = [string](Get-OrbitArpValue -Path $path -Name 'DisplayName')
            if (-not $name) { continue }
            $un = [string](Get-OrbitArpValue -Path $path -Name 'UninstallString')
            $pub = [string](Get-OrbitArpValue -Path $path -Name 'Publisher')
            $kind = $null
            if ($name -like 'Zabbix Agent 2*' -and ($pub -like 'Zabbix*' -or $un -match '(?i)msiexec')) { $kind = 'monitor' }
            elseif ($name -match '(?i)^(Mesh ?Agent|MeshCentral Agent|Orbit Remote)' -and $un -match '(?i)\\Mesh Agent\\MeshAgent\.exe') { $kind = 'remote' }
            if ($kind) { $found += [pscustomobject]@{ Path = $path; Kind = $kind; Name = $name } }
        }
    }
    return $found
}

function Hide-OrbitComponentEntries {
    # SystemComponent = 1 on each part's entry; the value it had before (or none) is recorded once in $StateFile, so a
    # later install never records "hidden" as the original. Returns the number of entries hidden now.
    param([Parameter(Mandatory = $true)][string]$StateFile, [string[]]$Roots = $script:OrbitArpRoots, [scriptblock]$Log)
    $state = Read-OrbitArpState -StateFile $StateFile
    $n = 0
    foreach ($e in @(Find-OrbitComponentEntries -Roots $Roots)) {
        $cur = Get-OrbitArpValue -Path $e.Path -Name 'SystemComponent'
        if (-not ($state | Where-Object { $_.path -eq $e.Path })) {
            $state += [pscustomobject]@{ path = $e.Path; kind = $e.Kind; name = $e.Name; had = ($null -ne $cur); old = $(if ($null -ne $cur) { [int]$cur } else { $null }) }
        }
        if ($cur -ne 1) {
            New-ItemProperty -LiteralPath $e.Path -Name 'SystemComponent' -Value 1 -PropertyType DWord -Force | Out-Null
            $n++
            if ($Log) { & $Log "Programs and Features: '$($e.Name)' hidden (part of Orbit PC Helper)" }
        }
    }
    if ($state.Count) {
        $json = ConvertTo-Json -InputObject @($state) -Compress
        if (-not $json.StartsWith('[')) { $json = "[$json]" }   # always a list
        [IO.File]::WriteAllText($StateFile, $json, (New-Object Text.UTF8Encoding($false)))
    }
    return $n
}

function Restore-OrbitComponentEntries {
    # Puts back what Hide-OrbitComponentEntries changed (value removed, or the old value) and deletes the record.
    param([Parameter(Mandatory = $true)][string]$StateFile, [scriptblock]$Log)
    if (-not (Test-Path -LiteralPath $StateFile)) { return 0 }
    $state = Read-OrbitArpState -StateFile $StateFile
    $n = 0
    foreach ($s in $state) {
        if (-not $s.path -or -not (Test-Path -LiteralPath $s.path)) { continue }   # already removed with its program
        if ($s.had) { New-ItemProperty -LiteralPath $s.path -Name 'SystemComponent' -Value ([int]$s.old) -PropertyType DWord -Force | Out-Null }
        else { Remove-ItemProperty -LiteralPath $s.path -Name 'SystemComponent' -ErrorAction SilentlyContinue }
        $n++
        if ($Log) { & $Log "Programs and Features: '$($s.name)' shown again" }
    }
    Remove-Item -LiteralPath $StateFile -Force -ErrorAction SilentlyContinue
    return $n
}

function Get-OrbitUninstallCommand {
    param([Parameter(Mandatory = $true)][string]$ProgramDir, [string]$PowerShellExe = (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'))
    $script = Join-Path $ProgramDir 'installer\Uninstall-Orbit.ps1'
    return ('"{0}" -NoProfile -ExecutionPolicy Bypass -File "{1}"' -f $PowerShellExe, $script)
}

function Register-OrbitArpEntry {
    # The single "Orbit PC Helper" entry. Written again on every install (version, size).
    param(
        [Parameter(Mandatory = $true)][string]$ProgramDir,
        [Parameter(Mandatory = $true)][string]$Version,
        [string]$Root = $script:OrbitArpRoots[0],
        [string]$PowerShellExe = (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe')
    )
    $key = Join-Path $Root $script:OrbitArpKeyName
    if (-not (Test-Path -LiteralPath $key)) { New-Item -Path $key -Force | Out-Null }
    $icon = Join-Path $ProgramDir 'tray\Orbit.exe'
    if (-not (Test-Path -LiteralPath $icon)) { $icon = $PowerShellExe }
    $kb = 0
    try { $kb = [int](((Get-ChildItem -LiteralPath $ProgramDir -Recurse -File -Force -ErrorAction SilentlyContinue | Measure-Object -Property Length -Sum).Sum) / 1KB) } catch { }
    $strings = [ordered]@{
        DisplayName     = $script:OrbitArpDisplayName
        DisplayVersion  = $Version
        Publisher       = 'Orbit (office IT)'
        InstallLocation = $ProgramDir
        DisplayIcon     = $icon
        UninstallString = (Get-OrbitUninstallCommand -ProgramDir $ProgramDir -PowerShellExe $PowerShellExe)
        InstallDate     = (Get-Date).ToString('yyyyMMdd')
        Comments        = 'Monitoring, remote help and the office rules for this PC. Removing it asks for a reason.'
    }
    foreach ($n in $strings.Keys) { New-ItemProperty -LiteralPath $key -Name $n -Value $strings[$n] -PropertyType String -Force | Out-Null }
    foreach ($n in @('NoModify', 'NoRepair')) { New-ItemProperty -LiteralPath $key -Name $n -Value 1 -PropertyType DWord -Force | Out-Null }
    New-ItemProperty -LiteralPath $key -Name 'EstimatedSize' -Value $kb -PropertyType DWord -Force | Out-Null
    return $key
}

function Remove-OrbitArpEntry {
    param([string]$Root = $script:OrbitArpRoots[0])
    $key = Join-Path $Root $script:OrbitArpKeyName
    if (Test-Path -LiteralPath $key) { Remove-Item -LiteralPath $key -Recurse -Force; return $true }
    return $false
}

function Copy-OrbitUninstaller {
    # The uninstaller and what it needs go to <ProgramDir>\installer (Program Files: admins write, users read): the
    # entry's Uninstall button runs it from there, and it runs Install-Orbit.ps1 -Uninstall from there (that copy finds
    # the installed updater\ and collectors\ next to it, as its package folders).
    param([Parameter(Mandatory = $true)][string]$FromDir, [Parameter(Mandatory = $true)][string]$ProgramDir)
    $dest = Join-Path $ProgramDir 'installer'
    if (-not (Test-Path -LiteralPath $dest)) { New-Item -ItemType Directory -Path $dest -Force | Out-Null }
    $n = 0
    foreach ($f in @('Install-Orbit.ps1', 'OrbitArp.ps1', 'Uninstall-Orbit.ps1')) {
        $src = Join-Path $FromDir $f
        if (-not (Test-Path -LiteralPath $src)) { continue }
        $to = Join-Path $dest $f
        if ([IO.Path]::GetFullPath($src) -ne [IO.Path]::GetFullPath($to)) { Copy-Item -LiteralPath $src -Destination $to -Force; $n++ }
    }
    return $n
}
