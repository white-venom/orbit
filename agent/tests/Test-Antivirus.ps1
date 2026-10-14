#Requires -Version 5.1
<#
.SYNOPSIS
    T11 tests: Windows Security's allowed list for Orbit's own folders (collectors\OrbitDefender.ps1), the orbit.antivirus
    collector (collectors\antivirus.ps1) and the session helper without VBScript. No admin rights, no change to the PC.

.DESCRIPTION
    1. OrbitDefender.ps1 with FAKE Defender cmdlets (Get-MpComputerStatus, Get-MpPreference, Add-MpPreference,
       Remove-MpPreference and the MpCmdRun check as functions in this script, so the real ones are never called):
       folder safety (forbidden folders, owner, users' write rights, subfolders, links), the MeshCentral agent only when
       its .msh names Orbit's server, add + check with Defender first, "appears to succeed" (Tamper Protection), the
       "ignore local exclusions" policy, partly unknown, pruning folders that became unsafe, the -Skip / -Upgrade /
       -AfterMesh runs, uninstall of Orbit's own and fixed folders (also without defender.json), defender.json.
    2. The collector's functions with fake Defender events (1116 / 1117 / 5007), secrets masked, the report (also
       "unsafe" and "blocked by policy"), and one real run of the collector.
    3. The installer's call sites and the session helper's launcher: Orbit.exe only when it is current and really starts,
       else the hidden PowerShell (no .vbs left anywhere).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File agent\tests\Test-Antivirus.ps1
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$Agent = Split-Path -Parent $PSScriptRoot
$Repo = Split-Path -Parent $Agent
$Collector = Join-Path $Agent 'collectors\antivirus.ps1'
$Installer = Join-Path $Agent 'installer\Install-Orbit.ps1'
# Not under %TEMP%: every folder in a user profile is refused outright (user_folder), so the other rules could not be
# seen. A normal user may create folders in C:\ProgramData; this one is removed at the end.
$Root = Join-Path $env:ProgramData ('orbit-av-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $Root | Out-Null
$script:Results = New-Object System.Collections.Generic.List[object]

function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Test = $Name; Result = $(if ($Ok) { 'PASS' } else { 'FAIL' }); Detail = $Detail })
    Write-Host ('{0}  {1}  {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}

try {
    # ------------------------------------------------------------ 0. parse
    $bad = @()
    foreach ($f in @((Join-Path $Agent 'collectors\OrbitDefender.ps1'), $Collector, $Installer, (Join-Path $Agent 'updater\SessionRelaunch.ps1'), (Join-Path $Agent 'helper\OrbitSessionHelper.ps1'), $PSCommandPath)) {
        $tok = $null; $errs = $null
        [void][Management.Automation.Language.Parser]::ParseFile($f, [ref]$tok, [ref]$errs)
        if ($errs -and @($errs).Count) { $bad += ('{0}: {1}' -f (Split-Path -Leaf $f), @($errs)[0].Message) }
    }
    Add-Result 'changed scripts parse' ($bad.Count -eq 0) ($bad -join '; ')

    # The collector's functions (it dot-sources OrbitCommon.ps1 and OrbitDefender.ps1); nothing runs.
    $env:ORBIT_DATA_DIR = Join-Path $Root 'data'
    New-Item -ItemType Directory -Path $env:ORBIT_DATA_DIR | Out-Null
    . $Collector -FunctionsOnly
    $ErrorActionPreference = 'Stop'
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value

    # ------------------------------------------------------------ 1. fake Defender (functions win over the cmdlets)
    $script:Mp = @{}
    function Reset-Mp {
        $script:Mp = @{
            Present = $true; Mode = 'Normal'; TP = $false; Hidden = $false; Excl = (New-Object System.Collections.Generic.List[string])
            AddThrows = $null; AddIgnored = $false; PrefThrows = $false; MpCmd = $null; Policy = $null; Others = @()
            AddCalls = (New-Object System.Collections.Generic.List[string]); RemoveCalls = (New-Object System.Collections.Generic.List[string])
        }
    }
    function Get-MpComputerStatus {
        [CmdletBinding()] param()
        if (-not $script:Mp.Present) { throw 'Invalid class' }
        [pscustomobject]@{ AMRunningMode = $script:Mp.Mode; RealTimeProtectionEnabled = $true; IsTamperProtected = $script:Mp.TP }
    }
    function Get-MpPreference {
        [CmdletBinding()] param()
        if ($script:Mp.PrefThrows) { throw 'WMI error' }
        if ($script:Mp.Hidden) { return [pscustomobject]@{ ExclusionPath = @('N/A: Must be an administrator to view exclusions') } }
        [pscustomobject]@{ ExclusionPath = $(if ($script:Mp.Excl.Count) { $script:Mp.Excl.ToArray() } else { $null }) }
    }
    function Add-MpPreference {
        [CmdletBinding()] param([string[]]$ExclusionPath)
        $script:Mp.AddCalls.Add(($ExclusionPath -join ';'))
        if ($script:Mp.AddThrows) { throw $script:Mp.AddThrows }
        if (-not $script:Mp.AddIgnored) { foreach ($p in $ExclusionPath) { $script:Mp.Excl.Add($p) } }
    }
    function Remove-MpPreference {
        [CmdletBinding()] param([string[]]$ExclusionPath)
        $script:Mp.RemoveCalls.Add(($ExclusionPath -join ';'))
        foreach ($p in $ExclusionPath) { [void]$script:Mp.Excl.Remove($p) }
    }
    # MpCmd: $null (Defender can't tell), $true / $false, or { param($Path) } per folder.
    function Invoke-OrbitAvMpCmdCheck { param([string]$Path) if ($script:Mp.MpCmd -is [scriptblock]) { return (& $script:Mp.MpCmd $Path) }; return $script:Mp.MpCmd }
    function Get-OrbitAvPolicyBlock { return $script:Mp.Policy }
    function Get-OrbitAvOtherProducts { return @($script:Mp.Others) }
    $script:Logged = New-Object System.Collections.Generic.List[string]
    function Write-Log { param([string]$Message, [string]$Level = 'INFO') $script:Logged.Add("[$Level] $Message") }

    # ------------------------------------------------------------ 2. which folders are safe
    Add-Result 'paths: full path, no trailing backslash, a drive root kept' ((ConvertTo-OrbitAvPath 'C:\Program Files\Orbit\') -eq 'C:\Program Files\Orbit' -and
        (ConvertTo-OrbitAvPath 'C:\') -eq 'C:\' -and $null -eq (ConvertTo-OrbitAvPath '  '))
    $forb = @{
        'C:\' = 'drive_root'; $env:ProgramFiles = 'top_folder'; $env:ProgramData = 'top_folder'; (Join-Path $env:SystemRoot 'System32') = 'system_folder'
        $env:SystemRoot = 'system_folder'; (Join-Path $env:SystemDrive 'Users\amit\AppData\Local\Orbit') = 'user_folder'; '\\server\share\Orbit' = 'drive_root'
    }
    $wrong = @($forb.Keys | Where-Object { (Get-OrbitAvForbiddenReason $_) -ne $forb[$_] } | ForEach-Object { "$_=$(Get-OrbitAvForbiddenReason $_)" })
    Add-Result 'never: a drive or network root, Windows / System32, Program Files / ProgramData themselves, a user profile' (
        $wrong.Count -eq 0 -and $null -eq (Get-OrbitAvForbiddenReason (Join-Path $env:ProgramFiles 'Orbit'))) ($wrong -join ', ')
    $pf = Join-Path $env:ProgramFiles ('Orbit-T11Test-' + [guid]::NewGuid().ToString('N').Substring(0, 6))   # never created
    $userDir = Join-Path $Root 'user-writable'
    New-Item -ItemType Directory -Path $userDir | Out-Null
    $pdNew = Join-Path $env:ProgramData ('Orbit-T11Test-' + [guid]::NewGuid().ToString('N').Substring(0, 6))   # never created
    Add-Result 'safe: a new folder under Program Files; not: a folder a normal user made (owner), a new folder in ProgramData (users may create there), %TEMP% (a user profile), Program Files itself' (
        (Test-OrbitAvAdminOnly $pf) -and (Get-OrbitAvFolderSafety $userDir) -eq 'owner' -and (Get-OrbitAvFolderSafety $pdNew) -eq 'users_can_write' -and
        (Get-OrbitAvFolderSafety $env:TEMP) -eq 'user_folder' -and -not (Test-OrbitAvAdminOnly $env:ProgramFiles)) "user=$(Get-OrbitAvFolderSafety $userDir) pd=$(Get-OrbitAvFolderSafety $pdNew)"

    # The access-rule logic with made-up rules.
    function Rule($Sid, $Rights, [bool]$Inherited = $false, $Type = 'Allow') { [pscustomobject]@{ IdentityReference = $Sid; FileSystemRights = $Rights; AccessControlType = $Type; IsInherited = $Inherited } }
    $w = @('S-1-5-18', 'S-1-5-32-544'); $b = @('S-1-5-32-545', 'S-1-5-21-1-2-3-1001')
    $cases = [ordered]@{
        'admins only' = (Test-OrbitAvAclSafe -Owner 'S-1-5-32-544' -Rules @((Rule 'S-1-5-18' 0x1F01FF), (Rule 'S-1-5-32-545' 0x1200A9)) -Writers $w -BadOwners $b) -eq $null
        'Users may create files' = (Test-OrbitAvAclSafe -Owner 'S-1-5-32-544' -Rules @((Rule 'S-1-5-32-545' 0x2)) -Writers $w -BadOwners $b) -eq 'users_can_write'
        'Authenticated Users may change permissions' = (Test-OrbitAvAclSafe -Owner 'S-1-5-18' -Rules @((Rule 'S-1-5-11' 0x40000)) -Writers $w -BadOwners $b) -eq 'users_can_write'
        'Everyone generic write (inherit only)' = (Test-OrbitAvAclSafe -Owner 'S-1-5-18' -Rules @((Rule 'S-1-1-0' 0x40000000)) -Writers $w -BadOwners $b) -eq 'users_can_write'
        'a normal user owns it' = (Test-OrbitAvAclSafe -Owner 'S-1-5-21-1-2-3-1001' -Rules @() -Writers $w -BadOwners $b) -eq 'owner'
        'CREATOR OWNER and a service SID may write' = (Test-OrbitAvAclSafe -Owner 'S-1-5-18' -Rules @((Rule 'S-1-3-0' 0x10000000), (Rule 'S-1-5-80-123' 0x1F01FF)) -Writers $w -BadOwners $b) -eq $null
        'a deny rule is not a right' = (Test-OrbitAvAclSafe -Owner 'S-1-5-18' -Rules @((Rule 'S-1-5-32-545' 0x2 $false 'Deny')) -Writers $w -BadOwners $b) -eq $null
        'subfolder: inherited rules were checked above' = (Test-OrbitAvAclSafe -Owner 'S-1-5-18' -Rules @((Rule 'S-1-5-32-545' 0x2 $true)) -ExplicitOnly -Writers $w -BadOwners $b) -eq $null
        'subfolder: its own write rule for Users' = (Test-OrbitAvAclSafe -Owner 'S-1-5-18' -Rules @((Rule 'S-1-5-32-545' 0x2 $false)) -ExplicitOnly -Writers $w -BadOwners $b) -eq 'users_can_write'
    }
    $badCases = @($cases.Keys | Where-Object { -not $cases[$_] })
    Add-Result 'access rules: write / delete / permission / owner rights of anyone but SYSTEM, Administrators, TrustedInstaller, local admins, services' ($badCases.Count -eq 0) ($badCases -join '; ')

    # The folder walk with real folders: this account counts as trusted here, so the walk itself is tested.
    $origW = ${function:Get-OrbitAvTrustedWriters}; $origB = ${function:Get-OrbitAvUntrustedOwners}
    Set-Item function:Get-OrbitAvTrustedWriters { @('S-1-5-18', 'S-1-5-32-544', $me) }
    Set-Item function:Get-OrbitAvUntrustedOwners { @('S-1-1-0', 'S-1-5-11', 'S-1-5-32-545') }
    # Test roots with their own ACL (this account, SYSTEM, Administrators), not what they inherit from C:\ProgramData.
    function New-PrivateDir([string]$Path, [string]$UsersRight) {
        New-Item -ItemType Directory -Path $Path -Force | Out-Null
        $a = New-Object Security.AccessControl.DirectorySecurity
        $a.SetAccessRuleProtection($true, $false)
        foreach ($sid in @($me, 'S-1-5-18', 'S-1-5-32-544')) {
            $a.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule((New-Object Security.Principal.SecurityIdentifier($sid)), 'FullControl', 'ContainerInherit, ObjectInherit', 'None', 'Allow')))
        }
        # -UsersRight: one right for BUILTIN\Users on this folder only (not passed on to its children).
        if ($UsersRight) { $a.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule((New-Object Security.Principal.SecurityIdentifier('S-1-5-32-545')), $UsersRight, 'None', 'None', 'Allow'))) }
        Set-Acl -LiteralPath $Path -AclObject $a
    }
    $tree = Join-Path $Root 'tree'
    New-PrivateDir $tree
    New-Item -ItemType Directory -Path (Join-Path $tree 'a\b\c\d') -Force | Out-Null
    $clean = Get-OrbitAvFolderSafety $tree
    $deep = Join-Path $tree 'a\b'
    $acl = Get-Acl -LiteralPath $deep
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule((New-Object Security.Principal.SecurityIdentifier('S-1-5-32-545')), 'CreateFiles', 'None', 'None', 'Allow')))
    Set-Acl -LiteralPath $deep -AclObject $acl
    $opened = Get-OrbitAvFolderSafety $tree
    $tree2 = Join-Path $Root 'tree2'
    New-PrivateDir $tree2
    $target = Join-Path $Root 'elsewhere'
    New-Item -ItemType Directory -Path $target | Out-Null
    New-Item -ItemType Junction -Path (Join-Path $tree2 'link') -Target $target | Out-Null
    $linked = Get-OrbitAvFolderSafety $tree2
    $selfLink = Get-OrbitAvFolderSafety (Join-Path $tree2 'link')
    # N2: a tree that is too deep or too big is "unreadable", never "safe".
    $tree3 = Join-Path $Root 'tree3'
    New-PrivateDir $tree3
    New-Item -ItemType Directory -Path (Join-Path $tree3 'a\b\c\d') -Force | Out-Null
    $okDeep = Get-OrbitAvFolderSafety $tree3
    $tooDeep = Get-OrbitAvFolderSafety $tree3 -MaxDepth 2
    $tooMany = Get-OrbitAvFolderSafety $tree3 -MaxFolders 2
    # N1: the folders ABOVE it are checked: a normal user who may delete from / replace the parent, or a junction above.
    $anc = Join-Path $Root 'anc'
    New-PrivateDir $anc
    New-PrivateDir (Join-Path $anc 'kid')
    $ancOk = Get-OrbitAvFolderSafety (Join-Path $anc 'kid')
    $ancNew = Get-OrbitAvFolderSafety (Join-Path $anc 'not-made-yet')
    $anc2 = Join-Path $Root 'anc2'
    New-PrivateDir $anc2 -UsersRight 'DeleteSubdirectoriesAndFiles'
    New-PrivateDir (Join-Path $anc2 'kid')
    $ancOpen = Get-OrbitAvFolderSafety (Join-Path $anc2 'kid')
    $ancOpenNew = Get-OrbitAvFolderSafety (Join-Path $anc2 'not-made-yet')
    $jt = Join-Path $Root 'jt'
    New-PrivateDir $jt
    $jtarget = Join-Path $Root 'jtarget'
    New-PrivateDir $jtarget
    New-PrivateDir (Join-Path $jtarget 'kid')
    New-Item -ItemType Junction -Path (Join-Path $jt 'jl') -Target $jtarget | Out-Null
    $jlAbove = Get-OrbitAvFolderSafety (Join-Path $jt 'jl\kid')
    Set-Item function:Get-OrbitAvTrustedWriters $origW; Set-Item function:Get-OrbitAvUntrustedOwners $origB
    Add-Result 'folder walk: a clean tree is safe; a subfolder that lets Users create files, or a junction (also the folder itself), is not' (
        $null -eq $clean -and $opened -eq 'users_can_write' -and $linked -eq 'link' -and $selfLink -eq 'link') "clean=$clean opened=$opened linked=$linked self=$selfLink"
    Add-Result 'folder walk: deeper or bigger than the limits is "unreadable", never safe' (
        $null -eq $okDeep -and $tooDeep -eq 'unreadable' -and $tooMany -eq 'unreadable') "ok=$okDeep depth=$tooDeep cap=$tooMany"
    Add-Result 'parents are checked up to the drive root: a parent Users can delete from (also for a folder not made yet), or a junction above, is not safe' (
        $null -eq $ancOk -and $null -eq $ancNew -and $ancOpen -eq 'users_can_write' -and $ancOpenNew -eq 'users_can_write' -and $jlAbove -eq 'link') "ok=$ancOk new=$ancNew open=$ancOpen openNew=$ancOpenNew junction=$jlAbove"
    $pAnc = @(
        (Test-OrbitAvAclSafe -Owner 'S-1-5-18' -Rules @((Rule 'S-1-5-32-545' 0x2)) -Ancestor -Writers $w -BadOwners $b) -eq $null                      # Users may create in C:\ProgramData: fine
        (Test-OrbitAvAclSafe -Owner 'S-1-5-18' -Rules @((Rule 'S-1-5-11' 0x1301BF)) -Ancestor -Writers $w -BadOwners $b) -eq 'users_can_write'     # Modify
        (Test-OrbitAvAclSafe -Owner 'S-1-5-18' -Rules @((Rule 'S-1-5-11' 0x40)) -Ancestor -Writers $w -BadOwners $b) -eq 'users_can_write'        # delete child
        (Test-OrbitAvAclSafe -Owner 'S-1-5-18' -Rules @((Rule 'S-1-1-0' 0x40000)) -Ancestor -Writers $w -BadOwners $b) -eq 'users_can_write'      # change permissions
        (Test-OrbitAvAclSafe -Owner 'S-1-5-21-1-2-3-1001' -Rules @() -Ancestor -Writers $w -BadOwners $b) -eq 'owner'
        (Test-OrbitAvAclSafe -Owner 'S-1-5-18' -Rules @([pscustomobject]@{ IdentityReference = 'S-1-5-11'; FileSystemRights = 0x1301BF; AccessControlType = 'Allow'; IsInherited = $false; PropagationFlags = 2 }) -Ancestor -Writers $w -BadOwners $b) -eq $null   # inherit-only
    )
    Add-Result 'parent rules: creating is fine, delete-child / modify / change permissions / a user as owner are not; an inherit-only entry does not count' (
        @($pAnc | Where-Object { -not $_ }).Count -eq 0) (($pAnc | ForEach-Object { [int]$_ }) -join '')
    $mask = @(
        (Test-OrbitAvAclSafe -Owner 'S-1-5-18' -Rules @((Rule 'S-1-5-32-545' 0x40)) -Writers $w -BadOwners $b) -eq 'users_can_write'      # FILE_DELETE_CHILD
        (Test-OrbitAvAclSafe -Owner 'S-1-5-18' -Rules @((Rule 'S-1-5-32-545' 0x80000)) -Writers $w -BadOwners $b) -eq 'users_can_write'   # WriteOwner
        (Test-OrbitAvAclSafe -Owner 'S-1-5-18' -Rules @((Rule 'S-1-5-32-545' 0x40000)) -Writers $w -BadOwners $b) -eq 'users_can_write'   # WriteDAC
    )
    Add-Result 'write rights include delete-child, WriteOwner and WriteDAC' (@($mask | Where-Object { -not $_ }).Count -eq 0)

    # ------------------------------------------------------------ 3. the MeshCentral agent: only Orbit's
    $mroot = Join-Path $Root 'pf'
    $mdir = Join-Path $mroot 'Mesh Agent'
    New-Item -ItemType Directory -Path $mdir -Force | Out-Null
    $mexe = Join-Path $mdir 'MeshAgent.exe'
    [IO.File]::WriteAllText($mexe, 'fake')
    $msh = Join-Path $mdir 'MeshAgent.msh'
    $mi = { param($Image, [string[]]$Hosts) Get-OrbitAvMeshInfo -ImagePath $Image -ProgramFilesRoots @($mroot) -OrbitHosts $Hosts }
    [IO.File]::WriteAllText($msh, "MeshName=Orbit`r`nMeshServer=wss://mesh.orbit:8443/agent.ashx`r`nMeshID=0xABC`r`n")
    $ours = & $mi ('"{0}"' -f $mexe)
    [IO.File]::WriteAllText($msh, "MeshServer=wss://support.othervendor.com:443/agent.ashx`r`n")
    $foreign = & $mi ('"{0}" -svc' -f $mexe)
    [IO.File]::WriteAllText($msh, "MeshServer=wss://192.168.5.67:8443/agent.ashx`r`n")
    $byIp = & $mi $mexe @('192.168.5.67', '192.168.72.67')
    Remove-Item -LiteralPath $msh
    $noMsh = & $mi $mexe
    $inRoot = & $mi (Join-Path $mroot 'MeshAgent.exe')
    $sys = Get-OrbitAvMeshInfo -ImagePath (Join-Path $env:SystemRoot 'System32\svchost.exe') -ProgramFilesRoots @($env:SystemRoot)
    $pfRoot = Get-OrbitAvMeshInfo -ImagePath (Join-Path $env:ProgramFiles 'MeshAgent.exe')
    $none = Get-OrbitAvMeshInfo -Service ('NoSuchService' + [guid]::NewGuid().ToString('N'))
    $sig = (@($ours, $foreign, $byIp, $noMsh, $inRoot, $sys, $pfRoot, $none) | ForEach-Object { '{0}/{1}' -f $_.ours, $_.reason }) -join ' '
    Add-Result 'MeshCentral agent: Orbit''s only when its .msh names mesh.orbit or an Orbit address; another server, no .msh, Program Files itself or Windows: never' (
        $sig -eq 'True/ours False/not_orbit_mesh True/ours False/no_msh False/bad_folder False/bad_folder False/bad_folder False/not_installed' -and
        $foreign.server -eq 'support.othervendor.com' -and $ours.dir -eq $mdir) $sig

    # N3: ALL servers in the .msh must be Orbit's, and the program must be MeshAgent.exe.
    [IO.File]::WriteAllText($msh, "MeshServer=wss://mesh.orbit:8443/agent.ashx,wss://evil.example.com:443/agent.ashx`r`n")
    $mixed = & $mi $mexe
    [IO.File]::WriteAllText($msh, "MeshServer=wss://mesh.orbit:8443/agent.ashx`r`nMeshServer=wss://other.example.com/agent.ashx`r`n")
    $mixed2 = & $mi $mexe
    [IO.File]::WriteAllText($msh, "MeshServer=wss://mesh.orbit:8443/agent.ashx,wss://192.168.5.67:8443/agent.ashx`r`n")
    $allOurs = & $mi $mexe @('192.168.5.67')
    Remove-Item -LiteralPath $msh
    $odir = Join-Path $mroot 'Other Tool'
    New-Item -ItemType Directory -Path $odir -Force | Out-Null
    $oexe = Join-Path $odir 'RemoteThing.exe'
    [IO.File]::WriteAllText($oexe, 'fake')
    [IO.File]::WriteAllText((Join-Path $odir 'RemoteThing.msh'), "MeshServer=wss://mesh.orbit:8443/agent.ashx`r`n")
    $wrongExe = & $mi $oexe
    $renamed = Get-OrbitAvMeshInfo -ImagePath $oexe -ProgramFilesRoots @($mroot) -ProgramNames @('RemoteThing.exe')
    $sig2 = (@($mixed, $mixed2, $allOurs, $wrongExe, $renamed) | ForEach-Object { '{0}/{1}' -f $_.ours, $_.reason }) -join ' '
    Add-Result 'MeshCentral agent: one foreign server in the list, or a program that is not MeshAgent.exe (unless Orbit''s renamed name is given): never' (
        $sig2 -eq 'False/not_orbit_mesh False/not_orbit_mesh True/ours False/not_meshagent True/ours' -and $mixed.server -eq 'evil.example.com') $sig2

    $want = @(Get-OrbitAvAllowPaths -ProgramDir $pf -DataDir 'C:\ProgramData\Orbit' -MeshDir 'C:\Program Files\Mesh Agent')
    Add-Result 'allowed folders: program folder, data cache + update (never the data folder itself), the MeshCentral agent only when given' (
        ($want -join '|') -eq (@($pf, 'C:\ProgramData\Orbit\cache', 'C:\ProgramData\Orbit\update', 'C:\Program Files\Mesh Agent') -join '|') -and
        @(Get-OrbitAvAllowPaths -ProgramDir $pf -DataDir 'C:\ProgramData\Orbit').Count -eq 3) ($want -join '|')

    # Admin-only folders for the add / check tests (none of them exists; their parent is Program Files).
    $p1 = Join-Path $pf 'one'; $p2 = Join-Path $pf 'two'

    # ------------------------------------------------------------ 4. add + check
    Reset-Mp
    $st = Set-OrbitDefenderExclusion -Paths @($p1, $p2) -Previous $null
    Add-Result 'add: both folders in one Add-MpPreference call, checked, status yes, allowed = both, remembered' (
        $st.status -eq 'yes' -and $script:Mp.AddCalls.Count -eq 1 -and $script:Mp.AddCalls[0] -eq "$p1;$p2" -and @($st.missing).Count -eq 0 -and
        (@($st.allowed) -join '|') -eq "$p1|$p2" -and (@($st.added_by_orbit) -join '|') -eq "$p1|$p2" -and $st.choice -eq 'on') "$($st.status) adds=$($script:Mp.AddCalls -join ',')"
    $st2 = Set-OrbitDefenderExclusion -Paths @($p1, $p2) -Previous ([pscustomobject]$st)
    Add-Result 'run again (upgrade): nothing added twice, still yes, still remembered' ($st2.status -eq 'yes' -and $script:Mp.AddCalls.Count -eq 1 -and @($st2.added_by_orbit).Count -eq 2)

    Reset-Mp; $script:Mp.Excl.Add($p1)
    $st = Set-OrbitDefenderExclusion -Paths @($p1, $p2) -Previous $null
    Add-Result 'a folder already allowed by someone else: not added, never counted as Orbit''s' ($st.status -eq 'yes' -and $script:Mp.AddCalls[0] -eq $p2 -and (@($st.added_by_orbit) -join '|') -eq $p2)
    Reset-Mp; $script:Mp.Excl.Add($env:ProgramFiles)
    $st = Set-OrbitDefenderExclusion -Paths @($p1) -Previous $null
    Add-Result 'a folder above already allowed covers it (nothing added)' ($st.status -eq 'yes' -and $script:Mp.AddCalls.Count -eq 0)

    Reset-Mp; $script:Mp.AddIgnored = $true; $script:Mp.TP = $true
    $st = Set-OrbitDefenderExclusion -Paths @($p1, $p2) -Previous $null
    Add-Result '"appears to succeed" but is not there, Tamper Protection on: blocked (tamper_protection), nothing counted as added' (
        $st.status -eq 'blocked' -and $st.reason -eq 'tamper_protection' -and @($st.missing).Count -eq 2 -and @($st.added_by_orbit).Count -eq 0) "$($st.status)/$($st.reason)"
    Reset-Mp; $script:Mp.Policy = 'policy'; $script:Mp.Excl.Add($p1)
    $st = Set-OrbitDefenderExclusion -Paths @($p1) -Previous $null
    Add-Result 'the "ignore local exclusions" policy: blocked (policy) even though the list shows it, nothing added' (
        $st.status -eq 'blocked' -and $st.reason -eq 'policy' -and $st.policy -and $script:Mp.AddCalls.Count -eq 0) "$($st.status)/$($st.reason)"
    Reset-Mp; $script:Mp.Excl.Add($p1); $script:Mp.MpCmd = $false
    $st = Set-OrbitDefenderExclusion -Paths @($p1) -Previous $null
    Add-Result 'Defender''s own answer (MpCmdRun) comes first: the list shows it, Defender says no: blocked, never yes' ($st.status -eq 'blocked' -and @($st.missing).Count -eq 1) "$($st.status)/$($st.reason)"
    Reset-Mp; $script:Mp.Hidden = $true; $script:Mp.MpCmd = { param($P) if ($P -like '*\one') { $true } else { $null } }
    $st = Set-OrbitDefenderExclusion -Paths @($p1, $p2) -Previous $null
    Add-Result 'partly unknown (one confirmed, one Defender can''t tell): unknown, never yes' ($st.status -eq 'unknown' -and (@($st.unknown) -join '|') -eq $p2) "$($st.status) unknown=$(@($st.unknown) -join ',')"
    Reset-Mp; $script:Mp.Hidden = $true; $script:Mp.MpCmd = $true
    $st = Set-OrbitDefenderExclusion -Paths @($p1) -Previous $null
    Add-Result 'list hidden from admins, Defender confirms: yes' ($st.status -eq 'yes') $st.status
    Reset-Mp; $script:Mp.AddThrows = 'Operation failed with the following error: 0x80070005 Access is denied'
    $st = Set-OrbitDefenderExclusion -Paths @($p1) -Previous $null
    Add-Result 'Add-MpPreference refused (access denied): blocked (not_admin), no error out of the function' ($st.status -eq 'blocked' -and $st.reason -eq 'not_admin') "$($st.status)/$($st.reason)"
    Reset-Mp; $script:Mp.AddThrows = 'Operation failed with the following error: 0x800106ba'
    $st = Set-OrbitDefenderExclusion -Paths @($p1) -Previous $null
    Add-Result 'Defender service not running (0x800106ba): no_defender' ($st.status -eq 'no_defender') $st.status
    Reset-Mp; $script:Mp.Present = $false
    $st = Set-OrbitDefenderExclusion -Paths @($p1) -Previous $null
    Add-Result 'Defender not there: no_defender, nothing tried' ($st.status -eq 'no_defender' -and $script:Mp.AddCalls.Count -eq 0)
    Reset-Mp; $script:Mp.Mode = 'Not running'
    Add-Result 'Defender "Not running" mode counts as not there' (-not (Get-OrbitAvDefenderInfo).present)
    Reset-Mp
    $st = Set-OrbitDefenderExclusion -Paths @($userDir, $p1, $env:ProgramFiles) -Previous $null
    Add-Result 'a folder a normal user owns, or Program Files itself, is never added (refused, with why); the safe one is' (
        (@($st.refused) -join '|') -eq "$userDir|$($env:ProgramFiles)" -and $st.refused_why[$userDir] -eq 'owner' -and $st.refused_why[$env:ProgramFiles] -eq 'top_folder' -and
        $script:Mp.AddCalls[0] -eq $p1 -and (@($st.allowed) -join '|') -eq $p1 -and $st.status -eq 'yes')
    Reset-Mp
    $st = Set-OrbitDefenderExclusion -Paths @($userDir) -Previous $null
    Add-Result 'no safe folder: nothing added, status no (users_can_write)' ($st.status -eq 'no' -and $st.reason -eq 'users_can_write' -and $script:Mp.AddCalls.Count -eq 0)

    # Pruning: an Orbit exclusion whose folder became unsafe (or is no longer wanted) is taken off at the next run.
    $dd = Join-Path $Root 'data-step'
    New-Item -ItemType Directory -Path $dd | Out-Null
    Reset-Mp; $script:Mp.Excl.Add((Join-Path $dd 'cache')); $script:Mp.Excl.Add($p2); $script:Mp.Excl.Add('C:\Admins\Own')
    $prev = [pscustomobject]@{ added_by_orbit = @((Join-Path $dd 'cache'), $p2, 'C:\Admins\Own') }
    $st = Set-OrbitDefenderExclusion -Paths @($p1, (Join-Path $dd 'cache')) -Previous $prev -DataDir $dd
    Add-Result 'every run: Orbit''s exclusions of folders that became unsafe or are no longer wanted are taken off; a record naming other folders is not believed' (
        (@($st.pruned) | Sort-Object) -join '|' -eq ((@((Join-Path $dd 'cache'), $p2) | Sort-Object) -join '|') -and $script:Mp.Excl.Contains('C:\Admins\Own') -and
        -not $script:Mp.Excl.Contains($p2) -and (@($st.added_by_orbit) -join '|') -eq $p1) "pruned=$(@($st.pruned) -join ',') left=$($script:Mp.Excl -join ',')"
    Reset-Mp; $script:Mp.PrefThrows = $true
    $threw = $false
    try { $st = Set-OrbitDefenderExclusion -Paths @($p1) -Previous $null } catch { $threw = $true }
    Add-Result 'Get-MpPreference failing never throws' (-not $threw)
    $allNames = @(Get-Content -LiteralPath (Join-Path $Agent 'collectors\OrbitDefender.ps1') | Where-Object { $_ -match '(Add|Set|Remove)-MpPreference\s+-(\w+)' } | ForEach-Object { [regex]::Match($_, '(Add|Set|Remove)-MpPreference\s+-(\w+)').Groups[2].Value } | Select-Object -Unique)
    Add-Result 'only -ExclusionPath is ever changed (no process, extension or other Defender setting)' (($allNames -join ',') -eq 'ExclusionPath') ($allNames -join ',')

    # ------------------------------------------------------------ 5. the installer's calls
    $fakeMesh = [ordered]@{ dir = ($pf + '-Mesh Agent'); ours = $true; reason = 'ours'; server = 'mesh.orbit' }   # not inside $pf (that would cover it)
    $script:MeshNow = [ordered]@{ dir = $null; ours = $false; reason = 'not_installed'; server = $null }
    $origMesh = ${function:Get-OrbitAvMeshInfo}
    Set-Item function:Get-OrbitAvMeshInfo { param($Service, $OrbitHosts) return $script:MeshNow }
    Reset-Mp; $script:Mp.Others = @([pscustomobject]@{ name = 'Quick Heal Total Security'; enabled = $true; up_to_date = $true }); $script:Logged.Clear()
    Invoke-OrbitDefenderStep -Mode Install -ProgramDir $pf -DataDir $dd
    $js = Read-OrbitAvState -DataDir $dd
    Add-Result 'install: defender.json (choice on, status, allowed / refused folders, the other antivirus); data cache/update in a user folder refused' (
        $null -ne $js -and $js.choice -eq 'on' -and $js.status -eq 'yes' -and @($js.paths).Count -eq 3 -and (@($js.allowed) -join '|') -eq $pf -and
        @($js.refused).Count -eq 2 -and @($js.other_av)[0].name -eq 'Quick Heal Total Security' -and @($js.added_by_orbit).Count -eq 1) "$($js.status) refused=$(@($js.refused).Count)"
    Add-Result 'install: plain log lines (refused with why, "(checked)", the other antivirus), never ERROR' (
        @($script:Logged | Where-Object { $_ -match '^\[WARN\] Windows Security: .*\\cache is not added: owner' }).Count -eq 1 -and
        @($script:Logged | Where-Object { $_ -match '^\[INFO\] Windows Security: Orbit''s folders are on the allowed list \(checked\)' }).Count -eq 1 -and
        @($script:Logged | Where-Object { $_ -match 'Quick Heal Total Security\. Allow PC Helper there too' }).Count -eq 1 -and
        @($script:Logged | Where-Object { $_ -like '`[ERROR`]*' }).Count -eq 0) ($script:Logged -join ' / ')
    # -AfterMesh: nothing while the agent is not Orbit's; once it is, its folder is added; then nothing again.
    $adds = $script:Mp.AddCalls.Count
    Invoke-OrbitDefenderStep -Mode Install -AfterMesh -ProgramDir $pf -DataDir $dd
    $quiet = $script:Mp.AddCalls.Count -eq $adds
    $script:MeshNow = $fakeMesh
    Invoke-OrbitDefenderStep -Mode Install -AfterMesh -ProgramDir $pf -DataDir $dd
    $js = Read-OrbitAvState -DataDir $dd
    $added = $script:Mp.AddCalls.Count -eq ($adds + 1) -and @($js.allowed) -contains $fakeMesh.dir
    Invoke-OrbitDefenderStep -Mode Install -AfterMesh -ProgramDir $pf -DataDir $dd
    Add-Result 'after the MeshCentral install: its folder added once it is Orbit''s, never twice' ($quiet -and $added -and $script:Mp.AddCalls.Count -eq ($adds + 1)) "quiet=$quiet added=$added"
    $script:MeshNow = [ordered]@{ dir = 'C:\Program Files\Mesh Agent'; ours = $false; reason = 'not_orbit_mesh'; server = 'support.othervendor.com' }
    $script:Logged.Clear()
    Invoke-OrbitDefenderStep -Mode Install -ProgramDir $pf -DataDir $dd
    $js = Read-OrbitAvState -DataDir $dd
    Add-Result 'another company''s MeshCentral agent: never added, Orbit''s earlier exclusion of that folder taken off, logged' (
        @($js.allowed) -notcontains $fakeMesh.dir -and @($js.pruned) -contains $fakeMesh.dir -and
        @($script:Logged | Where-Object { $_ -match 'MeshCentral agent in .* is not added: it is not Orbit''s \(its server is support\.othervendor\.com\)' }).Count -eq 1) ($script:Logged -join ' / ')
    $script:Logged.Clear()
    Invoke-OrbitDefenderStep -Mode Install -Skip -ProgramDir $pf -DataDir $dd
    $js = Read-OrbitAvState -DataDir $dd
    Add-Result '-NoDefenderExclusion: Orbit''s earlier exclusions removed, choice off, the safe folders still listed for Setup' (
        $js.choice -eq 'off' -and $js.status -eq 'off' -and -not $script:Mp.Excl.Contains($pf) -and (@($js.allowed) -join '|') -eq $pf)
    $adds = $script:Mp.AddCalls.Count
    Invoke-OrbitDefenderStep -Mode Install -Upgrade -ProgramDir $pf -DataDir $dd
    Add-Result '-Upgrade keeps the choice off (nothing added)' ((Read-OrbitAvState -DataDir $dd).choice -eq 'off' -and $script:Mp.AddCalls.Count -eq $adds)
    Invoke-OrbitDefenderStep -Mode Install -ProgramDir $pf -DataDir $dd
    Add-Result 'a normal install without the switch turns it on again' ((Read-OrbitAvState -DataDir $dd).status -eq 'yes' -and $script:Mp.Excl.Contains($pf))

    # Uninstall: Orbit's own (record + fixed folders), never others; without a record the fixed folders anyway.
    $script:Mp.Excl.Add('C:\Admins\Own'); $script:Logged.Clear()
    function Test-OrbitDataDirOurs { return $false }
    $before = $script:Mp.RemoveCalls.Count
    Invoke-OrbitDefenderStep -Mode Uninstall -ProgramDir $pf -DataDir $dd
    $notOurs = @($script:Logged | Where-Object { $_ -match '^\[WARN\] .*not Orbit''s own' }).Count -eq 1
    Remove-Item Function:\Test-OrbitDataDirOurs
    Add-Result 'uninstall from a data folder a normal user made: its record is not believed (the fixed folders still go)' (
        $notOurs -and -not $script:Mp.Excl.Contains($pf) -and $script:Mp.Excl.Contains('C:\Admins\Own')) ($script:Logged -join ' / ')
    Reset-Mp; $script:Mp.Excl.Add($pf); $script:Mp.Excl.Add((Join-Path $env:ProgramFiles 'Mesh Agent')); $script:Mp.Excl.Add('C:\Admins\Own'); $script:Logged.Clear()
    Remove-Item -LiteralPath (Join-Path $dd 'defender.json') -Force
    Invoke-OrbitDefenderStep -Mode Uninstall -ProgramDir $pf -DataDir $dd
    Add-Result 'uninstall without defender.json: Orbit''s fixed folders (and the usual MeshCentral folder) removed, an admin''s own stays' (
        $script:Mp.Excl.Count -eq 1 -and $script:Mp.Excl[0] -eq 'C:\Admins\Own' -and @($script:Logged | Where-Object { $_ -match 'removed from the allowed list' }).Count -eq 1) ($script:Logged -join ' / ')
    Reset-Mp; $script:Mp.Excl.Add($pf)
    function Remove-MpPreference { [CmdletBinding()] param([string[]]$ExclusionPath) throw 'Tamper protected' }
    $script:Logged.Clear()
    Invoke-OrbitDefenderStep -Mode Uninstall -ProgramDir $pf -DataDir $dd
    Add-Result 'uninstall refused by Windows: the folders to remove by hand are named, with the hint to uninstall with this or a newer package' (
        @($script:Logged | Where-Object { $_ -match '^\[WARN\] Windows Security: still on the allowed list; remove them by hand .*newer package: .*Orbit-T11Test' }).Count -eq 1) ($script:Logged -join ' / ')
    $kept = Read-OrbitAvState -DataDir $dd
    Add-Result 'uninstall refused by Windows: defender.json is kept (removal_pending, the folders left) and the log says so' (
        $script:OrbitAvKeepState -and $null -ne $kept -and $kept.status -eq 'removal_pending' -and @($kept.added_by_orbit) -contains $pf -and
        @($script:Logged | Where-Object { $_ -match 'defender\.json is kept in .* so that a later uninstall can finish this' }).Count -eq 1) ($script:Logged -join ' / ')
    function Remove-MpPreference { [CmdletBinding()] param([string[]]$ExclusionPath) $script:Mp.RemoveCalls.Add(($ExclusionPath -join ';')); foreach ($p in $ExclusionPath) { [void]$script:Mp.Excl.Remove($p) } }
    # A later uninstall finishes it, and the flag is off again.
    Invoke-OrbitDefenderStep -Mode Uninstall -ProgramDir $pf -DataDir $dd
    Add-Result 'a later uninstall removes the folders left over; defender.json is no longer kept' (-not $script:OrbitAvKeepState -and -not $script:Mp.Excl.Contains($pf))
    # N8: an administrator's own exclusion of a folder ABOVE Orbit's is not Orbit's leftover.
    Reset-Mp; $script:Mp.Excl.Add((Split-Path -Parent $pf)); $script:Logged.Clear()
    Invoke-OrbitDefenderStep -Mode Uninstall -ProgramDir $pf -DataDir $dd
    Add-Result 'uninstall: an admin''s exclusion of a parent folder is not counted as Orbit''s leftover (no warning, left alone)' (
        @($script:Logged | Where-Object { $_ -match 'still on the allowed list' }).Count -eq 0 -and $script:Mp.Excl.Contains((Split-Path -Parent $pf)) -and -not $script:OrbitAvKeepState) ($script:Logged -join ' / ')
    Reset-Mp; $script:Mp.AddIgnored = $true; $script:Mp.TP = $true; $script:MeshNow = [ordered]@{ dir = $null; ours = $false; reason = 'not_installed'; server = $null }; $script:Logged.Clear()
    Invoke-OrbitDefenderStep -Mode Install -ProgramDir $pf -DataDir $dd
    Add-Result 'blocked by Tamper Protection: one WARN line that says so and that the install continues' (
        @($script:Logged | Where-Object { $_ -match '^\[WARN\] Windows Security: Orbit''s folders could NOT be added \(Tamper Protection.*The install continues' }).Count -eq 1) ($script:Logged -join ' / ')
    Set-Item function:Get-OrbitAvMeshInfo $origMesh

    # ------------------------------------------------------------ 6. the collector's parts
    $folders = @('C:\Program Files\Orbit', 'C:\ProgramData\Orbit\cache', 'C:\ProgramData\Orbit\update', 'C:\Program Files\Mesh Agent', 'C:\Program Files\Zabbix Agent 2')
    $orbitYes = @('C:\Program Files\Orbit\tray\Orbit.exe', 'file:_C:\ProgramData\Orbit\cache\Sessions-1a2b.dll', 'C:\Program Files\Mesh Agent\MeshAgent.exe', 'C:\Program Files\Orbit',
        'process:_pid:4321,ProcessStart:1; file:_C:\Program Files\Mesh Agent\MeshAgent.exe', 'CmdLine:_C:\Program Files\Orbit\tray\Orbit-Setup.exe /quiet')
    # N5: not the data folder's idle\ and clip\ (normal users create files there); the path must START with an Orbit folder.
    $orbitNo = @('file:_C:\ProgramData\Orbit\idle\x.ps1', 'C:\ProgramData\Orbit\clip\y.png', 'C:\ProgramData\Orbit\installed.json',
        'CmdLine:_powershell -File "C:\Program Files\Orbit\x.ps1"', 'file:_C:\Users\amit\Downloads\C:\Program Files\Orbit\x.exe', 'C:\Users\amit\Downloads\Program Files\Orbit\x.exe',
        'C:\Program Files\Orbital\x.exe', 'C:\Users\amit\orbit.txt', 'C:\Windows\System32\cmd.exe', '', 'C:\Users\amit\Downloads\Orbit-Setup-0.3.2.exe',
        'C:\Users\amit\Downloads\MeshAgent.exe', 'containerfile:_C:\Users\amit\Downloads\Orbit-Agent-Installer-0.3.2.zip')
    $yes = @($orbitYes | Where-Object { -not (Test-OrbitAvOrbitPath -Text $_ -Folders $folders) })
    $no = @($orbitNo | Where-Object { Test-OrbitAvOrbitPath -Text $_ -Folders $folders })
    Add-Result 'Orbit file: only inside Orbit''s own folders (a MeshAgent.exe or Orbit-Setup.exe in Downloads is not Orbit''s)' ($yes.Count -eq 0 -and $no.Count -eq 0) ("missed: $($yes -join ', '); wrong: $($no -join ', ')")
    $zbx = Join-Path $Root 'zbx'
    New-Item -ItemType Directory -Path (Join-Path $zbx 'zabbix_agent2.d') -Force | Out-Null
    $w1 = @(Get-OrbitAvWatchFolders -ProgramDir 'C:\Program Files\Orbit' -DataDir 'C:\ProgramData\Orbit' -ZabbixDir $zbx)
    [IO.File]::WriteAllText((Join-Path $zbx 'zabbix_agent2.d\orbit.conf'), '# orbit')
    $w2 = @(Get-OrbitAvWatchFolders -ProgramDir 'C:\Program Files\Orbit' -DataDir 'C:\ProgramData\Orbit' -ZabbixDir $zbx -MeshDir 'C:\Program Files\Mesh Agent')
    Add-Result 'watched folders: program + data cache / update (never the data folder itself); the MeshCentral agent''s only when Orbit''s; the Zabbix agent''s only with Orbit''s orbit.conf' (
        $w1.Count -eq 3 -and $w2.Count -eq 5 -and $w2 -contains $zbx -and $w1 -notcontains 'C:\ProgramData\Orbit' -and $w1 -contains 'C:\ProgramData\Orbit\cache') (($w2) -join ' | ')
    $masked = @(
        (Protect-OrbitAvText 'C:\Users\amit\Downloads\Orbit-Setup.exe /quiet /code=K7P-4QX-M2 /alias="Desk"') -eq 'C:\Users\amit\Downloads\Orbit-Setup.exe /quiet /code=*** /alias="Desk"'
        (Protect-OrbitAvText 'tool.exe -Password hunter2 -User amit') -eq 'tool.exe -Password *** -User amit'
        (Protect-OrbitAvText 'x.exe --token abc /key:ZZZ https://h/x?code=ABC&b=1') -eq 'x.exe --token *** /key:*** https://h/x?code=***&b=1'
        (Protect-OrbitAvText 'C:\Program Files\Orbit\keyboard.ps1 -File x') -eq 'C:\Program Files\Orbit\keyboard.ps1 -File x'
        # N4: bare code:, JSON, Authorization / Bearer, token= / PASSWORD= in any case
        (Protect-OrbitAvText 'setup.exe code: K7P-4QX-M2 done') -eq 'setup.exe code: *** done'
        (Protect-OrbitAvText '{"code":"K7P-4QX-M2","a":"b"}') -eq '{"code":***,"a":"b"}'
        (Protect-OrbitAvText 'curl -H Authorization: Bearer abc.DEF-123 https://h') -eq 'curl -H Authorization: *** https://h'
        (Protect-OrbitAvText 'x --header Bearer abc.DEF-123456') -eq 'x --header Bearer ***'
        (Protect-OrbitAvText 'a.exe TOKEN=abc123 PassWord=hunter2&b=1') -eq 'a.exe TOKEN=*** PassWord=***&b=1'
        (Protect-OrbitAvText 'C:\code\keyboard.ps1 -File x') -eq 'C:\code\keyboard.ps1 -File x'
    )
    Add-Result 'secrets in a command line are masked before they leave the PC (/code=, -Password, tokens, keys)' (@($masked | Where-Object { -not $_ }).Count -eq 0) (($masked) -join ',')
    function New-AvRow($Id, $At, [hashtable]$Data) { [pscustomobject]@{ Id = $Id; At = $At; Data = $Data } }
    $rows = @(
        (New-AvRow 1117 '2026-10-12T05:00:00Z' @{ 'Threat Name' = 'Trojan:Win32/Wacatac.B!ml'; 'Path' = 'file:_C:\Program Files\Orbit\tray\Orbit.exe'; 'Action Name' = 'Quarantine' })
        (New-AvRow 1116 '2026-10-12T04:59:00Z' @{ 'Threat Name' = 'Trojan:Win32/Wacatac.B!ml'; 'Path' = 'file:_C:\Program Files\Orbit\tray\Orbit.exe' })
        (New-AvRow 1116 '2026-10-11T04:00:00Z' @{ 'Threat Name' = 'Virus:DOS/EICAR_Test_File'; 'Path' = 'file:_C:\Users\amit\Downloads\eicar.com' })
        (New-AvRow 1117 '2026-10-10T04:00:00Z' @{ 'Threat Name' = 'HackTool:Win32/RemoteAdmin'; 'Path' = 'process:_pid:4321,ProcessStart:1; file:_C:\Program Files\Mesh Agent\MeshAgent.exe' })
        (New-AvRow 1116 '2026-10-09T04:00:00Z' @{ 'Threat Name' = 'Behavior:Win32/Suspicious'; 'Path' = 'CmdLine:_C:\Program Files\Orbit\tray\Orbit-Setup.exe /quiet /code=K7P-4QX-M2' })
        (New-AvRow 1117 '2026-10-09T03:00:00Z' @{ 'Threat Name' = 'HackTool:Win32/RemoteAdmin'; 'Path' = 'file:_C:\Users\amit\Downloads\meshagent64.exe' })
        (New-AvRow 5007 '2026-10-08T04:00:00Z' @{ 'Old Value' = 'HKLM\SOFTWARE\Microsoft\Windows Defender\Exclusions\Paths\C:\Program Files\Orbit = 0x0'; 'New Value' = '' })
    )
    $det = @(Get-OrbitAvDetections -Rows $rows -Folders $folders)
    Add-Result 'detections: files inside Orbit''s folders only, newest first, action from 1117, no "file:_" prefix, codes masked' (
        $det.Count -eq 4 -and $det[0].action -eq 'Quarantine' -and $det[0].path -eq 'C:\Program Files\Orbit\tray\Orbit.exe' -and $det[1].action -eq 'Detected' -and
        $det[2].path -eq 'C:\Program Files\Mesh Agent\MeshAgent.exe' -and $det[3].path -match '/code=\*\*\*$' -and $det[0].at -eq '2026-10-12T05:00:00Z') (($det | ForEach-Object { "$($_.event_id):$($_.path)" }) -join ' | ')
    $many = @(1..30 | ForEach-Object { New-AvRow 1116 '2026-10-01T00:00:00Z' @{ 'Threat Name' = ('x' * 300); 'Path' = 'file:_C:\Program Files\Orbit\x.ps1' } })
    $capped = @(Get-OrbitAvDetections -Rows $many -Folders $folders)
    Add-Result 'detections: at most 20, threat names clipped' ($capped.Count -eq 20 -and $capped[0].threat.Length -eq 120)
    $chg = @(Get-OrbitAvExclusionChanges -Rows ($rows + @(
        (New-AvRow 5007 '2026-10-07T04:00:00Z' @{ 'Old Value' = ''; 'New Value' = 'HKLM\SOFTWARE\Microsoft\Windows Defender\Exclusions\Paths\C:\Program Files\Orbit = 0x0' })
        (New-AvRow 5007 '2026-10-06T04:00:00Z' @{ 'Old Value' = ''; 'New Value' = 'HKLM\SOFTWARE\Microsoft\Windows Defender\Exclusions\Paths\D:\Games = 0x0' })
        (New-AvRow 5007 '2026-10-05T04:00:00Z' @{ 'Old Value' = 'HKLM\SOFTWARE\Microsoft\Windows Defender\Real-Time Protection\DisableRealtimeMonitoring = 0x0'; 'New Value' = '...= 0x1' })
    )) -Folders $folders)
    Add-Result 'exclusion changes (5007): Orbit''s folder removed / added; other folders and settings ignored' (
        $chg.Count -eq 2 -and $chg[0].change -eq 'removed' -and $chg[1].change -eq 'added' -and $chg[0].path -eq 'C:\Program Files\Orbit') (($chg | ForEach-Object { "$($_.change) $($_.path)" }) -join ' | ')

    $sp1 = @(Get-OrbitAvSafePaths -State ([pscustomobject]@{ choice = 'on'; paths = @('A', 'B'); allowed = @('A'); refused = @('B') }) -Default @('X'))
    $sp2 = @(Get-OrbitAvSafePaths -State ([pscustomobject]@{ choice = 'on'; paths = @('A', 'B'); refused = @('B') }) -Default @('X'))
    $sp3 = @(Get-OrbitAvSafePaths -State $null -Default @('X', 'Y'))
    Add-Result 'reported folders: the safe ones the installer allowed (an older record: paths minus refused; none: Orbit''s usual)' (
        ($sp1 -join '|') -eq 'A' -and ($sp2 -join '|') -eq 'A' -and ($sp3 -join '|') -eq 'X|Y')

    Reset-Mp
    $on = @{ present = $true }
    $L = { param([string[]]$P) [ordered]@{ Readable = $true; Paths = @($P) } }
    $safe = { param($P) $null }
    $paths = @('C:\Program Files\Orbit', 'C:\ProgramData\Orbit\cache')
    $R = { param($State, $List, $Def = $on, $Pol = $null, $Saf = $safe) Get-OrbitAvExclusionReport -State $State -Paths $paths -List $List -Defender $Def -Policy $Pol -Safety $Saf }
    $r1 = & $R ([pscustomobject]@{ choice = 'on'; status = 'yes'; checked_at = '2026-10-13T04:00:00Z' }) (& $L $paths)
    $r2 = & $R $null (& $L @())
    $r3 = & $R ([pscustomobject]@{ choice = 'on'; status = 'yes' }) (& $L @($paths[1]))
    $r4 = & $R ([pscustomobject]@{ choice = 'on'; status = 'blocked'; reason = 'tamper_protection' }) (& $L @())
    $r5 = & $R ([pscustomobject]@{ choice = 'off'; status = 'off' }) (& $L @())
    $r6 = & $R $null (& $L @()) @{ present = $false }
    $r7 = & $R $null ([ordered]@{ Readable = $false; Paths = @() })
    $r8 = & $R ([pscustomobject]@{ choice = 'on'; status = 'yes' }) (& $L $paths) $on 'policy'
    $r9 = & $R ([pscustomobject]@{ choice = 'on'; status = 'yes' }) (& $L $paths) $on $null { param($P) if ($P -like '*cache') { 'users_can_write' } else { $null } }
    $script:Mp.MpCmd = { param($P) if ($P -like '*cache') { $null } else { $true } }
    $r10 = & $R ([pscustomobject]@{ choice = 'on'; status = 'yes' }) ([ordered]@{ Readable = $false; Paths = @() })
    $script:Mp.MpCmd = $null
    $sig = (@($r1, $r2, $r3, $r4, $r5, $r6, $r7, $r8, $r9, $r10) | ForEach-Object { '{0}/{1}' -f $_.state, $_.reason }) -join ' '
    Add-Result 'exclusion now: yes; no (not tried / removed); blocked; off; no_defender; unknown (hidden / partly); blocked by policy even when listed; unsafe' (
        $sig -eq 'yes/ no/not_tried no/removed blocked/tamper_protection off/skipped no_defender/ unknown/hidden blocked/policy unsafe/users_can_write unknown/hidden' -and
        @($r3.missing).Count -eq 1 -and $r1.set_at -eq '2026-10-13T04:00:00Z' -and (@($r9.unsafe) -join '|') -eq $paths[1]) $sig

    # ------------------------------------------------------------ 7. one real run of the collector (this user, no admin)
    $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $out = & $ps -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $Collector 2>$null } finally { $ErrorActionPreference = $old }
    $ms = $sw.ElapsedMilliseconds
    $j = $null; try { $j = (@($out) -join '') | ConvertFrom-Json } catch { }
    $okShape = $null -ne $j -and $j.PSObject.Properties['exclusion'] -and $j.PSObject.Properties['detections'] -and $j.PSObject.Properties['other_av'] -and
        $j.PSObject.Properties['exclusion_changes'] -and $j.PSObject.Properties['defender'] -and $j.exclusion.PSObject.Properties['unsafe'] -and
        @('yes', 'no', 'blocked', 'off', 'no_defender', 'unknown', 'unsafe') -contains [string]$j.exclusion.state -and
        @('ok', 'missing', 'denied', 'error') -contains [string]$j.events -and $j.collected_at -match '^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$'
    Add-Result 'collector: one JSON object with every part, under 15 s (as a normal user: Defender can''t be asked, state unknown)' ($okShape -and $LASTEXITCODE -eq 0 -and $ms -lt 15000) ("$ms ms: " + (@($out) -join '').Substring(0, [math]::Min(200, (@($out) -join '').Length)))
    $cText = [IO.File]::ReadAllText($Collector)
    Add-Result 'collector reads names, paths and times only: no file contents, never changes Defender' ($cText -notmatch '(?i)Get-Content|ReadAllBytes|Add-MpPreference|Set-MpPreference|Remove-MpPreference')

    # ------------------------------------------------------------ 8. the installer and Zabbix
    $iText = [IO.File]::ReadAllText($Installer)
    $first = $iText.IndexOf('Invoke-OrbitDefenderStep -Mode Install -Skip')
    $afterMesh = $iText.IndexOf('Invoke-OrbitDefenderStep -Mode Install -AfterMesh')
    Add-Result 'installer: -NoDefenderExclusion, the functions dot-sourced, the install call before the files are copied, the MeshCentral call after its install, the uninstall call before the data folder goes' (
        $iText -match '\[switch\]\$NoDefenderExclusion' -and $iText -match "collectors\\OrbitDefender\.ps1'" -and
        $first -gt 0 -and $first -lt $iText.IndexOf("`n    Copy-OrbitFiles") -and $afterMesh -gt $iText.IndexOf('try { Install-MeshAgent -ServerIp') -and
        ([regex]::Matches($iText, 'Invoke-OrbitDefenderStep -Mode Uninstall')).Count -eq 1 -and
        $iText.IndexOf('Invoke-OrbitDefenderStep -Mode Uninstall') -lt $iText.IndexOf('Removed $ProgramDir') -and
        $iText -match '-OrbitHosts \(@\(\$OrbitServer\) \+ \$DefaultServers\)')
    $conf = [IO.File]::ReadAllText((Join-Path $Agent 'zabbix\zabbix_agent2.d\orbit.conf'))
    $tpl = [IO.File]::ReadAllText((Join-Path $Repo 'infra\zabbix\orbit-windows-template.yaml'))
    Add-Result 'Zabbix: orbit.antivirus served (full PowerShell path) and in the Windows template (10 min, 30 s timeout)' (
        $conf -match '(?m)^UserParameter=orbit\.antivirus,C:\\Windows\\System32\\WindowsPowerShell\\v1\.0\\powershell\.exe .*\\collectors\\antivirus\.ps1"\s*$' -and
        $tpl -match 'key: orbit\.antivirus\s+delay: 10m\s+timeout: 30s')
    $readme = [IO.File]::ReadAllText((Join-Path $Agent 'README.md'))
    $sec = [regex]::Match($readme, '(?s)## Antivirus: allowing PC Helper.*?(?=\n## )').Value
    Add-Result 'agent README: allow only the installer''s folders; never the data root, %LOCALAPPDATA% or a process' (
        $sec -and $sec -match 'Never allow' -and $sec -notmatch '(?m)^- `C:\\ProgramData\\Orbit\\?`' -and $sec -notmatch '(?m)^- `%LOCALAPPDATA%' -and $sec -notmatch 'including the process')

    # ------------------------------------------------------------ 9. no VBScript, and the helper's launcher with its fallback
    $vbs = @(Get-ChildItem -LiteralPath $Agent -Recurse -Filter '*.vbs' -File)
    Add-Result 'no .vbs file in the agent' ($vbs.Count -eq 0) (($vbs | ForEach-Object { $_.FullName }) -join ', ')
    $hText = [IO.File]::ReadAllText((Join-Path $Agent 'helper\OrbitSessionHelper.ps1'))
    $start = [regex]::Match($hText, '(?s)function Start-NewHelper \{.*?\n\}').Value
    Add-Result 'session helper restarts itself as a hidden PowerShell (no .vbs)' ($start -match 'WindowStyle.*Hidden' -and $start -notmatch '(?i)wscript|\.vbs')
    $pkg = [IO.File]::ReadAllText((Join-Path $Repo 'infra\tools\New-OrbitAgentPackage.ps1'))
    Add-Result 'update package: no *.vbs pattern' ($pkg -notmatch "'\*\.vbs'")
    Add-Result 'tray: Orbit.exe /start-helper (HelperLauncher.cs) before the tray''s single-instance check; the tray checks 15 s later' (
        ([IO.File]::ReadAllText((Join-Path $Agent 'setup\src\Tray\TrayApp.cs')) -match '(?s)HelperLauncher\.Asked\(args\).*new Mutex\(true, @"Local\\Orbit\.Tray".*HelperLauncher\.EnsureRunningLater'))

    # The installer's choice of launcher (its functions, dot-sourced last: they bring the real OrbitDefender functions).
    . $Installer
    $ErrorActionPreference = 'Stop'
    $tdir = Join-Path $Root 'tray'
    New-Item -ItemType Directory -Path $tdir | Out-Null
    $texe = Join-Path $tdir 'Orbit.exe'
    $l1 = Get-OrbitHelperLaunch -TrayExe $texe -Version '0.3.2'
    Copy-Item -LiteralPath (Join-Path $env:SystemRoot 'System32\whoami.exe') -Destination $texe
    $fv = (Get-Item -LiteralPath $texe).VersionInfo
    $cur = '{0}.{1}.{2}' -f $fv.FileMajorPart, $fv.FileMinorPart, $fv.FileBuildPart
    $l2 = Get-OrbitHelperLaunch -TrayExe $texe -Version ('{0}.0.0' -f ($fv.FileMajorPart + 1)) -Probe { $true }
    $l3 = Get-OrbitHelperLaunch -TrayExe $texe -Version $cur -Probe { $false }
    $l4 = Get-OrbitHelperLaunch -TrayExe $texe -Version $cur -Probe { throw 'blocked by antivirus' }
    $l5 = Get-OrbitHelperLaunch -TrayExe $texe -Version $cur -Probe { $true }
    $sig = (@($l1, $l2, $l3, $l4, $l5) | ForEach-Object { $_.Via }) -join ' '
    Add-Result 'helper launcher: Orbit.exe only when installed, current and it really starts; missing / older / blocked: the hidden PowerShell' (
        $sig -eq 'powershell powershell powershell powershell tray' -and $l1.Argument -match '-WindowStyle Hidden -File ".*\\helper\\OrbitSessionHelper\.ps1"' -and
        $l5.Argument -eq '/start-helper' -and $l3.Why -match 'did not start' -and $l1.Argument -notmatch '(?i)wscript|\.vbs') "$sig / $($l3.Why)"
    $regText = [regex]::Match($iText, '(?s)function Register-OrbitTasks \{.*?\n\}').Value
    Add-Result 'logon task: registered with Get-OrbitHelperLaunch, corrected after the tray is installed, never wscript' (
        $regText -match 'Get-OrbitHelperLaunch -Initial' -and $regText -notmatch '(?i)wscript|\.vbs' -and
        $iText.IndexOf('Update-OrbitHelperLauncher   #') -gt $iText.IndexOf('[void](Install-OrbitTray)'))
} catch {
    Add-Result 'test run finished' $false ($_.Exception.Message + ' line ' + $_.InvocationInfo.ScriptLineNumber)
} finally {
    Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item Env:\ORBIT_DATA_DIR -ErrorAction SilentlyContinue
}

$failed = @($script:Results | Where-Object { $_.Result -eq 'FAIL' }).Count
$total = [int]$script:Results.Count   # (OrbitCommon.ps1 removed the System.Array type data: no @(...).Count arithmetic here)
Write-Host ''
Write-Host ("Result: {0} passed, {1} failed" -f ($total - [int]$failed), $failed)
if ($failed) { exit 1 }
exit 0
