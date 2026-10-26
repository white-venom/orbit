# OrbitDefender.ps1 - Windows Security (Microsoft Defender Antivirus) and Orbit's own folders (T11). Functions only.
# Dot-sourced by:
#   - installer\Install-Orbit.ps1 (elevated): Invoke-OrbitDefenderStep adds Orbit's folders to Windows Security's
#     allowed list (exclusions), checks that they really are there, takes off any that became unsafe, and removes
#     Orbit's own again on -Uninstall;
#   - collectors\antivirus.ps1 (orbit.antivirus, as SYSTEM): is the exclusion in place and still safe, other antivirus.
# Windows PowerShell 5.1, never throws out of the public functions.
#
# Only documented, legitimate settings: Add-MpPreference / Remove-MpPreference -ExclusionPath for exactly Orbit's own
# folders. No process exclusions (never powershell.exe), no extension or wildcard exclusions, no other Defender setting
# is ever changed; Defender, Tamper Protection and SmartScreen are never turned off. The folders:
#   C:\Program Files\Orbit, C:\ProgramData\Orbit\cache, C:\ProgramData\Orbit\update, and the MeshCentral agent's folder
#   only when its .msh names Orbit's server (mesh.orbit or an Orbit address): never another MeshCentral agent.
# A folder is added only when it is safe: never a drive root, Windows, the Program Files / ProgramData / Users folders
# themselves or anything in a user profile; its owner is not a normal user; no normal user can write into it or into a
# subfolder (else it would be a place to hide files from the antivirus). Every run checks again and takes off the ones
# that became unsafe. Every change is checked afterwards with Defender itself (MpCmdRun -CheckExclusion, else the
# list): Tamper Protection or a policy can make it "appear to succeed" without effect, and with the policy that makes
# Defender ignore exclusions made on the PC the result is always "blocked by policy". The result goes to
# C:\ProgramData\Orbit\defender.json (SYSTEM + Administrators only), which Orbit Setup and the collector read.

function Invoke-OrbitAvWmi {
    # Agent 0.7.8 (O139): a WMI read with a hard time limit (OrbitCommon's Invoke-OrbitWmi) when OrbitCommon is loaded
    # (the collector); in the installer, which doesn't load it, the read runs here as before. Throws when it fails.
    param([string]$What, [scriptblock]$Script, [int]$TimeoutSec = 8, [string]$Command)
    if (Get-Command Invoke-OrbitWmi -CommandType Function -ErrorAction SilentlyContinue) {
        return (Invoke-OrbitWmi -What $What -Script $Script -TimeoutSec $TimeoutSec -Command $Command)
    }
    return (& $Script)
}

$script:OrbitAvStateFile = 'defender.json'
$script:OrbitAvPolicyKey = 'SOFTWARE\Policies\Microsoft\Windows Defender'
# Always allowed to write: SYSTEM, Administrators, TrustedInstaller (plus the direct members of the local Administrators
# group and Windows service SIDs, S-1-5-80-*). CREATOR OWNER / OWNER RIGHTS only pass rights on to whoever could create
# a file anyway (covered by the other entries).
$script:OrbitAvBaseTrusted = @('S-1-5-18', 'S-1-5-32-544', 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464')
$script:OrbitAvCreatorSids = @('S-1-3-0', 'S-1-3-4')
# Owners that make a folder unsafe: groups of normal users (Everyone, Authenticated Users, Users, INTERACTIVE, Guests,
# ANONYMOUS, NETWORK, REMOTE INTERACTIVE) and this PC's own accounts that are not administrators.
$script:OrbitAvLowSids = @('S-1-1-0', 'S-1-5-11', 'S-1-5-32-545', 'S-1-5-4', 'S-1-5-32-546', 'S-1-5-7', 'S-1-5-2', 'S-1-5-14')
# Rights that let an account put or change files in a folder: create files / folders (0x2, 0x4), delete the folder or
# a file in it (0x10000, FILE_DELETE_CHILD 0x40), change permissions (WriteDAC 0x40000), take ownership (WriteOwner
# 0x80000), generic write / all.
$script:OrbitAvWriteMask = 0x2 -bor 0x4 -bor 0x40 -bor 0x10000 -bor 0x40000 -bor 0x80000 -bor 0x10000000 -bor 0x40000000
# The same for a folder ABOVE the excluded one (its parents up to the drive root): creating files there is normal
# (C:\ProgramData), but deleting or replacing the excluded folder, or changing the parent's permissions, is not.
$script:OrbitAvAncestorMask = 0x40 -bor 0x10000 -bor 0x40000 -bor 0x80000 -bor 0x10000000 -bor 0x40000000
$script:OrbitAvMeshHosts = @('mesh.orbit')
# The MeshCentral agent's program in its folder (case does not matter); Orbit's renamed copy, if one is ever set up, goes here.
$script:OrbitAvMeshPrograms = @('MeshAgent.exe')
$script:OrbitAvCache = @{}
# Set by an -Mode Uninstall run that could not take every exclusion off: the installer keeps defender.json then.
$script:OrbitAvKeepState = $false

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

function Test-OrbitAvUnder {
    # True when -Path is -Root or inside it.
    param([string]$Path, [string]$Root)
    $p = ConvertTo-OrbitAvPath $Path; $r = ConvertTo-OrbitAvPath $Root
    if (-not $p -or -not $r) { return $false }
    return ($p -ieq $r) -or $p.StartsWith($r.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)
}

function Get-OrbitAvForbiddenReason {
    # Folders Orbit never asks Windows Security to skip, whatever their permissions: a drive root or a network path,
    # Windows and everything in it, the Program Files / ProgramData / Users folders themselves, anything in a user
    # profile. $null for any other folder.
    param([string]$Path)
    $p = ConvertTo-OrbitAvPath $Path
    if (-not $p) { return 'not_a_folder' }
    if ($p.Length -le 3 -or $p.StartsWith('\\')) { return 'drive_root' }
    if ($env:SystemRoot -and (Test-OrbitAvUnder $p $env:SystemRoot)) { return 'system_folder' }
    $usersDir = if ($env:PUBLIC) { Split-Path -Parent $env:PUBLIC } else { Join-Path $env:SystemDrive 'Users' }
    foreach ($top in @($env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:ProgramW6432, $env:ProgramData, $usersDir)) {
        $t = ConvertTo-OrbitAvPath $top
        if ($t -and $p -ieq $t) { return 'top_folder' }
    }
    if ($usersDir -and (Test-OrbitAvUnder $p $usersDir)) { return 'user_folder' }
    return $null
}

function Get-OrbitAvAdminMembers {
    # SIDs of the direct members of the local Administrators group (the installer's list when it has one). Cached.
    if ($script:OrbitAvCache.ContainsKey('admins')) { return $script:OrbitAvCache['admins'] }
    $sids = @()
    if (Get-Command -Name Get-TrustedOwnerSids -CommandType Function -ErrorAction SilentlyContinue) {
        try { $sids = @(Get-TrustedOwnerSids) } catch { $sids = @() }
    } else {
        try {
            $name = (New-Object Security.Principal.SecurityIdentifier('S-1-5-32-544')).Translate([Security.Principal.NTAccount]).Value.Split('\')[-1]
            $group = [ADSI]("WinNT://./{0},group" -f $name)
            foreach ($m in @($group.psbase.Invoke('Members'))) {
                $bytes = $m.GetType().InvokeMember('objectSid', 'GetProperty', $null, $m, $null)
                if ($bytes) { $sids += (New-Object Security.Principal.SecurityIdentifier([byte[]]$bytes, 0)).Value }
            }
        } catch { }
    }
    $script:OrbitAvCache['admins'] = @($sids | Where-Object { $_ } | Select-Object -Unique)
    return $script:OrbitAvCache['admins']
}

function Get-OrbitAvTrustedWriters {
    # Accounts whose write rights never make a folder unsafe.
    return @($script:OrbitAvBaseTrusted + @(Get-OrbitAvAdminMembers) | Select-Object -Unique)
}

function Get-OrbitAvUntrustedOwners {
    # Owners that make a folder unsafe: normal-user groups and this PC's own accounts that are not local administrators
    # (an owner can always change a folder's permissions). Domain accounts can't be checked here and are not listed.
    if ($script:OrbitAvCache.ContainsKey('badOwners')) { return $script:OrbitAvCache['badOwners'] }
    $bad = @($script:OrbitAvLowSids)
    $admins = @(Get-OrbitAvAdminMembers)
    try {
        foreach ($u in @(Invoke-OrbitAvWmi -What 'root/cimv2:Win32_UserAccount' -TimeoutSec 10 -Script { Get-CimInstance -ClassName Win32_UserAccount -Filter 'LocalAccount=True' -OperationTimeoutSec 10 -ErrorAction Stop })) {
            $sid = [string]$u.SID
            if ($sid -and $admins -notcontains $sid) { $bad += $sid }
        }
    } catch { }
    $script:OrbitAvCache['badOwners'] = @($bad | Select-Object -Unique)
    return $script:OrbitAvCache['badOwners']
}

function Test-OrbitAvAclSafe {
    # One folder's owner and access rules: $null when safe, else 'owner' (a normal user owns it) or 'users_can_write'
    # (an account other than SYSTEM, Administrators, TrustedInstaller, a local administrator or a Windows service may
    # create, change or delete files there, or change its permissions). -ExplicitOnly: only the folder's own entries
    # (its inherited ones were checked on the folder above). Rules: IdentityReference (a SID), FileSystemRights,
    # AccessControlType, IsInherited.
    # -Ancestor: a folder above the excluded one: only the rights that let an account delete or replace the folder below
    # or change this folder's permissions count (not creating files), and entries that pass on to children only are skipped.
    param([string]$Owner, $Rules, [switch]$ExplicitOnly, [switch]$Ancestor, [string[]]$Writers, [string[]]$BadOwners)
    if (-not $Owner) { return 'unreadable' }
    if (@($BadOwners) -contains $Owner) { return 'owner' }
    $mask = if ($Ancestor) { $script:OrbitAvAncestorMask } else { $script:OrbitAvWriteMask }
    foreach ($r in @($Rules)) {
        if ($null -eq $r -or [string]$r.AccessControlType -ne 'Allow') { continue }
        if ($ExplicitOnly -and $r.IsInherited) { continue }
        if ($Ancestor -and $r.PSObject.Properties['PropagationFlags'] -and (([int]$r.PropagationFlags -band 2) -ne 0)) { continue }   # InheritOnly
        $id = $r.IdentityReference
        $sid = if ($id -is [string]) { $id } else { [string]$id.Value }
        if (@($Writers) -contains $sid -or $script:OrbitAvCreatorSids -contains $sid -or $sid -like 'S-1-5-80-*') { continue }
        if (([int64]$r.FileSystemRights -band $mask) -ne 0) { return 'users_can_write' }
    }
    return $null
}

function Test-OrbitAvFolderAcl {
    param([IO.DirectoryInfo]$Dir, [switch]$ExplicitOnly, [switch]$Ancestor)
    $acl = $Dir.GetAccessControl([Security.AccessControl.AccessControlSections]'Owner, Access')
    $owner = $null
    try { $owner = $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value } catch { }
    $rules = $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])
    return Test-OrbitAvAclSafe -Owner $owner -Rules $rules -ExplicitOnly:$ExplicitOnly -Ancestor:$Ancestor -Writers (Get-OrbitAvTrustedWriters) -BadOwners (Get-OrbitAvUntrustedOwners)
}

function Test-OrbitAvAncestors {
    # The folders above -Start (inclusive, up to the drive root): $null when none is a junction / symbolic link, owned
    # by a normal user, or open for a normal user to delete from, replace or re-permission; else link | owner |
    # users_can_write | unreadable (a retargeted junction or a user-writable parent would move the excluded folder).
    param([IO.DirectoryInfo]$Start)
    for ($up = $Start; $null -ne $up; $up = $up.Parent) {
        if ($up.Attributes -band [IO.FileAttributes]::ReparsePoint) { return 'link' }
        $why = Test-OrbitAvFolderAcl -Dir $up -Ancestor
        if ($why) { return $why }
    }
    return $null
}

function Get-OrbitAvFolderSafety {
    # Is -Path safe to leave unscanned? $null = yes; else why not: drive_root | system_folder | top_folder | user_folder
    # (never these) | link (the folder or a subfolder is a junction / symbolic link) | owner | users_can_write |
    # unreadable. A folder that doesn't exist yet: the nearest folder above it decides (whoever can write there could
    # make it). The folders ABOVE it, up to the drive root, are checked too (a junction, a normal user as owner, or
    # rights to delete / replace / re-permission there would move the excluded folder). Subfolders are checked (folders
    # only, -MaxDepth levels, at most -MaxFolders): a tree that is deeper or bigger than that is 'unreadable', never safe.
    param([string]$Path, [int]$MaxDepth = 6, [int]$MaxFolders = 400)
    try {
        $forbidden = Get-OrbitAvForbiddenReason $Path
        if ($forbidden) { return $forbidden }
        $dir = New-Object IO.DirectoryInfo((ConvertTo-OrbitAvPath $Path))
        if (-not $dir.Exists) {
            $up = $dir.Parent
            while ($null -ne $up -and -not $up.Exists) { $up = $up.Parent }
            if ($null -eq $up -or $up.FullName.Length -le 3) { return 'drive_root' }
            if ($up.Attributes -band [IO.FileAttributes]::ReparsePoint) { return 'link' }
            $why = Test-OrbitAvFolderAcl -Dir $up
            if ($why) { return $why }
            return (Test-OrbitAvAncestors -Start $up.Parent)
        }
        if ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint) { return 'link' }
        $why = Test-OrbitAvFolderAcl -Dir $dir
        if ($why) { return $why }
        $why = Test-OrbitAvAncestors -Start $dir.Parent
        if ($why) { return $why }
        $queue = New-Object System.Collections.Queue
        $queue.Enqueue(@($dir, 0))
        $seen = 0
        while ($queue.Count -gt 0) {
            $item = $queue.Dequeue()
            if ([int]$item[1] -ge $MaxDepth) {
                if (@($item[0].GetDirectories()).Count -gt 0) { return 'unreadable' }   # not looked at: not "safe"
                continue
            }
            foreach ($c in $item[0].GetDirectories()) {
                $seen++
                if ($seen -gt $MaxFolders) { return 'unreadable' }
                if ($c.Attributes -band [IO.FileAttributes]::ReparsePoint) { return 'link' }
                $why = Test-OrbitAvFolderAcl -Dir $c -ExplicitOnly
                if ($why) { return $why }
                $queue.Enqueue(@($c, ([int]$item[1] + 1)))
            }
        }
        return $null
    } catch { return 'unreadable' }
}

function Test-OrbitAvAdminOnly {
    # True when -Path is safe to leave unscanned (Get-OrbitAvFolderSafety says nothing against it).
    param([Parameter(Mandatory = $true)][string]$Path)
    return ($null -eq (Get-OrbitAvFolderSafety -Path $Path))
}

function Read-OrbitAvMeshHosts {
    # The server host names in a MeshCentral agent's .msh ("MeshServer=wss://mesh.orbit:8443/agent.ashx", several may
    # be listed with commas), lower case. Nothing else from the file is read.
    param([string]$Path)
    $out = @()
    try {
        if (-not $Path -or -not (Test-Path -LiteralPath $Path -PathType Leaf) -or (Get-Item -LiteralPath $Path).Length -gt 64KB) { return $out }
        foreach ($line in [IO.File]::ReadAllLines($Path)) {
            if ($line -notmatch '^\s*MeshServer\s*=\s*(.*?)\s*$') { continue }
            foreach ($s in ($Matches[1] -split ',')) {
                if ($s.Trim() -match '^wss?://\[?([A-Za-z0-9.\-:]+?)\]?(?::\d{1,5})?(/|$)') { $out += $Matches[1].ToLowerInvariant() }
            }
        }
    } catch { }
    return @($out | Select-Object -Unique)
}

function Get-OrbitAvMeshInfo {
    # The MeshCentral agent's folder and whether it is Orbit's: @{ dir; ours; reason; server }. ours only when the
    # service's program is MeshAgent in its own folder under Program Files (never Program Files itself or Windows) and
    # the .msh next to it names ONLY Orbit's servers (mesh.orbit or one of -OrbitHosts: one foreign server in the list
    # is enough to refuse) and the program is MeshAgent.exe (or a name in -ProgramNames). reason: ours | not_installed |
    # bad_service | bad_folder | no_program | not_meshagent | no_msh | not_orbit_mesh. -ImagePath / -ProgramFilesRoots
    # are for the tests.
    param([string]$Service = 'Mesh Agent', [string[]]$OrbitHosts, [string]$ImagePath, [string[]]$ProgramFilesRoots, [string[]]$ProgramNames = $script:OrbitAvMeshPrograms)
    $out = [ordered]@{ dir = $null; ours = $false; reason = 'not_installed'; server = $null }
    try {
        if (-not $ImagePath) {
            $key = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey("SYSTEM\CurrentControlSet\Services\$Service")
            if (-not $key) { return $out }
            try { $ImagePath = [Environment]::ExpandEnvironmentVariables([string]$key.GetValue('ImagePath', '')) } finally { $key.Close() }
        }
        $exe = $null
        if ($ImagePath -match '^\s*"([^"]+?\.exe)"' -or $ImagePath -match '^\s*([^"]+?\.exe)(\s|$)') { $exe = $Matches[1] }
        if (-not $exe) { $out.reason = 'bad_service'; return $out }
        $dir = ConvertTo-OrbitAvPath (Split-Path -Parent $exe)
        $out.dir = $dir
        $roots = if ($ProgramFilesRoots) { $ProgramFilesRoots } else { @($env:ProgramFiles, ${env:ProgramFiles(x86)}) }
        $inRoot = @($roots | Where-Object { $_ -and (Test-OrbitAvUnder $dir $_) -and ($dir -ine (ConvertTo-OrbitAvPath $_)) }).Count -gt 0
        if (-not $inRoot -or (Get-OrbitAvForbiddenReason $dir)) { $out.reason = 'bad_folder'; return $out }
        if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { $out.reason = 'no_program'; return $out }
        $leaf = [IO.Path]::GetFileName($exe)
        if (@($ProgramNames | Where-Object { $_ -and $_ -ieq $leaf }).Count -eq 0) { $out.reason = 'not_meshagent'; return $out }
        $hosts = @(Read-OrbitAvMeshHosts ([IO.Path]::ChangeExtension($exe, '.msh')))
        if ($hosts.Count -eq 0) { $out.reason = 'no_msh'; return $out }
        $out.server = $hosts[0]
        $known = @($script:OrbitAvMeshHosts + @($OrbitHosts) | Where-Object { $_ } | ForEach-Object { ([string]$_).Trim().ToLowerInvariant() })
        $foreign = @($hosts | Where-Object { $known -notcontains $_ })
        if ($foreign.Count -eq 0) { $out.ours = $true; $out.reason = 'ours' }
        else { $out.reason = 'not_orbit_mesh'; $out.server = $foreign[0] }
    } catch { $out.reason = 'bad_service' }
    return $out
}

function Get-OrbitAvAllowPaths {
    # The folders Orbit asks Windows Security to skip, in this order: the program folder (scripts, tray app, updater),
    # the data folder's compiled-code cache and update download folder (SYSTEM + Administrators only), and -MeshDir
    # (give it only when Get-OrbitAvMeshInfo says the MeshCentral agent is Orbit's). Never the data folder itself: its
    # idle\ and clip\ subfolders let normal users create files.
    param(
        [string]$ProgramDir = (Join-Path $env:ProgramFiles 'Orbit'),
        [string]$DataDir = (Join-Path $env:ProgramData 'Orbit'),
        [string]$MeshDir
    )
    $out = New-Object System.Collections.Generic.List[string]
    foreach ($p in @($ProgramDir, (Join-Path $DataDir 'cache'), (Join-Path $DataDir 'update'), $MeshDir)) {
        $n = ConvertTo-OrbitAvPath $p
        if ($n -and -not ($out | Where-Object { $_ -ieq $n })) { $out.Add($n) }
    }
    return $out.ToArray()
}

function Get-OrbitAvDefenderInfo {
    # Microsoft Defender Antivirus on this PC: present (the cmdlets answer), mode (Normal / Passive Mode / ...),
    # real-time protection, Tamper Protection. present $false when Defender is not there or not running.
    $out = [ordered]@{ present = $false; mode = $null; real_time = $null; tamper_protected = $null }
    try {
        $s = Invoke-OrbitAvWmi -What 'Get-MpComputerStatus' -Command 'Get-MpComputerStatus' -Script { Get-MpComputerStatus -ErrorAction Stop } | Select-Object -First 1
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
        $pref = Invoke-OrbitAvWmi -What 'Get-MpPreference' -Command 'Get-MpPreference' -Script { Get-MpPreference -ErrorAction Stop } | Select-Object -First 1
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
    # Is -Path excluded? -Effective: Defender's own answer first (Invoke-OrbitAvMpCmdCheck), then the list. Without it:
    # the list only (a quick look), Defender asked only when the list is hidden. An exclusion of the folder itself or
    # of a folder above it counts. $true / $false; $null when it can't be told.
    param([Parameter(Mandatory = $true)][string]$Path, $List, [switch]$Effective)
    $p = ConvertTo-OrbitAvPath $Path
    if (-not $p) { return $null }
    if ($Effective) {
        $r = Invoke-OrbitAvMpCmdCheck -Path $p
        if ($null -ne $r) { return [bool]$r }
    }
    if ($null -eq $List -or -not $List.Readable) {
        if ($Effective) { return $null }
        return (Invoke-OrbitAvMpCmdCheck -Path $p)
    }
    foreach ($e in @($List.Paths)) {
        $x = ConvertTo-OrbitAvPath ([string]$e -replace '\\\*$', '')
        if (-not $x) { continue }
        if (Test-OrbitAvUnder $p $x) { return $true }
    }
    return $false
}

function Test-OrbitAvPathListed {
    # Is there an exclusion for exactly this folder (not one above it)? $true / $false; with a hidden list Defender is
    # asked (its answer also counts a folder above); $null when it can't be told.
    param([Parameter(Mandatory = $true)][string]$Path, $List)
    $p = ConvertTo-OrbitAvPath $Path
    if (-not $p) { return $null }
    if ($null -eq $List -or -not $List.Readable) { return (Invoke-OrbitAvMpCmdCheck -Path $p) }
    foreach ($e in @($List.Paths)) {
        $x = ConvertTo-OrbitAvPath ([string]$e -replace '\\\*$', '')
        if ($x -and $x -ieq $p) { return $true }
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
        foreach ($p in @(Invoke-OrbitAvWmi -What 'root/SecurityCenter2:AntiVirusProduct' -TimeoutSec 5 -Script { Get-CimInstance -Namespace 'root/SecurityCenter2' -ClassName AntiVirusProduct -OperationTimeoutSec 5 -ErrorAction Stop })) {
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

function Test-OrbitAvOwnFolder {
    # True for a folder Orbit may have added: in Program Files (Orbit's program folder, the MeshCentral agent's) or in
    # Orbit's data folder, never a forbidden one. A defender.json naming anything else is not believed.
    param([string]$Path, [string]$DataDir = (Join-Path $env:ProgramData 'Orbit'))
    $p = ConvertTo-OrbitAvPath $Path
    if (-not $p -or (Get-OrbitAvForbiddenReason $p)) { return $false }
    foreach ($root in @($env:ProgramFiles, ${env:ProgramFiles(x86)}, $DataDir)) {
        $r = ConvertTo-OrbitAvPath $root
        if ($r -and $p.StartsWith($r.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) { return $true }
    }
    return $false
}

function Get-OrbitAvFixedPaths {
    # Orbit's fixed folders (always removed at uninstall, also without a defender.json): the program folder and the
    # data folder's cache and update folders.
    param([string]$ProgramDir = (Join-Path $env:ProgramFiles 'Orbit'), [string]$DataDir = (Join-Path $env:ProgramData 'Orbit'))
    return @(Get-OrbitAvAllowPaths -ProgramDir $ProgramDir -DataDir $DataDir)
}

function Remove-OrbitAvPaths {
    # Remove-MpPreference for these paths; returns the ones still on the list afterwards. Only an entry for the folder
    # itself counts as "left": an administrator's own exclusion of a folder above it is not Orbit's and stays (when
    # Windows hides the list, Defender is asked and can't tell the two apart).
    param([string[]]$Paths)
    $Paths = @($Paths | Where-Object { $_ })
    if ($Paths.Count -eq 0) { return @() }
    try { Remove-MpPreference -ExclusionPath $Paths -ErrorAction Stop }
    catch { Write-OrbitAvLog "Windows Security: taking Orbit's folders off the allowed list failed: $($_.Exception.Message)" 'WARN' }
    $after = Get-OrbitAvExclusionList
    return @($Paths | Where-Object { (Test-OrbitAvPathListed -Path $_ -List $after) -eq $true })
}

function Set-OrbitDefenderExclusion {
    # One run: checks every folder in -Paths (Get-OrbitAvFolderSafety), takes off the earlier Orbit exclusions that are
    # no longer safe or wanted, adds the safe ones that are missing, then asks Defender for each. Returns the new
    # defender.json: status yes | blocked (Tamper Protection / policy / refused) | no_defender | unknown (Defender
    # could not tell for every folder) | no (no folder was safe); allowed (the safe folders), refused + refused_why,
    # pruned, missing, unknown, added_by_orbit (every folder an Orbit run added; uninstall removes them).
    param([string[]]$Paths, $Previous, [string]$DataDir = (Join-Path $env:ProgramData 'Orbit'), $Mesh)
    $now = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
    $def = Get-OrbitAvDefenderInfo
    $state = [ordered]@{
        version = 2; choice = 'on'; status = 'unknown'; reason = $null; detail = $null
        paths = @($Paths); allowed = @(); refused = @(); refused_why = [ordered]@{}; pruned = @(); missing = @(); unknown = @()
        added_by_orbit = @(); mesh = $Mesh; policy = $false; checked_at = $now
        defender = $def; other_av = @(Get-OrbitAvOtherProducts)
    }
    $safe = New-Object System.Collections.Generic.List[string]
    $refused = New-Object System.Collections.Generic.List[string]
    foreach ($p in @($Paths)) {
        $why = Get-OrbitAvFolderSafety -Path $p
        if ($why) { $refused.Add($p); $state.refused_why[$p] = $why } else { $safe.Add($p) }
    }
    $state.allowed = $safe.ToArray()
    $state.refused = $refused.ToArray()
    $added = New-Object System.Collections.Generic.List[string]
    foreach ($a in (Get-OrbitAvStateList $Previous 'added_by_orbit')) {
        if ((Test-OrbitAvOwnFolder -Path $a -DataDir $DataDir) -and -not ($added | Where-Object { $_ -ieq $a })) { $added.Add($a) }
    }
    if (-not $def.present) {
        $state.status = 'no_defender'
        $state.detail = 'Microsoft Defender Antivirus is not running on this PC (another antivirus may be in charge).'
        $state.added_by_orbit = $added.ToArray()
        return $state
    }
    # Earlier Orbit exclusions that are no longer safe (or no longer wanted): taken off.
    $prune = @($added | Where-Object { $cand = $_; -not ($safe | Where-Object { $_ -ieq $cand }) })
    if ($prune.Count -gt 0) {
        $still = @(Remove-OrbitAvPaths -Paths $prune)
        $state.pruned = @($prune | Where-Object { $still -notcontains $_ })
        foreach ($g in $state.pruned) { [void]$added.Remove($g) }
    }
    $pol = Get-OrbitAvPolicyBlock
    if ($pol) {
        # Defender ignores exclusions made on the PC: nothing is added, and it is never "yes".
        $state.policy = $true; $state.status = 'blocked'; $state.reason = $pol; $state.missing = $safe.ToArray()
        $state.added_by_orbit = $added.ToArray()
        return $state
    }
    if ($safe.Count -eq 0) {
        $state.status = 'no'; $state.reason = 'users_can_write'
        $state.added_by_orbit = $added.ToArray()
        return $state
    }
    $before = Get-OrbitAvExclusionList
    $toAdd = @($safe | Where-Object { (Test-OrbitAvPathExcluded -Path $_ -List $before) -ne $true })
    $addError = $null
    if ($toAdd.Count -gt 0) {
        try {
            Add-MpPreference -ExclusionPath $toAdd -ErrorAction Stop
            foreach ($a in $toAdd) { if (-not ($added | Where-Object { $_ -ieq $a })) { $added.Add($a) } }
        } catch { $addError = [string]$_.Exception.Message }
    }
    # Check each folder with Defender itself (then the list).
    $after = Get-OrbitAvExclusionList
    $missing = New-Object System.Collections.Generic.List[string]
    $unknown = New-Object System.Collections.Generic.List[string]
    foreach ($p in $safe) {
        $r = Test-OrbitAvPathExcluded -Path $p -List $after -Effective
        if ($r -eq $false) { $missing.Add($p) } elseif ($null -eq $r) { $unknown.Add($p) }
    }
    $state.missing = $missing.ToArray()
    $state.unknown = $unknown.ToArray()
    # A folder that never got in was not added by Orbit (nothing to remove later).
    $state.added_by_orbit = @($added | Where-Object { $cand = $_; -not ($missing | Where-Object { $_ -ieq $cand }) })
    if ($addError) {
        $state.reason = Get-OrbitAvAddError $addError
        $state.status = $(if ($state.reason -eq 'no_defender') { 'no_defender' } else { 'blocked' })
        $state.detail = $addError.Substring(0, [math]::Min(300, $addError.Length))
    } elseif ($missing.Count -gt 0) {
        # "Appeared to succeed" but Defender does not have it: Tamper Protection, else unknown.
        $state.status = 'blocked'
        $state.reason = $(if ($def.tamper_protected) { 'tamper_protection' } else { 'unknown' })
    } elseif ($unknown.Count -gt 0) {
        $state.status = 'unknown'; $state.reason = 'hidden'   # partly or wholly unknown: never "yes"
    } else {
        $state.status = 'yes'
    }
    return $state
}

function Invoke-OrbitDefenderStep {
    # The installer's call (Install-Orbit.ps1). -Mode Install: add Orbit's safe folders to Windows Security's allowed
    # list, take off the ones that became unsafe, check them (-Skip: the admin said no: Orbit's own earlier exclusions
    # are removed; -Upgrade keeps the choice an earlier install made; -AfterMesh: the second call after the MeshCentral
    # agent's install, which only acts when that agent is Orbit's and not on the list yet). -Mode Uninstall: remove
    # Orbit's exclusions (the ones defender.json names, and the fixed folders also without it). Logs plain lines
    # ("Windows Security: ..."), writes defender.json, never throws and never fails the install. Needs admin or SYSTEM.
    param(
        [ValidateSet('Install', 'Uninstall')][string]$Mode = 'Install',
        [switch]$Skip,
        [switch]$Upgrade,
        [switch]$AfterMesh,
        [string]$ProgramDir = (Join-Path $env:ProgramFiles 'Orbit'),
        [string]$DataDir = (Join-Path $env:ProgramData 'Orbit'),
        [string]$MeshService = 'Mesh Agent',
        [string[]]$OrbitHosts
    )
    try {
        # defender.json is believed only from Orbit's own data folder (made by SYSTEM or an administrator; the
        # installer's check, security review B7): a folder a normal user made could name other exclusions.
        if ((Get-Command -Name Test-OrbitDataDirOurs -CommandType Function -ErrorAction SilentlyContinue) -and -not (Test-OrbitDataDirOurs)) {
            Write-OrbitAvLog 'Windows Security: the data folder is not Orbit''s own; its record is not used' 'WARN'
            $prev = $null; $dirOurs = $false
        } else { $prev = Read-OrbitAvState -DataDir $DataDir; $dirOurs = $true }
        if ($Mode -eq 'Uninstall') {
            $cands = New-Object System.Collections.Generic.List[string]
            $fixed = @(Get-OrbitAvFixedPaths -ProgramDir $ProgramDir -DataDir $DataDir)
            if ($null -eq $prev) { $fixed += (Join-Path $env:ProgramFiles 'Mesh Agent') }   # no record: Orbit's usual folders
            foreach ($p in @(Get-OrbitAvStateList $prev 'added_by_orbit') + $fixed) {
                $n = ConvertTo-OrbitAvPath $p
                if ($n -and (Test-OrbitAvOwnFolder -Path $n -DataDir $DataDir) -and -not ($cands | Where-Object { $_ -ieq $n })) { $cands.Add($n) }
            }
            $list = Get-OrbitAvExclusionList
            $script:OrbitAvKeepState = $false
            # Only an entry for the folder itself is Orbit's (an administrator's exclusion of a parent folder is not).
            $present = @($cands | Where-Object { (Test-OrbitAvPathListed -Path $_ -List $list) -ne $false })
            if ($present.Count -eq 0) { Write-OrbitAvLog 'Windows Security: no Orbit folders on the allowed list; nothing to remove'; return }
            $left = @(Remove-OrbitAvPaths -Paths $present)
            if ($left.Count -eq 0) { Write-OrbitAvLog "Windows Security: Orbit's $($present.Count) folder(s) removed from the allowed list" }
            else {
                # Keep the record (the uninstall keeps defender.json while $script:OrbitAvKeepState is set): a later
                # uninstall with this or a newer package can still take them off; ProgramData\Orbit stays excluded until then.
                $keep = [ordered]@{ version = 2; choice = 'off'; status = 'removal_pending'; reason = 'remove_failed'; added_by_orbit = @($left)
                    checked_at = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture) }
                if ($dirOurs -and (Write-OrbitAvState -DataDir $DataDir -State $keep)) { $script:OrbitAvKeepState = $true }
                Write-OrbitAvLog ("Windows Security: still on the allowed list; remove them by hand (Windows Security > Virus & threat protection > Manage settings > Exclusions) or uninstall again with this or a newer package: " + ($left -join '; ') + $(if ($script:OrbitAvKeepState) { ". $($script:OrbitAvStateFile) is kept in $DataDir so that a later uninstall can finish this." } else { '' })) 'WARN'
            }
            return
        }
        $choiceOff = [bool]$Skip
        if ($Upgrade -and -not $Skip -and $null -ne $prev -and $prev.PSObject.Properties['choice'] -and [string]$prev.choice -eq 'off') { $choiceOff = $true }
        $mesh = Get-OrbitAvMeshInfo -Service $MeshService -OrbitHosts $OrbitHosts
        if ($AfterMesh) {
            # Only for a MeshCentral agent that is Orbit's and not on the list from the first call.
            if ($choiceOff -or -not $mesh.ours) { return }
            if (@(Get-OrbitAvStateList $prev 'allowed' | Where-Object { $_ -ieq $mesh.dir }).Count -gt 0) { return }
        }
        $paths = @(Get-OrbitAvAllowPaths -ProgramDir $ProgramDir -DataDir $DataDir -MeshDir $(if ($mesh.ours) { $mesh.dir } else { $null }))
        if ($choiceOff) {
            $left = @(Remove-OrbitAvPaths -Paths @(Get-OrbitAvStateList $prev 'added_by_orbit' | Where-Object { Test-OrbitAvOwnFolder -Path $_ -DataDir $DataDir }))
            $now = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
            # The safe folders are still worked out: Orbit Setup shows them for another antivirus.
            $safe = @(); $refused = @(); $why = [ordered]@{}
            foreach ($p in $paths) { $w = Get-OrbitAvFolderSafety -Path $p; if ($w) { $refused += $p; $why[$p] = $w } else { $safe += $p } }
            $st = [ordered]@{
                version = 2; choice = 'off'; status = 'off'; reason = 'skipped'; detail = $null; paths = $paths; allowed = @($safe)
                refused = @($refused); refused_why = $why; pruned = @(); missing = @(); unknown = @(); added_by_orbit = @($left)
                mesh = $mesh; policy = [bool](Get-OrbitAvPolicyBlock); checked_at = $now
                defender = (Get-OrbitAvDefenderInfo); other_av = @(Get-OrbitAvOtherProducts)
            }
            [void](Write-OrbitAvState -DataDir $DataDir -State $st)
            Write-OrbitAvLog "Windows Security: Orbit's folders are not added to the allowed list (switched off for this PC)"
            return
        }
        $st = Set-OrbitDefenderExclusion -Paths $paths -Previous $prev -DataDir $DataDir -Mesh $mesh
        [void](Write-OrbitAvState -DataDir $DataDir -State $st)
        if ($mesh.dir -and -not $mesh.ours) {
            $why = switch ($mesh.reason) {
                'not_orbit_mesh' { "it is not Orbit's (its server is $($mesh.server))" }
                'no_msh' { 'its settings file (.msh) names no server' }
                'bad_folder' { 'it is not in a folder of its own under Program Files' }
                'not_meshagent' { 'its program is not MeshAgent.exe' }
                default { "it can't be checked ($($mesh.reason))" }
            }
            Write-OrbitAvLog "Windows Security: the MeshCentral agent in $($mesh.dir) is not added: $why" 'WARN'
        }
        foreach ($r in @($st.refused)) { Write-OrbitAvLog "Windows Security: $r is not added: $($st.refused_why[$r]) (only folders that normal users can't write into are added)" 'WARN' }
        foreach ($r in @($st.pruned)) { Write-OrbitAvLog "Windows Security: $r taken off the allowed list (no longer safe or no longer Orbit's)" 'WARN' }
        $others = @($st.other_av | Where-Object { $_.enabled } | ForEach-Object { $_.name })
        switch ($st.status) {
            'yes' { Write-OrbitAvLog ("Windows Security: Orbit's folders are on the allowed list (checked): " + (@($st.allowed) -join '; ')) }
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
            'unknown' { Write-OrbitAvLog 'Windows Security: Orbit''s folders were added, but Windows could not confirm every one' 'WARN' }
            default { Write-OrbitAvLog "Windows Security: nothing added ($($st.reason))" 'WARN' }
        }
        if ($others.Count -gt 0) { Write-OrbitAvLog ("Antivirus on this PC: " + ($others -join ', ') + '. Allow PC Helper there too (docs/setup/antivirus-allow-pc-helper.md).') }
    } catch {
        Write-OrbitAvLog "Windows Security: step skipped ($($_.Exception.Message)); the install continues" 'WARN'
    }
}
