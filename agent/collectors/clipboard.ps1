# clipboard.ps1 - Zabbix key orbit.clipboard (every minute): the copy-paste report (docs/clipboard-report.md).
# The Orbit tray app (one per signed-in session, RDP sessions too) appends one JSON line per copy, and per burst of files
# copied to a USB drive, to C:\ProgramData\Orbit\clip\<session id>-<user SID>.jsonl, or to
# <session id>-<user SID>-<8 hex>.jsonl when that name is taken by a file it can't write. This collector (SYSTEM) ships
# the complete lines, at most -Max per run, oldest first over all files, and truncates what it has read.
#
# Output: {"v":1,"records":[{at, user, domain, session_id, kind, app, title, len, sha256, preview, files:[{n, s}],
#          count, bytes, w, h, fmt, drive, limit}],"more":false,"error":null}  (+ "removed": n in a run that deleted
#          squatter files, see below)
# kind: text | files | image | other | excluded | throttled | usb. Fields a kind doesn't use are left out. With nothing
# new the value is always the same, so the template's "discard unchanged" step stores it only once an hour.
#
# Trust (like activity.ps1, security review B4): the user is the SID in the file NAME, and a file counts only when its
# NTFS owner is that SID. The name shown comes from the SID (Windows translates it), never from the line. Every file is
# opened with no sharing and without following links (a link, a hard-linked file or a folder is skipped): the tray can't
# append while it is read and truncated, and a truncate can never reach another file. A file the tray is writing right
# now is left for the next run. Bookmarks (byte offsets of partly shipped files) live in the cache folder.
# A file whose owner is not the SID in its name was made by another user to block that user's tray (squatting): it is
# deleted and counted once in "removed". Each file is handled on its own: a bad name or file never stops the run. At
# most -ReadBytes per file and -TotalBytes in all are read per run (huge files go on next run).
# Clean-up: an empty file untouched for -KeepEmptyDays days is deleted (its session has ended); names that are not the
# tray's are left alone and never read.

param(
    [string]$ClipDir,
    [string]$StateFile,
    [switch]$SkipOwnerCheck,
    [ValidateRange(1, 1000)][int]$Max = 200,
    [int]$MaxBytes = 60000,
    [int]$ReadBytes = 1048576,
    [int]$TotalBytes = 4194304,
    [int]$KeepEmptyDays = 2,
    [int]$BudgetMs = 8000
)

. (Join-Path $PSScriptRoot 'OrbitCommon.ps1')

$clock = [Diagnostics.Stopwatch]::StartNew()
if (-not $ClipDir) { $ClipDir = Join-Path (Get-OrbitDataDir) 'clip' }
if (-not $StateFile) { $StateFile = Join-Path (Get-OrbitCacheDir) 'clipboard-state.json' }
$Kinds = @('text', 'files', 'image', 'other', 'excluded', 'throttled', 'usb')
# Tray file names: <session>-<SID>.jsonl, or <session>-<SID>-<8 lower-case hex>.jsonl (the tray's own fresh name when
# the first one is taken).
$NamePattern = '^(\d{1,10})-(S-1-\d{1,3}(?:-\d{1,10}){1,15})(?:-[0-9a-f]{8})?\.jsonl$'

function Get-ClipReadings { param([string]$Name)
    # The (session, SID) readings of a tray file name. A name can have two: a SID whose last part has exactly 8 digits
    # also reads as a shorter SID + suffix, and an all-digit suffix as one more SID part. The file's owner picks
    # (Select-ClipReading); no reading at all = not a tray file.
    if ($Name -cmatch '^(\d{1,10})-(S-1-\d{1,3}(?:-\d{1,10}){1,15})\.jsonl$') { @{ Session = [int64]$Matches[1]; Sid = $Matches[2] } }
    if ($Name -cmatch '^(\d{1,10})-(S-1-\d{1,3}(?:-\d{1,10}){1,15})-[0-9a-f]{8}\.jsonl$') { @{ Session = [int64]$Matches[1]; Sid = $Matches[2] } }
}

function Select-ClipReading { param([object[]]$Readings, [string]$Owner)
    # The reading whose SID is the file's owner, or $null (the file was made by someone else: a squatter).
    foreach ($rd in $Readings) { if ($rd.Sid -eq $Owner) { return $rd } }
    return $null
}
$AtPattern = '^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,7})?Z$'

Import-OrbitType -Name 'Orbit.ClipFiles' -Source @'
using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32.SafeHandles;

namespace Orbit
{
    public static class ClipFiles
    {
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern SafeFileHandle CreateFileW(string name, uint access, uint share, IntPtr sa, uint disposition, uint flags, IntPtr template);

        [StructLayout(LayoutKind.Sequential, Pack = 4)]   // BY_HANDLE_FILE_INFORMATION (FILETIMEs are 4-byte aligned)
        struct FileInfo
        {
            public uint Attributes;
            public long Created, Accessed, Written;
            public uint Volume, SizeHigh, SizeLow, Links, IndexHigh, IndexLow;
        }

        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool GetFileInformationByHandle(SafeFileHandle handle, out FileInfo info);

        // Read + write, no sharing, a link never followed. null + why: in use (the tray is writing now), a link, a
        // hard-linked file or a folder.
        public static FileStream Open(string path, out string why)
        {
            why = null;
            SafeFileHandle h = CreateFileW(path, 0xC0000000, 0, IntPtr.Zero, 3, 0x00200000, IntPtr.Zero);
            if (h.IsInvalid)
            {
                int e = Marshal.GetLastWin32Error();
                h.Dispose();
                why = (e == 32 || e == 33) ? "in use" : "open failed (" + e + ")";
                return null;
            }
            FileInfo fi;
            if (!GetFileInformationByHandle(h, out fi)) { h.Dispose(); why = "no file information"; return null; }
            if ((fi.Attributes & 0x410) != 0) { h.Dispose(); why = "a link or a folder"; return null; }
            if (fi.Links != 1) { h.Dispose(); why = "a hard-linked file"; return null; }
            return new FileStream(h, FileAccess.ReadWrite, 4096);
        }

        // Up to maxLines complete lines from offset (UTF-8, CR dropped), reading at most maxBytes. ends[i] = the offset
        // after line i; scanEnd = after the last complete line read; tooLong = maxBytes bytes held no line end at all.
        public static string[] ReadLines(FileStream fs, long offset, int maxBytes, int maxLines, out long[] ends, out long scanEnd, out bool tooLong)
        {
            var lines = new List<string>();
            var endList = new List<long>();
            scanEnd = offset;
            tooLong = false;
            long len = fs.Length;
            if (offset >= len) { ends = new long[0]; return new string[0]; }
            int want = (int)Math.Min((long)maxBytes, len - offset);
            var buf = new byte[want];
            fs.Seek(offset, SeekOrigin.Begin);
            int got = 0;
            while (got < want) { int n = fs.Read(buf, got, want - got); if (n <= 0) break; got += n; }
            var utf8 = new UTF8Encoding(false, false);
            int pos = 0;
            while (pos < got && lines.Count < maxLines)
            {
                int nl = Array.IndexOf(buf, (byte)10, pos, got - pos);
                if (nl < 0) break;
                int end = (nl > pos && buf[nl - 1] == 13) ? nl - 1 : nl;
                lines.Add(utf8.GetString(buf, pos, end - pos));
                pos = nl + 1;
                endList.Add(offset + pos);
            }
            scanEnd = offset + pos;
            tooLong = lines.Count == 0 && got == maxBytes;
            ends = endList.ToArray();
            return lines.ToArray();
        }
    }
}
'@

function Get-ClipText { param($Value, [int]$Max)
    if ($null -eq $Value -or $Value -isnot [string]) { return $null }
    $t = ($Value -replace '[\x00-\x1f\x7f]+', ' ').Trim()
    if (-not $t) { return $null }
    if ($t.Length -gt $Max) { $t = $t.Substring(0, $Max) }
    return $t
}

function Get-ClipNumber { param($Value, [double]$Cap = 9e15)
    # A whole number >= 0, at most $Cap (larger ones are cut to $Cap; 9e15 and more is dropped), or $null.
    if ($null -eq $Value -or $Value -is [bool]) { return $null }
    if ($Value -is [int] -or $Value -is [long] -or $Value -is [double] -or $Value -is [decimal]) {
        $n = [double]$Value
        if ($n -ge 0 -and $n -lt 9e15) { return [int64][math]::Min([math]::Floor($n), $Cap) }
    }
    return $null
}
# Counts and picture sizes go into 32-bit columns on the server (it clamps them too).
$Int32Fields = @{ count = 2147483647.0; w = 2147483647.0; h = 2147483647.0; limit = 2147483647.0 }

function ConvertTo-ClipRecord { param($Line, [string]$User, [string]$Domain, [int64]$Session)
    # One line of the tray -> a checked record, or $null. Only the known fields, clipped.
    $o = $null
    try { $o = $Line | ConvertFrom-Json } catch { return $null }
    if ($null -eq $o -or $o -isnot [pscustomobject]) { return $null }
    $p = $o.PSObject.Properties
    if (-not $p['at'] -or -not $p['kind']) { return $null }
    $at = [string]$o.at; $kind = [string]$o.kind
    if ($at -notmatch $AtPattern -or $Kinds -cnotcontains $kind) { return $null }
    $r = [ordered]@{ at = $at; user = $User; domain = $Domain; session_id = $Session; kind = $kind }
    foreach ($f in @(@('app', 128), @('title', 160), @('fmt', 64), @('drive', 64), @('preview', 100))) {
        if ($p[$f[0]]) { $v = Get-ClipText $o.($f[0]) $f[1]; if ($null -ne $v) { $r[$f[0]] = $v } }
    }
    foreach ($f in @('len', 'count', 'bytes', 'w', 'h', 'limit')) {
        if ($p[$f]) {
            $v = $(if ($Int32Fields.ContainsKey($f)) { Get-ClipNumber $o.$f $Int32Fields[$f] } else { Get-ClipNumber $o.$f })
            if ($null -ne $v) { $r[$f] = $v }
        }
    }
    if ($p['sha256'] -and [string]$o.sha256 -cmatch '^[0-9a-f]{64}$') { $r['sha256'] = [string]$o.sha256 }
    if ($p['files'] -and $null -ne $o.files) {
        $files = @(foreach ($x in @($o.files) | Select-Object -First 50) {
            if ($null -eq $x -or $x -isnot [pscustomobject] -or -not $x.PSObject.Properties['n']) { continue }
            $n = Get-ClipText $x.n 255
            if (-not $n) { continue }
            $e = [ordered]@{ n = $n }
            if ($x.PSObject.Properties['s']) { $s = Get-ClipNumber $x.s; if ($null -ne $s) { $e['s'] = $s } }
            $e
        })
        if ($files.Count -gt 0) { $r['files'] = $files }
    }
    return $r
}

$names = @{}   # SID -> @(user, domain)
function Get-ClipUser { param([string]$Sid)
    if ($names.ContainsKey($Sid)) { return $names[$Sid] }
    $u = @($Sid, $null)
    try {
        $n = (New-Object Security.Principal.SecurityIdentifier($Sid)).Translate([Security.Principal.NTAccount]).Value
        $parts = $n -split '\\', 2
        $u = $(if ($parts.Count -eq 2) { @($parts[1], $parts[0]) } else { @($n, $null) })
    } catch { }
    $names[$Sid] = $u
    return $u
}

# ---- bookmarks
$state = @{}
try {
    if (Test-Path -LiteralPath $StateFile) {
        $so = [IO.File]::ReadAllText($StateFile) | ConvertFrom-Json
        if ($so -and $so.PSObject.Properties['files'] -and $so.files) {
            foreach ($pp in $so.files.PSObject.Properties) { $state[$pp.Name] = [int64]$pp.Value }
        }
    }
} catch { $state = @{} }

$err = $null
$output = $null
$more = $false
$removed = 0       # squatter files deleted in this run
$skipped = 0       # files that failed on their own (the others still go)
$readLeft = [int64][math]::Max(1, $TotalBytes)
$open = New-Object System.Collections.Generic.List[object]
$records = New-Object System.Collections.Generic.List[object]
try {
    $list = @()
    if (Test-Path -LiteralPath $ClipDir) {
        $list = @([IO.Directory]::GetFiles($ClipDir, '*.jsonl') | Where-Object { [IO.Path]::GetFileName($_) -cmatch $NamePattern } | Sort-Object)
    }
    $perFile = [int][math]::Min($Max, [math]::Max(10, [math]::Ceiling(2.0 * $Max / [math]::Max(1, $list.Count))))
    $now = [datetime]::UtcNow
    foreach ($path in $list) {
        if ($clock.ElapsedMilliseconds -gt $BudgetMs -or $readLeft -le 0) { $more = $true; break }
        $fs = $null
        $keep = $false
        try {
            $name = [IO.Path]::GetFileName($path)
            $readings = @(Get-ClipReadings $name)
            if ($readings.Count -eq 0) { continue }
            $why = $null
            $fs = [Orbit.ClipFiles]::Open($path, [ref]$why)
            if ($null -eq $fs) { if ($why -eq 'in use') { $more = $true }; continue }
            $pick = $readings[0]
            if (-not $SkipOwnerCheck) {
                $owner = $fs.GetAccessControl().GetOwner([Security.Principal.SecurityIdentifier]).Value   # from the open handle
                $pick = Select-ClipReading $readings $owner
                if ($null -eq $pick) {
                    # Not written by that user's tray: another user made it to block theirs (or it is junk). Deleted, so
                    # the tray can make its file; nothing in it is read. Users can't delete or rename files here, so the
                    # name can't be swapped between the close and the delete.
                    $fs.Dispose(); $fs = $null
                    [IO.File]::Delete($path)
                    $state.Remove($name)
                    $removed++
                    continue
                }
            }
            $session = $pick.Session; $sid = $pick.Sid
            $len = $fs.Length
            if ($len -eq 0) {
                if (($now - [IO.File]::GetLastWriteTimeUtc($path)).TotalDays -gt $KeepEmptyDays) { $fs.Dispose(); $fs = $null; [IO.File]::Delete($path) }
                continue
            }
            $off = $(if ($state.ContainsKey($name)) { [int64]$state[$name] } else { [int64]0 })
            if ($off -lt 0 -or $off -gt $len) { $off = 0 }   # the file was cut back by someone else: read it from the start
            $want = [int][math]::Min([int64]$ReadBytes, $readLeft)
            $ends = $null; $scanEnd = [int64]0; $tooLong = $false
            $lines = [Orbit.ClipFiles]::ReadLines($fs, $off, $want, $perFile * 2, [ref]$ends, [ref]$scanEnd, [ref]$tooLong)
            $readLeft -= [math]::Min($len - $off, [int64]$want)
            $u = Get-ClipUser $sid
            $entries = New-Object System.Collections.Generic.List[object]
            for ($i = 0; $i -lt $lines.Length; $i++) {
                $rec = $(if ($lines[$i].Trim()) { ConvertTo-ClipRecord $lines[$i] $u[0] $u[1] $session } else { $null })
                if ($null -ne $rec) { $entries.Add(@{ Rec = $rec; End = [int64]$ends[$i] }) }
                if ($entries.Count -ge $perFile) { $scanEnd = [int64]$ends[$i]; break }
            }
            if ($tooLong) {
                if ($want -ge $ReadBytes) { $scanEnd = $off + $ReadBytes }   # one line longer than -ReadBytes: dropped
                else { $more = $true }                                     # cut by -TotalBytes: read again next run
            }
            $open.Add(@{ Name = $name; Stream = $fs; Length = $len; Offset = $off; ScanEnd = $scanEnd; Entries = $entries; Next = 0 })
            $keep = $true
        } catch {
            $skipped++   # one bad file (or name) never stops the others
        } finally {
            if (-not $keep -and $null -ne $fs) { $fs.Dispose() }
        }
    }

    # ---- oldest first over all files (each file is in time order), at most -Max
    $picks = New-Object System.Collections.Generic.List[object]
    while ($picks.Count -lt $Max) {
        $best = $null
        foreach ($f in $open) {
            if ($f.Next -ge $f.Entries.Count) { continue }
            if ($null -eq $best -or [string]::CompareOrdinal($f.Entries[$f.Next].Rec.at, $best.Entries[$best.Next].Rec.at) -lt 0) { $best = $f }
        }
        if ($null -eq $best) { break }
        $picks.Add(@{ File = $best; Entry = $best.Entries[$best.Next] })
        $best.Next = $best.Next + 1
    }
    # Size guard (Zabbix text values): fewer records until the value fits; the rest goes next minute.
    $n = $picks.Count
    while ($n -gt 1) {
        $json = ConvertTo-Json -InputObject @($picks | Select-Object -First $n | ForEach-Object { $_.Entry.Rec }) -Depth 5 -Compress
        if ($json.Length -le ($MaxBytes - 200)) { break }
        $n = [int][math]::Floor($n / 2)
    }
    $taken = @{}
    for ($i = 0; $i -lt $n; $i++) {
        $pk = $picks[$i]
        $records.Add($pk.Entry.Rec)
        $f = $pk.File
        $taken[$f.Name] = 1 + $(if ($taken.ContainsKey($f.Name)) { $taken[$f.Name] } else { 0 })
        $f['Last'] = $pk.Entry.End
    }
    # ---- where each file's bookmark goes
    foreach ($f in $open) {
        $t = $(if ($taken.ContainsKey($f.Name)) { $taken[$f.Name] } else { 0 })
        $new = $f.Offset
        if ($t -eq $f.Entries.Count) { $new = $f.ScanEnd }   # all its records went (bad lines after them too)
        elseif ($t -gt 0) { $new = [int64]$f.Last }
        if ($t -lt $f.Entries.Count -or $f.ScanEnd -lt $f.Length) { $more = $true }
        $f['New'] = $new
    }
    # The value first, then the files: a run that fails before this point changes nothing (at least once; the backend
    # keeps each record once).
    $value = [ordered]@{ v = 1; records = [object[]]$records.ToArray(); more = [bool]$more; error = $null }
    if ($removed -gt 0) { $value['removed'] = $removed }   # squatter files deleted: in this one value only
    if ($skipped -gt 0) { $value['skipped'] = $skipped }
    $output = ConvertTo-Json -InputObject $value -Depth 6 -Compress
    foreach ($f in $open) {
        if ($f.New -ge $f.Length) { $f.Stream.SetLength(0); $state.Remove($f.Name) }   # fully read: emptied
        elseif ($f.New -gt 0) { $state[$f.Name] = $f.New }
    }
} catch {
    $err = 'clipboard: ' + $_.Exception.Message
    $output = $null
} finally {
    foreach ($f in $open) { try { $f.Stream.Dispose() } catch { } }
}

# Bookmarks of files that are gone are dropped.
foreach ($k in @($state.Keys)) { if (-not (Test-Path -LiteralPath (Join-Path $ClipDir $k))) { $state.Remove($k) } }
try {
    $tmp = $StateFile + '.tmp'
    [IO.File]::WriteAllText($tmp, (ConvertTo-Json -InputObject @{ files = $state } -Compress))
    if (Test-Path -LiteralPath $StateFile) { [IO.File]::Replace($tmp, $StateFile, [NullString]::Value) } else { [IO.File]::Move($tmp, $StateFile) }
} catch { }   # the next run reads from the last saved bookmark again (records are deduplicated by the backend)

if ($output) { [Console]::Out.Write($output) }
else { Write-OrbitJson ([ordered]@{ v = 1; records = @(); more = $true; error = $err }) -Depth 3 }
