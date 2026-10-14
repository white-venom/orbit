#Requires -Version 5.1
<#
.SYNOPSIS
    Checks the security settings of the Orbit agent (security review 2026-09-28). Changes nothing on this PC.

.DESCRIPTION
    Plain PowerShell (no Pester), runs as a normal user; temp files only, deleted afterwards.
      1. zabbix_agent2.conf.template: no listening port (Server= empty, no ListenIP), system.run denied,
         an allow-list ending in DenyKey=*.
      2. Every item key in infra\zabbix\orbit-windows-template.yaml is allowed by that list (Zabbix rules:
         in order, first match wins), and dangerous built-in keys (files, registry, WMI, web, commands) are denied.
      3. orbit.conf runs powershell.exe by its full path only (no PATH lookup as SYSTEM).
      4. Install-Orbit.ps1, dot-sourced (its functions only): the rendered agent config with and without a PSK,
         the PSK checks, the powershell path swap, and the data-folder repair (links removed without touching
         their targets, files of untrusted owners removed, user files in idle\ kept).

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File agent\tests\Test-AgentHardening.ps1
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$Agent = Split-Path -Parent $PSScriptRoot
$Repo = Split-Path -Parent $Agent
$ConfTemplate = Join-Path $Agent 'zabbix\zabbix_agent2.conf.template'
$OrbitConf = Join-Path $Agent 'zabbix\zabbix_agent2.d\orbit.conf'
$TemplateYaml = Join-Path $Repo 'infra\zabbix\orbit-windows-template.yaml'
$Installer = Join-Path $Agent 'installer\Install-Orbit.ps1'
$Root = Join-Path $env:TEMP ('orbit-hardening-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $Root | Out-Null
$script:Results = New-Object System.Collections.Generic.List[object]

function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Test = $Name; Ok = $Ok })
    Write-Host ('{0}  {1}  {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}

# ---------------------------------------------------------------- Zabbix key rules
function Split-ZabbixKey([string]$Key) {
    $i = $Key.IndexOf('[')
    if ($i -lt 0) { return @($Key, $null) }
    return @($Key.Substring(0, $i), $Key.Substring($i + 1).TrimEnd(']'))
}

function Test-KeyPattern([string]$Pattern, [string]$Key) {
    # Zabbix AllowKey/DenyKey matching: '*' matches anything; "name" matches only keys without parameters,
    # "name[...]" only keys with parameters; '*' inside either part is a wildcard.
    if ($Pattern -eq '*') { return $true }
    $p = Split-ZabbixKey $Pattern; $k = Split-ZabbixKey $Key
    $glob = { param($g, $s) $s -like $g.Replace('[', '`[').Replace(']', '`]') }
    if (-not (& $glob $p[0] $k[0])) { return $false }
    if ($null -eq $p[1]) { return ($null -eq $k[1]) }
    if ($null -eq $k[1]) { return $false }
    return (& $glob $p[1] $k[1])
}

function Test-KeyAllowed([object[]]$Rules, [string]$Key) {
    foreach ($r in $Rules) { if (Test-KeyPattern $r.Pattern $Key) { return ($r.Kind -eq 'AllowKey') } }
    return $true   # Zabbix default: allowed
}

try {
    # ------------------------------------------------------------ 1. agent config template
    $tplText = [IO.File]::ReadAllText($ConfTemplate)
    $lines = @($tplText -split "`r?`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ -and -not $_.StartsWith('#') })
    $server = @($lines | Where-Object { $_ -match '^Server=' })
    Add-Result 'agent listens on no port (Server= is empty)' ($server.Count -eq 1 -and $server[0] -eq 'Server=') ($server -join ' | ')
    Add-Result 'no ListenIP / ListenPort / StatusPort line' (@($lines | Where-Object { $_ -match '^(ListenIP|ListenPort|StatusPort)=' }).Count -eq 0)
    $rules = @($lines | Where-Object { $_ -match '^(AllowKey|DenyKey)=' } | ForEach-Object {
            $kv = $_ -split '=', 2; [pscustomobject]@{ Kind = $kv[0]; Pattern = $kv[1] } })
    Add-Result 'system.run denied first' ($rules.Count -gt 0 -and $rules[0].Kind -eq 'DenyKey' -and $rules[0].Pattern -eq 'system.run[*]')
    Add-Result 'allow-list ends with DenyKey=*' ($rules.Count -gt 0 -and $rules[-1].Kind -eq 'DenyKey' -and $rules[-1].Pattern -eq '*')

    # ------------------------------------------------------------ 2. template keys vs. rules
    $keys = @(Select-String -LiteralPath $TemplateYaml -Pattern '^\s+key:\s*(.+?)\s*$' | ForEach-Object { $_.Matches[0].Groups[1].Value.Trim("'", '"') } | Select-Object -Unique)
    $denied = @($keys | Where-Object { -not (Test-KeyAllowed $rules $_) })
    Add-Result "every Orbit template key is allowed ($($keys.Count) keys)" ($keys.Count -gt 10 -and $denied.Count -eq 0) ($denied -join ', ')
    $dangerous = @('vfs.file.contents[C:\Windows\win.ini]', 'vfs.file.contents', 'vfs.file.get[C:\Users\x\notes.txt]', 'vfs.dir.get[C:\]',
        'vfs.file.regexp[C:\x,pass]', 'registry.data[HKLM\SAM\SAM,V]', 'registry.get[HKLM\SECURITY]', 'wmi.get[root\cimv2,select * from Win32_Process]',
        'wmi.getall[root\cimv2,select * from Win32_UserAccount]', 'web.page.get[127.0.0.1,/,80]', 'system.run[whoami]', 'system.run[cmd /c calc,nowait]',
        'net.tcp.port[192.168.5.1,445]', 'proc.get[]', 'perf_counter[\Processor(_Total)\% Processor Time]', 'eventlog[Security]', 'orbit')
    $allowedBad = @($dangerous | Where-Object { Test-KeyAllowed $rules $_ })
    Add-Result 'file, registry, WMI, web, command and scan keys are denied' ($allowedBad.Count -eq 0) ($allowedBad -join ', ')
    Add-Result 'orbit.* keys with and without parameters are allowed' ((Test-KeyAllowed $rules 'orbit.inventory') -and (Test-KeyAllowed $rules 'orbit.linecheck["10.0.0.1"]') -and -not (Test-KeyAllowed $rules 'orbitx.inventory[1]'))
    # Agent 0.2.4: the new items are in the template, allowed, and served by orbit.conf.
    $newKeys = @('orbit.activity', 'orbit.events', 'orbit.neighbors')
    $confText = [IO.File]::ReadAllText($OrbitConf)
    $missing = @($newKeys | Where-Object { ($keys -notcontains $_) -or -not (Test-KeyAllowed $rules $_) -or ($confText -notmatch ('(?m)^UserParameter=' + [regex]::Escape($_) + ',')) })
    Add-Result "agent 0.2.4 keys ($($newKeys -join ', ')): in the template, allowed and in orbit.conf" ($missing.Count -eq 0) ($missing -join ', ')
    # Agent 0.3.0: orbit.policy (restrictions, read-only), the same way, with the template's 5 min / 30 s settings.
    $polBlock = [regex]::Match([IO.File]::ReadAllText($TemplateYaml), '(?ms)^\s+key: orbit\.policy\s*$.*?(?=^\s+- uuid:|^\s+discovery_rules:)').Value
    $polOk = ($keys -contains 'orbit.policy') -and (Test-KeyAllowed $rules 'orbit.policy') -and ($confText -match '(?m)^UserParameter=orbit\.policy,.*\\collectors\\policy\.ps1"\s*$') -and
             ($polBlock -match 'delay: 5m') -and ($polBlock -match 'timeout: 30s') -and ($polBlock -match 'history: 7d') -and ($polBlock -match 'value_type: TEXT')
    Add-Result 'agent 0.3.0 key orbit.policy: in the template (5m, 30s, 7d, text), allowed and in orbit.conf' $polOk
    # The copy-paste report: orbit.clipboard (1m, 30s, 7d, text, discard unchanged), the same way.
    $clipBlock = [regex]::Match([IO.File]::ReadAllText($TemplateYaml), '(?ms)^\s+key: orbit\.clipboard\s*$.*?(?=^\s+- uuid:|^\s+discovery_rules:)').Value
    $clipOk = ($keys -contains 'orbit.clipboard') -and (Test-KeyAllowed $rules 'orbit.clipboard') -and ($confText -match '(?m)^UserParameter=orbit\.clipboard,.*\\collectors\\clipboard\.ps1"\s*$') -and
              ($clipBlock -match 'delay: 1m') -and ($clipBlock -match 'timeout: 30s') -and ($clipBlock -match 'value_type: TEXT') -and ($clipBlock -match 'DISCARD_UNCHANGED_HEARTBEAT')
    Add-Result 'copy-paste report key orbit.clipboard: in the template (1m, 30s, text, discard unchanged), allowed and in orbit.conf' $clipOk
    # Wake readiness: orbit.power (15m, 30s, 7d, text, discard unchanged), the same way.
    $powBlock = [regex]::Match([IO.File]::ReadAllText($TemplateYaml), '(?ms)^\s+key: orbit\.power\s*$.*?(?=^\s+- uuid:|^\s+discovery_rules:)').Value
    $powOk = ($keys -contains 'orbit.power') -and (Test-KeyAllowed $rules 'orbit.power') -and ($confText -match '(?m)^UserParameter=orbit\.power,.*\\collectors\\power\.ps1"\s*$') -and
             ($powBlock -match 'delay: 15m') -and ($powBlock -match 'timeout: 30s') -and ($powBlock -match 'value_type: TEXT') -and ($powBlock -match 'DISCARD_UNCHANGED_HEARTBEAT')
    Add-Result 'wake readiness key orbit.power: in the template (15m, 30s, text, discard unchanged), allowed and in orbit.conf' $powOk

    # ------------------------------------------------------------ 3. orbit.conf
    $ups = @(Get-Content -LiteralPath $OrbitConf | Where-Object { $_ -match '^UserParameter=' })
    $bad = @($ups | Where-Object { ($_ -split ',', 2)[1] -notmatch '^C:\\Windows\\System32\\WindowsPowerShell\\v1\.0\\powershell\.exe ' })
    Add-Result "every UserParameter runs powershell.exe by full path ($($ups.Count))" ($ups.Count -ge 10 -and $bad.Count -eq 0) ($bad -join ' | ')

    # ------------------------------------------------------------ 4. installer functions
    $unit = @'
param($Installer, $Root, $ConfTemplate)
$ErrorActionPreference = 'Stop'
. $Installer
# Keep every write inside the test folder.
$DataDir = Join-Path $Root 'pd'; $LogFile = Join-Path $Root 'install.log'; $PskFile = Join-Path $Root 'pd\zabbix-agent.psk'
$DefaultPskSource = Join-Path $Root 'no-such-package.psk'
New-Item -ItemType Directory -Path $DataDir -Force | Out-Null
function Emit([string]$n, [bool]$ok, [string]$d = '') { '{0}|{1}|{2}' -f $(if ($ok) { 'PASS' } else { 'FAIL' }), $n, $d }
function Throws([scriptblock]$b, [string]$expect) { try { & $b; return $false } catch { return ($_.Exception.Message -match $expect) } }

# ---- agent config rendering
$tpl = [IO.File]::ReadAllText($ConfTemplate)
$plain = ConvertTo-ZabbixAgentConf -Template $tpl -ServerActive 'orbit:10051' -HostMetadata 'orbit;pc;key=ABC' -HostInterface '192.168.5.10' -InstallDir 'C:\Program Files\Zabbix Agent 2' -TlsSettings '# TLS: off'
Emit 'rendered config: no placeholder left, no TLS lines without a PSK' (($plain -notmatch '\{\{[A-Z_]+\}\}') -and ($plain -notmatch '(?m)^TLS') -and ($plain -match '(?m)^Server=\s*$') -and ($plain -match '(?m)^HostMetadata=orbit;pc;key=ABC\s*$'))

# ---- PSK
$ZabbixPskPath = Join-Path $Root 'orbit-zabbix.psk'
[IO.File]::WriteAllText($ZabbixPskPath, ('ab' * 32) + "`r`n")
$t = Get-ZabbixTlsSettings -PreviousIdentity $null
$withPsk = ConvertTo-ZabbixAgentConf -Template $tpl -ServerActive 'orbit:10051' -HostMetadata 'orbit;pc' -HostInterface '' -InstallDir 'C:\Z' -TlsSettings $t.Text
Emit 'PSK: config gets TLSConnect/TLSAccept=psk, identity and the key file path' (($withPsk -match '(?m)^TLSConnect=psk\s*$') -and ($withPsk -match '(?m)^TLSAccept=psk\s*$') -and ($withPsk -match '(?m)^TLSPSKIdentity=orbit-agents\s*$') -and ($withPsk -match [regex]::Escape("TLSPSKFile=$PskFile")) -and ($withPsk -match '(?m)^# HostInterface='))
Emit 'PSK: key copied to the data folder without the line break' ((Test-Path -LiteralPath $PskFile) -and ([IO.File]::ReadAllText($PskFile) -eq ('ab' * 32)))
$ZabbixPskPath = $null
$kept = Get-ZabbixTlsSettings -PreviousIdentity 'office-psk'
Emit 'PSK: an installed key and its identity are kept when the package has none (upgrades)' (($kept.Identity -eq 'office-psk') -and ($kept.Text -match 'TLSPSKIdentity=office-psk'))
Remove-Item -LiteralPath $PskFile
Emit 'PSK: no key at all = unencrypted, a comment line only' ((Get-ZabbixTlsSettings -PreviousIdentity $null).Text -match '^# TLS: off')
$ZabbixPskPath = Join-Path $Root 'short.psk'; [IO.File]::WriteAllText($ZabbixPskPath, 'abcd')
Emit 'PSK: a too short key is refused' (Throws { Get-ZabbixTlsSettings -PreviousIdentity $null } 'not a Zabbix PSK')
[IO.File]::WriteAllText($ZabbixPskPath, ('zz' * 20))
Emit 'PSK: a key that is not hex is refused' (Throws { Get-ZabbixTlsSettings -PreviousIdentity $null } 'not a Zabbix PSK')
$ZabbixPskPath = Join-Path $Root 'missing.psk'
Emit 'PSK: a given key file that is missing is an error' (Throws { Get-ZabbixTlsSettings -PreviousIdentity $null } 'not found')
$ZabbixPskPath = $null; $ZabbixPskIdentity = 'bad identity;x'
Emit 'PSK: an identity with spaces or ; is refused' (Throws { Get-ZabbixTlsSettings -PreviousIdentity $null } 'not valid')
$ZabbixPskIdentity = $null

# ---- powershell path in orbit.conf
$line = 'UserParameter=orbit.ips,C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe -NoProfile -File "x.ps1"'
Emit 'orbit.conf follows %SystemRoot% when Windows is on another drive' ((Set-OrbitConfPowerShellPath $line 'D:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe') -match ',D:\\Windows\\System32\\')
Emit 'orbit.conf keeps the default when the other path has spaces' ((Set-OrbitConfPowerShellPath $line 'D:\Win dows\System32\WindowsPowerShell\v1.0\powershell.exe') -eq $line)

# ---- data folder repair
$me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$trustedSids = Get-TrustedOwnerSids
Emit 'trusted owners: SYSTEM, Administrators and the installing account' (($trustedSids -contains 'S-1-5-18') -and ($trustedSids -contains 'S-1-5-32-544') -and ($trustedSids -contains $me))

$outside = Join-Path $Root 'outside'; New-Item -ItemType Directory -Path $outside | Out-Null
[IO.File]::WriteAllText((Join-Path $outside 'victim.txt'), 'must survive')
$outside2 = Join-Path $Root 'outside2'; New-Item -ItemType Directory -Path $outside2 | Out-Null
[IO.File]::WriteAllText((Join-Path $outside2 'victim2.txt'), 'must survive')

# a) Links anywhere are removed as links; everything owned by a trusted account stays.
$a = Join-Path $Root 'a'
New-Item -ItemType Directory -Path (Join-Path $a 'idle'), (Join-Path $a 'update') -Force | Out-Null
[IO.File]::WriteAllText((Join-Path $a 'installed.json'), '{}')
[IO.File]::WriteAllText((Join-Path $a 'idle\3.json'), '{}')
New-Item -ItemType Junction -Path (Join-Path $a 'cache') -Target $outside | Out-Null
New-Item -ItemType Junction -Path (Join-Path $a 'update\1.0.0') -Target $outside2 | Out-Null
$removed = @(Repair-OrbitDataTree -Path $a -TrustedSids @('S-1-5-18', 'S-1-5-32-544', $me) -UserFileDirs @((Join-Path $a 'idle')))
Emit 'repair: junctions (cache, update\1.0.0) removed' (($removed.Count -eq 2) -and -not (Test-Path -LiteralPath (Join-Path $a 'cache')) -and -not (Test-Path -LiteralPath (Join-Path $a 'update\1.0.0'))) ($removed -join ', ')
Emit 'repair: link targets untouched' ((Test-Path -LiteralPath (Join-Path $outside 'victim.txt')) -and (Test-Path -LiteralPath (Join-Path $outside2 'victim2.txt')))
Emit 'repair: trusted files and folders kept' ((Test-Path -LiteralPath (Join-Path $a 'installed.json')) -and (Test-Path -LiteralPath (Join-Path $a 'idle\3.json')) -and (Test-Path -LiteralPath (Join-Path $a 'update')))

# b) An owner that is not trusted (here: this test account): removed, without following links inside.
$b = Join-Path $Root 'b'
New-Item -ItemType Directory -Path (Join-Path $b 'cache') -Force | Out-Null
[IO.File]::WriteAllText((Join-Path $b 'cache\Orbit-0011223344556677.dll'), 'planted')
New-Item -ItemType Junction -Path (Join-Path $b 'cache\link') -Target $outside | Out-Null
[IO.File]::WriteAllText((Join-Path $b 'update-id.txt'), 'x')
$removed = @(Repair-OrbitDataTree -Path $b -TrustedSids @('S-1-5-18', 'S-1-5-32-544'))
Emit 'repair: files and folders of an untrusted owner removed' (-not (Test-Path -LiteralPath (Join-Path $b 'cache')) -and -not (Test-Path -LiteralPath (Join-Path $b 'update-id.txt')) -and (@(Get-ChildItem -LiteralPath $b -Force).Count -eq 0)) ($removed -join ', ')
Emit 'repair: a link inside a removed folder is not followed' (Test-Path -LiteralPath (Join-Path $outside 'victim.txt'))

# c) idle\: user files directly inside are allowed; a folder or link there is not.
$c = Join-Path $Root 'c'
New-Item -ItemType Directory -Path (Join-Path $c 'sub') -Force | Out-Null
[IO.File]::WriteAllText((Join-Path $c '5.json'), '{}')
New-Item -ItemType Junction -Path (Join-Path $c 'j') -Target $outside | Out-Null
$removed = @(Repair-OrbitDataTree -Path $c -TrustedSids @('S-1-5-18', 'S-1-5-32-544') -UserFileDirs @($c))
Emit 'repair: user files in idle\ kept, folders and links there removed' ((Test-Path -LiteralPath (Join-Path $c '5.json')) -and -not (Test-Path -LiteralPath (Join-Path $c 'sub')) -and -not (Test-Path -LiteralPath (Join-Path $c 'j')) -and (Test-Path -LiteralPath (Join-Path $outside 'victim.txt'))) ($removed -join ', ')

# d) The data folder itself made by a normal user (B7): moved aside, never locked in place (a handle opened before an
#    ACL change keeps its rights). Here this test account plays the normal user.
$d = Join-Path $Root 'd\Orbit'
New-Item -ItemType Directory -Path (Join-Path $d 'setup') -Force | Out-Null
[IO.File]::WriteAllText((Join-Path $d 'update-id.txt'), 'planted')
$aside = Move-OrbitUntrustedDir -Path $d -TrustedSids @('S-1-5-18', 'S-1-5-32-544')
Emit 'data folder: one a normal user made is moved aside (Orbit.old-<time>), not locked in place' ([bool]$aside -and -not (Test-Path -LiteralPath $d) -and (Test-Path -LiteralPath (Join-Path $aside 'update-id.txt')) -and ((Split-Path -Leaf $aside) -like 'Orbit.old-*')) "$aside"
New-Item -ItemType Directory -Path $d | Out-Null
Emit 'data folder: one a trusted account made stays where it is' (($null -eq (Move-OrbitUntrustedDir -Path $d -TrustedSids @('S-1-5-18', $me))) -and (Test-Path -LiteralPath $d))
$lnk = Join-Path $Root 'd\link'
New-Item -ItemType Junction -Path $lnk -Target $outside | Out-Null
Emit 'data folder: a link is not moved or followed (the installer removes it as a link)' (($null -eq (Move-OrbitUntrustedDir -Path $lnk -TrustedSids @('S-1-5-18'))) -and (Test-Path -LiteralPath (Join-Path $outside 'victim.txt')))

# e) A new folder gets its ACL in the create call (no moment with inherited rights); one someone slipped in is refused.
$meSid = New-Object Security.Principal.SecurityIdentifier($me)
$acl = New-Object Security.AccessControl.DirectorySecurity
$acl.SetAccessRuleProtection($true, $false)
$acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($meSid, 'FullControl', 'ContainerInherit, ObjectInherit', 'None', 'Allow')))
$fresh = Join-Path $Root 'e\Orbit'
New-Item -ItemType Directory -Path (Split-Path -Parent $fresh) | Out-Null
New-OrbitDirWithAcl -Path $fresh -Acl $acl -TrustedSids @($me)
$got = Get-Acl -LiteralPath $fresh
Emit 'data folder: created with its ACL in one step (protected, nothing inherited)' ($got.AreAccessRulesProtected -and (@($got.Access | Where-Object { $_.IsInherited }).Count -eq 0) -and (@($got.Access).Count -ge 1))
Emit 'data folder: a folder someone else made first is refused' (Throws { New-OrbitDirWithAcl -Path $fresh -Acl $acl -TrustedSids @('S-1-5-18') } 'replaced')

# f) install.log: nothing is written before the data folder is known to be ours; then every line is.
$LogFile = Join-Path $Root 'log-test.log'
$script:LogReady = $false
$script:LogBuffer.Clear()
Write-Log 'early line' | Out-Null
$early = Test-Path -LiteralPath $LogFile
Open-OrbitLog
Write-Log 'later line' | Out-Null
$logText = [IO.File]::ReadAllText($LogFile)
Emit 'install.log: lines wait until the data folder is ours, then all are written' ((-not $early) -and $logText.Contains('early line') -and $logText.Contains('later line'))

# g) PCs on other networks: the office's public address from orbit-public-address.txt (tried after the office IPs).
$paFile = Join-Path $Root 'orbit-public-address.txt'
[IO.File]::WriteAllText($paFile, "# office static IP`r`n`r`n203.0.113.10`r`n198.51.100.1`r`n")
Emit 'public address: the first line that is not a comment' ((@(Get-OrbitPublicServer -Path $paFile) -join ',') -eq '203.0.113.10')
[IO.File]::WriteAllText($paFile, "https://203.0.113.11:8443/`n")
Emit 'public address: a pasted link with its port gives the IP' ((@(Get-OrbitPublicServer -Path $paFile) -join ',') -eq '203.0.113.11')
[IO.File]::WriteAllText($paFile, "# only comments`n")
Emit 'public address: only comments = office networks only' (@(Get-OrbitPublicServer -Path $paFile).Count -eq 0)
Emit 'public address: no file = office networks only' (@(Get-OrbitPublicServer -Path (Join-Path $Root 'no-such-file.txt')).Count -eq 0)
[IO.File]::WriteAllText($paFile, "not an address!`n")
Emit 'public address: junk is ignored' (@(Get-OrbitPublicServer -Path $paFile).Count -eq 0)
'@
    $unitFile = Join-Path $Root 'unit.ps1'
    [IO.File]::WriteAllText($unitFile, $unit, (New-Object Text.UTF8Encoding($true)))
    $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $out = & $ps -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $unitFile $Installer $Root $ConfTemplate 2>&1 } finally { $ErrorActionPreference = $old }
    $code = $LASTEXITCODE
    $seen = 0
    foreach ($l in @($out | ForEach-Object { "$_" })) {
        $p = $l.Trim() -split '\|', 3
        if ($p.Count -eq 3 -and ($p[0] -eq 'PASS' -or $p[0] -eq 'FAIL')) { $seen++; Add-Result $p[1] ($p[0] -eq 'PASS') $p[2] }
        elseif ($l.Trim()) { Write-Host "   $l" }
    }
    if ($code -ne 0 -or $seen -lt 15) { Add-Result 'installer function checks ran to the end' $false "exit $code, $seen results" }
} catch {
    Add-Result 'test run' $false $_.Exception.Message
} finally {
    # Junctions first (as links), so Remove-Item never walks into a link target.
    Get-ChildItem -LiteralPath $Root -Recurse -Force -Attributes ReparsePoint -ErrorAction SilentlyContinue |
        ForEach-Object { try { [IO.Directory]::Delete($_.FullName, $false) } catch { } }
    Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue
}

$fail = @($script:Results | Where-Object { -not $_.Ok }).Count
Write-Host ''
Write-Host ('Result: {0} passed, {1} failed' -f ($script:Results.Count - $fail), $fail) -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
if ($fail) { exit 1 }
exit 0
