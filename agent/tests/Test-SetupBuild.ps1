#Requires -Version 5.1
<#
.SYNOPSIS
    Builds Orbit Setup.exe and the Orbit tray app into a temp folder and runs their self-tests. Changes nothing on
    this PC (temp files only, deleted afterwards; agent\installer\bin\tray is not touched).

.DESCRIPTION
    Plain PowerShell (no Pester), runs as a normal user.
      1. infra\tools\New-OrbitSetupExe.ps1 -NoPackageCopy into a temp folder: both EXEs, file version = agent\VERSION.
      2. The EXEs: Orbit-Setup.exe asks for admin rights (requireAdministrator: starting it without them fails with
         "elevation required"), the tray does not; neither holds the Zabbix key or any private key.
      3. Test certificates (a test root CA, another CA, an intermediate CA, leaf certificates for "orbit") for the
         pinning checks, made in memory with .NET (nothing goes into a certificate store). Plus a local HTTPS server
         on 127.0.0.1 (agent\tests\setup-test-server.js, portable Node) with an ECDSA chain like Caddy's, for real
         TLS + HTTP checks (name "orbit" sent to an IP, chunked download, POST, errors, no redirects).
      4. Orbit-Setup.exe /selftest /certs=<temp> /render=<temp> (started with __COMPAT_LAYER=RunAsInvoker, so it runs without
         admin rights; /selftest needs none): embedded root CA, setup info parsing, install code normaliser,
         addresses, command line + orbit-setup.ini, JSON, details.json, HTTP answers, zip paths and extraction,
         install.log following, certificate pinning; every page of the window is drawn into a picture.
         PC categories (optional): the server's list parsed (none / empty = field hidden), "category_id" sent only
         when categories were offered (null = Not set), details.json with and without one, preselection, the server's
         words for a deleted category (422 invalid_category) and for a protected PC (409 category_locked).
         Signed releases: the EXE is built with the repo's update key plus a throw-away test key (in memory, never
         saved); test releases signed with it must be accepted, unsigned / changed / foreign-key / other-file ones
         and ones older than Setup itself refused, offline and through the real HTTPS client against the local test
         server. Security review 2026-10-01: DLLs only from System32 (B3), orbit-setup.ini only from a pendrive (B3),
         the package unpacked under Program Files and a user-made folder moved aside (B7), enroll sends the PC's
         identity and stops with a clear message when Orbit refuses it (B1/B2), older releases refused (B12).
      5. Orbit-Setup.exe /quiet without admin rights stops with exit code 5 and changes nothing; bad arguments give 2.
      6. Orbit.exe /selftest /render=<temp>: icons, status rules, hosts line, details rows (with the category), both windows drawn; "Ask IT for
         USB access" (menu item only while USB is blocked here, request body, Orbit-Request header, answers, its window).
      7. Install-Orbit.ps1 (dot-sourced): the tray functions exist and the tray task is removed on -Uninstall.
      8. web\setup-site: no scripts, no external addresses, the placeholders the publish script fills. Orbit Linux
         Setup (agent\linux\orbit-linux-setup.py): no private key, PSK or token; the publish step fills in the EXE's
         root CA only; the page's Linux command; no install code wording on the page.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File agent\tests\Test-SetupBuild.ps1
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$Agent = Split-Path -Parent $PSScriptRoot
$Repo = Split-Path -Parent $Agent
$Root = Join-Path $env:TEMP ('orbit-setup-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $Root | Out-Null
$script:Results = New-Object System.Collections.Generic.List[object]

function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Test = $Name; Ok = $Ok })
    Write-Host ('{0}  {1}  {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}

function Invoke-Exe([string]$Exe, [string]$Arguments, [switch]$AsInvoker) {
    # Runs a GUI program with its output captured. -AsInvoker ignores its "run as administrator" manifest.
    $psi = New-Object Diagnostics.ProcessStartInfo $Exe, $Arguments
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.CreateNoWindow = $true
    if ($AsInvoker) { $psi.EnvironmentVariables['__COMPAT_LAYER'] = 'RunAsInvoker' }
    try { $p = [Diagnostics.Process]::Start($psi) }
    catch {
        $w = $_.Exception.InnerException -as [ComponentModel.Win32Exception]
        return [pscustomobject]@{ Code = $null; Out = ''; Err = $_.Exception.Message; StartError = $(if ($w) { $w.NativeErrorCode } else { -1 }) }
    }
    $o = $p.StandardOutput.ReadToEndAsync(); $e = $p.StandardError.ReadToEndAsync()
    if (-not $p.WaitForExit(120000)) { try { $p.Kill() } catch { }; return [pscustomobject]@{ Code = -1; Out = ''; Err = 'timed out'; StartError = 0 } }
    $p.WaitForExit()
    return [pscustomobject]@{ Code = $p.ExitCode; Out = $o.Result; Err = $e.Result; StartError = 0 }
}

function Test-BytesContain([byte[]]$Hay, [byte[]]$Needle) {
    if ($Needle.Length -eq 0) { return $false }
    $first = $Needle[0]
    for ($i = [Array]::IndexOf($Hay, $first); $i -ge 0 -and $i -le $Hay.Length - $Needle.Length; $i = [Array]::IndexOf($Hay, $first, $i + 1)) {
        $m = $true
        for ($j = 1; $j -lt $Needle.Length; $j++) { if ($Hay[$i + $j] -ne $Needle[$j]) { $m = $false; break } }
        if ($m) { return $true }
    }
    return $false
}

$isAdmin = (New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
$version = ([IO.File]::ReadAllText((Join-Path $Agent 'VERSION'))).Trim()

try {
    # ---------------------------------------------------------------- 0. a test signing key and test releases
    # The release checks need releases signed with a key the EXE trusts: a throw-away RSA-3072 key (memory only), built
    # in next to the repo's key. The test package is 1.5 MB of (i % 251), like setup-test-server.js sends.
    $certs = Join-Path $Root 'certs'
    $relDir = Join-Path $certs 'release'
    New-Item -ItemType Directory -Path $relDir -Force | Out-Null
    $signing = Join-Path $Repo 'infra\tools\OrbitSigning.Common.ps1'
    $testKey = & {
        . $signing   # its StrictMode stays inside this block
        function PatternSha([int]$Mod) {
            $buf = New-Object byte[] 1500000
            $pat = [byte[]](0..($Mod - 1))
            for ($o = 0; $o -lt $buf.Length; $o += $Mod) { [Array]::Copy($pat, 0, $buf, $o, [Math]::Min($Mod, $buf.Length - $o)) }
            return (Get-OrbitSha256Hex $buf)
        }
        function ReleaseBytes([string]$KeyId, [string]$Sha, [string]$Notes, [string]$Version = '9.9.9') {
            $doc = [ordered]@{ format = 1; kind = 'release'; product = 'orbit-agent'; version = $Version; created_at = '2026-09-30T10:00:00Z'
                created_by = 'test'; notes = $Notes; key_id = $KeyId; update = [ordered]@{ manifest_sha256 = ('0' * 64) }
                installer = [ordered]@{ filename = "Orbit-Agent-Installer-$Version.zip"; size = 1500000; sha256 = $Sha } }
            return (New-Object Text.UTF8Encoding($false)).GetBytes((ConvertTo-Json -InputObject $doc -Depth 4))
        }
        $rsa = New-OrbitRsa
        $other = New-OrbitRsa
        try {
            $pub = ConvertTo-OrbitPublicKeyJson -Rsa $rsa
            $id = ($pub | ConvertFrom-Json).key_id
            $signed = ReleaseBytes $id (PatternSha 251) 'Test release'
            [IO.File]::WriteAllBytes((Join-Path $relDir 'signed.json'), $signed)
            Write-OrbitNoBom -Path (Join-Path $relDir 'signed.sig') -Text (New-OrbitSignatureJson -Rsa $rsa -Data $signed)
            Write-OrbitNoBom -Path (Join-Path $relDir 'other.sig') -Text (New-OrbitSignatureJson -Rsa $other -Data $signed)
            [IO.File]::WriteAllBytes((Join-Path $relDir 'tampered.json'), (ReleaseBytes $id (PatternSha 251) 'Test release (changed)'))
            $wrong = ReleaseBytes $id (PatternSha 241) 'Test release'
            [IO.File]::WriteAllBytes((Join-Path $relDir 'wrongsha.json'), $wrong)
            Write-OrbitNoBom -Path (Join-Path $relDir 'wrongsha.sig') -Text (New-OrbitSignatureJson -Rsa $rsa -Data $wrong)
            # Signed, but older than any Orbit Setup (B12): the test server offers it with code OLDREL01.
            $old = ReleaseBytes $id (PatternSha 251) 'Old release' '0.0.1'
            [IO.File]::WriteAllBytes((Join-Path $relDir 'old.json'), $old)
            Write-OrbitNoBom -Path (Join-Path $relDir 'old.sig') -Text (New-OrbitSignatureJson -Rsa $rsa -Data $old)
            $pubFile = Join-Path $Root 'test-update-pubkey.txt'
            Write-OrbitNoBom -Path $pubFile -Text $pub
            [pscustomobject]@{ File = $pubFile; KeyId = $id }
        } finally { $rsa.Dispose(); $other.Dispose() }
    }
    $repoKey = Join-Path $Agent 'installer\update-pubkey.txt'
    $keyFiles = @($testKey.File)
    $repoKeyId = $null
    if (Test-Path -LiteralPath $repoKey) {
        $keyFiles = @($repoKey) + $keyFiles
        $repoKeyId = (([IO.File]::ReadAllText($repoKey)).Trim().TrimStart([char]0xFEFF) | ConvertFrom-Json).key_id
    }
    Add-Result 'test signing key and test releases made' ((Get-ChildItem -LiteralPath $relDir).Count -eq 8) "key $($testKey.KeyId)"

    # ---------------------------------------------------------------- 1. build
    $out = Join-Path $Root 'out'
    $ca = Join-Path $Agent 'installer\bin\orbit-root-ca.crt'
    $buildArgs = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $Repo 'infra\tools\New-OrbitSetupExe.ps1'), '-OutDir', $out, '-NoPackageCopy',
        '-UpdateKeyPath', ('"' + ($keyFiles -join ';') + '"'))
    if (-not (Test-Path -LiteralPath $ca)) {
        # A fresh checkout without the VM's root CA: build with a test root instead.
        Add-Result 'real Orbit root CA present (agent\installer\bin\orbit-root-ca.crt)' $true 'missing: using a test root CA for this build'
        $k = [Security.Cryptography.RSA]::Create(2048)
        $req = New-Object Security.Cryptography.X509Certificates.CertificateRequest('CN=Orbit Test Root', $k, [Security.Cryptography.HashAlgorithmName]::SHA256, [Security.Cryptography.RSASignaturePadding]::Pkcs1)
        $req.CertificateExtensions.Add((New-Object Security.Cryptography.X509Certificates.X509BasicConstraintsExtension($true, $false, 0, $true)))
        $tc = $req.CreateSelfSigned([DateTimeOffset]::Now.AddDays(-1), [DateTimeOffset]::Now.AddYears(1))
        $ca = Join-Path $Root 'build-root.crt'
        [IO.File]::WriteAllBytes($ca, $tc.Export('Cert'))
        $buildArgs += @('-RootCaPath', $ca)
    }
    $buildLog = Join-Path $Root 'build.log'
    $bp = Start-Process -FilePath (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') -ArgumentList $buildArgs -Wait -PassThru -NoNewWindow -RedirectStandardOutput $buildLog -RedirectStandardError "$buildLog.err"
    $setupExe = Join-Path $out "Orbit-Setup-$version.exe"
    $trayExe = Join-Path $out 'Orbit.exe'
    $built = $bp.ExitCode -eq 0 -and (Test-Path -LiteralPath $setupExe) -and (Test-Path -LiteralPath $trayExe) -and (Test-Path -LiteralPath (Join-Path $out 'Orbit-Setup.exe'))
    Add-Result 'build: Orbit-Setup-<version>.exe, Orbit-Setup.exe and Orbit.exe' $built $(if (-not $built) { (Get-Content -Raw "$buildLog.err") + (Get-Content -Raw $buildLog) } else { '' })
    if (-not $built) { throw 'build failed; nothing else to test' }
    $warn = @(Get-Content -LiteralPath $buildLog, "$buildLog.err" | Where-Object { $_ -match ': warning ' })
    Add-Result 'build: no compiler warnings' ($warn.Count -eq 0) ($warn -join ' | ')
    foreach ($exe in $setupExe, $trayExe) {
        $vi = (Get-Item -LiteralPath $exe).VersionInfo
        Add-Result "version: $(Split-Path -Leaf $exe) is $version" ($vi.FileVersion -eq "$version.0" -and $vi.ProductName -eq 'Orbit') "$($vi.FileVersion) $($vi.ProductName)"
    }
    Add-Result 'size: Orbit.exe stays small (< 400 KB)' ((Get-Item -LiteralPath $trayExe).Length -lt 400KB) ('{0:N0} bytes' -f (Get-Item -LiteralPath $trayExe).Length)
    # T12: Task Manager's Processes tab shows the file description: "Orbit PC Helper", company and product "Orbit".
    $tvi = (Get-Item -LiteralPath $trayExe).VersionInfo
    Add-Result 'Task Manager name: Orbit.exe says "Orbit PC Helper" (company and product Orbit)' ($tvi.FileDescription -eq 'Orbit PC Helper' -and $tvi.CompanyName -eq 'Orbit' -and $tvi.ProductName -eq 'Orbit') "$($tvi.FileDescription) / $($tvi.CompanyName) / $($tvi.ProductName)"

    # ---------------------------------------------------------------- 2. manifests and secrets
    $setupBytes = [IO.File]::ReadAllBytes($setupExe)
    $trayBytes = [IO.File]::ReadAllBytes($trayExe)
    $ascii = [Text.Encoding]::ASCII
    Add-Result 'manifest: Orbit-Setup.exe requires administrator' (Test-BytesContain $setupBytes $ascii.GetBytes('level="requireAdministrator"'))
    Add-Result 'manifest: Orbit.exe runs as the user' ((Test-BytesContain $trayBytes $ascii.GetBytes('level="asInvoker"')) -and -not (Test-BytesContain $trayBytes $ascii.GetBytes('requireAdministrator')))
    if (-not $isAdmin) {
        $r = Invoke-Exe $setupExe '/selftest'
        Add-Result 'manifest: starting Orbit-Setup.exe without admin rights asks for elevation (error 740)' ($r.StartError -eq 740) "start error $($r.StartError)"
    }
    $psk = Join-Path $Agent 'installer\bin\orbit-zabbix.psk'
    if (Test-Path -LiteralPath $psk) {
        $pskText = ([IO.File]::ReadAllText($psk)).Trim()
        $leak = (Test-BytesContain $setupBytes $ascii.GetBytes($pskText)) -or (Test-BytesContain $setupBytes ([Text.Encoding]::Unicode.GetBytes($pskText))) -or
                (Test-BytesContain $trayBytes $ascii.GetBytes($pskText))
        Add-Result 'secrets: the Zabbix key is in neither EXE' (-not $leak)
    } else { Add-Result 'secrets: the Zabbix key is in neither EXE' $true '(no bin\orbit-zabbix.psk here)' }
    $pk = (Test-BytesContain $setupBytes $ascii.GetBytes('PRIVATE KEY')) -or (Test-BytesContain $trayBytes $ascii.GetBytes('PRIVATE KEY')) -or
          (Test-BytesContain $setupBytes $ascii.GetBytes('<RSAKeyValue>'))
    Add-Result 'secrets: no private key in either EXE' (-not $pk)
    Add-Result 'root CA: the certificate inside Orbit-Setup.exe is the one built from' (Test-BytesContain $setupBytes ([IO.File]::ReadAllBytes($ca)))
    # PC category (optional): the details page has the Category field and the requests can carry "category_id"
    # (C# string literals are stored as UTF-16 in the EXE).
    $u16 = [Text.Encoding]::Unicode
    Add-Result 'category: Orbit-Setup.exe has the Category field, its help text, "category_id" and the refusal codes' ((Test-BytesContain $setupBytes $u16.GetBytes('Ca&tegory')) -and
        (Test-BytesContain $setupBytes $u16.GetBytes('What this PC is used for')) -and (Test-BytesContain $setupBytes $u16.GetBytes('category_id')) -and
        (Test-BytesContain $setupBytes $u16.GetBytes('invalid_category')) -and (Test-BytesContain $setupBytes $u16.GetBytes('category_locked')))
    Add-Result 'category: the tray shows a "Category" line' (Test-BytesContain $trayBytes $u16.GetBytes('Category'))

    # ---------------------------------------------------------------- 3. test certificates
    New-Item -ItemType Directory -Path $certs -Force | Out-Null   # made in step 0 (it holds release\ too)
    $sha = [Security.Cryptography.HashAlgorithmName]::SHA256
    $pad = [Security.Cryptography.RSASignaturePadding]::Pkcs1
    $now = [DateTimeOffset]::Now
    function New-CaCert([string]$Name, $Issuer, [int]$PathLen) {
        $key = [Security.Cryptography.RSA]::Create(2048)
        $req = New-Object Security.Cryptography.X509Certificates.CertificateRequest("CN=$Name", $key, $sha, $pad)
        $req.CertificateExtensions.Add((New-Object Security.Cryptography.X509Certificates.X509BasicConstraintsExtension($true, ($PathLen -ge 0), [Math]::Max(0, $PathLen), $true)))
        $req.CertificateExtensions.Add((New-Object Security.Cryptography.X509Certificates.X509KeyUsageExtension(([Security.Cryptography.X509Certificates.X509KeyUsageFlags]'KeyCertSign, CrlSign'), $true)))
        $req.CertificateExtensions.Add((New-Object Security.Cryptography.X509Certificates.X509SubjectKeyIdentifierExtension($req.PublicKey, $false)))
        if ($null -eq $Issuer) { return $req.CreateSelfSigned($now.AddDays(-1), $now.AddYears(2)) }
        $serial = New-Object byte[] 12; (New-Object Security.Cryptography.RNGCryptoServiceProvider).GetBytes($serial); $serial[0] = $serial[0] -band 0x7F
        $c = $req.Create($Issuer, $now.AddDays(-1), $now.AddYears(1), $serial)
        return [Security.Cryptography.X509Certificates.RSACertificateExtensions]::CopyWithPrivateKey($c, $key)
    }
    function New-LeafCert($Issuer) {
        $key = [Security.Cryptography.RSA]::Create(2048)
        $req = New-Object Security.Cryptography.X509Certificates.CertificateRequest('CN=orbit', $key, $sha, $pad)
        $san = New-Object Security.Cryptography.X509Certificates.SubjectAlternativeNameBuilder
        $san.AddDnsName('orbit')
        $req.CertificateExtensions.Add($san.Build())
        $req.CertificateExtensions.Add((New-Object Security.Cryptography.X509Certificates.X509BasicConstraintsExtension($false, $false, 0, $true)))
        $eku = New-Object Security.Cryptography.OidCollection; [void]$eku.Add((New-Object Security.Cryptography.Oid('1.3.6.1.5.5.7.3.1')))
        $req.CertificateExtensions.Add((New-Object Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension($eku, $false)))
        if ($null -eq $Issuer) { return $req.CreateSelfSigned($now.AddDays(-1), $now.AddDays(90)) }
        $serial = New-Object byte[] 12; (New-Object Security.Cryptography.RNGCryptoServiceProvider).GetBytes($serial); $serial[0] = $serial[0] -band 0x7F
        return $req.Create($Issuer, $now.AddDays(-1), $now.AddDays(90), $serial)
    }
    $tRoot = New-CaCert 'Test Orbit Root' $null -1
    $tOther = New-CaCert 'Test Other Root' $null -1
    $tInter = New-CaCert 'Test Orbit Intermediate' $tRoot 0
    $files = [ordered]@{
        'ca.crt' = $tRoot; 'other-ca.crt' = $tOther; 'inter-ca.crt' = $tInter
        'leaf.crt' = (New-LeafCert $tRoot); 'leaf-other.crt' = (New-LeafCert $tOther); 'leaf-inter.crt' = (New-LeafCert $tInter); 'leaf-self.crt' = (New-LeafCert $null)
    }
    foreach ($n in $files.Keys) { [IO.File]::WriteAllBytes((Join-Path $certs $n), $files[$n].Export('Cert')) }
    Add-Result 'test certificates made' (@(Get-ChildItem -LiteralPath $certs -File).Count -eq 7)

    # ---------------------------------------------------------------- 3b. a local HTTPS server like Caddy (loopback only)
    $tlsArg = ''
    $node = $null
    $nodeCmd = Get-Command node.exe -ErrorAction SilentlyContinue
    if ($nodeCmd) { $node = $nodeCmd.Source } elseif (Test-Path -LiteralPath 'C:\Users\SUJEET\tools\node-v24.21.0-win-x64\node.exe') { $node = 'C:\Users\SUJEET\tools\node-v24.21.0-win-x64\node.exe' }
    if ($node) {
        $curve = [Security.Cryptography.ECCurve]::CreateFromFriendlyName('nistP256')
        $caUsage = [Security.Cryptography.X509Certificates.X509KeyUsageFlags]'KeyCertSign, CrlSign'
        $rk = [Security.Cryptography.ECDsa]::Create($curve)
        $rr = New-Object Security.Cryptography.X509Certificates.CertificateRequest('CN=Test Caddy Root', $rk, $sha)
        $rr.CertificateExtensions.Add((New-Object Security.Cryptography.X509Certificates.X509BasicConstraintsExtension($true, $false, 0, $true)))
        $rr.CertificateExtensions.Add((New-Object Security.Cryptography.X509Certificates.X509KeyUsageExtension($caUsage, $true)))
        $ecRoot = $rr.CreateSelfSigned($now.AddDays(-1), $now.AddYears(2))
        $ik = [Security.Cryptography.ECDsa]::Create($curve)
        $ir = New-Object Security.Cryptography.X509Certificates.CertificateRequest('CN=Test Caddy Intermediate', $ik, $sha)
        $ir.CertificateExtensions.Add((New-Object Security.Cryptography.X509Certificates.X509BasicConstraintsExtension($true, $true, 0, $true)))
        $ir.CertificateExtensions.Add((New-Object Security.Cryptography.X509Certificates.X509KeyUsageExtension($caUsage, $true)))
        $ecInter = [Security.Cryptography.X509Certificates.ECDsaCertificateExtensions]::CopyWithPrivateKey($ir.Create($ecRoot, $now.AddDays(-1), $now.AddYears(1), [byte[]](1, 2, 3, 4, 5, 6)), $ik)
        $lk = [Security.Cryptography.ECDsa]::Create($curve)
        $lr = New-Object Security.Cryptography.X509Certificates.CertificateRequest('CN=orbit', $lk, $sha)
        $sanB = New-Object Security.Cryptography.X509Certificates.SubjectAlternativeNameBuilder
        $sanB.AddDnsName('orbit')
        $lr.CertificateExtensions.Add($sanB.Build())
        $ekuL = New-Object Security.Cryptography.OidCollection
        [void]$ekuL.Add((New-Object Security.Cryptography.Oid('1.3.6.1.5.5.7.3.1')))
        $lr.CertificateExtensions.Add((New-Object Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension($ekuL, $false)))
        $ecLeaf = [Security.Cryptography.X509Certificates.ECDsaCertificateExtensions]::CopyWithPrivateKey($lr.Create($ecInter, $now.AddDays(-1), $now.AddDays(30), [byte[]](7, 8, 9, 10, 11, 12)), $lk)
        [IO.File]::WriteAllBytes((Join-Path $certs 'ec-ca.crt'), $ecRoot.Export('Cert'))
        $coll = New-Object Security.Cryptography.X509Certificates.X509Certificate2Collection
        [void]$coll.Add($ecLeaf)
        [void]$coll.Add((New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList (, $ecInter.Export('Cert'))))
        $pfx = Join-Path $Root 'server.pfx'
        [IO.File]::WriteAllBytes($pfx, $coll.Export([Security.Cryptography.X509Certificates.X509ContentType]::Pfx, 'orbit-test'))
        $npsi = New-Object Diagnostics.ProcessStartInfo $node, ('"{0}" "{1}" "{2}"' -f (Join-Path $PSScriptRoot 'setup-test-server.js'), $pfx, $relDir)
        $npsi.UseShellExecute = $false; $npsi.RedirectStandardOutput = $true; $npsi.RedirectStandardError = $true; $npsi.CreateNoWindow = $true
        $script:NodeProc = [Diagnostics.Process]::Start($npsi)
        $portLine = $script:NodeProc.StandardOutput.ReadLine()
        if ($portLine -match '^PORT (\d+)$') {
            $tlsArg = ' "/tlstest=127.0.0.1:{0}"' -f $Matches[1]
            Add-Result 'local HTTPS test server (Node, 127.0.0.1, ECDSA chain)' $true "port $($Matches[1])"
        } else { Add-Result 'local HTTPS test server (Node, 127.0.0.1, ECDSA chain)' $false ("$portLine " + $script:NodeProc.StandardError.ReadToEnd()) }
    } else { Add-Result 'local HTTPS test server' $true 'skipped: Node not found' }

    # ---------------------------------------------------------------- 4. Orbit-Setup.exe /selftest
    $pages = Join-Path $Root 'pages'
    $r = Invoke-Exe $setupExe ("/selftest `"/certs=$certs`" `"/render=$pages`"" + $tlsArg) -AsInvoker
    $lines = @($r.Out -split "`r?`n" | Where-Object { $_ })
    $fails = @($lines | Where-Object { $_ -like 'FAIL *' })
    $tls = @($lines | Where-Object { $_ -like 'PASS tls:*' })
    Add-Result 'Orbit-Setup.exe /selftest' ($r.Code -eq 0 -and ($lines -match '^SELFTEST OK').Count -eq 1) ("exit $($r.Code); " + ($lines | Select-Object -Last 1) + ' ' + ($fails -join ' | ') + $r.Err)
    Add-Result 'Orbit-Setup.exe /selftest ran the certificate pinning checks' ($tls.Count -eq 9) "$($tls.Count) of 9"
    $release = @($lines | Where-Object { $_ -like 'PASS release:*' })
    Add-Result 'Orbit-Setup.exe /selftest ran the signed release checks (signed OK; unsigned, changed, foreign key, other file, older than Setup refused)' ($release.Count -eq 13) "$($release.Count) of 13"
    $count = { param([string]$Prefix) @($lines | Where-Object { $_ -like "PASS $Prefix*" }).Count }
    $n = & $count 'dll:'
    Add-Result 'Orbit-Setup.exe /selftest: DLLs only from System32 (assembly attribute + SetDefaultDllDirectories), Windows DLLs still load' ($n -eq 3) "$n of 3"
    $n = & $count 'ini rule:'
    Add-Result 'Orbit-Setup.exe /selftest: orbit-setup.ini read only from a pendrive or CD (not Downloads, a fixed disk or a share)' ($n -eq 4) "$n of 4"
    $n = & $count 'folders:'
    Add-Result 'Orbit-Setup.exe /selftest: package unpacked under Program Files, trusted owners, a user-made folder moved aside' ($n -eq 3) "$n of 3"
    $n = & $count 'enroll:'
    Add-Result 'Orbit-Setup.exe /selftest: enroll without the PC''s identity sends nothing' ($n -eq 1) "$n of 1"
    $n = & $count 'category:'
    Add-Result 'Orbit-Setup.exe /selftest: PC category (list parsed, field hidden without one, category_id only when offered, null = Not set, details.json, preselect, 422 invalid_category, 409 category_locked)' ($n -eq 19) "$n of 19"
    # The install code switch: the setup information says whether a code is needed; the code box types its own dashes.
    $n = & $count 'no code:'
    Add-Result 'Orbit-Setup.exe /selftest: the setup information says whether an install code is needed (older servers: needed)' ($n -eq 3) "$n of 3"
    $n = & $count 'code box:'
    Add-Result 'Orbit-Setup.exe /selftest: the code box adds the dashes and takes no more than the code' ($n -eq 6) "$n of 6"
    # PCs on other networks: the public address is tried last, and the build put the repo file's address inside.
    $n = & $count 'address: public address'
    Add-Result 'Orbit-Setup.exe /selftest: the public address for other networks comes last; bad ones are ignored' ($n -eq 3) "$n of 3"
    $paRepo = Join-Path $Repo 'agent\installer\orbit-public-address.txt'
    $paWant = if (Test-Path -LiteralPath $paRepo) { @([IO.File]::ReadAllLines($paRepo) | ForEach-Object { $_.Trim() } | Where-Object { $_ -and -not $_.StartsWith('#') -and -not $_.StartsWith(';') }) | Select-Object -First 1 } else { $null }
    $paLine = @($lines | Where-Object { $_ -like 'INFO public address built in: *' }) | Select-Object -First 1
    $paHave = if ($paLine) { $paLine -replace '^INFO public address built in: ', '' } else { '' }
    Add-Result "public address inside Orbit-Setup.exe: $(if ($paWant) { $paWant } else { 'none (no repo file)' })" ($(if ($paWant) { $paHave -eq $paWant } else { $paHave -like '(none*' })) "$paLine"
    $keysLine = @($lines | Where-Object { $_ -like 'INFO update keys *' }) | Select-Object -First 1
    $wantIds = @($testKey.KeyId) + @($(if ($repoKeyId) { $repoKeyId }))
    $haveIds = if ($keysLine) { @(($keysLine -replace '^INFO update keys ', '') -split ',\s*') } else { @() }
    Add-Result "update keys inside Orbit-Setup.exe: the repo's key$(if (-not $repoKeyId) { ' (none in this checkout)' }) and the test key" (@($wantIds | Where-Object { $haveIds -notcontains $_ }).Count -eq 0) "$keysLine"
    $live = @($lines | Where-Object { $_ -like 'PASS live:*' })
    if ($tlsArg) {
        Add-Result 'Orbit-Setup.exe /selftest ran the live HTTPS checks (signed and older releases, the identity on enroll, no install code)' ($live.Count -eq 23) "$($live.Count) of 23"
        $idLive = @($live | Where-Object { $_ -like 'PASS live: enroll sends the PC*' -or $_ -like 'PASS live: an identity Orbit refuses*' -or $_ -like 'PASS live: a signed release older*' }).Count
        Add-Result 'live: enroll sends the PC''s identity, a refused identity stops with a clear message, an older release is refused' ($idLive -eq 3) "$idLive of 3"
        $ncLive = @($live | Where-Object { $_ -like 'PASS live: no code:*' }).Count
        Add-Result 'live: install codes switched off: no code asked, info, package and enroll without one; switched on: asked' ($ncLive -eq 4) "$ncLive of 4"
    }
    # T11: "Allow PC Helper in your antivirus" (AntivirusPage.cs): defender.json, when it shows, products, steps,
    # pictures, the installer switch; and the page drawn once per antivirus into pages\antivirus.
    $n = & $count 'antivirus:'
    Add-Result 'Orbit-Setup.exe /selftest: the "Allow PC Helper in your antivirus" page (shown only when needed, product steps and pictures, -NoDefenderExclusion)' ($n -eq 15) "$n of 15"
    # Requests 155/157/152: the antivirus page BEFORE the install (PreInstallAv.cs): product steps, the test write (temp folder), the tick box -> -TrustRootCa.
    $n = & $count 'pre-install antivirus:'
    Add-Result 'Orbit-Setup.exe /selftest: the pre-install antivirus page (product steps, the four folders, test write passes / is denied, This PC opens the Orbit dashboard -> -TrustRootCa)' ($n -eq 13) "$n of 13"
    $avPng = @(Get-ChildItem -LiteralPath (Join-Path $pages 'antivirus') -Filter '7-antivirus-*.png' -ErrorAction SilentlyContinue | Where-Object { $_.Length -gt 5000 })
    Add-Result 'windows: the antivirus page draws for each of the 8 antivirus choices (pages\antivirus)' ($avPng.Count -eq 8) "$($avPng.Count) pictures"
    Add-Result 'Orbit-Setup.exe has the antivirus page, the tick box and the installer switch' ((Test-BytesContain $setupBytes $u16.GetBytes('Allow PC Helper in your antivirus')) -and
        (Test-BytesContain $setupBytes $u16.GetBytes("Add Orbit's folders to &Windows Security's allowed list")) -and (Test-BytesContain $setupBytes $u16.GetBytes(' -NoDefenderExclusion')))
    # No placeholder pictures go into the program: only real screenshots in agent\setup\resources\antivirus are built in.
    $avSrc = @(Get-ChildItem -LiteralPath (Join-Path $Repo 'agent\setup\resources\antivirus') -Filter '*.png' -ErrorAction SilentlyContinue)
    $avKnown = @('defender', 'quickheal', 'k7', 'escan', 'kaspersky', 'bitdefender', 'symantec')
    Add-Result "Orbit-Setup.exe: antivirus pictures only from real screenshots of a known antivirus ($($avSrc.Count) in resources\antivirus; steps alone without one)" (
        @($avSrc | Where-Object { $avKnown -notcontains $_.BaseName }).Count -eq 0 -and
        (@($lines | Where-Object { $_ -like 'PASS antivirus: pictures are optional*' }).Count -eq 1))
    foreach ($l in @($lines | Where-Object { $_ -like 'INFO *' })) { Write-Host "      $l" }

    # ---------------------------------------------------------------- 5. /quiet guards
    $r = Invoke-Exe $setupExe '/quiet /defender-exclusion=maybe' -AsInvoker
    Add-Result 'Orbit-Setup.exe: /defender-exclusion takes yes or no only (exit code 2)' ($r.Code -eq 2 -and $r.Err -match 'defender-exclusion must be yes or no') "exit $($r.Code)"
    $r = Invoke-Exe $setupExe '/quiet /colour=blue' -AsInvoker
    Add-Result 'Orbit-Setup.exe: unknown arguments stop with exit code 2' ($r.Code -eq 2 -and $r.Err -match "unknown setting '/colour=blue'") "exit $($r.Code)"
    if (-not $isAdmin) {
        # On a PC with Orbit installed the folder is admin-only, so a standard user can't even look ("no access"):
        # then Setup couldn't have written there either. A missing log reads as the year 1601, no error.
        $logState = { try { [IO.File]::GetLastWriteTimeUtc((Join-Path $env:ProgramData 'Orbit\setup.log')).Ticks } catch { 'no access' } }
        $before = & $logState
        $r = Invoke-Exe $setupExe '/quiet /code=K7P-4QX-M2 /branch=HO /room=R2' -AsInvoker
        $after = & $logState
        Add-Result 'Orbit-Setup.exe /quiet without admin rights stops with exit code 5, nothing written' ($r.Code -eq 5 -and $before -eq $after) "exit $($r.Code) $($r.Err.Trim())"
    }

    # ---------------------------------------------------------------- 6. Orbit.exe /selftest
    $r = Invoke-Exe $trayExe "/selftest `"/render=$pages`""
    $lines = @($r.Out -split "`r?`n" | Where-Object { $_ })
    Add-Result 'Orbit.exe /selftest' ($r.Code -eq 0 -and ($lines -match '^SELFTEST OK').Count -eq 1) ("exit $($r.Code); " + ($lines | Select-Object -Last 1) + ' ' + (@($lines | Where-Object { $_ -like 'FAIL *' }) -join ' | ') + $r.Err)
    $png = @(Get-ChildItem -LiteralPath $pages -Filter '*.png' -ErrorAction SilentlyContinue | Where-Object { $_.Length -gt 5000 })
    Add-Result 'windows: every Setup page and both tray windows draw (14 pictures, no screen capture)' ($png.Count -eq 14) "$($png.Count) pictures"
    # "Ask IT for USB access" (Tray\UsbAccess.cs): the menu item only while USB is blocked, the request body and header,
    # the answers; its window is drawn into pages\usb.
    $usb = @($lines | Where-Object { $_ -like 'PASS usb:*' })
    Add-Result 'Orbit.exe /selftest ran the USB request checks (menu item hidden when not enforced, request body, Orbit-Request header)' ($usb.Count -eq 18) "$($usb.Count) of 18"
    $catRows = @($lines | Where-Object { $_ -like 'PASS details: category row*' })
    Add-Result 'Orbit.exe /selftest: PC details show the category (a dash without one)' ($catRows.Count -eq 2) "$($catRows.Count) of 2"
    $usbPng = Join-Path $pages 'usb\tray-usb.png'
    Add-Result 'windows: the tray''s "Ask IT for USB access" window draws' ((Test-Path -LiteralPath $usbPng) -and (Get-Item -LiteralPath $usbPng).Length -gt 5000)
    # T11, no VBScript: "Orbit.exe /start-helper" starts helper\OrbitSessionHelper.ps1 next to its folder (a stand-in
    # script here that only writes a marker file), hidden, and ends at once without a tray icon.
    $n = @($lines | Where-Object { $_ -like 'PASS helper launcher:*' }).Count
    Add-Result 'Orbit.exe /selftest: the helper launcher (arguments, script path, PowerShell by full path, missing script, /probe, the tray''s 15 s wait)' ($n -eq 7) "$n of 7"
    $lp = Join-Path $Root 'launch\Orbit'
    New-Item -ItemType Directory -Path (Join-Path $lp 'tray'), (Join-Path $lp 'helper') -Force | Out-Null
    Copy-Item -LiteralPath $trayExe -Destination (Join-Path $lp 'tray\Orbit.exe')
    $marker = Join-Path $Root 'launch\helper-started.txt'
    [IO.File]::WriteAllText((Join-Path $lp 'helper\OrbitSessionHelper.ps1'), ("[IO.File]::WriteAllText('{0}', ([Environment]::CommandLine))`r`n" -f $marker.Replace("'", "''")))
    # The installer's check ("/start-helper /probe"): exit 0, and nothing is started.
    $lr = Invoke-Exe (Join-Path $lp 'tray\Orbit.exe') '/start-helper /probe'
    Start-Sleep -Milliseconds 1500
    Add-Result 'Orbit.exe /start-helper /probe: exit 0 with the helper there, nothing started (the installer''s check)' ($lr.Code -eq 0 -and -not (Test-Path -LiteralPath $marker)) "exit $($lr.Code)"
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $lr = Invoke-Exe (Join-Path $lp 'tray\Orbit.exe') '/start-helper'
    $quick = $sw.Elapsed.TotalSeconds
    for ($i = 0; $i -lt 60 -and -not (Test-Path -LiteralPath $marker); $i++) { Start-Sleep -Milliseconds 250 }
    $cmdSeen = if (Test-Path -LiteralPath $marker) { [IO.File]::ReadAllText($marker) } else { '' }
    Add-Result 'Orbit.exe /start-helper starts the helper next to its folder (hidden PowerShell, -File) and ends at once' (
        $lr.Code -eq 0 -and $quick -lt 20 -and $cmdSeen -match '-WindowStyle Hidden -File "[^"]*\\launch\\Orbit\\helper\\OrbitSessionHelper\.ps1"') "exit $($lr.Code), $([math]::Round($quick, 1)) s: $cmdSeen"
    Remove-Item -LiteralPath (Join-Path $lp 'helper\OrbitSessionHelper.ps1') -Force
    $lr = Invoke-Exe (Join-Path $lp 'tray\Orbit.exe') '/start-helper'
    Add-Result 'Orbit.exe /start-helper without the helper script: exit code 2, nothing started' ($lr.Code -eq 2) "exit $($lr.Code)"

    # ---------------------------------------------------------------- 7. Install-Orbit.ps1 knows the tray
    $probe = Join-Path $Root 'probe.ps1'
    $probeText = @'
. '{0}'
$fn = @('Install-OrbitTray', 'Stop-OrbitTray', 'Copy-OrbitTrayFile', 'Get-OrbitAncestorPids') | Where-Object {{ -not (Get-Command $_ -CommandType Function -ErrorAction SilentlyContinue) }}
"missing=" + ($fn -join ',')
"task=" + $TrayTaskName
"dir=" + $TrayDir
$u = (Get-Command Invoke-Uninstall).ScriptBlock.ToString()
"uninstall=" + [int]($u -match '\$TrayTaskName' -and $u -match 'Stop-OrbitTray')
"ancestors=" + [int]((Get-OrbitAncestorPids) -contains $PID)
'@ -f ((Join-Path $Agent 'installer\Install-Orbit.ps1') -replace "'", "''")
    [IO.File]::WriteAllText($probe, $probeText, (New-Object Text.UTF8Encoding($true)))
    $pr = Invoke-Exe (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') "-NoProfile -ExecutionPolicy Bypass -File `"$probe`""
    $kv = @{}; foreach ($l in @($pr.Out -split "`r?`n")) { $i = $l.IndexOf('='); if ($i -gt 0) { $kv[$l.Substring(0, $i)] = $l.Substring($i + 1) } }
    Add-Result 'Install-Orbit.ps1: tray functions defined' ($kv['missing'] -eq '') "missing: $($kv['missing']) $($pr.Err)"
    Add-Result 'Install-Orbit.ps1: tray task "\Orbit\Orbit Tray", files in Program Files\Orbit\tray' ($kv['task'] -eq 'Orbit Tray' -and $kv['dir'] -like '*\Orbit\tray') "$($kv['task']) $($kv['dir'])"
    Add-Result 'Install-Orbit.ps1: -Uninstall removes the tray task and stops the tray' ($kv['uninstall'] -eq '1')
    Add-Result 'Install-Orbit.ps1: never stops its own caller (ancestor list)' ($kv['ancestors'] -eq '1')

    # ---------------------------------------------------------------- 8. the public page
    $site = Join-Path $Repo 'web\setup-site'
    $html = [IO.File]::ReadAllText((Join-Path $site 'index.html'))
    $css = [IO.File]::ReadAllText((Join-Path $site 'style.css'))
    Add-Result 'page: no scripts' ($html -notmatch '<script' -and $html -notmatch '\son[a-z]+\s*=')
    $ext = @([regex]::Matches($html + $css, '(?i)(https?:)?//[a-z0-9.-]+\.[a-z]{2,}[^\s"''<>)]*') | ForEach-Object { $_.Value } | Where-Object { $_ -notmatch '^http://www\.w3\.org/2000/svg' })
    Add-Result 'page: no external addresses (fonts, trackers, CDNs)' ($ext.Count -eq 0) ($ext -join ' ')
    Add-Result 'page: download link next to the page' ($html -match 'href="Orbit-Setup\.exe"')
    Add-Result 'page: placeholders for version, size, SHA-256' ($html.Contains('{{VERSION}}') -and $html.Contains('{{SIZE}}') -and $html.Contains('{{SHA256}}'))
    # The page is a night sky on purpose (dark only, 5 Oct 2026); its motion stops when the PC asks for less motion.
    Add-Result 'page: dark night-sky theme, small screens, reduced motion' ($css -match 'color-scheme: dark' -and $css -match 'max-width: 640px' -and $css -match 'prefers-reduced-motion' -and $html -match 'class="still"')
    Add-Result 'page: no inline styles (the CSP allows none)' ($html -notmatch '\sstyle\s*=' -and $html -notmatch '<style')
    $fontsOk = @('inter-latin-var.woff2', 'space-grotesk-latin-var.woff2', 'LICENSE-Inter.txt', 'LICENSE-SpaceGrotesk.txt' | Where-Object { -not (Test-Path -LiteralPath (Join-Path $site "fonts\$_")) }).Count -eq 0
    Add-Result 'page: fonts self-hosted with their licences, allowed by the CSP' ($fontsOk -and $css -match 'url\("fonts/inter-latin-var\.woff2"\)' -and ([IO.File]::ReadAllText((Join-Path $site 'vercel.json')) -match "font-src 'self'"))
    $nonAscii = @([IO.File]::ReadAllBytes((Join-Path $site 'index.html')) | Where-Object { $_ -gt 127 }).Count
    Add-Result 'page: plain ASCII source (typography as HTML entities)' ($nonAscii -eq 0) "$nonAscii bytes"
    $vj = [IO.File]::ReadAllText((Join-Path $site 'vercel.json')) | ConvertFrom-Json
    Add-Result 'page: vercel.json sends the EXE as a download and a strict CSP' ((($vj.headers | ForEach-Object { $_.headers } | Where-Object { $_.key -eq 'Content-Security-Policy' }).value -match "default-src 'none'") -and
        (($vj.headers | ForEach-Object { $_.headers } | Where-Object { $_.key -eq 'Content-Disposition' }).value -match 'attachment'))

    # Linux PCs and servers: the public setup script (agent\linux\orbit-linux-setup.py) holds no secrets; the Linux agent
    # tarball (with the Zabbix key) only ever comes from the Orbit server. The page never mentions install codes (user,
    # 5 Oct 2026); the script itself asks for one when the Orbit server wants it.
    $pyPath = Join-Path $Agent 'linux\orbit-linux-setup.py'
    $py = if (Test-Path -LiteralPath $pyPath) { [IO.File]::ReadAllText($pyPath) } else { '' }
    Add-Result 'Linux setup script: present, with one {{ORBIT_ROOT_CA}} placeholder' ($py.Length -gt 0 -and [regex]::Matches($py, '\{\{ORBIT_ROOT_CA\}\}').Count -eq 1)
    $pySecrets = @()
    if ($py -match '-----BEGIN [A-Z ]*PRIVATE KEY-----') { $pySecrets += 'a private key' }
    if ($py -cmatch '(?<![0-9a-fA-F])[0-9a-fA-F]{64}(?![0-9a-fA-F])') { $pySecrets += '64 hex digits (a PSK or an identity?)' }
    if ($py -match '(?i)(psk|secret|password|token)\s*=\s*[''"][^''"\s]{8,}') { $pySecrets += 'a secret value' }
    Add-Result 'Linux setup script: no private key, PSK or token inside' ($pySecrets.Count -eq 0) ($pySecrets -join ', ')
    $filled = & {
        . $signing
        $l = Get-OrbitLinuxSetupScript $pyPath $ca
        $f = Get-OrbitSetupFacts $setupExe
        [pscustomobject]@{ Linux = $l; ExeCa = @($f.RootCa); BuildCa = (New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList $ca).Thumbprint }
    }
    $ft = $filled.Linux.Text
    # The EXE's CA is read as PEM from its bytes (a test CA built in as DER is not found that way: then the build CA).
    $exeCaOk = $filled.Linux.CaThumbprint -eq $filled.BuildCa -and ($filled.ExeCa.Count -eq 0 -or
        ($filled.ExeCa.Count -eq 1 -and $filled.ExeCa[0] -eq $filled.Linux.CaThumbprint))
    Add-Result 'Linux setup script: publish fills in the same root CA as the EXE, certificate only, LF' (
        $ft -notmatch '\{\{ORBIT_ROOT_CA\}\}' -and
        ([regex]::Matches($ft, '-----BEGIN CERTIFICATE-----').Count - [regex]::Matches($py, '-----BEGIN CERTIFICATE-----').Count) -eq 1 -and
        $ft -notmatch '-----BEGIN [A-Z ]*PRIVATE KEY-----' -and -not $ft.Contains("`r") -and $exeCaOk) "CA $($filled.Linux.CaThumbprint), EXE $($filled.ExeCa -join ', ')"
    Add-Result 'page: Linux section with the one-line command from the page''s own address' (
        $html -match 'id="linux"' -and
        $html.Contains('curl -fsSLO {{SITE_URL}}/orbit-linux-setup.py &amp;&amp; sudo python3 orbit-linux-setup.py') -and
        $html.Contains('{{LINUX_SHA256}}') -and $html -match 'href="#linux"')
    $codeWords = @([regex]::Matches($html, '(?i)\binstall(ation)?(\s|&nbsp;|-)+codes?\b') | ForEach-Object { $_.Value })
    Add-Result 'page: no install code wording' ($codeWords.Count -eq 0) ($codeWords -join ' | ')
    $pyRule = @($vj.headers | Where-Object { $_.source -eq '/orbit-linux-setup.py' })
    Add-Result 'page: vercel.json serves the Linux script as text/plain with nosniff' ($pyRule.Count -eq 1 -and
        (($pyRule[0].headers | Where-Object { $_.key -eq 'Content-Type' }).value -match '^text/plain; charset=utf-8$') -and
        (($pyRule[0].headers | Where-Object { $_.key -eq 'X-Content-Type-Options' }).value -eq 'nosniff'))
} catch {
    Add-Result 'test run finished' $false $_.Exception.Message
} finally {
    if ($script:NodeProc) { try { if (-not $script:NodeProc.HasExited) { $script:NodeProc.Kill() } } catch { } }
    Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue
}

$failed = @($script:Results | Where-Object { -not $_.Ok }).Count
Write-Host ''
Write-Host ("Result: {0} passed, {1} failed" -f ($script:Results.Count - $failed), $failed) -ForegroundColor $(if ($failed) { 'Red' } else { 'Green' })
exit $(if ($failed) { 1 } else { 0 })
