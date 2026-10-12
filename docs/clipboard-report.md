# Copy-paste report

**Reports > Copy-paste** shows what was copied on the Windows PCs and RDP servers, by whom, from which app, and which
files were written to USB drives. It is a record of **copies**: Windows has no paste event, so a paste can't be seen.

## What is recorded

The Orbit tray app (`Orbit.exe`, one per signed-in session, RDP sessions too) records each copy in its own session:

| Field | What it is |
|---|---|
| Time | when the copy happened (UTC, shown in India time) |
| User, PC, session | the Windows user of that session (taken from the file the tray writes, never from its content), the PC, the session number |
| App | the program that put the data on the clipboard (process name, e.g. `excel`); when there is no owner, the program in front |
| Window | that program's window title, at most 120 characters |
| Type | `text`, `files` (copied in Explorer, or attachments copied out of Outlook), `image` (a picture or a screenshot), `other` (the clipboard format's name) |
| Size | text: the number of characters and the **SHA-256** of the text (UTF-8); files: how many, the names and sizes of the first 50; a picture: width x height |
| Preview | **only** where the PC's policy says `preview`: the first 100 characters of copied text, on one line |

Plus two kinds of note:

- **Hidden (password manager)** (`excluded`): password managers mark what they copy ("ExcludeClipboardContentFromMonitorProcessing", "Clipboard Viewer Ignore", "CanIncludeInClipboardHistory" = 0). The tray then records only that a hidden copy happened, in which app; it reads nothing.
- **Limit reached** (`throttled`): more than 300 copies in one session within an hour. One such record is written; later copies of that hour are not recorded.

**Files to USB** (`usb`): while a session is the one at the PC's screen (the console session), the tray watches every USB
drive (pen drives, and USB disks that Windows calls "fixed"). New and renamed files become one record per drive and 10
seconds: the drive and its label (`E: (KINGSTON)`), how many files, the names and sizes of the first 50. Windows' own
folders, Office lock files (`~$...`) and temporary files are left out. The watch lets go of the drive as soon as Windows
asks whether it may be removed, so "Eject" keeps working.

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

The installer's consent text (version 2026-10-12) tells the user that copies are recorded, and that the text itself is not
kept unless IT turns on a short preview. The tray's About window says the same.

## Who sees it

- Right **See the copy-paste report** (`reports.clipboard`, group Reports), and only the devices in the user's **manage**
  scope (personal data, like work hours: a head-office RDP server carries other branches' users).
- Opening a record that has a preview is written to the audit log (`report.clipboard_preview_view`, who, which record).
- Every Excel download is written to the audit log (`report.clipboard_download`, the filters, rows and previews).

## Retention

90 days by default (Settings > Data kept, "Copy-paste report", 30 to 3650 days), deleted in the nightly clean-up.

## How the data travels

1. The tray appends one JSON line per record to `C:\ProgramData\Orbit\clip\<session id>-<user SID>.jsonl`. The folder
   (made by the installer, also on `-Upgrade`) lets Users create files and only append to their own: no listing, reading,
   rewriting, re-permissioning or deleting (CREATOR OWNER + OWNER RIGHTS: append only; SYSTEM and Administrators: full).
   The file never grows past 5 MB; at most 1000 lines wait in memory while the collector holds it; the same thing copied
   again within 2 seconds counts once.
2. The SYSTEM collector `collectors/clipboard.ps1` (Zabbix item `orbit.clipboard`, every minute) opens each file with no
   sharing and without following links, checks that its owner is the SID in its name, ships at most 200 complete lines,
   oldest first over all files, and empties what it has read (a bookmark keeps the rest). It never reads files with other
   names, links, hard-linked files or files of another owner. Empty files of ended sessions go after 2 days.
3. The backend (`app/clipboard.py`, every minute) reads the item history and keeps each record once per device.

The tray reads `C:\ProgramData\Orbit\policy\clipboard-log.json` (the policy engine writes it after each run) every minute.
Without it (an older engine, or Orbit's restrictions not in use) the tray records metadata.

## Linux

Not built. What is possible: on X11 a helper in the user's session could poll the selection with `xclip` (no copy event
exists either), metadata only; on Wayland, programs can't read another program's clipboard without focus, so a
background recorder is not possible there. USB file writes could be watched with `inotify` on the mount points.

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
