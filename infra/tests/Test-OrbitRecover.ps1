# Test-OrbitRecover.ps1 - plain PowerShell tests for infra\host\Orbit-Recover.ps1. No Pester. Mocks only: nothing starts,
# connects or deploys (the VM, SSH, curl, git and Update-OrbitVM.ps1 are replaced).
#
# Usage:  powershell -NoProfile -ExecutionPolicy Bypass -File .\infra\tests\Test-OrbitRecover.ps1

$ErrorActionPreference = 'Stop'
$infra = Split-Path -Parent $PSScriptRoot
. (Join-Path $infra 'host\Orbit-Recover.ps1') -NoRun

$fail = 0
function Check { param([string]$Name, [bool]$Ok, $Info = '')
    if ($Ok) { Write-Host ("ok    {0}" -f $Name) } else { $script:fail++; Write-Host ("FAIL  {0}  {1}" -f $Name, $Info) -ForegroundColor Red }
}

$tmp = Join-Path $env:TEMP ('orbit-recover-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $tmp -Force | Out-Null
$script:LastGoodFile = Join-Path $tmp 'last-good.txt'

# The mock world: answers to type, what was shown, what was called.
$log = @{ said = New-Object System.Collections.ArrayList; asks = New-Object System.Collections.Queue; vm = New-Object System.Collections.ArrayList
    deploy = New-Object System.Collections.ArrayList; remote = New-Object System.Collections.ArrayList; health = New-Object System.Collections.Queue
    vmCode = 0; deployCode = 0; remoteCode = 0; hasKey = $true }
function Reset([string[]]$Answers = @(), [string[]]$Health = @()) {
    $log.said.Clear(); $log.asks.Clear(); $log.vm.Clear(); $log.deploy.Clear(); $log.remote.Clear(); $log.health.Clear()
    $log.vmCode = 0; $log.deployCode = 0; $log.remoteCode = 0; $log.hasKey = $true
    foreach ($a in $Answers) { $log.asks.Enqueue($a) }
    foreach ($h in $Health) { $log.health.Enqueue($h) }
}
$script:Ext.Ask = { param($q) [void]$log.said.Add("ASK: $q"); if ($log.asks.Count) { $log.asks.Dequeue() } else { 'q' } }
$script:Ext.Say = { param($t, $c) [void]$log.said.Add([string]$t) }
$script:Ext.Health = { param($url) if ($log.health.Count) { $log.health.Dequeue() } else { '' } }
$script:Ext.VmControl = { param($action) [void]$log.vm.Add($action); $log.vmCode }
$script:Ext.Deploy = { param($ref) [void]$log.deploy.Add($ref); $log.deployCode }
$script:Ext.Password = { 'S3cret pass!' }
$script:Ext.Remote = { param($file, $stdin) [void]$log.remote.Add(@{ script = [IO.File]::ReadAllText($file); stdin = $stdin; file = $file }); $log.remoteCode }
$script:Ext.Sleep = { param($s) }
$script:Ext.HasKey = { param($ref) $log.hasKey }
$ok = '{"status":"ok","version":"0.6.9","data_source":"zabbix","db":"ok"}'
$said = { ($log.said -join "`n") }

# ---------- health ----------
Reset -Health @($ok); Check 'health: {"status":"ok"} is OK' ((Test-OrbitHealth).ok)
Reset -Health @('{"status":"degraded","db":"error"}'); $h = Test-OrbitHealth
Check 'health: degraded is not OK and is shown' (-not $h.ok -and $h.text -match 'degraded')
Reset -Health @('<html>502</html>'); Check 'health: not JSON is not OK' (-not (Test-OrbitHealth).ok)
Reset; Check 'health: no answer' ((Test-OrbitHealth).text -eq 'The dashboard does not answer.')

# ---------- 1 check ----------
Reset -Health @($ok); $r = Invoke-RecoverCheck
Check '1 check: reads health and VM status only' ($r -and ($log.vm -join ',') -eq 'status' -and $log.deploy.Count -eq 0 -and $log.remote.Count -eq 0)

# ---------- 2 start ----------
Reset -Answers @('n'); $r = Invoke-RecoverStart
Check '2 start: "n" changes nothing' (-not $r -and $log.vm.Count -eq 0)
Reset -Answers @('Y') -Health @('', '', $ok); $r = Invoke-RecoverStart
Check '2 start: Y starts the VM and waits for the dashboard' ($r -and ($log.vm -join ',') -eq 'start' -and (& $said) -match 'back: OK')
Reset -Answers @('y'); $log.vmCode = 3; $r = Invoke-RecoverStart
Check '2 start: a failed start is reported, no waiting' (-not $r -and (& $said) -match 'failed \(code 3\)')
Reset -Answers @('yes'); $r = Invoke-RecoverStart
Check '2 start: still down after the wait says so' (-not $r -and (& $said) -match 'still not answering')

# ---------- 3 services ----------
Reset -Answers @('x'); $r = Invoke-RecoverServices
Check '3 services: anything but Y changes nothing' (-not $r -and $log.remote.Count -eq 0)
Reset -Answers @('Y') -Health @($ok); $r = Invoke-RecoverServices
$call = $log.remote[0]
$b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('S3cret pass!'))
Check '3 services: runs orbit-compose up -d with sudo in the VM' ($r -and $call.script -match 'sudo -S -p "" /usr/local/bin/orbit-compose up -d')
Check '3 services: the password goes base64 on stdin, never in the script' ($call.stdin -eq $b64 -and $call.script -notmatch 'S3cret' -and $call.script -notmatch [regex]::Escape($b64))
Check '3 services: the password is never shown' ((& $said) -notmatch 'S3cret' -and (& $said) -notmatch [regex]::Escape($b64))
Check '3 services: the script has LF line endings and is removed afterwards' ($call.script -notmatch "`r" -and -not (Test-Path -LiteralPath $call.file))
Check '3 services: never restarts the host or touches the network' ($call.script -notmatch '(?i)reboot|shutdown|netsh|ip link|Restart-Computer|Disable-NetAdapter')
Reset -Answers @('Y'); $log.remoteCode = 255; $r = Invoke-RecoverServices
Check '3 services: SSH failure is reported' (-not $r -and (& $said) -match 'code 255')
Reset -Answers @('Y'); $script:Ext.Password = { throw 'The VM password file is missing: E:\x' }; $r = Invoke-RecoverServices
Check '3 services: missing password file is reported, nothing sent' (-not $r -and $log.remote.Count -eq 0 -and (& $said) -match 'password file is missing')
$script:Ext.Password = { 'S3cret pass!' }

# ---------- last good ----------
Remove-Item -LiteralPath $script:LastGoodFile -ErrorAction SilentlyContinue
Check 'last good: no file -> none' ($null -eq (Get-OrbitLastGood))
Set-Content -LiteralPath $script:LastGoodFile -Value @('# note', '', 'b75e482  0.6.9', 'ffffff1')
Check 'last good: first commit line after notes' ((Get-OrbitLastGood) -eq 'b75e482')
Set-Content -LiteralPath $script:LastGoodFile -Value @('main; rm -rf /')
Check 'last good: not a commit id -> none' ($null -eq (Get-OrbitLastGood))
$testFile = $script:LastGoodFile
$script:LastGoodFile = Join-Path $infra 'host\last-good.txt'   # read only
Check 'last good: the file in the repo holds a commit' ((Get-OrbitLastGood) -match '^[0-9a-f]{7,40}$')
$script:LastGoodFile = $testFile

# ---------- 4 rollback ----------
Remove-Item -LiteralPath $script:LastGoodFile -ErrorAction SilentlyContinue
Reset -Answers @('Y'); $r = Invoke-RecoverRollback
Check '4 back: no last-good -> refused' (-not $r -and $log.deploy.Count -eq 0)
Set-Content -LiteralPath $script:LastGoodFile -Value 'abc1234'
Reset -Answers @('n'); $r = Invoke-RecoverRollback
Check '4 back: "n" changes nothing' (-not $r -and $log.deploy.Count -eq 0)
Reset -Answers @('Y') -Health @($ok); $r = Invoke-RecoverRollback
Check '4 back: a version with the secrets key deploys without the extra confirm' ($r -and ($log.deploy -join ',') -eq 'abc1234' -and (& $said) -notmatch 'GO BACK ANYWAY')
Reset -Answers @('Y', 'y'); $log.hasKey = $false; $r = Invoke-RecoverRollback
Check '4 back: an older version needs GO BACK ANYWAY ("y" is not enough)' (-not $r -and $log.deploy.Count -eq 0)
Check '4 back: says what stops working' ((& $said) -match '2-step' -and (& $said) -match 'firewall logins' -and (& $said) -match 'Show code')
Reset -Answers @('Y', 'go back anyway'); $log.hasKey = $false; $r = Invoke-RecoverRollback
Check '4 back: the confirm is case-sensitive' (-not $r -and $log.deploy.Count -eq 0)
Reset -Answers @('Y', 'GO BACK ANYWAY') -Health @($ok); $log.hasKey = $false; $r = Invoke-RecoverRollback
Check '4 back: GO BACK ANYWAY deploys the older version' ($r -and ($log.deploy -join ',') -eq 'abc1234')
Reset -Answers @('Y', ''); $log.hasKey = $null; $r = Invoke-RecoverRollback
Check "4 back: can't tell -> the same confirm" (-not $r -and $log.deploy.Count -eq 0 -and (& $said) -match "can't tell")
Reset -Answers @('Y'); $log.deployCode = 1; $r = Invoke-RecoverRollback
Check '4 back: a failed deploy is reported' (-not $r -and (& $said) -match 'failed \(code 1\)')

# ---------- menu ----------
Reset -Answers @('7', '1', 'q') -Health @($ok); Show-RecoverMenu
Check 'menu: a wrong choice is explained, 1 runs the check, Q quits' ((& $said) -match 'Please type 1, 2, 3, 4 or Q' -and ($log.vm -join ',') -eq 'status')
Reset -Answers @('2', 'n', 'Q'); Show-RecoverMenu
Check 'menu: a step answered "n" goes back to the menu' ($log.vm.Count -eq 0 -and @($log.said | Where-Object { $_ -match 'what do you want to do' }).Count -eq 2)
Reset -Answers @('3', 'Y', 'Q'); $script:Ext.Password = { throw 'boom' }; Show-RecoverMenu
Check 'menu: an error in a step never closes the window' (@($log.said | Where-Object { $_ -match 'what do you want to do' }).Count -eq 2)

# ---------- the launcher ----------
$cmd = Get-Content -LiteralPath (Join-Path $infra 'host\Orbit-Recover.cmd') -Raw
Check 'launcher: runs the script without admin and keeps the window open' ($cmd -match 'Orbit-Recover\.ps1' -and $cmd -notmatch '(?i)runas|-Verb' -and $cmd -match '(?m)^pause')

Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
if ($fail -gt 0) { Write-Host "`n$fail FAILED" -ForegroundColor Red; exit 1 }
Write-Host "`nAll recovery tests passed"
