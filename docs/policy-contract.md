# Orbit — Phase 3 restriction policy contract (agent ⇄ server)

*Fixed 2026-10-04 by the lead, so the agent engine (agent 0.3.0) and the backend are built in parallel against one format. Plan and reasons: `docs/project/PHASE3-PLAN.md`. Built with the plan's default answers (§13) because the user said "start" without answering; everything is changeable on the dashboard.*

## 1. Settings (the fixed list; the agent ignores and reports anything else)

| Key | Values (`value`) | Windows mechanism (agent-owned, PHASE3-PLAN §4–6, §9) |
|---|---|---|
| `usb_storage` | `allowed` · `no_execute` · `read_only` · `company_only` · `blocked` | RemovableStorageDevices Removable Disks class Deny_*; `blocked` also sets USBSTOR/UASPStor Start=4 on every edition (PC Helper 0.7.2: the Deny_* rules miss USB disks that report as fixed, e.g. external hard disks and USB SSDs; lab test 22 Oct 2026); `company_only` = read only + BitLocker To Go write rule; Home edition: USBSTOR/UASPStor Start=4 for `blocked` only, else `not_supported`. Limit: `read_only` / `no_execute` / `company_only` still cover only drives that report as removable; `company_only` also sets `RDVConfigureBDE`=1 + `RDVAllowBDE`=0 (staff can't make their own company pendrive there); `blocked` never turns the USB drivers off when Windows starts from a USB disk (request 141) |
| `cd_dvd` | `allowed` · `blocked` | CD/DVD class Deny_Read/Deny_Write |
| `phones_storage` | `allowed` · `blocked` | WPD class Deny_Read/Deny_Write (charging keeps working) |
| `autorun` | `allowed` · `off` | NoDriveTypeAutoRun=255, NoAutorun=1 |
| `downloads` | `allowed` · `block_malware` · `block_programs` · `block_all` | Chrome / Edge / Brave `DownloadRestrictions` 0/4/1/3; Firefox: locked download dir when `block_all` |
| `uploads` | `allowed` · `blocked` | `AllowFileSelectionDialogs`=0 (Chrome/Edge/Brave/Firefox) |
| `rdp_clipboard` | `allowed` · `text_in` · `blocked` | Terminal Services `fDisableClip`=1 (`blocked`); `CSClipLevel`=1 + `SCClipLevel`=0 (`text_in`, Server 2022 KB5040437+, else `not_supported`) — RDP hosts only (rdp_server, shared_pc) |
| `rdp_drives` | `allowed` · `blocked` | `fDisableCdm`=1 — RDP hosts only |
| `rdp_devices` | `allowed` · `blocked` | `fDisablePNPRedir`=1 — RDP hosts only (smart cards always kept) |
| `clipboard_history` | `allowed` · `off` | `AllowClipboardHistory`=0, `AllowCrossDeviceClipboard`=0 |
| `remote_tools` | `allowed` · `blocked` (+ `items`, `custom`: see "Program lists" below) | AppLocker deny by file name for AnyDesk, TeamViewer, UltraViewer, RustDesk, Chrome Remote Desktop, ToDesk, Splashtop, ScreenConnect, Radmin, VNC, Supremo, Ammyy, AeroAdmin, NoMachine, Parsec, DWService, LogMeIn, Zoho Assist and torrent clients (the agent's catalog), where the Windows edition enforces AppLocker; the program guard ends them within seconds everywhere, renamed or portable copies too (matched by the file's original name and product name, request 141). Since PC Helper 0.7.2 only the ticked programs and the dashboard's own ones (request 143) |
| `wifi_office_only` | `off` · `on` (+ `ssids: [string]`) | `netsh wlan add filter permission=allow ssid=… networktype=infrastructure` + `denyall`; only on PCs with Wi-Fi |
| `tethering` | `allowed` · `blocked` | A phone's internet over USB: device-installation rule for RNDIS/NCM phone adapters; phone adapters set up before are stopped too (`DenyDeviceIDsRetroactive`=1), unless the PC reaches Orbit over an adapter of that kind or it can't be checked (request 141). Until PC Helper 0.7.2 it also did what `hotspot` does |
| `hotspot` | `allowed` · `blocked` | This PC's own mobile hotspot and Internet Connection Sharing: services `icssvc`, `SharedAccess` disabled (added 2026-10-22, request 143; see "Hotspot" below) |
| `cloud_drives` | `allowed` · `blocked` (+ `items`, `custom`) | OneDrive `DisableFileSyncNGSC`=1 (while OneDrive is ticked); Google Drive, Dropbox, MEGA, Box, pCloud, iCloud Drive by name like `remote_tools` |
| `websites` | `block` · `allow` (+ `sites: [string]`, and in the answer `always_allow: [string]`) | Chrome / Edge / Brave `URLBlocklist` + `URLAllowlist` (registry values `1..n`; `allow` = `URLBlocklist\1` = `*` + `URLAllowlist` = sites + always_allow); Firefox `WebsiteFilter\Block` / `Exceptions` (match patterns; `allow` = `<all_urls>`). See "Websites" below |
| `screen_lock` | `off` · minutes `1`–`120` (integer as string, e.g. `"10"`) | `InactivityTimeoutSecs` = minutes × 60 |
| `clipboard_log` | `off` · `metadata` · `preview` | **Record-only** (added 2026-10-12, section 6): no registry value; the engine writes `policy\clipboard-log.json` for the tray's copy-paste report |

Each setting has a **mode**: `off` (Orbit leaves it alone: restores the before-value if it had changed it), `report` (nothing changes; the agent reports what the value is and what *would* change), `enforce`.

### Websites (`websites`, added 2026-10-07; PHASE3-PLAN 9a)
- **Value** `block`: the listed `sites` never open. `allow`: only the listed `sites` open (everything else is blocked). `block` is the first value, but enforcing it with a list still blocks (an enforced empty `block` list blocks nothing). "Stricter" (agent `Test-PolWebsitesStricter`, the Trading PC guard) replaces the value order for this setting: a site added to a `block` list or dropped from an `allow` list is stricter; `block` -> `allow` is stricter; `allow` -> `block` is stricter only when a blocked site overlaps one that was allowed (the same host, or one a subdomain of the other; paths ignored); fewer `always_allow` sites is stricter. The server's "looser" (`restrictions.is_looser`, which needs the unlock right for an exception) is the mirror image: `block` -> `allow` is looser when an allowed site overlaps a site that was blocked.
- **`sites`**: at most 900 patterns (and 100,000 characters together, so the signed answer stays under the agent's 256 KB), each `[http://|https://][.]host[:port][/path]`: a lower-case ASCII host (letters, digits, `-`, dots; punycode for non-ASCII), `site.com` covers its subdomains, a leading dot means that exact host only, an optional port (1-65535) and path; no `*`, no spaces, at most 200 characters. The server saves `*.site.com` as `site.com` and lower-cases scheme and host. The agent's `Test-PolSite` and the server's `text_rules.site_problem` are the same rule. `allow` with mode `enforce` needs at least one site; an enforced `block` with no sites writes nothing.
- **`always_allow`** (answer only, never edited per PC): Orbit itself (`orbit`, `mesh.orbit`) plus the super admin's never-block list (app setting `restrictions.never_block`, at most 50 sites, edited with `PATCH /restrictions/settings {never_block}`). These sites open whatever the list says (block mode: written to the allow list; allow mode: added to it), so a list can never cut a PC off from Orbit or a broker portal. Listed only when the setting's mode is not `off`.
- **Policy answer**: `"websites": {"mode": "enforce", "value": "block", "sites": ["youtube.com"], "always_allow": ["orbit", "mesh.orbit"]}`. `sites` and `always_allow` are part of `policy_version`.
- **Per PC**: a device exception replaces the whole entry (value + `sites`) for that PC, like any setting; the dashboard starts the editor from the group's current list.
- **Agent**: Chrome / Edge / Brave get the lists as registry values `1..n` (type String) under `...\URLBlocklist` and `...\URLAllowlist`; Firefox gets match patterns (`*://*.site.com/*`, scheme and path kept, port dropped) under `WebsiteFilter\Block` and `WebsiteFilter\Exceptions`. Each value is a slot with a before-record, so undo (mode off / report, a shorter list, pause) removes exactly the entries Orbit wrote and puts back a PC's own entry that sat on the same number. An empty block list writes nothing. Report mode changes nothing and says what would change. The reported `actual` is `block` (first URLBlocklist entry is a site), `allow` (it is `*`), `none` (no entry) or `other` (the browsers disagree). The Linux agent has no restriction engine and ignores this setting.
- **Not covered**: other browsers and apps that are not browsers (the firewall's job, Phase 4); a local admin can remove the policy like any block.

### Program lists (`remote_tools`, `cloud_drives`; added 2026-10-22, request 143)
- **Catalog**: one entry per program the dashboard can tick, with a stable key (`anydesk`, `teamviewer`, `chrome_remote_desktop`, `vnc`, `utorrent`, …; `onedrive`, `google_drive`, `dropbox`, `mega`, `box`, `pcloud`, `icloud`). The agent's list (`agent/policy/OrbitPolicy.Common.ps1`, between `# catalog:begin` and `# catalog:end`) is the source of truth for matching: each key has its process / file names, product names (renamed copies) and a group (remote, torrent, cloud). The server keeps the same keys and names (`app/restriction_programs.py`); `tests/test_restriction_programs.py` fails when they differ.
- **`items`** (optional): the ticked keys. Left out = **every program of the PC Helper's catalog** (as before request 143, and a program added to the catalog later is blocked too). The server leaves it out when every program is ticked. `[]` = no built-in program (only `custom`, and for `cloud_drives` no OneDrive policy). A key the PC Helper doesn't know is ignored and reported; a list of the wrong form makes the entry invalid (the last applied state is kept).
- **`custom`** (optional): at most 50 `{"name": "Office VPN tool", "exe": "VPNTool.exe"}`. `name`: 1-64 letters, digits, spaces, `.`, `_`, `-`. `exe`: a plain file name ending in `.exe` (no folder), at most 64 characters, starting with a letter or digit. Windows and Orbit programs are refused by the server (`PROTECTED_EXE`: explorer, svchost, cmd, powershell, mstsc, zabbix_agent2, meshagent, orbit, …) and again by the PC, which also skips any program found in its own Windows folders (System32, SysWOW64, the Windows folder); a skipped one is reported in `errors`. The PC blocks a custom program like a built-in one: an AppLocker deny rule `*\<exe>`, and the program guard ends it by process name or by the file's original name (a renamed copy); there is no product-name match for custom programs.
- **Stricter / looser**: a program ticked or added is stricter (waits for the change window on a Trading PC); one unticked or removed is looser (the server's `is_looser`: an exception that does it needs the unlock right).
- **Policy answer**: `"remote_tools": {"mode": "enforce", "value": "blocked", "items": ["anydesk", "teamviewer"], "custom": [{"name": "Office VPN tool", "exe": "VPNTool.exe"}]}`. Both are part of `policy_version`. The server sends `items` / `custom` only to PCs whose agent reports `hotspot` (PC Helper 0.7.2+); an older PC Helper keeps blocking its whole list.
- **Per PC**: an exception of these settings carries its own `items` / `custom` (it starts from the lists in force).
- **Reports**: what is ended or would be ended names the program (`"what": "AnyDesk (anydesk.exe)"`, `"Office VPN tool (vpntool.exe) (would be blocked)"`); in report mode the setting's `detail` also says `seen running: …`.

### Hotspot (`hotspot`; added 2026-10-22, request 143)
- `tethering` is now only a phone's internet over USB; `hotspot` is the PC's own hotspot / connection sharing.
- **No PC gets weaker**: a profile saved before has no `hotspot` entry and takes tethering's mode and value (server `restrictions.profile_entry`; migration 0039 also writes it into every profile and copies every tethering exception as a hotspot exception).
- **Older servers / older agents**: the server sends `hotspot` (and its unlocks) only to PCs whose agent has reported it. A policy without `hotspot` but with `tethering` (an older server, or the first fetch after the update) makes the PC Helper use tethering's entry for the hotspot, its unlocks included. On the first run after the update the engine also moves the services' before-values from tethering to hotspot and takes tethering's last accepted state as the hotspot's, so nothing is switched back and forth or held back as "stricter".

## 2. Server → PC: `GET /api/agent/policy?device_key=<key>`
Same channel as the update check: pinned HTTPS (Orbit root CA), header `Authorization: Orbit-Agent <update identity>`, which must match the identity the server already holds (never claimed here: 403 `agent_identity_unknown` / `agent_identity_mismatch`), approved agent devices only (else 404 `unknown_device`), rate-limited like the update check.

```json
{
  "format": 1,
  "policy_version": "3f1c0a9e7b2d4c11",        // first 16 hex of SHA-256 over the canonical JSON of settings + unlocks + paused + window
  "generated_at": "2026-10-04T10:00:00Z",
  "profile": "Standard office",                 // the effective profile's name (display only)
  "paused": false,                              // emergency pause: the agent sets every setting to mode "off" (restores before-values)
  "settings": {
    "usb_storage": {"mode": "enforce", "value": "read_only"},
    "wifi_office_only": {"mode": "report", "value": "on", "ssids": ["OFFICE-HO", "OFFICE-BR1"]},
    "screen_lock": {"mode": "enforce", "value": "10"}
    // only settings whose mode is not "off" need to be listed; a missing key = mode "off"
  },
  "unlocks": [ {"id": 12, "setting": "usb_storage", "until": "2026-10-04T12:30:00Z"} ],   // the agent treats that setting as mode "off" until `until` on ITS OWN clock, then re-applies
  "stricter_allowed": true,                    // false on a Trading PC in market hours / outside the change window: the agent applies only changes that LOOSEN (less strict value, mode report/off, unlocks) and keeps the stricter ones pending ("waiting_window")
  "request_token": "5a5a…(64 hex)"             // the tray's "Ask IT for USB access" token (section 5): fresh in every answer, NOT part of policy_version; left out of all-off answers
}
```
- "Stricter" order per setting is the order of the values in §1 (left = loosest), `off` < `report` < `enforce` for modes; for `screen_lock` a smaller number is stricter, `off` loosest.
- The agent caches the last answer (`C:\ProgramData\Orbit\policy\policy.json`, admins only) and keeps enforcing it when the server is unreachable.
- **Signed (security review C8, added 2026-10-05).** The answer on the wire is `{"policy": "<the JSON above, as text>", "sig": "<base64>"}`: `sig` is RSASSA-PKCS1-v1_5 with SHA-256 over the exact UTF-8 bytes of the `policy` string, made with the server's own RSA-3072 key (`app/policy_signing.py`; made on the first start in `ORBIT_POLICY_KEY_DIR`, never served, never in git). The installer stores the public key as `C:\ProgramData\Orbit\policy-pubkey.txt` (admins only; from `GET /api/agent/policy-key?format=json` over the pinned connection, the `update-pubkey.txt` format). The engine verifies `sig` before it parses anything: a missing or bad signature, or no key file, keeps the cached policy and reports state `error` "policy signature not valid"; an unsigned policy is never applied. `-PlanOnly -PolicyFile` may preview a plain file (it changes nothing).
- **The server stops knowing the PC:** after 7 days of 404 / 403 answers (counted from the first; any 200 resets it) the engine restores the PC's own values and reports `stopped` ("this PC is no longer known to Orbit"); a good answer ends it.
- **Unlock end times** use `generated_at`: the engine keeps `clock_skew_seconds` (server time minus PC time, differences under 2 minutes ignored) and compares unlock ends with the PC clock plus that skew, also when offline.

## 3. PC → server: Zabbix item `orbit.policy` (every 5 min, read-only, JSON)

```json
{
  "v": 1,
  "agent": "0.3.0",
  "edition": "Professional",                    // Windows edition (Home → several settings "not_supported")
  "policy_version": "3f1c0a9e7b2d4c11",         // of the policy the agent last APPLIED ("" = none yet)
  "fetched_at": "2026-10-04T10:00:05Z", "applied_at": "2026-10-04T10:00:07Z",
  "paused": false,
  "settings": {
    "usb_storage": {"mode": "enforce", "required": "read_only", "actual": "read_only", "state": "ok", "detail": null},
    "screen_lock": {"mode": "enforce", "required": "10", "actual": "15", "state": "drift", "detail": "InactivityTimeoutSecs is 900"}
  },
  "unlocks": [ {"id": 12, "setting": "usb_storage", "until": "2026-10-04T12:30:00Z"} ],
  "usb_devices": [ {"name": "SanDisk Cruzer 32 GB", "class": "DiskDrive", "storage": true, "vid_pid": "0781:5567"} ],   // present now, at most 50
  "blocked": [ {"at": "2026-10-04T09:58:00Z", "setting": "usb_storage", "what": "SanDisk Cruzer 32 GB"} ],             // since the last run, at most 50
  "errors": [],
  // added 2026-10-05 (all optional / null when unused):
  "last_fetch_at": "2026-10-04T10:00:05Z",      // the last good policy answer
  "policy_age_seconds": 300,                    // how old the policy in force is
  "clock_skew_seconds": null,                   // reported when the PC clock is 5+ minutes off the server's
  "stopped": null,                              // "this PC is no longer known to Orbit" after 7 days of 404 / 403 (§2)
  "last_error": null, "last_run_failed_at": null  // the last failed engine run (every setting not "off" then shows "error")
}
```
**States** (`state`): `ok` · `drift` (actual ≠ required although enforced; the agent re-applies within 15 min) · `conflict` (re-applied 3+ times in 24 h and it keeps changing back) · `restart_pending` · `waiting_window` · `report_only` (mode report; `actual` is the current value, `required` what would be set) · `unlocked` · `not_supported` (edition / Windows version / not an RDP host / no Wi-Fi) · `error` (detail says why) · `off`.

## 4. Backend side (summary; details in docs/api-contract.md "Restrictions")
- Effective setting for a device: device profile → RDP-host profile (`rdp_server` / `shared_pc`) → room → branch → default profile (`PRECEDENCE` in restrictions.py; the RDP-host profile comes before room and branch so a server never takes a profile meant for PCs); device exceptions then replace single settings.
- `stricter_allowed` = not (device is a Trading PC — the "Trading PC" flag or an address on a trading network, the power rule — and (a segment is open now (power.market_open_now) or now is outside the change window: default weeknights 23:45–08:00 IST and weekends)).
- Compliance per device and setting is read from `orbit.policy`; devices on agents older than 0.3.0 show `not_reported`.
- Events: `restriction_drift` (warning; critical after 3 in 24 h), `restriction_unlocked` (info), `usb_blocked` (info).
- **Silent after a drift** (possible tampering): a PC that had a drift, conflict or a real block and then sends no `orbit.policy` for 30 minutes gets state `silent` and one critical `restriction_drift` event (Zabbix agent still alive: a drift or block in the 24 h before its last report counts; the whole PC offline: only a drift or conflict in its last hour, not a block, so a normal shutdown, also right after a blocked pendrive, isn't flagged). Its next report clears it. Thresholds in docs/api-contract.md.

## 5. "Ask IT for USB access" (tray ⇄ server; added 2026-10-05)
The tray app (`Orbit.exe`, the signed-in user, no admin rights) can't read the update identity. So:
- **Server → PC.** Every `GET /api/agent/policy` answer of a device that gets a policy carries `request_token`: 64 lower-case hex, random, **fresh in every answer**, not part of `policy_version`. The server keeps only SHA-256 hashes: the newest and the one before it (both are accepted). An all-off answer (retired, Pending, Linux) has no token and the stored one is deleted. The token only proves "someone on this PC": it can ask IT, nothing else.
- **Policy engine (SYSTEM)** after each run writes two files in `C:\ProgramData\Orbit\policy\` that **Users may read** (protected ACL: SYSTEM + Administrators full control, Users read; the policy folder gets "Users: traverse" like the data folder). Never in `state.json`, the log or `orbit.policy`.
  - `request-token.txt`: the token. Written after a fresh answer that has one; removed after a fresh answer without one; kept while the server is unreachable (the cached policy is in force). `-RestoreAll` removes it.
  - `usb-status.json`:
    ```json
    {"v": 1, "updated_at": "2026-10-05T09:00:00Z", "device_key": "…", "dashboard": "https://orbit:8443",
     "usb": {"mode": "enforce", "value": "blocked", "state": "ok"},   // what is in force for usb_storage (before unlocks)
     "can_request": true,                                             // enforce + read_only / company_only / blocked, not paused, not not_supported / error
     "unlocked_until": null}                                          // or the end of an active usb_storage unlock (UTC)
    ```
- **Tray.** Menu item **Ask IT for USB access…** only while `can_request` and not unlocked now (while unlocked: "USB unlocked until 14:30"). Window: reason (3–200 characters) + how long (30, 60, 120 or 240 minutes) →
  `POST /api/agent/usb-requests {device_key, username, reason, minutes}` with header `Authorization: Orbit-Request <token>` over the pinned HTTPS of Orbit Setup (Orbit root CA from `C:\Program Files\Orbit\orbit-root-ca.crt`, TLS name `orbit`, the address from `dashboard`). Answer `201 {id, state: "pending", minutes, created_at, expires_at, decided_at, note, until, active, poll_seconds: 30}`. Then `GET /api/agent/usb-requests/{id}` (same header) every 30 s for up to an hour: `approved` (`until`, `active`, IT's optional `note`), `declined` (`note`), `expired` (nobody answered within the hour). On 403 `request_token_invalid` the tray reads the file again once.
- **Rules (server).** 401 `request_token_required` (no / malformed header), 403 `request_token_invalid`, 404 `unknown_device` / `unknown_request`, 409 `not_applicable` (no policy for this PC), 409 `usb_not_blocked`, 409 `already_unlocked`, 422 (minutes not one of the four, or above the unlock limit; reason under 3 characters), 429 `too_many_open` (3 open requests per device), 429 `daily_limit` (10 per device in 24 hours), 429 `too_many_requests` (6 tries per device key in 10 minutes; 40 status checks per request in 10 minutes). Event `usb_access_requested` (info) once per request. The messages are written for the PC user (the tray shows them as they are).

## 6. The copy-paste report's setting `clipboard_log` (record-only; added 2026-10-12)
`clipboard_log` blocks nothing: it tells the tray app's copy-paste report what to keep (`docs/clipboard-report.md`).
- **Values.** `off` (nothing is recorded) · `metadata` (time, user, app, window title, type, size, SHA-256 of copied text, file names and sizes; **the default**) · `preview` (also the first 100 characters of copied text).
- **Modes.** Only `enforce` sets the value. `off` and `report` keep the default (`metadata`); `report` says what would change ("would change: the copy report from 'metadata' to 'preview'"). An unlock or the emergency pause also brings back the default. Unlocking it is refused (409 `nothing_to_unlock`: it blocks nothing).
- **Never stricter.** A change is applied at once, also on a Trading PC in market hours (`stricter_allowed` false): it changes nothing for the user.
- **Engine → tray.** After every run the engine writes `C:\ProgramData\Orbit\policy\clipboard-log.json` (readable for Users, like `usb-status.json`): `{"v": 1, "mode": "metadata", "updated_at": "…"}`. `-RestoreAll` removes it. The tray reads it every minute; a missing or unreadable file means `metadata`.
- **Report.** `orbit.policy` lists `clipboard_log` like every setting (`actual` = the mode in the file); a file that differs from an enforced value is `drift`.
- **Only to agents that know it.** The server puts `clipboard_log` (and an unlock of it) into a device's policy only after that device's `orbit.policy` has reported it once (an engine with the copy report reports it, mode `off` too). Older engines never see it, so they never log "unknown setting".
- **Backend check.** A record's preview is stored only while the device's effective `clipboard_log` is `preview` (enforced); otherwise it is dropped on arrival.