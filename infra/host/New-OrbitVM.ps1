#Requires -Version 5.1
<#
.SYNOPSIS
    Creates and installs an Orbit VM (orbit-test or orbit-live) with VirtualBox. Run as the OPERATOR (no admin).

.DESCRIPTION
    Build as the operator, run as orbitsvc:
      Create   : VBoxManage createvm/modifyvm/createmedium under <VmRoot>\VMs (operator's own VirtualBox registry).
                 Ubuntu 64-bit, KVM paravirt, VRDE off, audio off, USB off, clipboard/drag-drop off,
                 NIC 1 = NAT (virtio) on a non-default NAT subnet, with port forwards (see OrbitVM.Common.ps1):
                   Main set: host 8443->443, 10051->10051, 514/udp->514, 162/udp->162, 127.0.0.1:2222->22
                   Alt  set: host 9443->443, 20051, 5514/udp, 5162/udp, 127.0.0.1:2223->22   (for orbit-test while orbit-live runs)
      Install  : 'VBoxManage unattended install' with OUR autoinstall template
                 (host\unattended\ubuntu-autoinstall-user-data.template), no Guest Additions (avoids the
                 VirtualBox vboxpostinstall.sh problem with the Ubuntu 24.04 Subiquity installer), SSH key login.
                 Waits until the installer powers the VM off.
      Verify   : boots the VM once, waits for SSH on 127.0.0.1:<port>, runs 'hostname', powers it off.
      Handover : unregisters the VM from the operator and asks orbitsvc (task \Orbit\Orbit VM control) to
                 register it, make it the autostart VM (orbit-live, or orbit-test if no live VM) and start it.

    Do NOT log off while -Step Install/Verify runs (about 15-25 minutes): the VM runs in your session
    until the handover. After the handover it no longer depends on your session.

.PARAMETER IsoPath
    ubuntu-24.04.x-live-server-amd64.iso  (https://releases.ubuntu.com/24.04/)
.PARAMETER IsoSha256
    From https://releases.ubuntu.com/24.04/SHA256SUMS (check the file's GPG signature SHA256SUMS.gpg if you can).

.EXAMPLE
    .\New-OrbitVM.ps1 -Name orbit-test -IsoPath E:\Orbit-VM\iso\ubuntu-24.04.3-live-server-amd64.iso -IsoSha256 <hash>
    .\New-OrbitVM.ps1 -Name orbit-test -IsoPath ... -IsoSha256 ... -DryRun
    .\New-OrbitVM.ps1 -Name orbit-test -Step Handover
#>
[CmdletBinding()]
param(
    [ValidateSet('orbit-test', 'orbit-live')][string]$Name = 'orbit-test',
    [int]$Cpus = 0,
    [int]$MemoryMB = 0,
    [int]$DiskGB = 0,
    [string]$IsoPath,
    [string]$IsoSha256,
    [ValidateSet('Auto', 'Main', 'Alt')][string]$PortSet = 'Auto',
    [string]$VmRoot = 'E:\Orbit-VM',
    [string]$NatNetwork = '10.254.2.0/24',
    [string]$GuestUser = 'orbit',
    [string]$SshKeyPath = (Join-Path $env:USERPROFILE '.ssh\orbit_ed25519'),
    [string]$TimeZone = 'Asia/Kolkata',
    [ValidateSet('All', 'Create', 'Install', 'Verify', 'Handover')][string]$Step = 'All',
    [switch]$ShowConsole,
    [int]$InstallTimeoutMinutes = 90,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'OrbitVM.Common.ps1')
. (Join-Path $PSScriptRoot 'OrbitPrivateFolder.ps1')

$defaults = $script:OrbitVmDefaults[$Name]
if ($Cpus -le 0)     { $Cpus = $defaults.Cpus }
if ($MemoryMB -le 0) { $MemoryMB = $defaults.MemoryMB }
if ($DiskGB -le 0)   { $DiskGB = $defaults.DiskGB }

$VmDir      = Join-Path $VmRoot "VMs\$Name"
$SecretsDir = Join-Path $VmRoot 'secrets'
$Template   = Join-Path $PSScriptRoot 'unattended\ubuntu-autoinstall-user-data.template'
$LogFile    = Join-Path $VmRoot "logs\new-orbitvm-$Name.log"
$ResolvedPortSet = Resolve-OrbitPortSet -Name $Name -PortSet $PortSet -VmRoot $VmRoot
$SshPort    = $script:OrbitPortSets[$ResolvedPortSet].ssh
$SshExe     = Join-Path $env:SystemRoot 'System32\OpenSSH\ssh.exe'
$SshKeygen  = Join-Path $env:SystemRoot 'System32\OpenSSH\ssh-keygen.exe'

function Say([string]$m) {
    if ($DryRun) { Write-Host $m -ForegroundColor Gray; return }
    Write-OrbitLog -Path $LogFile -Message $m
}
function VBox([string[]]$a) { return (Invoke-OrbitVBox -Arguments $a -DryRun:$DryRun) }

function Wait-State([string[]]$States, [int]$TimeoutSec, [string]$What) {
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    $last = ''
    while ((Get-Date) -lt $deadline) {
        $s = Get-OrbitVmState -Name $Name
        if ($s -ne $last) { Say "  VM state: $s"; $last = $s }
        if ($States -contains $s) { return $s }
        Start-Sleep -Seconds 15
    }
    throw "Timeout waiting for $What (last state: $last)."
}

function Assert-Operator {
    $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if ($isAdmin) { Write-Host 'Note: running elevated is not needed. Run this as the operator user.' -ForegroundColor Yellow }
    if (-not (Test-Path -LiteralPath (Join-Path $VmRoot 'control\host-setup.json'))) {
        if ($DryRun) { Write-Host "  (dry-run) $VmRoot not prepared yet - Setup-OrbitHost.ps1 has not run." -ForegroundColor Yellow }
        else { throw "$VmRoot is not prepared. An admin must run Setup-OrbitHost.ps1 first." }
    }
}

# ------------------------------------------------------------------ Create
function Invoke-Create {
    Say "== Create $Name : $Cpus vCPU, $MemoryMB MB RAM, $DiskGB GB disk, port set $ResolvedPortSet, NAT $NatNetwork"
    if (-not $DryRun) {
        Assert-OrbitVBoxVersion | Out-Null
        if ((Get-OrbitVmList) -contains $Name) { throw "VM '$Name' is already registered for $env:USERNAME. Remove it first or use -Step Install." }
        if (Test-Path -LiteralPath (Join-Path $VmDir "$Name.vbox")) {
            throw "$VmDir already holds a VM (maybe owned by orbitsvc). Check: Invoke-OrbitVMControl.ps1 -Action status"
        }
        $freeGB = [math]::Round((Get-PSDrive -Name (Split-Path -Qualifier $VmRoot).TrimEnd(':')).Free / 1GB)
        if ($freeGB -lt ($DiskGB + 20)) { Write-Host "WARNING: only $freeGB GB free on $VmRoot (disk grows up to $DiskGB GB)." -ForegroundColor Yellow }
    }
    VBox @('createvm', "--name=$Name", '--ostype=Ubuntu_64', "--basefolder=$VmRoot\VMs", '--register') | Out-Null
    VBox @('modifyvm', $Name,
        "--cpus=$Cpus", "--memory=$MemoryMB", '--vram=16', '--graphicscontroller=vmsvga',
        '--firmware=bios', '--ioapic=on', '--rtc-use-utc=on',
        '--paravirt-provider=kvm', '--nested-paging=on', '--large-pages=on',
        '--audio-enabled=off', '--usb-ohci=off', '--usb-ehci=off', '--usb-xhci=off',
        '--vrde=off', '--clipboard-mode=disabled', '--drag-and-drop=disabled',
        '--nic1=nat', '--nic-type1=virtio', '--cable-connected1=on', "--nat-net1=$NatNetwork",
        '--boot1=dvd', '--boot2=disk', '--boot3=none', '--boot4=none',
        "--description=Orbit $Name (Ubuntu 24.04, Docker Compose). Created by New-OrbitVM.ps1 on $(Get-Date -Format yyyy-MM-dd).") | Out-Null
    $disk = Join-Path $VmDir "$Name.vdi"
    VBox @('createmedium', 'disk', "--filename=$disk", "--size=$($DiskGB * 1024)", '--format=VDI', '--variant=Standard') | Out-Null
    VBox @('storagectl', $Name, '--name=SATA', '--add=sata', '--controller=IntelAhci', '--portcount=4', '--hostiocache=off') | Out-Null
    VBox @('storageattach', $Name, '--storagectl=SATA', '--port=0', '--device=0', '--type=hdd', "--medium=$disk", '--nonrotational=on', '--discard=on') | Out-Null
    Set-OrbitNatRules -Name $Name -PortSet $ResolvedPortSet -DryRun:$DryRun
    Say "Created $Name."
}

# ------------------------------------------------------------------ Install
function Invoke-Install {
    Say "== Unattended install of Ubuntu Server 24.04 into $Name"
    if (-not $IsoPath -or -not $IsoSha256) { throw 'Pass -IsoPath and -IsoSha256 (from releases.ubuntu.com/24.04/SHA256SUMS).' }
    if (-not $DryRun) {
        if (-not (Test-Path -LiteralPath $IsoPath)) { throw "ISO not found: $IsoPath" }
        Say 'Checking the ISO SHA256 (takes a minute)...'
        $h = (Get-FileHash -LiteralPath $IsoPath -Algorithm SHA256).Hash
        if ($h -ine $IsoSha256.Trim()) { throw "ISO SHA256 mismatch. Expected $IsoSha256, got $h. Download it again." }
        Say 'ISO SHA256 OK.'
        $state = Get-OrbitVmState -Name $Name
        if ($state -ne 'poweroff') { throw "VM '$Name' must exist (for $env:USERNAME) and be powered off; state is '$state'." }
    }

    # SSH key for the operator (ed25519, no passphrase so scripts can use it; file stays in your profile).
    $pubPath = "$SshKeyPath.pub"
    if (-not (Test-Path -LiteralPath $pubPath)) {
        Say "Creating SSH key $SshKeyPath"
        if (-not $DryRun) {
            $sshDir = Split-Path -Parent $SshKeyPath
            if (-not (Test-Path -LiteralPath $sshDir)) { New-Item -ItemType Directory -Path $sshDir | Out-Null }
            & $SshKeygen -q -t ed25519 -N '""' -C "orbit-operator@$env:COMPUTERNAME" -f $SshKeyPath
            if ($LASTEXITCODE -ne 0) { throw 'ssh-keygen failed.' }
        }
    }
    $pub = 'ssh-ed25519 AAAA...(dry-run)'
    if (-not $DryRun) { $pub = (Get-Content -LiteralPath $pubPath -Raw).Trim() }

    # Guest user password: random, shown once, stored DPAPI-protected (only this Windows user can read it).
    $chars = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789'
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $b = New-Object byte[] 20
    $rng.GetBytes($b)
    $guestPw = -join ($b | ForEach-Object { $chars[$_ % $chars.Length] })

    $tplOut = Join-Path $VmDir 'orbit-autoinstall-user-data.template'
    $pwFile = Join-Path $VmDir 'unattended-pw.tmp'
    if (-not $DryRun) {
        if (-not (Test-Path -LiteralPath $Template)) { throw "Template not found: $Template" }
        # The guest password goes only into folders no other account can open (security review C1). The VM folder is
        # only checked, never changed (the service account needs it); the secrets folder is locked when it is open.
        $hostSids = @(Get-OrbitHostAccountSids -VmRoot $VmRoot)
        [void](New-OrbitPrivateFolder -Path $VmDir -AllowSid $hostSids -NoFix)
        $locked = New-OrbitPrivateFolder -Path $SecretsDir -AllowSid $hostSids
        if ($locked.Fixed) { Say $locked.Message }
        $tpl = Get-Content -LiteralPath $Template -Raw
        $tpl = $tpl.Replace('__ORBIT_SSH_PUBKEY__', $pub).Replace('__ORBIT_TIMEZONE__', $TimeZone).Replace("`r`n", "`n")
        Write-OrbitUtf8NoBom -Path $tplOut -Text $tpl
        Write-OrbitUtf8NoBom -Path $pwFile -Text $guestPw
        $dp = ConvertTo-SecureString -String $guestPw -AsPlainText -Force | ConvertFrom-SecureString
        Set-Content -LiteralPath (Join-Path $SecretsDir "$Name-guest-password.dpapi") -Value $dp
    }

    $startType = 'headless'
    if ($ShowConsole) { $startType = 'gui' }
    try {
        VBox @('unattended', 'install', $Name,
            "--iso=$IsoPath", "--user=$GuestUser", "--user-password-file=$pwFile", '--full-user-name=Orbit Admin',
            "--hostname=$Name.orbit.lan", '--locale=en_US', '--country=IN', "--time-zone=$TimeZone",
            "--script-template=$tplOut", "--start-vm=$startType") | Out-Null
    } finally {
        if (-not $DryRun) { Remove-Item -LiteralPath $pwFile -Force -ErrorAction SilentlyContinue }
    }
    if ($DryRun) { Say "  (dry-run) would wait up to $InstallTimeoutMinutes min for the installer to power the VM off, then detach the ISOs."; return }

    Write-Host ''
    Write-Host "Guest login (console / sudo) for '$GuestUser': $guestPw" -ForegroundColor Yellow
    Write-Host "Save it in the password manager. A DPAPI copy is in $SecretsDir\$Name-guest-password.dpapi" -ForegroundColor Yellow
    Write-Host '(Read it later with: [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR((Get-Content <file> | ConvertTo-SecureString))) )' -ForegroundColor DarkGray
    Write-Host ''
    Say "Installer running. Waiting up to $InstallTimeoutMinutes min (do not log off)..."
    Wait-State -States @('running') -TimeoutSec 300 -What 'the VM to start' | Out-Null
    $final = Wait-State -States @('poweroff', 'aborted') -TimeoutSec ($InstallTimeoutMinutes * 60) -What 'the installer to finish'
    if ($final -eq 'aborted') { throw "VM aborted during install. See $VmDir\Logs\VBox.log" }

    # Detach the install ISO and the VirtualBox auxiliary ISO/VISO; boot from disk first.
    $info = Get-OrbitVmInfo -Name $Name
    foreach ($k in @($info.Keys)) {
        $m = [regex]::Match($k, '^(.+)-(\d+)-(\d+)$')
        if (-not $m.Success) { continue }
        if ($info[$k] -notmatch '\.(iso|viso)$') { continue }
        Say "Detaching $($info[$k])"
        VBox @('storageattach', $Name, "--storagectl=$($m.Groups[1].Value)", "--port=$($m.Groups[2].Value)", "--device=$($m.Groups[3].Value)", '--type=dvddrive', '--medium=emptydrive') | Out-Null
    }
    VBox @('modifyvm', $Name, '--boot1=disk', '--boot2=none') | Out-Null
    Say 'Install finished and ISOs detached.'
}

# ------------------------------------------------------------------ Verify
function Invoke-Verify {
    Say "== First boot check of $Name (SSH on 127.0.0.1:$SshPort)"
    if ($DryRun) { Say '  (dry-run) would start headless, wait for SSH, run hostname, ACPI power off.'; return }
    $state = Get-OrbitVmState -Name $Name
    if ($state -ne 'poweroff') { throw "VM must be powered off for $env:USERNAME (state: $state)." }
    VBox @('startvm', $Name, '--type=headless') | Out-Null
    # VirtualBox NAT accepts TCP on the host port at once, even before the guest boots, so a TCP check
    # proves nothing. Retry a real SSH login until it works (up to 10 minutes).
    $deadline = (Get-Date).AddMinutes(10)
    $code = -1; $out = @()
    while ((Get-Date) -lt $deadline) {
        $oldPref = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
        $out = & $SshExe -i $SshKeyPath -p $SshPort -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15 -o BatchMode=yes "$GuestUser@127.0.0.1" 'hostname; lsb_release -ds; df -h / | tail -1' 2>&1
        $code = $LASTEXITCODE
        $ErrorActionPreference = $oldPref
        if ($code -eq 0) { break }
        Start-Sleep -Seconds 10
    }
    ($out | ForEach-Object { "$_" }) | ForEach-Object { Say "  guest: $_" }
    # The guest ignores an ACPI press that arrives before systemd-logind runs, so press again every 30 s.
    $offDeadline = (Get-Date).AddSeconds(240)
    $s = ''
    while ((Get-Date) -lt $offDeadline) {
        VBox @('controlvm', $Name, 'acpipowerbutton') | Out-Null
        try { $s = Wait-State -States @('poweroff', 'aborted') -TimeoutSec 30 -What 'the VM to power off'; break } catch { }
    }
    if (@('poweroff', 'aborted') -notcontains $s) {
        throw "The VM did not power off after ACPI presses. Force it: & '$(Get-OrbitVBoxManage)' controlvm $Name poweroff"
    }
    if ($code -ne 0) { throw "SSH check failed (exit $code). The VM is off; open it with -ShowConsole to look, or re-install." }
    Say 'SSH works. VM powered off.'
}

# ------------------------------------------------------------------ Handover
function Invoke-Handover {
    Say "== Handover of $Name to orbitsvc"
    $ctl = Join-Path $PSScriptRoot 'Invoke-OrbitVMControl.ps1'
    # Stop at the first failed request (a failed 'register' must not be followed by 'start').
    function Invoke-Ctl([hashtable]$CtlArgs) {
        $r = & $ctl @CtlArgs -VmRoot $VmRoot -DryRun:$DryRun
        if (-not $DryRun -and ($null -eq $r -or -not $r.ok)) {
            throw ("Handover stopped: '$($CtlArgs.Action)' failed (see the message above). The VM files are in $VmDir. " +
                   "Fix the cause, then run: .\New-OrbitVM.ps1 -Name $Name -Step Handover")
        }
    }
    # First prove that orbitsvc can drive VirtualBox at all, BEFORE the VM leaves the operator's registry.
    # VBoxSDS reads its access list only when it starts, and it stops only some time after the last VirtualBox
    # client of any user is gone, so a first failure right after a permission fix is retried a few times.
    for ($try = 1; $try -le 5; $try++) {
        try { Invoke-Ctl @{ Action = 'status' }; break } catch {
            if ($try -eq 5 -or $DryRun) { throw }
            Say "orbitsvc cannot use VirtualBox yet (try $try of 5). Waiting 30 s for VBoxSDS to restart..."
            Start-Sleep -Seconds 30
        }
    }
    if (-not $DryRun) {
        $state = Get-OrbitVmState -Name $Name
        if ($state -eq 'notregistered') {
            Say "$Name is not registered for $env:USERNAME (already handed over?). Continuing with the orbitsvc side."
        } elseif (@('poweroff', 'aborted') -notcontains $state) {
            throw "VM is '$state'. Power it off first (ssh in and run 'sudo poweroff', or VBoxManage controlvm $Name acpipowerbutton)."
        } else {
            VBox @('unregistervm', $Name) | Out-Null   # files stay in place
            Say "Unregistered from $env:USERNAME (files kept in $VmDir)."
        }
    } else {
        VBox @('unregistervm', $Name) | Out-Null
    }
    try {
        Invoke-Ctl @{ Action = 'register'; Name = $Name }
    } catch {
        # Give the VM back to the operator so it is not left registered nowhere.
        if (-not $DryRun -and (Get-OrbitVmState -Name $Name) -eq 'notregistered') {
            VBox @('registervm', (Join-Path $VmDir "$Name.vbox")) | Out-Null
            Say "orbitsvc could not register $Name; registered it back for $env:USERNAME."
        }
        throw
    }
    $makeAutostart = ($Name -eq 'orbit-live') -or -not (Test-Path -LiteralPath (Join-Path $VmRoot 'VMs\orbit-live\orbit-live.vbox'))
    if ($makeAutostart) { Invoke-Ctl @{ Action = 'setautostart'; Name = $Name } }
    Invoke-Ctl @{ Action = 'start'; Name = $Name }
    Invoke-Ctl @{ Action = 'status' }
    Say "Handover done. Next: docs\setup\03-inside-vm.md  (ssh -i $SshKeyPath -p $SshPort $GuestUser@127.0.0.1)"
}

# ------------------------------------------------------------------ main
Assert-Operator
if ($DryRun) { Write-Host "DRY-RUN for $Name (step $Step). Nothing will be changed." -ForegroundColor Cyan }
switch ($Step) {
    'Create'   { Invoke-Create }
    'Install'  { Invoke-Install }
    'Verify'   { Invoke-Verify }
    'Handover' { Invoke-Handover }
    'All'      { Invoke-Create; Invoke-Install; Invoke-Verify; Invoke-Handover }
}
