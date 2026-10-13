# OrbitDefender.ps1 - Windows Security (Microsoft Defender Antivirus) and Orbit's own folders (T11). Functions only.
# Dot-sourced by:
#   - installer\Install-Orbit.ps1 (elevated): Invoke-OrbitDefenderStep adds Orbit's folders to Windows Security's
#     allowed list (exclusions), checks that they really are there, and removes exactly those again on -Uninstall;
#   - collectors\antivirus.ps1 (orbit.antivirus, as SYSTEM): is the exclusion in place now, and which other antivirus.
# Windows PowerShell 5.1, never throws out of the public functions.
#
# Only documented, legitimate settings: Add-MpPreference / Remove-MpPreference -ExclusionPath for exactly Orbit's own
# folders. No process exclusions (never powershell.exe), no extension or wildcard exclusions, no other Defender setting
# is ever read for change or changed; Defender, Tamper Protection and SmartScreen are never turned off. A folder is only
# allowed when normal users cannot write into it (else it would be a place to hide files from the antivirus). Every
# change is checked afterwards: with Tamper Protection or a policy, Windows can make it "appear to succeed" without
# effect. The result goes to C:\ProgramData\Orbit\defender.json (SYSTEM + Administrators only), which Orbit Setup and
# the collector read.

$script:OrbitAvStateFile = 'defender.json'
$script:OrbitAvPolicyKey = 'SOFTWARE\Policies\Microsoft\Windows Defender'
# Accounts that may write into a folder Orbit asks Windows Security to skip: SYSTEM, Administrators, TrustedInstaller,
# CREATOR OWNER (only matters for files someone who may create files makes: covered by the other checks).
$script:OrbitAvTrustedSids = @('S-1-5-18', 'S-1-5-32-544', 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464', 'S-1-3-0')
# Rights that let an account put or change files in a folder: create files / folders, write data, change permissions,
# take ownership, generic write / all.
$script:OrbitAvWriteMask = 0x2 -bor 0x4 -bor 0x10000 -bor 0x40000 -bor 0x80000 -bor 0x10000000 -bor 0x40000000

function Write-OrbitAvLog {
    # The installer's Write-Log when there is one (install.log); else nothing (the collector prints only JSON).
    param([string]$Message, [string]$Level = 'INFO')
    if (Get-Command -Name Write-Log -CommandType Function -ErrorAction SilentlyContinue) { Write-Log $Message $Level }
}

function ConvertTo-OrbitAvPath {
    # "C:\Program Files\Orbit\" -> "C:\Program Files\Orbit" (full path, no trailing backslash); $null for nothing.
    param([string]$Path)
    if (-not $Path -or -not $Path.Trim()) { return $null }
    try { $p = [IO.Path]::GetFullPath($Path.Trim()) } catch { return $null }
    if ($p.Length -gt 3) { $p = $p.TrimEnd('\') }
    return $p
}

function Get-OrbitAvMeshDir {
    # The MeshCentral agent's folder: where its service points, else the default "C:\Program Files\Mesh Agent".
    param([string]$Service = 'Mesh Agent')
    try {
        $key = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey("SYSTEM\CurrentControlSet\Services\$Service")
        if ($key) {
            try {
                $image = [Environment]::ExpandEnvironmentVariables([string]$key.GetValue('ImagePath', ''))
                if ($image -match '^\s*"([^"]+?\.exe)"' -or $image -match '^\s*([^"]+?\.exe)(\s|$)') {
                    $dir = Split-Path -Parent $Matches[1]
                    if ($dir) { return (ConvertTo-OrbitAvPath $dir) }
                }
            } finally { $key.Close() }
        }
    } catch { }
    return (ConvertTo-OrbitAvPath (Join-Path $env:ProgramFiles 'Mesh Agent'))
}

function Get-OrbitAvAllowPaths {
    # The folders Orbit asks Windows Security to skip, in this order: the program folder (scripts, tray app, updater),
    # the data folder's compiled-code cache and update download folder (SYSTEM + Administrators only), and the
    # MeshCentral agent's folder (remote help). Never the data folder itself: its idle\ and clip\ subfolders let normal
    # users create files.
    param(
        [string]$ProgramDir = (Join-Path $env:ProgramFiles 'Orbit'),
        [string]$DataDir = (Join-Path $env:ProgramData 'Orbit'),
        [string]$MeshDir
    )
    if (-not $MeshDir) { $MeshDir = Get-OrbitAvMeshDir }
    $out = New-Object System.Collections.Generic.List[string]
    foreach ($p in @($ProgramDir, (Join-Path $DataDir 'cache'), (Join-Path $DataDir 'update'), $MeshDir)) {
        $n = ConvertTo-OrbitAvPath $p
        if ($n -and -not ($out | Where-Object { $_ -ieq $n })) { $out.Add($n) }
    }
    return $out.ToArray()
}

function Test-OrbitAvAdminOnly {
    # True when only SYSTEM, Administrators and TrustedInstaller can put files into -Path (or, while it doesn't exist
    # yet, into the nearest folder above it that does). A drive root, a link, or an ACL that can't be read: $false.
    param([Parameter(Mandatory = $true)][string]$Path)
    try {
        $p = ConvertTo-OrbitAvPath $Path
        if (-not $p -or $p.Length -le 3) { return $false }
        $dir = New-Object IO.DirectoryInfo($p)
        while (-not $dir.Exists) {
            if ($null -eq $dir.Parent) { return $false }
            $dir = $dir.Parent
        }
        if ($dir.FullName.Length -le 3) { return $false }   # never a whole drive
        if ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint) { return $false }
        $acl = $dir.GetAccessControl([Security.AccessControl.AccessControlSections]::Access)
        foreach ($r in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
            if ($r.AccessControlType -ne [Security.AccessControl.AccessControlType]::Allow) { continue }
            if ($script:OrbitAvTrustedSids -contains $r.IdentityReference.Value) { continue }
            if (([int64]$r.FileSystemRights -band $script:OrbitAvWriteMask) -ne 0) { return $false }
        }
        return $true
    } catch { return $false }
}

function Get-OrbitAvDefenderInfo {
    # Microsoft Defender Antivirus on this PC: present (the cmdlets answer), mode (Normal / Passive Mode / ...),
    # real-time protection, Tamper Protection. present $false when Defender is not there or not running.
    $out = [ordered]@{ present = $false; mode = $null; real_time = $null; tamper_protected = $null }
    try {
        $s = Get-MpComputerStatus -ErrorAction Stop
        $out.present = $true
        if ($s.PSObject.Properties['AMRunningMode'] -and $s.AMRunningMode) { $out.mode = ([string]$s.AMRunningMode).Substring(0, [math]::Min(40, ([string]$s.AMRunningMode).Length)) }
        if ($s.PSObject.Properties['RealTimeProtectionEnabled'] -and $null -ne $s.RealTimeProtectionEnabled) { $out.real_time = [bool]$s.RealTimeProtectionEnabled }
        if ($s.PSObject.Properties['IsTamperProtected'] -and $null -ne $s.IsTamperProtected) { $out.tamper_protected = [bool]$s.IsTamperProtected }
        if ($out.mode -and $out.mode -match '^(?i)not running') { $out.present = $false }
    } catch { }
    return $out
}

function Get-OrbitAvExclusionList {
    # Windows Security's folder exclusions: @{ Readable; Paths }. Readable $false when Windows hides them ("N/A: Must be
    # an administrator to view exclusions", or the policy that hides them from local administrators).
    $out = [ordered]@{ Readable = $false; Paths = @() }
    try {
        $pref = Get-MpPreference -ErrorAction Stop
        $list = @()
        if ($pref.PSObject.Properties['ExclusionPath'] -and $null -ne $pref.ExclusionPath) { $list = @($pref.ExclusionPath | Where-Object { $_ }) }
        if (@($list | Where-Object { ([string]$_) -match '^\s*N/A' }).Count -gt 0) { return $out }
        $out.Readable = $true
        $out.Paths = @($list | ForEach-Object { [string]$_ })
    } catch { }
    return $out
}

function Invoke-OrbitAvMpCmdCheck {
    # Asks Defender itself whether -Path is excluded (MpCmdRun.exe -CheckExclusion, Defender platform 4.18.2111 and
    # later; needs admin or SYSTEM): $true / $false, $null when it can't tell.
    param([Parameter(Mandatory = $true)][string]$Path)
    try {
        $exe = $null
        $plat = Join-Path $env:ProgramData 'Microsoft\Windows Defender\Platform'
        if (Test-Path -LiteralPath $plat) {
            $newest = @(Get-ChildItem -LiteralPath $plat -Directory -ErrorAction Stop | Sort-Object -Property Name -Descending | Select-Object -First 1)
            if ($newest.Count -gt 0) { $c = Join-Path $newest[0].FullName 'MpCmdRun.exe'; if (Test-Path -LiteralPath $c) { $exe = $c } }
        }
        if (-not $exe) { $c = Join-Path $env:ProgramFiles 'Windows Defender\MpCmdRun.exe'; if (Test-Path -LiteralPath $c) { $exe = $c } }
        if (-not $exe) { return $null }
        $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
        try { $text = (@(& $exe -CheckExclusion -path $Path 2>$null) -join ' ') } finally { $ErrorActionPreference = $old }
        if ($text -match '(?i)\bnot excluded\b') { return $false }
        if ($text -match '(?i)\bis excluded\b') { return $true }
    } catch { }
    return $null
}

function Test-OrbitAvPathExcluded {
    # Is -Path in -List (Get-OrbitAvExclusionList)? An exclusion of the folder itself or of a folder above it counts.
    # $true / $false; with an unreadable list Defender is asked (Invoke-OrbitAvMpCmdCheck), $null when it can't tell.
    param([Parameter(Mandatory = $true)][string]$Path, $List)
    $p = ConvertTo-OrbitAvPath $Path
    if (-not $p) { return $null }
    if ($null -eq $List -or -not $List.Readable) { return (Invoke-OrbitAvMpCmdCheck -Path $p) }
    foreach ($e in @($List.Paths)) {
        $x = ConvertTo-OrbitAvPath ([string]$e -replace '\\\*$', '')
        if (-not $x) { continue }
        if ($p -ieq $x -or $p.StartsWith($x.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) { return $true }
    }
    return $false
}

function Get-OrbitAvPolicyBlock {
    # 'policy' when Group Policy / MDM makes Defender ignore exclusions made on the PC (DisableLocalAdminMerge = 1);
    # else $null.
    try {
        $k = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey($script:OrbitAvPolicyKey)
        if ($k) {
            try { $v = $k.GetValue('DisableLocalAdminMerge', $null) } finally { $k.Close() }
            if ($null -ne $v -and [int]$v -eq 1) { return 'policy' }
        }
    } catch { }
    return $null
}

function Get-OrbitAvOtherProducts {
    # Antivirus programs other than Microsoft Defender registered in Windows Security Center (workstations; Windows
    # Server has no Security Center: none). @{ name; enabled; up_to_date } each, enabled ones first.
    $list = @()
    try {
        foreach ($p in @(Get-CimInstance -Namespace 'root/SecurityCenter2' -ClassName AntiVirusProduct -OperationTimeoutSec 5 -ErrorAction Stop)) {
            $name = ([string]$p.displayName).Trim()
            if (-not $name -or $name -match '(?i)^(windows|microsoft) defender') { continue }
            $st = [int]$p.productState
            $list += [pscustomobject][ordered]@{
                name       = $name.Substring(0, [math]::Min(120, $name.Length))
                enabled    = (((($st -shr 8) -band 0xFF) -band 0x10) -ne 0)
                up_to_date = ((($st -band 0xFF) -band 0x10) -eq 0)
            }
        }
    } catch { }
    return @($list | Sort-Object -Property @{ Expression = { -not $_.enabled } }, name)
}

function Read-OrbitAvState {
    # defender.json as an object; $null when missing or unreadable.
    param([string]$DataDir = (Join-Path $env:ProgramData 'Orbit'))
    try {
        $f = Join-Path $DataDir $script:OrbitAvStateFile
        if (-not (Test-Path -LiteralPath $f -PathType Leaf)) { return $null }
        if ((Get-Item -LiteralPath $f).Length -gt 64KB) { return $null }
        return ([IO.File]::ReadAllText($f).TrimStart([char]0xFEFF) | ConvertFrom-Json)
    } catch { return $null }
}

function Write-OrbitAvState {
    param([string]$DataDir, $State)
    try {
        $f = Join-Path $DataDir $script:OrbitAvStateFile
        $json = ConvertTo-Json -InputObject $State -Depth 5 -Compress
        [IO.File]::WriteAllText($f, $json, (New-Object Text.UTF8Encoding($false)))
        return $true
    } catch { Write-OrbitAvLog "Windows Security: could not write $($script:OrbitAvStateFile): $($_.Exception.Message)" 'WARN'; return $false }
}

function Get-OrbitAvStateList {
    # One string-array property of a defender.json object (missing / $null -> empty).
    param($State, [string]$Name)
    if ($null -eq $State) { return @() }
    $p = $State.PSObject.Properties[$Name]
    if (-not $p -or $null -eq $p.Value) { return @() }
    return @(@($p.Value) | ForEach-Object { [string]$_ } | Where-Object { $_ })
}

function Get-OrbitAvAddError {
    # Add-MpPreference's error -> reason: no_defender (service off / not there), tamper_protection, not_admin, error.
    param([string]$Message)
    if ($Message -match '(?i)0x800106ba|service.*(not running|stopped)|not (installed|available)|Invalid class|Invalid namespace') { return 'no_defender' }
    if ($Message -match '(?i)tamper') { return 'tamper_protection' }
    if ($Message -match '(?i)0x80070005|access is denied|access denied|permission') { return 'not_admin' }
    return 'error'
}

function Set-OrbitDefenderExclusion {
    # Adds the -Paths that are missing, then checks every one. Returns the new defender.json content:
    # status yes (all there) | blocked (added, but not there: Tamper Protection / policy) | no_defender | unknown
    # (Windows hides the list and Defender could not be asked) | no (refused for a folder users can write); reason.
    # added_by_orbit: every path this or an earlier run added (only those are removed on -Uninstall).
    param([string[]]$Paths, $Previous)
    $now = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
    $added = New-Object System.Collections.Generic.List[string]
    foreach ($a in (Get-OrbitAvStateList $Previous 'added_by_orbit')) { if (-not ($added | Where-Object { $_ -ieq $a })) { $added.Add($a) } }
    $def = Get-OrbitAvDefenderInfo
    $state = [ordered]@{
        version = 1; choice = 'on'; status = 'unknown'; reason = $null; detail = $null
        paths = @($Paths); missing = @(); refused = @(); added_by_orbit = @(); checked_at = $now
        defender = $def; other_av = @(Get-OrbitAvOtherProducts)
    }
    if (-not $def.present) {
        $state.status = 'no_defender'
        $state.detail = 'Microsoft Defender Antivirus is not running on this PC (another antivirus may be in charge).'
        $state.added_by_orbit = $added.ToArray()
        return $state
    }
    $want = New-Object System.Collections.Generic.List[string]
    $refused = New-Object System.Collections.Generic.List[string]
    foreach ($p in @($Paths)) {
        if (Test-OrbitAvAdminOnly -Path $p) { $want.Add($p) } else { $refused.Add($p) }
    }
    $state.refused = $refused.ToArray()
    $before = Get-OrbitAvExclusionList
    $toAdd = @($want | Where-Object { (Test-OrbitAvPathExcluded -Path $_ -List $before) -ne $true })
    $addError = $null
    if ($toAdd.Count -gt 0) {
        try {
            Add-MpPreference -ExclusionPath $toAdd -ErrorAction Stop
            foreach ($a in $toAdd) { if (-not ($added | Where-Object { $_ -ieq $a })) { $added.Add($a) } }
        } catch { $addError = [string]$_.Exception.Message }
    }
    # Check: read the list again (or ask Defender) for every wanted folder.
    $after = Get-OrbitAvExclusionList
    $missing = New-Object System.Collections.Generic.List[string]
    $unknown = 0
    foreach ($p in $want) {
        $r = Test-OrbitAvPathExcluded -Path $p -List $after
        if ($r -eq $false) { $missing.Add($p) } elseif ($null -eq $r) { $unknown++ }
    }
    $state.missing = $missing.ToArray()
    # A path that never got in was not added by Orbit (nothing to remove later).
    $state.added_by_orbit = @($added | Where-Object { $cand = $_; -not ($missing | Where-Object { $_ -ieq $cand }) })
    if ($addError) {
        $state.reason = Get-OrbitAvAddError $addError
        $state.status = $(if ($state.reason -eq 'no_defender') { 'no_defender' } else { 'blocked' })
        $state.detail = $addError.Substring(0, [math]::Min(300, $addError.Length))
    } elseif ($missing.Count -gt 0) {
        # "Appeared to succeed" but is not there: a policy, else Tamper Protection.
        $state.status = 'blocked'
        $pol = Get-OrbitAvPolicyBlock
        $state.reason = $(if ($pol) { $pol } elseif ($def.tamper_protected) { 'tamper_protection' } else { 'unknown' })
    } elseif ($unknown -gt 0 -and $unknown -eq $want.Count) {
        $state.status = 'unknown'; $state.reason = 'hidden'
    } elseif ($want.Count -eq 0) {
        $state.status = 'no'; $state.reason = 'users_can_write'
    } else {
        $state.status = 'yes'
    }
    return $state
}

function Test-OrbitAvOwnFolder {
    # True for a folder Orbit may have added: under Program Files (Orbit's program folder, the MeshCentral agent's) or
    # under Orbit's data folder. A defender.json naming anything else is not believed (nothing else is ever removed).
    param([string]$Path, [string]$DataDir = (Join-Path $env:ProgramData 'Orbit'))
    $p = ConvertTo-OrbitAvPath $Path
    if (-not $p) { return $false }
    foreach ($root in @($env:ProgramFiles, $DataDir)) {
        $r = ConvertTo-OrbitAvPath $root
        if ($r -and $p.StartsWith($r.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) { return $true }
    }
    return $false
}

function Remove-OrbitDefenderExclusion {
    # Removes exactly the exclusions an Orbit install added (defender.json added_by_orbit, only Orbit's own kind of
    # folder) and checks them. Returns the paths still there.
    param($State, [string]$DataDir = (Join-Path $env:ProgramData 'Orbit'))
    $paths = @(Get-OrbitAvStateList $State 'added_by_orbit' | Where-Object { Test-OrbitAvOwnFolder -Path $_ -DataDir $DataDir })
    if ($paths.Count -eq 0) { return @() }
    try { Remove-MpPreference -ExclusionPath $paths -ErrorAction Stop }
    catch { Write-OrbitAvLog "Windows Security: removing Orbit's folders from the allowed list failed: $($_.Exception.Message)" 'WARN' }
    $after = Get-OrbitAvExclusionList
    return @($paths | Where-Object { (Test-OrbitAvPathExcluded -Path $_ -List $after) -eq $true })
}

function Invoke-OrbitDefenderStep {
    # The installer's one call (Install-Orbit.ps1). -Mode Install: add Orbit's folders to Windows Security's allowed list
    # and check them (-Skip: the admin said no: Orbit's own earlier exclusions are removed; -Upgrade keeps the choice
    # an earlier install made). -Mode Uninstall: remove exactly what Orbit added. Logs plain lines ("Windows Security:
    # ..."), writes defender.json, never throws and never fails the install. Needs admin or SYSTEM.
    param(
        [ValidateSet('Install', 'Uninstall')][string]$Mode = 'Install',
        [switch]$Skip,
        [switch]$Upgrade,
        [string]$ProgramDir = (Join-Path $env:ProgramFiles 'Orbit'),
        [string]$DataDir = (Join-Path $env:ProgramData 'Orbit'),
        [string]$MeshService = 'Mesh Agent'
    )
    try {
        # defender.json is believed only from Orbit's own data folder (made by SYSTEM or an administrator; the
        # installer's check, security review B7): a folder a normal user made could name other exclusions.
        if ((Get-Command -Name Test-OrbitDataDirOurs -CommandType Function -ErrorAction SilentlyContinue) -and -not (Test-OrbitDataDirOurs)) {
            Write-OrbitAvLog 'Windows Security: the data folder is not Orbit''s own; its record is not used' 'WARN'
            $prev = $null
        } else { $prev = Read-OrbitAvState -DataDir $DataDir }
        if ($Mode -eq 'Uninstall') {
            $n = @(Get-OrbitAvStateList $prev 'added_by_orbit' | Where-Object { Test-OrbitAvOwnFolder -Path $_ -DataDir $DataDir }).Count
            if ($n -eq 0) { Write-OrbitAvLog 'Windows Security: no Orbit folders on the allowed list; nothing to remove'; return }
            $left = @(Remove-OrbitDefenderExclusion -State $prev -DataDir $DataDir)
            if ($left.Count -eq 0) { Write-OrbitAvLog "Windows Security: Orbit's $n folder(s) removed from the allowed list" }
            else { Write-OrbitAvLog ("Windows Security: still on the allowed list (remove by hand in Windows Security > Virus & threat protection > Exclusions): " + ($left -join '; ')) 'WARN' }
            return
        }
        $choiceOff = [bool]$Skip
        if ($Upgrade -and -not $Skip -and $null -ne $prev -and $prev.PSObject.Properties['choice'] -and [string]$prev.choice -eq 'off') { $choiceOff = $true }
        $paths = @(Get-OrbitAvAllowPaths -ProgramDir $ProgramDir -DataDir $DataDir -MeshDir (Get-OrbitAvMeshDir -Service $MeshService))
        if ($choiceOff) {
            $left = @(Remove-OrbitDefenderExclusion -State $prev -DataDir $DataDir)
            $now = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
            $st = [ordered]@{
                version = 1; choice = 'off'; status = 'off'; reason = 'skipped'; detail = $null; paths = $paths; missing = @()
                refused = @(); added_by_orbit = @($left); checked_at = $now
                defender = (Get-OrbitAvDefenderInfo); other_av = @(Get-OrbitAvOtherProducts)
            }
            [void](Write-OrbitAvState -DataDir $DataDir -State $st)
            Write-OrbitAvLog "Windows Security: Orbit's folders are not added to the allowed list (switched off for this PC)"
            return
        }
        $st = Set-OrbitDefenderExclusion -Paths $paths -Previous $prev
        [void](Write-OrbitAvState -DataDir $DataDir -State $st)
        foreach ($r in @($st.refused)) { Write-OrbitAvLog "Windows Security: $r is not added: normal users can write into it" 'WARN' }
        $others = @($st.other_av | Where-Object { $_.enabled } | ForEach-Object { $_.name })
        switch ($st.status) {
            'yes' { Write-OrbitAvLog ("Windows Security: Orbit's folders are on the allowed list (checked): " + (@($st.paths | Where-Object { $st.refused -notcontains $_ }) -join '; ')) }
            'blocked' {
                $why = switch ($st.reason) {
                    'policy' { 'a Group Policy makes Windows Security ignore exclusions made on this PC' }
                    'tamper_protection' { 'Tamper Protection does not allow changes made on this PC' }
                    'not_admin' { 'Windows refused the change (access denied)' }
                    default { 'Windows did not keep the change' }
                }
                Write-OrbitAvLog "Windows Security: Orbit's folders could NOT be added ($why). Add them by hand or through the policy; see docs/setup/antivirus-allow-pc-helper.md. The install continues." 'WARN'
            }
            'no_defender' { Write-OrbitAvLog 'Windows Security: Microsoft Defender Antivirus is not running here; nothing added' }
            'unknown' { Write-OrbitAvLog 'Windows Security: Orbit''s folders were added, but Windows hides the list, so it could not be checked' 'WARN' }
            default { Write-OrbitAvLog "Windows Security: nothing added ($($st.reason))" 'WARN' }
        }
        if ($others.Count -gt 0) { Write-OrbitAvLog ("Antivirus on this PC: " + ($others -join ', ') + '. Allow PC Helper there too (docs/setup/antivirus-allow-pc-helper.md).') }
    } catch {
        Write-OrbitAvLog "Windows Security: step skipped ($($_.Exception.Message)); the install continues" 'WARN'
    }
}
