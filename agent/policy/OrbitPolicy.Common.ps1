# OrbitPolicy.Common.ps1 - the fixed restriction map of agent 0.3.0 (Phase 3), shared by the policy engine
# (policy\Orbit-Policy.ps1, scheduled task "\Orbit\Orbit Policy", SYSTEM) and the read-only collector
# (collectors\policy.ps1, Zabbix key orbit.policy). Dot-sourced after collectors\OrbitCommon.ps1.
# Windows PowerShell 5.1 (Windows 10/11, Server 2016+), no modules.
#
# The server sends intent only (docs/policy-contract.md): a known setting, a mode (off / report / enforce) and a value
# from a fixed list. HOW a value is applied lives here, in signed agent code: fixed registry values (the machine
# policies a domain GPO would write), service start types, Wi-Fi filters and AppLocker rules for a fixed list of
# programs. A taken-over Orbit server can only switch these known restrictions; it can't name a key, a program or a
# command. Paths, values and reasons: docs/project/PHASE3-PLAN.md sections 4-6 and 9.
#
# Registry access goes through a context (New-OrbitPolicyContext): HKLM in production, or a throw-away key under
# HKCU\Software\OrbitPolicyTest-<name> for tests, so every write of the map can be tested without admin rights.
# Outside HKLM, services, netsh, AppLocker and ending programs are only simulated (policy\sim.json) and listed as
# planned actions. -PlanOnly (engine) lists every change and makes none.

# ---------------------------------------------------------------- the fixed list (contract section 1)
# Values in order from the loosest to the strictest ("stricter" in contract section 2 follows this order).
$script:PolicySettings = [ordered]@{
    usb_storage       = @('allowed', 'no_execute', 'read_only', 'company_only', 'blocked')
    cd_dvd            = @('allowed', 'blocked')
    phones_storage    = @('allowed', 'blocked')
    autorun           = @('allowed', 'off')
    downloads         = @('allowed', 'block_malware', 'block_programs', 'block_all')
    uploads           = @('allowed', 'blocked')
    rdp_clipboard     = @('allowed', 'text_in', 'blocked')
    rdp_drives        = @('allowed', 'blocked')
    rdp_devices       = @('allowed', 'blocked')
    clipboard_history = @('allowed', 'off')
    clipboard_log     = @('off', 'metadata', 'preview')   # record-only: what the tray's copy report keeps (see below)
    remote_tools      = @('allowed', 'blocked')
    wifi_office_only  = @('off', 'on')
    tethering         = @('allowed', 'blocked')   # internet from a phone over USB (request 143: the PC's hotspot is its own setting)
    hotspot           = @('allowed', 'blocked')   # this PC's own mobile hotspot and Internet Connection Sharing
    cloud_drives      = @('allowed', 'blocked')
    websites         = @('block', 'allow')   # + lists: sites (block these / allow only these) and always_allow
    screen_lock       = @('off')    # or the minutes '1'..'120' as a string; a smaller number is stricter
}
# The most permissive value of each setting. Enforcing it never writes or deletes anything of its own: Orbit only puts
# back what it recorded before it changed something (a PC's own setting from before Orbit is never removed).
$script:PolPermissive = @{
    usb_storage = 'allowed'; cd_dvd = 'allowed'; phones_storage = 'allowed'; autorun = 'allowed'; downloads = 'allowed'; uploads = 'allowed'
    rdp_clipboard = 'allowed'; rdp_drives = 'allowed'; rdp_devices = 'allowed'; clipboard_history = 'allowed'; remote_tools = 'allowed'
    wifi_office_only = 'off'; tethering = 'allowed'; hotspot = 'allowed'; cloud_drives = 'allowed'; screen_lock = 'off'; clipboard_log = 'metadata'
    websites = 'none'   # no value of its own: an empty block list is handled in Get-OrbitDesired
}
# Record-only settings block nothing: they only tell the tray app what its copy report keeps (docs/clipboard-report.md).
# No registry value; the engine writes policy\clipboard-log.json (readable for Users) after every run. Never "stricter"
# (applied at once, also outside the change window). Without an enforced value the tray keeps its default: metadata.
$script:PolRecordOnly = @('clipboard_log')
$script:ClipboardLogFile = 'clipboard-log.json'
$script:ClipboardDefault = 'metadata'
$script:PolicyModes = @('off', 'report', 'enforce')
$script:PolicyStates = @('ok', 'drift', 'conflict', 'restart_pending', 'waiting_window', 'report_only', 'unlocked', 'not_supported', 'error', 'off')

# Registry locations, relative to HKLM (64-bit view).
$script:PolRsd       = 'SOFTWARE\Policies\Microsoft\Windows\RemovableStorageDevices'
$script:PolDisk      = $script:PolRsd + '\{53f5630d-b6bf-11d0-94f2-00a0c91efb8b}'    # Removable Disks
$script:PolCd        = $script:PolRsd + '\{53f56308-b6bf-11d0-94f2-00a0c91efb8b}'    # CD and DVD
$script:PolWpd       = @(($script:PolRsd + '\{6AC27878-A6FA-4155-BA85-F98F491D4F33}'), ($script:PolRsd + '\{F33FDC04-D1AC-4E8E-9A30-19BBD4B108AE}'))  # WPD: phones, cameras (MTP)
$script:PolFveSys    = 'SYSTEM\CurrentControlSet\Policies\Microsoft\FVE'                # BitLocker: deny write to drives without BitLocker
$script:PolFveSw     = 'SOFTWARE\Policies\Microsoft\FVE'                                # BitLocker: the organisation's identification field
$script:PolExplorer  = 'SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\Explorer'
$script:PolSystem    = 'SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System'      # "Machine inactivity limit"
$script:PolWinSystem = 'SOFTWARE\Policies\Microsoft\Windows\System'
$script:PolTs        = 'SOFTWARE\Policies\Microsoft\Windows NT\Terminal Services'
$script:PolBrowsers  = [ordered]@{ chrome = 'SOFTWARE\Policies\Google\Chrome'; edge = 'SOFTWARE\Policies\Microsoft\Edge'; brave = 'SOFTWARE\Policies\BraveSoftware\Brave' }
$script:PolFirefox   = 'SOFTWARE\Policies\Mozilla\Firefox'
$script:PolOneDrive  = 'SOFTWARE\Policies\Microsoft\Windows\OneDrive'
$script:PolDevInst   = 'SOFTWARE\Policies\Microsoft\Windows\DeviceInstall\Restrictions'
# Phone USB tethering adapters (device installation "deny" list; compatible IDs): RNDIS (Android), RNDIS (misc class),
# RNDIS by Microsoft OS descriptor, NCM. Value names are fixed and high so they don't clash with a list the PC has.
$script:TetherIds    = [ordered]@{ '9001' = 'USB\Class_E0&SubClass_01&Prot_03'; '9002' = 'USB\Class_EF&SubClass_04&Prot_01'; '9003' = 'USB\MS_COMP_RNDIS'; '9004' = 'USB\Class_02&SubClass_0D' }
# BitLocker To Go identification field of company pendrives (company_only): IT stamps approved pendrives on a PC with
# this field (manage-bde -SetIdentifier), every PC writes only to drives that carry it.
$script:CompanyDriveId = 'ORBIT'
$script:DownloadValues = @{ allowed = 0; block_malware = 4; block_programs = 1; block_all = 3 }   # Chromium DownloadRestrictions
# The built-in program lists of remote_tools and cloud_drives (request 143): one entry per program the dashboard can tick.
# Key = the stable name the server sends in a setting's "items" (none sent = every program here). The server keeps the
# same keys and names (backend app/restriction_programs.py; a backend test reads this block and fails when they differ).
#   name    what the dashboard and the reports show
#   group   remote | torrent | cloud (the dashboard's sub-heading)
#   exe     process / file names, lower case, no .exe (AppLocker deny rule + program guard; a renamed copy is matched
#           by the file's own OriginalFilename too)
#   product start of the file's product name, lower case (a renamed or portable copy, e.g. AnyDesk saved as ad.exe)
# OneDrive has no program here: Windows' own OneDrive policy (DisableFileSyncNGSC) stops its sync. Windows' own Quick
# Assist and Remote Desktop (mstsc) are not on the list, nor is MeshCentral (Orbit's own remote control).
# catalog:begin
$script:PolicyCatalog = [ordered]@{
    remote_tools = [ordered]@{
        'anydesk'               = @{ name = 'AnyDesk'; group = 'remote'; exe = @('anydesk'); product = @('anydesk') }
        'teamviewer'            = @{ name = 'TeamViewer'; group = 'remote'; exe = @('teamviewer', 'teamviewer_service', 'tv_w32', 'tv_x64', 'teamviewer_desktop'); product = @('teamviewer') }
        'ultraviewer'           = @{ name = 'UltraViewer'; group = 'remote'; exe = @('ultraviewer', 'ultraviewer_desktop', 'ultraviewer_service'); product = @('ultraviewer') }
        'rustdesk'              = @{ name = 'RustDesk'; group = 'remote'; exe = @('rustdesk'); product = @('rustdesk') }
        'chrome_remote_desktop' = @{ name = 'Chrome Remote Desktop'; group = 'remote'; exe = @('remoting_host', 'remote_assistance_host'); product = @('chrome remote desktop') }
        'todesk'                = @{ name = 'ToDesk'; group = 'remote'; exe = @('todesk', 'todesk_service'); product = @('todesk') }
        'splashtop'             = @{ name = 'Splashtop'; group = 'remote'; exe = @('srstreamer', 'srserver', 'strwinclt'); product = @('splashtop') }
        'screenconnect'         = @{ name = 'ScreenConnect'; group = 'remote'; exe = @('screenconnect.windowsclient', 'screenconnect.clientservice'); product = @('screenconnect', 'connectwise control') }
        'radmin'                = @{ name = 'Radmin'; group = 'remote'; exe = @('radmin', 'rserver3'); product = @('radmin') }
        'vnc'                   = @{ name = 'VNC'; group = 'remote'; exe = @('vncviewer', 'vncserver', 'winvnc', 'tvnserver', 'tvnviewer'); product = @('realvnc', 'vnc viewer', 'vnc server', 'tightvnc', 'ultravnc', 'tigervnc') }
        'supremo'               = @{ name = 'Supremo'; group = 'remote'; exe = @('supremo', 'supremoservice'); product = @('supremo') }
        'ammyy'                 = @{ name = 'Ammyy Admin'; group = 'remote'; exe = @('aa_v3'); product = @('ammyy') }
        'aeroadmin'             = @{ name = 'AeroAdmin'; group = 'remote'; exe = @('aeroadmin'); product = @('aeroadmin') }
        'nomachine'             = @{ name = 'NoMachine'; group = 'remote'; exe = @('nxplayer', 'nxservice64'); product = @('nomachine') }
        'parsec'                = @{ name = 'Parsec'; group = 'remote'; exe = @('parsecd'); product = @('parsec') }
        'dwservice'             = @{ name = 'DWService'; group = 'remote'; exe = @('dwagent'); product = @('dwagent', 'dwservice') }
        'logmein'               = @{ name = 'LogMeIn'; group = 'remote'; exe = @('logmein', 'lmiguardiansvc'); product = @('logmein') }
        'zoho_assist'           = @{ name = 'Zoho Assist'; group = 'remote'; exe = @('zaservice'); product = @('zoho assist') }
        'utorrent'              = @{ name = 'uTorrent'; group = 'torrent'; exe = @('utorrent', 'utorrentie'); product = @('utorrent') }
        'bittorrent'            = @{ name = 'BitTorrent'; group = 'torrent'; exe = @('bittorrent', 'bittorrentie'); product = @('bittorrent') }
        'qbittorrent'           = @{ name = 'qBittorrent'; group = 'torrent'; exe = @('qbittorrent'); product = @('qbittorrent') }
        'vuze'                  = @{ name = 'Vuze'; group = 'torrent'; exe = @('vuze', 'azureus'); product = @('vuze') }
        'deluge'                = @{ name = 'Deluge'; group = 'torrent'; exe = @('deluge', 'deluged'); product = @('deluge') }
        'transmission'          = @{ name = 'Transmission'; group = 'torrent'; exe = @('transmission-qt', 'transmission-daemon'); product = @() }
        'tixati'                = @{ name = 'Tixati'; group = 'torrent'; exe = @('tixati'); product = @('tixati') }
        'bitcomet'              = @{ name = 'BitComet'; group = 'torrent'; exe = @('bitcomet'); product = @('bitcomet') }
        'frostwire'             = @{ name = 'FrostWire'; group = 'torrent'; exe = @('frostwire'); product = @('frostwire') }
    }
    cloud_drives = [ordered]@{
        'onedrive'              = @{ name = 'OneDrive'; group = 'cloud'; exe = @(); product = @(); onedrive = $true }
        'google_drive'          = @{ name = 'Google Drive'; group = 'cloud'; exe = @('googledrivefs', 'googledrivesync'); product = @('google drive') }
        'dropbox'               = @{ name = 'Dropbox'; group = 'cloud'; exe = @('dropbox'); product = @('dropbox') }
        'mega'                  = @{ name = 'MEGA'; group = 'cloud'; exe = @('megasync'); product = @('megasync') }
        'box'                   = @{ name = 'Box Drive'; group = 'cloud'; exe = @('box'); product = @() }
        'pcloud'                = @{ name = 'pCloud'; group = 'cloud'; exe = @('pcloud'); product = @('pcloud') }
        'icloud'                = @{ name = 'iCloud Drive'; group = 'cloud'; exe = @('iclouddrive'); product = @() }
    }
}
# catalog:end
# Derived from the catalog: setting -> program name -> what the report shows; product name start -> program name;
# program name -> catalog key.
$script:PolicyPrograms = [ordered]@{}
$script:PolicyProducts = [ordered]@{}
$script:PolicyProgramKey = @{}
foreach ($pset in $script:PolicyCatalog.Keys) {
    $script:PolicyPrograms[$pset] = [ordered]@{}
    foreach ($pkey in $script:PolicyCatalog[$pset].Keys) {
        $pe = $script:PolicyCatalog[$pset][$pkey]
        foreach ($px in $pe.exe) { $script:PolicyPrograms[$pset][$px] = $pe.name; $script:PolicyProgramKey[$px] = $pkey }
        foreach ($pp in $pe.product) { if (-not $script:PolicyProducts.Contains($pp) -and @($pe.exe).Count -gt 0) { $script:PolicyProducts[$pp] = $pe.exe[0] } }
    }
}
Remove-Variable -Name pset, pkey, pe, px, pp -ErrorAction SilentlyContinue
# The dashboard's own programs per setting (custom: a name and an .exe file name, request 143): at most this many, and
# never a Windows or Orbit program (ending one would break the PC or Orbit itself). The server refuses the same names
# (app/restriction_programs.py PROTECTED_EXE); this PC also refuses any program that exists in its Windows folders.
$script:PolMaxCustom = 50
$script:PolProtectedExe = @(
    'explorer', 'svchost', 'lsass', 'lsaiso', 'csrss', 'winlogon', 'wininit', 'services', 'smss', 'dwm', 'conhost', 'taskhostw',
    'sihost', 'ctfmon', 'fontdrvhost', 'logonui', 'userinit', 'rundll32', 'dllhost', 'spoolsv', 'audiodg', 'runtimebroker',
    'searchhost', 'searchindexer', 'startmenuexperiencehost', 'shellexperiencehost', 'wmiprvse', 'taskmgr', 'mmc', 'msiexec',
    'regedit', 'reg', 'sc', 'schtasks', 'netsh', 'gpupdate', 'cmd', 'powershell', 'powershell_ise', 'pwsh', 'wscript', 'cscript',
    'mstsc', 'rdpclip', 'msmpeng', 'mpcmdrun', 'securityhealthservice', 'securityhealthsystray', 'smartscreen',
    'orbit', 'orbit-setup', 'orbitsetup', 'zabbix_agent2', 'zabbix_agentd', 'meshagent', 'meshcentral'
)

function Resolve-PolProgramName {
    # The list name of a running program: its process name, else the file's own original name, else its product name
    # (a renamed or portable copy). $null when it is not on $Names.
    param([string]$ProcessName, [string]$OriginalFilename, [string]$ProductName, [string[]]$Names)
    $n = ([string]$ProcessName).ToLowerInvariant()
    if ($Names -contains $n) { return $n }
    $o = ([string]$OriginalFilename).Trim()
    if ($o) {
        $o = $o.ToLowerInvariant(); if ($o.EndsWith('.exe')) { $o = $o.Substring(0, $o.Length - 4) }
        if ($Names -contains $o) { return $o }
    }
    $p = ([string]$ProductName).Trim().ToLowerInvariant()
    if ($p) {
        foreach ($k in $script:PolicyProducts.Keys) {
            if ($p.StartsWith($k) -and ($Names -contains $script:PolicyProducts[$k])) { return $script:PolicyProducts[$k] }
        }
    }
    return $null
}
# Website lists (setting websites): at most this many sites and always-allowed sites per policy (the server's limits are
# lower: 900 and 52), so a browser's list never passes its 1000 entries.
$script:PolMaxSites = 900
$script:PolMaxAllow = 60
$script:PolicyMaxBytes = 256KB

# ---------------------------------------------------------------- small helpers
function Get-PolProp {
    # Property of ConvertFrom-Json output or a hashtable, exact name (JSON keys are case-sensitive), strict-mode safe.
    # A list comes back unrolled like any PowerShell output: wrap the call in @() where a list is expected.
    param($Object, [string]$Name)
    if ($null -eq $Object) { return $null }
    if ($Object -is [Collections.IDictionary]) {
        foreach ($k in @($Object.Keys)) { if ([string]$k -ceq $Name) { return $Object[$k] } }
        return $null
    }
    foreach ($p in $Object.PSObject.Properties) { if ($p.Name -ceq $Name) { return $p.Value } }
    return $null
}

function Get-PolPropRaw {
    # Like Get-PolProp, but a list comes back whole (to tell a list from a single value). Assign it; don't pipe it.
    param($Object, [string]$Name)
    if ($null -eq $Object) { return $null }
    foreach ($p in $Object.PSObject.Properties) { if ($p.Name -ceq $Name) { Write-Output -NoEnumerate $p.Value; return } }
    return $null
}

function Test-PolObject {
    # A JSON object from ConvertFrom-Json (a string wrapped in a PSObject also passes "-is [pscustomobject]").
    param($Value)
    return ($null -ne $Value -and $Value.PSObject.BaseObject -is [Management.Automation.PSCustomObject])
}

function Invoke-PolExe {
    # Runs a Windows tool by its full path without a window; returns @{ Code; Out }. Throws when it hangs.
    # Both pipes are read asynchronously and the wait comes first, so the timeout really fires (C21.3); a hung child is
    # ended and reported as an error for that setting.
    param([string]$Exe, [string]$Arguments, [int]$TimeoutMs = 30000)
    $psi = New-Object Diagnostics.ProcessStartInfo
    $psi.FileName = Join-Path $env:SystemRoot "System32\$Exe"
    $psi.Arguments = $Arguments
    $psi.UseShellExecute = $false; $psi.CreateNoWindow = $true; $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true
    $p = [Diagnostics.Process]::Start($psi)
    try {
        $outTask = $p.StandardOutput.ReadToEndAsync()
        $errTask = $p.StandardError.ReadToEndAsync()
        if (-not $p.WaitForExit($TimeoutMs)) {
            try { $p.Kill() } catch { }
            throw ('{0} {1} did not finish within {2} s and was ended' -f $Exe, $Arguments, [int]($TimeoutMs / 1000))
        }
        [void]$outTask.Wait(5000); [void]$errTask.Wait(5000)
        $o = $(if ($outTask.IsCompleted) { $outTask.Result } else { '' }); $e = $(if ($errTask.IsCompleted) { $errTask.Result } else { '' })
        return @{ Code = $p.ExitCode; Out = (($o + ' ' + $e) -replace '\s+', ' ').Trim() }
    } finally { $p.Dispose() }
}

function ConvertTo-PolPlain {
    # ConvertFrom-Json output -> ordered hashtables and arrays (easy to change and to write back).
    param($Object)
    if ($null -eq $Object) { return $null }
    if ($Object -is [Management.Automation.PSCustomObject]) {
        $h = [ordered]@{}
        foreach ($p in $Object.PSObject.Properties) { $h[$p.Name] = ConvertTo-PolPlain $p.Value }
        return $h
    }
    if ($Object -is [Collections.IDictionary]) {
        $h = [ordered]@{}
        foreach ($k in @($Object.Keys)) { $h[[string]$k] = ConvertTo-PolPlain $Object[$k] }
        return $h
    }
    if ($Object -is [Collections.IList] -and $Object -isnot [string]) {
        $list = New-Object System.Collections.Generic.List[object]
        foreach ($i in $Object) { $list.Add((ConvertTo-PolPlain $i)) }
        return , $list.ToArray()
    }
    return $Object
}

function Get-PolClip {
    param($Value, [int]$Max = 80)
    if ($null -eq $Value) { return '' }
    $t = ([string]$Value) -replace '[\x00-\x1f\x7f]', ' '
    if ($t.Length -gt $Max) { $t = $t.Substring(0, $Max) + '...' }
    return $t
}

function ConvertTo-PolIso {
    param([datetime]$Utc)
    return $Utc.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
}

function ConvertFrom-PolIso {
    # "2026-10-04T12:30:00Z" (or with an offset) -> a UTC DateTime; anything else -> $null.
    param($Text)
    if ($Text -isnot [string] -or $Text -notmatch '^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d{1,7})?)?(Z|[+-]\d{2}:\d{2})$') { return $null }
    $d = [datetime]::MinValue
    $styles = [Globalization.DateTimeStyles]::AdjustToUniversal -bor [Globalization.DateTimeStyles]::AssumeUniversal
    if ([datetime]::TryParse($Text, [Globalization.CultureInfo]::InvariantCulture, $styles, [ref]$d)) { return [datetime]::SpecifyKind($d, [DateTimeKind]::Utc) }
    return $null
}

function Read-PolJsonFile {
    # A JSON file as ordered hashtables; $null when it is missing or unreadable.
    param([string]$Path)
    try {
        if (-not (Test-Path -LiteralPath $Path)) { return $null }
        $text = [IO.File]::ReadAllText($Path).TrimStart([char]0xFEFF)
        if (-not $text.Trim()) { return $null }
        return (ConvertTo-PolPlain ($text | ConvertFrom-Json))
    } catch { return $null }
}

function Save-PolJsonFile {
    # Writes the JSON next to the file and swaps it in, so a reader never sees half a file.
    param([string]$Path, $Object, [int]$Depth = 10)
    $tmp = $Path + '.tmp'
    [IO.File]::WriteAllText($tmp, (ConvertTo-Json -InputObject $Object -Depth $Depth -Compress), (New-Object Text.UTF8Encoding($false)))
    if (Test-Path -LiteralPath $Path) { [IO.File]::Replace($tmp, $Path, [NullString]::Value) } else { [IO.File]::Move($tmp, $Path) }
}

function New-PolTarget {
    # What Orbit applies for one setting: mode, value, and its list: Wi-Fi names (wifi_office_only) or sites (websites;
    # Allow = the always-allowed sites). remote_tools / cloud_drives (request 143) also carry Items (the ticked built-in
    # programs as one space-separated text: $null = all of them, '' = none) and Custom (the dashboard's own programs:
    # @{ name; exe }). Text, not a list, so "none ticked" never turns into "not sent" on its way through PowerShell.
    param([string]$Mode = 'off', $Value = $null, $Ssids = @(), $Allow = @(), $Items = $null, $Custom = @())
    if ($Mode -eq 'off') { $Value = $null; $Ssids = @(); $Allow = @(); $Items = $null; $Custom = @() }
    $t = [ordered]@{ mode = $Mode; value = $Value; ssids = @($Ssids | Where-Object { $null -ne $_ }); allow = @($Allow | Where-Object { $null -ne $_ }) }
    if ($null -ne $Items) { $t['items'] = [string]$Items }
    $c = @(@($Custom) | Where-Object { $null -ne $_ } | ForEach-Object { [ordered]@{ name = [string](Get-PolProp $_ 'name'); exe = [string](Get-PolProp $_ 'exe') } })
    if ($c.Count -gt 0) { $t['custom'] = $c }
    return $t
}

function ConvertTo-PolTarget {
    # A stored target (hashtable from JSON) -> a clean target; anything odd -> off.
    param($Object)
    $m = [string](Get-PolProp $Object 'mode')
    if ($script:PolicyModes -cnotcontains $m) { return (New-PolTarget 'off') }
    return (New-PolTarget $m (Get-PolProp $Object 'value') @(Get-PolProp $Object 'ssids') @(Get-PolProp $Object 'allow') (Get-PolProp $Object 'items') @(Get-PolProp $Object 'custom'))
}

function Get-PolCustomKeys {
    # The dashboard's own programs of a target as sorted program names (lower case, no .exe).
    param($Target)
    return @(@(Get-PolProp $Target 'custom') | Where-Object { $null -ne $_ } | ForEach-Object { ConvertTo-PolExeName (Get-PolProp $_ 'exe') } | Where-Object { $_ } | Sort-Object -Unique)
}

function Test-PolSameTarget {
    param($A, $B)
    if ($null -eq $A -or $null -eq $B) { return $false }
    if ([string]$A.mode -cne [string]$B.mode -or [string]$A.value -cne [string]$B.value) { return $false }
    foreach ($prop in @('ssids', 'allow')) {
        $sa = @(@($A[$prop]) | Where-Object { $null -ne $_ } | Sort-Object); $sb = @(@($B[$prop]) | Where-Object { $null -ne $_ } | Sort-Object)
        if ($sa.Count -ne $sb.Count) { return $false }
        for ($i = 0; $i -lt $sa.Count; $i++) { if ([string]$sa[$i] -cne [string]$sb[$i]) { return $false } }
    }
    $ia = Get-PolProp $A 'items'; $ib = Get-PolProp $B 'items'
    if (($null -eq $ia) -ne ($null -eq $ib) -or [string]$ia -cne [string]$ib) { return $false }
    if (((Get-PolCustomKeys $A) -join '|') -cne ((Get-PolCustomKeys $B) -join '|')) { return $false }
    return $true
}

function Format-PolTarget {
    param($Target)
    if ($null -eq $Target -or $Target.mode -eq 'off') { return 'off' }
    $t = '{0} {1}' -f $Target.mode, $Target.value
    if (@($Target.ssids).Count -gt 0) { $t += ' (' + ((@($Target.ssids) | ForEach-Object { Get-PolClip $_ 32 }) -join ', ') + ')' }
    return $t
}

# ---------------------------------------------------------------- the program lists (request 143)
function ConvertTo-PolExeName {
    # "AnyDesk.exe" -> "anydesk" (the program name the guard and AppLocker use); '' for anything else.
    param($Exe)
    $x = ([string]$Exe).Trim().ToLowerInvariant()
    if ($x.EndsWith('.exe')) { $x = $x.Substring(0, $x.Length - 4) }
    return $x
}

function Test-PolCustomShape {
    # The dashboard's own program, by its form only: a name (1-64 letters, digits, space . _ -) and a plain file name
    # ending in .exe (no folder, at most 64 characters, starts with a letter or digit). The server's rule is the same
    # (app/restriction_programs.py custom_problem).
    param($Name, $Exe)
    if ($Name -isnot [string] -or $Name.Length -lt 1 -or $Name.Length -gt 64 -or $Name -cnotmatch '^[A-Za-z0-9 ._-]+$' -or -not $Name.Trim()) { return $false }
    if ($Exe -isnot [string] -or $Exe.Length -gt 64 -or $Exe -notmatch '^[A-Za-z0-9][A-Za-z0-9 ._-]*\.exe$') { return $false }
    return $true
}

function Test-PolProtectedProgram {
    # True for a program Orbit must never end or block: on the fixed list (Windows and Orbit's own), or a file of that
    # name in this PC's Windows folders. Checked again on every PC, whatever the server sent (defence in depth).
    param([string]$Name)
    if (-not $Name -or $script:PolProtectedExe -ccontains $Name) { return $true }
    if ($script:PolProtectedSeen.ContainsKey($Name)) { return $script:PolProtectedSeen[$Name] }
    $hit = $false
    foreach ($dir in @((Join-Path $env:SystemRoot 'System32'), (Join-Path $env:SystemRoot 'SysWOW64'), $env:SystemRoot)) {
        try { if (Test-Path -LiteralPath (Join-Path $dir ($Name + '.exe')) -PathType Leaf) { $hit = $true; break } } catch { $hit = $true; break }
    }
    if ($script:PolProtectedSeen.Count -lt 500) { $script:PolProtectedSeen[$Name] = $hit }
    return $hit
}
$script:PolProtectedSeen = @{}

function Get-PolProgramPlan {
    # What a remote_tools / cloud_drives target blocks: the ticked built-in programs (Items; $null = every program on the
    # list, as before request 143) and the dashboard's own programs (Custom). A $null target = the full built-in list.
    # Returns @{ Keys (ticked catalog keys); Names (program names); Labels (program name -> "AnyDesk (anydesk.exe)");
    # Custom (program names that came from the dashboard's own list); OneDrive (Windows' OneDrive policy too) }.
    param([string]$Setting, $Target = $null)
    $cat = $script:PolicyCatalog[$Setting]
    $out = @{ Keys = @(); Names = @(); Labels = [ordered]@{}; Custom = @(); OneDrive = $false }
    if ($null -eq $cat) { return $out }
    $keys = @($cat.Keys)
    $raw = Get-PolProp $Target 'items'
    if ($null -ne $raw) { $want = @(([string]$raw) -split ' ' | Where-Object { $_ }); $keys = @($keys | Where-Object { $want -ccontains $_ }) }
    $names = New-Object System.Collections.Generic.List[string]
    foreach ($k in $keys) {
        $e = $cat[$k]
        if ($e.ContainsKey('onedrive') -and $e['onedrive']) { $out.OneDrive = $true }
        foreach ($x in $e.exe) { if (-not $out.Labels.Contains($x)) { $names.Add($x); $out.Labels[$x] = ('{0} ({1}.exe)' -f $e.name, $x) } }
    }
    $custom = New-Object System.Collections.Generic.List[string]
    foreach ($c in @(Get-PolProp $Target 'custom')) {
        if ($null -eq $c) { continue }
        $x = ConvertTo-PolExeName (Get-PolProp $c 'exe')
        if (-not $x -or $out.Labels.Contains($x) -or (Test-PolProtectedProgram $x)) { continue }
        $names.Add($x); $custom.Add($x); $out.Labels[$x] = ('{0} ({1}.exe)' -f (Get-PolClip (Get-PolProp $c 'name') 64), $x)
    }
    $out.Keys = $keys; $out.Names = $names.ToArray(); $out.Custom = $custom.ToArray()
    return $out
}

function Get-PolProgramSet {
    # A program setting's target as a comparable list: the ticked catalog keys plus "custom:<name>".
    param([string]$Setting, $Target)
    $p = Get-PolProgramPlan $Setting $Target
    return @(@($p.Keys) + @($p.Custom | ForEach-Object { "custom:$_" }))
}

# ---------------------------------------------------------------- strict check of the server's answer (contract 2)
function Test-PolSsid {
    # An office Wi-Fi name that is safe to hand to netsh: 1-32 bytes, no control characters, no quote, no trailing \, no
    # Unicode format characters (category Cf: zero-width, bidirectional marks). The server (restrictions.clean_ssids)
    # uses the same rule (C21.15).
    param($Ssid)
    if ($Ssid -isnot [string] -or $Ssid.Length -eq 0) { return $false }
    if ([Text.Encoding]::UTF8.GetByteCount($Ssid) -gt 32) { return $false }
    if ($Ssid -match '[\x00-\x1f\x7f"]' -or $Ssid -match '\p{Cf}' -or $Ssid.EndsWith('\')) { return $false }
    return $true
}

function Test-PolSite {
    # A website pattern the browsers' list policies take: [http://|https://][.]host[:port][/path], lower-case host, no
    # wildcard, at most 200 characters. The server (text_rules.site_problem) uses the same rule and also saves
    # "*.site.com" as "site.com".
    param($Site)
    if ($Site -isnot [string] -or $Site.Length -eq 0 -or $Site.Length -gt 200) { return $false }
    $label = '[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
    $m = [regex]::Match($Site, ('^(?<scheme>https?://)?(?<dot>\.)?(?<host>' + $label + '(?:\.' + $label + ')*)(?::(?<port>\d{1,5}))?(?<path>/[A-Za-z0-9\-._~%/+=,;:@!$()&]*)?\z'), [Text.RegularExpressions.RegexOptions]::None)
    if (-not $m.Success) { return $false }
    if ($m.Groups['port'].Success -and ([int]$m.Groups['port'].Value -lt 1 -or [int]$m.Groups['port'].Value -gt 65535)) { return $false }
    return $true
}

function Get-PolSiteList {
    # A list of sites from the server's answer, checked: @{ Items; Why }. $Raw is the property as an array (Get-PolPropRaw).
    param($Raw, [string]$Name, [int]$Max, [switch]$NeedOne)
    if ($Raw -isnot [array]) { return @{ Items = @(); Why = "$Name must be a list of sites" } }
    $items = @()
    foreach ($s in $Raw) {
        if (-not (Test-PolSite $s)) { return @{ Items = @(); Why = "site '$(Get-PolClip $s 40)' in $Name is not allowed (use example.com, https://example.com/page or example.com:8443)" } }
        if ($items -cnotcontains $s) { $items += $s }
    }
    if ($items.Count -gt $Max) { return @{ Items = @(); Why = "$Name lists more than $Max sites" } }
    if ($NeedOne -and $items.Count -eq 0) { return @{ Items = @(); Why = "$Name must list at least one site" } }
    return @{ Items = $items; Why = $null }
}

function Get-PolProgramLists {
    # remote_tools / cloud_drives: items (a list of catalog keys; left out = every built-in program) and custom (at most
    # 50 @{ name; exe }), checked: @{ Items (space-separated text or $null); Custom; Why }. A list of the wrong form makes
    # the whole entry invalid (the last applied state is kept); a key this PC Helper doesn't know is ignored and reported;
    # a Windows or Orbit program on the custom list is left out and reported (Orbit never ends those).
    param([string]$Setting, $RawItems, $RawCustom, $Errs)
    $out = @{ Items = $null; Custom = @(); Why = $null }
    if ($null -ne $RawItems) {
        if ($RawItems -isnot [array]) { $out.Why = 'items must be a list of program names'; return $out }
        if ($RawItems.Count -gt 200) { $out.Why = 'items lists more than 200 programs'; return $out }
        $keys = @()
        foreach ($k in $RawItems) {
            if ($k -isnot [string] -or $k -cnotmatch '^[a-z0-9_]{1,40}$') { $out.Why = "program '$(Get-PolClip $k 40)' in items is not a program name"; return $out }
            if (-not $script:PolicyCatalog[$Setting].Contains($k)) { $Errs.Add("setting '$Setting': program '$k' is not known to this PC Helper; ignored"); continue }
            if ($keys -cnotcontains $k) { $keys += $k }
        }
        $out.Items = ($keys -join ' ')
    }
    if ($null -ne $RawCustom) {
        if ($RawCustom -isnot [array]) { $out.Why = 'custom must be a list of programs'; return $out }
        if ($RawCustom.Count -gt $script:PolMaxCustom) { $out.Why = "custom lists more than $($script:PolMaxCustom) programs"; return $out }
        $seen = @(); $list = @()
        foreach ($c in $RawCustom) {
            if (-not (Test-PolObject $c)) { $out.Why = 'a custom program is not an object'; return $out }
            foreach ($p in $c.PSObject.Properties) { if (@('name', 'exe') -cnotcontains $p.Name) { $Errs.Add("setting '$Setting': custom program: unknown key '$(Get-PolClip $p.Name 40)' ignored") } }
            $n = Get-PolProp $c 'name'; $x = Get-PolProp $c 'exe'
            if (-not (Test-PolCustomShape $n $x)) { $out.Why = "custom program '$(Get-PolClip $x 64)' is not a plain .exe file name with a name (letters, digits, space . _ -; at most 64 characters)"; return $out }
            $key = ConvertTo-PolExeName $x
            if ($seen -ccontains $key) { continue }
            $seen += $key
            if (Test-PolProtectedProgram $key) { $Errs.Add("setting '$Setting': custom program '$(Get-PolClip $x 64)' is a Windows or Orbit program; Orbit never blocks it"); continue }
            $list += [ordered]@{ name = $n; exe = $x }
        }
        $out.Custom = $list
    }
    return $out
}

function Test-PolValue {
    param([string]$Setting, $Value)
    if ($Value -isnot [string]) { return $false }
    if ($Setting -eq 'screen_lock') { return ($Value -cmatch '^(off|[1-9]|[1-9][0-9]|1[01][0-9]|120)$') }
    return (@($script:PolicySettings[$Setting]) -ccontains $Value)
}

function Read-OrbitPolicyKey {
    # policy-pubkey.txt (C:\ProgramData\Orbit, SYSTEM + Administrators): {"alg":"RSA-PKCS1-SHA256","key_id":"..","n":"<base64>","e":"<base64>"},
    # the format of update-pubkey.txt. Returns @{ Key; Error }; Key is $null with the reason in Error.
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return @{ Key = $null; Error = 'no policy public key on this PC (policy-pubkey.txt); reinstall or upgrade the Orbit agent' } }
    try {
        $k = ([IO.File]::ReadAllText($Path)).TrimStart([char]0xFEFF) | ConvertFrom-Json
        if ((Get-PolProp $k 'alg') -ne 'RSA-PKCS1-SHA256') { return @{ Key = $null; Error = 'policy public key is not RSA-PKCS1-SHA256' } }
        $n = [Convert]::FromBase64String([string](Get-PolProp $k 'n'))
        $e = [Convert]::FromBase64String([string](Get-PolProp $k 'e'))
        $start = 0; while ($start -lt $n.Length - 1 -and $n[$start] -eq 0) { $start++ }
        $n = [byte[]]($n[$start..($n.Length - 1)])
        if ($n.Length * 8 -lt 3072) { return @{ Key = $null; Error = 'policy public key is shorter than 3072 bits' } }
        return @{ Key = [pscustomobject]@{ Modulus = $n; Exponent = $e }; Error = $null }
    } catch { return @{ Key = $null; Error = ('policy public key is damaged: ' + (Get-PolClip $_.Exception.Message 80)) } }
}

function Test-OrbitPolicySignature {
    # RSASSA-PKCS1-v1_5 / SHA-256 over the exact UTF-8 bytes of the policy text. False on any problem.
    param([string]$PolicyText, [string]$SigBase64, $Key)
    try {
        $sig = [Convert]::FromBase64String($SigBase64)
        $data = (New-Object Text.UTF8Encoding($false)).GetBytes($PolicyText)
        $rsa = New-Object Security.Cryptography.RSACryptoServiceProvider
        try {
            $rsa.PersistKeyInCsp = $false
            $p = New-Object Security.Cryptography.RSAParameters
            $p.Modulus = $Key.Modulus; $p.Exponent = $Key.Exponent
            $rsa.ImportParameters($p)
            if ($rsa.KeySize -lt 3072) { return $false }
            return [bool]$rsa.VerifyData($data, 'SHA256', $sig)
        } finally { $rsa.Dispose() }
    } catch { return $false }
}

function ConvertFrom-OrbitSignedPolicy {
    # The server's answer is {"policy": "<JSON text>", "sig": "<base64>", "key_id": ".."}. Only a policy whose signature
    # verifies with the PC's policy public key is parsed (then by ConvertFrom-OrbitPolicyText, the strict check). A missing
    # or bad signature, or no key file, gives Policy = $null and the error "policy signature not valid ...": the caller
    # keeps the cached policy. Returns the same shape as ConvertFrom-OrbitPolicyText: @{ Policy; Errors }.
    param([string]$Text, [string]$KeyPath)
    $fail = { param([string]$Why) return [pscustomobject]@{ Policy = $null; Errors = @("policy signature not valid: $Why") } }
    if ($null -eq $Text -or [Text.Encoding]::UTF8.GetByteCount($Text) -gt $script:PolicyMaxBytes) { return (& $fail 'empty or larger than 256 KB') }
    $doc = $null
    try { $doc = $Text.TrimStart([char]0xFEFF) | ConvertFrom-Json } catch { return (& $fail 'the answer is not JSON') }
    if (-not (Test-PolObject $doc)) { return (& $fail 'the answer is not a JSON object') }
    $inner = Get-PolProp $doc 'policy'
    $sig = Get-PolProp $doc 'sig'
    if ($inner -isnot [string] -or $sig -isnot [string] -or -not $inner -or -not $sig) { return (& $fail 'the answer has no signature') }
    $k = Read-OrbitPolicyKey $KeyPath
    if (-not $k.Key) { return (& $fail $k.Error) }
    if (-not (Test-OrbitPolicySignature $inner $sig $k.Key)) { return (& $fail 'the signature does not match the policy') }
    return (ConvertFrom-OrbitPolicyText $inner)
}

function ConvertFrom-OrbitPolicyText {
    # Checks the server's answer strictly. Returns @{ Policy; Errors }. Policy is $null (the whole answer refused, the
    # cached one stays in force) when it isn't JSON, isn't format 1, or a core field is wrong. An unknown key, setting,
    # mode or value is ignored and reported; a known setting with an unknown mode / value / Wi-Fi list keeps what the PC
    # applied before (marked invalid).
    param([string]$Text)
    $errs = New-Object System.Collections.Generic.List[string]
    $refuse = { param([string]$Why) $errs.Add("policy refused: $Why"); return [pscustomobject]@{ Policy = $null; Errors = $errs.ToArray() } }
    if ($null -eq $Text -or [Text.Encoding]::UTF8.GetByteCount($Text) -gt $script:PolicyMaxBytes) { return (& $refuse 'empty or larger than 256 KB') }
    $doc = $null
    try { $doc = $Text.TrimStart([char]0xFEFF) | ConvertFrom-Json } catch { return (& $refuse ('not JSON: ' + (Get-PolClip $_.Exception.Message 120))) }
    if (-not (Test-PolObject $doc)) { return (& $refuse 'not a JSON object') }
    $known = @('format', 'policy_version', 'generated_at', 'profile', 'paused', 'settings', 'unlocks', 'stricter_allowed', 'request_token')
    foreach ($p in $doc.PSObject.Properties) { if ($known -cnotcontains $p.Name) { $errs.Add("unknown key '$(Get-PolClip $p.Name 40)' ignored") } }

    $format = Get-PolProp $doc 'format'
    if (-not (($format -is [int] -or $format -is [long]) -and $format -eq 1)) { return (& $refuse "format is '$(Get-PolClip $format 20)', not 1") }
    $version = Get-PolProp $doc 'policy_version'
    if ($version -isnot [string] -or $version -cnotmatch '^[0-9a-f]{16}$') { return (& $refuse 'policy_version is not 16 hex characters') }
    $paused = Get-PolProp $doc 'paused'
    if ($null -eq $paused) { $paused = $false } elseif ($paused -isnot [bool]) { return (& $refuse 'paused is not true or false') }
    $stricter = Get-PolProp $doc 'stricter_allowed'
    if ($null -eq $stricter) { $stricter = $false; $errs.Add('stricter_allowed missing: only loosening changes are applied') }
    elseif ($stricter -isnot [bool]) { return (& $refuse 'stricter_allowed is not true or false') }
    $settingsObj = Get-PolProp $doc 'settings'
    if (-not (Test-PolObject $settingsObj)) { return (& $refuse 'settings is not an object') }
    $generated = Get-PolProp $doc 'generated_at'
    $generatedAt = ConvertFrom-PolIso $generated
    if ($null -eq $generatedAt) { $errs.Add('generated_at is not a UTC time; ignored') }
    $profile = Get-PolProp $doc 'profile'
    if ($null -ne $profile -and $profile -isnot [string]) { $errs.Add('profile is not text; ignored'); $profile = $null }
    # The tray's "Ask IT for USB access" token (contract section 5): 64 lower-case hex, or left out.
    $requestToken = Get-PolProp $doc 'request_token'
    if ($null -ne $requestToken -and ($requestToken -isnot [string] -or $requestToken -cnotmatch '^[0-9a-f]{64}$')) {
        $errs.Add('request_token is not 64 hex characters; ignored'); $requestToken = $null
    }

    $names = @($script:PolicySettings.Keys)
    $settings = [ordered]@{}
    foreach ($p in $settingsObj.PSObject.Properties) {
        $name = $p.Name
        if ($names -cnotcontains $name) { $errs.Add("unknown setting '$(Get-PolClip $name 40)' ignored"); continue }
        $e = $p.Value
        $why = $null
        if (-not (Test-PolObject $e)) { $why = 'not an object' }
        else {
            $allowedKeys = @('mode', 'value'); if ($name -eq 'wifi_office_only') { $allowedKeys += 'ssids' }; if ($name -eq 'websites') { $allowedKeys += @('sites', 'always_allow') }
            if ($script:PolicyCatalog.Contains($name)) { $allowedKeys += @('items', 'custom') }
            foreach ($k in $e.PSObject.Properties) { if ($allowedKeys -cnotcontains $k.Name) { $errs.Add("setting '$name': unknown key '$(Get-PolClip $k.Name 40)' ignored") } }
            $mode = Get-PolProp $e 'mode'
            $value = Get-PolProp $e 'value'
            $ssids = @(); $allow = @(); $items = $null; $custom = @()
            if ($script:PolicyModes -cnotcontains $mode) { $why = "unknown mode '$(Get-PolClip $mode 30)'" }
            elseif ($mode -ne 'off' -and -not (Test-PolValue $name $value)) { $why = "unknown value '$(Get-PolClip $value 30)'" }
            elseif ($name -eq 'wifi_office_only' -and $mode -ne 'off' -and $value -eq 'on') {
                $raw = Get-PolPropRaw $e 'ssids'
                if ($raw -isnot [array]) { $why = 'value "on" needs the list of office Wi-Fi names (ssids)' }
                else {
                    foreach ($s in $raw) {
                        if (-not (Test-PolSsid $s)) { $why = "Wi-Fi name '$(Get-PolClip $s 40)' is not allowed (1-32 bytes, no quote or control character)"; break }
                        if ($ssids -cnotcontains $s) { $ssids += $s }
                    }
                    if (-not $why -and ($ssids.Count -eq 0 -or $ssids.Count -gt 32)) { $why = 'ssids must list 1 to 32 office Wi-Fi names' }
                }
            }
            elseif ($name -eq 'websites' -and $mode -ne 'off') {
                # The block / allow list rides in the target's ssids slot (sites) and allow slot (always allowed).
                $rawSites = Get-PolPropRaw $e 'sites'
                $rawAllow = Get-PolPropRaw $e 'always_allow'
                if ($null -eq $rawAllow) { $rawAllow = @() }
                $ls = Get-PolSiteList $rawSites 'sites' $script:PolMaxSites -NeedOne:($value -ceq 'allow')
                if ($ls.Why) { $why = $ls.Why } else {
                    $la = Get-PolSiteList $rawAllow 'always_allow' $script:PolMaxAllow
                    if ($la.Why) { $why = $la.Why } else { $ssids = @($ls.Items); $allow = @($la.Items) }
                }
            }
            if (-not $why -and $mode -ne 'off' -and $script:PolicyCatalog.Contains($name)) {
                # Which programs (request 143): the ticked built-in ones (items; left out = all of them) and the
                # dashboard's own ones (custom), checked again here whatever the server sent.
                $pl = Get-PolProgramLists $name (Get-PolPropRaw $e 'items') (Get-PolPropRaw $e 'custom') $errs
                if ($pl.Why) { $why = $pl.Why } else { $items = $pl.Items; $custom = @($pl.Custom) }
            }
        }
        if ($why) { $errs.Add("setting '$name': $why; the last applied state is kept"); $settings[$name] = [ordered]@{ invalid = $true; why = $why }; continue }
        $settings[$name] = New-PolTarget $mode $value $ssids $allow $items $custom
    }
    # An older server (before request 143) has one switch for phone tethering and the PC's own hotspot: the hotspot
    # then follows tethering, as it did before, its unlocks included.
    $hotspotInherited = $false
    if (-not $settings.Contains('hotspot') -and $settings.Contains('tethering')) {
        $t = $settings['tethering']
        $settings['hotspot'] = $(if ($t.Contains('invalid')) { [ordered]@{ invalid = $true; why = $t['why'] } } else { New-PolTarget $t.mode $t.value })
        $hotspotInherited = $true
    }

    $unlocks = @()
    $rawU = Get-PolPropRaw $doc 'unlocks'
    if ($null -ne $rawU) {
        if ($rawU -isnot [array]) { $errs.Add('unlocks is not a list; ignored') }
        else {
            foreach ($u in $rawU) {
                if ($unlocks.Count -ge 100) { $errs.Add('more than 100 unlocks; the rest ignored'); break }
                if (-not (Test-PolObject $u)) { $errs.Add('an unlock is not an object; ignored'); continue }
                foreach ($k in $u.PSObject.Properties) { if (@('id', 'setting', 'until') -cnotcontains $k.Name) { $errs.Add("unlock: unknown key '$(Get-PolClip $k.Name 40)' ignored") } }
                $id = Get-PolProp $u 'id'; $set = Get-PolProp $u 'setting'; $until = ConvertFrom-PolIso (Get-PolProp $u 'until')
                if (-not ($id -is [int] -or $id -is [long])) { $errs.Add('an unlock has no numeric id; ignored'); continue }
                if ($names -cnotcontains $set) { $errs.Add("unlock $id names an unknown setting '$(Get-PolClip $set 40)'; ignored"); continue }
                if ($null -eq $until) { $errs.Add("unlock $id has no valid UTC end time; ignored"); continue }
                $unlocks += [ordered]@{ id = [long]$id; setting = [string]$set; until = (ConvertTo-PolIso $until) }
                if ($hotspotInherited -and $set -ceq 'tethering') { $unlocks += [ordered]@{ id = [long]$id; setting = 'hotspot'; until = (ConvertTo-PolIso $until) } }
            }
        }
    }
    $policy = [ordered]@{
        format = 1; policy_version = $version
        generated_at = $(if ($generatedAt) { ConvertTo-PolIso $generatedAt } else { $null })
        profile = $(if ($profile) { Get-PolClip $profile 200 } else { $null })
        paused = [bool]$paused; stricter_allowed = [bool]$stricter
        settings = $settings; unlocks = $unlocks
        request_token = $requestToken
    }
    return [pscustomobject]@{ Policy = $policy; Errors = $errs.ToArray() }
}

# ---------------------------------------------------------------- "stricter" (contract section 2)
function Get-PolModeRank { param([string]$Mode) if ($Mode -eq 'enforce') { return 1 }; return 0 }

function Get-PolValueRank {
    param([string]$Setting, $Value)
    if ($Setting -eq 'screen_lock') { if (-not $Value -or $Value -eq 'off') { return 0 }; return (1000 - [int]$Value) }
    $i = [array]::IndexOf([string[]]@($script:PolicySettings[$Setting]), [string]$Value)
    return [Math]::Max(0, $i)
}

function Test-PolStricter {
    # True when going from the applied target $Old to $New tightens this PC: mode off/report -> enforce, a value further
    # right in the fixed list (screen_lock: fewer minutes), or an office Wi-Fi network dropped from the list. Report mode
    # changes nothing on the PC, so off <-> report is never stricter; an unlock, a pause or a looser value never is.
    param([string]$Setting, $New, $Old)
    if ($script:PolRecordOnly -contains $Setting) { return $false }   # records only, blocks nothing
    $nm = Get-PolModeRank $New.mode; $om = Get-PolModeRank $Old.mode
    if ($nm -ne $om) { return ($nm -gt $om) }
    if ($nm -eq 0) { return $false }
    if ($Setting -eq 'websites') { return (Test-PolWebsitesStricter $New $Old) }
    $nv = Get-PolValueRank $Setting $New.value; $ov = Get-PolValueRank $Setting $Old.value
    if ($nv -ne $ov) { return ($nv -gt $ov) }
    if ($Setting -eq 'wifi_office_only' -and $New.value -eq 'on') {
        foreach ($s in @($Old.ssids)) { if (@($New.ssids) -cnotcontains $s) { return $true } }
    }
    if ($script:PolicyCatalog.Contains($Setting) -and $New.value -eq 'blocked') {
        # A program ticked or added (request 143) blocks more; one unticked or removed blocks less.
        $old = @(Get-PolProgramSet $Setting $Old)
        foreach ($k in @(Get-PolProgramSet $Setting $New)) { if ($old -cnotcontains $k) { return $true } }
    }
    return $false
}

function Get-PolSiteHost {
    # The host of a site pattern (Test-PolSite form): no scheme, leading dot, port or path.
    param([string]$Site)
    $h = ($Site -replace '^https?://', '').TrimStart('.')
    return (($h -split '[:/]', 2)[0])
}

function Test-PolSitesOverlap {
    # True when a site of list A and a site of list B can match the same page: the same host, or one host is a
    # subdomain of the other (paths are ignored, so this errs on the side of "they overlap").
    # (PowerShell names ignore case: the loop variables must not be $a / $b.)
    param($ListA, $ListB)
    foreach ($siteA in @($ListA)) {
        $ha = Get-PolSiteHost $siteA
        foreach ($siteB in @($ListB)) {
            $hb = Get-PolSiteHost $siteB
            if ($ha -ceq $hb -or $ha.EndsWith('.' + $hb) -or $hb.EndsWith('.' + $ha)) { return $true }
        }
    }
    return $false
}

function Test-PolWebsitesStricter {
    # Both enforced. The sites ride in the target's ssids slot, the always-allowed ones in its allow slot.
    #   block -> block: a site added;  allow -> allow: a site dropped;  block -> allow: always (every other site closes);
    #   allow -> block: only when a blocked site overlaps one that was allowed. Fewer always-allowed sites: stricter.
    param($New, $Old)
    foreach ($s in @($Old.allow)) { if (@($New.allow) -cnotcontains $s) { return $true } }
    $newSites = @(@($New.ssids) | Where-Object { $_ }); $oldSites = @(@($Old.ssids) | Where-Object { $_ })
    if ($New.value -ceq 'block' -and $Old.value -ceq 'block') { foreach ($s in $newSites) { if ($oldSites -cnotcontains $s) { return $true } }; return $false }
    if ($New.value -ceq 'allow' -and $Old.value -ceq 'allow') { foreach ($s in $oldSites) { if ($newSites -cnotcontains $s) { return $true } }; return $false }
    if ($New.value -ceq 'allow') { return $true }
    return (Test-PolSitesOverlap $newSites $oldSites)
}

# ---------------------------------------------------------------- context, facts, simulation
function New-OrbitPolicyContext {
    # Root 'HKLM' = this PC (production). Root 'HKCU\Software\OrbitPolicyTest-<name>' = tests: every registry write
    # lands in that key, and services / netsh / AppLocker / programs are simulated in <DataDir>\policy\sim.json.
    param([string]$Root = 'HKLM', [Parameter(Mandatory = $true)][string]$DataDir, [switch]$PlanOnly, [string]$FactsFile)
    if ($Root -eq 'HKLM') {
        $base = [Microsoft.Win32.RegistryKey]::OpenBaseKey([Microsoft.Win32.RegistryHive]::LocalMachine, [Microsoft.Win32.RegistryView]::Registry64)
        $prefix = ''; $production = $true
    } elseif ($Root -match '^HKCU\\Software\\OrbitPolicyTest-[A-Za-z0-9-]{1,40}$') {
        $base = [Microsoft.Win32.RegistryKey]::OpenBaseKey([Microsoft.Win32.RegistryHive]::CurrentUser, [Microsoft.Win32.RegistryView]::Registry64)
        $prefix = $Root.Substring(5) + '\'; $production = $false
    } else { throw "RegistryRoot must be HKLM or HKCU\Software\OrbitPolicyTest-<name>, not '$Root'" }
    $ctx = @{
        Root = $Root; Base = $base; Prefix = $prefix; Production = $production; PlanOnly = [bool]$PlanOnly
        DataDir = $DataDir; PolicyDir = (Join-Path $DataDir 'policy')
        Actions = (New-Object System.Collections.Generic.List[object])
        Sim = $null; WlanState = $null; ReadCache = $null; Facts = $null
    }
    if (-not $production) {
        $sim = Read-PolJsonFile (Join-Path $ctx.PolicyDir 'sim.json')
        if ($null -eq $sim) { $sim = [ordered]@{} }
        foreach ($k in @('wlan', 'applocker', 'net')) { if ($null -eq $sim[$k]) { $sim[$k] = [ordered]@{} } }
        if ($null -eq $sim.net['wired']) { $sim.net['wired'] = $true }    # a working wired connection (simulated)
        if ($null -eq $sim.net['ssid']) { $sim.net['ssid'] = '' }         # the Wi-Fi network connected right now (simulated)
        if ($null -eq $sim.wlan['denyall']) { $sim.wlan['denyall'] = $false }
        if ($null -eq $sim.wlan['allow']) { $sim.wlan['allow'] = @() }
        if ($null -eq $sim.applocker['rules']) { $sim.applocker['rules'] = @() }
        if ($null -eq $sim.applocker['enforcement']) { $sim.applocker['enforcement'] = 'NotConfigured' }
        if ($null -eq $sim.applocker['foreign']) { $sim.applocker['foreign'] = $false }
        if ($null -eq $sim['appidsvc_start']) { $sim['appidsvc_start'] = 3 }
        if ($null -eq $sim['processes']) { $sim['processes'] = @() }
        $ctx.Sim = $sim
    }
    $ctx.Facts = Get-OrbitPolicyFacts -Ctx $ctx -FactsFile $FactsFile
    return $ctx
}

function Save-PolSim {
    param($Ctx)
    if ($Ctx.Production -or $Ctx.PlanOnly -or $null -eq $Ctx.Sim) { return }
    if (-not (Test-Path -LiteralPath $Ctx.PolicyDir)) { New-Item -ItemType Directory -Path $Ctx.PolicyDir -Force | Out-Null }
    Save-PolJsonFile (Join-Path $Ctx.PolicyDir 'sim.json') $Ctx.Sim
}

function Add-PolAction {
    # One change Orbit makes (or would make): for the -Json summary, -PlanOnly and the tests.
    param($Ctx, [string]$Setting, [string]$Kind, [string]$Text, [bool]$System = $false)
    $done = -not $Ctx.PlanOnly
    if ($System -and -not $Ctx.Production) { $done = $false }   # simulated outside HKLM
    $Ctx.Actions.Add([ordered]@{ setting = $Setting; kind = $Kind; text = $Text; done = $done })
}

function Get-PolLmValue {
    # One value from this PC's HKLM (64-bit view), read-only, $null when missing.
    param([string]$Path, [string]$Name)
    $k = $null
    try {
        $lm = [Microsoft.Win32.RegistryKey]::OpenBaseKey([Microsoft.Win32.RegistryHive]::LocalMachine, [Microsoft.Win32.RegistryView]::Registry64)
        $k = $lm.OpenSubKey($Path, $false)
        if (-not $k) { return $null }
        return $k.GetValue($Name, $null)
    } catch { return $null } finally { if ($k) { $k.Close() } }
}

function Test-PolLmKey {
    param([string]$Path)
    $k = $null
    try {
        $lm = [Microsoft.Win32.RegistryKey]::OpenBaseKey([Microsoft.Win32.RegistryHive]::LocalMachine, [Microsoft.Win32.RegistryView]::Registry64)
        $k = $lm.OpenSubKey($Path, $false)
        return [bool]$k
    } catch { return $false } finally { if ($k) { $k.Close() } }
}

function Get-OrbitPolicyFacts {
    # What this PC can do (all fast registry reads): edition (Home = "Core*"), build, RDP host, Wi-Fi, AppLocker,
    # BitLocker, the boot id (restart detection) and which services exist. A -FactsFile (tests, -PlanOnly) overrides.
    param($Ctx, [string]$FactsFile)
    $cv = 'SOFTWARE\Microsoft\Windows NT\CurrentVersion'
    $f = [ordered]@{}
    $f.edition = [string](Get-PolLmValue $cv 'EditionID'); if (-not $f.edition) { $f.edition = 'unknown' }
    $f.home = ($f.edition -match '^Core')
    $f.server = ([string](Get-PolLmValue $cv 'InstallationType') -like 'Server*')
    $b = 0; [void][int]::TryParse([string](Get-PolLmValue $cv 'CurrentBuildNumber'), [ref]$b); $f.build = $b
    $u = Get-PolLmValue $cv 'UBR'; $f.ubr = $(if ($null -ne $u) { [int]$u } else { 0 })
    $role = $null
    try {
        $inst = Read-PolJsonFile (Join-Path $Ctx.DataDir 'installed.json')
        $r = [string](Get-PolProp $inst 'role'); if (@('pc', 'server', 'rdp_server') -contains $r) { $role = $r }
    } catch { }
    if (-not $role) { $role = $(if ($f.server) { 'server' } else { 'pc' }) }
    $f.role = $role
    # Remote Desktop allowed: the policy value wins over the local setting (0 = connections allowed).
    $deny = Get-PolLmValue 'SOFTWARE\Policies\Microsoft\Windows NT\Terminal Services' 'fDenyTSConnections'
    if ($null -eq $deny) { $deny = Get-PolLmValue 'SYSTEM\CurrentControlSet\Control\Terminal Server' 'fDenyTSConnections' }
    $f.rdp_host = ($role -eq 'rdp_server') -or ($null -ne $deny -and [int]$deny -eq 0)
    $wifi = $false
    try { $wifi = @([Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces() | Where-Object { $_.NetworkInterfaceType -eq 'Wireless80211' }).Count -gt 0 } catch { }
    $f.wlan = $wifi -and (Test-PolLmKey 'SYSTEM\CurrentControlSet\Services\WlanSvc')
    $f.applocker = (-not $f.home) -and (Test-PolLmKey 'SYSTEM\CurrentControlSet\Services\AppIDSvc') -and
        (Test-Path -LiteralPath (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\Modules\AppLocker\AppLocker.psd1'))
    $f.bitlocker = Test-PolLmKey 'SYSTEM\CurrentControlSet\Services\BDESVC'
    $boot = Get-PolLmValue 'SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management\PrefetchParameters' 'BootId'
    if ($null -ne $boot) { $f.boot_id = [string]$boot }
    else {
        try { $f.boot_id = ConvertTo-PolIso (Get-CimInstance -ClassName Win32_OperatingSystem -Property LastBootUpTime -ErrorAction Stop).LastBootUpTime } catch { $f.boot_id = 'unknown' }
    }
    # Per-direction RDP clipboard: Server 2022 with the July 2024 update (KB5040437, build 20348.2582), Windows 11
    # 22H2 / 23H2 with the July 2024 update, Windows 11 24H2 / Server 2025 and newer (lab-checked per build).
    $f.clip_direction = ($f.build -eq 20348 -and $f.ubr -ge 2582) -or (($f.build -eq 22621 -or $f.build -eq 22631) -and $f.ubr -ge 3880) -or ($f.build -ge 26100)
    $svc = [ordered]@{}
    foreach ($s in @('USBSTOR', 'UASPStor', 'icssvc', 'SharedAccess')) { $svc[$s] = $(if ($Ctx.Production) { Test-PolLmKey "SYSTEM\CurrentControlSet\Services\$s" } else { $true }) }
    $f.services = $svc
    # A PC whose Windows starts from a USB disk (Windows To Go, a mini PC on a USB SSD) needs the USB storage drivers
    # to boot, so Orbit never turns them off there (request 141). Signs: a USB storage driver that starts at boot
    # (Start = 0), or the boot / system disk on USB. When the disks can't be read, it counts as yes (the safe side).
    # Internal SATA / NVMe disks never use these drivers.
    $f.usb_boot_disk = $false
    $f.usb_boot_unknown = $false
    if ($Ctx.Production) {
        foreach ($s in @('USBSTOR', 'UASPStor')) {
            $st = Get-PolLmValue "SYSTEM\CurrentControlSet\Services\$s" 'Start'
            if ($null -ne $st -and [int]$st -eq 0) { $f.usb_boot_disk = $true }
        }
        if (-not $f.usb_boot_disk) {
            try { $f.usb_boot_disk = @(Get-Disk -ErrorAction Stop | Where-Object { [string]$_.BusType -eq 'USB' -and ($_.IsBoot -or $_.IsSystem) }).Count -gt 0 }
            catch { $f.usb_boot_disk = $true; $f.usb_boot_unknown = $true }
        }
    }
    # Tethering (request 141): phone network adapters that are already installed are stopped too ("retroactive"),
    # unless the adapter this PC uses to reach Orbit is of that kind (some USB-C network adapters work like a phone's):
    # then only new ones are stopped, so the PC never loses its network. When it can't be told: the safe side.
    $f.tether_office_link = $false
    if ($Ctx.Production) {
        $f.tether_office_link = $true
        try {
            $ip = @([Net.Dns]::GetHostAddresses('orbit') | Where-Object { [string]$_.AddressFamily -eq 'InterNetwork' })
            if ($ip.Count -gt 0 -and -not $ip[0].ToString().StartsWith('127.')) {
                $r = @(Find-NetRoute -RemoteIPAddress $ip[0].ToString() -ErrorAction Stop)[0]
                $ad = Get-NetAdapter -InterfaceIndex ([int]$r.InterfaceIndex) -ErrorAction Stop
                $ids = @()
                if ($ad.PnPDeviceID) {
                    foreach ($key in @('DEVPKEY_Device_CompatibleIds', 'DEVPKEY_Device_HardwareIds')) {
                        $ids += @((Get-PnpDeviceProperty -InstanceId $ad.PnPDeviceID -KeyName $key -ErrorAction Stop).Data)
                    }
                }
                $match = $false
                foreach ($t in $script:TetherIds.Values) { foreach ($i in $ids) { if ([string]$i -like "$t*") { $match = $true } } }
                $f.tether_office_link = $match
            }
        } catch { $f.tether_office_link = $true }
    }
    if ($FactsFile) {
        $o = Read-PolJsonFile $FactsFile
        if ($null -eq $o) { throw "FactsFile is not readable JSON: $FactsFile" }
        foreach ($k in @($o.Keys)) {
            if ($k -eq 'services') { foreach ($s in @($o[$k].Keys)) { $f.services[$s] = [bool]$o[$k][$s] } }
            else { $f[$k] = $o[$k] }
        }
    }
    return $f
}

# ---------------------------------------------------------------- registry slots
function New-PolRegSlot {
    param([string]$Path, [string]$Name, $Data, [string]$Type = 'DWord', [switch]$NoActual)
    return @{ Kind = 'reg'; Path = $Path; Name = $Name; Type = $Type; Data = $Data; Service = $null; Stop = $false; NoActual = [bool]$NoActual; Id = "reg:$Path\$Name" }
}

function New-PolSvcSlot {
    # A service's start type (0 boot, 1 system, 2 auto, 3 manual, 4 disabled). Stop = also stop it when disabling.
    param([string]$Service, [int]$Start, [switch]$Stop)
    return @{ Kind = 'svc'; Path = "SYSTEM\CurrentControlSet\Services\$Service"; Name = 'Start'; Type = 'DWord'; Data = $Start; Service = $Service; Stop = [bool]$Stop; NoActual = $false; Id = "svc:$Service" }
}

function Read-OrbitRegValue {
    # @{ Exists; Type (RegistryValueKind name); Data } of one value under the context's root.
    param($Ctx, [string]$Path, [string]$Name)
    $key = "$Path|$Name"
    if ($null -ne $Ctx.ReadCache -and $Ctx.ReadCache.ContainsKey($key)) { return $Ctx.ReadCache[$key] }
    $out = @{ Exists = $false; Type = $null; Data = $null }
    $k = $null
    try {
        $k = $Ctx.Base.OpenSubKey($Ctx.Prefix + $Path, $false)
        if ($k -and @($k.GetValueNames()) -contains $Name) {
            $out = @{ Exists = $true; Type = [string]$k.GetValueKind($Name); Data = $k.GetValue($Name, $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames) }
        }
    } catch { } finally { if ($k) { $k.Close() } }
    if ($null -ne $Ctx.ReadCache) { $Ctx.ReadCache[$key] = $out }
    return $out
}

function Write-OrbitRegValue {
    # Sets one value under the context's root ($Data $null = deletes the value). Throws on failure, naming the value.
    param($Ctx, [string]$Path, [string]$Name, [string]$Type, $Data)
    if ($null -ne $Ctx.ReadCache) { $Ctx.ReadCache.Clear() }
    try {
        if ($null -eq $Data) {
            $k = $Ctx.Base.OpenSubKey($Ctx.Prefix + $Path, $true)
            if ($k) { try { $k.DeleteValue($Name, $false) } finally { $k.Close() } }
            return
        }
        $k = $Ctx.Base.CreateSubKey($Ctx.Prefix + $Path)
        if (-not $k) { throw "cannot open $Path for writing" }
        try {
            $kind = [Microsoft.Win32.RegistryValueKind]$Type
            switch ($Type) {
                'DWord' { $v = [int]$Data }
                'QWord' { $v = [long]$Data }
                'MultiString' { $v = [string[]]@($Data) }
                'Binary' { $v = [byte[]]$Data }
                default { $v = [string]$Data }
            }
            $k.SetValue($Name, $v, $kind)
        } finally { $k.Close() }
    } catch {
        # "Exception calling SetValue ... unauthorized" alone doesn't say which value or why. SYSTEM is refused only when
        # another program guards the key (seen: 360 Total Security on the browser policy keys, 19 Oct).
        $ex = $_.Exception; while ($ex.InnerException) { $ex = $ex.InnerException }
        $why = if ($ex -is [UnauthorizedAccessException] -or $ex -is [Security.SecurityException]) { ' (protected by another program, e.g. an antivirus)' } else { '' }
        throw ('{0}\{1}: {2}{3}' -f $Path, $Name, $ex.Message.Trim(), $why)
    }
}

function Test-OrbitSlotMatch {
    # Does the current value ($Current from Read-OrbitRegValue) equal what the slot wants? Data $null = must be absent.
    param($Slot, $Current)
    if ($null -eq $Slot.Data) { return (-not $Current.Exists) }
    if (-not $Current.Exists) { return $false }
    if ($Slot.Type -eq 'DWord') { return ($Current.Type -eq 'DWord' -and [int64]$Current.Data -eq [int64]$Slot.Data) }
    return ($Current.Type -eq $Slot.Type -and [string]$Current.Data -ceq [string]$Slot.Data)
}

function Format-PolData {
    param($Data)
    if ($null -eq $Data) { return 'missing' }
    if ($Data -is [array]) { return (Get-PolClip ($Data -join ';') 60) }
    return (Get-PolClip $Data 60)
}

function Format-PolSlotDiff {
    param($Slot, $Current)
    $now = if ($Current.Exists) { Format-PolData $Current.Data } else { 'missing' }
    if ($Slot.Kind -eq 'svc') { return ('{0} start type is {1}, should be {2}' -f $Slot.Service, $now, (Format-PolData $Slot.Data)) }
    return ('{0} is {1}, should be {2}' -f $Slot.Name, $now, (Format-PolData $Slot.Data))
}

function Get-PolStartWord {
    param([int]$Start, [bool]$Delayed)
    switch ($Start) { 0 { return 'boot' } 1 { return 'system' } 2 { if ($Delayed) { return 'delayed-auto' }; return 'auto' } 3 { return 'demand' } default { return 'disabled' } }
}

function Set-OrbitSlot {
    # Writes one slot. In production a service's start type goes through sc.exe (the service manager keeps its own copy
    # of it) and a disabled service with Stop is stopped; everything else is a registry write under the root.
    param($Ctx, [string]$Setting, $Slot, $Data, [string]$Type, [bool]$Delayed = $false)
    $where = '{0}\{1}\{2}' -f $Ctx.Root, $Slot.Path, $Slot.Name
    if ($Slot.Kind -eq 'svc') {
        if ($null -eq $Data) { return }   # a service start type is never deleted
        $args1 = 'config {0} start= {1}' -f $Slot.Service, (Get-PolStartWord ([int]$Data) $Delayed)
        Add-PolAction $Ctx $Setting 'service' ('sc.exe ' + $args1) $true
        if ($Ctx.PlanOnly) { return }
        if ($Ctx.Production) {
            $r = Invoke-PolExe 'sc.exe' $args1
            if ($r.Code -ne 0) { throw ('sc.exe {0} failed (exit {1}): {2}' -f $args1, $r.Code, (Get-PolClip $r.Out 160)) }
            if ($null -ne $Ctx.ReadCache) { $Ctx.ReadCache.Clear() }
        } else { Write-OrbitRegValue $Ctx $Slot.Path 'Start' 'DWord' $Data }
        if ($Slot.Stop -and [int]$Data -eq 4) {
            Add-PolAction $Ctx $Setting 'service' ('stop service {0}' -f $Slot.Service) $true
            if ($Ctx.Production) { try { Stop-Service -Name $Slot.Service -Force -ErrorAction Stop } catch { } }
        }
        if ([int]$Data -eq 2 -and $Ctx.Production) { try { Start-Service -Name $Slot.Service -ErrorAction Stop } catch { } }
        return
    }
    if ($null -eq $Data) { Add-PolAction $Ctx $Setting 'registry' "delete $where" }
    else { Add-PolAction $Ctx $Setting 'registry' ('set {0} = {1} ({2})' -f $where, (Format-PolData $Data), $Type) }
    if ($Ctx.PlanOnly) { return }
    Write-OrbitRegValue $Ctx $Slot.Path $Slot.Name $Type $Data
}

function ConvertTo-PolStored {
    # Registry data as JSON can keep it (binary as base64).
    param([string]$Type, $Data)
    if ($null -eq $Data) { return $null }
    switch ($Type) {
        'Binary' { return [Convert]::ToBase64String([byte[]]$Data) }
        'MultiString' { return , @([string[]]$Data) }
        'DWord' { return [int64]$Data }
        'QWord' { return [int64]$Data }
        default { return [string]$Data }
    }
}

function ConvertFrom-PolStored {
    param([string]$Type, $Data)
    if ($null -eq $Data) { return $null }
    if ($Type -eq 'Binary') { return , ([Convert]::FromBase64String([string]$Data)) }
    if ($Type -eq 'MultiString') { return , @([string[]]@($Data)) }
    if ($Type -eq 'DWord') { return [int]([int64]$Data) }
    return $Data
}

function New-PolBeforeRecord {
    # The value a slot had before Orbit first managed it (restored on off / undo / pause / uninstall).
    param($Ctx, $Slot)
    $cur = Read-OrbitRegValue $Ctx $Slot.Path $Slot.Name
    $rec = [ordered]@{ kind = $Slot.Kind; path = $Slot.Path; name = $Slot.Name; service = $Slot.Service; existed = [bool]$cur.Exists
                       type = $cur.Type; data = (ConvertTo-PolStored $cur.Type $cur.Data); delayed = $false }
    if ($Slot.Kind -eq 'svc') {
        $d = Read-OrbitRegValue $Ctx $Slot.Path 'DelayedAutostart'
        $rec.delayed = ($d.Exists -and [int64]$d.Data -eq 1)
    }
    return $rec
}

function Restore-OrbitRecord {
    # Puts one before-value back. Returns $true when something changed. Wi-Fi filters: Orbit removes only the ones it
    # added (a filter the PC already had is never touched).
    param($Ctx, [string]$Setting, $Rec)
    $kind = [string]$Rec['kind']
    if ($kind -eq 'wlan') {
        if ([bool]$Rec['existed']) { return $false }
        $w = Get-OrbitWlanState $Ctx
        if (-not $w.Ok) { throw ('the Wi-Fi filters could not be read: ' + $w.Error) }   # never drop a record we could not check
        if ($Rec['filter'] -eq 'denyall') {
            if (-not $w.DenyAll) { return $false }
            Invoke-OrbitNetsh $Ctx $Setting 'wlan delete filter permission=denyall networktype=infrastructure' 'denyall' $null $false
        } else {
            if ($w.Allow -cnotcontains [string]$Rec['ssid']) { return $false }
            Invoke-OrbitNetsh $Ctx $Setting ('wlan delete filter permission=allow ssid="{0}" networktype=infrastructure' -f $Rec['ssid']) 'allow' ([string]$Rec['ssid']) $false
        }
        return $true
    }
    $slot = @{ Kind = $kind; Path = [string]$Rec['path']; Name = [string]$Rec['name']; Service = $Rec['service']; Stop = $false; Type = $Rec['type']; Data = $null; Id = '' }
    $cur = Read-OrbitRegValue $Ctx $slot.Path $slot.Name
    if ([bool]$Rec['existed']) {
        $slot.Type = [string]$Rec['type']; $slot.Data = ConvertFrom-PolStored $slot.Type $Rec['data']
        if (Test-OrbitSlotMatch $slot $cur) { return $false }
        Set-OrbitSlot $Ctx $Setting $slot $slot.Data $slot.Type ([bool]$Rec['delayed'])
        return $true
    }
    if ($kind -eq 'svc' -or -not $cur.Exists) { return $false }
    Set-OrbitSlot $Ctx $Setting $slot $null 'DWord'
    return $true
}

# ---------------------------------------------------------------- Wi-Fi filters (netsh wlan)
function Get-OrbitWlanState {
    # The PC's user Wi-Fi filters ("netsh wlan show filters"; Group Policy filters are not Orbit's): the SSIDs on the
    # allow list and whether "deny all" is on. English Windows output (lab-checked); anything else gives Ok = $false.
    param($Ctx)
    if ($null -ne $Ctx.WlanState) { return $Ctx.WlanState }
    if (-not $Ctx.Production) {
        $s = @{ Ok = $true; DenyAll = [bool]$Ctx.Sim.wlan['denyall']; Allow = @($Ctx.Sim.wlan['allow'] | Where-Object { $_ }); Error = $null }
        $Ctx.WlanState = $s; return $s
    }
    $s = @{ Ok = $false; DenyAll = $false; Allow = @(); Error = $null }
    try {
        $psi = New-Object Diagnostics.ProcessStartInfo
        $psi.FileName = Join-Path $env:SystemRoot 'System32\netsh.exe'
        $psi.Arguments = 'wlan show filters'
        $psi.UseShellExecute = $false; $psi.CreateNoWindow = $true; $psi.RedirectStandardOutput = $true
        $p = [Diagnostics.Process]::Start($psi)
        $outTask = $p.StandardOutput.ReadToEndAsync()
        if (-not $p.WaitForExit(20000)) { try { $p.Kill() } catch { }; $p.Dispose(); throw 'netsh wlan show filters did not finish within 20 s and was ended' }
        [void]$outTask.Wait(5000)
        $lines = @($(if ($outTask.IsCompleted) { $outTask.Result } else { '' }) -split "`r?`n")
        $p.Dispose()
        $section = $null; $seen = 0
        foreach ($l in $lines) {
            $l = [string]$l
            if ($l -match '^\s*(Allow|Block) list on the system \((user|group policy)\)') { $section = '{0}-{1}' -f $Matches[1], $Matches[2]; $seen++; continue }
            $t = $l.Trim()
            if (-not $t -or $t -match '^-+$' -or $t -eq '<None>') { continue }
            if ($section -eq 'Allow-user' -and $t -match '^SSID: "(.*)", Type: Infrastructure') { $s.Allow += $Matches[1] }
            elseif ($section -eq 'Block-user' -and $t -notmatch '^SSID:' -and $t -match 'Infrastructure') { $s.DenyAll = $true }
        }
        if ($seen -eq 0) { $s.Error = 'netsh wlan show filters gave no filter lists (no WLAN service, or not English Windows)' } else { $s.Ok = $true }
    } catch { $s.Error = 'netsh wlan show filters failed: ' + (Get-PolClip $_.Exception.Message 120) }
    $Ctx.WlanState = $s
    return $s
}

function Invoke-OrbitNetsh {
    # One "netsh wlan add/delete filter" call. The SSID was checked (no quote or control character), so quoting it is safe.
    param($Ctx, [string]$Setting, [string]$Arguments, [string]$Filter, [string]$Ssid, [bool]$Add)
    Add-PolAction $Ctx $Setting 'wifi' ('netsh ' + $Arguments) $true
    if ($Ctx.PlanOnly) { return }
    if (-not $Ctx.Production) {
        if ($Filter -eq 'denyall') { $Ctx.Sim.wlan['denyall'] = $Add }
        else {
            $list = @($Ctx.Sim.wlan['allow'] | Where-Object { $_ -cne $Ssid })
            if ($Add) { $list += $Ssid }
            $Ctx.Sim.wlan['allow'] = $list
        }
    } else {
        $r = Invoke-PolExe 'netsh.exe' $Arguments 20000
        if ($r.Code -ne 0) { throw ('netsh {0} failed (exit {1}): {2}' -f $Arguments, $r.Code, (Get-PolClip $r.Out 160)) }
    }
    $Ctx.WlanState = $null
}

function Test-OrbitWiredUp {
    # A working wired connection: an Ethernet adapter that is up and has a usable IPv4 address (a trading LAN without a
    # gateway counts). Virtual, tunnel and Bluetooth adapters don't.
    param($Ctx)
    if (-not $Ctx.Production) { return [bool]$Ctx.Sim.net['wired'] }
    try {
        foreach ($n in [Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
            if ($n.OperationalStatus -ne 'Up') { continue }
            if ($n.NetworkInterfaceType -notin @('Ethernet', 'GigabitEthernet', 'FastEthernet', 'Ethernet3Megabit')) { continue }
            if ($n.Description -match 'Virtual|VMware|VirtualBox|Hyper-V|vEthernet|TAP-|Loopback|Bluetooth|Pseudo|Miniport|WAN') { continue }
            foreach ($a in $n.GetIPProperties().UnicastAddresses) {
                if ($a.Address.AddressFamily -eq 'InterNetwork' -and -not $a.Address.ToString().StartsWith('169.254.')) { return $true }
            }
        }
    } catch { }
    return $false
}

function Get-OrbitConnectedSsid {
    # The Wi-Fi network this PC is connected to right now ('netsh wlan show interfaces'; English Windows output), or ''.
    param($Ctx)
    if (-not $Ctx.Production) { return [string]$Ctx.Sim.net['ssid'] }
    try {
        $psi = New-Object Diagnostics.ProcessStartInfo
        $psi.FileName = Join-Path $env:SystemRoot 'System32\netsh.exe'
        $psi.Arguments = 'wlan show interfaces'
        $psi.UseShellExecute = $false; $psi.CreateNoWindow = $true; $psi.RedirectStandardOutput = $true
        $p = [Diagnostics.Process]::Start($psi)
        $outTask = $p.StandardOutput.ReadToEndAsync()
        if (-not $p.WaitForExit(20000)) { try { $p.Kill() } catch { }; $p.Dispose(); return '' }
        [void]$outTask.Wait(5000)
        $lines = @($(if ($outTask.IsCompleted) { $outTask.Result } else { '' }) -split "`r?`n")
        $p.Dispose()
        $connected = $false; $ssid = ''
        foreach ($l in $lines) {
            if ($l -match '^\s*State\s*:\s*(.+?)\s*$') { $connected = ($Matches[1] -eq 'connected'); $ssid = '' }
            elseif ($connected -and $l -match '^\s*SSID\s*:\s*(.*?)\s*$') { return $Matches[1] }
        }
    } catch { }
    return ''
}

function Test-OrbitNetworkSafeForWifiLimit {
    # Before "only office Wi-Fi" is applied: the PC keeps its network when the filters go on only if it has a working
    # wired connection or is connected to one of the office networks right now. @{ Ok; Detail }.
    param($Ctx, [string[]]$Ssids)
    if (Test-OrbitWiredUp $Ctx) { return @{ Ok = $true; Detail = $null } }
    $cur = Get-OrbitConnectedSsid $Ctx
    if ($cur -and @($Ssids) -ccontains $cur) { return @{ Ok = $true; Detail = $null } }
    return @{ Ok = $false; Detail = 'waiting: this PC has no working wired connection and is not on an office Wi-Fi network now; limiting Wi-Fi would cut this PC off the network' }
}

# ---------------------------------------------------------------- the map: setting + value -> how
function Get-OrbitDesired {
    # The fixed "how" for one setting and value on this PC:
    #   Slots    registry values / service start types (Data $null = the value must be absent)
    #   Wlan     office SSIDs (Wi-Fi filters), Programs: process names to block (AppLocker + program guard), with
    #            ProgramLabels (name -> what the report shows)
    #   Restart  Windows applies the change fully only after a restart (storage access rights, per-direction clipboard)
    #   Supported = $false + Detail when this PC can't do it (edition, Windows version, not an RDP host, no Wi-Fi).
    # Slots are filled even when not supported, so the actual state can still be read. $Target (remote_tools /
    # cloud_drives): which programs (items / custom, request 143); none = the full built-in list.
    param([string]$Setting, [string]$Value, [string[]]$Ssids = @(), $Facts, [string]$PolicyDir, [string[]]$Allow = @(), $Target = $null)
    $d = @{ Supported = $true; Detail = $null; Slots = @(); Wlan = $null; Programs = @(); ProgramLabels = [ordered]@{}; AppLockerSet = $null; Restart = $false; ClipLog = $null
            Permissive = ($script:PolPermissive[$Setting] -ceq $Value) }   # Permissive: Slots describe the value, but Orbit writes none of them
    $one = { param($on) if ($on) { 1 } else { $null } }
    switch ($Setting) {
        'usb_storage' {
            # Read safely: facts from an older facts file may not have these (then: no USB boot disk, as before).
            $usbBoot = $false; $usbUnknown = $false
            if ($Facts -is [System.Collections.IDictionary]) { $usbBoot = [bool]$Facts['usb_boot_disk']; $usbUnknown = [bool]$Facts['usb_boot_unknown'] }
            elseif ($null -ne $Facts) {
                if ($Facts.PSObject.Properties['usb_boot_disk']) { $usbBoot = [bool]$Facts.usb_boot_disk }
                if ($Facts.PSObject.Properties['usb_boot_unknown']) { $usbUnknown = [bool]$Facts.usb_boot_unknown }
            }
            $deny = @{ allowed = @(0, 0, 0); no_execute = @(0, 0, 1); read_only = @(0, 1, 1); company_only = @(0, 0, 1); blocked = @(1, 1, 1) }[$Value]
            if ($null -eq $deny) { $deny = @(0, 0, 0) }
            if ($Facts.home) {
                # Windows Home has no storage access policies: the USB storage drivers are turned off instead (KB823732;
                # UASPStor for USB 3 disks). Works at the next plug-in, "blocked" only.
                if ($Value -eq 'blocked' -and $usbBoot) {
                    $d.Supported = $false; $d.Detail = $(if ($usbUnknown) { 'The disks of this PC could not be read: the USB storage drivers stay on, to be safe' } else { 'Windows starts from a USB disk on this PC: the USB storage drivers stay on (turning them off would stop it from starting)' })
                } elseif ($Value -eq 'blocked') {
                    foreach ($s in @('USBSTOR', 'UASPStor')) { if ($Facts.services[$s]) { $d.Slots += New-PolSvcSlot $s 4 } }
                    $d.Detail = 'Windows Home: the USB storage drivers are off (applies at the next plug-in)'
                } elseif ($Value -ne 'allowed') {
                    $d.Supported = $false; $d.Detail = 'Windows Home has no USB read-only rules: only "allowed" or "blocked" (upgrade to Pro for the other modes)'
                }
                return $d
            }
            $d.Slots = @(
                (New-PolRegSlot $script:PolDisk 'Deny_Read' (& $one $deny[0])),
                (New-PolRegSlot $script:PolDisk 'Deny_Write' (& $one $deny[1])),
                (New-PolRegSlot $script:PolDisk 'Deny_Execute' (& $one $deny[2])))
            if ($Value -eq 'blocked') {
                # The "Removable Disks" rules miss USB disks that report themselves as fixed (external hard disks, USB
                # SSDs, some fast pendrives; lab test 22 Oct 2026). "Blocked" also turns the USB storage drivers off,
                # as on Windows Home: no USB disk mounts at all from the next plug-in. Unlocks and other values put
                # the drivers back (the engine restores what Orbit changed).
                if ($usbBoot) {
                    # Never on a PC that starts from a USB disk: the removable-disk rules above still apply.
                    $d.Detail = $(if ($usbUnknown) { 'The disks of this PC could not be read: removable USB disks are blocked, the USB storage drivers stay on to be safe (USB disks that report as fixed are not blocked)' } else { 'Windows starts from a USB disk on this PC: removable USB disks are blocked, the USB storage drivers stay on (USB disks that report as fixed are not blocked)' })
                } else {
                    foreach ($s in @('USBSTOR', 'UASPStor')) { if ($Facts.services[$s]) { $d.Slots += New-PolSvcSlot $s 4 } }
                }
            }
            if ($Value -eq 'company_only') {
                # Write only to BitLocker To Go pendrives stamped with the firm's identification field; read-only elsewhere.
                $d.Slots += New-PolRegSlot $script:PolFveSys 'RDVDenyWriteAccess' 1
                $d.Slots += New-PolRegSlot $script:PolFveSys 'RDVDenyCrossOrg' 1
                $d.Slots += New-PolRegSlot $script:PolFveSw 'IdentificationField' 1
                $d.Slots += New-PolRegSlot $script:PolFveSw 'IdentificationFieldString' $script:CompanyDriveId 'String'
                # Staff may not turn BitLocker on for a pendrive here ("Control use of BitLocker on removable drives":
                # on, "allow users to apply BitLocker" off): otherwise they could make their own "company" pendrive on
                # this PC. IT stamps company pendrives on a PC without this setting (request 141).
                $d.Slots += New-PolRegSlot $script:PolFveSw 'RDVConfigureBDE' 1
                $d.Slots += New-PolRegSlot $script:PolFveSw 'RDVAllowBDE' 0
                if (-not $Facts.bitlocker) { $d.Supported = $false; $d.Detail = 'BitLocker is not available on this PC (company pendrives need it)' }
            }
            $d.Restart = $true
        }
        'cd_dvd' {
            $on = ($Value -eq 'blocked')
            $d.Slots = @((New-PolRegSlot $script:PolCd 'Deny_Read' (& $one $on)), (New-PolRegSlot $script:PolCd 'Deny_Write' (& $one $on)))
            if ($on -and $Facts.home) { $d.Supported = $false; $d.Detail = 'Windows Home has no CD/DVD access rules' }
            $d.Restart = $true
        }
        'phones_storage' {
            $on = ($Value -eq 'blocked')
            foreach ($p in $script:PolWpd) { $d.Slots += New-PolRegSlot $p 'Deny_Read' (& $one $on); $d.Slots += New-PolRegSlot $p 'Deny_Write' (& $one $on) }
            if ($on -and $Facts.home) { $d.Supported = $false; $d.Detail = 'Windows Home has no phone (MTP) access rules' }
            $d.Restart = $true
        }
        'autorun' {
            $on = ($Value -eq 'off')
            $d.Slots = @((New-PolRegSlot $script:PolExplorer 'NoDriveTypeAutoRun' $(if ($on) { 255 } else { $null })), (New-PolRegSlot $script:PolExplorer 'NoAutorun' (& $one $on)))
        }
        'downloads' {
            $n = $script:DownloadValues[$Value]; if ($null -eq $n) { $n = 0 }
            foreach ($b in $script:PolBrowsers.Values) { $d.Slots += New-PolRegSlot $b 'DownloadRestrictions' $n }
            if ($Value -eq 'block_all') {
                # Firefox has no download block: its download folder is locked to one users can't write.
                $d.Slots += New-PolRegSlot $script:PolFirefox 'DownloadDirectory' (Join-Path $PolicyDir 'no-downloads') 'String' -NoActual
                $d.Slots += New-PolRegSlot $script:PolFirefox 'PromptForDownloadLocation' 0 -NoActual
            }
        }
        'uploads' {
            $on = ($Value -eq 'blocked')
            foreach ($b in @($script:PolBrowsers.Values) + $script:PolFirefox) { $d.Slots += New-PolRegSlot $b 'AllowFileSelectionDialogs' $(if ($on) { 0 } else { $null }) }
        }
        'rdp_clipboard' {
            switch ($Value) {
                'blocked' { $d.Slots = @((New-PolRegSlot $script:PolTs 'fDisableClip' 1), (New-PolRegSlot $script:PolTs 'CSClipLevel' $null), (New-PolRegSlot $script:PolTs 'SCClipLevel' $null)) }
                'text_in' {
                    # Text may go into the server (client -> server level 1), nothing comes out (server -> client level 0).
                    $d.Slots = @((New-PolRegSlot $script:PolTs 'fDisableClip' $null), (New-PolRegSlot $script:PolTs 'CSClipLevel' 1), (New-PolRegSlot $script:PolTs 'SCClipLevel' 0))
                    $d.Restart = $true
                    if (-not $Facts.clip_direction) { $d.Supported = $false; $d.Detail = 'per-direction RDP clipboard needs Windows Server 2022 with the July 2024 update (KB5040437) or newer' }
                }
                default { $d.Slots = @((New-PolRegSlot $script:PolTs 'fDisableClip' $null), (New-PolRegSlot $script:PolTs 'CSClipLevel' $null), (New-PolRegSlot $script:PolTs 'SCClipLevel' $null)) }
            }
            if (-not $Facts.rdp_host) { $d.Supported = $false; $d.Detail = 'not an RDP host (Remote Desktop is off on this PC)' }
        }
        'rdp_drives' {
            $d.Slots = @(New-PolRegSlot $script:PolTs 'fDisableCdm' (& $one ($Value -eq 'blocked')))
            if (-not $Facts.rdp_host) { $d.Supported = $false; $d.Detail = 'not an RDP host (Remote Desktop is off on this PC)' }
        }
        'rdp_devices' {
            # Phones and cameras passed into the session; smart cards (DSC tokens) are a separate setting and stay on.
            $d.Slots = @(New-PolRegSlot $script:PolTs 'fDisablePNPRedir' (& $one ($Value -eq 'blocked')))
            if (-not $Facts.rdp_host) { $d.Supported = $false; $d.Detail = 'not an RDP host (Remote Desktop is off on this PC)' }
        }
        'clipboard_history' {
            $on = ($Value -eq 'off')
            $d.Slots = @((New-PolRegSlot $script:PolWinSystem 'AllowClipboardHistory' $(if ($on) { 0 } else { $null })), (New-PolRegSlot $script:PolWinSystem 'AllowCrossDeviceClipboard' $(if ($on) { 0 } else { $null })))
        }
        'remote_tools' {
            if ($Value -eq 'blocked') {
                $plan = Get-PolProgramPlan 'remote_tools' $Target
                $d.Programs = @($plan.Names); $d.ProgramLabels = $plan.Labels; $d.AppLockerSet = 'remote_tools'
            }
        }
        'wifi_office_only' {
            if ($Value -eq 'on') { $d.Wlan = @($Ssids) }
            if (-not $Facts.wlan -and $Value -eq 'on') { $d.Supported = $false; $d.Detail = 'no Wi-Fi adapter on this PC' }
        }
        'websites' {
            # Chrome / Edge / Brave: URLBlocklist + URLAllowlist (values 1..n); Firefox: WebsiteFilter Block + Exceptions
            # (match patterns). $Ssids = the sites, $Allow = Orbit itself and the never-block sites (always open).
            $sites = @($Ssids | Where-Object { $_ }); $open = @($Allow | Where-Object { $_ })
            if ($Value -ceq 'allow') { $block = @('*'); $pass = @($sites + $open | Select-Object -Unique); $ffBlock = @('<all_urls>') }
            else { $block = $sites; $pass = $open; $ffBlock = @($sites | ForEach-Object { ConvertTo-PolFirefoxPattern $_ } | Where-Object { $_ }) }
            $ffPass = @($pass | ForEach-Object { ConvertTo-PolFirefoxPattern $_ } | Where-Object { $_ })
            if ($block.Count -eq 0) { $d.Permissive = $true }   # nothing to block: write nothing, only put back what Orbit set before
            else {
                # Up to ~3,800 slots for a full list: collected in a List (array += would copy the array each time).
                $slots = New-Object 'System.Collections.Generic.List[object]'
                foreach ($b in $script:PolBrowsers.Values) {
                    for ($i = 0; $i -lt $block.Count; $i++) { $slots.Add((New-PolRegSlot ($b + '\URLBlocklist') ([string]($i + 1)) $block[$i] 'String')) }
                    for ($i = 0; $i -lt $pass.Count; $i++) { $slots.Add((New-PolRegSlot ($b + '\URLAllowlist') ([string]($i + 1)) $pass[$i] 'String')) }
                }
                for ($i = 0; $i -lt $ffBlock.Count; $i++) { $slots.Add((New-PolRegSlot ($script:PolFirefox + '\WebsiteFilter\Block') ([string]($i + 1)) $ffBlock[$i] 'String')) }
                for ($i = 0; $i -lt $ffPass.Count; $i++) { $slots.Add((New-PolRegSlot ($script:PolFirefox + '\WebsiteFilter\Exceptions') ([string]($i + 1)) $ffPass[$i] 'String')) }
                $d.Slots = $slots.ToArray()
            }
        }
        'hotspot' {
            if ($Value -eq 'blocked') {
                # This PC's own mobile hotspot (icssvc) and Internet Connection Sharing (SharedAccess) off (until request
                # 143 a part of tethering). Note: SharedAccess off also stops Hyper-V's Default Switch NAT.
                foreach ($s in @('icssvc', 'SharedAccess')) { if ($Facts.services[$s]) { $d.Slots += New-PolSvcSlot $s 4 -Stop } }
            }
        }
        'tethering' {
            if ($Value -eq 'blocked') {
                # Internet from a phone over USB: phone USB network adapters (RNDIS / NCM) may not install.
                $d.Slots += New-PolRegSlot $script:PolDevInst 'DenyDeviceIDs' 1
                foreach ($k in $script:TetherIds.Keys) { $d.Slots += New-PolRegSlot ($script:PolDevInst + '\DenyDeviceIDs') $k $script:TetherIds[$k] 'String' }
                # Also phones that were set up before (request 141), unless this PC reaches Orbit over such an adapter.
                $officeLink = $true
                if ($Facts -is [System.Collections.IDictionary]) { if ($Facts.Contains('tether_office_link')) { $officeLink = [bool]$Facts['tether_office_link'] } }
                elseif ($null -ne $Facts -and $Facts.PSObject.Properties['tether_office_link']) { $officeLink = [bool]$Facts.tether_office_link }
                if ($officeLink) {
                    $d.Detail = 'phones set up on this PC before keep working: it reaches Orbit over a network adapter of the same kind (or that could not be checked); new phones are blocked'
                } else {
                    $d.Slots += New-PolRegSlot $script:PolDevInst 'DenyDeviceIDsRetroactive' 1
                }
            }
        }
        'cloud_drives' {
            $on = ($Value -eq 'blocked')
            $plan = $(if ($on) { Get-PolProgramPlan 'cloud_drives' $Target } else { $null })
            # OneDrive: Windows' own policy, only while OneDrive is ticked (request 143); unticked, Orbit leaves the value
            # alone (what it set before goes back to what the PC had).
            if (-not $on -or $plan.OneDrive) { $d.Slots = @(New-PolRegSlot $script:PolOneDrive 'DisableFileSyncNGSC' (& $one $on)) }
            if ($on) { $d.Programs = @($plan.Names); $d.ProgramLabels = $plan.Labels; $d.AppLockerSet = 'cloud_drives' }
        }
        'screen_lock' {
            if ($Value -and $Value -ne 'off') { $d.Slots = @(New-PolRegSlot $script:PolSystem 'InactivityTimeoutSecs' ([int]$Value * 60)) }
        }
        'clipboard_log' {
            # No registry value: the tray reads policy\clipboard-log.json, which the engine writes after the run.
            $d.ClipLog = $(if ($script:PolicySettings.clipboard_log -ccontains $Value) { $Value } else { $script:ClipboardDefault })
        }
    }
    return $d
}

function ConvertTo-PolFirefoxPattern {
    # A site pattern (Test-PolSite form) as a Firefox match pattern: scheme or *, the host with its subdomains (an exact
    # host with a leading dot, and an IP address), the path as a prefix. A port is dropped (match patterns have none).
    # $null for anything else (never "<all_urls>": in a block list that would close every site).
    param([string]$Site)
    # The scheme counts only with its "://" (else "httpbin.org" would read as scheme "http" + host "bin.org").
    $m = [regex]::Match($Site, '^(?:(?<scheme>https?)://)?(?<dot>\.)?(?<host>[^:/]+)(?::\d+)?(?<path>/.*)?\z')
    if (-not $m.Success) { return $null }
    $scheme = $(if ($m.Groups['scheme'].Success) { $m.Groups['scheme'].Value } else { '*' })
    $hostName = $m.Groups['host'].Value
    if (-not $m.Groups['dot'].Success -and $hostName -notmatch '^\d{1,3}(\.\d{1,3}){3}$') { $hostName = '*.' + $hostName }
    $path = $(if ($m.Groups['path'].Success -and $m.Groups['path'].Value.Length -gt 1) { $m.Groups['path'].Value + '*' } else { '/*' })
    return ($scheme + '://' + $hostName + $path)
}

function Read-OrbitClipboardLevel {
    # What the tray's copy report keeps now: the mode in policy\clipboard-log.json, else the default (metadata).
    param($Ctx)
    $doc = Read-PolJsonFile (Join-Path $Ctx.PolicyDir $script:ClipboardLogFile)
    $m = [string](Get-PolProp $doc 'mode')
    if ($script:PolicySettings.clipboard_log -ccontains $m) { return $m }
    return $script:ClipboardDefault
}

function Get-OrbitClipboardLevel {
    # The level for the tray from a run's state: the enforced value (after unlocks and a pause), else the default.
    param($State)
    $t = ConvertTo-PolTarget (Get-PolProp (Get-PolProp (Get-PolProp $State 'settings') 'clipboard_log') 'target')
    if ($t.mode -eq 'enforce' -and $script:PolicySettings.clipboard_log -ccontains [string]$t.value) { return [string]$t.value }
    return $script:ClipboardDefault
}

function Test-PolRsdSlot { param($Slot) return ([string]$Slot.Path).StartsWith($script:PolRsd, [StringComparison]::OrdinalIgnoreCase) }

# ---------------------------------------------------------------- programs: AppLocker + the program guard
function Get-PolRuleId {
    # A fixed AppLocker rule id per rule (derived from its name), so Orbit always finds its own rules again.
    param([string]$Key)
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $h = $sha.ComputeHash([Text.Encoding]::UTF8.GetBytes('orbit-policy-applocker:' + $Key)) } finally { $sha.Dispose() }
    return ([guid]::new([byte[]]$h[0..15])).ToString()
}

function Get-PolAppLockerRules {
    # Orbit's AppLocker rules for the given programs (program name -> label, e.g. 'anydesk' -> 'AnyDesk (anydesk.exe)'):
    # one deny path rule per program name, plus "allow everything else" (an AppLocker collection with any rule blocks what
    # it doesn't allow). No programs, no rules. Returns id -> @{ Name; Action; Path }.
    param($Programs)
    $rules = [ordered]@{}
    if ($null -eq $Programs -or $Programs.Count -eq 0) { return $rules }
    $rules[(Get-PolRuleId 'allow-all')] = @{ Name = 'Orbit: allow all other programs'; Action = 'Allow'; Path = '*' }
    foreach ($n in @($Programs.Keys)) {
        $rules[(Get-PolRuleId "deny:$n")] = @{ Name = ('Orbit: block {0}' -f $Programs[$n]); Action = 'Deny'; Path = ('*\{0}.exe' -f $n) }
    }
    return $rules
}

function Get-PolAllAppLockerIds {
    # The ids of every rule Orbit can make from its built-in lists (the dashboard's own programs are found by the rules'
    # description in Sync-OrbitAppLocker).
    $all = @((Get-PolRuleId 'allow-all'))
    foreach ($set in $script:PolicyPrograms.Keys) { foreach ($n in $script:PolicyPrograms[$set].Keys) { $all += Get-PolRuleId "deny:$n" } }
    return $all
}

function Read-PolGuardHeartbeat {
    # The program guard's heartbeat (policy\guard.json, written every minute while it runs).
    param($Ctx, [datetime]$NowUtc)
    $g = Read-PolJsonFile (Join-Path $Ctx.PolicyDir 'guard.json')
    $at = ConvertFrom-PolIso (Get-PolProp $g 'at')
    if ($null -eq $at -or [Math]::Abs(($NowUtc - $at).TotalSeconds) -gt 150) { return @() }
    return @(Get-PolProp $g 'names')
}

function Test-OrbitProgramsBlocked {
    # True when this setting's programs are blocked now: by Orbit's AppLocker rules (engine state) or by the running
    # program guard (heartbeat). -AssumeGuard: the engine is about to start the guard. $Names: the programs that should be
    # blocked; none given = the programs of the setting's target in the engine's state (all built-in ones when it has
    # none). Nothing to block counts as blocked.
    param($Ctx, [string]$Setting, $State, [datetime]$NowUtc, [switch]$AssumeGuard, $Names = $null)
    if ($AssumeGuard) { return $true }
    if ($null -eq $Names) { $Names = @((Get-PolProgramPlan $Setting (Get-PolStateTarget $State $Setting)).Names) }
    $want = @($Names | Where-Object { $_ })
    if ($want.Count -eq 0) { return $true }
    $al = Get-PolProp $State 'applocker'
    if ([bool](Get-PolProp $al 'active') -and @(Get-PolProp $al 'sets') -contains $Setting) { return $true }
    $names = @(Read-PolGuardHeartbeat $Ctx $NowUtc)
    return (@($want | Where-Object { $names -notcontains $_ }).Count -eq 0)
}

function Get-PolStateTarget {
    # The target the engine applied last for one setting ($null when it has none or it was off).
    param($State, [string]$Setting)
    $t = ConvertTo-PolTarget (Get-PolProp (Get-PolProp (Get-PolProp $State 'settings') $Setting) 'target')
    if ($t.mode -eq 'off') { return $null }
    return $t
}

# ---------------------------------------------------------------- compliance and actual values (read-only)
function Test-OrbitDesiredState {
    # This PC against a desired map: @{ Ok; Detail = the first difference }.
    param($Ctx, [string]$Setting, $Desired, $State, [datetime]$NowUtc, [switch]$AssumeGuard)
    if ($null -ne $Desired.ClipLog) {
        $cur = Read-OrbitClipboardLevel $Ctx
        if ($cur -cne $Desired.ClipLog) { return @{ Ok = $false; Detail = "the tray's $($script:ClipboardLogFile) says '$cur', should be '$($Desired.ClipLog)'" } }
    }
    if (-not $Desired.Permissive) {
        foreach ($slot in $Desired.Slots) {
            $cur = Read-OrbitRegValue $Ctx $slot.Path $slot.Name
            if (-not (Test-OrbitSlotMatch $slot $cur)) { return @{ Ok = $false; Detail = (Format-PolSlotDiff $slot $cur) } }
        }
    }
    if ($null -ne $Desired.Wlan) {
        $w = Get-OrbitWlanState $Ctx
        if (-not $w.Ok) { return @{ Ok = $false; Detail = $w.Error } }
        foreach ($s in @($Desired.Wlan)) { if ($w.Allow -cnotcontains $s) { return @{ Ok = $false; Detail = "Wi-Fi allow filter for '$(Get-PolClip $s 32)' is missing" } } }
        if (-not $w.DenyAll) { return @{ Ok = $false; Detail = 'Wi-Fi filter "deny all other networks" is missing' } }
    }
    if (@($Desired.Programs).Count -gt 0 -and -not (Test-OrbitProgramsBlocked $Ctx $Setting $State $NowUtc -AssumeGuard:$AssumeGuard -Names @($Desired.Programs))) {
        return @{ Ok = $false; Detail = 'programs are not blocked (no Orbit AppLocker rule and the Orbit program guard is not running)' }
    }
    return @{ Ok = $true; Detail = $null }
}

function Get-OrbitActualValue {
    # The value this PC has now for a setting, in the setting's own words ('other' when it matches none of them).
    param($Ctx, [string]$Setting, $State, [datetime]$NowUtc)
    switch ($Setting) {
        'screen_lock' {
            $v = Read-OrbitRegValue $Ctx $script:PolSystem 'InactivityTimeoutSecs'
            if ($v.Exists -and $v.Type -eq 'DWord' -and [int64]$v.Data -gt 0) { return [string][int][Math]::Ceiling([int64]$v.Data / 60.0) }
            return 'off'
        }
        'wifi_office_only' {
            if (-not $Ctx.Facts.wlan) { return 'off' }
            $w = Get-OrbitWlanState $Ctx
            if (-not $w.Ok) { return $null }
            if ($w.DenyAll) { return 'on' }; return 'off'
        }
        'downloads' {
            # Chrome / Edge / Brave must agree; no value = 0 (the browsers' default, "allowed").
            $nums = @(foreach ($b in $script:PolBrowsers.Values) {
                $v = Read-OrbitRegValue $Ctx $b 'DownloadRestrictions'
                if (-not $v.Exists) { 0 } elseif ($v.Type -eq 'DWord') { [int64]$v.Data } else { -1 }
            })
            $u = @($nums | Select-Object -Unique)
            if ($u.Count -eq 1) { foreach ($k in $script:PolicySettings.downloads) { if ($script:DownloadValues[$k] -eq $u[0]) { return $k } } }
            return 'other'
        }
        'websites' {
            # Chrome / Edge / Brave must agree on the first URLBlocklist entry: "*" = allow only, a site = block list.
            $firsts = @(foreach ($b in $script:PolBrowsers.Values) { $v = Read-OrbitRegValue $Ctx ($b + '\URLBlocklist') '1'; if ($v.Exists) { [string]$v.Data } else { '' } })
            $u = @($firsts | Select-Object -Unique)
            if ($u.Count -ne 1) { return 'other' }
            if ($u[0] -eq '') { return 'none' }
            if ($u[0] -ceq '*') { return 'allow' }; return 'block'
        }
        'remote_tools' { if (Test-OrbitProgramsBlocked $Ctx $Setting $State $NowUtc) { return 'blocked' }; return 'allowed' }
        'clipboard_log' { return (Read-OrbitClipboardLevel $Ctx) }
        'cloud_drives' {
            # Only what the applied target asks for counts (request 143): OneDrive's policy while OneDrive is ticked,
            # the ticked programs. Nothing ticked at all: blocked (there is nothing to block).
            $plan = Get-PolProgramPlan $Setting (Get-PolStateTarget $State $Setting)
            $od = Read-OrbitRegValue $Ctx $script:PolOneDrive 'DisableFileSyncNGSC'
            $odOn = ($od.Exists -and $od.Type -eq 'DWord' -and [int64]$od.Data -eq 1)
            $pOn = (@($plan.Names).Count -gt 0) -and (Test-OrbitProgramsBlocked $Ctx $Setting $State $NowUtc -Names @($plan.Names))
            $odOk = ($odOn -or -not $plan.OneDrive); $pOk = ($pOn -or @($plan.Names).Count -eq 0)
            if ($odOk -and $pOk -and ($odOn -or $pOn -or -not $plan.OneDrive)) { return 'blocked' }
            if (-not $odOn -and -not $pOn) { return 'allowed' }; return 'other'
        }
    }
    $values = @($script:PolicySettings[$Setting]); [array]::Reverse($values)   # the strictest match wins
    foreach ($v in $values) {
        $d = Get-OrbitDesired -Setting $Setting -Value $v -Facts $Ctx.Facts -PolicyDir $Ctx.PolicyDir
        $ok = $true
        foreach ($slot in $d.Slots) {
            if ($slot.NoActual) { continue }
            if (-not (Test-OrbitSlotMatch $slot (Read-OrbitRegValue $Ctx $slot.Path $slot.Name))) { $ok = $false; break }
        }
        if ($ok) { return $v }
    }
    return 'other'
}

function Get-OrbitWouldChange {
    # Report mode: what enforcing would change, as short text ("Deny_Write is missing, should be 1; ...").
    param($Ctx, $Desired, [string]$Setting, $State, [datetime]$NowUtc)
    if ($null -ne $Desired.ClipLog) {
        # Report mode keeps the default in force (the file says so after this run).
        if ($script:ClipboardDefault -ceq $Desired.ClipLog) { return 'nothing would change' }
        return "would change: the copy report from '$($script:ClipboardDefault)' to '$($Desired.ClipLog)'"
    }
    $diff = @()
    if (-not $Desired.Permissive) {
        foreach ($slot in $Desired.Slots) {
            $cur = Read-OrbitRegValue $Ctx $slot.Path $slot.Name
            if (-not (Test-OrbitSlotMatch $slot $cur)) { $diff += Format-PolSlotDiff $slot $cur }
        }
    }
    if ($null -ne $Desired.Wlan) {
        $w = Get-OrbitWlanState $Ctx
        if ($w.Ok -and -not $w.DenyAll) { $diff += 'Wi-Fi limited to ' + ((@($Desired.Wlan) | ForEach-Object { Get-PolClip $_ 32 }) -join ', ') }
    }
    if (@($Desired.Programs).Count -gt 0 -and -not (Test-OrbitProgramsBlocked $Ctx $Setting $State $NowUtc -Names @($Desired.Programs))) {
        $diff += ('{0} listed program(s) blocked' -f @($Desired.Programs).Count)
    }
    if ($diff.Count -eq 0) { return 'nothing would change' }
    $t = 'would change: ' + (($diff | Select-Object -First 4) -join '; ')
    if ($diff.Count -gt 4) { $t += "; and $($diff.Count - 4) more" }
    return (Get-PolClip $t 250)
}

function Get-OrbitPolicySettingsReport {
    # The "settings" part of orbit.policy (contract section 3) from the engine's state.json and the values read now.
    # Every known setting is listed (mode "off" ones too, with their actual value).
    param($Ctx, $State, [datetime]$NowUtc)
    $out = [ordered]@{}
    $ss = Get-PolProp $State 'settings'
    foreach ($name in $script:PolicySettings.Keys) {
        $s = Get-PolProp $ss $name
        $mode = [string](Get-PolProp $s 'mode'); if ($script:PolicyModes -cnotcontains $mode) { $mode = 'off' }
        $required = Get-PolProp $s 'required'; if ($mode -eq 'off') { $required = $null }
        $target = ConvertTo-PolTarget (Get-PolProp $s 'target')
        $engine = [string](Get-PolProp $s 'state')
        $detail = Get-PolProp $s 'detail'
        $actual = $null
        try { $actual = Get-OrbitActualValue $Ctx $name $State $NowUtc } catch { $detail = 'reading the actual value failed: ' + (Get-PolClip $_.Exception.Message 120) }
        $st = 'off'
        if (@('not_supported', 'waiting_window', 'unlocked', 'error') -contains $engine) { $st = $engine }
        elseif ($target.mode -eq 'enforce') {
            $d = Get-OrbitDesired -Setting $name -Value $target.value -Ssids @($target.ssids) -Allow @($target.allow) -Facts $Ctx.Facts -PolicyDir $Ctx.PolicyDir -Target $target
            $re = @(Get-PolProp $s 'reapplies' | Where-Object { $c = ConvertFrom-PolIso $_; $c -and ($NowUtc - $c).TotalHours -lt 24 })
            $chk = Test-OrbitDesiredState $Ctx $name $d $State $NowUtc
            if ($re.Count -ge 3) { $st = 'conflict'; $detail = "re-applied $($re.Count) times in 24 h; something on the PC keeps changing it back" + $(if (-not $chk.Ok) { ' (' + $chk.Detail + ')' } else { '' }) }
            elseif (-not $chk.Ok) { $st = 'drift'; $detail = $chk.Detail }
            elseif ($d.Restart -and [string](Get-PolProp $s 'restart_boot') -eq [string]$Ctx.Facts.boot_id) { $st = 'restart_pending'; $detail = 'Windows applies this fully after the next restart' }
            else { $st = 'ok' }
        } elseif ($target.mode -eq 'report') { $st = 'report_only' }
        if ($null -ne $required) { $required = [string]$required }
        $out[$name] = [ordered]@{ mode = $mode; required = $required; actual = $actual; state = $st; detail = $(if ($detail) { Get-PolClip $detail 250 } else { $null }) }
    }
    return $out
}
