<#
Orbit-Recover.ps1 - bring the Orbit dashboard back when it is down. Started by a double-click on Desktop\Orbit-Recover.cmd
(no admin). A numbered menu in plain English; each step asks before it does anything:

  1  Check            the dashboard's health page and whether the Orbit VM is running (changes nothing)
  2  Start Orbit      start the Orbit VM (Invoke-OrbitVMControl.ps1 -Action start)
  3  Restart the services in the VM   orbit-compose up -d over SSH (127.0.0.1:2222, key ~\.ssh\orbit_ed25519)
  4  Go back to the last working version   Update-OrbitVM.ps1 -Ref <last good commit> (infra\host\last-good.txt)

Never restarts this PC and never touches its network cards: it only talks to the VM. The VM's sudo password comes from
<VmRoot>\secrets\<vm>-guest-password.dpapi and goes to the VM base64-encoded on stdin, like Update-OrbitVM.ps1: it is
never on a command line and never shown. The one-page guide: docs/setup/if-orbit-is-down.md.
Tests: infra\tests\Test-OrbitRecover.ps1 (-NoRun loads the functions only; every outside call is a mock).
#>
param(
    [ValidateSet('orbit-test', 'orbit-live')][string]$Name = 'orbit-test',
    [string]$HostIp = '192.168.5.67',
    [int]$HttpsPort = 8443,
    [string]$VmRoot = 'E:\Orbit-VM',
    [int]$SshPort = 2222,
    [string]$SshKey,
    [switch]$NoRun
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
if (-not $SshKey) { $SshKey = Join-Path $env:USERPROFILE '.ssh\orbit_ed25519' }
$script:HostDir = $PSScriptRoot
$script:LastGoodFile = Join-Path $PSScriptRoot 'last-good.txt'
$script:HealthUrl = "https://${HostIp}:${HttpsPort}/api/health"

# Every call to the outside world, so the tests can replace them.
$script:Ext = @{
    Ask       = { param([string]$q) Read-Host $q }
    Say       = { param([string]$t, [string]$c) if ($c) { Write-Host $t -ForegroundColor $c } else { Write-Host $t } }
    Health    = { param([string]$url) [string](& curl.exe -sk --max-time 5 $url 2>$null) }
    VmControl = { param([string]$action)
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $script:HostDir 'Invoke-OrbitVMControl.ps1') -Action $action -Name $Name
        return $LASTEXITCODE }
    # Whether that version has its own key for stored secrets (#48): $true / $false, $null = can't tell.
    HasKey    = { param([string]$ref)
        $git = 'C:\Users\SUJEET\tools\git\cmd\git.exe'; if (-not (Test-Path $git)) { $git = 'git' }
        $repo = Split-Path -Parent (Split-Path -Parent $script:HostDir)
        $ErrorActionPreference = 'Continue'   # git's "unknown commit" on stderr must not throw (PS 5.1)
        $t = & $git -C $repo show "${ref}:infra/.env.example" 2>$null
        if ($LASTEXITCODE -ne 0) { return $null }
        return [bool](@($t) -match '^ORBIT_ENCRYPTION_KEY=') }
    Deploy    = { param([string]$ref)
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $script:HostDir 'Update-OrbitVM.ps1') -Name $Name -Ref $ref
        return $LASTEXITCODE }
    Password  = { Read-OrbitGuestPassword }
    Remote    = { param([string]$scriptFile, [string]$stdin)
        $ssh = @('-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', '-p', "$SshPort", '-i', $SshKey)
        $scp = @('-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', '-P', "$SshPort", '-i', $SshKey)
        & scp @scp $scriptFile 'orbit@127.0.0.1:~/orbit-recover.sh'
        if ($LASTEXITCODE -ne 0) { return $LASTEXITCODE }
        $stdin | & ssh @ssh orbit@127.0.0.1 'bash ~/orbit-recover.sh'
        return $LASTEXITCODE }
    Sleep     = { param([int]$s) Start-Sleep -Seconds $s }
}

function Say([string]$Text, [string]$Color = '') { & $script:Ext.Say $Text $Color }

function Read-OrbitGuestPassword {
    $f = Join-Path $VmRoot "secrets\$Name-guest-password.dpapi"
    if (-not (Test-Path -LiteralPath $f)) { throw "The VM password file is missing: $f" }
    # Written by New-OrbitVM.ps1 with ConvertFrom-SecureString (DPAPI, this Windows user only).
    $sec = ConvertTo-SecureString -String (Get-Content -LiteralPath $f -Raw).Trim()
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
}

function Confirm-Step([string]$What) {
    $a = [string](& $script:Ext.Ask "$What Type Y and press Enter to go on (anything else = back to the menu)")
    return ($a.Trim() -match '^(y|yes)$')
}

function Test-OrbitHealth {
    # -> @{ ok; text }: ok when the health page answers {"status":"ok", ...}.
    $raw = ''
    try { $raw = [string](& $script:Ext.Health $script:HealthUrl) } catch { $raw = '' }
    $ok = $false
    try { $j = $raw | ConvertFrom-Json; $ok = ($j.status -eq 'ok') } catch { $ok = $false }
    $text = if ($ok) { 'The dashboard answers: OK' } elseif ($raw) { 'The dashboard answers, but not OK: ' + $raw.Substring(0, [Math]::Min(200, $raw.Length)) } else { 'The dashboard does not answer.' }
    return @{ ok = $ok; text = $text }
}

function Wait-OrbitHealth([int]$Minutes = 4) {
    Say "Waiting for the dashboard (up to $Minutes minutes)..."
    for ($i = 0; $i -lt ($Minutes * 6); $i++) {
        $h = Test-OrbitHealth
        if ($h.ok) { Say 'The dashboard is back: OK' 'Green'; return $true }
        & $script:Ext.Sleep 10
    }
    Say "The dashboard is still not answering after $Minutes minutes. Try the next step in the menu." 'Yellow'
    return $false
}

function Get-OrbitLastGood {
    # The last commit the lead checked after a deploy (infra\host\last-good.txt: the commit on the first line, # = notes).
    if (-not (Test-Path -LiteralPath $script:LastGoodFile)) { return $null }
    foreach ($line in Get-Content -LiteralPath $script:LastGoodFile) {
        $t = ([string]$line).Trim()
        if (-not $t -or $t.StartsWith('#')) { continue }
        $c = ($t -split '\s+')[0]
        if ($c -match '^[0-9a-f]{7,40}$') { return $c }
        return $null
    }
    return $null
}

function Invoke-RecoverCheck {
    Say '-- 1. Check (changes nothing)'
    $h = Test-OrbitHealth
    Say $h.text $(if ($h.ok) { 'Green' } else { 'Yellow' })
    Say "Orbit VM ($Name):"
    $code = & $script:Ext.VmControl 'status'
    if ($code -ne 0) { Say 'Could not read the VM status (see above).' 'Yellow' }
    if ($h.ok) { Say 'Nothing to fix. If a page still looks wrong, refresh the browser (Ctrl+F5).' }
    else { Say 'Next: 2 if the VM is not running, else 3.' }
    return $h.ok
}

function Invoke-RecoverStart {
    Say '-- 2. Start Orbit'
    if (-not (Confirm-Step "This starts the Orbit VM ($Name). Users of this PC are not affected.")) { Say 'Not started.'; return $false }
    $code = & $script:Ext.VmControl 'start'
    if ($code -ne 0) { Say "Starting the VM failed (code $code). Run 1 to see its state." 'Red'; return $false }
    return (Wait-OrbitHealth 4)
}

function New-RecoverRemoteScript {
    # The steps run in the VM. The password arrives base64-encoded on stdin (PowerShell adds a BOM / CR when piping to
    # a program, so only base64 characters are kept).
    return (@(
        '#!/bin/bash',
        'set -euo pipefail',
        'IFS= read -r LINE',
        'PW="$(printf %s "$LINE" | tr -cd ''A-Za-z0-9+/='' | base64 -d)"',
        'unset LINE',
        'printf "%s\n" "$PW" | sudo -S -p "" /usr/local/bin/orbit-compose up -d',
        'unset PW',
        'rm -f ~/orbit-recover.sh'
    ) -join "`n") + "`n"
}

function Invoke-RecoverServices {
    Say '-- 3. Restart the services in the VM'
    if (-not (Confirm-Step 'This starts every Orbit service in the VM that is stopped (the dashboard, Zabbix, MeshCentral, the database). Remote sessions open now may drop for a moment.')) { Say 'Nothing restarted.'; return $false }
    $file = Join-Path $env:TEMP 'orbit-recover.sh'
    [IO.File]::WriteAllText($file, (New-RecoverRemoteScript), (New-Object Text.UTF8Encoding $false))
    $pw = $null
    try {
        $pw = & $script:Ext.Password
        $code = & $script:Ext.Remote $file ([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes([string]$pw)))
    } catch {
        Say ('Could not reach the VM: ' + $_.Exception.Message) 'Red'; return $false
    } finally { $pw = $null; Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue }
    if ($code -ne 0) { Say "The VM did not take the command (code $code). Is it running? Try 2 first." 'Red'; return $false }
    return (Wait-OrbitHealth 4)
}

$script:KeyConfirm = 'GO BACK ANYWAY'

function Confirm-KeyRollback([string]$Ref) {
    # Since request 48 the server locks stored secrets with its own key. A version from before it can't read them, so going
    # back that far needs a clear confirm. $true = go on.
    $has = $null
    try { $has = & $script:Ext.HasKey $Ref } catch { $has = $null }
    if ($has -eq $true) { return $true }
    $why = if ($null -eq $has) { "Orbit can't tell whether version $Ref is older than the change of the secrets key." }
           else { "Version $Ref is older than the change of the secrets key." }
    Say $why 'Yellow'
    Say 'If a newer version was live, going back to it means:' 'Yellow'
    Say '  - everyone with 2-step login must set it up again (their codes stop working)' 'Yellow'
    Say '  - firewall logins must be entered again on the Firewalls page' 'Yellow'
    Say '  - install codes still work, but "Show code" can no longer show them' 'Yellow'
    $a = [string](& $script:Ext.Ask "To go back anyway, type $script:KeyConfirm (anything else = stop)")
    return ($a.Trim() -ceq $script:KeyConfirm)
}

function Invoke-RecoverRollback {
    Say '-- 4. Go back to the last working version'
    $ref = Get-OrbitLastGood
    if (-not $ref) { Say "No last working version is noted ($script:LastGoodFile). Ask IT." 'Red'; return $false }
    if (-not (Confirm-Step "This puts version $ref back on the Orbit VM (about 5-10 minutes; the data stays). Use it only when 1-3 did not help.")) { Say 'Nothing changed.'; return $false }
    if (-not (Confirm-KeyRollback $ref)) { Say 'Nothing changed.'; return $false }
    $code = & $script:Ext.Deploy $ref
    if ($code -ne 0) { Say "Going back failed (code $code). Keep this window open and call IT." 'Red'; return $false }
    return (Wait-OrbitHealth 4)
}

function Show-RecoverMenu {
    while ($true) {
        Say ''
        Say 'Orbit recovery - what do you want to do?' 'Cyan'
        Say '  1  Check (changes nothing)'
        Say '  2  Start Orbit'
        Say '  3  Restart the services in the VM'
        Say '  4  Go back to the last working version'
        Say '  Q  Quit'
        $c = ([string](& $script:Ext.Ask 'Your choice')).Trim().ToUpperInvariant()
        try {
            switch ($c) {
                '1' { [void](Invoke-RecoverCheck) }
                '2' { [void](Invoke-RecoverStart) }
                '3' { [void](Invoke-RecoverServices) }
                '4' { [void](Invoke-RecoverRollback) }
                'Q' { return }
                '' { return }
                default { Say 'Please type 1, 2, 3, 4 or Q.' 'Yellow' }
            }
        } catch { Say ('Something went wrong: ' + $_.Exception.Message) 'Red' }
    }
}

if (-not $NoRun) { Show-RecoverMenu }
