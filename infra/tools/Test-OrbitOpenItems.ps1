<#
.SYNOPSIS
  Checks that every open row in the project docs is on the master list docs/project/OPEN-ITEMS.md.

.DESCRIPTION
  Open work used to live in many docs, and a to-do list built from only some of them missed items
  (request 135, 22 Oct 2026). This script reads the numbered tables that carry a status:
    BR-<n>    BEFORE-ROLLOUT.md rows whose Done cell is not the done mark (green tick)
    REQ-<n>   REQUESTS.md request rows whose status has an open mark
              (hourglass, white circle, hammer, green circle or white square)
    Q-<id>    REQUESTS.md Queue rows whose state has an open mark
    REQT-<n>  PROGRESS.md "Requirements" rows whose status has an open mark
    LIVE-<n>  COORDINATION.md "Queue of live steps" rows not starting with the done mark
  and reports every key that OPEN-ITEMS.md does not mention (in its open list or in its
  "Checked and closed" list). It also reports keys listed as open in OPEN-ITEMS.md whose
  source row now shows done, so the master list can be tidied.
  Read-only. Exit code 1 when something is missing, else 0.

.EXAMPLE
  .\infra\tools\Test-OrbitOpenItems.ps1
#>
[CmdletBinding()]
param(
    [string]$Repo = '',
    [switch]$Quiet
)
$ErrorActionPreference = 'Stop'
if (-not $Repo) {
    $here = $PSScriptRoot
    if (-not $here) { $here = Split-Path -Parent $MyInvocation.MyCommand.Path }
    $Repo = (Resolve-Path (Join-Path $here '..\..')).Path
}
$docs = Join-Path $Repo 'docs\project'
$utf8 = New-Object System.Text.UTF8Encoding($false)
function U([int]$cp) { [char]::ConvertFromUtf32($cp) }
$done = U 0x2705
$openMarks = @((U 0x23F3), (U 0x26AA), (U 0x1F528), (U 0x1F7E2), (U 0x2B1C))

function ReadDoc([string]$name) { [IO.File]::ReadAllLines((Join-Path $docs $name), $utf8) }
function Cells([string]$line) {
    $c = $line.Trim().Trim('|') -split '\|'
    return @($c | ForEach-Object { $_.Trim() })
}
function HasOpen([string]$s) { foreach ($m in $openMarks) { if ($s.Contains($m)) { return $true } }; return $false }

# Rows of the tables under the heading that starts with $heading, until the next heading.
function SectionRows([string[]]$lines, [string]$heading) {
    $in = $false
    foreach ($l in $lines) {
        if ($l -match '^#+ ') { $in = $l -match ('^#+ ' + [regex]::Escape($heading)); continue }
        if ($in -and $l -match '^\|' -and $l -notmatch '^\|\s*-') { , (Cells $l) }
    }
}

$open = New-Object System.Collections.Generic.List[object]
function Add([string]$key, [string]$text) { $open.Add([pscustomobject]@{ Key = $key; Text = ($text -replace '\*\*', '' -replace '\s+', ' ') }) }

# BEFORE-ROLLOUT.md
foreach ($c in (SectionRows (ReadDoc 'BEFORE-ROLLOUT.md') 'Orbit')) {
    if ($c[0] -match '^\d+$' -and -not $c[-1].StartsWith($done)) { Add ('BR-' + $c[0]) $c[1] }
}
# REQUESTS.md
$req = ReadDoc 'REQUESTS.md'
foreach ($c in (SectionRows $req 'Queue')) {
    if ($c[0] -match '^(P\d+\.\d+|LAST)$' -and (HasOpen $c[-1])) { Add ('Q-' + $c[0]) $c[1] }
}
foreach ($c in (SectionRows $req 'Requests since')) {
    if ($c[0] -match '^\d+[a-z]?$' -and $c.Count -ge 3 -and (HasOpen $c[2])) { Add ('REQ-' + $c[0]) $c[1] }
}
# PROGRESS.md
foreach ($c in (SectionRows (ReadDoc 'PROGRESS.md') 'Requirements')) {
    if ($c[0] -match '^\d+$' -and $c.Count -ge 3 -and (HasOpen $c[2])) { Add ('REQT-' + $c[0]) $c[1] }
}
# COORDINATION.md
foreach ($c in (SectionRows (ReadDoc 'COORDINATION.md') 'Queue of live steps')) {
    if ($c[0] -match '^\d+$' -and -not $c[1].StartsWith($done)) { Add ('LIVE-' + $c[0]) $c[1] }
}

$masterPath = Join-Path $docs 'OPEN-ITEMS.md'
if (-not (Test-Path $masterPath)) { Write-Output 'OPEN-ITEMS.md is missing.'; exit 1 }
$master = [IO.File]::ReadAllText($masterPath, $utf8)
function Mentions([string]$key) { return $master -match ('(?<![\w-])' + [regex]::Escape($key) + '(?![\w.])') }

$missing = @($open | Where-Object { -not (Mentions $_.Key) })
$openKeys = @{}; foreach ($o in $open) { $openKeys[$o.Key] = $true }

# Keys in the master's open tables (before "## Checked and closed") whose source no longer looks open.
$openPart = ($master -split '(?m)^## Checked and closed')[0]
$listed = @([regex]::Matches($openPart, '(?<![\w-])(BR|REQ|REQT|LIVE)-\d+[a-z]?(?![\w.])|(?<![\w-])Q-(P\d+\.\d+|LAST)') | ForEach-Object { $_.Value } | Sort-Object -Unique)
$nowDone = @($listed | Where-Object { -not $openKeys.ContainsKey($_) })

if (-not $Quiet) { Write-Output ('Open rows in the docs: ' + $open.Count + '; on the master list: ' + ($open.Count - $missing.Count)) }
if ($missing.Count) {
    Write-Output ('NOT on OPEN-ITEMS.md (' + $missing.Count + '): add each to the open list, or to "Checked and closed" if it is done:')
    foreach ($m in $missing) { $t = $m.Text; if ($t.Length -gt 110) { $t = $t.Substring(0, 107) + '...' }; Write-Output ('  ' + $m.Key + '  ' + $t) }
}
if ($nowDone.Count -and -not $Quiet) {
    Write-Output ('Listed as open on OPEN-ITEMS.md, but the source row looks done or is not a status row (' + $nowDone.Count + '): ' + ($nowDone -join ', '))
}
if ($missing.Count) { exit 1 }
if (-not $Quiet) { Write-Output 'RESULT: OK' }
exit 0
