#Requires -Version 5.1
<#
.SYNOPSIS
    Orbit Signer: builds, signs and publishes a PC Helper release when a super admin asks for it on the dashboard
    (Admin -> Agent updates -> Signing). Runs on the Orbit host PC as the operator (request 138).

.DESCRIPTION
    Started at logon by the scheduled task "Orbit Signer" (Install-OrbitSigner.ps1 registers it). It only connects
    OUT to the Orbit API over HTTPS with the Orbit root CA pinned; nothing listens on this PC.

      - Every ~30 s a heartbeat: the signer's version, agent\VERSION on origin/main (git fetch every 5 minutes), the
        subject of the newest commit that touched agent\ (the suggested notes), and whether the update signing key
        has a passphrase.
      - Every ~3 s: "is there a job?" A job carries the passphrase encrypted for this signer's key (RSA-OAEP SHA-256);
        the server deleted its copy when it handed the job over.

    A job, step by step (each step reported to the dashboard; a failing step stops the job with its error text):
      prepare       git fetch; the clean worktree <ReleaseDir> (C:\Users\SUJEET\Downloads\Orbit-release) at
                    origin/main (made on the first job); agent\VERSION must be the job's version; the vendor files of
                    agent\installer\bin (Zabbix MSI, MeshCentral agent, root CA; never the Zabbix key) copied in.
      build         infra\tools\New-OrbitSetupExe.ps1 there (Orbit Setup + the tray app).
      sign          infra\tools\New-OrbitRelease.ps1 there, with the passphrase as a SecureString (decrypted only in
                    memory, disposed right after this step; never logged, never on disk) and the Zabbix key from
                    <SourceRepo>\agent\installer\bin\orbit-zabbix.psk. A wrong passphrase is reported as just that.
      upload        the bundle to the Orbit server (the same checks as "Upload release"); "use for new installs" when
                    the job asks for it.
      setup_server  New-OrbitSetupExe.ps1 -UploadOnly (Orbit Setup on the Orbit server)       } only when the job
      setup_site    Publish-OrbitSetupSite.ps1 (the public Orbit Setup page on Vercel)          } says so
    Child scripts run in this process (a separate runspace) without any prompt: one that would ask stops instead.

    Logs: <InstallDir>\logs\signer.log and job-<id>.log (the child scripts' output). Neither ever holds the passphrase,
    its ciphertext or the signer's token.

.PARAMETER SecretsDir
    Where Install-OrbitSigner.ps1 put the signer's key, token and orbit-signer.json. Default E:\Orbit-VM\secrets.
.PARAMETER Once
    One heartbeat and one look for a job, then stop (tests and a quick check by hand).
#>
[CmdletBinding()]
param(
    [string]$SecretsDir = 'E:\Orbit-VM\secrets',
    [string]$LogDir,
    [switch]$Once,
    [int]$PollSeconds = 3,
    [int]$HeartbeatSeconds = 30,
    [int]$FetchMinutes = 5,
    [int]$StepTimeoutMinutes = 40
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
. (Join-Path $PSScriptRoot 'OrbitSigner.Common.ps1')
if (-not $LogDir) { $LogDir = Join-Path $PSScriptRoot 'logs' }

$script:StepLabels = [ordered]@{
    prepare      = 'Get the code from main'
    build        = 'Build Orbit Setup'
    sign         = 'Sign the release'
    upload       = 'Upload and check the release'
    setup_server = 'Put Orbit Setup on the Orbit server'
    setup_site   = 'Publish the Orbit Setup download page'
}
$script:S = $null

# ---------------------------------------------------------------- logs

function Write-SignerLog {
    param([string]$Message, [string]$File)
    if (-not $File) { $File = Join-Path $LogDir 'signer.log' }
    $line = '{0} {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message
    try {
        if (-not (Test-Path -LiteralPath $LogDir)) { New-Item -ItemType Directory -Path $LogDir -Force | Out-Null }
        if ((Test-Path -LiteralPath $File) -and (Get-Item -LiteralPath $File).Length -gt 1MB) {
            Move-Item -LiteralPath $File -Destination ($File + '.1') -Force
        }
        [IO.File]::AppendAllText($File, $line + "`r`n")
    } catch { }
}

function Get-SignerShortError([string]$Text) {
    $first = (($Text -split "`r?`n") | Where-Object { $_.Trim() } | Select-Object -First 1)
    if (-not $first) { $first = 'Unknown error' }
    $first = $first.Trim()
    if ($first.Length -gt 300) { $first = $first.Substring(0, 300) + '...' }
    return $first
}

# ---------------------------------------------------------------- settings

function Initialize-Signer {
    $cfg = Read-OrbitSignerConfig $SecretsDir
    if ($null -eq $cfg) { throw "Not paired: no $($script:OrbitSignerConfigFile) in $SecretsDir (run Install-OrbitSigner.ps1 -PairCode ...)." }
    $source = [string](Get-OrbitSignerProp $cfg 'source_repo' 'C:\Users\SUJEET\Downloads\Orbit')
    $tools = [string](Get-OrbitSignerProp $cfg 'tools_path' '')
    if ($tools) { $env:Path = $tools.TrimEnd(';') + ';' + $env:Path }
    $env:GIT_TERMINAL_PROMPT = '0'
    $env:GCM_INTERACTIVE = 'never'
    $git = [string](Get-OrbitSignerProp $cfg 'git_path' '')   # tests: a fake git
    if (-not $git) { $found = Get-Command git.exe -ErrorAction SilentlyContinue; $git = if ($found) { $found.Source } else { 'git' } }
    $script:S = [pscustomobject]@{
        Server         = ([string]$cfg.server).TrimEnd('/')
        CaPath         = [string](Get-OrbitSignerProp $cfg 'ca_path' '')
        SourceRepo     = $source
        ReleaseDir     = [string](Get-OrbitSignerProp $cfg 'release_dir' (Join-Path (Split-Path -Parent $source) 'Orbit-release'))
        ReleaseOutDir  = [string](Get-OrbitSignerProp $cfg 'release_out_dir' (Join-Path $HOME 'Orbit-releases'))
        SetupOutDir    = [string](Get-OrbitSignerProp $cfg 'setup_out_dir' (Join-Path $HOME 'Downloads'))
        PskPath        = [string](Get-OrbitSignerProp $cfg 'zabbix_psk_path' (Join-Path $source 'agent\installer\bin\orbit-zabbix.psk'))
        SigningSecrets = [string](Get-OrbitSignerProp $cfg 'signing_secrets_dir' $SecretsDir)
        VmRoot         = [string](Get-OrbitSignerProp $cfg 'vm_root' 'E:\Orbit-VM')
        VmName         = [string](Get-OrbitSignerProp $cfg 'vm_name' 'orbit-test')
        NoPublicPage   = [bool](Get-OrbitSignerProp $cfg 'no_public_page' $false)
        Git            = $git
        Token          = $null
        MainVersion    = ''
        Notes          = ''
        Problem        = ''
        LastFetch      = [datetime]::MinValue
        LastBeat       = [datetime]::MinValue
        NotPairedSaid  = $false
    }
    Initialize-OrbitSignerTrust -Server $script:S.Server -CaPath $script:S.CaPath
    $script:S.Token = Read-OrbitSignerToken $SecretsDir
    if (-not $script:S.Token) { throw "Not paired: no token in $SecretsDir." }
}

# ---------------------------------------------------------------- git

function Invoke-SignerGit {
    # Runs git; returns @{ Code; Out }. Never prompts (GIT_TERMINAL_PROMPT=0).
    param([string[]]$GitArgs)
    $ErrorActionPreference = 'Continue'
    $out = & $script:S.Git @GitArgs 2>&1 | ForEach-Object { "$_" }
    return [pscustomobject]@{ Code = $LASTEXITCODE; Out = (($out | Where-Object { $_ }) -join "`n").Trim() }
}

function Update-SignerMainInfo {
    param([switch]$Fetch)
    $repo = $script:S.SourceRepo
    $problems = @()
    if ($Fetch) {
        $f = Invoke-SignerGit @('-C', $repo, 'fetch', '--quiet', 'origin')
        $script:S.LastFetch = Get-Date
        if ($f.Code -ne 0) { $problems += "git fetch failed: $(Get-SignerShortError $f.Out)" }
    }
    $v = Invoke-SignerGit @('-C', $repo, 'show', 'origin/main:agent/VERSION')
    if ($v.Code -eq 0 -and $v.Out -match '^\d{1,4}\.\d{1,4}\.\d{1,6}$') { $script:S.MainVersion = $v.Out }
    else { $problems += "Could not read agent\VERSION on origin/main in $repo." }
    $n = Invoke-SignerGit @('-C', $repo, 'log', '-1', '--format=%s', 'origin/main', '--', 'agent')
    if ($n.Code -eq 0) { $script:S.Notes = $n.Out }
    $script:S.Problem = ($problems -join ' ')
}

function Test-SignerKeyHasPassphrase {
    $f = Join-Path $script:S.SigningSecrets 'orbit-agent-signing.json'
    if (-not (Test-Path -LiteralPath $f)) { return $null }
    try {
        $info = [IO.File]::ReadAllText($f) | ConvertFrom-Json
        return [bool](Get-OrbitSignerProp $info 'passphrase' $false)
    } catch { return $null }
}

# ---------------------------------------------------------------- talking to Orbit

function Send-SignerHeartbeat {
    $body = [ordered]@{
        signer_version     = $script:OrbitSignerVersion
        main_version       = $script:S.MainVersion
        suggested_notes    = $script:S.Notes
        key_has_passphrase = (Test-SignerKeyHasPassphrase)
        problem            = $script:S.Problem
        host_name          = $env:COMPUTERNAME
        user_name          = $env:USERNAME
    }
    $r = Invoke-OrbitSignerApi -Server $script:S.Server -Path '/api/signer/heartbeat' -Body $body -Token $script:S.Token
    $script:S.LastBeat = Get-Date
    return $r
}

function Invoke-SignerIdle {
    # Called while a child script runs: keeps the dashboard's "online" (no git fetch during a job).
    if (((Get-Date) - $script:S.LastBeat).TotalSeconds -ge $HeartbeatSeconds) { [void](Send-SignerHeartbeat) }
}

function Send-SignerProgress {
    # Returns $true when the super admin asked to stop.
    param([int]$JobId, [string]$Step, [string]$State, [string]$Text = '')
    $r = Invoke-OrbitSignerApi -Server $script:S.Server -Path "/api/signer/jobs/$JobId/progress" -Token $script:S.Token `
        -Body ([ordered]@{ step = $Step; state = $State; text = $Text })
    if ($r.Status -ne 200) { Write-SignerLog "job $JobId progress $Step/${State}: $(Get-OrbitSignerApiError $r)"; return $false }
    return [bool](Get-OrbitSignerProp $r.Json 'cancel' $false)
}

function Send-SignerFinish {
    param([int]$JobId, [bool]$Ok, [string]$Code, [string]$Text)
    $body = [ordered]@{ ok = $Ok; error_code = $(if ($Ok) { $null } else { $Code }); error = $(if ($Ok) { $null } else { $Text }) }
    for ($i = 0; $i -lt 3; $i++) {
        $r = Invoke-OrbitSignerApi -Server $script:S.Server -Path "/api/signer/jobs/$JobId/finish" -Token $script:S.Token -Body $body
        if ($r.Status -eq 200 -or $r.Status -eq 409) { return }
        Start-Sleep -Seconds 2
    }
    Write-SignerLog "job ${JobId}: could not report the end: $(Get-OrbitSignerApiError $r)"
}

# ---------------------------------------------------------------- child scripts

function Invoke-SignerScript {
    # Runs a PowerShell script in a separate runspace of this process with named parameters (a SecureString stays
    # an object: nothing is serialized). Its output streams go to $Log. Returns its output; throws its error.
    param([string]$Path, [hashtable]$Params, [string]$Log, [int]$TimeoutMinutes = $StepTimeoutMinutes)
    if (-not (Test-Path -LiteralPath $Path)) { throw "Not found: $Path" }
    Write-SignerLog "-- run $(Split-Path -Leaf $Path) $((@($Params.Keys | Where-Object { $_ -ne 'Passphrase' } | ForEach-Object { "-$_" })) -join ' ')" $Log
    $ps = [PowerShell]::Create()
    try {
        [void]$ps.AddCommand($Path)
        foreach ($k in @($Params.Keys)) { [void]$ps.AddParameter($k, $Params[$k]) }
        $async = $ps.BeginInvoke()
        $deadline = (Get-Date).AddMinutes($TimeoutMinutes)
        while (-not $async.AsyncWaitHandle.WaitOne(2000)) {
            Invoke-SignerIdle
            if ((Get-Date) -gt $deadline) { $ps.Stop(); throw "$(Split-Path -Leaf $Path) took longer than $TimeoutMinutes minutes and was stopped." }
        }
        $out = $null
        try { $out = $ps.EndInvoke($async) } catch { }
        foreach ($i in $ps.Streams.Information) { Write-SignerLog "   $($i.MessageData)" $Log }
        foreach ($w in $ps.Streams.Warning) { Write-SignerLog "   WARNING: $w" $Log }
        foreach ($e in $ps.Streams.Error) { Write-SignerLog "   ERROR: $e" $Log }
        if ($ps.InvocationStateInfo.State -eq 'Failed') {
            $reason = $ps.InvocationStateInfo.Reason
            $msg = if ($reason) { $reason.Message } else { 'failed' }
            Write-SignerLog "   FAILED: $msg" $Log
            throw $msg
        }
        if ($out) { foreach ($o in $out) { Write-SignerLog "   > $o" $Log } }
        return $out
    } finally { $ps.Dispose() }
}

# ---------------------------------------------------------------- the steps

function Invoke-StepPrepare([string]$Version, [string]$Log) {
    $src = $script:S.SourceRepo; $rel = $script:S.ReleaseDir
    $f = Invoke-SignerGit @('-C', $src, 'fetch', '--quiet', 'origin')
    if ($f.Code -ne 0) { throw "git fetch failed: $(Get-SignerShortError $f.Out)" }
    if (-not (Test-Path -LiteralPath (Join-Path $rel '.git'))) {
        if ((Test-Path -LiteralPath $rel) -and @(Get-ChildItem -LiteralPath $rel -Force).Count -gt 0) {
            throw "$rel exists but is not a git worktree. Move it away; the signer makes it again."
        }
        [void](Invoke-SignerGit @('-C', $src, 'worktree', 'prune'))
        $w = Invoke-SignerGit @('-C', $src, 'worktree', 'add', '--detach', $rel, 'origin/main')
        Write-SignerLog "   git worktree add: $($w.Out)" $Log
        if ($w.Code -ne 0) { throw "Could not make the release folder $rel ($(Get-SignerShortError $w.Out))." }
    } else {
        $c = Invoke-SignerGit @('-C', $rel, 'checkout', '--detach', '--force', 'origin/main')
        if ($c.Code -ne 0) { throw "git checkout origin/main failed in $rel ($(Get-SignerShortError $c.Out))." }
        $x = Invoke-SignerGit @('-C', $rel, 'clean', '-fdxq')
        if ($x.Code -ne 0) { throw "git clean failed in $rel ($(Get-SignerShortError $x.Out))." }
    }
    $commit = (Invoke-SignerGit @('-C', $rel, 'rev-parse', '--short', 'HEAD')).Out
    $verFile = Join-Path $rel 'agent\VERSION'
    $ver = if (Test-Path -LiteralPath $verFile) { ([IO.File]::ReadAllText($verFile)).Trim() } else { '' }
    if ($ver -ne $Version) { throw "Main holds PC Helper '$ver', not $Version. Reload the Signing tab and try again." }
    # The vendor files the installer zip needs (gitignored): Zabbix MSI, MeshCentral agent, root CA. Never the Zabbix
    # key (it goes in with -ZabbixPskPath), never the tray (the build step makes it).
    $binSrc = Join-Path $src 'agent\installer\bin'
    $binDst = Join-Path $rel 'agent\installer\bin'
    New-Item -ItemType Directory -Path $binDst -Force | Out-Null
    $copied = 0
    foreach ($file in @(Get-ChildItem -LiteralPath $binSrc -File -ErrorAction SilentlyContinue)) {
        if ($file.Extension -eq '.psk' -or $file.Name -eq 'README.md') { continue }
        Copy-Item -LiteralPath $file.FullName -Destination (Join-Path $binDst $file.Name) -Force
        $copied++
    }
    if ($copied -eq 0) { throw "No vendor files in $binSrc (Zabbix MSI, MeshCentral agent, root CA)." }
    Write-SignerLog "   origin/main at $commit, agent $ver, $copied vendor files copied" $Log
    return "origin/main at $commit, PC Helper $ver"
}

function Get-SignerSetupExe([string]$Version) { return Join-Path $script:S.SetupOutDir "Orbit-Setup-$Version.exe" }

function Invoke-StepBuild([string]$Version, [string]$Log) {
    $tool = Join-Path $script:S.ReleaseDir 'infra\tools\New-OrbitSetupExe.ps1'
    [void](Invoke-SignerScript -Path $tool -Params @{ OutDir = $script:S.SetupOutDir } -Log $Log)
    $exe = Get-SignerSetupExe $Version
    if (-not (Test-Path -LiteralPath $exe)) { throw "The build made no $exe." }
    return "Orbit-Setup-$Version.exe built"
}

function Invoke-StepSign($Job, [Security.SecureString]$Passphrase, [string]$Log) {
    if (-not (Test-Path -LiteralPath $script:S.PskPath)) { throw "The Zabbix key is missing: $($script:S.PskPath)." }
    $tool = Join-Path $script:S.ReleaseDir 'infra\tools\New-OrbitRelease.ps1'
    $p = @{
        Notes         = [string]$Job.notes
        ZabbixPskPath = $script:S.PskPath
        OutDir        = $script:S.ReleaseOutDir
        SecretsDir    = $script:S.SigningSecrets
        VmRoot        = $script:S.VmRoot
        Force         = $true   # a bundle of this version from an earlier try was never stored (the server refuses released versions)
    }
    if ($null -ne $Passphrase) { $p.Passphrase = $Passphrase }
    [void](Invoke-SignerScript -Path $tool -Params $p -Log $Log)
    $bundle = Join-Path $script:S.ReleaseOutDir "Orbit-Release-$($Job.version).zip"
    if (-not (Test-Path -LiteralPath $bundle)) { throw "Signing made no $bundle." }
    return "Orbit-Release-$($Job.version).zip signed"
}

function Invoke-StepUpload($Job, [string]$Log) {
    $bundle = Join-Path $script:S.ReleaseOutDir "Orbit-Release-$($Job.version).zip"
    $size = (Get-Item -LiteralPath $bundle).Length
    Write-SignerLog "   upload $([math]::Round($size / 1MB, 1)) MB" $Log
    $r = [OrbitSignerHttp]::SendFile("$($script:S.Server)/api/signer/jobs/$($Job.id)/release", "Orbit-Signer $($script:S.Token)", $bundle, 600000)
    $parsed = $null
    if ($r.Body) { try { $parsed = $r.Body | ConvertFrom-Json } catch { } }
    $resp = [pscustomobject]@{ Status = $r.Status; Json = $parsed; Raw = $r.Body; Error = $r.Error }
    if ($r.Status -ne 201 -and $r.Status -ne 200) { throw "The Orbit server refused the release: $(Get-OrbitSignerApiError $resp)" }
    $text = [string](Get-OrbitSignerProp $parsed 'message' "Release $($Job.version) uploaded")
    if ([bool](Get-OrbitSignerProp $parsed 'used_for_new_installs' $false)) { $text += ' Used for new installs.' }
    Write-SignerLog "   $text" $Log
    return $text
}

function Invoke-StepSetupServer($Job, [string]$Log) {
    $tool = Join-Path $script:S.ReleaseDir 'infra\tools\New-OrbitSetupExe.ps1'
    $exe = Get-SignerSetupExe $Job.version
    # NoPublicPage: the signer's own setup_site step publishes the page (and only warns on failure).
    [void](Invoke-SignerScript -Path $tool -Params @{ UploadOnly = $exe; Name = $script:S.VmName; VmRoot = $script:S.VmRoot; NoPublicPage = $true } -Log $Log)
    return "Orbit-Setup-$($Job.version).exe is on the Orbit server"
}

function Invoke-StepSetupSite($Job, [string]$Log) {
    # Never fails the release: the Setup is already on the Orbit server. A problem is a warning and a note on the dashboard.
    if ($script:S.NoPublicPage) {
        Write-SignerLog '   the public setup page is turned off in the signer settings (no_public_page)' $Log
        return 'Skipped: the public setup page is turned off in the signer settings'
    }
    try {
        $tool = Join-Path $script:S.ReleaseDir 'infra\tools\Publish-OrbitSetupSite.ps1'
        [void](Invoke-SignerScript -Path $tool -Params @{ SetupExe = (Get-SignerSetupExe $Job.version) } -Log $Log)
        return 'The Orbit Setup download page shows the new version'
    } catch {
        $why = Get-SignerShortError $_.Exception.Message
        $warn = "the public setup page was not updated: $why; run infra\tools\Publish-OrbitSetupSite.ps1 by hand"
        Write-SignerLog "   WARNING: $warn" $Log
        Write-SignerLog "WARNING: $warn"
        return "Warning: $warn"
    }
}

function Get-SignerSignError([string]$Message) {
    # A plain reason and code for a failed sign step.
    if ($Message -match 'Cannot open the signing key') { return @('wrong_passphrase', 'Wrong passphrase') }
    if ($Message -match 'prompts the user|user interaction|NonInteractive|Read-Host') {
        return @('passphrase_needed', 'The signing key needs its passphrase. Type it and try again.')
    }
    return @('step_failed', (Get-SignerShortError $Message))
}

function Invoke-SignerJob($Job) {
    $id = [int]$Job.id
    $log = Join-Path $LogDir "job-$id.log"
    Write-SignerLog "job ${id}: PC Helper $($Job.version) (Orbit Setup: $($Job.publish_setup))"
    Write-SignerLog "job $id started: PC Helper $($Job.version), use for new installs $($Job.use_for_new_installs), Orbit Setup $($Job.publish_setup)" $log
    $secure = $null
    try {
        try { $secure = Unprotect-OrbitSignerPassphrase -SecretsDir $SecretsDir -CipherBase64 ([string]$Job.enc_passphrase) }
        catch {
            Write-SignerLog "job ${id}: the passphrase could not be decrypted ($($_.Exception.GetType().Name))" $log
            Send-SignerFinish $id $false 'passphrase_unreadable' "This PC could not read the passphrase. Pair the signer again, then try again."
            return
        }
        $Job.enc_passphrase = $null
        $steps = @('prepare', 'build', 'sign', 'upload')
        if ([bool]$Job.publish_setup) { $steps += 'setup_server', 'setup_site' }
        $cancel = $false
        foreach ($step in $steps) {
            if ($cancel) {
                Write-SignerLog "job $id cancelled before $step" $log
                Send-SignerFinish $id $false 'cancelled' 'Cancelled on the dashboard.'
                return
            }
            $cancel = Send-SignerProgress $id $step 'running'
            Write-SignerLog "== $step" $log
            try {
                $text = switch ($step) {
                    'prepare' { Invoke-StepPrepare ([string]$Job.version) $log }
                    'build' { Invoke-StepBuild ([string]$Job.version) $log }
                    'sign' { Invoke-StepSign $Job $secure $log }
                    'upload' { Invoke-StepUpload $Job $log }
                    'setup_server' { Invoke-StepSetupServer $Job $log }
                    'setup_site' { Invoke-StepSetupSite $Job $log }
                }
            } catch {
                $msg = $_.Exception.Message
                $code = 'step_failed'; $plain = Get-SignerShortError $msg
                if ($step -eq 'sign') { $code, $plain = Get-SignerSignError $msg }
                Write-SignerLog "job ${id}: $step failed: $plain" $log
                Write-SignerLog "job ${id}: $step failed ($code)"
                [void](Send-SignerProgress $id $step 'failed' $plain)
                $what = $script:StepLabels[$step]
                Send-SignerFinish $id $false $code $(if ($code -eq 'step_failed') { "${what}: $plain" } else { $plain })
                return
            } finally {
                if ($step -eq 'sign' -and $null -ne $secure) { $secure.Dispose(); $secure = $null }
            }
            $cancel = (Send-SignerProgress $id $step 'done' ([string]$text)) -or $cancel
        }
        Send-SignerFinish $id $true $null $null
        Write-SignerLog "job $id done" $log
        Write-SignerLog "job $id done"
    } finally {
        if ($null -ne $secure) { $secure.Dispose() }
    }
}

# ---------------------------------------------------------------- the loop

function Invoke-SignerTick {
    # One heartbeat (when due) and one look for a job. Returns the HTTP status of the job request.
    if (((Get-Date) - $script:S.LastBeat).TotalSeconds -ge $HeartbeatSeconds) {
        Update-SignerMainInfo -Fetch:(((Get-Date) - $script:S.LastFetch).TotalMinutes -ge $FetchMinutes)
        $hb = Send-SignerHeartbeat
        if ($hb.Status -eq 401) {
            $script:S.Token = Read-OrbitSignerToken $SecretsDir   # paired again since: take the new token
            if (-not $script:S.NotPairedSaid) { Write-SignerLog 'The Orbit server does not know this signer (unpaired?). Pair it again: Install-OrbitSigner.ps1 -PairCode ...' }
            $script:S.NotPairedSaid = $true
            return 401
        }
        if ($hb.Status -ne 204) { Write-SignerLog "heartbeat: $(Get-OrbitSignerApiError $hb)" }
        else { $script:S.NotPairedSaid = $false }
    }
    $r = Invoke-OrbitSignerApi -Server $script:S.Server -Path '/api/signer/jobs/next' -Token $script:S.Token
    if ($r.Status -eq 200 -and $r.Json) {
        try { Invoke-SignerJob $r.Json }
        catch {
            Write-SignerLog "job $($r.Json.id): stopped: $($_.Exception.Message)"
            Send-SignerFinish ([int]$r.Json.id) $false 'signer_error' (Get-SignerShortError $_.Exception.Message)
        }
    } elseif ($r.Status -ne 204 -and $r.Status -ne 401) {
        Write-SignerLog "job check: $(Get-OrbitSignerApiError $r)"
    }
    return $r.Status
}

if ($MyInvocation.InvocationName -eq '.') { return }   # dot-sourced by the tests: functions only

$sha = [Security.Cryptography.SHA256]::Create()
$tag = (($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($SecretsDir.ToLowerInvariant())) | Select-Object -First 6 | ForEach-Object { $_.ToString('x2') }) -join '')
$sha.Dispose()
$mutex = New-Object Threading.Mutex($false, "Global\OrbitSigner-$tag")
$owned = $false
try { $owned = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $owned = $true }
if (-not $owned) { Write-SignerLog 'Another Orbit Signer is already running for these secrets; this one stops.'; return }
try {
    try { Initialize-Signer }
    catch { Write-SignerLog "cannot start: $($_.Exception.Message)"; throw }
    Write-SignerLog "Orbit Signer $($script:OrbitSignerVersion) started ($env:USERNAME on $env:COMPUTERNAME, $($script:S.Server))"
    while ($true) {
        $status = 0
        try { $status = Invoke-SignerTick }
        catch { Write-SignerLog "error: $($_.Exception.Message)" }
        if ($Once) { break }
        $wait = if ($status -eq 401) { 60 } elseif ($status -eq 0) { 10 } else { $PollSeconds }
        Start-Sleep -Seconds $wait
    }
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
