# OrbitPrivateFolder.ps1
# Private folders for Orbit secrets on this PC (docs/security-review.md, C1): pulled VM backups, release bundles and
# installer zips with the Zabbix key, DPAPI files. Private = only the running account, SYSTEM (S-1-5-18) and
# Administrators (S-1-5-32-544), full control, inheritance off. SIDs only, so it works on any Windows language.
# Dot-source it:  . (Join-Path $PSScriptRoot 'OrbitPrivateFolder.ps1')                              (infra\host)
#                 . (Join-Path (Split-Path -Parent $PSScriptRoot) 'host\OrbitPrivateFolder.ps1')   (infra\tools)
# Windows PowerShell 5.1, no modules. No Set-StrictMode here (it would change the caller's); strict-mode safe.
#
#   New-OrbitPrivateFolder -Path X     create X locked, or lock it when others can open it (throws when it can't)
#   Test-OrbitPathIsPrivate -Path X    $true / $false
#   Get-OrbitPrivateFolderProblem      what is open, as @{ Path; Who } objects

function Resolve-OrbitFullPath {
    param([Parameter(Mandatory = $true)][string]$Path)
    try { return $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Path) } catch { return $Path }
}

function Get-OrbitPrivateSids {
    # The only accounts a private folder gives access to: the running account, SYSTEM, Administrators.
    return @([Security.Principal.WindowsIdentity]::GetCurrent().User.Value, 'S-1-5-18', 'S-1-5-32-544')
}

function Get-OrbitSidLabel {
    param([string]$Sid)
    try { return (New-Object Security.Principal.SecurityIdentifier($Sid)).Translate([Security.Principal.NTAccount]).Value } catch { return $Sid }
}

function Test-OrbitBroadSid {
    # Groups that stand for "other people" on this PC or on another machine: Everyone, Users, Authenticated Users,
    # INTERACTIVE, NETWORK, BATCH, SERVICE, ANONYMOUS, REMOTE INTERACTIVE LOGON, This Organization, Local account,
    # LOCAL, CONSOLE LOGON, Guests, Power Users, Remote Desktop Users, all app packages, and a domain's
    # Users / Guests / Computers.
    param([string]$Sid)
    $groups = @('S-1-1-0', 'S-1-5-32-545', 'S-1-5-11', 'S-1-5-4', 'S-1-5-2', 'S-1-5-3', 'S-1-5-6', 'S-1-5-7', 'S-1-5-14',
        'S-1-5-15', 'S-1-5-113', 'S-1-2-0', 'S-1-2-1', 'S-1-5-32-546', 'S-1-5-32-547', 'S-1-5-32-555', 'S-1-15-2-1', 'S-1-15-2-2')
    return (($groups -contains $Sid) -or ($Sid -match '^S-1-5-21-\d+-\d+-\d+-(513|514|515)$'))
}

function Test-OrbitAdminSid {
    # SYSTEM, the Administrators group or one of its members: they can open everything on this PC anyway.
    param([string]$Sid)
    if ($Sid -eq 'S-1-5-18' -or $Sid -eq 'S-1-5-32-544') { return $true }
    try {
        return (@(Get-LocalGroupMember -SID 'S-1-5-32-544' -ErrorAction Stop | Where-Object { $_.SID -and $_.SID.Value -eq $Sid }).Count -gt 0)
    } catch { return $false }
}

function Get-OrbitHostAccountSids {
    # The Orbit operator and service accounts named in <VmRoot>\control\host-setup.json (written by the elevated
    # Setup-OrbitHost.ps1, which gives both access to the whole VM folder), else the local service account 'orbitsvc'.
    # They may KEEP the access they have on a private folder (they already reach every secret through the VM folder);
    # they are never added. The file counts only when an admin owns it (a user can't plant names).
    param([string]$VmRoot = 'E:\Orbit-VM')
    $names = @()
    try {
        $f = Join-Path $VmRoot 'control\host-setup.json'
        if (Test-Path -LiteralPath $f -PathType Leaf) {
            $owner = (Get-Acl -LiteralPath $f).GetOwner([Security.Principal.SecurityIdentifier])
            if ($owner -and (Test-OrbitAdminSid $owner.Value)) {
                $j = [IO.File]::ReadAllText($f) | ConvertFrom-Json
                foreach ($p in 'operatorUser', 'serviceUser') {
                    if ($j.PSObject.Properties[$p] -and $j.$p) { $names += [string]$j.$p }
                }
            }
        }
    } catch { $names = @() }
    if ($names.Count -eq 0) { $names = @('orbitsvc') }
    $sids = @()
    foreach ($n in $names) {
        try { $sids += (New-Object Security.Principal.NTAccount($env:COMPUTERNAME, $n)).Translate([Security.Principal.SecurityIdentifier]).Value } catch { }
    }
    return $sids
}

function Test-OrbitNetworkPath {
    # $true for \\server\share\... and for drive letters mapped to a share.
    param([Parameter(Mandatory = $true)][string]$Path)
    $full = Resolve-OrbitFullPath $Path
    if ($full -match '^\\\\\?\\UNC\\') { return $true }
    if ($full -match '^\\\\[?.]\\') { $full = $full.Substring(4) }
    if ($full -match '^\\\\') { return $true }
    if ($full -match '^([A-Za-z]):') {
        try { return ((New-Object IO.DriveInfo($Matches[1])).DriveType -eq [IO.DriveType]::Network) } catch { return $false }
    }
    return $false
}

function Get-OrbitPathAccessProblem {
    # Who else can open ONE file or folder: one text per allow entry (and the owner) that is not the running account,
    # SYSTEM, Administrators or one of -AllowSid. Nothing = private. -Broad (a folder on another machine, whose own
    # accounts this PC can't tell apart): only groups such as Everyone, Users or Authenticated Users count.
    [CmdletBinding()]
    param([Parameter(Mandatory = $true)][string]$Path, [string[]]$AllowSid = @(), [switch]$Broad)
    $ok = @(Get-OrbitPrivateSids) + @($AllowSid | Where-Object { $_ })
    try { $acl = Get-Acl -LiteralPath $Path -ErrorAction Stop } catch { return @("unknown accounts (its permissions can't be read: $($_.Exception.Message))") }
    if ($acl.GetSecurityDescriptorSddlForm([Security.AccessControl.AccessControlSections]::Access) -match 'NO_ACCESS_CONTROL') {
        return @('everyone (it has no permissions at all, e.g. a FAT/exFAT drive)')
    }
    $out = @()
    foreach ($rule in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
        if ($rule.AccessControlType -ne [Security.AccessControl.AccessControlType]::Allow) { continue }
        $sid = $rule.IdentityReference.Value
        $bad = if ($Broad) { Test-OrbitBroadSid $sid } else { $ok -notcontains $sid }
        if ($bad) { $out += ('{0} ({1})' -f (Get-OrbitSidLabel $sid), $rule.FileSystemRights) }
    }
    if (-not $Broad) {
        $owner = $acl.GetOwner([Security.Principal.SecurityIdentifier])
        if (-not $owner) { $out += 'unknown owner' }
        elseif ($ok -notcontains $owner.Value -and -not (Test-OrbitAdminSid $owner.Value)) { $out += ('owner {0}' -f (Get-OrbitSidLabel $owner.Value)) }
    }
    return $out
}

function Get-OrbitTreeItem {
    # Everything below a folder, without going into links (a junction inside could point anywhere).
    param([Parameter(Mandatory = $true)][string]$Path)
    $todo = New-Object System.Collections.Generic.Queue[string]
    $todo.Enqueue($Path)
    while ($todo.Count -gt 0) {
        foreach ($c in @(Get-ChildItem -LiteralPath $todo.Dequeue() -Force -ErrorAction Stop)) {
            $c
            if ($c.PSIsContainer -and -not ($c.Attributes -band [IO.FileAttributes]::ReparsePoint)) { $todo.Enqueue($c.FullName) }
        }
    }
}

function Get-OrbitPrivateFolderProblem {
    # Every open spot of a folder (with -Recurse also of everything inside, links not followed), as objects
    # @{ Path; Who }. Nothing = private. Throws when the folder is missing.
    [CmdletBinding()]
    param([Parameter(Mandatory = $true)][string]$Path, [string[]]$AllowSid = @(), [switch]$Recurse, [switch]$Broad)
    $full = Resolve-OrbitFullPath $Path
    $link = 'a link (junction or symbolic link) that can point anywhere'
    $out = @()
    $item = Get-Item -LiteralPath $full -Force -ErrorAction Stop
    $isLink = [bool]($item.Attributes -band [IO.FileAttributes]::ReparsePoint)
    if ($isLink) { $out += [pscustomobject]@{ Path = $full; Who = $link } }
    foreach ($w in @(Get-OrbitPathAccessProblem -Path $full -AllowSid $AllowSid -Broad:$Broad)) { $out += [pscustomobject]@{ Path = $full; Who = $w } }
    if ($Recurse -and $item.PSIsContainer -and -not $isLink) {
        foreach ($c in @(Get-OrbitTreeItem $full)) {
            if ($c.Attributes -band [IO.FileAttributes]::ReparsePoint) { $out += [pscustomobject]@{ Path = $c.FullName; Who = $link }; continue }
            foreach ($w in @(Get-OrbitPathAccessProblem -Path $c.FullName -AllowSid $AllowSid -Broad:$Broad)) { $out += [pscustomobject]@{ Path = $c.FullName; Who = $w } }
        }
    }
    return $out
}

function Test-OrbitPathIsPrivate {
    # $true when only the running account, SYSTEM, Administrators (and -AllowSid) can open $Path (with -Recurse:
    # everything inside too). $false when it is open, missing or can't be checked.
    [CmdletBinding()]
    param([Parameter(Mandatory = $true)][string]$Path, [string[]]$AllowSid = @(), [switch]$Recurse)
    try { return (@(Get-OrbitPrivateFolderProblem -Path $Path -AllowSid $AllowSid -Recurse:$Recurse).Count -eq 0) } catch { return $false }
}

function Format-OrbitOpenList {
    # "BUILTIN\Users (ReadAndExecute, Synchronize), ..." for the folder itself, plus a count of open items inside.
    param([object[]]$Open, [string]$Root)
    $top = @($Open | Where-Object { $_.Path -eq $Root } | ForEach-Object { $_.Who } | Select-Object -Unique)
    $inner = @($Open | Where-Object { $_.Path -ne $Root })
    $text = if ($top.Count -gt 0) { $top -join ', ' } else { 'nobody else' }
    if ($inner.Count -gt 0) {
        $n = @($inner | ForEach-Object { $_.Path } | Select-Object -Unique).Count
        $text += "; $n file(s)/folder(s) inside by " + (@($inner | ForEach-Object { $_.Who } | Select-Object -Unique | Select-Object -First 4) -join ', ')
    }
    return $text
}

function New-OrbitPrivateDirectorySecurity {
    # Running account + SYSTEM + Administrators, full control, passed on to files and folders inside; inheritance off.
    $sec = New-Object Security.AccessControl.DirectorySecurity
    $sec.SetAccessRuleProtection($true, $false)
    $inherit = [Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit'
    foreach ($sid in Get-OrbitPrivateSids) {
        $sec.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule((New-Object Security.Principal.SecurityIdentifier($sid)),
            [Security.AccessControl.FileSystemRights]::FullControl, $inherit, [Security.AccessControl.PropagationFlags]::None,
            [Security.AccessControl.AccessControlType]::Allow)))
    }
    return $sec
}

function Set-OrbitPrivateAcl {
    # Replaces the permissions of one folder or file: the running account, SYSTEM and Administrators get full control,
    # inheritance is off (a folder passes them on to what is created inside). Allow entries of -KeepSid stay as they
    # were. When another account owns it, the running account takes ownership (else that owner could open it again).
    [CmdletBinding()]
    param([Parameter(Mandatory = $true)][string]$Path, [string[]]$KeepSid = @())
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction Stop
    $isDir = [bool]$item.PSIsContainer
    $mine = @(Get-OrbitPrivateSids)
    $keepIds = @($KeepSid | Where-Object { $_ -and $mine -notcontains $_ })
    $keep = @()
    if ($keepIds.Count -gt 0) {
        foreach ($rule in (Get-Acl -LiteralPath $item.FullName).GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
            if ($rule.AccessControlType -eq [Security.AccessControl.AccessControlType]::Allow -and $keepIds -contains $rule.IdentityReference.Value) { $keep += $rule }
        }
    }
    if ($isDir) {
        $sec = New-OrbitPrivateDirectorySecurity
    } else {
        $sec = New-Object Security.AccessControl.FileSecurity
        $sec.SetAccessRuleProtection($true, $false)
        foreach ($sid in $mine) {
            $sec.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule((New-Object Security.Principal.SecurityIdentifier($sid)),
                [Security.AccessControl.FileSystemRights]::FullControl, [Security.AccessControl.AccessControlType]::Allow)))
        }
    }
    foreach ($rule in $keep) {
        $sec.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($rule.IdentityReference, $rule.FileSystemRights,
            $rule.InheritanceFlags, $rule.PropagationFlags, [Security.AccessControl.AccessControlType]::Allow)))
    }
    if ($isDir) { [IO.Directory]::SetAccessControl($item.FullName, $sec) } else { [IO.File]::SetAccessControl($item.FullName, $sec) }
    $owner = (Get-Acl -LiteralPath $item.FullName).GetOwner([Security.Principal.SecurityIdentifier])
    if (-not $owner -or (($mine + $keepIds) -notcontains $owner.Value -and -not (Test-OrbitAdminSid $owner.Value))) {
        $o = if ($isDir) { New-Object Security.AccessControl.DirectorySecurity } else { New-Object Security.AccessControl.FileSecurity }
        $o.SetOwner([Security.Principal.WindowsIdentity]::GetCurrent().User)
        if ($isDir) { [IO.Directory]::SetAccessControl($item.FullName, $o) } else { [IO.File]::SetAccessControl($item.FullName, $o) }
    }
}

function New-OrbitPrivateFolder {
    <#
      Makes $Path a folder that only the running account, SYSTEM and Administrators can open. Call it before any
      secret is written there.
      - Missing: created locked in the same call (missing parent folders too), so it is never open, not even briefly.
      - Open (another account or group in its permissions, another owner; with -Recurse also anything inside): its
        permissions are replaced (inheritance off) and everything inside is locked too. The result says what was open.
      - Open with -NoFix, a link, on another machine, or the fix fails (only the owner or an admin can change
        permissions): throws with a clear message, so the caller writes nothing there.
      -AllowSid: accounts that may keep the access they have (e.g. the Orbit service account); they are never added.
      Returns @{ Path; Created; Fixed; Open (what was open); Items (files/folders inside it locked); Message }.
    #>
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [string[]]$AllowSid = @(),
        [switch]$Recurse,
        [switch]$NoFix
    )
    $full = Resolve-OrbitFullPath $Path
    $me = (Get-OrbitPrivateSids)[0]
    $who = "only $(Get-OrbitSidLabel $me), SYSTEM and Administrators"
    $howTo = "icacls `"$full`" /inheritance:r /grant:r `"*$($me):(OI)(CI)F`" `"*S-1-5-18:(OI)(CI)F`" `"*S-1-5-32-544:(OI)(CI)F`""
    $r = [pscustomobject]@{ Path = $full; Created = $false; Fixed = $false; Open = @(); Items = 0; Message = '' }
    if (Test-OrbitNetworkPath $full) {
        throw "$full is on another machine: Orbit can't lock it from here, so no secret is written there. Use a folder on this PC."
    }
    if (-not (Test-Path -LiteralPath $full)) {
        [void][IO.Directory]::CreateDirectory($full, (New-OrbitPrivateDirectorySecurity))
        $r.Created = $true
        $r.Message = "Created $full ($who can open it)."
    }
    if (-not (Test-Path -LiteralPath $full -PathType Container)) { throw "$full is not a folder." }
    $open = @(Get-OrbitPrivateFolderProblem -Path $full -AllowSid $AllowSid -Recurse:$Recurse)
    if ($open.Count -eq 0) { return $r }
    $r.Open = $open
    $summary = Format-OrbitOpenList $open $full
    $links = @($open | Where-Object { $_.Who -like 'a link*' })
    if ($links.Count -gt 0) {
        throw "$($links[0].Path) is a link (junction or symbolic link) that can point anywhere. Use a real folder (or remove the link), then run again. No secret was written there."
    }
    if ($NoFix) {
        throw "$full can be opened by $summary. No secret is written there. Use a private folder, or lock this one (its owner or an admin): $howTo"
    }
    try {
        if (@(Get-OrbitPathAccessProblem -Path $full -AllowSid $AllowSid).Count -gt 0) { Set-OrbitPrivateAcl -Path $full -KeepSid $AllowSid }
        foreach ($c in @(Get-OrbitTreeItem $full)) {
            if ($c.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "It holds a link (junction or symbolic link): $($c.FullName)." }
            if (@(Get-OrbitPathAccessProblem -Path $c.FullName -AllowSid $AllowSid).Count -gt 0) {
                Set-OrbitPrivateAcl -Path $c.FullName -KeepSid $AllowSid
                $r.Items = $r.Items + 1
            }
        }
    } catch {
        throw "$full can be opened by $summary, and it could not be locked ($($_.Exception.Message)). Only its owner or an admin can change its permissions: $howTo. No secret was written there."
    }
    $left = @(Get-OrbitPrivateFolderProblem -Path $full -AllowSid $AllowSid -Recurse)
    if ($left.Count -gt 0) { throw "$full is still open after locking it: $(Format-OrbitOpenList $left $full). No secret was written there." }
    $r.Fixed = $true
    $inside = if ($r.Items -gt 0) { "; $($r.Items) file(s)/folder(s) inside were locked too" } else { '' }
    $r.Message = "$full could be opened by $summary. It is now locked ($who, inheritance off$inside)."
    return $r
}
