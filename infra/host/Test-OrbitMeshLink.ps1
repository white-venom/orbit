#Requires -Version 5.1
<#
.SYNOPSIS
    Read-only check of Orbit's MeshCentral login for remote control (Phase 2). Operator 'sujeet', no admin.
    Changes nothing.

.DESCRIPTION
    Copies infra/vm/orbit-meshlink-check.sh to the VM and runs it with sudo (the guest password comes from the
    DPAPI file in <VmRoot>\secrets and is sent base64-encoded on stdin; it is never shown). It reports:
    - whether ORBIT_MESH_TOKEN_KEY / ORBIT_MESH_USER are in /opt/orbit/.env (the key only as "set" and its length),
      and whether the key is the same one MeshCentral has in its database;
    - whether that MeshCentral account exists (and is a site admin) and the device group "Orbit" exists;
    - whether the running backend container has the key, and the backend's own check
      (python -m app.mesh.check: logs in to MeshCentral and reads the device list, counts only).
    Ends with "RESULT: OK" (exit 0) or "RESULT: PROBLEM" with the reasons (exit 1).
    The bootstrap (Update-OrbitVM.ps1) sets the key and the account; running it again fixes most problems.

.EXAMPLE
    .\Test-OrbitMeshLink.ps1
#>
[CmdletBinding()]
param(
    [ValidateSet('orbit-test', 'orbit-live')][string]$Name = 'orbit-test',
    [int]$SshPort = 2222,
    [string]$VmRoot = 'E:\Orbit-VM'
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
# $PSScriptRoot is empty inside param() defaults under 'powershell.exe -File' (PS 5.1): set paths here.
$Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$Key = Join-Path $env:USERPROFILE '.ssh\orbit_ed25519'
$SshArgs = @('-o', 'BatchMode=yes', '-p', "$SshPort", '-i', $Key)
$problems = New-Object System.Collections.Generic.List[string]
$notes = New-Object System.Collections.Generic.List[string]

function Section([string]$m) { Write-Host ""; Write-Host "== $m" -ForegroundColor White }
function Show([string]$label, $value) { Write-Host ("   {0,-36}: {1}" -f $label, $value) }

Section "Orbit's MeshCentral login in the VM ($Name)"
$lines = @()
try {
    & scp -o BatchMode=yes -P $SshPort -i $Key (Join-Path $Repo 'infra\vm\orbit-meshlink-check.sh') 'orbit@127.0.0.1:~/orbit-meshlink-check.sh' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'scp failed' }
    $pwFile = Join-Path $VmRoot "secrets\$Name-guest-password.dpapi"
    if (-not (Test-Path -LiteralPath $pwFile)) { throw "guest password file not found: $pwFile" }
    $sec = ConvertTo-SecureString -String (Get-Content -LiteralPath $pwFile -Raw).Trim()
    $b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
    try { $pw = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
    try {
        $lines = @([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($pw)) | & ssh @SshArgs orbit@127.0.0.1 "tr -d '\r' < ~/orbit-meshlink-check.sh > ~/.oml.sh && bash ~/.oml.sh; rm -f ~/.oml.sh ~/orbit-meshlink-check.sh")
    } finally { $pw = $null }
    if ($LASTEXITCODE -ne 0 -and $lines.Count -eq 0) { throw "ssh failed (exit $LASTEXITCODE)" }
} catch {
    $problems.Add("could not check inside the VM: $($_.Exception.Message)")
}

$kv = @{}
foreach ($l in $lines) {
    $t = "$l".TrimEnd()
    if ($t -match '^([A-Z0-9_]+): ?(.*)$' -and -not $kv.ContainsKey($Matches[1])) { $kv[$Matches[1]] = $Matches[2] }
}
function V([string]$k) { if ($kv.ContainsKey($k)) { return $kv[$k] } else { return '' } }
function VS([string]$k) { $v = V $k; if ($v) { return $v } else { return '(not reported)' } }

if ($lines.Count -gt 0) {
    Show 'Login token key in /opt/orbit/.env' (VS 'ENV_TOKEN_KEY')
    Show 'Same key as in MeshCentral' (VS 'MESH_DB_KEY')
    Show 'MeshCentral account (ORBIT_MESH_USER)' ("{0} ({1})" -f (VS 'ENV_MESH_USER'), (VS 'MESH_ACCOUNT'))
    Show 'Device groups named Orbit' (VS 'MESH_GROUP_ORBIT')
    Show 'Dashboard data source' (VS 'ENV_DATA_SOURCE')
    Show 'Backend container' (VS 'BACKEND')
    Show 'Key in the running backend' (VS 'BACKEND_TOKEN_KEY')
    Show 'Account in the running backend' (VS 'BACKEND_MESH_USER')
    Write-Host ""
    Write-Host "   The backend's own check (it logs in to MeshCentral and reads the device list):"
    Show 'Reached MeshCentral' (VS 'CHECK_REACHABLE')
    Show 'Message' (VS 'CHECK_MESSAGE')
    Show 'Devices in the Orbit group / online' ("{0} / {1}" -f (VS 'CHECK_NODES'), (VS 'CHECK_ONLINE'))
    Show 'Approved devices linked by their agent' ("{0} of {1}" -f (VS 'CHECK_DEVICES_LINKED'), (VS 'CHECK_DEVICES_APPROVED'))
    Show '  of those, MeshCentral lists / online' ("{0} / {1}" -f (VS 'CHECK_DEVICES_LINKED_SEEN'), (VS 'CHECK_DEVICES_LINKED_ONLINE'))

    if ((V 'ENV_TOKEN_KEY') -notlike 'set*') { $problems.Add('ORBIT_MESH_TOKEN_KEY is not in /opt/orbit/.env: deploy again (Update-OrbitVM.ps1); the bootstrap copies it from MeshCentral') }
    elseif ((V 'MESH_DB_KEY') -like 'differs*') { $problems.Add("the key in /opt/orbit/.env is not MeshCentral's current key (MeshCentral was rebuilt?): deploy again") }
    elseif ((V 'MESH_DB_KEY') -notlike 'same*') { $problems.Add("MeshCentral's key could not be read ($(VS 'MESH_DB_KEY'))") }
    if ((V 'MESH_ACCOUNT') -in @('', 'not found')) { $problems.Add("the MeshCentral account '$(VS 'ENV_MESH_USER')' does not exist: deploy again (it picks MeshCentral's oldest site admin)") }
    elseif ((V 'MESH_ACCOUNT') -ne 'site admin') { $notes.Add("the MeshCentral account is not a site admin: it needs full rights on the Orbit device group") }
    if ((V 'MESH_GROUP_ORBIT') -eq '0') { $problems.Add('MeshCentral has no device group named Orbit (docs/setup/03-inside-vm.md, step 7)') }
    if ((V 'BACKEND') -ne 'running') { $problems.Add('the orbit-backend container is not running') }
    elseif ((V 'BACKEND_TOKEN_KEY') -notlike 'set*') { $problems.Add('the running backend has no key yet: in the VM, sudo orbit-compose up -d orbit-backend') }
    elseif ((V 'CHECK_RESULT') -ne 'OK') { $problems.Add("the backend can't use MeshCentral: $(VS 'CHECK_MESSAGE')") }
    if ((V 'ENV_DATA_SOURCE') -eq 'demo') { $notes.Add('the dashboard runs in demo mode: remote sessions use the built-in fake until ORBIT_DATA_SOURCE=zabbix') }
    if ((V 'CHECK_DEVICES_LINKED') -eq '0') { $notes.Add('no approved device is linked yet: PCs link themselves with Orbit agent 0.2.1 or later (their agent reports its MeshCentral id)') }
}

Section 'Result'
foreach ($n in $notes) { Write-Host "   note: $n" }
if ($problems.Count -eq 0) {
    Write-Host 'RESULT: OK - Orbit can log in to MeshCentral and read its device list' -ForegroundColor Green
    exit 0
}
foreach ($p in $problems) { Write-Host "   - $p" -ForegroundColor Yellow }
Write-Host "RESULT: PROBLEM ($($problems.Count))" -ForegroundColor Red
exit 1
