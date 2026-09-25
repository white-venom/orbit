#Requires -Version 5.1
<#
.SYNOPSIS
    Static check for Orbit's PowerShell scripts: every parameter passed to a cmdlet must exist on that cmdlet.

.DESCRIPTION
    Parses each script (no code is run), finds every command call, and compares the -Parameter names
    against the real cmdlet on this machine. Catches mistakes like Set-LocalUser -UserMayNotChangePassword
    (that switch only exists on New-LocalUser) before an admin runs a script.
    Also flags literal -Description values on New-LocalUser/Set-LocalUser longer than Windows' 48-character limit,
    and parameter defaults that use $PSScriptRoot (empty under 'powershell.exe -File' in PS 5.1).
    Commands that aren't installed here (e.g. VBoxManage, functions defined in the script) are skipped.

.EXAMPLE
    .\infra\tools\Test-ScriptParameters.ps1
    .\infra\tools\Test-ScriptParameters.ps1 -Path .\agent\installer\Install-Orbit.ps1
#>
[CmdletBinding()]
param(
    [string[]]$Path
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if (-not $Path) {
    $Path = @(Get-ChildItem -Path (Join-Path $repo 'infra'), (Join-Path $repo 'agent') -Recurse -Filter '*.ps1' |
        Where-Object { $_.FullName -notmatch '\\\.venv\\' } | ForEach-Object { $_.FullName })
}

$common = [System.Management.Automation.PSCmdlet]::CommonParameters + [System.Management.Automation.PSCmdlet]::OptionalCommonParameters
$problems = New-Object System.Collections.Generic.List[object]
$checked = 0

foreach ($file in $Path) {
    $tokens = $null; $errors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile($file, [ref]$tokens, [ref]$errors)
    foreach ($e in $errors) {
        $problems.Add([pscustomobject]@{ File = (Split-Path $file -Leaf); Line = $e.Extent.StartLineNumber; Problem = "Parse error: $($e.Message)" })
    }
    # PS 5.1 leaves $PSScriptRoot/$PSCommandPath empty in param() defaults under 'powershell.exe -File'.
    $params = $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.ParameterAst] -and $n.DefaultValue }, $true)
    foreach ($pa in $params) {
        if ($pa.DefaultValue.Extent.Text -match '\$PSScriptRoot|\$PSCommandPath') {
            $problems.Add([pscustomobject]@{ File = (Split-Path $file -Leaf); Line = $pa.Extent.StartLineNumber; Problem = "Parameter default uses `$PSScriptRoot/`$PSCommandPath (empty under PS 5.1 -File); set it after param()" })
        }
    }
    $calls = $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.CommandAst] }, $true)
    foreach ($call in $calls) {
        $name = $call.GetCommandName()
        if (-not $name) { continue }
        $cmd = Get-Command -Name $name -CommandType Cmdlet, Function -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $cmd -or $cmd.CommandType -eq 'Function' -and -not $cmd.Module) { continue }  # script-local function or unknown exe
        $valid = @($cmd.Parameters.Keys) + @($cmd.Parameters.Values | ForEach-Object { $_.Aliases })
        $elements = $call.CommandElements
        for ($i = 1; $i -lt $elements.Count; $i++) {
            $el = $elements[$i]
            if ($el -isnot [System.Management.Automation.Language.CommandParameterAst]) { continue }
            $checked++
            $p = $el.ParameterName
            if ($common -contains $p) { continue }
            # PowerShell accepts any unambiguous prefix of a parameter name.
            $matches = @($valid | Where-Object { $_ -like "$p*" })
            if ($matches.Count -eq 0) {
                $problems.Add([pscustomobject]@{ File = (Split-Path $file -Leaf); Line = $el.Extent.StartLineNumber; Problem = "$name has no parameter -$p" })
            }
            if ($name -in 'New-LocalUser', 'Set-LocalUser' -and $p -eq 'Description' -and ($i + 1) -lt $elements.Count) {
                $v = $elements[$i + 1]
                if ($v -is [System.Management.Automation.Language.StringConstantExpressionAst] -and $v.Value.Length -gt 48) {
                    $problems.Add([pscustomobject]@{ File = (Split-Path $file -Leaf); Line = $v.Extent.StartLineNumber; Problem = "$name -Description is $($v.Value.Length) chars (Windows max 48)" })
                }
            }
        }
    }
}

"Checked $checked parameters in $($Path.Count) scripts."
if ($problems.Count -eq 0) { 'No problems found.'; exit 0 }
$problems | Format-Table -AutoSize | Out-String -Width 220
exit 1
