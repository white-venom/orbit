#Requires -Version 5.1
<#
.SYNOPSIS
    The hosts file line that points the Orbit names at the Orbit server: the one shared copy (agent 0.7.3).

.DESCRIPTION
    Functions only. Windows PowerShell 5.1, no modules. Dot-sourced by installer\Install-Orbit.ps1 (Set-HostsEntry),
    updater\OrbitDoor.ps1 (Set-DoorHostsIp / Get-DoorHostsIp) and doctor\Orbit-Doctor.ps1 (the hosts check).
    One line "<ip>  orbit mesh.orbit zabbix.orbit n8n.orbit  # orbit-agent (<why>)". Older Orbit lines are removed:
    lines with the tag, and untagged lines that map only Orbit names (e.g. added by hand from the setup guide). Other
    lines are never touched. The file is written only when it would change.
#>

$script:OrbitHostsNames = @('orbit', 'mesh.orbit', 'zabbix.orbit', 'n8n.orbit')
$script:OrbitHostsTag = '# orbit-agent'

function Get-OrbitHostsIp {
    # The address the Orbit names point at now (the tagged line), or $null.
    param([Parameter(Mandatory = $true)][string]$HostsFile, [string]$Tag = $script:OrbitHostsTag)
    if (-not (Test-Path -LiteralPath $HostsFile)) { return $null }
    foreach ($l in [IO.File]::ReadAllLines($HostsFile)) {
        if ($l -match [regex]::Escape($Tag)) {
            $tok = @(($l -replace '#.*$', '').Trim() -split '\s+')
            if ($tok.Count -ge 2 -and $tok -contains 'orbit') { return $tok[0] }
        }
    }
    return $null
}

function Set-OrbitHostsLine {
    # Writes the one Orbit line for -Ip (or removes it: -Ip empty). Returns $true when the file changed.
    # -Log { param($Message) } hears about each untagged Orbit line that is replaced.
    param(
        [Parameter(Mandatory = $true)][string]$HostsFile,
        [string]$Ip,
        [string]$Why = 'added by the Orbit installer',
        [string[]]$Names = $script:OrbitHostsNames,
        [string]$Tag = $script:OrbitHostsTag,
        [scriptblock]$Log
    )
    $lines = @()
    if (Test-Path -LiteralPath $HostsFile) { $lines = @([IO.File]::ReadAllLines($HostsFile)) }
    $keep = @()
    foreach ($l in $lines) {
        if ($l -match [regex]::Escape($Tag)) { continue }
        $body = ($l -replace '#.*$', '').Trim()
        if ($body) {
            $tok = @($body -split '\s+')
            if ($tok.Count -ge 2) {
                $n = @($tok[1..($tok.Count - 1)])
                if (@($n | Where-Object { $Names -notcontains $_.ToLowerInvariant() }).Count -eq 0) {
                    if ($Log) { & $Log "hosts: replacing old untagged line '$l'" }
                    continue
                }
            }
        }
        $keep += $l
    }
    while ($keep.Count -gt 0 -and -not $keep[$keep.Count - 1].Trim()) { $keep = @($keep | Select-Object -First ($keep.Count - 1)) }
    if ($Ip) { $keep += ("{0}`t{1}`t{2} ({3})" -f $Ip, ($Names -join ' '), $Tag, $Why) }
    $new = ($keep -join "`r`n") + "`r`n"
    $old = ''
    if (Test-Path -LiteralPath $HostsFile) { $old = [IO.File]::ReadAllText($HostsFile) }
    if ($new -eq $old) { return $false }
    if (Test-Path -LiteralPath $HostsFile) {
        $attr = (Get-Item -LiteralPath $HostsFile -Force).Attributes
        if ($attr -band [IO.FileAttributes]::ReadOnly) { Set-ItemProperty -LiteralPath $HostsFile -Name Attributes -Value ($attr -bxor [IO.FileAttributes]::ReadOnly) }
    }
    [IO.File]::WriteAllText($HostsFile, $new, [Text.Encoding]::ASCII)
    try { Clear-DnsClientCache -ErrorAction Stop } catch { }
    return $true
}
