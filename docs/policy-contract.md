# Orbit — Phase 3 restriction policy contract (agent ⇄ server)

*Fixed 2026-10-04 by the lead, so the agent engine (agent 0.3.0) and the backend are built in parallel against one format. Plan and reasons: `docs/project/PHASE3-PLAN.md`. Built with the plan's default answers (§13) because the user said "start" without answering; everything is changeable on the dashboard.*

## 1. Settings (the fixed list; the agent ignores and reports anything else)

| Key | Values (`value`) | Windows mechanism (agent-owned, PHASE3-PLAN §4–6, §9) |
|---|---|---|
| `usb_storage` | `allowed` · `no_execute` · `read_only` · `company_only` · `blocked` | RemovableStorageDevices Removable Disks class Deny_*; `company_only` = read only + BitLocker To Go write rule; Home edition: USBSTOR/UASPStor Start=4 for `blocked` only, else `not_supported` |
| `cd_dvd` | `allowed` · `blocked` | CD/DVD class Deny_Read/Deny_Write |
| `phones_storage` | `allowed` · `blocked` | WPD class Deny_Read/Deny_Write (charging keeps working) |
| `autorun` | `allowed` · `off` | NoDriveTypeAutoRun=255, NoAutorun=1 |
| `downloads` | `allowed` · `block_malware` · `block_programs` · `block_all` | Chrome / Edge / Brave `DownloadRestrictions` 0/4/1/3; Firefox: locked download dir when `block_all` |
| `uploads` | `allowed` · `blocked` | `AllowFileSelectionDialogs`=0 (Chrome/Edge/Brave/Firefox) |
| `rdp_clipboard` | `allowed` · `text_in` · `blocked` | Terminal Services `fDisableClip`=1 (`blocked`); `CSClipLevel`=1 + `SCClipLevel`=0 (`text_in`, Server 2022 KB5040437+, else `not_supported`) — RDP hosts only (rdp_server, shared_pc) |
| `rdp_drives` | `allowed` · `blocked` | `fDisableCdm`=1 — RDP hosts only |
| `rdp_devices` | `allowed` · `blocked` | `fDisablePNPRedir`=1 — RDP hosts only (smart cards always kept) |
| `clipboard_history` | `allowed` · `off` | `AllowClipboardHistory`=0, `AllowCrossDeviceClipboard`=0 |
| `remote_tools` | `allowed` · `blocked` | AppLocker deny by publisher/name for AnyDesk, TeamViewer, UltraViewer, RustDesk, torrent clients (fixed list in the agent); no AppLocker: the agent ends the process and reports it |
| `wifi_office_only` | `off` · `on` (+ `ssids: [string]`) | `netsh wlan add filter permission=allow ssid=… networktype=infrastructure` + `denyall`; only on PCs with Wi-Fi |
| `tethering` | `allowed` · `blocked` | services `icssvc`, `SharedAccess` disabled; device-installation rule for RNDIS/NCM phone adapters |
| `cloud_drives` | `allowed` · `blocked` | OneDrive `DisableFileSyncNGSC`=1; Google Drive / Dropbox by name like `remote_tools` |
| `screen_lock` | `off` · minutes `1`–`120` (integer as string, e.g. `"10"`) | `InactivityTimeoutSecs` = minutes × 60 |

Each setting has a **mode**: `off` (Orbit leaves it alone: restores the before-value if it had changed it), `report` (nothing changes; the agent reports what the value is and what *would* change), `enforce`.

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
  "stricter_allowed": true                     // false on a Trading PC in market hours / outside the change window: the agent applies only changes that LOOSEN (less strict value, mode report/off, unlocks) and keeps the stricter ones pending ("waiting_window")
}
```
- "Stricter" order per setting is the order of the values in §1 (left = loosest), `off` < `report` < `enforce` for modes; for `screen_lock` a smaller number is stricter, `off` loosest.
- The agent caches the last answer (`C:\ProgramData\Orbit\policy\policy.json`, admins only) and keeps enforcing it when the server is unreachable.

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
  "errors": []
}
```
**States** (`state`): `ok` · `drift` (actual ≠ required although enforced; the agent re-applies within 15 min) · `conflict` (re-applied 3+ times in 24 h and it keeps changing back) · `restart_pending` · `waiting_window` · `report_only` (mode report; `actual` is the current value, `required` what would be set) · `unlocked` · `not_supported` (edition / Windows version / not an RDP host / no Wi-Fi) · `error` (detail says why) · `off`.

## 4. Backend side (summary; details in docs/api-contract.md "Restrictions")
- Effective setting for a device: per setting, the most specific of device exception → device profile → room → branch → default profile; plus the RDP-host profile for `rdp_server` / `shared_pc` when none is assigned more specifically.
- `stricter_allowed` = not (device is a Trading PC — the "Trading PC" flag or an address on a trading network, the power rule — and (a segment is open now (power.market_open_now) or now is outside the change window: default weeknights 23:45–08:00 IST and weekends)).
- Compliance per device and setting is read from `orbit.policy`; devices on agents older than 0.3.0 show `not_reported`.
- Events: `restriction_drift` (warning; critical after 3 in 24 h), `restriction_unlocked` (info), `usb_blocked` (info).
