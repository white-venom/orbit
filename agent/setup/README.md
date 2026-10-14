# Orbit Setup and the Orbit tray app

Two small Windows programs, written in C# for .NET Framework 4.x and compiled with the compiler that ships with
Windows (`%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe`, C# 5). They run on Windows 10/11 and
Server 2016+ with nothing extra installed. Build: `infra\tools\New-OrbitSetupExe.ps1`. Test:
`agent\tests\Test-SetupBuild.ps1`.

| Program | What it is | Runs as |
|---|---|---|
| `Orbit-Setup.exe` | The installer window for non-technical staff (and `/quiet` for IT) | Windows admin (UAC once) |
| `Orbit.exe` | The Orbit icon near the clock, one per signed-in session | The signed-in user |

Neither holds a secret. Built in are only **public** things: the Orbit root CA certificate
(`agent\installer\bin\orbit-root-ca.crt`) and, in Orbit Setup, the agent update public key(s) that signed releases
are checked with (`agent\installer\update-pubkey.txt`, plus `update-pubkey.previous.txt` when it exists; resource
`Orbit.UpdateKeys.txt`), and the office's public address for PCs on other networks (resource `Orbit.PublicAddress.txt`,
from `agent\installer\orbit-public-address.txt`; `docs/setup/outside-networks.md`). Neither is code-signed: a web
download shows "Windows protected your PC" once (More info → Run anyway). Rebuild Setup after a new VM (root CA), a
signing key rotation or a new public address.

## Orbit Setup: what happens

1. **Welcome.**
2. **Find Orbit.** Tries `https://192.168.5.67:8443` and `https://192.168.72.67:8443` (the one on this PC's own subnet
   first), then the built-in public address for PCs on other networks (last, so office PCs never use it), or an
   address the person types (`/server=`, `orbit-setup.ini`). The request is `GET /api/health`.
   TLS always uses the name `orbit` (the name Caddy's certificate is for), even when connecting to an IP, and the
   server certificate must chain to the built-in Orbit root CA. Nothing else is trusted; certificate errors are never
   skipped. No proxy, no redirects. A server with another certificate gets a clear message ("not the Orbit server
   this Setup belongs to": rebuild Setup after a new VM).
3. **Install code** (`K7P-4QX-M2`; the box types the capitals and dashes by itself and takes no more than the code's
   8 letters and digits) → `GET /api/setup/info?code=`. On a PC that already has Orbit, `&device_key=` is added (from
   `installed.json`), so Setup again on the same PC works with a used-up code and doesn't count twice.
   **Install codes switched off** (Admin → Install codes, super admins): right after Find, Setup asks
   `GET /api/setup/info` without a code. `code_required: false` → this page is skipped (5 steps), and the package and
   enroll go without a code; the PC then waits under Pending for approval. `403 code_required` (switched on) or `422`
   (an Orbit server older than the switch) → the code page as before. A code given with `/code=` or in
   `orbit-setup.ini` always goes through this page (a valid code preselects its branch and room).
   **Signed release check** (`ReleaseCheck.cs`): `info.package.release` (`release.json` as base64 + `release.sig`,
   uploaded by IT in Admin → Agent updates → Releases, built with `infra\tools\New-OrbitRelease.ps1`) must verify
   with a built-in update key (RSA-PKCS1-SHA256, `RSACryptoServiceProvider`) and name exactly the package offered:
   version, file name, size, SHA-256. Otherwise Setup stops here with "This installer package is not signed by IT.
   Ask IT to upload it as a release." (exit code 6; the technical reason goes to the log). An installer zip copied
   the old way (`New-OrbitInstallerZip.ps1 -Upload`) has no release, so Setup refuses it. Since 0.2.6 it also refuses a release older than its own version.
4. **PC details**: computer name (read-only), alias, branch, room (required); user's name, department, asset tag,
   notes (optional). Defaults: the code's branch/room, `orbit-setup.ini`, the command line. Lengths follow the
   server's `limits`. **Category** (optional, a list: "Not set" first, then the server's `categories` in its order):
   shown only when the server sends a non-empty `categories` list, and only then does enroll carry `category_id`
   (null = Not set). Preselected: `category=` / `/category=`, else (Setup run again) the category in `details.json`
   if it is still in the list, else Not set. A category deleted meanwhile (422 `invalid_category`) leaves the list
   and **< Back** returns to this page to choose again.
5. **Permissions**: the server's consent text (sections), "Your name" (default: the signed-in user's full name),
   the agree box. Install stays off until both are there. T11: the tick box **Add Orbit's folders to Windows
   Security's allowed list** (default on; off adds `-NoDefenderExclusion` to the installer, `/defender-exclusion=no`
   in `/quiet`).
6. **Install**:
   - A fresh folder `C:\Program Files\Orbit\setup-temp\run-<time>-<random>`, created admin-only (SYSTEM +
     Administrators) in the create call (0.2.6; before: under `C:\ProgramData\Orbit\setup`, which is cleaned up).
     A `C:\ProgramData\Orbit` that a normal user owns is renamed to `Orbit.old-<time>` and made again with its ACL
     set at creation (like `Install-Orbit.ps1` does), never re-locked in place.
   - `GET /api/setup/package?code=` → `package.zip`, size and SHA-256 must match `info.package` and the signed
     release.
   - Extraction checks every name first: no `..`, no absolute paths, no drive letters or `:` streams, no device
     names, no duplicates, at most 400 MB. Nothing is written if one name is bad.
   - `powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File <run>\pkg\agent\installer\Install-Orbit.ps1 -OrbitServer <ip> [-PortSet Alt]`,
     following `C:\ProgramData\Orbit\install.log` for the progress bar and the log box. Success = exit code 0 and
     `=== Orbit install finished OK ===`.
   - The run folder is always deleted afterwards (the package holds the Zabbix key).
7. **Enroll**: `device_key` from `installed.json`, `POST /api/setup/enroll` with the details, the consent
   `{accepted: true, name, version}` and the header `Authorization: Orbit-Agent <identity>` (the PC's update
   identity from `update-id.txt`; 0.2.6: the server binds the enrollment to this PC with it). The body also carries
   `setup_version` (Setup's own) and `agent_version` (from `installed.json`, when it has one) for the device's access
   history on the dashboard; an older server ignores both. Then `C:\ProgramData\Orbit\details.json` is written and the Done page shows
   the server's message ("This PC is waiting on the Orbit dashboard under Pending ...").
8. **Allow PC Helper in your antivirus** (T11, `src/Setup/AntivirusPage.cs`), only when needed: `Install-Orbit.ps1`
   wrote `C:\ProgramData\Orbit\defender.json`, and another antivirus is on or Windows Security did not keep Orbit's
   folders (blocked / not added / can't be checked). Short steps for the antivirus found (Windows Security, Quick Heal /
   Seqrite, K7, eScan, Kaspersky, Bitdefender, Symantec / Norton, else general steps), a picture from
   `resources/antivirus/<id>.png` only once a real screenshot is there (none yet: the steps alone; see the README
   there), the safe folders the installer allowed (`allowed` in defender.json, never a refused one) and **Copy the
   folder path**. **I did it** or
   **Skip** (Esc) go to Done; nothing is blocked. Same steps for IT: `docs/setup/antivirus-allow-pc-helper.md`.

Errors are plain English with **Copy details** (the whole log to the clipboard). The log is
`C:\ProgramData\Orbit\setup.log` (the install code is written as `K7P-***`, never in full; the update identity is
never written).

### Other modes

```
Orbit-Setup.exe /quiet /code=K7P-4QX-M2 /alias="Front desk" /branch=HO /room=R2
                [/user="Name"] [/department=Accounts] [/asset=AT-0042] [/notes="..."]
                [/agree-name="Name of the person who agrees"] [/server=192.168.5.67] [/category=Trading]
                [/defender-exclusion=no]
Orbit-Setup.exe /details      change this PC's details (started by the tray icon, UAC)
Orbit-Setup.exe /selftest     build check: no network, no admin rights, no changes
Orbit-Setup.exe /help
```

- `/code` can be left out when install codes are switched off; with them on, `/quiet` without `/code` stops with exit
  code 2 ("this Orbit server asks for one").
- `/branch` and `/room` take the ID, the code or the name. Without them the code's default branch/room is used.
- `/category` takes the ID or the name (`none` = not set); an unknown one stops with exit code 2. Without it the PC
  keeps the category in `details.json` (if still offered). Ignored, with a log line, when the server has no categories.
- `/alias` defaults to the computer name. `/agree-name` defaults to the signed-in user's name; as SYSTEM (GPO,
  MeshCentral script) it is required.
- Exit codes: 0 done, 1 failed, 2 bad arguments, 3 Orbit not found, 4 code refused, 5 not an admin,
  6 install failed, 7 installed but the details were not sent, 8 another Setup is running.
- `orbit-setup.ini` next to the EXE (pendrive or CD only: next to an EXE in Downloads or any folder users can write it
  is ignored, with a line in the log) holds the same settings as `key=value` lines (`code=`, `server=`,
  `alias=`, `branch=`, `room=`, `user=`, `department=`, `asset=`, `notes=`, `agree-name=`, `category=`); `[sections]`, `;` and `#`
  comments are ignored. The command line wins.

### `/details` ("Change details…" from the tray)

Reads `installed.json` (device_key, dashboard address), the update identity `update-id.txt` (admin-only) and the CA
the installer pinned (`C:\Program Files\Orbit\orbit-root-ca.crt`), then `GET` / `POST /api/agent/details` with
`Authorization: Orbit-Agent <identity>`, like the updater. After loading and after saving, `details.json` is
refreshed. A room change on an **approved** PC is a request IT approves on the dashboard (the window says it waits
for IT); the PC stays in its room until then. This route never claims the update identity: the updater or an enroll
must have set it first. The Category list shows when the GET answer has `categories` (preselected: its
`category_id`); only then does the POST carry `category_id` (null = clear). Without it the server keeps the PC's
category, like an older Setup. An **approved** PC in a category protected during market hours (e.g. Trading) can't
leave it from here: the server answers 409 `category_locked`, saves nothing, and the window shows the server's words
and puts the list back to the PC's category (only IT changes it, on the dashboard).

**DLLs:** Setup and the tray load Windows DLLs from System32 only (`DefaultDllImportSearchPaths`, and
`SetDefaultDllDirectories` first in `Main`), so a DLL placed next to the EXE in Downloads is never loaded.

## details.json

`C:\ProgramData\Orbit\details.json`: SYSTEM + Administrators full control, **every user may read it** (the tray shows
it). Written only by Orbit Setup (after enrolling, and by `/details`), to a temp file and moved into place.
`Install-Orbit.ps1` keeps it; `-Uninstall` removes it.

```json
{"format": 1, "hostname": "PC-01", "alias": "Front desk",
 "branch": {"id": 1, "name": "Head office", "code": "HO"}, "room": {"id": 11, "name": "Dealing room", "code": "R2"},
 "assigned_user": "Pankaj Kumar", "department": "Dealing", "asset_tag": null, "notes": null,
 "category": {"id": 3, "name": "Trading"},
 "consent": {"name": "Pankaj Kumar", "at": "2026-09-30T10:00:00Z", "version": "2026-09-30", "title": "...",
             "text": ["..."], "sections": [{"title": "What IT can do on this PC", "items": ["..."]}]},
 "updated_at": "2026-09-30T10:00:00Z", "source": "setup"}
```

No install code, no device key, no update identity, no keys. `source`: `setup`, `change-details` or `server`.
`category` is null when the PC has none; a file without it (older Setup) reads as none. The tray shows it as the
"Category" line.

## The tray app (Orbit.exe)

- Installed by `Install-Orbit.ps1` from `bin\tray\` to `C:\Program Files\Orbit\tray\` (with `Orbit-Setup.exe`), and
  started at every logon by the task `\Orbit\Orbit Tray` (BUILTIN\Users, limited rights), like the session helper.
  One instance per session (`Local\Orbit.Tray`). About 170 KB on disk; it trims its memory after start.
- Tooltip `Orbit: connected` / `Orbit: not connected`, a blue or grey icon, checked every minute from local facts
  only: `version.txt`, the Zabbix Agent 2 and Mesh Agent services, and an open connection from this PC to the Orbit
  server's port 8443/9443 (the MeshCentral agent keeps one open; the server IP comes from the installer's hosts line).
  Its only network calls are "Ask IT for USB access" (below), and only when someone asks.
- Menu: **PC details** (read-only, from `details.json`; also a left click), **Change details…** (runs
  `Orbit-Setup.exe /details` elevated: a Windows admin types the password), **About Orbit** (version and what the
  PC's user agreed to).
- **Ask IT for USB access…** (Phase 3, `src\Tray\UsbAccess.cs`, `docs/policy-contract.md` section 5): shown only while
  USB storage is blocked on this PC (enforced as read only, company pendrives only or blocked) and not unlocked now;
  while unlocked the menu shows "USB unlocked until 14:30" instead. The policy engine (SYSTEM) writes what the tray
  needs into two files Users may read: `C:\ProgramData\Orbit\policy\usb-status.json` (blocked? unlocked until, the
  dashboard address, the device key) and `policy\request-token.txt` (a fresh token with every policy answer; it only
  proves "someone on this PC"). The window asks why (3–200 characters) and for how long (30 minutes, 1, 2 or 4 hours),
  then sends `POST /api/agent/usb-requests` with `Authorization: Orbit-Request <token>` over the same pinned HTTPS as
  Setup (`src\Setup\OrbitHttp.cs` is compiled into the tray too: it must keep needing only `src\Shared`). The tray says
  "Waiting for IT…", asks `GET /api/agent/usb-requests/{id}` every 30 seconds for up to an hour and shows the answer
  as a notification ("IT unlocked USB on this PC until 14:30", "IT declined your USB request: …", or no answer).

## Files

| Path | What |
|---|---|
| `src\Shared\Json.cs` | Small JSON reader/writer (the .NET Framework has none built in) |
| `src\Shared\Details.cs` | Paths on the PC, `details.json`, consent sections |
| `src\Setup\OrbitHttp.cs` | HTTPS pinned to the Orbit root CA, SNI `orbit`, HTTP/1.1 over `SslStream` |
| `src\Setup\SetupModel.cs` | Options, `orbit-setup.ini`, install code, addresses, setup info |
| `src\Setup\SetupSystem.cs` | Locked folders, log, safe zip extraction, running `Install-Orbit.ps1`, `installed.json` |
| `src\Setup\SetupEngine.cs` | The steps, shared by the window and `/quiet` |
| `src\Setup\ReleaseCheck.cs` | The signed release check: built-in update keys, `release.sig`, the package against `release.json` |
| `src\Setup\SetupForm.cs` | The window |
| `src\Setup\Program.cs`, `SelfTest.cs` | Entry point, `/quiet`, `/selftest` |
| `src\Tray\TrayApp.cs` | The tray app |
| `src\Tray\UsbAccess.cs` | The tray's "Ask IT for USB access": status and token files, the window, the two calls, polling |
| `Setup.manifest`, `Tray.manifest` | requireAdministrator / asInvoker, DPI aware |
| `build\IconMaker.cs` | Draws the Orbit mark into the `.ico` files at build time |

Sources stay ASCII (non-ASCII text as `\uXXXX`): the Windows compiler reads files without a byte order mark in the
system code page.

## Checking the window without installing

`Orbit-Setup.exe /selftest /render=<folder>` and `Orbit.exe /selftest /render=<folder>` draw every page and window
(sample data, nothing runs) into PNG files. `Test-SetupBuild.ps1` does this too, and also checks the real TLS and HTTP
client against a local HTTPS server (`agent\tests\setup-test-server.js`, 127.0.0.1 only) with an ECDSA chain like
Caddy's. For the signed release check it builds the EXE with the repo's update key plus a throw-away test key (in
memory, never saved) and checks that a release signed with it is accepted, and that unsigned, changed, foreign-key and
other-file releases are refused, offline and through that server.
