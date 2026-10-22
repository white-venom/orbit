#Requires -Version 5.1
<#
.SYNOPSIS
    Pairs the Orbit Signer on this PC (the Orbit host PC) with the dashboard, or removes it (request 138).
    Operator, no admin rights.

.DESCRIPTION
    Run it as the operator: the Windows user who owns the update signing key (the one New-OrbitRelease.ps1 uses).

    Pairing (-PairCode, from Admin -> Agent updates -> Signing -> "Pair the signer"; the code works once, 10 minutes):
      1. Makes a new RSA-3072 key pair for the signer. The browser encrypts the signing passphrase with its public
         half (RSA-OAEP SHA-256); only this PC, as this Windows user, can decrypt it.
      2. Sends the code and the public key to the Orbit server over HTTPS (the Orbit root CA is pinned) and gets the
         signer's token. The server keeps only a hash of the token; only one signer is active (pairing again
         replaces the old one).
      3. Saves the private key and the token DPAPI-protected (this Windows user only) in <SecretsDir>, and the
         settings (no secrets) in <SecretsDir>\orbit-signer.json.
      4. Copies the signer's scripts to <InstallDir> and registers the scheduled task "Orbit Signer" (at logon of this
         user, hidden, no admin; when the task can't be registered, a Startup-folder entry instead), then starts it.
    The signer only connects out to Orbit: no port is opened on this PC.

    -Uninstall: stops and removes the task (or the Startup entry), tells the server (the dashboard shows "not
    paired"), deletes the signer's key, token and settings and <InstallDir>. The update signing key is never touched.

.PARAMETER PairCode
    The one-time code shown in the dashboard.
.PARAMETER Server
    The Orbit address. Default https://192.168.5.67:8443.
.PARAMETER CaPath
    The Orbit root CA to pin. Default: agent\installer\bin\orbit-root-ca.crt in this repo.
.PARAMETER SecretsDir
    Where the DPAPI files go. Default E:\Orbit-VM\secrets (next to the update signing key).
.PARAMETER ReleaseDir
    The clean git worktree the signer builds releases in (made at origin/main on the first job).
    Default: Orbit-release next to this repo (C:\Users\SUJEET\Downloads\Orbit-release).
.PARAMETER NoTask
    Don't register or start the task (tests).

.EXAMPLE
    .\infra\host\signer\Install-OrbitSigner.ps1 -PairCode ABCD-EFGH-JKLM-NPQR
.EXAMPLE
    .\infra\host\signer\Install-OrbitSigner.ps1 -Uninstall
#>
[CmdletBinding()]
param(
    [string]$PairCode,
    [string]$Server = 'https://192.168.5.67:8443',
    [string]$CaPath,
    [string]$SecretsDir = 'E:\Orbit-VM\secrets',
    [string]$InstallDir,
    [string]$SourceRepo,
    [string]$ReleaseDir,
    [string]$ToolsPath = 'C:\Users\SUJEET\tools\node-v24.21.0-win-x64;C:\Users\SUJEET\tools\git\cmd;C:\Users\SUJEET\tools\gh\bin',
    [string]$VmRoot = 'E:\Orbit-VM',
    [ValidateSet('orbit-test', 'orbit-live')][string]$VmName = 'orbit-test',
    [switch]$Uninstall,
    [switch]$NoTask
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
. (Join-Path $PSScriptRoot 'OrbitSigner.Common.ps1')
# $PSScriptRoot is empty inside param() defaults under 'powershell.exe -File' (PS 5.1): set defaults here.
$Repo = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))
if (-not $SourceRepo) { $SourceRepo = $Repo }
if (-not $ReleaseDir) { $ReleaseDir = Join-Path (Split-Path -Parent $SourceRepo) 'Orbit-release' }
if (-not $CaPath) { $CaPath = Join-Path $SourceRepo 'agent\installer\bin\orbit-root-ca.crt' }
if (-not $InstallDir) { $InstallDir = Join-Path $env:LOCALAPPDATA 'Orbit\Signer' }
$StartupEntry = Join-Path ([Environment]::GetFolderPath('Startup')) 'Orbit Signer.cmd'
$Files = 'Orbit-Signer.ps1', 'OrbitSigner.Common.ps1'

function Stop-OrbitSignerRunning {
    try { Stop-ScheduledTask -TaskName $script:OrbitSignerTaskName -ErrorAction Stop } catch { }
    # A signer started from the Startup folder (or by hand) for this user: its command line names Orbit-Signer.ps1.
    $mine = Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine -like "*$InstallDir*Orbit-Signer.ps1*" }
    foreach ($p in @($mine)) { try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop } catch { } }
}

function Register-OrbitSignerTask {
    $signer = Join-Path $InstallDir 'Orbit-Signer.ps1'
    $argList = "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$signer`" -SecretsDir `"$SecretsDir`""
    $user = "$env:USERDOMAIN\$env:USERNAME"
    try {
        $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $argList -WorkingDirectory $InstallDir
        $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
        $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
        $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 `
            -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
        Register-ScheduledTask -TaskName $script:OrbitSignerTaskName -Action $action -Trigger $trigger -Principal $principal `
            -Settings $settings -Description 'Orbit Signer: signs PC Helper releases asked for on the Orbit dashboard (request 138).' -Force | Out-Null
        Remove-Item -LiteralPath $StartupEntry -Force -ErrorAction SilentlyContinue
        Start-ScheduledTask -TaskName $script:OrbitSignerTaskName
        Write-Host "Scheduled task '$($script:OrbitSignerTaskName)' registered (at your logon) and started." -ForegroundColor Green
    } catch {
        # No right to register tasks: a Startup-folder entry does the same at logon.
        Write-Host "Could not register the scheduled task ($($_.Exception.Message)); using the Startup folder instead." -ForegroundColor Yellow
        [IO.File]::WriteAllText($StartupEntry, "@start `"`" /min powershell.exe $argList`r`n")
        Start-Process -FilePath 'powershell.exe' -ArgumentList $argList -WindowStyle Hidden
        Write-Host "Startup entry written: $StartupEntry (started now)." -ForegroundColor Green
    }
}

# ---------------------------------------------------------------- uninstall
if ($Uninstall) {
    if (-not $NoTask) {
        Stop-OrbitSignerRunning
        try { Unregister-ScheduledTask -TaskName $script:OrbitSignerTaskName -Confirm:$false -ErrorAction Stop; Write-Host 'Scheduled task removed.' } catch { }
        Remove-Item -LiteralPath $StartupEntry -Force -ErrorAction SilentlyContinue
    }
    $cfg = Read-OrbitSignerConfig $SecretsDir
    $token = $null
    try { $token = Read-OrbitSignerToken $SecretsDir } catch { $token = $null }
    if ($cfg -and $token) {
        try {
            Initialize-OrbitSignerTrust -Server $cfg.server -CaPath $cfg.ca_path
            $r = Invoke-OrbitSignerApi -Server $cfg.server -Path '/api/signer/unpair' -Token $token
            if ($r.Status -eq 204) { Write-Host 'The Orbit server forgot this signer.' }
            else { Write-Host "The Orbit server was not told ($(Get-OrbitSignerApiError $r)). Unpair it on the dashboard too." -ForegroundColor Yellow }
        } catch { Write-Host "The Orbit server was not told ($($_.Exception.Message)). Unpair it on the dashboard too." -ForegroundColor Yellow }
    }
    $token = $null
    foreach ($n in $script:OrbitSignerKeyFile, $script:OrbitSignerTokenFile, $script:OrbitSignerConfigFile) {
        Remove-Item -LiteralPath (Join-Path $SecretsDir $n) -Force -ErrorAction SilentlyContinue
    }
    if (Test-Path -LiteralPath $InstallDir) { Remove-Item -LiteralPath $InstallDir -Recurse -Force -ErrorAction SilentlyContinue }
    Write-Host 'Orbit Signer removed from this PC.' -ForegroundColor Green
    return
}

# ---------------------------------------------------------------- pair
if (-not $PairCode) { throw 'Give the pairing code from the dashboard: -PairCode XXXX-XXXX-XXXX-XXXX (or -Uninstall).' }
if (-not (Test-Path -LiteralPath $SecretsDir)) { throw "SecretsDir not found: $SecretsDir" }
$Server = $Server.TrimEnd('/')
Initialize-OrbitSignerTrust -Server $Server -CaPath $CaPath

Write-Host '== 1. Make the signer key (RSA-3072)'
$key = New-OrbitSignerKey
Write-Host "   Key id: $(Get-OrbitSignerKeyId $key.N)"

Write-Host "== 2. Pair with $Server"
$body = [ordered]@{ code = $PairCode.Trim(); key_n = $key.N; key_e = $key.E; host_name = $env:COMPUTERNAME
    user_name = $env:USERNAME; signer_version = $script:OrbitSignerVersion }
$r = Invoke-OrbitSignerApi -Server $Server -Path '/api/signer/pair' -Body $body
if ($r.Status -ne 201) { throw "Pairing failed: $(Get-OrbitSignerApiError $r)" }
$token = [string]$r.Json.token

Write-Host "== 3. Save the key and the token (DPAPI, only $env:USERNAME on this PC can open them)"
if (-not $NoTask) { Stop-OrbitSignerRunning }
$xmlBytes = [Text.Encoding]::UTF8.GetBytes($key.Xml)
try { Save-OrbitSignerSecret -Path (Join-Path $SecretsDir $script:OrbitSignerKeyFile) -Data $xmlBytes }
finally { [Array]::Clear($xmlBytes, 0, $xmlBytes.Length); $key.Xml = $null }
$tokenBytes = [Text.Encoding]::UTF8.GetBytes($token)
try { Save-OrbitSignerSecret -Path (Join-Path $SecretsDir $script:OrbitSignerTokenFile) -Data $tokenBytes }
finally { [Array]::Clear($tokenBytes, 0, $tokenBytes.Length); $token = $null }
$config = [ordered]@{
    server      = $Server
    ca_path     = $CaPath
    signer_id   = $r.Json.signer_id
    key_id      = $r.Json.key_id
    source_repo = $SourceRepo
    release_dir = $ReleaseDir
    tools_path  = $ToolsPath
    vm_root     = $VmRoot
    vm_name     = $VmName
    paired_at   = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
}
[IO.File]::WriteAllText((Join-Path $SecretsDir $script:OrbitSignerConfigFile), (ConvertTo-Json -InputObject $config))

Write-Host "== 4. Install the signer in $InstallDir"
New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
foreach ($f in $Files) { Copy-Item -LiteralPath (Join-Path $PSScriptRoot $f) -Destination (Join-Path $InstallDir $f) -Force }
if ($NoTask) { Write-Host '   -NoTask: no scheduled task.' } else { Register-OrbitSignerTask }
Write-Host "Paired. The dashboard's Signing tab shows the signer as ready within a minute." -ForegroundColor Green
