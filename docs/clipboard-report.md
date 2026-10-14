# Copy-paste report

**Reports > Copy-paste** shows what was copied on the Windows PCs and RDP servers (and in X11 sessions of Linux PCs, see
"Linux" below), by whom, from which app, and which files were written to USB drives. It is a record of **copies**: Windows has no paste event, so a paste can't be seen.

## What is recorded

The Orbit tray app (`Orbit.exe`, one per signed-in session, RDP sessions too) records each copy in its own session:

| Field | What it is |
|---|---|
| Time | when the copy happened (UTC, shown in India time) |
| User, PC, session | the Windows user of that session (taken from the file the tray writes, never from its content), the PC, the session number |
| App | the program that put the data on the clipboard (process name, e.g. `excel`); when there is no owner, the program in front |
| Window | that program's window title, at most 120 characters |
| Type | `text`, `files` (copied in Explorer, or attachments copied out of Outlook), `image` (a picture or a screenshot), `other` (the clipboard format's name) |
| Size | text: the number of characters and the **SHA-256** of the text (UTF-8; text longer than 1 million characters: the length only); files: how many, the names and sizes of the first 50; a picture: width x height |
| Preview | **only** where the PC's policy says `preview`: the first 100 characters of copied text, on one line |

Plus two kinds of note:

- **Hidden (password manager)** (`excluded`): password managers mark what they copy ("ExcludeClipboardContentFromMonitorProcessing", "Clipboard Viewer Ignore", "CanIncludeInClipboardHistory" = 0). The tray then records only that a hidden copy happened, in which app; it reads nothing.
- **Limit reached** (`throttled`): more than 300 copies in one session within an hour. One such record is written; later copies of that hour are not recorded. Also when copies come faster than the tray can handle them (more than 32 copies, or 4 million characters of text, waiting): those are dropped and one such record says so.

The tray's window only copies what a copy offers while the clipboard is open, as briefly as possible, so other programs
can still paste at once; the hash, the preview, the records, the USB batches and the file are done by a background
thread.

**Files to USB** (`usb`): while a session is the one at the PC's screen (the console session), the tray watches every USB
drive (pen drives, and USB disks that Windows calls "fixed"). New and renamed files become one record per drive and 10
seconds: the drive and its label (`E: (KINGSTON)`), how many files, the names and sizes of the first 50. A batch keeps at
most 500 names; more files are only counted (in the count, and as `more`). Windows' own folders, Office lock files
(`~$...`) and temporary files are left out. The watch lets go of the drive as soon as Windows asks whether it may be
removed, so "Eject" keeps working; a drive for which that question can't be registered is not watched at all.

## What is not recorded

- **Pastes.** Windows has no paste event.
- **The copied content**, except the 100-character preview where IT turns it on. No file content, no pictures.
- Keystrokes, the screen, anything in other users' sessions.
- **Copies through Remote Desktop** are recorded by their type only (app `rdpclip` in the server session = copied on the
  PC the user connects from; app `mstsc` on a PC = copied inside the RDP session). Reading them would pull the data over the
  RDP link, which a branch's line should not carry for nothing.
- Files copied to a pen drive plugged into the PC a branch user connects **from** (that PC's own tray records them when it
  has Orbit), and USB drives passed into an RDP session.

## Privacy defaults and the setting

The restriction setting **Copy-paste report** (`clipboard_log`, Restrictions > Profiles) decides what each PC keeps:

| Value | Kept |
|---|---|
| Not recorded (`off`) | nothing (no clipboard listener, no USB watch) |
| Recorded, no content (`metadata`) | everything in the table above except the preview. **The default.** |
| Recorded with a text preview (`preview`) | also the first 100 characters of copied text |

Only **Enforce** sets the value; Off and Report only keep the default (metadata). An unlock or the emergency pause also
keeps the default. The setting blocks nothing, so it applies at once (also on a Trading PC in market hours) and can't be
unlocked. The backend keeps a preview only while the PC's setting is `preview`: anything else that arrives with one loses it.
While a PC's setting is enforced `off`, the backend stores nothing from it, even when its tray still sends records (an
older policy engine, or a policy file that could not be written).

The installer's consent text (version 2026-10-12) tells the user that copies are recorded, and that the text itself is not
kept unless IT turns on a short preview. The tray's About window always shows this current text. On a PC whose user agreed
to an older text it adds "Agreed by … , to an earlier version of this text." There is no new consent prompt and no notice
(the user's decision, 12 Oct 2026).

## Who sees it

- Right **See the copy-paste report** (`reports.clipboard`, group Reports), and only the devices in the user's **manage**
  scope (personal data, like work hours: a head-office RDP server carries other branches' users).
- Opening a record that has a preview is written to the audit log (`report.clipboard_preview_view`, who, which record).
- Every Excel download is written to the audit log (`report.clipboard_download`, the filters, rows and previews). The
  Excel file holds every preview of its rows at once; its one audit row gives how many (not one row per preview).

## Retention

90 days by default (Settings > Data kept, "Copy-paste report", 30 to 3650 days), deleted in the nightly clean-up.

## How the data travels

1. The tray appends one JSON line per record to `C:\ProgramData\Orbit\clip\<session id>-<user SID>.jsonl`. The folder
   (made by the installer, also on `-Upgrade`) lets Users create files and only append to their own (CREATOR OWNER +
   OWNER RIGHTS: append only; SYSTEM and Administrators: full); they can't list the folder. Once a file has been closed,
   its owner can't read, rewrite, re-permission or delete it any more; only while the user's own program still holds the
   handle it created the file with can it read or cut back that file (its own lines only). When the name is taken by a
   file the user can't append to (another user made it first, to block this user's records), the tray writes to a fresh
   `<session id>-<user SID>-<8 lower-case hex>.jsonl` instead, made only if it doesn't exist yet, and logs that once in
   the user's `%LOCALAPPDATA%\Orbit\tray.log`; the collector also deletes the blocking file. The file never grows past
   5 MB; at most 1000 lines wait in memory while the collector holds it; the same thing copied again within 2 seconds
   counts once.
2. The SYSTEM collector `collectors/clipboard.ps1` (Zabbix item `orbit.clipboard`, every minute) opens each file with no
   sharing and without following links, checks that its owner is the SID in its name, ships at most 200 complete lines,
   oldest first over all files, and empties what it has read (a bookmark keeps the rest). It reads both name forms,
   `<session id>-<user SID>.jsonl` and the tray's fresh name `<session id>-<user SID>-<8 hex>.jsonl` (a SID whose last
   part has exactly 8 digits reads both ways; the owner decides which one is meant). It never reads
   files with other names, links or hard-linked files. A file whose owner is not the SID in its name was made by another
   user to block that user's tray: it is deleted unread (counted once as `removed` in that minute's value). Each file is
   handled on its own, so one bad name or file never stops the others; at most 1 MB per file and 4 MB in all are read
   per run. Empty files of ended sessions go after 2 days.
3. The backend (`app/clipboard.py`, every minute) reads the item history and keeps each record once per device. Every
   number is cut to what its column holds (a file count to 2,147,483,647), a record's time is kept within 7 days before
   and 1 day after the minute Zabbix received it, and each PC is stored on its own (a database savepoint): a record the
   database refuses is skipped and logged, and the next minute goes on from there.

The page shows at most 92 days at a time (the Excel file too); without dates the API gives the last 7 days. Its counts
(per type, day, user and app) are computed by the database.

The tray reads `C:\ProgramData\Orbit\policy\clipboard-log.json` (the policy engine writes it after each run) every minute.
Without it (an older engine, or Orbit's restrictions not in use) the tray records metadata.

## Linux (X11 sessions)

The same report, the same right (`reports.clipboard`), the same 90-day retention and the same setting
(`clipboard_log`: off / metadata / preview, default metadata). Built from two parts of the Linux agent:

- **The recorder** (`/opt/orbit/clip/orbit_clip.py`, `agent/linux/clip/`), started in every desktop session by
  `/etc/xdg/autostart/orbit-clip.desktop`, as the signed-in user. In an **X11** session the XFixes extension tells it
  when a program takes the clipboard (a copy; nothing is polled). It asks that program which formats it offers and
  records the same fields as the Windows tray: `text` (the number of characters and the SHA-256 of the text, read in
  chunks so a long text never sits in memory; the first 100 characters only with `preview`), `files` (copied in a file
  manager: how many, the names and sizes of the first 50), `image` (a picture; its size is not read, that would pull
  the whole picture over X), `other` (the format's name), `excluded` (a password manager's copy: it offers
  `x-kde-passwordManagerHint`, e.g. KeePassXC; nothing is read), plus the program (its process name through the XRes
  extension, else the window in front) and the title of the window in front. The same thing copied again within 2
  seconds counts once; more than 300 copies an hour: one "Limit reached" row. "Not recorded" (`off`): it stops
  watching.
- **Orbit Live** (`orbit-live.service`, root) takes the records on the local socket `/run/orbit/clip.sock`. The user
  name is the one the kernel names for the connecting process (`SO_PEERCRED`), never a name written in the line, and
  the session comes from that process's cgroup: a user can only add records of their own, can't read anyone's, and
  root's own sessions are not recorded. Records wait in `/var/lib/orbit/clip-spool.jsonl` (root only; each record is
  appended; at most 8 MB, the same cap for writing and reading back after a restart: a record past it is not kept)
  and go to Orbit every 30 seconds (`POST /api/agent/push` "clipboard", with the machine's update identity); Orbit
  stores them like the Windows ones (`clipboard.store_pushed`: nothing while the level is `off`, a preview only while it
  is `preview`). Every 10 minutes it asks Orbit for the level (`GET /api/agent/live-settings`) and writes it to
  `/run/orbit/clipboard-log`, which the recorders read every minute.

**Wayland** sessions: no program may watch another program's clipboard there, so copies can't be recorded. The
recorder sends one record for the session instead, shown in the report as **Not supported** ("Wayland session: copies
can't be recorded"), and ends. The same with `no_x11` when the X11 libraries are missing.

Not on Linux (yet): files copied to USB drives (the Windows `usb` rows), the preview of other formats than text.

Lab checks (ORBIT-LAB-LNX with a desktop): sign in to an X11 session ("Ubuntu on Xorg"), copy text in the text editor,
a file in Files, a screenshot, an entry in KeePassXC: within about a minute the report lists four rows (the last one
"Hidden (password manager)") with the user and the program (`gnome-text-editor`, `nautilus`, ...). Sign in to a Wayland
session: one "Not supported" row. `ls -l /run/orbit` shows `clip.sock` (srw-rw-rw-) and `clipboard-log`.

## Lab checks

- On a test PC with the new agent: copy text in Notepad, a file in Explorer, a screenshot (Win+Shift+S), an item from a
  password manager (KeePass / Bitwarden): within about two minutes Reports > Copy-paste lists four rows (the last one
  "Hidden (password manager)"), with the right app and window.
- `C:\ProgramData\Orbit\clip\` exists, a normal user can't list it, and the session's `.jsonl` file is empty again after
  the collector ran (`zabbix_get -k orbit.clipboard` or the item's latest data).
- Set the PC's profile to Enforce "Recorded with a text preview", wait for the policy run (or Apply now): the next text
  copy has a preview; opening it adds `report.clipboard_preview_view` to the audit log. Enforce "Not recorded": no new
  rows.
- Copy three files to a pen drive: one "Files to USB" row with the three names; "Eject" works right after.
- On an RDP server: copy on the branch PC, paste in the session: the session shows a row with app `rdpclip`, type only.
- Copy the same text 10 times fast: one row. Over 300 copies in an hour (a script): one "Limit reached" row.
- Squatting: as standard user A, create an empty `C:\ProgramData\Orbit\clip\<B's session>-<B's SID>.jsonl` before B signs
  in. B's copies still arrive (the tray's fresh name, one line in B's `tray.log`), and A's file is gone after the next
  collector run (`"removed":1` in that minute's `orbit.clipboard` value).
- Copy a large Excel range (100,000 rows) and paste at once in another program: the paste works, no "can't open
  clipboard" error.
