# Orbit API contract (v0.1)

This contract is shared by the backend (`backend/`) and the frontend (`frontend/`). Change it here first, then update both sides.

## Conventions
- **Base path:** `/api`. JSON keys use `snake_case`. Timestamps are ISO-8601 strings in UTC (`2026-09-25T04:12:00Z`). IDs are integers.
- **Auth:** a session cookie `orbit_session` (httpOnly, SameSite=Strict, Secure outside dev) that holds a signed JWT. The browser never reads it.
  - Every route needs a session, except:
    - `POST /api/auth/login`, `GET /api/auth/options` (what the sign-in page offers) and `GET /api/health`;
    - the PC's own routes with its update identity: `/api/agent/update-check`, `/api/agent/report`, `/api/agent/files/*`, `/api/agent/details` (see "Agent updates", "Orbit Setup"), `POST /api/agent/push` (see "Live updates");
    - the PC's routes with a one-time job token: `GET /api/agent/packages/download`, `POST /api/agent/screenshots`;
    - `GET /api/agent-installer/download?token=` (a 1-hour link);
    - Orbit Setup's `/api/setup/*`: the install code is the key; `download-info` and `Orbit-Setup.exe` are public for the `/get` page.
- **Errors:** HTTP status plus `{"detail": "human readable message", "code": "machine_code"}`.
- **Lists:**
  - Paged lists return `{"items": [...], "total": 123}`.
  - Query params `limit` (default 100, max 500) and `offset`.
- **Freshness:** every live-data response carries `"as_of": "<timestamp>"`. The UI shows it and marks data stale after 3 minutes.
- **Permissions:** a missing permission gives `403` with code `forbidden`. When a staff user has a scope, out-of-scope objects are simply left out of lists, and `GET` by id returns `404`.
- **Temporary passwords:** while the user's `must_change_password` is true, every route except `GET /auth/me`, `POST /auth/logout` and `POST /auth/change-password` returns `403 {code:"password_change_required"}`.
- **Writes from browsers (CSRF):**
  - `POST`/`PATCH`/`PUT`/`DELETE` with an `Origin` header must come from the request's own host (for example `https://orbit:8443` or `https://<host-ip>:8443`) or from `ORBIT_ALLOWED_ORIGINS` / `ORBIT_CORS_ORIGINS`. Otherwise: `403 {code:"bad_origin"}`. A request without `Origin` is refused the same way when `Sec-Fetch-Site` is `cross-site` or `same-site`.
  - A request body must be JSON (`Content-Type: application/json`), otherwise `415 {code:"unsupported_media_type"}`. Three exceptions, each only with its own types (`middleware.py` `BINARY_UPLOADS`): `POST /api/software/upload` (`application/octet-stream`, an installer from a super admin), `POST /api/agent/screenshots` (`application/octet-stream`, `image/jpeg`, `image/png`, a PC with a one-time token) and `POST /api/agent-updates/releases` (`application/octet-stream`, a signed release bundle from a super admin); plus the file explorer's `POST /api/devices/{id}/files/sessions/{sid}/upload` (`application/octet-stream`, `middleware.py` `FILES_UPLOAD`, see "Files"). The `Origin` check still applies to all of them.
- **Response headers on `/api`:** `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cross-Origin-Opener-Policy: same-origin`, `Cache-Control: no-store` and a `Content-Security-Policy` of `default-src 'none'; frame-ancestors 'none'; base-uri 'none'`. Unexpected server errors return `500 {code:"server_error"}` with no details.
- **API docs:** `/api/docs` and `/api/openapi.json` exist only when `ORBIT_ENV` is not `prod`.

## Enums
```
device_type     = "pc" | "server" | "rdp_server" | "shared_pc" | "rdp_client" | "firewall" | "switch" | "printer" | "other" | "unknown"
                  // shared_pc = a Windows Server desktop that several people use (not a rack RDP server)
network_purpose = "trading" | "internet" | "office" | "branch" | "management" | "unknown"
device_state    = "pending" | "approved" | "retired"
online_state    = "online" | "offline" | "unknown"
internet_state  = "internet_ok" | "lan_only" | "offline" | "unknown"
health          = "ok" | "warning" | "critical" | "unknown"
session_state   = "active" | "idle" | "disconnected"
line_kind       = "exchange" | "internet" | "broadband"   // exchange = trading line; "leased" is accepted on input = internet
segment         = "NSE" | "BSE" | "MCX" | "NCDEX"
pair_state      = "ok" | "degraded" | "backup" | "lost" | "unknown"
line_state      = "up" | "degraded" | "down" | "unknown"
firewall_brand  = "fortigate" | "sophos"
role            = "super_admin" | "staff"
permission      = "devices.view" | "devices.manage" | "rdp.view" | "lines.view" | "firewalls.view"
                | "networks.view"
                | "remote.view" | "remote.control" | "remote.screenshot"                     // phase 2, group "Remote"
                | "power.control"                                                            // phase 2, group "Power"
                | "scripts.run" | "software.install"                                         // phase 2, group "Scripts and software"
                | "devices.install"                                                          // phase 2b, group "Devices": install codes, installer downloads
                | "power.schedule"                                                           // phase 2b, group "Power": power schedules
                | "messages.send"                                                            // phase 2b, group "Remote"
                | "updates.install"                                                          // phase 2b, group "Scripts and software"
                | "reports.work_hours" | "reports.app_usage" | "reports.compliance"          // phase 2b, group "Reports"
                | "reports.clipboard"                                                        // the copy-paste report, group "Reports"
                | "firewall.control" | "audit.view"
```
`super_admin` implicitly has every permission, plus user management. At most **2** active super admins can exist. The catalog with labels and groups is `GET /permissions` (`backend/app/permissions.py`).
- Migration `0015` gave `devices.install` to everyone who had `devices.manage`, and `power.schedule` to everyone who had `power.control`, so nobody lost anything when they were split off.
- `remote.connect` was renamed `remote.control` (migration 0013 rewrites stored rights). For one release `remote.connect` is still accepted on input (`POST /users`, `PATCH /users/{id}`) and stored as `remote.control`; responses never contain it.
- Managing the script and software library is super admin only (not a right). Every control action also needs the device in the user's manage scope and a fresh step-up (see "Control actions").

## Auth
| Method | Path | Body | Returns |
|---|---|---|---|
| POST | `/auth/login` | `{username, password, totp_code?, remember?: bool}` | `200 {user: User}` and sets the cookie (see "Remember me" below). If 2FA is on and no code was sent: `401 {code:"totp_required"}`; the dashboard sends `remember` again with the code. Bad login: `401 {code:"invalid_credentials"}`. Audit `auth.login` with `{remember: bool}` (what was granted). |
| POST | `/auth/logout` | – | `204` (also allowed while `must_change_password`) |
| GET | `/auth/me` | – | `User` (also allowed while `must_change_password`) |
| POST | `/auth/change-password` | `{current_password, new_password}` | `204`. Wrong current password: 400 `wrong_password`. Same as the current one: 400 `same_password`. Clears `must_change_password`. Other sessions are logged out; this browser gets a fresh cookie of the same kind (remembered or not). |
| POST | `/auth/totp/setup` | – | `{secret, otpauth_uri}` (not active until verified). **Super admins only** (403 `forbidden` for staff; `/auth/totp/enable` too). 409 `totp_already_enabled` when 2FA is on (turn it off first). Disable works for anyone who has it on. |
| POST | `/auth/totp/enable` | `{code}` | `204` |
| POST | `/auth/totp/disable` | `{password}` | `204`. Wrong password: 400 `wrong_password`. |
| POST | `/auth/step-up` | `{password}` or `{totp_code}` (exactly one) | "Confirm it's you". `200 {expires_at}` and sets the cookie `orbit_stepup`. Wrong password: 400 `wrong_password`; wrong or reused code: 400 `invalid_totp`; `totp_code` without 2FA on: 400 `totp_not_enabled`; both or neither: 422. Audit `auth.step_up` / `auth.step_up_denied` (`{method, reason}`) / `auth.step_up_locked`. |
| GET | `/auth/step-up` | – | `{active: bool, expires_at\|null, methods: ("password"\|"totp")[]}` — `totp` only for a super admin with 2FA on. |
| GET | `/auth/options` | – | **No session needed** (the sign-in page reads it). `{allow_remember: bool, remember_days: int, remember_idle_days: int, session_hours: int}`. A remembered session lasts `remember_days` at most and ends after `remember_idle_days` (default 3) without a request; its cookie carries the last use (`lu` claim) and is renewed at most once an hour (security review C17). |
| PATCH | `/auth/options` | `{allow_remember?: bool, remember_idle_days?: int (1-30)}` | Super admins + step-up (staff: 403 `forbidden`). Same shape as GET. Audit `auth.options` with `{allow_remember?: {from, to}, remember_idle_days?: {from, to}}` (only what changed). Settings → Sign-in. |

- **Remember me ("Remember me on this computer" on the sign-in page):**
  - Not ticked (default): `orbit_session` has no Max-Age/Expires, so it ends when the browser closes; the token inside still expires after `ORBIT_SESSION_HOURS` (12).
  - Ticked: a persistent cookie with Max-Age `ORBIT_REMEMBER_DAYS` days (default 7, allowed 1–30) and a token of the same length carrying the claim `rem: true`.
  - Unchanged either way: httpOnly, SameSite=Strict, Secure outside dev, the 5-minute step-up for sensitive actions, and `session_version` (logout, a password change and an admin's reset end remembered sessions too).
  - App setting `auth.allow_remember` (default on). Off: the sign-in page hides the box, the server ignores `remember: true`, and sessions with `rem: true` stop working at once (401 `not_authenticated`), so a shared PC or RDP server doesn't stay signed in.

- **Step-up ("confirm it's you"):** sensitive actions answer `403 {code:"step_up_required", detail:"Confirm it's you: enter your password"}` without a fresh confirmation. The dashboard then opens one password dialog (shared by all waiting requests) and sends each request again once.
  - Needed for: a super admin changing another super admin (see Users), agent update actions that push code (see Agent updates), identity decisions on a device, and every Phase 2 control action.
  - Cookie `orbit_stepup`: httpOnly, SameSite=Strict, Secure outside dev, path `/api`, max-age 300 s. It holds a signed token (own key, audience `orbit:step-up`) bound to the user id, their `session_version` and a hash of this browser's session cookie, so it ends with logout, a password change, a new sign-in in this browser, or after 5 minutes, and never works in another browser. Session tokens carry a random `jti`, so two sign-ins in the same second differ.
  - A 2FA code works once (the same replay guard as sign-in).
- **Lockout:** 5 failures for the same username and "bucket" within 5 minutes lock it for 5 minutes (`429 too_many_attempts` with `Retry-After`). Wrong passwords on `change-password`, `totp/disable`, `step-up` (password or code) and `users/{id}/reset-password` (the admin's own password) count towards the same lock.
  - **Bucket:** a browser that signed in as that username before sends the known-browser cookie `orbit_device` (httpOnly, SameSite=Strict, Secure outside dev, path `/api`, 180 days, a signed token with the username and a random id; set on every successful login, kept on logout). Its failures are counted on their own. All other browsers share the bucket of their IP, which behind the VirtualBox NAT is one IP for everybody. So someone guessing passwords can lock unknown browsers out, but not the real user's own browser.
  - The cookie is never a login: it can't open a session, and a session cookie can't pass as it (separate signing key).
- **2FA codes:** a code is accepted at most once. Reusing a code that already logged someone in gives 401 `invalid_totp`.

```
User = {
  id, username, full_name, designation, role, is_active, totp_enabled,
  must_change_password: bool,         // true after an admin set the password (new account or reset)
  permissions: permission[],          // effective (super_admin → all)
  scope: { all: bool, branch_ids: int[], room_ids: int[] },
  last_login_at: ts|null, created_at: ts
}
```

## Users (staff) (super_admin only)
| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/users` | – | `{items: User[], total}` |
| POST | `/users` | `{username, full_name, designation, role, password, permissions, scope}` | `201 User` |
| PATCH | `/users/{id}` | any of `{full_name, designation, role, permissions, scope, is_active}` | `User` |
| POST | `/users/{id}/reset-password` | `{new_password, admin_password}` | `204`. The acting admin re-enters **their own** password (400 `wrong_password`; failed attempts are audited as `user.reset_password_denied`). You can't reset your own password here: 409 `cannot_modify_self`, so use change-password. The target user is logged out everywhere. |
| GET | `/permissions` | – | `[{key: permission, label, group, phase}]` (the catalog for the UI checkboxes) |

Rules:
- Passwords must be at least 10 characters.
- The password given in `POST /users` and in `reset-password` is temporary: the user gets `must_change_password: true` and must choose a new one at the next sign-in.
- The first super admin created at start-up (`ORBIT_BOOTSTRAP_ADMIN_*` or the dev default) also gets `must_change_password: true`, except when `ORBIT_DATA_SOURCE=demo`.
- A user can't deactivate or demote themselves.
- Creating a 3rd active super admin gives `409 {code:"super_admin_limit"}`.
- **Super admin accounts (security review D2):** `POST /users` with `role: "super_admin"`, and a `PATCH /users/{id}` that really changes something on another super admin's account or makes someone super admin (deactivate, demote, rights, access, name, designation), need a step-up (`403 step_up_required`). Each raises a warning event `admin_account_changed` ("Super admin admin changed boss2: deactivated, designation"). A PATCH that changes nothing, and edits of your own name, need none. A password reset of a super admin keeps its own `admin_password` check and raises the same event. Validation (404, 409, 422) comes before the step-up.

## Overview
`GET /overview` →
```
{
  as_of,
  systems:      { total, online, offline },          // pcs + servers + rdp_servers + shared_pcs + rdp_clients (approved);
                                                     // agentless RDP clients without a session are neither online nor offline
  rdp_servers:  { total, online, offline, sessions_active, sessions_idle, sessions_disconnected,
                  hosts_by_type: { device_type: int } },   // RDP hosts (dashboard wording "RDP hosts"): approved rdp_servers
                // and shared_pcs, plus pcs / servers while they host sessions from other machines. total/online/offline count
                // all of them; hosts_by_type splits total, e.g. {"rdp_server": 20, "shared_pc": 1}. Sessions = open RDP sessions.
  internet:     { internet_ok, lan_only, offline, unknown, lan_only_expected },
                // lan_only = LAN only where internet is expected (a warning);
                // lan_only_expected = LAN only on devices whose IPs are all in trading networks (normal, neutral)
  lines:        { total, up, degraded, down,
                  exchange: { total, up, degraded, down },   // trading lines
                  internet: { total, up, degraded, down } }, // internet leased + broadband
  firewalls:    { total, ok, warning, critical, unknown },
  pending_devices: int,       // PCs that asked to join themselves (agent / Orbit Setup / PC Helper): not discovered_by "rdp", not unknown
  rdp_pending_devices: int,   // pending PCs Orbit only saw through Remote Desktop sessions (discovered_by "rdp")
  unknown_devices: int,
  branches: [ { id, name, code, online, total } ],
  recent_events: Event[]   // latest 20
}
Event = { id, at, severity: "info"|"warning"|"critical", kind, title, device_id|null, line_id|null, firewall_id|null,
          outcome|null }   // what happened since, e.g. "approved" / "retired" on a "… waiting for approval" new_device event
                           // (the stored event is history and is not changed)
```
`GET /overview/orbit-server` (super admin; cached 60 s; request 148, the Overview's "Orbit server" card) →
```
{ as_of, level: "ok"|"amber"|"red"|"unknown",   // the worst of the levels below
  vm: { cpu_percent|null, cpus|null, ram_used_gb, ram_total_gb, ram_percent, disk_used_gb, disk_total_gb, disk_free_percent,
        cpu_level, ram_level, disk_level },       // amber/red: CPU > 85/95 %, RAM > 80/90 %, disk free < 20/10 %
  databases: [ { name: "Orbit"|"Zabbix", size_mb } ],   // Zabbix only when the orbit DB role may read its size
  host: { device_id|null, hostname|null,                // the PC with settings.firewall_source_ip, from its PC Helper inventory
          drives: [ { name: "C:", free_gb, total_gb, level } ] } }   // amber/red: free < 30/15 GB
```
A red level raises a critical alert in the "Orbit health" group (rule `health.orbit_server`) and closes it when the level recovers. `RunView`/automatic-update runs (`/agent-updates` → `auto`) carry `pending` (PCs of `devices` still in Pending).

`device_id` of an event about an RDP-connected PC record that was merged into its agent device (`hardware.discovery.superseded_by`) is that agent device's id, when the user can see it (the stored event keeps the old id).
The live refresh (online/offline, RDP sessions, logons, lines) runs lazily from requests at most every `ORBIT_REFRESH_SECONDS` (30), and in zabbix mode also in the background at that interval, so events are recorded when nobody has the dashboard open. A `device_offline` event's `at` is when the device's data stopped (its last agent ping, else its last `last_seen_at`), not when Orbit noticed; it is never before the device's previous online/offline event. `device_online` is dated when Orbit sees the data again.
Event kinds: `device_offline`, `device_online`, `line_down`, `line_up`, `room_switch_suspect`, `new_device`, `firewall_health`, `duplicate_device` (critical: "Two agents claim to be <name>: <host A> and <host B>"), `mesh_link_changed` (warning: a new MeshCentral node id waits for an admin), `ip_changed` (info: a server / RDP server / shared PC got a new primary IP), `admin_account_changed` (warning, no device), `admin_added` (warning: a new local admin account on a PC, Phase 2b), `device_moved` (info: moved on the PC by a local admin through the tray's "Change details"; before 0.2.6 only), `room_change_requested` (info, 0.2.6: an approved PC's room change from the PC waits for IT), `setup_identity_mismatch` (warning, 0.2.6: an Orbit Setup enrollment with another update identity than the PC's), `setup_code_guessing` (warning, 0.2.6: the wrong-install-code budget ran out; at most hourly), `power_rule_cleared` (warning: "never switch off" or "Trading PC" cleared), and for trading lines `exchange_on_backup` (warning), `exchange_lost` (critical), `exchange_restored` (info). Trading-line events are critical/warning only inside the market hours of the segments carried, `info` outside them; a single-line group raises `line_down` / `line_up` with the same rule.

## Hierarchy
- `GET /tree` → `[Branch]`, where
  - `Branch = {id, name, code, is_head_office, rooms: Room[], online, total}`
  - `Room = {id, branch_id, name, code, online, total}`
- `POST /branches {name, code, is_head_office}` · `PATCH /branches/{id}` · `DELETE /branches/{id}[?with_empty_rooms=true]`
  - 409 `not_empty` if the branch has rooms. With `with_empty_rooms=true` its rooms are deleted too, but only when none of them holds a device (pending or approved); the 409 detail then names the rooms and counts.
- `POST /rooms {branch_id, name, code, kind?}` · `PATCH /rooms/{id} {name?, code?, branch_id?, kind?}` (`kind`: `office` (default) | `trading` | `server` | `other`, what the room is for, used by PC placement; room rows in `GET /tree` and the room routes also carry `kind` and `ip_ranges`, the number of IP ranges; a new `branch_id` moves the room and its devices; 409 `code_exists` if the code is taken there) · `DELETE /rooms/{id}` (409 `not_empty` while it holds devices)
- These routes need `devices.manage`.
- Scope: branch writes need the "all branches" scope (403 `forbidden` otherwise). Room writes need the room's branch, and the target branch when moving a room, to be fully in the user's scope (`branch_ids`); a branch or room the user can't see gives 404.

## Devices
`GET /devices?branch_id=&room_id=&type=&online=&internet=&state=approved&q=&unassigned=&limit=&offset=` (`unassigned=true`: devices with no room; only users with the "all branches" scope can see those) → `{items: DeviceSummary[], total, as_of}`
- `internet=` takes an `internet_state` or `lan_only_expected`. `lan_only` lists only devices where internet is expected; `lan_only_expected` lists the LAN-only devices on trading networks (same split as `/overview`).
- `not_reported=antivirus|updates`: the devices behind the Security page's "not reported" numbers (same device set as `/security`, same rule: no `security.antivirus`, or no `security.windows_update.pending_count`). Anything else: 422.
- `antivirus=ok|outdated|off|none|not_reported` and `activation=licensed|not_licensed|unknown`: the device list's Antivirus / Windows activation filters. Only Windows devices with the Orbit agent match (the `/security` device set, any state); switches, printers and agentless PCs never do. `not_licensed` = `unlicensed`, `grace` or `notification`; `unknown` = not reported yet (agent before 0.2.1) or the check failed. Same rules as `/security` (`risk.antivirus_state`, `risk.activation_group`). Anything else: 422.
- The list is sorted in the browser (the dashboard loads up to 500 rows), so the new columns need no server-side sort.
- `network=192.168.72.0/24`: devices with **any** address in that network (`primary_ip` or any `ips[]` entry), the same rule as the Networks page's `devices_total` / `devices_online` (a row there links here). A host address is widened to its network; not a network: 422 `validation_error`.
- `sort=data_today|data_7d|data_30d`: most data used first (download + upload of that `data_*` field), devices without data last, hostname order within a tie; applied before `offset`/`limit`. Without `sort`: hostname order. Anything else: 422. (The dashboard's "Data today" column and the `/devices?sort=data_today` preset sort in the browser the same way.)

```
DeviceSummary = {
  id, hostname, serial, type, state, online, internet, health,
  branch_id|null, room_id|null, branch_name|null, room_name|null,
  primary_ip|null, os_name|null, logged_in_user|null,
  uptime_seconds|null, last_seen_at|null, last_input_at|null,
  rx_bps|null, tx_bps|null,          // current network usage
  sessions_count|null,               // open RDP sessions on it: rdp_server / shared_pc always (0 = none), a pc / server
                                     // only while it hosts sessions from other machines; null otherwise
  users_count|null,                  // logged-in user sessions now (agent item orbit.users); null = unknown / no agent data
  guessed_kind|null,                 // scan-found devices only: printer|windows|camera|network_device|linux|web_device|unknown
  discovery_listed_at|null,          // scan-found devices only: the last scan that still listed it (a PC's neighbour
                                     // table keeps old "stale" entries for days); last_seen_at = last confirmed answer
  discovered_by,                     // "agent" | "scan" | "manual" | "rdp" ("rdp" = agentless PC seen only as an RDP client)
  serves_branch_id|null, serves_branch_name|null,   // server/rdp_server: the branch whose PCs use it
  serves_room_id|null, serves_room_name|null,       // …and the default room for its new RDP clients
  rdp_multi_branch: bool,            // RDP client that uses servers of two or more branches
  placement_note|null,               // why the placement rule left an RDP client where it is; on a pending agent
                                     // device that replaced a placed RDP-connected PC: "Was in <branch> → <room> as an RDP-connected PC"
  suggested_room_id|null,            // that record's room: the Pending page pre-selects it (approval stays manual)
  internet_expected: bool,           // false when every IP is in a trading network (management IPs are neutral):
                                     // internet "lan_only" is then normal and shown neutral ("LAN only (expected)");
                                     // the Zabbix "LAN only" trigger (tag scope=internet) doesn't count in health
  type_guess: device_type|null,      // agent devices: Orbit's guess from OS, chassis and users (Pending page)
  type_guess_reason|null,            // e.g. "Rack chassis, 3 RDP users", "Desktop chassis with Windows Server, 3 users seen"
  // Optional device-list columns (orbit.inventory / orbit.security); null = not reported or not collected:
  manufacturer|null, model|null,     // brand + model; firmware fillers ("Default string", "System manufacturer") → null
  cpu|null, ram_gb|null,
  storage_total_gb|null, storage_free_gb|null,   // sums of the fixed disks (hardware.disks)
  antivirus: { state: "ok"|"outdated"|"off"|"none"|"not_reported", name|null }|null,
                                     // Windows agent devices only (null for switches, printers, agentless PCs);
                                     // none = security report without an antivirus product; not_reported = no report
  windows_activation: { status: activation_status, channel|null }|null
                                     // Windows agent devices that reported it (agent 0.2.1+); null otherwise
  monitors_count|null,               // connected monitors: the EDID count (hardware.monitors) when it has entries,
                                     // else the most screens any signed-in session reports (DeviceUser.screens),
                                     // else null (the "Monitors" column; the list filter "2 or more" runs in the browser)
  data_today: DataTotals|null,       // data used (ALL traffic of the network cards, see "Data used"), IST today;
  data_7d: DataTotals|null,          // the last 7 IST days incl. today; the last 30 days incl. today;
  data_30d: DataTotals|null,         // null = no data (agentless, switches, printers, not worked out yet), never 0
  data_first_day: "YYYY-MM-DD"|null  // first IST day with data in those 30 days; later than a period's first day =
                                     // the history is shorter (a new PC): data_7d / data_30d cover only the days since
}
DataTotals = { rx_bytes, tx_bytes }  // received (download) and sent (upload) bytes
activation_status = "licensed" | "unlicensed" | "grace" | "notification" | "unknown"
                                     // Windows LicenseStatus 1 | 0 | 2,3,4,6 | 5 | anything else / check failed

DeviceDetail = DeviceSummary + {
  windows_activation: { status, channel|null, status_code|null, product|null, partial_key|null }|null,
                                     // channel: Retail | OEM | Volume KMS | Volume MAK | Volume KMS host | Evaluation;
                                     // status_code: LicenseStatus 0-6; partial_key: last 5 characters only (never the full key)
  hardware: { manufacturer, model, cpu, cpu_cores, ram_gb, disks: [{name, size_gb, free_gb, media}], bios_serial,
              chassis },             // rack | server | desktop | laptop | vm | other | unknown; "" from an older agent
  os: { name, version, build, install_date|null, last_boot_at|null },
  ips: [{ interface, ip, prefix, mac, gateway|null, dhcp: bool }],
  open_ports: [{ proto: "tcp"|"udp", port, address, process }],
  software: [{ name, version, publisher, installed_on|null }],
  security: { antivirus: {name, enabled, up_to_date}|null, windows_update: {pending_count, last_installed_at|null}|null },
  risky_ports: RiskyPort[],          // open_ports entries that match a risk rule (see Security)
  risky_software: RiskySoftware[],   // installed programs that match a risky-software rule (see Security)
  security_issues: SecurityIssue[],  // most severe first
  sessions: RdpSession[],            // open RDP sessions on this machine (server_id = id) and those it opened elsewhere
  session_history: RdpSession[],     // latest 20 ended ones of both kinds
  session_host: bool,                // an RDP host: rdp_server / shared_pc, or a pc / server hosting sessions now
                                     // (its remote.rdp_address is also set when it runs Windows Server)
  users: DeviceUser[],               // everyone logged in on this machine now, busiest CPU first (see below)
  users_totals: UsersTotals|null,    // null = no fresh orbit.users data (no agent, offline, older agent)
  last_logons: LogonEvent[],         // latest 10 logon events of this device (see Login history)
  remote: { mesh_node_id|null, rdp_address|null,
            mesh: { linked: bool, node_seen: bool, online: bool|null, reason|null } },
                                     // remote control through MeshCentral, see "MeshCentral link and remote sessions"
  zabbix_host_id|null, agent_version|null, notes|null,
  switch: Switch|null,               // type=switch with port data, else null
  connected_switch_port: { switch_id, switch_name, port_name }|null,  // the managed switch port this device's MAC is on
  view_only: bool,                   // true when the user sees this server only because it serves one of their branches
  retired_at|null,                   // state "retired" only
  replaced_by: { id, hostname, discovered_by }|null,  // a retired RDP-connected PC record: the device that took it over
  identity_claims: IdentityClaim[]   // open identity alerts, newest first; [] = nothing to decide (see "Device identity")
}

IdentityClaim = {
  id, kind: "zabbix_host" | "mesh_node", severity: "critical" | "warning",   // zabbix_host = critical
  host_id|null, host_name|null,           // the other Zabbix host (mesh_node: the host that reported the new node id)
  bound_host_id|null, bound_host_name|null,   // the Zabbix host the device is linked to now
  ips: string[], agent_version|null,      // what the other host reports (never applied)
  mesh_node_id|null,                      // the claimed MeshCentral node id
  current_mesh_node_id|null,              // the one in use
  first_seen_at, last_seen_at|null        // last_seen_at = the other host's last agent report
}

Switch = {
  model|null, uptime_seconds|null,
  ports: [{
    index,                           // ifIndex
    name, alias,                     // ifName, ifAlias ("" when unset)
    admin_up: bool,                  // false = disabled by the admin
    oper_up: bool,                   // link up
    speed_mbps|null,                 // null while the link is down
    rx_bps|null, tx_bps|null,        // traffic into / out of the switch on this port
    errors_in|null, errors_out|null, // errors per second
    macs: string[],                  // learned MACs, "AA:BB:CC:DD:EE:FF"
    uplink: bool,                    // > 3 MACs, or the LLDP neighbour is a switch (not a phone)
    neighbor|null,                   // LLDP neighbour system name
    connected_device: {id, hostname}|null   // the known device whose MAC is on this port; null on uplinks and outside the user's scope
  }]
}
```
```
DeviceUser = {
  session_id, username, domain|null, state: session_state, logon_at|null,
  connect_at|null, disconnect_at|null, last_input_at|null,          // PC Helper times (null: older agent); "Connected for" / "Last used"
  idle_seconds|null,
  locked_at|null,                    // screen locked since (the user's newest lock, no unlock after it, since the logon)
  client_name|null, client_ip|null,                                   // remote sessions (CLIENTNAME + address)
  client_device_id|null, client_branch_name|null, client_room_name|null,   // client PC matched like RDP sessions
  cpu_pct|null,                      // share of the whole machine (all cores), average over the last ~60 s
  mem_mb|null, mem_pct|null,         // working-set sum; mem_pct = share of users_totals.mem_total_mb
  process_count|null,
  disk_read_bps|null, disk_write_bps|null,   // bytes/s from the process I/O counters (file, disk and device I/O)
  gpu_pct|null,                      // busiest GPU engine used by the session; null without GPU counters
  connections|null,                  // established TCP connections of the user's programs: a network-activity
                                     // proxy, NOT bytes (Windows has no reliable per-user network counter)
  top_apps: [{ name, count, cpu_pct|null, mem_mb|null }],  // up to 8, busiest CPU first
  helper_version|null,               // agent 0.3.0: the session helper's agent version (null: older helper or none)
  helper_note|null                   // "Old session helper: work hours for this user may be missing until they sign
                                     // out once" when that helper is older than the device's agent, or missing
  screens|null                       // [{w, h, primary}]: this session's screens (a Remote Desktop session with
                                     // several monitors lists them too); null = not reported (older agent or helper)
}
UsersTotals = { cpu_count|null, mem_total_mb|null, gpu_available: bool|null, collected_at|null,
                cpu_window_s|null }  // seconds CPU / disk / GPU are averaged over (~60; ~2 = a short in-run sample)
```
- `users` / `users_totals` / `users_count` come from the agent item `orbit.users` (every Windows machine, every 60 s; see `docs/zabbix-items.md`). Values older than 3 minutes count as no data (`users: []`, `users_totals: null`, `users_count: null`). `users: []` with `users_totals` set means no one is logged in.
- Only `pc`, `server`, `rdp_server`, `shared_pc` and `rdp_client` devices with the agent have them; agentless (`discovered_by: "rdp"`) PCs, switches, printers etc. always get `[]` / `null`.
- On an RDP host (`rdp_server`, `shared_pc`, a `pc` / `server` hosting remote sessions) the RDP session list (`sessions`, `/rdp/sessions`) is built from the same data on every live refresh, so both views agree. The client PC is taken from the open RDP session; elsewhere it is matched by host name.
- RDP hosts (live refresh, `app/live.py`): rack RDP servers and shared PCs record every session (console too); a pc / server records the sessions opened from another machine (they carry a client name) plus the ones it already records (a disconnected session loses its client name), and is a host only while it has such sessions. Open sessions of a machine that is no longer a host (type changed, retired) end at the next refresh. Unknown client PCs of any host become agentless RDP-connected PCs, as for RDP servers.
- Ports come from the provider (demo data, or Zabbix SNMP: see `infra/zabbix/README.md` "Managed switches"); MACs are matched against every device's `ips[].mac`.
- `connected_switch_port` is null when the switch isn't visible in the user's scope, the port is an uplink, or the device's MAC isn't on any managed switch.

| Method | Path | Body | Notes |
|---|---|---|---|
| GET | `/devices/{id}` | – | `DeviceDetail` |
| GET | `/devices/{id}/metrics?metric=cpu\|ram\|rx\|tx\|latency&range=1h\|24h\|7d` | – | `{metric, unit, points: [[ts, value]]}`. `rx` / `tx` add up every network card (like `rx_bps` / `tx_bps`), per time bucket of the item interval (history for 1h / 24h, hourly trends for 7d). Series of one chart are a few seconds apart; the chart lines them up. |
| GET | `/devices/pending` | – | `{items: DeviceSummary[], total}`; here each item has `requested_at` (when the PC asked to join: its newest Orbit Setup enrollment, else when Orbit first saw it; null in every other list), the newest request's `request_code` (the install code's NAME, never the code; null = none), `request_agent_version` (the agent version that sent it, else the one the device reports now) and `request_setup_version` (Orbit Setup's, when known), and `setup_request` (T6: what the PC sent in Orbit Setup / "Change details", or IT since: `{source: "setup"\|"pc"\|"admin", sent_at, hostname, notes, branch_id, branch_name, room_id, room_name}`; null = nothing of its own). All null in every other list. |
| PATCH | `/devices/{id}/request` | `{alias?, assigned_user?, department?, asset_tag?, notes?, room_id?, category_id?}` | T6: IT changes a waiting PC's request before approving it; only the keys sent change (empty or null clears text; `category_id` null = no category). Returns the Pending row (`DeviceSummary` with the fields above). Same right as approving (`devices.manage`, the device in the manage scope: 404 / 403). 409 `not_pending`; 422 for bad text or `invalid_category`; `room_id` must be a room in the user's scope (404 `room_not_found`), agent devices only (422). The device and its enrollment get the values (the enrollment counts as applied, so neither the sync nor the approval copies the PC's older values back; its `updated_at`, the "Requested" time, stays). A room chosen here has `source: "admin"` and the note "Chosen by IT: <branch> → <room>" (never "Requested in Orbit Setup"). For a PC that came with an install code (the code and its identity stay on the request), the chosen room puts it in that room's staff scope (`asked_ids`), so branch staff who move it to another room of their branches keep it and approve it. Audit `device.request_update` with `{hostname, changes: {field: {from, to}}}`. |
| GET | `/devices/{id}/access-history` | – | T2: the device's lifetime access history, newest first: `{items: [{id, at, event: "requested"\|"rejoined"\|"setup_rerun"\|"found"\|"approved"\|"rejected"\|"retired"\|"restored"\|"purged"\|"added", hostname (the name at that time), install_code (the code's NAME, never the code), agent_version, setup_version, source_ip (null without `audit.view`), actor, note, backfilled}], total}`: at most 500 items, `total` counts every row. Rows with the device's id, plus rows whose device was deleted (device id null) with one of its stable keys (never `SCAN-`, `RDP-` or `ZABBIX-` keys, which another device can get). Needs `devices.view` and the device in scope (404). Read only: there is no way to delete rows (`DELETE` → 405), the nightly clean-up never touches them, a purge and the discovery clean-up only clear their device id (they never keep a device from being deleted), and a downgrade of 0027 keeps the table. `backfilled` = made from older records by migration 0027. Written by Orbit Setup's enroll (`requested` / `rejoined`; `setup_rerun` on an approved PC), the Zabbix sync (an agent's first sighting without a Setup request, also when its real key arrives after an early approval; a retired device's agent reporting again), approve (one, bulk, the serves rule), retire (`rejected` while pending, else `retired`), ignore (`rejected`), restore, purge and manual add (`added`), and by Orbit itself with `actor: "Orbit (automatic)"` and the reason in `note`: an RDP-connected PC record found / back / approved by the placement rule / merged into its agent device, a scan find found / found again / retired. |
| POST | `/devices/{id}/approve` | `{room_id, type?, hostname?, category_id?}` | `DeviceSummary`. Needs `devices.manage`. `hostname` renames it in Orbit (e.g. a printer the scan listed by its IP); the audit entry then has `hostname_from`. `category_id` (see "Device categories"): missing = keep what Orbit Setup sent; null = no category; 422 `invalid_category`. The audit entry has `category: {from, to}` when it changed. |
| GET | `/devices/ignored` | – | `{items: [{id, hostname, primary_ip\|null, guessed_kind\|null, ignored_at\|null, ignored_by\|null, last_seen_at\|null}], total}`: scan-found devices an admin ignored, newest first. Needs `devices.view`; scope-filtered (roomless, so only "all branches" users see them). |
| POST | `/devices/{id}/ignore` | – | The ignored row (as above). Only a pending scan-found device (409 `not_unknown` otherwise, 409 `not_pending` when it isn't pending). It becomes `state: "retired"` with `hardware.discovery.ignored`, leaves Pending, and the network scan never lists its IP again (only its `last_seen_at` moves). Audit `device.ignore`. Needs `devices.manage`. |
| POST | `/devices/{id}/undo-retire` | – | `DeviceSummary`: undo a Retire within 75 s (the dashboard offers Undo for 60 s): back to approved (room kept) or to Pending, whichever it was. 409 `not_retired` / `undo_expired`. Audit `device.retire_undo`, history "restored" ("Retire undone"). Needs `devices.manage`. `DELETE /devices/{id}` takes an optional body `{reason}` (max 300 characters) for the audit detail and the device history (request 120). |
| GET | `/duplicates` | – | `{groups: [{keep_id, devices: [{id, hostname, state, type, discovered_by, primary_ip, last_seen_at, reasons}]}]}`: likely duplicate records in the user's scope (same name or NetBIOS name, MAC, MeshCentral node, or IP where one record has no agent and at most 3 share it); the record to keep (agent, approved, newest) first. `devices.view` (request 119) |
| POST | `/duplicates/merge` | `{keep_id, merge_ids (1–20)}` | `{keep_id, merged}`. Every record in the manage scope, not retired (409 `retired`), and in the kept record's group (409 `not_duplicates`); keep_id in merge_ids: 422. Merged records: Remote Desktop session links move to the kept one, retired with `superseded_by`, history "retired" ("Merged into …"). Audit `device.merge {hostname, merged}`. `devices.manage` (request 119) |
| POST | `/devices/{id}/restore` | – | `DeviceSummary`: an ignored device goes back to Pending (409 `not_ignored` otherwise). Audit `device.restore`. Needs `devices.manage`. |
| POST | `/devices/approve-bulk` | `{ids: int[], room_id? , use_naming_rule: bool, types?: {"<id>": device_type}, categories?: {"<id>": int\|null}}` | `{approved: int, skipped: [{id, reason}]}`. `types` sets the type of each approved device (the Pending page's type select, which starts on `type_guess`); ids not in it keep their type. `categories`: the Pending page's category select (starts on what Orbit Setup sent); ids not in it keep Setup's; null = no category; any unknown id refuses the whole request (422 `invalid_category`). Audit `device.approve_bulk` lists the types and `categories: {"<id>": {from, to}}` applied. |
| POST | `/devices` | `{hostname, type, ip, room_id, serial?, notes?, snmp?}` | Manual add (agentless: switch, printer…). `snmp` (type=switch only): `{version: "2c"\|"3", community?, security_name?, auth_protocol?: md5\|sha1\|sha224\|sha256\|sha384\|sha512, auth_passphrase?, priv_protocol?: des\|aes128\|aes192\|aes256, priv_passphrase?, port?: 161, vendor_template?}`. In zabbix mode a switch gets a Zabbix SNMP host (created, or linked by name) and `zabbix_host_id` is set; secrets go only to Zabbix (secret macros), never to Orbit's DB or audit log. Errors: 502 `zabbix_error` (nothing created), 409 `zabbix_host_linked`. |
| PATCH | `/devices/{id}` | `{hostname?, type?, room_id?, notes?, serves_branch_id?, serves_room_id?, category_id?}` | `serves_*`: see "RDP server serves a branch". 403 on a server the user sees only through its served branch. `category_id`: see "Device categories" (taking "protected during market hours" away from an approved device needs `power.control` (403 `forbidden`) and step-up (403 `step_up_required`); refusals are audited and nothing of the request is saved). |
| POST | `/devices/{id}/serves-rule` | `{dry_run: bool}` | Re-apply the placement rules to this server's RDP clients (last 30 days) that are pending or have no room → `{moves: [{id, hostname, from_label\|null, to_room_id, to_label, rule: "naming"\|"server"\|"general", multi_branch}], stay_pending: [{id, hostname, reason, multi_branch}], applied}`. 409 `not_serving` if the server serves no branch. Needs `devices.manage`, manage rights on the server and the served branch fully in scope. A target room outside the scope → listed in `stay_pending`. Audit `device.serves_rule` (not on dry runs). |
| DELETE | `/devices/{id}` | – | Retire (soft delete, history kept) |
| POST | `/devices/{id}/purge` | `{ confirm_hostname }` | Delete a RETIRED device and everything tied to it for good: control job targets (and jobs left empty), screenshots, device/logon events, RDP sessions, data usage, activity/app usage, enrollments, restriction rows, identity claims, agent update status, MeshCentral node row; links from other tables (`rdp_sessions.client_device_id`, `lines.check_device_id`) are cleared. One transaction. Returns `{ hostname, deleted: {table: count}, zabbix_note }`. Super admin + "Confirm it's you" (403 `step_up_required`); 409 `not_retired`; 422 `hostname_mismatch`. The audit log is kept and gets one `device.purge` row. The Zabbix host is NOT touched. |
| POST | `/devices/{id}/identity` | `{action: "keep"\|"move"\|"accept_mesh", claim_id?}` | `DeviceDetail`. An admin's decision on an identity alert. `keep` = ignore that claim for good (no more events); `move` = link the device to the other Zabbix host (a real rename or reinstall: takes its IPs, agent version and MeshCentral node id; the old host is then ignored); `accept_mesh` = use the claimed MeshCentral node id. Needs `devices.manage`, the device in the manage scope (404 / 403) and a step-up. 409 `no_identity_claim` when no open claim fits the action; 422 when several fit and `claim_id` is missing. Audit `device.identity_keep` / `device.identity_move` / `device.identity_accept_mesh` with the claim's facts and the old values. |

### Device categories (0022, `app/device_categories.py`)
What a PC is used for (Trading, Dealer desk, Back office, Accounts, KYC, Risk, IT, Server, Development, Management, Front desk by default), a list super admins keep. Device rows (`DeviceSummary`, the Pending list, `DeviceDetail`) carry `category: {id, name, color, market_hours_guard} | null` (Pending: what Orbit Setup asked for). `color` is a palette slot: `blue | teal | violet | pink | amber | green | orange | slate`.
- **"Protected during market hours"** (`market_hours_guard`) is the only source of "Trading PC": a device in such a category is a trading PC for every market-hours rule (power refusals, Windows updates, Phase 3's change window, alerts, PC placement), like an address on a trading network. The built-in **Trading** is always protected, never renamed, unprotected or deleted (409 `category_built_in`; it may be recoloured and moved). Migration 0022 moved every device with the old "Trading PC" flag into Trading; the old column `devices.trading_pc` stays as a copy Orbit keeps equal and never reads.
- `GET /device-categories` (`devices.view`) → `{items: [{id, name, color, market_hours_guard, built_in, sort, devices, created_at, updated_at}], colors}` in order; `devices` leaves retired ones out.
- Super admin only: `POST /device-categories {name, color?, market_hours_guard?}` → 201 (409 `category_exists` (any case), 409 `too_many_categories` at 100, 422 for an empty / over 40 characters / control-character name); `PATCH /device-categories/{id} {name?, color?, market_hours_guard?}` (changing the protection needs step-up; turning it off on a category with devices leaves one warning event `power_rule_cleared`); `POST /device-categories/order {ids}` (those first, the rest after them) → the list; `DELETE /device-categories/{id}?reassign=none` (step-up; 409 `category_in_use` with the count in `detail` unless `reassign=none`, which leaves its devices without a category, plus the warning event for a protected one). Audit `device_category.create|update|delete|reorder` (refusals for a missing step-up are audited).
- A device's category: `PATCH /devices/{id} category_id`, `approve` / `approve-bulk` (above), `GET /devices?category_id=N` (0 = devices without a category). Taking the protection away from an approved device (to an unprotected category or none) needs `power.control` and step-up and leaves the warning event `power_rule_cleared`; putting a device into a protected category needs only `devices.manage`.
- Orbit Setup: `GET /setup/info` has `categories: [{id, name, color}]`; `POST /setup/enroll` takes `category_id` (optional; 422 `invalid_category`). A pending device takes it; an approved one only while it has none. The tray: `GET /agent/details` has `category_id` and `categories`; `POST /agent/details category_id` (missing = keep, null = none) changes it at once, except that an approved PC can never leave a protected category from there (409 `category_locked`, nothing saved, audited).
- The Power menu's `POST /devices/{id}/trading-pc` moves the category (below).

### Device identity (security review D1)
The Zabbix sync (`providers/zabbix.py` `sync_hosts`, `app/device_identity.py`) matches agents by `device_key`:
- A second Zabbix host that reports the key of a device already linked to another host is **never linked automatically** when the device is approved or retired: nothing is copied from it; its facts are kept as an `IdentityClaim` and ONE `duplicate_device` event is raised per device and host (not on every sync). A pending device follows the new host only when its old host has been silent for 30+ minutes (or is gone from Zabbix): a reinstall.
- `mesh_node_id` is set automatically only while it is empty. A different value (from any host) is kept as a `mesh_node` claim with one `mesh_link_changed` event; it is not used until an admin accepts it.
- Copied PCs (lab bug L10): a node id that another (not retired) device already has is never set automatically either (a `mesh_node` claim; the event title starts "Possible copied PC:"). A host whose `orbit.inventory` reports another real `device_key` than the device bound to it (a second PC with the same Windows name) never overwrites that device: a `zabbix_host` claim with `host_id` = the same host, `host_name` "<host> (other hardware: <serial>)" and one `copied_pc` warning event; `move` on it gives the device the new key (409 `device_key_in_use` when another device has it). A retired device lets the host go (the other PC becomes a new pending device). `orbit.inventory` `copied_from` (agent 0.3.0+) is kept in `hardware.copied_from` / `hardware.identity_renewed`; a pending device with it gets `placement_note` "Copy of <original>? Its Orbit identity is being renewed" (or "… was renewed") and no `suggested_room_id`.
- `/agent/update-check`, `/agent/report` and `/setup/enroll`: an update identity that another device (not retired, another key) already has is never claimed: 409 `identity_in_use` and one `copied_pc` warning "Possible copied PC: <name> uses the Orbit identity of <original>" (per device and text; again only after a good check-in). The agent 0.3.0+ updater then makes a new identity and checks in once more.
- IPs from the linked host keep updating (DHCP). A new primary IP of a `server`, `rdp_server` or `shared_pc` (the "Open RDP" targets) raises one `ip_changed` info event per change.
- Known limit: an agent that uses the same Zabbix host *name* sends into the same Zabbix host, so Orbit sees one host. The Zabbix PSK `psk-only` mode and the pinned `mesh_node_id` limit that.

### Control actions (Phase 2 guard rails, `app/control.py`)
Every control endpoint (remote desktop, screenshot, power, scripts, software) uses `require_device_control(permission)` (device in the path) or `require_bulk_control(permission)` (`.check(ids)` on the body's ids). A request passes only when, in this order:
1. the user has the right (403 `forbidden` "Missing permission: …");
2. the device exists and the user can see it (404);
3. the device is `approved` (409 `device_not_approved`);
4. the device is in the user's **manage** scope: a server seen only because it serves the user's branch is refused (403);
5. a step-up is valid (403 `step_up_required`; checked last, so nobody types a password for a refused action).
- Bulk: the whole request is refused when any device fails, naming them ("Devices not found: 12, 15"; "Not approved: A, B"; "outside the branches and rooms you can manage: A, B"). At most 2000 devices.
- Audit: one entry per device and action, `target_type: "device"`, detail `{target: {id, name}, result: "ok"|"failed"|"refused", reason?}` plus action details. Refusals of steps 1–4 are audited (the name is left out for devices the user can't see); a missing step-up is not.

Naming rule: `^(?<branch>[A-Z0-9]+)-(?<room>[A-Z0-9]+)-` maps to branch code and room code, e.g. `BR1-R2-PC05`, `HO-R3-PC12`.

### Type guess for new agent devices (`type_guess`, `type_guess_reason`)
The Zabbix sync guesses the type of each new agent device and keeps `type` on the guess while the device is pending (unless an admin already picked another type). After approval the admin's type is final. Rules (`backend/app/type_guess.py`; inputs from `orbit.inventory` `os.product_type` / `os.name` / `chassis`, the `orbit.sessions` item (RDP role), `orbit.users` and the device's logon history):
1. No inventory yet: `rdp_server` with the RDP role, else `pc`.
2. Client Windows: `rdp_client` if its name shows up as the client of a session on one of Orbit's RDP servers, else `pc`.
3. Windows Server on a rack / server / blade chassis or a VM: `rdp_server` with RDP users (a CLIENTNAME, or type-10 logons) or the RDP role, else `server`.
4. Windows Server on a desktop / tower / laptop / other chassis: `shared_pc` when more than one user was seen (now + logon history), else `server`.
5. Windows Server with no chassis (older agent): `rdp_server` with the RDP role, else `server`.

A `shared_pc` gets the PC port rules in Security, except Remote Desktop (3389), which is expected there; it has a Users tab and an "Open RDP" button (`remote.rdp_address` falls back to `primary_ip`), and it can't serve a branch (422 `not_a_server`). CSV import accepts `shared_pc`, `Shared PC`, `shared`, `shared_desktop` and `multi_user_pc`.

### Agentless RDP-connected PCs (`discovered_by: "rdp"`)
PCs without the Orbit agent that connect to an RDP server are created from the session data (CLIENTNAME + client IP) during the live refresh. No agent is needed on them.
- The client's address: the RDP client reports its own IP (mstsc sends one of the PC's addresses, possibly a card the office can't reach). Orbit prefers the source IP of the latest Remote Desktop (type 10) or unlock (type 7) logon of the **session's own user** on that server between the session's logon and its end (or now). It keeps the reported IP when unsure: no such logon, a loopback / link-local / public address, the user has another session on that server at the same time, or an agent / manual device with another name has that address. The preferred IP is used for matching and for `primary_ip`; the session row keeps the reported one (the API shows both, see RDP).
- Matching a session's client to a device: hostname (case-insensitive; also the first 15 characters, since CLIENTNAME is a NetBIOS name) → the client's own earlier record (key `RDP-<NAME>`) → IP. IP matching only targets agent/manual devices seen in the last 24 h, only private IPs, and never an IP used by several client names in the same refresh (NAT). A session with no client name (console) is not linked.
- A new client becomes `type: "rdp_client"`, `discovered_by: "rdp"`, `serial`/key `RDP-<NAME>`, `primary_ip` = last client IP, `ips` = one `"RDP client"` entry, empty hardware/software/ports/security.
  - Placement follows "RDP server serves a branch" below: naming rule → server rule → `state: "pending"`, `notes: "Seen as an RDP client"`.
  - One `new_device` event per new client (with `room_id` when placed; "(via <server>)" when the server rule placed it). Earlier sessions from the same client name with no device link are linked to it.
- Every active/idle session updates `last_seen_at` and `primary_ip`. While a session stays open, `last_seen_at` is at least that session's latest update (never moves backwards).
- The login history counts too: a logon or failed logon on any machine whose `source_ip` is the PC's current `primary_ip` (private only, and only when no other device has that `primary_ip`), at or after the stored `last_seen_at` and at most 90 days old, moves `last_seen_at` forward (stored by the live refresh) and is its `last_input_at` ("last used") when no open session says more. It never makes the PC `"online"`.
- Approving one (single or bulk) clears the automatic note ("Seen as an RDP client", "… choose a room"); an admin's own notes stay. The live refresh also clears it on placed ones.
- `online` = `"online"` while the PC has an active or idle session, else `"unknown"` (never `"offline"`, so it never raises offline events). `internet` and `health` are `"unknown"`. `logged_in_user` and `last_input_at` come from the session.
- They are left out of `/security` and of the "room switch down?" check. They count in Overview `systems.total` (and in `online` while in a session).
- Merge: when a device with the same hostname (agent or manual) exists, it wins. Session links move to it and the RDP-only record is retired automatically (`hardware.discovery.superseded_by`). An RDP-only record retired by an admin stays hidden: its sessions are not linked and it is not recreated.
  - By address when the names differ (e.g. RDP client "manik" and the agent device DESKTOP-3M2L8UG at one IP), only when all of these hold: the record's `primary_ip` is a private address of another machine (not loopback / link-local); exactly one other non-retired device of any kind has that address, and it is an agent / manual device (not an open scan find) seen in the last 24 h; the record's latest session is from the last 24 h and came from that address (the reported IP, or the source IP of the server's own logon for that session). An old session from an address DHCP has since given to another PC, or an address two devices have, never merges. The name match comes first. The merge does the same as the name match and also sets `hardware.discovery.merged_by: "ip"`; later sessions with that client name go to the device even when the addresses change (the record never comes back while the device isn't retired).
  - When the new device is still pending and the record had a room, the new device gets `suggested_room_id` + `placement_note` "Was in <branch> → <room> as an RDP-connected PC". Nothing is approved automatically.
  - `GET /devices/{id}` of the old record: `state: "retired"`, `retired_at`, `replaced_by` (the dashboard shows "Retired on … Replaced by …" and no Edit/Retire).

### RDP server serves a branch
A `server` or `rdp_server` can serve one branch (`serves_branch_id`), with an optional default room for its new clients (`serves_room_id`, must be in that branch). The server stays in its own room.
- `PATCH /devices/{id}`:
  - `serves_branch_id: null` clears both. A new branch without `serves_room_id` clears the old default room.
  - 422 `not_a_server` (other types), 422 `room_not_in_branch`, 422 `validation_error` (room without a branch), 404 (unknown branch or room).
  - Needs `devices.manage`, manage rights on the server, and the old and new branch fully in scope (403 otherwise). Audited as `device.update` with `serves_from: {branch_id, room_id}`.
  - Changing the type to a non-server clears both fields. Deleting the branch or the room, or moving the room to another branch, clears them too.
- **Placement of an RDP client with no room yet** (first placement, or `serves-rule`), in this order:
  1. Naming rule, when the branch + room exist → approved there.
  2. Server rule: the servers it used in the last 30 days (sessions open or ended in that window) that serve a branch. Most sessions wins; a tie goes to the most recent. Room: the default room of that branch's most used server that has one → else the branch's first room named "General" → else `pending` with `notes: "Connects to <server> (serves <branch>) — choose a room"`.
  3. Otherwise `pending`, `notes: "Seen as an RDP client"`.
  - Servers of two or more branches: placed by rule 2 and flagged (`rdp_multi_branch: true`, note "Uses RDP servers of several branches: …"). A pending client that later uses a second branch's server gets the flag and "Uses RDP servers of several branches — choose a room".
  - A device already in a room is never moved by these rules.
- **Scope ("see" vs "manage"):** a user sees a serving server when `serves_branch_id` is in their `branch_ids` or `serves_room_id` is in their `room_ids`. It then appears, read-only, in `/devices` (list, detail with `view_only: true`, metrics), `/rdp/servers`, `/rdp/sessions` and `/rdp/history` (all its sessions), `/logons`, `/security`, and the overview counts (`systems`, `rdp_servers`, sessions). Its own branch stays hidden in `/tree` and `overview.branches`. Every write (approve, PATCH, retire, bulk update, place by name, CSV import/export, serves-rule) only covers devices in the user's own rooms: 403 `forbidden` on a served server (bulk calls skip it as `not_found`).

### Locations (bulk moves, naming rule, CSV layout)
All need `devices.manage` and are scope-checked per device and per target room (a device or room outside the scope counts as not found). Each write is audited once, with the full list. A dry run changes nothing and writes no audit entry.

| Method | Path | Body | Returns |
|---|---|---|---|
| POST | `/devices/bulk-update` | `{ids: int[1..2000], room_id?, type?: device_type}` (at least one of room_id/type) | `{updated, skipped: [{id, reason}]}`. Reasons: `not_found`, `not_approved`, `no_change`. A target room outside the scope: 404 `room_not_found` for the whole call. Audit `device.bulk_update`. |
| POST | `/devices/place-by-name` | `{dry_run: bool, ids?: int[]}` | `{moves: [{id, hostname, from_room_id, from_label, to_room_id, to_label}], unmatched: [{id, hostname, reason}], already_placed: int, applied: bool}`. Reasons: `no_pattern`, `unknown_branch`, `unknown_room`, `not_found`. Without `ids`: every approved device in scope. Audit `device.place_by_name`. |
| POST | `/devices/import-layout` | `{csv: string (≤ 1 MB), dry_run: bool}` | `{rows: [{line, hostname, device_id\|null, action: "move"\|"update"\|"no_change"\|"error", from, to, type_change: {from, to}\|null, notes_change: bool, error\|null}], applied}`. Audit `device.import_layout`. |
| GET | `/devices/export-layout` | – | `text/csv` download (UTF-8 with BOM), columns `hostname,branch_code,room_code,type,ip,notes`. Audit `device.export_layout`. |

CSV rules:
- The first non-empty line is the header. `hostname`, `branch_code` and `room_code` are required; `type`, `notes` and `ip` (ignored) are optional. Case and spaces in header names don't matter. Unknown or repeated columns: 422 `bad_header`. Broken quoting or no rows: 422 `bad_csv`. More than 2000 rows: 422 `too_many_rows`.
- Rows match approved devices by hostname (case-insensitive). Row errors (unknown hostname, hostname on two rows, unknown branch/room code, bad type, wrong column count, empty codes) do not stop the file; applying skips them.
- `type` accepts the enum values and labels such as "RDP server" or "RDP connected PC". An empty `type` keeps the type. When a `notes` column is present, its value (even empty) becomes the note.
- `update` = same room, but the type or notes change.
- Formula safety: on export a cell starting with `= + - @`, tab or CR gets a leading `'`; the import removes that quote again, so an exported file imports with no changes.

## Data used (per device, per network card, per site)
Two sources, labelled honestly in the UI:
- **Network cards** (agent counters, `backend/app/data_usage.py`): every 15 min (zabbix mode) the backend reads each agent device's `net.if.in/out["{GUID}"]` items (bits/s) and stores bytes per device + card + IST day in `device_data_usage` (400 days): full hours from hourly trends (avg × seconds with values (`num` × interval, ≤ 3600) / 8, the hour across IST midnight split by time), the hours without a trend yet from 1-minute history (value × time since the previous value, gaps capped at 3 intervals). Today and yesterday are recomputed on each run; a device seen for the first time is back-filled 30 days (as far as trends go). This is **all** traffic of the card: internet, office traffic (RDP, file shares) and, on trading networks, market data. Each card is matched to `ips[]` by name or adapter description, and to the Orbit network (and `purpose`) of its IPv4. Demo mode makes deterministic numbers on the fly (nothing stored).
- **Sites** (firewall traffic + web filter logs over syslog, `backend/app/site_usage.py`): every 5 min the backend reads the new lines of `/var/log/orbit-syslog/usage/usage-*.log` (and `fw-*.log` of older syslog configs) and adds bytes per source + IST day + site into `site_usage` (90 days; finished days keep the 99 biggest sites per source, the rest as `"(other)"`). Formats, direction and rules: module docstring and `docs/setup/04-firewall-prep.md`. Site = registrable domain of the host name, else the destination IP, `"(internal)"` for private destinations without a name. Only connections from private addresses count. Source IP → device by current IPs (the reporting firewall's branch wins a tie); unknown IPs are kept with `device_id` 0.

```
DayUsage   = { day: "YYYY-MM-DD", rx_bytes|null, tx_bytes|null }        // null = no data that day (not 0)
CardUsage  = { interface, ip|null, cidr|null, network_name|null, purpose: network_purpose|null,
               today: DataTotals|null, total: DataTotals }               // total = the requested range
PurposeTotal = { purpose: network_purpose|null, rx_bytes, tx_bytes }      // null = IP in no known network
SiteUsage  = { site, app|null, category|null, rx_bytes, tx_bytes, sessions, share_pct }   // share of the list's total bytes
```
All need `devices.view` and follow the scope: a device outside it is 404; lists leave it out; sources no device has (IP only) are shown to "all branches" users only.

| Method | Path | Returns |
|---|---|---|
| GET | `/devices/{id}/data-usage?range=7d\|30d` (30d) | `{device_id, range, source: "agent"\|"demo"\|"none", as_of, updated_at\|null, first_day\|null, today\|null, last_7d\|null, last_30d\|null, days: DayUsage[] (every day of the range, oldest first), cards: CardUsage[] (busiest first), purposes: PurposeTotal[] (range, biggest first)}`. `source: "none"` (with empty lists) when the device has no rows. `first_day` = the first IST day with data for this device ("YYYY-MM-DD", also before the range; demo: the first day made up); later than a period's first day = the history is shorter than the period (a new PC), and the dashboard says "Since 28 Sep" instead of "7 days" / "30 days". |
| GET | `/devices/{id}/sites?range=today\|7d\|30d` (today) | `{device_id, range, source: "firewall"\|"demo"\|"none", as_of, last_log_at\|null, total: {rx_bytes, tx_bytes, sessions}, items: SiteUsage[] (top 50), more}`. `source: "none"` = no firewall traffic log was ever counted (the UI explains how to turn them on). |
| GET | `/sites?range=today\|7d\|30d&limit=1..200` (today, 25) | `{range, source, as_of, last_log_at\|null, total, items: (SiteUsage + {devices, top_devices: [{device_id\|null, hostname\|null, ip\|null, rx_bytes, tx_bytes}] (≤ 3)})[], more, top_devices: [{device_id\|null, hostname\|null, ip\|null, branch_name\|null, room_name\|null, rx_bytes, tx_bytes, sessions}] (≤ 20)}` |
| GET | `/usage/top?range=today\|7d\|30d&limit=1..50&kind=pcs\|all` (today, 5, pcs) | `{range, source: "agent"\|"demo"\|"none", as_of, items: [{device_id, hostname, type, branch_name\|null, room_name\|null, rx_bytes, tx_bytes, purposes: PurposeTotal[]}]}`: approved devices by card totals (download + upload), biggest first. `pcs` = pc, shared_pc, rdp_client (servers carry everyone's traffic). |

## Security
Computed from the cached inventory (`open_ports`, `security`, `hardware.disks`), so it works the same in demo and Zabbix mode. The rule table is in `backend/app/risk.py`.
```
risk_severity = "critical" | "warning" | "info"
RiskyPort     = { proto, port, address, process, name, severity: risk_severity, reason, fix }
RiskySoftware = { name, version, rule, category: "remote_control"|"torrent"|"game", severity: risk_severity, reason, fix }
SecurityIssue = { kind, severity: risk_severity, title, detail, port|null }   // port only for kind risky_port
```
- Issue kinds:
  - `antivirus_off` (critical), `antivirus_outdated` (warning, only when antivirus is on)
  - `updates_pending`: warning when `pending_count > 0`; critical when `pending_count >= 10` or the last install was more than 30 days ago. The detail says "Last update installed today / yesterday / N days ago" (calendar days in India time, the same words as the device page).
  - `risky_port`: one per port and service (TCP and UDP, IPv4 and IPv6 and every network card count once); severity from the rule table. The Security page's `risky_ports` groups count each device once per service with the same rule.
  - `risky_software`: one per matching rule (`risk.SOFTWARE_RULES`, matched on the installed program's name): remote-control tools (AnyDesk, TeamViewer, UltraViewer, RealVNC / TightVNC / UltraVNC servers, RustDesk, Chrome Remote Desktop, Splashtop, Ammyy, Supremo, AeroAdmin, LogMeIn, Radmin Server) critical; torrent programs and games (requirement 23) warning. Title "UltraViewer installed", detail "<category>. <why> Fix: <how>". VNC viewers and Orbit's own Mesh Agent never match. Left out when the same tool's port issue is already there (AnyDesk 7070, TeamViewer 5938, VNC 5900–5903).
  - `disk_low`: warning below 15% free, critical below 5% free
  - `windows_not_activated` (warning): Windows activation `unlicensed`, `notification` (title "Windows is not activated") or `grace` ("Windows activation grace period"). The detail names the licence type and ends with the fix: "Activate Windows in Settings → System → Activation, or with the company's volume licence key." `unknown` or not reported: no issue.
  - Security status from agent 0.2.4 (`risk.status_issues`; an older agent sends none of it: no issue, counted as `not_reported`). Each detail says why and ends with "Fix: …":
    - `disk_not_encrypted` ("Disk not encrypted"): BitLocker off on the system drive, or a Windows without BitLocker (`reason: "not_installed"`, its own fix). Warning; critical on a laptop (`hardware.chassis` "laptop").
    - `screen_lock_off` ("Screen lock is off" / "Screen locks only after 30 minutes"): no lock, a timeout of 0, or longer than `risk.SCREEN_LOCK_MAX_MINUTES` (15). Warning on PCs, info on `server` / `rdp_server`. With `users_checked` the detail says "1 of the 3 signed-in users have no screen lock".
    - `firewall_off` ("Windows Firewall off (Public)" / "(Domain, Private)"): a profile is off. Warning; critical when all three are off; info when only profiles that are not in use now are off (`firewall.active`).
    - `too_many_admins` ("4 local admin accounts"): more than `risk.MAX_LOCAL_ADMINS` (2) members in the local Administrators group; the detail names them. Warning. `local_admins: null` (the agent could not read the group): no issue.
- Port rules depend on the device type (`server`/`rdp_server` expect RDP, SMB and databases) and ignore ports that listen only on loopback (127.0.0.0/8, ::1). AnyDesk, TeamViewer and VNC are also matched by program name.

`GET /security` (needs `devices.view`, scope-filtered like `/devices`; approved `pc`, `shared_pc`, `server`, `rdp_server`, `rdp_client` only, and only devices with the Orbit agent: `discovered_by` `rdp`, `scan` and `manual` report nothing, so they are left out) →
```
{
  as_of,
  totals:    { devices, with_issues, critical, warning },   // with_issues = devices with a warning or critical issue;
                                                            // critical/warning = devices by their worst issue
  antivirus: { ok, off, outdated, unknown },   // same rule as the device list's antivirus column; unknown = none + not_reported
  updates:   { up_to_date, pending, unknown },
  activation: { licensed, not_licensed, unknown },   // not_licensed = unlicensed, grace or notification
  risky_ports: [{ port, proto, name, severity, device_count }],   // one row per port + service, worst severity first
  issues: [SecurityIssue + { device_id, hostname, branch_name|null, room_name|null }],   // most severe first
  // Security status (agent 0.2.4). not_reported = no such field yet (older agent); unknown = sent but unreadable.
  encryption:   { encrypted, not_encrypted, unknown, not_reported },     // BitLocker on the system drive
  screen_lock:  { ok, off, long, unknown, not_reported, max_minutes },   // long = locks after more than max_minutes
  firewall:     { on, off, unknown, not_reported },                      // on = every profile on; off = any profile off
  local_admins: { ok, too_many, unknown, not_reported, limit }           // too_many = more than `limit` members
}
```
- The devices behind `antivirus.unknown` / `updates.unknown` ("not reported"): `GET /devices?not_reported=antivirus|updates`.
- The devices behind `activation.not_licensed` / `activation.unknown`: `GET /devices?activation=not_licensed|unknown`.

## RDP
```
RdpSession = {
  id, server_id, server_name, session_id, username, state,
  client_name|null,
  client_ip|null,                    // where the server's logons of this user came from when that is safe to tell,
                                     // else what the client reported (see "Agentless RDP-connected PCs")
  client_ip_reported|null,           // the client's own report, only when it differs from client_ip
  client_device_id|null, client_user_name|null, client_branch_name|null, client_room_name|null,   // client_user_name: the person at the client PC (request 103); /rdp/sessions?q= finds it
  logon_at, connect_at|null, disconnect_at|null, last_input_at|null,   // PC Helper times (null: older agent)
  idle_seconds|null, ended_at|null,
  processes: [{ name, title|null, cpu_pct|null, mem_mb|null }]
}
```
- `GET /rdp/sessions?server_id=&branch_id=&q=` → `{items: RdpSession[], total, as_of}` (live only). `q` also matches either address.
- `GET /rdp/history?server_id=&username=&client_name=&from=&to=&limit=&offset=` → `{items: RdpSession[], total}` (ended sessions)
- `GET /rdp/servers` → `{items: [DeviceSummary + {sessions_active, sessions_idle, sessions_disconnected, cpu_pct, ram_pct, user_loads, mem_total_mb|null}], as_of}`: every RDP host (approved `rdp_server` and `shared_pc`, plus a `pc` / `server` while it hosts sessions from other machines; `type` tells them apart)
  - `user_loads: [{ session_id, username, state, cpu_pct|null, mem_mb|null, mem_pct|null }]`: each user's slice of the server's CPU and RAM, busiest CPU first (for the stacked bars). Empty when the server is offline or has no fresh `orbit.users` data. The rest of `cpu_pct` / `ram_pct` is the system and services.

## Login history
Who logged in on which PC and when (req 24). Source: the agent item `orbit.logons` (Windows Security log).
```
logon_event = "logon" | "logoff" | "failed" | "lock" | "unlock"
LogonEvent = {
  id, at, event: logon_event, username, domain|null,
  logon_type|null,                   // Windows logon type: 2, 7, 10, 11 (null for logoff via 4647, lock, unlock);
                                     // 100 = an SSH logon on a Linux device (Orbit's own code, app/linux.py)
  logon_type_label|null,             // "Console" (2), "Unlock" (7), "Remote Desktop" (10), "Cached" (11),
                                     // "Remote (SSH)" (100), else "Type N";
                                     // "Password prompt" on a wrong password inside an RDP session (logon_type stays 2)
  source_ip|null,                    // Remote Desktop: the client PC's IP
  source_host|null,                  // the other machine: WorkstationName, never the device itself (Windows often puts
                                     // the target's own name there: dropped), else the known device with source_ip
  source_device_id|null,             // that machine's device, when Orbit knows it
  reconnect: bool,                   // a Remote Desktop logon that only went back into an existing session
  repeat_count: int,                 // reconnects of the same user < 60 s apart are one row (the last): how many (1 = one)
  first_at|null,                     // …and the first one's time (null when repeat_count is 1)
  password_check: bool,              // a logon that ended at once while the user already had a session: a password
                                     // prompt (UAC, a program), nobody signed in
  in_rdp_session: { client_name|null, client_ip|null, client_device_id|null }|null,
                                     // failed type-2 logon without a source while the user had an RDP session there:
                                     // a wrong password inside that session (lock screen or admin prompt); the
                                     // session's client PC
                                     // (all null when two PCs had such sessions)
  device_id, hostname, branch_name|null, room_name|null   // the PC/server where the event happened
}
```
- The list (and `last_logons`) shows one row per `(device, second, event, username, logon_type)`: an administrator's two linked logon sessions appear once. An RDP reconnect (a type-10 logon whose type-10 logoff of the same user follows within 2 s) is shown as the logon with `reconnect: true`; that check logoff is left out. Reconnects of the same user on the same machine less than 60 s apart (each to the one before) are one row: the last one, with `repeat_count` and `first_at` (a list with `to` keeps the last one inside it). `total` and paging count the rows shown.
- Password check: an interactive logon (type 2 / 11) whose logoff (type 2 / 11 / none) of the same user follows within 2 s, while that user already had a session on the machine (an earlier type 2 / 10 / 11 logon with no real logoff since; logoffs within 2 s of a logon don't count). Shown once with `password_check: true`, its logoff left out, and never counted as a logon (`event=logon` leaves it out).
- Wrong password in an RDP session: a `failed` type-2 event with no source (no usable `source_ip`, no `source_host` other than the machine) while an RDP session of the same user with a client name was open on that machine (Orbit's session history). Windows logs a wrong password on the session's lock screen, and one in an admin (UAC) prompt, this way. `in_rdp_session` names the session's client PC and `logon_type_label` is "Password prompt"; the dashboard shows "Wrong password · In RDP session from <PC>" instead of "At the machine".
- `GET /logons?device_id=&username=&event=&from=&to=&limit=&offset=` → `{items: LogonEvent[], total}`
  - Needs `devices.view`. Scope-filtered by the device where the event happened (out-of-scope rows are left out).
  - `username` is a case-insensitive substring match. `from`/`to` filter `at` (inclusive). Newest first.
- Rows are de-duplicated on `(device_id, at second, event, username, logon_type)` when stored, so repeated pulls from Zabbix are safe and linked logon pairs are stored once.

## Lines
```
Line = {
  id, name, kind, isp, circuit_id|null, speed_mbps|null, branch_id|null, branch_name|null,
  gateway_ip|null, static_ips: string[], firewall_id|null, firewall_port|null, support_phone|null,
  state, latency_ms|null, loss_pct|null, rx_bps|null, tx_bps|null,
  inside_ok: bool|null, outside_ok: bool|null,      // inside = from office, outside = from the branch-PC outside checker
  static_ip_checks: [{ ip, outside_ok: bool|null, latency_ms|null }],
  uptime_pct_30d|null, last_change_at|null,
  // Trading lines (kind "exchange") only; null / [] / false for internet lines:
  member|null,                        // trading member / broker network, e.g. "Share India", "CNB Finwiz"
  segments: segment[],                // exchanges carried, fixed order NSE, BSE, MCX, NCDEX
  probe_ips: string[],                // gateway / exchange-side IPv4s that are pinged (max 8)
  latency_threshold_ms|null,          // effective "degraded" limit (default 50)
  market_hours: {start: "HH:MM", end: "HH:MM", days: int[], winter_end: "HH:MM"|null}|null,   // IST, 0 = Monday; effective value
  market_hours_custom: bool,          // false = the default of the segments (union of their sessions)
  market_open: bool|null,
  pair_group|null,                    // effective group key: pair_group, else member, else "NSE+MCX"…
  pair_role: "primary"|"backup"|null,
  check_method: "agent"|"server"|null,   // who pings (see below)
  check_device_id|null, check_device_name|null,   // agent method: the checker PC / server
  probe_checks: [{ ip, ok: bool|null, latency_ms|null, max_ms|null, loss_pct|null, source: "server"|"agent"|"demo"|null }],
  market_uptime_today_pct|null,       // today's session so far (null before the open / on a non-trading day)
  market_uptime_30d_pct|null          // only the market hours of the last 30 days
}
LinePair = { group, member|null, segments: segment[], label, state: pair_state, title, line_ids: int[], market_open: bool }
```
- Outside view (Zabbix mode, item `orbit.outside`, see `docs/zabbix-items.md`): a static IP's `outside_ok` is true when it answers ping or any checked TCP port; `latency_ms` is the ping time (null when ping fails). The line's `outside_ok` is true when at least one of its static IPs answers, false when none does, and null when the checker sent nothing in the last 10 minutes.
- `GET /lines` → `{items: Line[], pairs: LinePair[], as_of}`. Items: trading lines first, then internet leased lines, then broadband. `pairs`: one entry per group of trading lines (two or more lines first, then single lines such as a BSE colo line).
- `GET /lines/{id}` → `Line`
- `GET /lines/{id}/metrics?metric=latency|loss|rx|tx&range=` → as for devices (trading lines: latency/loss of the first gateway IP that has data)
- `POST /lines` · `PATCH /lines/{id}` · `DELETE /lines/{id}` (these need `devices.manage`). Audited as `line.create` / `line.update` / `line.delete`.

### Trading lines (kind `exchange`)
A leased circuit from the office to a trading member's or an exchange's network (e.g. Share India over Airtel carrying NSE; CNB Finwiz over Tata carrying NSE + BSE + MCX; a single BSE colo line). There is no outside check: reachability, latency and loss of the `probe_ips` count, above all in market hours.
- Body fields: `member`, `segments` (required, at least one), `probe_ips` (IPv4 only; no loopback, link-local, multicast), `latency_threshold_ms` (1–10000), `market_hours` (end after start, same day; at least one day; the segments' default is stored as "not set"), `pair_group` (≤ 40), `pair_role`, `check_method` (default `agent`), `check_device_id` (agent method: an approved device with the Orbit agent of type pc / shared_pc / server / rdp_server / rdp_client; 404 unknown, 422 other types; ignored and cleared for `server`). 422 `validation_error` with a plain message otherwise. Changing `kind` away from `exchange` clears all of them.
- `kind: "leased"` (before migration 0008) is still accepted on input and stored as `internet`.
- **State** per line from its probe IPs: `down` = no IP answers; `degraded` = one IP fails, average loss > 2 % or average latency above `latency_threshold_ms`; `unknown` = no data (older than 3 min).
- **Group state** (`pair_state = "ok" | "degraded" | "backup" | "lost" | "unknown"`): lost = every line down; backup = a line down, another works ("Share India running on backup (Tata)"; a down backup line: "… backup line down (Airtel), running on Tata"); degraded = all work, one degraded.
- **Market hours:** IST, Monday–Friday by default: NSE/BSE 09:00–15:30, MCX 09:00–23:30 (23:55 while US daylight saving is off, early November to mid March: `market_hours.winter_end`), NCDEX 09:00–17:00; a line carrying several segments uses the union (earliest open, latest close). The `until` times of the power and Windows-update rules name that day's close. Exchange holidays are not known (a weekday holiday counts as open).
- **Who pings** (`check_method`):
  - `agent` (default; the Orbit host can't reach the trading gateways): the checker device's Zabbix host gets the template "Orbit Line Checker" and the host macro `{$ORBIT.LINE.TARGETS}` = every probe IP of the agent-method lines assigned to it; it is updated on every line save / delete, so IP changes need no reinstall. Collector `orbit.linecheck` (5 pings per IP every 30 s).
  - `server`: host `orbit-line-<id>` (group `Orbit/Lines`, `ORBIT_ZABBIX_LINE_GROUP`) with simple checks `icmpping`, `icmppingsec` (avg, max), `icmppingloss` per IP every 30 s. Removed again when the line is deleted or switched to `agent` (only a host Orbit created: name `orbit-line-<id>` + tag `orbit=line`).
  - Zabbix refusing (e.g. template not imported, checker not registered yet) → 502 `zabbix_error`, nothing saved. Demo mode makes no Zabbix calls.

## Firewalls
```
Firewall = {
  id, name, brand, model|null, mgmt_ip, branch_id|null, branch_name|null, firmware|null,
  health, online, cpu_pct|null, mem_pct|null, sessions|null, uptime_seconds|null,
  wan: [{ name, line_id|null, state: line_state, rx_bps|null, tx_bps|null }],
  vpn_tunnels: [{ name, up: bool }],
  threats_24h|null, api_connected: bool, snmp_connected: bool,
  snmp_saved: bool, api_saved: bool,  // only whether they are saved; the values are never returned
  snmp_error|null, api_error|null     // why it isn't connected: one plain line with what to ask the firewall team for
}
```
- `GET /firewalls` → `{items: Firewall[], as_of, intake}`. `intake` (security review C6; `app/firewalls/intake.py`): what the log receivers took in over the last `window_hours` (24), or null when neither has counters (demo mode, nothing set up): `{window_hours, syslog: {received, over_limit, dropped, last_sample_at}|null, traps: {received, passed, too_large, over_limit, log_full}|null}`. Syslog comes from syslog-ng's own counters (every 5 min in `<syslog_dir>/intake/`): `over_limit` = over the per-firewall (1,000/s) or total (3,000/s) rate limit, `dropped` = a full queue. Traps come from the limiter's hour files (`<snmptrap_dir>/orbit-intake/`, `infra/snmptraps/orbit-trap-limit.sh`). The Firewalls page shows it as a line, a warning when anything was lost.
- `GET /firewalls/{id}` → `Firewall`
- `POST /firewalls {name, brand, mgmt_ip, branch_id, snmp: {...}, api_token?, api_username?, api_port?, api_cert_sha256?}` → the secrets are stored encrypted and never returned
  - Read-only API login (optional in Phase 1): FortiGate: `api_token` = REST API key. Sophos: `api_username` + `api_token` = the API admin's password. `api_port` only when the admin HTTPS port isn't the default (FortiGate 443, Sophos 4444). `api_cert_sha256` pins a self-signed HTTPS certificate: 64 hex characters in any common format (colons or spaces, upper or lower case, a leading `SHA256 Fingerprint=` / `SHA-256:` label, the invisible marks the Windows certificate dialog copies); a SHA-1 fingerprint (40 hex) or anything else → 422. All four are stored together in one encrypted value; the audit log only records `api_token_set`, `api_username_set`, `api_cert_pinned`.
  - `snmp` is checked (422 for an unknown key or protocol) and stored in this form: `auth_protocol` one of `md5 sha1 sha224 sha256 sha384 sha512`, `priv_protocol` one of `des aes128 aes192 aes256 aes256c` (Zabbix codes 0–3 and 5; `aes256c` = FortiOS "aes256cisco"). The names the firewalls show are accepted: `"AES"` → `aes128` (FortiGate and Sophos "AES" is AES-128), `"SHA-256"` → `sha256`, `"SHA"` → `sha1`. The first contract's keys `username`, `auth_password`, `priv_password` are stored as `security_name`, `auth_passphrase`, `priv_passphrase`.
  - **Zabbix host (zabbix mode):** saved SNMP settings with a user name make Orbit create or update the firewall's Zabbix host `orbit-fw-<id>` (visible name "Firewall <name>", group `Orbit/Firewalls` = `ORBIT_ZABBIX_FIREWALL_GROUP`, tags `orbit=firewall`, `brand`, `firewall_id`; template "FortiGate by SNMP" or "Orbit Sophos SFOS by SNMP"; one SNMP interface on `mgmt_ip`, port 161, authPriv/authNoPriv from the passwords given; user and passwords as secret host macros `{$ORBIT.SNMPV3.USER|AUTH|PRIV}`). Its id is saved as the firewall's host. A host made by hand whose SNMP interface IP is `mgmt_ip` is used as it is and never changed. Zabbix refusing (e.g. the template is missing) → 502 `zabbix_error`, nothing saved. Deleted SNMP settings, a new `mgmt_ip` without new SNMP settings, or deleting the firewall remove Orbit's own host (only `orbit-fw-<id>` with tag `orbit=firewall`). Audit: `zabbix_host_created` / `zabbix_host_updated` / `zabbix_host_removed`.
  - `PATCH` merges the `api_*` fields into the saved login (e.g. only `api_cert_sha256`); `api_token: null` or `""` deletes the whole login.
  - `PATCH` merges `snmp` the same way: keys that are empty or missing keep their saved values (so the edit form can say "leave empty to keep"); `snmp: null` or `{}` deletes the saved SNMP settings. With a changed `mgmt_ip` nothing is merged.
  - The dashboard uses the SNMPv3 keys of switches: `{version: "3", security_name, auth_protocol, auth_passphrase, priv_protocol, priv_passphrase}`.
  - `mgmt_ip` can't be a loopback, link-local (169.254.x.x), multicast, unspecified or reserved address (422).
  - Changing `mgmt_ip` without sending new `snmp` / `api_token` in the same `PATCH` deletes the saved ones (the API login with its username, port and pin), so saved credentials are only ever sent to the address they were entered for. The audit entry then has `saved_credentials_cleared: true`.
- `POST /firewalls/{id}/test` → `{snmp_ok, api_ok, message, firmware|null, model|null, snmp_message|null, api_message|null}`
  - `snmp_ok`: the Zabbix host's SNMP interface is available. The host is Orbit's own `orbit-fw-<id>`, else the Zabbix host whose SNMP interface IP is `mgmt_ip`, else the one whose host name is the firewall's name. With saved SNMP settings and no host at all, the test creates Orbit's host (as above) and says so; Zabbix polls it within a minute.
  - `api_ok`: the saved login worked (FortiOS: `GET /api/v2/monitor/system/status` with `Authorization: Bearer <token>`; SFOS: XML API `<Login>`), 5 s timeout, TLS verified or pinned (a pin is checked in a bare handshake before the token is sent). `firmware`/`model` come from the API; `firmware` (and `model` when empty) is saved on the firewall.
  - `snmp_message` / `api_message`: one plain line each (`message` = both; demo mode sends only `message`). Failures name the cause and what to ask the firewall team for, with the address firewalls see Orbit come from (`ORBIT_FIREWALL_SOURCE_IP`, default 192.168.5.67): SNMP timeout / no route / unknown SNMPv3 user / wrong auth digest / decryption error (privacy protocol or password) / security level / engine time / no read access, from the Zabbix interface's `error`; API timeout / no route / refused / reset / TLS handshake / untrusted certificate (shows its SHA-256) / pinned fingerprint mismatch (shows both, nothing sent) / HTTP 401 (token) / 403 (trusted host `ORBIT_FIREWALL_SOURCE_IP`, read profile) / 429 (locked out) / redirect, 404 or a web page (not the HTTPS admin port, e.g. the SSL-VPN portal) / 5xx.
  - `snmp_error` / `api_error` on `Firewall`: the same lines for the card. `snmp_error` comes from Zabbix on every read (or says no Zabbix host exists yet); `api_error` is the last failed test's line, kept in memory (null after a backend restart until the next test).
- Field sources (Zabbix mode, mapping in `backend/app/providers/zabbix_firewall.py`, templates in `infra/zabbix/README.md` → "Firewalls"):
  - `sessions` is null for Sophos (no SNMP object for it).
  - `wan[]`: one entry per line with this `firewall_id`; `name` = the line's `firewall_port` (or `wanN`). rx/tx and link state come from the firewall interface whose SNMP `ifName` (or alias) equals `firewall_port`; otherwise from the line's own checks. The line itself (`GET /lines`) also takes rx/tx from that interface.
  - `threats_24h`: blocked IPS/anomaly/antivirus events (FortiGate) or IDP/ATP drops and antivirus events (Sophos) counted from syslog in the last 24 h; FortiGate falls back to its SNMP blocked-intrusions rate; null when neither is available.
  - `api_connected`: true for 24 h after a successful `POST /firewalls/{id}/test` with an API login.
  - `health`: `critical` = SNMP unavailable, CPU or memory > 90 % in every sample of the last 5 min (≥ 3 samples), or a High/Disaster Zabbix problem; `warning` = CPU or memory > 75 %, a mapped WAN interface down, or an enabled VPN tunnel down; `unknown` = no Zabbix host / availability unknown; else `ok`.

## Networks
```
Network = { id, cidr, name|null, source: "firewall"|"manual"|"agent", firewall_id|null, branch_id|null, room_id|null,
            gateway|null, vlan|null, purpose: network_purpose, devices_total, devices_online,
            devices_lan_only }          // online devices here that report "LAN only" (a hint it may be a trading LAN)
PurposeUsage = { purpose: network_purpose, networks, devices, devices_online }   // devices = distinct devices
```
- `GET /networks` → `{items: Network[], purposes: PurposeUsage[]}` (device counts include only devices in the user's scope; `purposes` lists the purposes in use, in `network_purpose` order)
- `GET /networks/devices` (`networks.view`) → `{summary: {switches_up, switches_down, routers_up, routers_down, ports_with_errors, unmanaged}, switches: NetSwitch[], routers: NetRouter[], inferred: InferredSwitch[], gateways_not_added: {ip, networks[], devices}[], has_snmp_data, as_of}`. `NetSwitch` = `{id, name, ip, online, managed, model, firmware, uptime_seconds, ports_total, ports_up, error_ports, busiest_uplink: {port, bps, pct}|null, ports: SwitchPort[]}` (`managed` = SNMP port data exists; `firmware` is parsed from sysDescr). `NetRouter` = firewall cards (`firewalls.view` also needed, else `routers` is empty) with `wan_up/wan_total` and `gateway_for` (CIDRs of networks listing its IP as gateway). `inferred` = a managed switch's port with >3 MACs, no LLDP neighbour and no known switch/firewall MAC behind it. `gateways_not_added` = gateways (Network.gateway, PCs' default gateways) that are no firewall, device or exchange-line IP; the UI links "Add as router" to `/firewalls?add=<ip>`. Built from cached provider data; no extra polling.
- `POST /networks` · `PATCH /networks/{id}` · `DELETE /networks/{id}`. Writes need `devices.manage`. `purpose` is optional on create: `"unknown"` for `source: "agent"` (the admin sets it), else `"office"`. Existing networks got `"office"` in migration 0009. Audit `network.update` adds `purpose_from` when the purpose changes.
  - `DELETE`: 409 `network_from_firewall` for `source: "firewall"` (what the firewall reports), 409 `network_in_use` while an approved device (any branch) has an address in it; the `detail` says why in plain words.
- **Networks from agents** (`backend/app/agent_networks.py`, after every Zabbix host sync and once after the demo seed): each IPv4 subnet (`ip` + `prefix` of `orbit.ips`) of a non-retired agent device gets a row with `source: "agent"`, `purpose: "unknown"`, `name: null`, `vlan: null`, `gateway` = the gateway most devices report inside it, `branch_id` = the branch of its devices when all of them (with a room) are in one branch, else null.
  - Skipped: loopback, link-local / APIPA (169.254.x.x), multicast, reserved, public and CGNAT (100.64/10) addresses, prefixes outside /8–/30, IPv6, and VPN / virtual adapters (interface name or `description`: VPN, TAP, TUN, WireGuard, OpenVPN, Forti*, Sophos, AnyConnect, GlobalProtect, ZeroTier, Tailscale, Hamachi, PPP, WAN Miniport, host-only, Hyper-V "Default Switch", WSL, VMware vmnet, Npcap, Bluetooth).
  - A subnet inside a known network of the same size or larger is not added (an admin's `10.0.0.0/8` is never split into "Not set" rows).
  - Existing rows are never overwritten (name, purpose, branch, VLAN are the admin's): the sync only fills an empty `gateway`, and an empty `branch_id` of an agent row that was never edited (`network.update` audit).
  - `orbit.ips` entries now keep the adapter `description` (in `DeviceDetail.ips[]` it is an extra field).
- **Purpose and "LAN only":** a device's `internet_expected` is false when it has an IP in a `trading` network and every other IP is in a `trading` or `management` network (management NICs are neutral). An IP maps to its most specific network; IPv6 addresses outside any known network and link-local addresses are ignored. With no networks at all, internet is expected everywhere. `trading` = exchange/trading LAN (no internet on purpose); `internet`, `office`, `branch` and `unknown` expect internet.

## Discovery (devices without the agent)
```
DiscoveryRun = { id, trigger: "schedule"|"manual", started_at, finished_at|null, duration_seconds|null,
                 sources: ("agents"|"probe"|"zabbix")[],      // what this run used
                 targets: string[], hosts_probed,              // the VM's own probe ("active")
                 agents,                                       // PCs whose neighbour table was read
                 found, new, known, retired,
                 unreliable: bool, unreliable_networks: string[],   // probe answers thrown away (see below)
                 errors: string[] }                            // "notes" on the Pending page; unreliable reasons first
DiscoveryStatus = { enabled, running, interval_minutes, sources: ("agents"|"probe"|"zabbix")[], next_run_at|null,
                    current_run: {id, trigger, started_at}|null, last_run: DiscoveryRun|null }
```
- **Sources** (`ORBIT_DISCOVERY_SOURCES`, comma separated, default `agents`):
  - `agents` (zabbix mode): the IPv4 neighbour (ARP) tables of the **approved** PCs with agent 0.2.4 (item `orbit.neighbors`, every 15 min, `docs/zabbix-items.md`). Works behind the Orbit VM's VirtualBox NAT, because every PC sees its own LANs. Pending agents are not read (an unvetted PC could fill the list with made-up entries). Tables older than `ORBIT_DISCOVERY_MAX_AGE_DAYS` (7) are ignored. **Limits (security review B9):** a new MAC becomes a pending row only when two PCs list it, or a later table (newer Zabbix clock) of the same PC lists it again (first sightings kept 2 days in app setting `discovery.first_seen`, at most 4,096); at most 32 new rows per reporting PC and 128 per run (the rest wait for the next run; the run notes count them); untouched auto-retired unknown rows are deleted after 30 days (the purge command's safety rules); neighbour entries move `last_seen_at` only of scan-found devices.
  - `active`: probes from the Orbit VM (ICMP, TCP 22, 23, 80, 135, 139, 443, 445, 515, 554, 631, 3389, 8080, 9100, reverse DNS, NetBIOS) plus Zabbix network discovery rules. **Off by default:** behind VirtualBox NAT the NAT engine answers for addresses that don't exist (the first live run, `9e9de74d0a80` on 2026-09-30, "found" 490 of 508 addresses). Only useful when Orbit runs on a machine that sits on the office LANs itself (e.g. a bridged VM on the Xeon).
  - `none` (or an empty source list after unknown words) = no source; an unknown word is ignored with a note.
- **Sanity guard (active only):** per probed network, when more than 60 % of at least 32 probed addresses answer, when every probed address (at least 8) answers on the same ports, or when at least 4 answer on every probed port, the answers can't be real. The run gets `unreliable: true`, the network is in `unreliable_networks`, the first `errors` entry says "`<network>`: scan not reliable (… answered). Almost every address answered. The Orbit VM sits behind VirtualBox NAT, which answers for addresses that don't exist, so this scan can't tell real devices apart. Nothing was added from this network.", nothing from that network is added or marked seen (Zabbix discovery results in it are dropped too), and the run retires nothing.
- `GET /discovery/status` → `DiscoveryStatus` (needs `devices.view`). The last 20 runs are kept in `app_settings` (`discovery.runs`), so `last_run` shows the previous run after a restart.
- `POST /discovery/run` → 202 `{run_id, started: bool}` (needs `devices.manage` and the "all branches" scope, else 403 `forbidden`; audited as `discovery.run`).
  - Networks from the Networks page are scanned only when they are private ranges. Public ranges are scanned only if listed in `ORBIT_DISCOVERY_SUBNETS`.
  - `started: false` means a run was already going; `run_id` is that run. Runs never overlap.
  - 409 `discovery_disabled` when `ORBIT_DISCOVERY_ENABLED=false` (the default).
- Finds land in `/devices/pending` as `type: "unknown"`, `state: "pending"`, `discovered_by: "scan"`, with `guessed_kind`, `open_ports` and `last_seen_at`. Key `SCAN-<MAC>` (e.g. `SCAN-3C:52:82:1A:7F:02`) when a PC reported the MAC, else `SCAN-<ip>`. A `new_device` event is raised the first time a device appears ("Unknown device found on the network: 192.168.5.40 (HP)").
  - One find per MAC, however many PCs list it; a MAC with several addresses is one device (`ips[]`, up to 8, the most recently confirmed first). A device whose MAC changes address (DHCP) keeps its row; a nameless one's host name (its IP) follows.
  - `hardware.discovery` adds for agent finds: `mac`, `vendor` (a maker hint from a small built-in list of MAC prefixes, e.g. HP, Canon, Epson, Hikvision, Fortinet; "Private MAC (phone, laptop or virtual)" for a locally administered MAC; absent when unknown), `neighbor_state` (the best state any PC reported: `reachable | permanent | stale`), `seen_by` (up to 5 PC names), `reporters`, `last_confirmed_at`, and `first_run_id` (the run that listed it first). `guessed_kind` uses the ports, else the maker (printer / camera / network_device / linux makers). `notes` of a new agent find: "Found in the network neighbour (ARP) tables of PCs with the Orbit agent. Maker (from the MAC): HP".
  - An existing `SCAN-<ip>` row takes the MAC when a PC reports one for that address (no second row); the probe's ports are kept.
- **Seen:** only a `reachable` neighbour entry (or a probe answer) is proof the device is there now and moves `last_seen_at` (to the time of that PC's table, not the run time). A device known only from `stale` or `permanent` entries is listed with the time it was first reported; stale entries can outlive a device that left (Windows keeps them until its cache fills or the PC restarts).
- The MAC or an IP of a known device (any device except a pending unknown one, e.g. an agent PC's MAC from `orbit.ips`) only updates that device's `last_seen_at` (reachable only). A firewall's management IP is never listed.
- Pending unknown devices not seen for `ORBIT_DISCOVERY_MAX_AGE_DAYS` (7) are retired automatically, and those whose IP or MAC now belongs to a known device at once (`hardware.discovery.superseded_by`). A retired one comes back as new only on a reachable entry or a probe answer, never on a stale one. One removed by an admin (`DELETE /devices/{id}`) stays hidden. One **ignored** on the Pending page (`POST /devices/{id}/ignore`) stays hidden by its IP, whatever its key, and by its MAC when known; discovery only updates its `last_seen_at` until it is restored.
- **Clean-up of a bad run** (no endpoint): `python -m app.discovery_cli purge-scan-run --run <id> [--from <UTC> --to <UTC>] [--apply] [--skip-referenced]` in the backend container, run by `infra/host/Clear-OrbitScanFinds.ps1`. Dry run by default. Deletes (not retires) the untouched finds the run created (pending or auto-retired, never approved, key `SCAN-<ip>`, host name = IP, default note, no room / alias / details / links, no audit entry, `first_run_id` absent or that run) and their `new_device` events; refuses when any other row points at one (another event, a job, a session, a schedule, a rollout, a `superseded_by`) unless `--skip-referenced`. `python -m app.discovery_cli runs` lists the saved runs.

## Audit
- `GET /audit?user_id=&action=&from=&to=&limit=&offset=` → `{items: [{id, at, user_id, username, action, target_type|null, target_id|null, target_name|null, detail: object, ip}], total}` (needs `audit.view`). `target_name` = the target's name now: a staff account's username, a device's host name, or for a bulk approval (`target_id` null) the approved devices ("A, B, C and 2 more"); null when unknown or deleted. `action` matches any part of the key (`login` finds `auth.login` and `auth.login_failed`).
- Every write (POST/PATCH/DELETE), every login (success or fail) and every logout is audited.

### PDF export (T9, `routers/exports.py`)
Every page's "Export PDF" builds the file in the browser (pdfmake in a Web Worker, preview with pdf.js) from the same API calls the page makes, so it holds only what the user can already see. The server only names the firm and records the export.
- `GET /exports/info` → `{firm_name}` (any signed-in user): the name printed above the title (Reports settings, `""` = none).
- `POST /exports/log` `{page, title?, note?, sections: string[] (≤ 40), rows, device_id?}` → 204 (any signed-in user). `page` must be one of the export pages (`EXPORT_PAGES`, the same 32 keys as `frontend/src/lib/export/registry.ts`, checked by `registry.test.ts`): overview, devices, device, placement, pending, rdp, logins, security, alerts, lines, firewalls, networks, network-devices, usage, jobs, job, scripts, software, power-schedules, messages, windows-updates, restrictions, work-hours, app-usage, copy-paste, compliance, locations, install-codes, staff, categories, agent-updates, audit; anything else → 422. Each section: lower-case key `^[a-z0-9][a-z0-9_-]*$` (≤ 64); `title` ≤ 200, `note` ≤ 500 (both kept as one line, with control and bidi characters removed); `rows` ≥ 0; extra fields → 422. At most 30 a minute per user, then `429 too_many_requests` with `Retry-After`. Audit `export.pdf` `{page, title, note?, sections, rows, format: "pdf"}`, target the device only when the user sees it. Never the exported data. Best effort: the browser sends it after the file is saved and ignores a failure.

## Agent updates
Signed, staged updates of the Orbit agent (operator guide: `docs/setup/07-agent-updates.md`). Packages are built and signed on the host PC and registered with `python -m app.agent_update_cli register <folder>` inside the backend container, or uploaded as a signed release bundle (checked, never signed, by the server: see **Agent releases** at the end of this file). Files live in `ORBIT_AGENT_PACKAGES_DIR/<version>/` (`orbit-agent-<v>.zip`, `manifest.json`, `manifest.sig`, optional `rollback.json` + `rollback.sig`).

### Signed files (checked by the backend when registering, and again by every PC)
```
update-pubkey.txt = { alg: "RSA-PKCS1-SHA256", key_id, n: base64, e: base64 }     // RSA ≥ 3072 bits
                    key_id = first 16 hex of SHA-256(modulus bytes without leading zeros)
manifest.json     = { format: 1, product: "orbit-agent", version: "x.y.z", created_at, min_installer_version,
                      source_commit|null, notes, package: "orbit-agent-<v>.zip", package_sha256, package_size,
                      files: [{ path, sha256, size }] }        // paths: [A-Za-z0-9_.-] segments joined by "/", no ".."
                    // must list installer/Install-Orbit.ps1, updater/updater.ps1 and VERSION
manifest.sig      = { alg: "RSA-PKCS1-SHA256", key_id, sig: base64 }   // RSASSA-PKCS1-v1_5 SHA-256 over the exact bytes
rollback.json     = { format: 1, kind: "rollback", product: "orbit-agent", version, manifest_sha256, issued_at, expires_at }
                    // expires_at - issued_at ≤ 31 days; signed like the manifest (rollback.sig)
```
Versions are immutable: registering a version again with other content fails.

### Agent routes (no session)
Every call sends `Authorization: Orbit-Agent <id>`, the PC's random update identity (64 hex, `C:\ProgramData\Orbit\update-id.txt`). The first identity seen for a device is kept (trust on first use). Another one gives `403 {code:"agent_identity_mismatch"}` until a super admin resets it. Missing or malformed: `401 {code:"agent_auth_required"}`. Rate limits (in memory, per device key, plus 1200 calls/min for all agents together; never per IP because of the VirtualBox NAT): update-check 6 per 10 min, report 20 per 10 min. Over the limit: `429 {code:"too_many_requests"}` with `Retry-After`.

| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | `/agent/update-check` | `?device_key=&version=x.y.z[&platform=linux][&caps=mesh_repair][&mesh_node=node//...]` | `UpdateCheck` (below). T7: `caps` = what the updater can do (kept as `agent_update_status.caps`); `mesh_node` = the MeshCentral node id in the PC's registry, vouched for by this identity (`agent_update_status.mesh_node_id/_at`: the only id that re-links remote control by itself; 422 when it is not a node id). Unknown device key: `{update:false, reason:"unknown_device"}` and nothing is stored. The Linux updater sends `platform=linux`; Windows updaters send nothing. A platform that is not the device's own (`Device.os`) gets `{update:false, reason:"wrong_platform"}`. |
| POST | `/agent/report` | `{device_key, version, target_version?, status: "started"\|"updated"\|"failed"\|"rejected", error?}` | `204`. `version` = installed now. `updated` also sets the device's `agent_version`. 404 `unknown_device`. |
| GET | `/agent/files/{version}/{name}` | – | The file, only for registered versions and only `manifest.json`, `manifest.sig`, `rollback.json`, `rollback.sig`, `orbit-agent-<v>.zip`; else 404. |
| GET | `/agent/files/linux/{version}/{name}` | – | The same for registered **Linux** versions (`<packages dir>/linux/<v>/`, package `orbit-agent-linux-<v>.tar.gz`). |
| GET | `/agent/latest` | `?device_key=&version=x.y.z&platform=windows\|linux` | **No identity needed, no database write** (agent 0.3.1 session helpers). `{update, reason, version, kind, check_after_seconds}`: the offer `/agent/update-check` would make, without download addresses. Its own rate limit: 10 per 10 min per device key (separate from update-check). 422 for a bad version. |
| GET | `/agent/mesh-repair/files/{version}/{name}` | `?device_key=` | "Repair remote control" (T7): `release.json`, `release.sig`, and `meshagent.exe` (the MeshCentral agent alone, read from the zip and checked against `release.json` `installer.meshagent`) or, for older releases without that entry, `installer.zip`. Only with the device's own identity (no first-use claim: 403 otherwise) and only while it has an open repair for exactly that version (else 404 `no_repair`). 12 per hour per device key, counted after the identity check (before it only the global cap). |
| POST | `/agent/mesh-repair` | `{device_key, id (16 hex), status: "done"\|"failed"\|"refused", detail?, node_id?}` | `204`; 404 `no_repair` for another id or a request that is no longer open (a late or repeated result is ignored). Event `mesh_repair` and audit `remote.repair_result`. A `done` with `node_id` vouches for that node (identity-bound) and links it as soon as MeshCentral lists it, also over an old node that is known but not online. |

```
UpdateCheck = {
  update: bool,
  reason: null | "no_rollout" | "paused" | "up_to_date" | "newer_installed" | "rollback_not_signed" | "package_missing" | "unknown_device",
  version: "x.y.z"|null,            // the target version of the rollout that governs this device
  kind: "upgrade"|"rollback"|null,
  manifest_url, signature_url, package_url,            // relative: /api/agent/files/<v>/...
  rollback_url|null, rollback_signature_url|null,      // only for kind "rollback"
  check_after_seconds: 900,
  zabbix_stale: bool,                                 // agent watchdog (below); older updaters ignore it
  mesh_repair: null | {id, version, release_url, release_signature_url, package_url,   // T7, only to updaters
                       package: "exe"|"zip", replace_unknown: bool}                    // that sent caps=mesh_repair
}
```
- **Agent watchdog (`zabbix_stale`, req 28):** `true` when this device's last Zabbix data (`Device.last_seen_at`) is older than 20 minutes while the updater is reaching Orbit (so the PC is on and the Zabbix agent itself stopped sending — the 34-hour silence of 27-28 Sep). Agent 0.2.3's updater then restarts the "Zabbix Agent 2" service, at most once an hour. A device never seen yet is not flagged (a fresh install is left alone while Zabbix starts).
- **Which rollout governs a device:** rollouts are checked newest first; the first that matches wins, even when paused (the device then waits). `devices` targets match by id (always 100 %); `branches` by the device's room's branch; `rooms` by room; `all` = every non-retired agent device (`pc`, `server`, `rdp_server`, `shared_pc`, `rdp_client` with `discovered_by: "agent"`). A share below 100 % takes the devices whose stable bucket `SHA-256("<rollout id>:<device_key>") mod 100` is below it, so widening only adds devices.
- **Offer:** target > installed → `upgrade`. Target < installed → only for a `rollback` rollout with a valid (unexpired) signed rollback authorization, else `newer_installed` / `rollback_not_signed`. Files missing on disk → `package_missing` (always the case for demo versions).
- The device key matches `devices.device_key` exactly, or after removing characters outside `[A-Za-z0-9._:-]` (the installer's HostMetadata spelling).
- **Platforms (migration 0024):** every published version has `platform` `windows` or `linux` (unique per platform + version, so one number can exist once on each). Linux packages: `manifest.json` with `product: "orbit-agent-linux"`, `package: "orbit-agent-linux-<v>.tar.gz"`, and must list `install-orbit-linux.sh`, `updater/orbit_updater.py` and `VERSION`; same key, signature and rollback rules (`rollback.json` product `orbit-agent-linux`). A rollout covers only devices of its version's platform, also for `all`, `branches` and `rooms`; `reason` may also be `wrong_platform`.

### Admin routes (super admin only; staff get `403 forbidden`; every write is audited)
Everything that sends code to PCs needs a step-up (`403 step_up_required`, see Auth): creating a rollout or rollback, resuming one, widening its share (a higher `percent`) and resetting a PC's update identity. Pausing and narrowing never ask. Staff always get `forbidden` first, never the password prompt.
| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/agent-updates` | – | `AgentUpdatesPage` |
| POST | `/agent-updates/rollouts` | `{version, platform?: "windows"\|"linux", kind: "update"\|"rollback", target: "devices"\|"branches"\|"rooms"\|"all", target_ids: int[], percent: 1..100}` | `201 AgentRollout`. `platform` left out: the Windows version of that number, else the Linux one. 404 unknown version; 422 empty or unknown targets (picked devices must be agent devices **of the version's platform**); 409 `rollback_not_signed` for a rollback without a valid authorization. Audit `agent_update.rollout` / `agent_update.rollback` (target `agent_rollout`, detail with `platform`). |
| POST | `/agent-updates/rollouts/{id}/pause` · `/resume` | – | `AgentRollout`. Audit `agent_update.pause` / `agent_update.resume`. |
| PATCH | `/agent-updates/rollouts/{id}` | `{percent: 1..100}` | `AgentRollout`. 422 for a `devices` rollout. Audit `agent_update.percent` (with `from_percent`). |
| POST | `/agent-updates/devices/{device_id}/reset-identity` | – | `204`. The next identity is trusted. Audit `agent_update.reset_identity`. |

```
AgentUpdatesPage = { as_of, latest_version|null, versions: AgentVersion[], rollouts: AgentRollout[] (newest first),
                     devices: AgentDevice[], totals: {devices, updated, pending, failed, not_checking_in, no_rollout,
                     no_agent_version},
                     linux_devices: LinuxAgentDevice[],   // Linux devices, apart: never in devices or totals
                     linux_installer_version|null,        // the newest Orbit-Agent-Linux-<v>.tar.gz on the server
                     latest_linux_version|null }          // the newest published Linux version (latest_version: Windows)
LinuxAgentDevice = { device_id, hostname, type, branch_name|null, room_name|null,
                     current_version|null,     // the Linux agent's own version line (0.1.x), not a Windows release
                     newer_installer: bool|null, last_seen_at|null,   // true: a newer Linux installer is on the server
                     // Linux agents with the updater take Linux rollouts: the same fields as AgentDevice
                     state, target_version|null, error|null, rollout_id|null, last_check_at|null, last_report_at|null }
AgentVersion = { id, version, platform: "windows"|"linux", built_at|null, published_at, published_by, notes, file_count,
                 package_size, package_sha256, key_id, min_installer_version, source_commit|null, demo: bool,
                 files_present: bool, rollback_available: bool, rollback_expires_at|null, devices_on: int }
AgentRollout = { id, version, platform: "windows"|"linux", kind, target, target_ids, target_labels: string[], percent, paused, created_at, created_by,
                 updated_at, devices_governed, devices_updated, devices_failed,
                 devices_pending,   // of devices_governed: PCs still in Pending (updated too; the page says "N waiting in Pending")
                 state: "active"|"paused"|"finished"|"superseded" }  // superseded: newer rollouts decide for all the
                 // devices it covers; finished: every device it decides for runs its version (no Pause on either)
AgentDevice  = { device_id, hostname, type, branch_id|null, branch_name|null, room_id|null, room_name|null,
                 current_version|null,  // the newest of the Zabbix inventory's and the updater's version (also the
                                        // device page's agent_version, reports and remote-control checks)
                 target_version|null,
                 state: "identity_mismatch"|"rejected"|"failed"|"updating"|"pending"|"paused"|"updated"|"no_rollout"|"not_checking_in",
                 error|null, rollout_id|null, last_check_at|null, last_report_at|null }
```
- `current_version` = what the PC's updater last reported, else the inventory's `agent_version`. `totals.pending` counts pending + updating + paused; `totals.failed` counts failed + rejected + identity_mismatch.
- A device that never reported an Orbit agent version and whose updater never checked in (e.g. a Linux host from Zabbix approved by mistake) is not in `devices` and not in the other totals; `totals.no_agent_version` counts them. Room target labels read "Branch → Room".
- The page shows "Not checking in" with a reason: agents below 0.2.0 have no updater ("Agent 0.1.0 has no updater — reinstall with the current installer").
- Demo mode seeds versions 0.1.0 (with a rollback authorization) and 0.2.0 (both `demo: true`, no files), a rollout of 0.2.0 to three test PCs and status rows.

## Agent installer ("Install agent" on PCs without the agent)
The installer zip `Orbit-Agent-Installer-<x.y.z>.zip` (built by `infra/tools/New-OrbitInstallerZip.ps1`, copied into the VM with `-Upload`, every version kept) lives in `ORBIT_AGENT_INSTALLER_DIR` (VM: `/opt/orbit/agent-installer`, mounted read-only). The backend only reads it; the version a super admin chose for new installs is offered, else the newest (by version number). Other files, folders and zips over 200 MB are ignored. Installer zips also come from signed release bundles uploaded on the dashboard, and a super admin can choose the version new installs get: see **Agent releases** at the end of this file. Errors never show folder or file paths.

| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | `/agent-installer` | – | `{available, version\|null, filename\|null, size_bytes\|null, sha256\|null, built_at\|null, reason\|null}`. No folder or no zip: `available: false` + a plain `reason` naming `New-OrbitInstallerZip.ps1 -Upload`. Needs `devices.install`. |
| GET | `/agent-installer/download` | `?device_id=` (optional, audit only) | The zip (`application/zip`, attachment, `Cache-Control: no-store`). Session + `devices.install`; 404 `no_installer`; 404 for a device the user can't see. Audit `agent.installer_download` (`via: "dashboard"`). |
| POST | `/agent-installer/link` | `{device_id?}` | `{url, expires_at, version, filename}`: `url` is relative (`/api/agent-installer/download?token=…`), valid 1 hour. Needs `devices.install`. 404 `no_installer`. Audit `agent.installer_link` (`link_id`, `expires_at`). |
| GET | `/agent-installer/download` | `?token=` | The zip, **without a session** (a browser on the PC itself). The token is signed with its own key (derived from `ORBIT_SECRET_KEY`, audience `orbit:agent-installer`), bound to one zip version and to the user who made it. 403 `link_expired` / `link_invalid` (tampered, another purpose, a session cookie) / `link_revoked` (maker disabled or lost `devices.install`), plain messages; 404 `no_installer` when that version is gone. Audit `agent.installer_download` (`via: "link"`, `link_id`, as the maker). |

- Rate limits (in memory, never per IP because of the VirtualBox NAT): 10 downloads per link per hour, 30 downloads + links per user per 10 min, 120 installer downloads in total per 10 min → `429 too_many_requests` with `Retry-After`.
- The dashboard builds the link for the PC's own LAN: `https://192.168.72.67:<port>` for a 192.168.72.x PC, else `https://192.168.5.67:<port>` (the PC has no `orbit` hosts entry before the install).

### Install Orbit by IP (push install through a relay PC, `app/push_install.py`, `routers/agent_push.py`)
Installs the agent on PCs that have **no** Orbit yet, by their IP/hostname, without touching them. A **relay** (an approved Windows PC that already runs the Orbit agent, has a MeshCentral link, is online now, and is in the user's manage scope) runs one SYSTEM PowerShell through MeshCentral that, per target PC: tests TCP 445 + 135, downloads the installer zip from Orbit (the one-time token below, pinned to the Orbit root CA), copies it to `\\target\ADMIN$\Temp\OrbitSetup-<guid>` over a temporary SMB mapping with the typed credentials, runs `Install-Orbit.ps1` through a one-time SYSTEM scheduled task (`schtasks /S /U /P`), waits for the result, cleans up, and reports `ok` / `unreachable` / `access_denied` / `install_failed`. It reuses `agent/installer/Push-OrbitInstall.ps1`'s logic. A PC that installs then lands on **Pending** by itself (normal auto-registration).

The push is a **control job** of kind `agent.push_install` on the relay (one target = the relay). The per-PC results are in that job target's `output`; the target is `ok` when every PC installed, else `failed` with a one-line count. Right: `devices.install` + step-up ("Confirm it's you"). At most **50** targets per job; **one** push per relay at a time.

**Credentials never persist.** The typed Windows admin password is never stored, logged, audited or returned: the job params keep a **redacted** copy (`username`, `targets`, `relay_device_id`, `installer_version`; no password), the real credentials live only in the job runner's memory for that one run (`JobRunner.put_job_secret`, TTL ~35 min; a restart loses them and the job fails with "credentials no longer available"), the relay script carries them base64-encoded inside the MeshCentral run-command (never logged) and prints them nowhere, and the handler scrubs the password from the output/error before anything is stored. Audit `agent.push_install` holds `{targets, relay, installer_version}`, never the credentials.

| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | `/agent-push/relays` | `?target=<ip\|host>` (optional) | `{items: Relay[], suggested_id\|null, as_of}`, `Relay = {id, hostname, primary_ip\|null, branch_name\|null, room_name\|null, online, same_subnet}`. Online + same-`/24`-as-target first; `suggested_id` is the best online one. Needs `devices.install`. |
| POST | `/agent-push` | `{targets: string[], username, password, relay_id?}` | A `Job` (kind `agent.push_install`). `relay_id` omitted → the suggested online relay. Needs `devices.install` + step-up. Errors: 422 `validation_error` (bad/empty targets, >50, no username), 404 `not_found` (relay outside scope) / `no_installer`, 409 `bad_relay` / `no_relay` / `relay_offline` / `relay_busy`, 403 `step_up_required`. |
| GET | `/agent/push-installer` | `?token=` | The installer zip (`application/zip`), **no session** — for the relay's SYSTEM script only. One-time, 15-minute signed token (own key, audience `orbit:push-install`). 403 `token_expired` / `invalid_token` / `token_used`; 404 `no_installer`. Audit `agent.push_install_download`. |

### Repair PC Helper (request 142, `app/helper_repair.py`, `routers/helper_repair.py`)
For a PC whose own updater is broken or missing: Orbit reinstalls PC Helper through MeshCentral, as SYSTEM, on the PC itself. The job's script stops at once when an Orbit install runs on the PC (`install.lock` younger than an hour, or the task "Orbit Install" running) or the system drive has under 500 MB free; downloads the installer zip over HTTPS pinned to the Orbit root CA (the CA comes from the zip itself and travels in the script) and checks its SHA-256; unpacks it into a fresh SYSTEM/Administrators-only folder; runs `Install-Orbit.ps1` from a one-time SYSTEM task `\Orbit\Orbit Repair` — `-Upgrade` when `installed.json` exists, else `-Role <pc|server|rdp_server> -SkipMesh` (remote control is never replaced) — and waits up to 7 minutes. Never a restart. The installer: the one new installs get when it is at least as new as the PC's PC Helper, else the newest that is.

| Method | Path | Body / query | Returns |
|---|---|---|---|
| POST | `/devices/{id}/agent/repair-helper` | – | `201` a `Job` (kind `agent.repair_helper`, expires in 30 min). `devices.manage` + `remote.control` + step-up, manage scope. 409 `not_windows` / `device_not_approved` / `no_mesh_link` / `device_offline` / `update_running` (an install runs or ended < 30 min ago) / `market_hours` (a trading PC: "repair PC Helper after the market closes …") / `repair_running` (one open repair per PC); 404 `no_installer`; 429 (2 per PC per 10 min). Audit `agent.repair_helper` (`job_id`, `installer_version`; refusals with the code). |
| GET | `/agent/repair-installer` | `?token=` | The installer zip, **no session**, for that script only: one-time, 15-minute signed token (own key, purpose `helper-repair`, bound to the version, job and device). 403 `token_expired` / `invalid_token` / `token_used`; 404 `no_installer`; 429 for more than 120 downloads in 10 min. Audit `agent.repair_helper_download`. |

The job's result (`ControlJobTarget.reason`): "PC Helper repaired: upgrade finished OK" (ok), "…started; it was still running when Orbit stopped waiting" (ok; the PC reports its version when done), or failed with "an Orbit install runs on the PC now", "the PC's system drive is full", "an antivirus or a permission blocked a file", "the PC could not download the installer from Orbit", "PC Helper repair failed: … exit code …" plus the install log's last lines. Jobs of this kind are listed for `devices.manage`.

### Update to latest (request 146, `app/update_to_latest.py`, `routers/update_to_latest.py`)
The device page's Status card shows "Update to latest (x.y.z)" next to the Agent version when the PC runs an older PC Helper than the installer new installs get. One explicit admin action: Orbit warns the people signed in on the PC (msg.exe through MeshCentral, as "Message to PCs", needs no `messages.send`), then updates the PC now, **also on a trading PC during market hours**. Orbit picks the way itself: `update_now` when the PC's own updater checked in within 30 minutes and the version is a signed release (a rollout for just this PC, the PC skips the market-hours hold for one hour, and its updater task starts now, as check-now; if the task can't start, the rollout is taken back and the second way runs), else `repair` (Repair PC Helper, a control job of kind `agent.repair_helper`, also past the market-hours hold). The hold is skipped only by this action; rollouts, the automatic runs and the Repair button keep it.

| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | `/devices/{id}/agent/update-to-latest` | – | `{outdated, can_update, blocker, current_version, target_version, path ("update_now"/"repair"/null), market_hours, market_hours_note, warning_text}`. `outdated` is false for Linux and unapproved PCs and PCs on the latest (no button); `can_update` false with a plain `blocker` (PC off, no remote control, an install or a repair running, no installer, view only). `devices.manage` + `remote.control` (403 otherwise), device in scope. |
| POST | `/devices/{id}/agent/update-to-latest` | `{confirm: "update"}` | `{started, path, message, job_id (the repair job, else null), from_version, to_version, market_hours_overridden, warning_sent, warning_note}`. `devices.manage` + `remote.control` + step-up, manage scope. 422 `confirm_word` (the word `update`, capitals and spaces ignored); 409 `not_windows` / `device_not_approved` / `no_mesh_link` / `device_offline` / `update_running` / `up_to_date` / `repair_running`; 404 `no_installer`; 429 `too_many_requests` (once per 5 minutes per PC). A warning that fails never blocks the update: `warning_sent` is false and `warning_note` says why. Audit `agent.update_to_latest` (`ok` / `refused` / `failed`): user, PC, `from_version`, `to_version`, `path`, `market_hours_overridden` (true with `note: "market hours overridden: …"` when the market was open for a trading PC), `warning_sent`, `warning_note`, `rollout_id` or `job_id`. |
## Phase 2 control
Every control action goes through the guard rails above (`app/control.py`: right → device → approved → manage scope → step-up) and becomes a **control job** (`app/jobs.py`): one job, one target per device, each with its own state. Devices that are off wait (`waiting`) until they come back or the job expires (24 h by default). Remote sessions are the exception: they give a link at once, no job.

MeshCentral is reached through one interface (`app/mesh/base.py` `MeshApi`): the real client in zabbix mode (needs `ORBIT_MESH_TOKEN_KEY`), a fake in demo mode that answers at once. A device can be controlled only through the MeshCentral node id **its own Orbit agent reported** (`mesh_node_id`, security review D1); without it a target fails with "No remote-control link …".

### Jobs
Model (shared by every kind):
```
Job = { id, kind: "power.restart"|"power.shutdown"|"power.sleep"|"power.wake"|"power.cancel"|"script.run"|"software.install"|"screenshot"|"message"|"windows.update"|"agent.push_install",
        title, status: "queued"|"running"|"done"|"cancelled", forced: bool, created_by, created_at, started_at|null,
        finished_at|null, expires_at|null, schedule_id|null, params: {…kind-specific},
        counts: {queued, waiting, running, ok, failed, refused, skipped, cancelled, expired, total} }
JobTarget = { id, device_id, hostname, branch_name|null, room_name|null,
              status: "queued"|"waiting"|"running"|"ok"|"failed"|"refused"|"skipped"|"cancelled"|"expired",
              reason|null, output|null, exit_code|null, attempts, started_at|null, finished_at|null }
```
(endpoints: see "Jobs, scripts and software" below)

### MeshCentral link and remote sessions
Orbit talks to MeshCentral as one MeshCentral account (`ORBIT_MESH_USER`), with short login cookies made from MeshCentral's login token key (`ORBIT_MESH_TOKEN_KEY`; both written by `bootstrap.sh`, see `docs/setup/03-inside-vm.md` §10). Only devices in MeshCentral's device group **Orbit** are used. The MeshCentral sync copies their online state into `mesh_nodes` every `ORBIT_MESH_SYNC_SECONDS` (60).

**Device link** (`DeviceDetail.remote.mesh`, `app/remote.py`):
```
mesh = { linked: bool,        // the device's own Orbit agent reported its MeshCentral node id (remote.mesh_node_id)
         node_seen: bool,     // MeshCentral lists that node (last sync)
         online: bool|null,   // its MeshCentral agent is connected (null while not seen)
         reason|null }        // why a remote session can't start now; null = it can
```
Reasons: "Remote control works only for PCs and servers with the Orbit agent (Windows or Linux)" (switch, printer, …), "No Orbit agent on this PC: …" (agentless), "This PC's Orbit agent is older than 0.2.1: update it to link remote control", "The Orbit agent hasn't reported a MeshCentral id yet: is the MeshCentral agent installed on this PC?", "MeshCentral hasn't seen this PC yet", "The PC is off, or its MeshCentral agent isn't connected" ("server" instead of "PC" for servers and RDP servers).

**Remote-control link (T7)** (`DeviceDetail.remote_link`, `app/remote_link.py`): why remote control works or not, in plain English, with what to do.
```
remote_link = { state: "ok"|"offline"|"unknown_node"|"no_mesh_agent"|"other_server"|"blocked"|"not_reported",
                 reason|null, fix|null,
                 antivirus: "yes"|"likely"|"no"|"unknown",   // yes: Defender flagged it; likely: its program file is gone
                 antivirus_note|null,  // the answer in words; "unknown" also when Defender's log is unreadable or
                                       // another antivirus is the active one ("Can't tell: Quick Heal is ...")
                 broken: bool,       // it should work on this device but doesn't (filter + alert below)
                 applies: bool,      // false: switches, printers, devices without the Orbit agent
                 report: null | {service, start_type, exe, msh, server_host, server_port, server_ours, group_ours,
                                  checked_host, checked_port, reachable, defender_threat, defender_at, defender_action,
                                  skipped, checked_at},
                 can_repair: bool, repair_blocker|null,
                 can_replace_unknown: bool,   // no readable .msh: only "Replace anyway"
                 repair: null | {status: "requested"|"sent"|"done"|"failed"|"refused"|"expired", requested_at, requested_by,
                                  sent_at|null, finished_at|null, detail|null, replace_unknown: bool,
                                  waits_for_close|null} }   // a Trading PC in market hours: runs after this close time
```
- `unknown_node`: the node id the device reported is not in MeshCentral's list (Orbit's group), judged only while that list is current (last good sync within 30 min; `mesh_nodes.updated_at` = the last sync that listed the node). `other_server`: its `.msh` names another server than `mesh.orbit`, or another device group (compared by a 16-hex hash of the group id; the PC never sends the id). `blocked`: a Defender detection (events 1116/1117, 30 days) of its files, its program file missing, or its service stopped / disabled. `offline` is `broken` only while the PC itself is online. Not broken (no alert, not in the filter): a PC installed without MeshCentral on purpose (`-SkipMesh`, kept in installed.json `skip_mesh`, reported as `report.skipped`), a Linux device without the MeshCentral agent. Without `report` (agents without the T7 code, Linux) the state comes from MeshCentral's list alone.
- `report` is the T7 agents' `orbit.inventory` `mesh_agent` (`agent/collectors/MeshAgentStatus.ps1`), kept as `Device.hardware.mesh_agent`.
- **"Checking remote control…"** (O78, request 142): `remote_link.checking` and `remote.mesh.checking` (bool, default false). For 10 minutes after the control loops start (a deploy), and while no MeshCentral sync has finished since then (at most 1 h), a node that is not listed as connected but was connected within a day gives `checking: true`, reason "Checking remote control… Orbit started a few minutes ago and is still reading MeshCentral's list", `state: "offline"`, `broken: false` (no alert, not in the filter); `mesh.online` stays false, so nothing can start yet. The device page chip shows "Checking remote control…".
- **Devices filter:** `GET /devices?remote=broken` = the devices whose `remote_link.broken` is true.
- **"Invalid node id"** from MeshCentral (remote sessions, files, and power / screenshot / script jobs): the error says the device's `reason` and `fix`, never MeshCentral's text; status codes stay (502 `mesh_error`; a job target `failed`). A job target that waits for a device whose link is broken says `Waiting: <reason>`.
- **Automatic re-link** (`device_identity.auto_relink`): only a node id the PC's own updater vouches for with its update identity (its check-in's `mesh_node` within 2 h, or a repair result). An id seen only in the Zabbix report (which a LAN device could forge through the PC's own host) stays an identity claim. The vouched node must be listed by MeshCentral, used by no other device that is not retired, and not "kept" (ignored) by an admin before; and the stored node must be unknown to MeshCentral, or offline with its last connection 7+ days old while the new one is online, or (a repair the admin asked for, finished within 24 h) simply not online. Then: audit `device.mesh_relink` (user "Orbit (automatic)"), event `mesh_relinked` "Remote control re-linked: …". A copied PC never re-links by itself. One node belongs to one device (unique index, migration 0028): linking takes it from a retired device first; an admin's accept of a node another device uses is 409 `mesh_node_in_use`.

| Method | Path | Body | Returns |
|---|---|---|---|
| POST | `/devices/{id}/remote-link/repair` | `{replace_unknown?: bool}` | `remote_link` with the new `repair`. Needs `devices.manage` and `remote.control` + the guard rails (scope, step-up). 409 `nothing_to_repair` (not broken), `cannot_repair` (`repair_blocker`: Linux, another server's agent, an updater without the `mesh_repair` capability, no readable `.msh` without `replace_unknown`), `repair_pending` (an open request younger than 30 min), `no_update_channel` (its updater never checked in), `no_signed_installer` (none as new as the PC's agent); 429 after 10 requests per user and hour. Audit `remote.repair` `{request_id, installer_version, state, replace_unknown}`. |

How the repair works (`app/mesh_repair.py`): the request waits in app setting `mesh_repair:<device id>`; the PC's next `/agent/update-check` with `caps=mesh_repair` gets `mesh_repair` and the request becomes `sent` (a Trading PC only after the market closes: `repair.waits_for_close`). The updater checks `release.json` with `release.sig` (the update key) and refuses a release older than its own agent. It then takes the MeshCentral agent alone (`installer.meshagent` path, size and SHA-256 in the signed `release.json`; `New-OrbitRelease.ps1` adds it) or, for older releases, the zip (its signed size and SHA-256) and its one `agent/installer/bin/meshagent*.exe`; runs it with `-fullinstall`, and reports to `/agent/mesh-repair`. It refuses when the PC's MeshCentral agent belongs to another server, and when its `.msh` can't be read unless the admin chose "Replace anyway". A request not picked up in 24 h shows `expired`; a done repair's node is looked at for 24 h (until linked).

**Remote sessions** (req 7, 16). A session is a MeshCentral guest link for that one device, made by Orbit's account: staff never get a MeshCentral account. The link ends, and MeshCentral closes the session, at `expires_at` or when it is ended early. The link is returned only to the requester; Orbit never stores or logs it.

| Method | Path | Body | Returns |
|---|---|---|---|
| POST | `/devices/{id}/remote` | `{kinds: ("desktop"\|"terminal"\|"files")[], view_only: bool, session_id?: int, session_user?: str}` | `RemoteSession`. `kinds`: 1–3, each at most once; `view_only: true` only with `["desktop"]` (422 otherwise). `session_id` (0–65535) + `session_user` (the user the page showed in it, required with it): the desktop asks for that signed-in Windows session instead of the console; only with `["desktop"]` (422 otherwise). |
| POST | `/devices/{id}/remote/shadow` | `{session_id: int, session_user: str, control?: bool, no_consent_prompt?: bool}` | `Shadow`: `mstsc /v:<host> /shadow:<id> [/control] [/noConsentPrompt]`, built here, for one user's Remote Desktop session (the Windows way in, when MeshCentral can't show it). Rights: `remote.control`, or `remote.view` (view only). `control` and `no_consent_prompt` need `remote.control` (else 403 "Missing permission: remote.control"); `no_consent_prompt` also needs the `rdp_session` consent to be `none` (else 403 `consent_not_none`: Windows shadowing has no notice-only mode, so without its prompt the user is told nothing). Same guard rails and session checks as a chosen session (no MeshCentral needed). Audit `remote.shadow` `{session_requested, control, no_consent_prompt}`. |
| GET | `/remote/session-view` | – | `SessionView`: may the desktop ask for one user's session (MeshCentral's version is a tested one and Orbit's add-on is installed)? Any user with `remote.view` or `remote.control` (else 403). |
| DELETE | `/devices/{id}/remote/{share_id}` | – | `204`. Ends the session early. Staff end only sessions they started (else 404 `not_found`); super admins any. An id that isn't one: 422. |
| GET | `/mesh/status` | – | `MeshStatus` (super admin; staff 403). Logs in to MeshCentral now (a few seconds at most). |
| GET | `/remote/settings` | – | `RemoteSettings` (super admin) |
| PATCH | `/remote/settings` | `{consent?: {<type>: consent}, session_minutes?, files?: {ask?, mode?, copy_notice?}}` | `RemoteSettings`. Super admin + step-up. Only the listed types / fields change; an unknown type or value, or minutes outside 5–480: 422. Audit `remote.settings` with `{consent: {<type>: {from, to}}, session_minutes: {from, to}, files: {<field>: {from, to}}}` (only what changed). |

**File access with permission (request 99, `app/remote.py` `files_consent`).** `RemoteSettings` also has `files: {ask: "nobody"|"staff"|"everyone", mode: "prompt"|"notify", copy_notice: bool}` (default `nobody` / `prompt` / `false`: off) and `consent_timeout_seconds` (60). When the user must ask (`staff` = everyone but super admins; `everyone` = super admins too), a session that opens the device's files (`POST /devices/{id}/files/sessions`, or `POST /devices/{id}/remote` with `files` in `kinds`) gets the consent raised to `mode`, never lowered below the device type's own mode; `prompt` applies even where the PC's user agreed to remote help at install (`consent_at`), and servers / RDP servers get `notify` instead. MeshCentral shows its prompt with the staff name ("Orbit: <name>") and denies it after `consentMessages.consentTimeout` = 60 s (`infra/meshcentral/config.json`). Audit `files.open` / `remote.session` detail gains `files_rule: {ask, mode, applies, server_notice_only?}`, `consent_raised_from?`, and for the file explorer `answer: "allowed"` (ok with a prompt) or `"denied or no answer"` (result `refused`, reason `consent_denied`). `copy_notice`: a download or `.zip` download from a Windows PC or RDP-connected PC queues a one-PC `message` job (1 minute, expires in 5) "Orbit message from <name>: copied <file> from this PC", at most one per 2 minutes per file session, audited `files.copy_notice {what, job_id}`.

```
RemoteSession  = { url, expires_at, share_id|null, consent: "none"|"notify"|"prompt", kinds, view_only: bool, minutes,
                   session: { session_id, username, client_name|null, state, station|null } | null,  // asked for; null = console
                   joined: str|null,       // a desktop someone already views here, which this link joins
                   multi_user: bool }      // RDP server / shared PC / Remote Desktop users now: the desktop always tells
Shadow         = { command, host, session_id, username, client_name|null, control: bool, no_consent_prompt: bool,
                   control_allowed: bool, no_prompt_allowed: bool }
SessionView    = { ready: bool, version|null, tested_versions: ["1.2.6"], reason|null }
MeshStatus     = { configured: bool,        // login token key set (always true in demo mode)
                   reachable: bool,         // Orbit logged in to MeshCentral just now
                   message, nodes, online,  // devices in the Orbit group / online now
                   checked_at|null, user|null, groups|null, demo: bool,
                   last_sync_at|null, last_sync_error|null,   // this server process's MeshCentral sync
                   devices_linked }         // approved devices whose agent reported a node id
RemoteSettings = { consent: { pc, rdp_client, shared_pc, server, rdp_server, rdp_session, default },
                   // "default" = other types; rdp_session = one signed-in user's session (not a device type)
                   session_minutes, min_minutes: 5, max_minutes: 480 }
```
- **One user's session** (`session_id`, servers and shared PCs with Remote Desktop users). MeshCentral's desktop shows the console unless the viewer asks for a Windows session id ("tsid"): its agent supports that (`agents/meshcore.js`, the `options` control message before the desktop starts; the consent prompt, notice and bar then show in that session), but its guest page has no session list. Orbit adds `tsid=<id>` to the link, and Orbit's add-on for that page (`infra/meshcentral/web/public/scripts/custom.js`, mounted at `/opt/meshcentral/meshcentral-web`) passes it on. **MeshCentral doesn't bind a link to a session** (the browser asks for it; an edited link can ask for another), so the audit records the session as requested (`session_requested: {id, user, client, station, state, chosen_in: "browser"}`, `session_note`), never as proven. Checks after the link checks: Linux → 409 `windows_only`; the session isn't in the live user list (`orbit.users`, at most 2 minutes old) with that id and that user → 409 `session_changed` ("reload"); a disconnected session (no screen) → 409 `session_disconnected`; MeshCentral isn't a tested version (`GET /orbit-version` = `~showversion`, `infra/meshcentral/config.json`) or doesn't serve the add-on (checked over HTTP inside the Docker network, cached) → 409 `session_view_unavailable`. All audited.
- **Multi-user machines** (Windows RDP servers, shared PCs and servers always; other Windows machines while a Remote Desktop user is connected), desktop links only: consent at least `notify` whatever the settings say (audit `consent_raised`), so a user is never watched silently; the guest name carries what the link asked for ("Orbit: Asha (session 3)" / "(console)"), and so does the link (`tsid=<id>`, or `orbit=console`). When the desktop opens, Orbit's add-on reads MeshCentral's viewer list once (the first viewer started the stream): if that viewer's tag isn't what this link asked for (another screen, an edited `tsid`, or a viewer Orbit can't name), it disconnects and says why. **One desktop per device:** MeshCentral's desktop multiplexer (`settings.desktopMultiplex`, needed for server-side view only; its agent also runs one desktop per device) keeps one stream per device, made with the first viewer's options. The agent reports the stream's viewers (node `sessions.kvm`, guest names included): when a stream runs and shows another screen than the one asked for, or one Orbit can't name (opened in MeshCentral itself) → 409 `desktop_in_use` ("Someone is already viewing … : a new desktop link would join that screen"); the same screen → 200 with `joined` (audit `joins`).
- **A saved "Ask first" for servers / RDP servers** is rewritten once as `notify` the next time the settings or a remote session are read, with one audit entry `remote.settings` (user "Orbit", `automatic`).
- **Rights, enforced on the server:** `remote.control` = any combination; `remote.view` = only `{kinds: ["desktop"], view_only: true}` (anything else: 403 "Missing permission: remote.control"). Then the guard rails (device visible, approved, manage scope, step-up), audit action `remote.session` / `remote.session_end`.
- **Order after the guard rails:** no link → 409 `no_mesh_link` (detail = the reason above); MeshCentral lists the node offline → 409 `device_offline`; MeshCentral can't be reached or Orbit isn't set up → 503 `mesh_unavailable`; MeshCentral refused → 502 `mesh_error` (plain message). Refusals and failures are audited too.
- **Consent** (`app_settings` `remote.consent`, per device type): `none` = nothing on the device; `notify` = a notice when the session starts and, for the desktop, a bar at the top of the screen for the whole session with the guest name and a button that ends it; `prompt` = the person at the device must click Allow (the session fails when nobody is there), plus the bar. Defaults: PCs, RDP-connected PCs and shared PCs `notify`; servers and RDP servers `none`; `rdp_session` (a chosen user's session) `notify`, shown to that user in their own session. Servers and RDP servers never prompt (nobody sits at their console): PATCH refuses `prompt` for them (422) and a stored `prompt` acts and reads as `notify`. The guest name shown is "Orbit: <full name or username>".
- **View only** is enforced by MeshCentral's server (its desktop multiplexer drops a view-only viewer's keyboard and mouse input), not only by its page.
- **Link lifetime:** `remote.session_minutes` (default 60).
- **Audit detail** (`remote.session`): `{kinds, view_only, consent, minutes, expires_at, share_id}`; `remote.session_end`: `{share_id}`. Never the link.
- **Demo mode:** the fake MeshCentral answers with a link `https://mesh.orbit:<port>/sharing?c=demo-…` that opens nothing real.
- **Files** in the dashboard's Remote menu open Orbit's own file explorer (next section); a `{kinds: ["files"]}` link stays available as its fallback ("Open the basic MeshCentral view").

### Files (Remote → Files, Orbit's file explorer)
Browse, upload, download, rename and delete files on one PC from the dashboard (`/devices/{id}/files`, `routers/files.py`, `app/remote_files.py`, `app/mesh/files.py`). It works through MeshCentral the way MeshCentral's own guest file page does (checked in 1.2.6): Orbit makes a **files-only device share** (same consent flags and guest name "Orbit: <name>" as a Files link, valid `remote.session_minutes`), then opens MeshCentral's relay (`meshrelay.ashx?p=5`) with the relay cookie the sharing page would get for that share, and speaks the agent's file protocol (`ls`, `mkdir`, `rename`, `rm`, chunked `upload` with acks, block `download` with acks). The person at the PC sees the same notice (or Allow prompt) once per session. Closing the session removes the share; MeshCentral then closes the relay too.

A **file session** belongs to one user and one device and lives in the backend process: it ends when closed, after `idle_minutes` (10) without use (a running transfer counts as use), at `expires_at`, or when the PC goes away (`410 files_session_ended`; the page offers "Reconnect"). At most 3 per user (the oldest closes) and 30 on the server (`429 too_many_sessions`).

| Method | Path | Body | Returns |
|---|---|---|---|
| POST | `/devices/{id}/files/sessions` | – | `201 FilesSession`. Rights: `remote.control` + the guard rails (device visible, approved, manage scope, **step-up**). Waits while the person at the PC is asked to click Allow (consent `prompt`). Audit `files.open`. |
| DELETE | `/devices/{id}/files/sessions/{sid}` | – | `204` (also for a session that already ended). Another user's session: 404. |
| GET | `/devices/{id}/files/sessions/{sid}/list?path=` | – | `FilesListing`. `path` "" = the drives (Windows), "/" (Linux). |
| POST | `/devices/{id}/files/sessions/{sid}/folders` | `{path, name}` | `201 FileEntry`. Audit `files.mkdir {path}`. |
| POST | `/devices/{id}/files/sessions/{sid}/rename` | `{path, name, new_name}` | `FileEntry` (the renamed item). Audit `files.rename {path, new_name}`. |
| POST | `/devices/{id}/files/sessions/{sid}/delete` | `{path, names: [1–500], recursive}` | `{deleted, failed, missing}` (`failed`: still there afterwards, e.g. open in a program). A folder needs `recursive: true` (else `422 confirm_recursive`); folders go with everything in them. Audit `files.delete {path, names (≤50), count, recursive, failed}`. |
| POST | `/devices/{id}/files/sessions/{sid}/upload?path=&name=&overwrite=&batch=` | the file, `application/octet-stream` | `201 FileEntry`. Streamed to the PC as it arrives, at most 2 GiB (`413 too_large`). A file of that name: `409 file_exists` unless `overwrite=true`; a folder of that name: `409 exists`. Cancelled by the browser: the PC deletes the part. Another transfer on the tunnel: `409 transfer_busy`, nothing written and not audited (the dashboard waits and sends it again). Audit `files.upload {path, size, overwrite}` (and failures with the bytes sent). With `batch=<upload_id>` it is a file of a folder upload (below): the batch decides about replacing (`overwrite` is ignored); its `Content-Length` must be the size it was planned with (`422 size_changed`; none at all: `411 length_required`) and it may not grow past it (`413`); each file goes once (`409 already_uploaded`); a file the batch skips is `409 file_exists`, one not in the batch `422`, an ended batch `409 upload_over`; no listing before or after; the audit entry carries `folder_upload`. |
| GET | `/devices/{id}/files/sessions/{sid}/download?path=` | – | The file, streamed (`application/octet-stream`, `Content-Length`, `Content-Disposition: attachment` with the UTF-8 name). Files only (a folder: 422, use a .zip). Another transfer on the tunnel: `409 transfer_busy` (not audited). A browser that leaves before the first block frees the tunnel at once. Audit `files.download {path, size}` when it starts (a break later adds a `failed` entry with the bytes sent). |
| GET | `/devices/{id}/files/sessions/{sid}/status` | – | `{busy, seconds_left}`. **One transfer at a time per tunnel:** `busy` while an upload, a download or a .zip uses it (also while the browser saves a big file itself); the dashboard waits for it before the next transfer and keeps a big browser download's slot until the server has sent it all. `seconds_left` until MeshCentral ends the session. Refusals audited as `files.list`. |
| POST | `/devices/{id}/files/sessions/{sid}/zips` | `{path, names: [1–500]}` | `201 ZipJob` (`state: "ready"`). **Download as .zip:** walks the picked files and folders in `path` and counts them; over 5,000 files or 2 GiB (`MAX_FOLDER_FILES` / `MAX_FOLDER_BYTES`) or over 10,000 folders: `413 too_large`; counting longer than 120 s: `504 too_slow` (both with a plain message, audited `files.download_zip` failed). Drives: 422. 4 .zip downloads of the session still running: `429 too_many_zips` (a running one is never stopped for a new plan). Folders the PC can't open are noted for `_skipped.txt`. |
| GET | `/devices/{id}/files/sessions/{sid}/zips/{zid}` | – | `ZipJob`: its progress (poll it while the .zip downloads; `running` as soon as its download was asked for). Forgotten 5 minutes after it ended, or if never fetched or never started (that one is audited `not_started`): 404. |
| GET | `/devices/{id}/files/sessions/{sid}/zips/{zid}/download` | – | The .zip (`application/zip`, `Content-Disposition` with its name, no `Content-Length`), built while Orbit reads the files one at a time through the same tunnel (nothing is written on the PC; deflate level 1, streaming .zip with data descriptors, ZIP64 when needed, UTF-8 names, times in IST clamped to the .zip's 1980–2107 range, also for sentinel dates such as 9999-12-31). Names are made safe on any PC: `\ / :` `<>"\|?*` and control characters become `_`, `.`/`..`/empty names become `_`, trailing dots and spaces become `_`, names Windows keeps for itself (CON, PRN, AUX, NUL, COM1–9, LPT1–9, also with an extension) get `_` in front, and names that then clash get ` (2)`. Once per plan, also for two requests at once (`409 zip_started`); another transfer on the tunnel: `409 transfer_busy` and nothing starts. Files the PC can't read are left out and listed in `_skipped.txt` at the top of the .zip (a file that stops half way stays, cut short, and is named there); 3 files in a row the PC doesn't answer for stop the .zip ("The PC stopped answering"). Cancelled (`DELETE` below), a session that ended or a PC that stopped answering: the stream breaks off, so the browser never keeps a .zip that looks complete (the log gets one line, no traceback). Audit `files.download_zip {path, names (≤50), zip, count, size}` with `result: "started"` when the download starts; the same entry is completed when it ends with `files_done, sent, skipped, skipped_names (≤20)` and `ok`, or `failed` with `cancelled` / `not_started` / the error code. |
| DELETE | `/devices/{id}/files/sessions/{sid}/zips/{zid}` | – | `204`. Cancels it (also an unknown or finished one). |
| POST | `/devices/{id}/files/sessions/{sid}/folder-uploads/check` | `FolderTree` | `{files, bytes, new_folders, existing: [rel], blocked: [rel], seconds_left}`. **Upload a folder, step 1:** names (the rules of a new name, each part), limits (5,000 files, 2 GiB, 2 GiB per file: `413 too_large`, audited), what is on the PC: files of the tree that are there (`existing`; the dashboard asks once: replace all / skip existing / cancel) and clashes between a file and a folder (`blocked`). Lists only folders that exist; changes nothing. Bad names or a file twice: 422; the target folder gone: 404; longer than 120 s: `504 too_slow`. |
| POST | `/devices/{id}/files/sessions/{sid}/folder-uploads` | `FolderTree + {mode: "replace"\|"skip"}` | `201 {upload_id, files, folders_created, skip: [rel], seconds_left}`. Step 2: checks again, makes the missing folders (parents first; a folder the PC did not make: `409 windows_refused`, audited `not_created`; a clash: `409 exists`) and starts the batch. Checking and making share one 120 s limit (`504 too_slow`, audited; the folders made so far stay). Then every file goes to `/upload` with `batch=<upload_id>` (one at a time; `skip` = the files to leave out). The dashboard warns on the transfer when the size may need longer than `seconds_left` (at 1 MB/s). |
| POST | `/devices/{id}/files/sessions/{sid}/folder-uploads/{uid}/finish` | `{cancelled: bool}` | `{files, uploaded, skipped, failed, bytes}`. Step 3: one audit entry `files.upload_folder {path, names (the top names), count, size, uploaded, uploaded_size, skipped, failed, failed_names, folders_created, mode}` (`ok`, or `failed` with `cancelled` / `some_failed`). A batch never finished is audited `session_ended` / `not_finished` when its session ends or a newer one pushes it out (at most 4 per session). Unknown: 404. The dashboard stops a folder after 10 files in a row failed. |

```
FilesSession = { session_id, device_id, hostname, os: "windows"|"linux", root: ""|"/", consent: "none"|"notify"|"prompt",
                 opened_at, expires_at, idle_minutes: 10, max_upload_bytes: 2147483648,
                 max_folder_files: 5000, max_folder_bytes: 2147483648,   // one .zip or one folder upload
                 drives: FileEntry[],                 // Windows: the drives; Linux: []
                 places: [{ user, signed_in: bool, home, folders: [{label: "Desktop"|"Documents"|"Downloads", path}] }] }
FilesListing = { path, parent|null, entries: FileEntry[], as_of }   // drives and folders first, then by name
FileEntry    = { name, kind: "drive"|"folder"|"file", path, size|null, modified|null, free|null, drive_type|null }
ZipJob       = { zip_id, name ("Reports.zip"; more items: "<folder>.zip"), state: "ready"|"running"|"done"|"failed"|"cancelled",
                 files, folders, bytes, files_done, bytes_done, skipped, error|null, seconds_left }
FolderTree   = { path, folders: [rel], files: [{path: rel, size}] }   // rel = "Reports/2026/q2.pdf" ("/" between names)
```
- **Paths:** Windows `C:\Users\x` (a drive is `C:\`; `/` is accepted and turned into `\`; no `..`, no `\\server\share`), Linux `/home/x`. Names that Orbit creates follow Windows' rules (no `<>:"/\|?*`, no trailing dot or space, not CON/PRN/AUX/NUL/COMn/LPTn). Windows names compare without case. Nothing can be created, renamed or deleted in the drive list. Bad paths or names: `422 validation_error`.
- **Quick folders (`places`):** the Desktop / Documents / Downloads of the people who use the PC (open Remote Desktop sessions = signed in now, then logons of the last 7 days, then the assigned user), when their profile folder is found under `C:\Users` (or `/home`), including `name.DOMAIN` folders; with nobody known, the most recently used profiles.
- **Every later call** checks `remote.control`, the device (visible, approved, manage scope) and that the session is the caller's own (another user's or another device's: 404); no new step-up (the session is the confirmation, like a remote link).
- **What the PC answers:** the agent sends no answer to new folder, rename or delete, so Orbit lists the folder again: not done → `409 windows_refused` ("the PC did not …"). A folder that is missing or that the PC may not open: `404 path_not_found`. An upload or download the PC refuses at the start: `409 windows_refused`; one that breaks: `502 transfer_failed`. One transfer at a time per session (`409 transfer_busy`; the dashboard queues them). Opening: the PC's agent does not join → `409 device_offline`; the person at the PC refuses (or nobody clicks Allow in time) → `409 consent_denied`; MeshCentral not set up / unreachable → 503 `mesh_unavailable`; MeshCentral refuses the share → 502 `mesh_error`. A PC that stops answering a call: `504 pc_timeout`.
- **Demo mode:** the fake MeshCentral gives every device an in-memory PC (drives C: and D:, `C:\Users\<users>\Desktop|Documents|Downloads` with a few files; `C:\Windows` refuses writes, `~$…` files are "open in a program": they can't be read, renamed or deleted, so a .zip of `Documents` shows `_skipped.txt`).

### Power
Restart, shut down, sleep, wake-on-LAN, cancel a pending restart / shutdown, "never switch off", "Trading PC", "Fix wake settings", and power schedules (`app/power.py`, `app/wake.py`, `routers/power.py`). Rights: `power.control` for the actions, "never switch off" and "Trading PC"; `power.schedule` for the schedules (Phase 2b; the dashboard's schedule dialog also uses `GET /control/devices?right=power.schedule`); "Fix wake settings" also needs `devices.manage`. Every action becomes a job (kinds `power.restart|shutdown|sleep|wake|cancel|fix_wake`) that **expires after 30 minutes**: a PC that is off is not switched later (a PC off at 21:00 must not shut down the next morning).

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/devices/{id}/power` | – | `PowerInfo` for the device's Power menu. `power.control`, device approved and in the manage scope (403 / 404 / 409 like the control guard rails); no step-up. |
| POST | `/devices/{id}/power` | `{action: "restart"\|"shutdown"\|"sleep"\|"wake"\|"cancel", warn_minutes?: 0–60, force?: bool, confirm_no_wake?: bool}` | `201 PowerJob`. Control guard rails (`require_device_control("power.control")`, step-up last). `warn_minutes` defaults to the setting `power.warn_minutes` (5). `confirm_no_wake` (sleep): see "Wake-on-LAN" below. |
| POST | `/power/run` | `{device_ids: int[], action, warn_minutes?, force?, confirm_no_wake?}` | `201 PowerJob` for many devices (`require_bulk_control`: the whole request is refused when any device isn't allowed; at most 2000). |
| POST | `/devices/{id}/wake-fix` | `{fast_startup_off?: bool, hibernate_after_off?: bool, confirm_network_drop: true}` | `201 PowerJob` (kind `power.fix_wake`, title "Fix wake settings on <PC>"). "Fix wake settings": `devices.manage` (control guard rails, step-up last) **and** `power.control`; Windows only (409 `windows_only`). 409 `on_wifi` (connect a cable first), 409 `no_wake_data` (the agent hasn't reported its wake settings), 422 without `confirm_network_drop`, 409 `market_hours` for a trading PC / server while the market is open (the card restart drops its network; never forced). Audit `power.fix_wake {target, result, reason?, job_id, fast_startup_off, hibernate_after_off}`. Retry (Jobs page) checks `devices.manage` and the market hours again. |
| POST | `/devices/{id}/power-protect` | `{on: bool}` | `{device_id, power_protect}`. "Never switch off". `power.control` + manage scope; turning it on needs **no step-up**, clearing it (on → off) needs a step-up and raises a warning event `power_rule_cleared` ("<PC>: "Never switch off" cleared by <name>; it can be switched off again"). Audit `power.protect` `{on, was}`; refusals audited like control actions. |
| POST | `/devices/{id}/trading-pc` | `{on: bool}` | `{device_id, trading_pc}`. "Trading PC" (Power menu): the market-hours rule then applies to this device on any network (a dealer PC on the office LAN). Since 0022 it moves the device category: on = into the built-in "Trading" (a device already in a protected category stays there); off = no category (when its category is protected). `power.control` + manage scope; on: no step-up; clearing it: step-up + warning event `power_rule_cleared`, like "never switch off". Audit `power.trading_pc` `{on, was, category?: {from, to}}`; refusals audited like control actions. |
| GET | `/power/schedules` | – | `{items: PowerSchedule[], total, warn_minutes_default}`. Right `power.schedule` (all schedule routes). Staff see only schedules whose targets are all in their manage scope (`all` needs the "all branches" scope). |
| POST | `/power/schedules` | `PowerScheduleInput` | `201 PowerSchedule`. Step-up. |
| PATCH | `/power/schedules/{id}` | any `PowerScheduleInput` field | `PowerSchedule`. Step-up. Changing `target` without `target_ids` needs new ids. Audit `power.schedule_update` with `{field: {from, to}}`. |
| DELETE | `/power/schedules/{id}` | – | `204`. Step-up. Its jobs stay (their `schedule_id` becomes null; `created_by` keeps "Schedule: <name>"). |
| GET | `/power/schedules/{id}/preview` | – | `SchedulePreview`: what a run would do now. |
| POST | `/power/schedules/{id}/run-now` | – | `201 PowerJob`. Step-up. Same rules as the scheduled run; the day's scheduled run still happens (`last_run_at` is not changed). |

```
PowerJob = Job (see "Jobs") + { targets: JobTarget[] }
PowerInfo = { device_id, hostname, power_protect, trading_pc: bool,  // trading_pc: its category is protected
              category|null,                                            // the device category's name
              warn_minutes,                                             // the default warning
              market_hours_guard: bool, linked: bool,                   // linked: the agent reported its MeshCentral id
              link_reason|null,                                         // not linked: why (e.g. "agent older than 0.2.1"); wake still works
              online: bool|null,                                        // MeshCentral + monitoring agree; null = unknown
              users: int|null, remote_users: int,                       // logged-in sessions now; null = no fresh data
              refusals: {restart, shutdown, sleep: string|null},        // why the guard rules refuse it now
              skips: {restart, shutdown, sleep, wake, cancel: string|null},  // "The PC is off" / "Already on"
              can_force: bool, as_of,
              wake: WakeReadiness|null,                                 // null = not a PC / server with the agent
              can_fix_wake: bool,                                       // devices.manage
              fix_wake_refusal: string|null }                           // a trading PC in market hours
WakeReadiness = { state: "yes"|"no"|"unknown",      // can Orbit wake it again after a Sleep
                  reason, fix|null,                 // the first problem (or why it works) and what to do
                  fixable: bool,                    // "Fix wake settings" can change what is wrong
                  checks: [{key: "cable"|"magic"|"armed"|"sleep"|"hibernate"|"senders", label,
                            state: "ok"|"bad"|"unknown", text}],
                  notes: string[],                  // Fast Startup, hybrid sleep, the BIOS note
                  network|null, mac|null, card|null,// the wired LAN card: "192.168.5.0/24", its MAC and description
                  senders: int, senders_online: int,// other Orbit PCs (Windows, with a link) in that network
                  last_sleep: {at, state: "sleep"|"hibernate"|"modern_standby"}|null,
                  last_wake: {at, source|null}|null,
                  hibernate_after_s|null, fast_startup: bool|null, as_of|null }
PowerScheduleInput = { name (1–120), action: "shutdown"|"restart", time_ist: "HH:MM" (24 h, IST),
                       days: ("mon"|"tue"|"wed"|"thu"|"fri"|"sat"|"sun")[] (≥ 1),
                       target: "all"|"branches"|"rooms"|"devices", target_ids: int[] (≥ 1 unless all),
                       exclude_device_ids: int[], warn_minutes: 0–60 (5), skip_if_user_active: bool (true), enabled: bool (true) }
PowerSchedule = PowerScheduleInput + { id, targets: [{id, name}], excludes: [{id, name}],   // "#12 (removed)" for a deleted one
                created_by, created_at, updated_at, last_run_at|null, last_job_id|null, next_run_at|null }
SchedulePreview = { schedule_id, action, as_of,
                    included: PreviewDevice[],   // would be switched now
                    refused:  PreviewDevice[],   // the guard rules refuse them (reason)
                    skipped:  PreviewDevice[],   // off, no remote-control link, someone logged in (reason)
                    left_out: PreviewDevice[] }  // "Excluded in this schedule" / "Marked never switch off"
PreviewDevice = { id, hostname, type, branch_name|null, room_name|null, reason|null }
```

**What the job does per device**
- `restart` / `shutdown` with `warn_minutes > 0`: runs `shutdown.exe /r|/s /t <seconds> /d p:0:0 /c "IT will restart this PC in 5 minutes. Save your work."` as SYSTEM, so Windows shows every logged-in user a countdown. Output "Restarting in 5 min (the logged-in users see a countdown)". Exit code 1190 / 1115: failed "A restart or shutdown is already pending on this PC (cancel it first)". With `warn_minutes: 0`: MeshCentral's power action at once ("Restart sent" / "Shutdown sent").
- `sleep`: MeshCentral's sleep action, no warning. `cancel`: `shutdown.exe /a`; "Nothing to cancel" (1116) is ok.
- `wake` (runs while the PC is off): MeshCentral asks its online agents in the same network to send the wake-on-LAN packet, **and** up to 3 online Orbit PCs in the PC's subnet (servers and shared PCs first) broadcast it too: UDP 9 and 7 to the subnet broadcast and 255.255.255.255, three times, from their address in that subnet (a PowerShell script as SYSTEM through MeshCentral). The plan is made when the job is created and kept in `params.wake[<device id>] = {network, macs, targets, senders: [{node_id, hostname, bind}], others}` (audit adds `wake_senders`, `network`). The target then stays `running` and Orbit watches for up to **3 minutes**: `ok` "Woke up: online again about 40 s after the wake-up" (its MeshCentral agent connected again, or its monitoring agent reported), else `failed` "Didn't wake in 3 minutes: <likely reason>" (the first problem of its wake readiness; with settings that look right: the BIOS, fully off or hibernate, or the packet didn't reach its network). Failed at once when nothing at all could send it ("Nothing could send the wake-up: …").
- Skipped at once: "The PC is off" (MeshCentral and the monitoring both say off; not for wake) and, for wake, "Already on" — except within 15 minutes after a sleep or shutdown Orbit sent (and no wake-up since): MeshCentral may still show such a PC online.

**Wake-on-LAN readiness** (`app/wake.py`, the agent item `orbit.power`, `DeviceDetail.wake`, `PowerInfo.wake`, `GET /devices?wake=yes|no|unknown`; PCs and servers with the agent only). `no` (the first one wins): on Wi-Fi; the wired card's "Wake on Magic Packet" off; "Allow this device to wake the computer" off; no other Orbit PC in its subnet (the Orbit server is a NAT'd VM and can't reach a LAN itself; PCs placed in another branch never count, since branches often reuse the same private range). `unknown`: not reported yet (older agent), Linux, the driver has no Wake on Magic Packet setting, Modern Standby (S0) without S3, "Hibernate after" set while the card's shutdown wake-on-LAN is off, no sleep state. Otherwise `yes`.
- **Sleep** of a device whose readiness isn't `yes` is `refused` "Orbit can't wake it again (<reason>); someone must press the power button. Confirm to put it to sleep anyway" ("Orbit may not be able to wake it again" for unknown) unless the request has `confirm_no_wake: true` (a `force` doesn't cover it). Confirmed: audit `confirmed_no_wake: "<reason>"`.
- **Fix wake settings** (`power.fix_wake`): one SYSTEM script turns on the card's `*WakeOnMagicPacket` (and `S5WakeOnLan` / `EnablePME` where the driver has them, `-NoRestart`), "Allow this device to wake the computer" (`MSPower_DeviceWakeEnable`, else `powercfg /deviceenablewake`), optionally Fast Startup off (`HiberbootEnabled` 0) and "Hibernate after" never; then the card restarts about 8 s later from a separate process, so the answer gets back first. Output "Turned on / changed: … Already right: … The network card restarts about 8 seconds after this (a short network drop)"; `failed` "Could not change: …" when a setting couldn't be changed.

**Guard rules** (restart, shutdown, sleep; wake and cancel are never refused). A device is `refused` with the reason, unless a super admin sends `force: true`:
1. "Marked never switch off" (`power_protect`).
2. Users logged in who aren't one person alone at the console: "3 users are logged in (RDP server)", "2 users are logged in (shared PC)", "1 user is logged in (Remote Desktop from HO-R3-PC09)", "2 users are logged in". An RDP server or shared PC without fresh user data: "No fresh data on who is logged in (RDP server)".
3. A device marked "Trading PC" (`trading_pc`) or with an address in a `trading` network while a segment the office trades is open: "Trading PC during market hours (MCX open until 23:30)" ("Trading server" for servers). The segments are those of the trading lines (their own market hours if set, else the segment default); with no trading line entered, every segment counts (NSE, BSE, MCX, NCDEX: so until 23:30). The latest close is named. Setting `power.market_hours_guard: false` turns this rule off.
- `force` by staff (or anyone but a super admin): `403 forbidden` "Only a super admin can force a power action" (audited `force_not_allowed`). A super admin's force marks the job `forced: true` only when it overrode a rule; audit `{forced: true, overrode: "<reason>"}`.
- Audit: one entry per device, action `power.<action>`, `{target, result: "ok"|"refused", reason?, job_id, warn_minutes?, skipped?, forced?, overrode?}`.

**Schedules** run once a day at `time_ist` on the listed `days` (IST): a schedule is due when its time passed less than **5 minutes** ago, it hasn't run that IST day (`last_run_at`), and it wasn't saved after that time (a schedule saved at 21:02 for 21:00 starts the next day). So a server restart never makes it run twice, and a missed run is never made up hours late. Each run is claimed with one database update, then its job is made (`created_by: "Schedule: <name>"`, `schedule_id`). Devices: the approved agent PCs and servers (`pc`, `rdp_client`, `shared_pc`, `server`, `rdp_server`) of the target, minus `exclude_device_ids` and minus "never switch off" devices (left out, not on the job). Then the guard rules (never forced) → `refused`; "The PC is off", "No remote-control link yet (the Orbit agent hasn't reported one)" and, with `skip_if_user_active`, "Someone is logged in (ramesh)" → `skipped`. One audit entry per scheduled run: `power.schedule_run` by "Schedule: <name>" with `{job_id, devices, switched, refused, skipped, left_out}`; run-now audits per device plus `power.schedule_run_now`. Schedule writes: `power.schedule_create` / `power.schedule_update` / `power.schedule_delete`.

### Jobs, scripts and software
**Jobs** (`routers/jobs.py`). A user sees a job when they have the right of its kind (`power.*` → `power.control`, `script.run` → `scripts.run`, `software.install` → `software.install`, `screenshot` → `remote.screenshot`, `message` → `messages.send`, `windows.update` → `updates.install`; super admins see every kind, other kinds only them) **and** at least one of its devices is in their view scope. `counts`, `devices_label` and `targets` cover only those devices.

| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | `/jobs` | `?kind=` (a kind, or a group: `power` = every `power.*`) `&status=queued\|running\|done\|cancelled\|open` (`open` = queued + running) `&device_id=&created_by=me&limit=1..200` (default 50) `&offset=` | `{items: Job[], total, as_of}`, newest first. `params` leaves out a script's `body`. 403 without any of the job rights. |
| GET | `/jobs/{id}` | – | `JobDetail` (below). Each `output` is cut to 4,000 characters (`output_clipped: true`). 404 when the user can't see the job. |
| GET | `/jobs/{id}/targets/{target_id}` | – | One `JobTarget` with the full output. |
| POST | `/jobs/{id}/cancel` | – | `JobDetail`. Cancels the queued and waiting devices; running ones finish on their own. Only the creator or a super admin (403), every such device in the manage scope (403 naming them); 409 `job_finished` when nothing is left to cancel. No step-up (it only stops things). Audit `job.cancel` (target `control_job`, `{kind, title, cancelled}`). |
| POST | `/jobs/{id}/retry` | `{which: "failed"\|"expired"}` | `201 Job`: a new job of the same kind and `params` (+ `retry_of`), titled "Retry: …", for the devices the user sees in that state, through the same guard rails as a new action (the kind's right, the kind's own checks, the devices, step-up last). 409 `nothing_to_retry`; 409 `retry_not_supported` for a kind that didn't opt in (start it again from its own page); `script.run`: 409 `script_changed` (the script has a new version: run it again from Scripts) / `script_inactive`; `software.install`: 409 `package_missing` / `package_inactive`. Audit per device with the kind as the action, plus `job_id` and `retry_of`. |
| GET | `/control/devices` | `?right=power.control\|power.schedule\|scripts.run\|software.install\|remote.screenshot\|messages.send\|updates.install` (`power.schedule`: the schedule dialog's per-room counts) | `{items: ControlDevice[], total, as_of}`: the device picker's list. Approved devices with the Orbit agent (`discovered_by` `agent`; agentless RDP clients, scan finds and manual adds are left out) of an agent type (`pc`, `server`, `rdp_server`, `shared_pc`, `rdp_client`) in the user's **manage** scope. 403 without that right. |

```
JobDetail     = Job + { targets: JobTarget[], can_cancel: bool, can_retry: bool }
JobTarget     = the model above + { device_type, output_clipped: bool }
Job           = the model above + { devices_label }            // "A, B, C and 4 more"
ControlDevice = { id, hostname, type, branch_id|null, branch_name|null, room_id|null, room_name|null,
                  linked: bool,          // its agent reported a MeshCentral node id; without it nothing can run there
                  online: bool|null,     // MeshCentral agent connected now; null without a link
                  pc_online: bool|null,  // the PC itself by the monitoring (on / off / not known): with online false it
                                         // tells "remote-control link offline" (PC on) from "PC offline". Also on the
                                         // Windows updates page's devices.
                  power_protect: bool }
```
- **Retry support** is per kind: `Handler.extra["retry"]` is `True`, or a check `(db, job, devices, user) -> {device_id: reason}` that raises an `ApiError` to refuse the whole retry and returns the devices its guard rules refuse (they start `refused`). `script.run` and `software.install` opt in.

**Scripts** (`app/scripts.py`). The library is super admin only; `scripts.run` lists and reads the active scripts (with their body: people must see what they run) and runs them.
```
Script = { id, name, description, shell: "powershell"|"cmd", body, run_as: "system"|"user", timeout_seconds: 10..3600,
           sha256,          // of the body (UTF-8)
           version, is_active, created_by, created_at, updated_by, updated_at }
```
| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/scripts` | – | `{items: Script[], total}`, by name. Staff: active scripts only; super admins: all. 403 without `scripts.run`. |
| GET | `/scripts/{id}` | – | `Script` (404 for staff when it is turned off). |
| POST | `/scripts` | `{name, description?, shell?, body, run_as?, timeout_seconds?}` | `201 Script`, version 1. Super admin. 409 `name_exists` (any case); 422 for an empty body, a multi-line name, a timeout outside 10–3600. Audit `script.create` `{name, version, sha256, shell, run_as}`. |
| PATCH | `/scripts/{id}` | any of those, `is_active` | `Script`. A change to the script (name, description, shell, body, run as, timeout) bumps `version` and recomputes `sha256`; turning it on or off doesn't; an unchanged PATCH changes nothing. Audit `script.update` (+ `changed`, `is_active`). |
| DELETE | `/scripts/{id}` | – | `{deleted: bool}`. `false`: a job used it, so it was turned off instead (audit `script.deactivate`); else deleted (audit `script.delete`). |
| POST | `/scripts/{id}/run` | `{device_ids}` | `201 Job` of kind `script.run`, titled "Script: <name> (v<version>)". `scripts.run` + guard rails + step-up; 409 `script_inactive`. Audit `script.run` per device `{target, result: "ok", script: {id, name, version, sha256}, run_as, job_id}`. |

- **Snapshot:** the job's `params` are `{script_id, name, version, sha256, shell, run_as, timeout_seconds, body}` taken at the run. A later edit never changes a queued job; the handler refuses a body that doesn't match its `sha256`.
- **Result per device:** `mesh.run_command` (as SYSTEM, or as the logged-in user) → `ok` when MeshCentral reports success and the exit code is 0 or missing; otherwise `failed` with "Exit code N" or MeshCentral's message. The output is kept (up to 64,000 characters).

**Software** (`app/software.py`). The library is super admin only; `software.install` lists the active packages and installs them.
```
SoftwarePackage = { id, name, version, kind: "msi"|"exe", file_name,   // the uploaded file's name, shown only
                    size_bytes, sha256, install_args, detect_name|null, notes, is_active, created_by, created_at,
                    file_present: bool }                                 // false: the file is missing from the store
```
| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | `/software` | – | `{items: SoftwarePackage[], total}`. Staff: active packages only; super admins: all. 403 without `software.install`. |
| POST | `/software/upload` | query `name, version, kind, install_args?, detect_name?, file_name?, notes?`; the body is the file as `application/octet-stream` (one of the two non-JSON bodies Orbit accepts, `middleware.py` `BINARY_UPLOADS`; the Origin check still applies) | `201 SoftwarePackage`. Super admin, no step-up (a big body is never sent twice). Streamed into `ORBIT_PACKAGE_STORE_DIR` as `<sha256>.<kind>` (a temporary file in the store, then a rename; the same content is stored once); the server computes the SHA-256. 413 `too_large` over 2 GB (from Content-Length before reading, and while streaming); 507 `not_enough_space`; 409 `package_exists` (same name and version, any case); 422 for a wrong kind, an empty file, an EXE without arguments, control characters; 422 `wrong_file_type` when the first bytes don't match (MSI = OLE compound file, EXE = `MZ`). MSI arguments default to `/qn /norestart`. Audit `software.upload` (target `software_package`). |
| PATCH | `/software/{id}` | `{name?, version?, install_args?, detect_name?, notes?, is_active?}` | `SoftwarePackage`. Changes apply to new installs only (queued jobs keep their snapshot). Audit `software.update` (+ `changed`). |
| DELETE | `/software/{id}` | – | `204`; the file too when no other package uses it. 409 `package_in_use` while a job still has a device queued, waiting or running with it. Past jobs keep their history. Audit `software.delete`. |
| POST | `/software/{id}/install` | `{device_ids}` | `201 Job` of kind `software.install`, titled "Install <name> <version>". `software.install` + guard rails + step-up; 409 `package_inactive`; 409 `package_missing` when the file is gone (not checked in demo mode). `params` snapshot `{package_id, name, version, kind, file_name, stored_name, size_bytes, sha256, install_args, detect_name}`. Audit `software.install` per device `{target, result: "ok", package: {id, name, version, sha256}, job_id}`. |
| GET | `/agent/packages/download` | `?token=` | **No session** (the PC itself). The package of the running `software.install` device this one-time token belongs to (`application/octet-stream`, attachment `<sha256>.<kind>`). The token works once (cleared on download) and ends with the device's run. 403 `token_invalid` (used, ended, wrong, another kind); 404 `package_missing`. Audit `software.download` (as the job's creator, `via: "pc"`). |

- **The install on each PC** (handler with a one-time token, 45 minutes): one PowerShell script as SYSTEM through MeshCentral (`app/software.py` `INSTALL_TEMPLATE`; every inserted value is a single-quoted literal, the token and paths come from the server only):
  1. skip (`skipped`, "Already installed: <name>") when an installed program's name starts with `detect_name` (HKLM Uninstall keys, 64- and 32-bit);
  2. download `{ORBIT_PUBLIC_URL}/api/agent/packages/download?token=…` over HTTPS that must chain to the Orbit root CA pinned on the PC (`C:\Program Files\Orbit\orbit-root-ca.crt`, thumbprint checked against `installed.json`), host name checked, no proxy, no redirects, exactly `size_bytes`;
  3. into a new folder under `C:\ProgramData\Orbit\cache\` created with SYSTEM + Administrators only;
  4. check the SHA-256, then run `msiexec /i <file> <args>` or `<file> <args>` and wait (at most 35 minutes);
  5. delete the folder and print `ORBIT-INSTALL|<ok|restart|skipped|failed>|<exit code or ->|<message>`.
  Exit code 0 → `ok`; 3010 / 1641 → `ok` with the reason "Installed; a restart is needed to finish"; anything else → `failed` "Installer exit code N" (common Windows Installer codes explained, e.g. 1603, 1618). Download and checksum problems fail with their own message.

### Screenshots (req 17)
One picture per signed-in user session. The take is a control job of kind `screenshot`; the PC captures each
session and uploads the pictures itself, so an offline PC waits like any other job. Pictures are kept
`screenshots.keep_days` (app_settings, default 7) and pruned on every new upload and by the nightly clean-up (see
**Data kept**). `width` / `height` are read from the picture itself (the JPEG frame header, SOF0/SOF2…, or the PNG
IHDR); only when the bytes can't be read the upload's `w` / `h` are used, else 0 (lab bug L8: every picture showed 0×0).

| Method | Path | Body / query | Returns |
|---|---|---|---|
| POST | `/devices/{id}/screenshot` | – | `{job_id}`. Needs `remote.screenshot`, the device in the **manage** scope, approved, and a step-up (control guard rails). Audit `remote.screenshot`. In zabbix mode it starts the job (the SYSTEM script captures + uploads); in demo mode Orbit makes a placeholder picture per session at once so the flow works without a PC. |
| GET | `/devices/{id}/screenshots?job_id=&limit=` | – | `{as_of, items: Screenshot[] (newest first, ≤ limit, default 60), job: ScreenshotJob\|null}`. Needs `remote.screenshot` + the user sees the device. `job` is filled only when `job_id` is given, so the UI can wait for that take. |
| GET | `/screenshots/{id}/image` | – | The JPEG/PNG bytes (`Cache-Control: no-store`, `nosniff`). Same rights; audited `remote.screenshot_view` per view. |
| POST | `/agent/screenshots?token=&session=&user=&w=&h=&status=&done=&skip=` | image body (`image/jpeg`/`image/png`), or empty for a marker | `204`. **No user session:** the job's one-time token authorises it (`403 invalid_token` when used up/wrong). One picture per session, ≤ 20 per token (then the target finishes), ≤ 2 MB each (`413`), image types only (`415`). `status` other than `captured` (e.g. `disconnected`) records a "no picture" note. `done=1` finishes the target (skipped sessions travel as repeated `skip` params). |

```
Screenshot   = { id, job_id|null, session_id|null, username|null, taken_at, taken_by|null, width, height, size_bytes, mime }
ScreenshotJob = { id, status: JobStatus, target_status: TargetStatus, reason|null, taken,   // taken = pictures so far
                  skipped: string[] }   // the PC's notes on sessions without a picture ("session 1: could not capture the
                                        // screen (lock screen or secure desktop)", "… disconnected, no picture", "… the
                                        // picture could not be saved", …), only once the target finished ok
```
- A disconnected session has no rendered desktop → "no picture"; the lock screen / UAC secure desktop is reported the same way. RDP servers give one picture per active session.

### Disk health (req 28)
Physical disk health from the agent inventory (`hardware.physical_disks`, agent 0.2.3+). Read-only, computed by
`app/disk_health.py`, scope-filtered like `/devices`, needs `devices.view`.

| Method | Path | Returns |
|---|---|---|
| GET | `/devices/{id}/disk-health` | `{device_id, state, has_data, needs_agent, disks: Disk[]}`. `needs_agent: true` (and `state: "unknown"`) when the device has no disk-health data yet (older agent or none). |
| GET | `/disk-health` | `{as_of, totals: {devices, warning, critical, needs_agent}, items: FleetDisk[]}` — only the devices whose disks need attention (warning or critical), critical first. |

```
Disk      = { model|null, serial|null, size_gb|null, media, health, state: "ok"|"warning"|"critical"|"unknown",
              temperature_c|null, wear_pct|null, power_on_hours|null, reasons: string[] }
FleetDisk = { device_id, hostname, user_name|null, branch_name|null, room_name|null, state, disks: Disk[], reasons: string[] }
```
- Per-disk `state`: `critical` for unhealthy / predicted failure / wear ≥ 90 % / temperature ≥ 70 °C; `warning` for a Windows warning / wear ≥ 80 % / temperature ≥ 60 °C / uncorrected read-write errors; `ok` when Windows reports it healthy; else `unknown`. The device `state` is the worst of its disks. Low free space stays a separate Security issue (`disk_low`).

## Phase 2b: easy install, consent, more PC data
Migration `0015`. Agent **0.2.4** sends the new data. Every list below is scope-filtered like devices (`devices.view` + the user's branches / rooms) unless it says otherwise.

### Orbit Setup: install codes and enrollment
- An **install code** (e.g. `K7P-4QX-M2`) is made on the dashboard (`devices.install`, branch / room in the user's manage scope), valid until `expires_at` and for `max_uses` PCs. Only its SHA-256 is stored; the code is shown once.
- `Orbit Setup.exe` holds **no secrets**. With a valid code it gets the branch / room lists and the installer package (which carries the Zabbix PSK and the MeshCentral agent) from the Orbit server over HTTPS pinned to the Orbit root CA, installs, then sends the PC's details. The PC lands on **Pending** with the details filled in; approval copies them to the device.
- Required details: `alias`, `branch_id`, `room_id`. Optional: `assigned_user`, `department`, `asset_tag`, `notes`. Consent: `{accepted: true, name, version}`.

**Install codes** (`app/setup.py`, `routers/install_codes.py`; session + `devices.install`; every write audited)
| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/install-codes` | – | `{items: InstallCode[] (newest first), total, public_url\|null, can_edit_public_url: bool}`. A user sees the codes they made, and codes whose room (or, without a room, whose whole branch) is in their manage scope; users with the "all branches" scope see every code. |
| POST | `/install-codes` | `{label (1–120), valid_hours: 1–720 (24), max_uses: 1–500 (10), branch_id?, room_id?}` (staff who are not super admins: at most 168 hours and 50 PCs, else 422 `code_limit`) | `201 InstallCode + {code}`: the code itself only in this answer. A room alone sets its branch; a room of another branch → 422 `room_not_in_branch`; unknown branch / room → 404; outside the user's manage scope → 403. Audit `install_code.create` `{label, hint, branch_id, room_id, max_uses, expires_at}`. |
| POST | `/install-codes/{id}/revoke` | – | `InstallCode` (`state: "revoked"`). Revoking twice changes nothing. 404 for a code the user can't see. Audit `install_code.revoke`. |
| PATCH | `/install-codes/settings` | `{public_url: string\|null}` | `{public_url}`. Super admin. The public Vercel page (`https://…`, at most 200 characters; empty or null removes it). Audit `setup.settings` `{public_url: {from, to}}`. |

```
InstallCode = { id, label, hint,              // hint: the code's last 2 characters ("…M2")
                branch_id|null, branch_name|null, room_id|null, room_name|null,
                max_uses, uses, uses_left, expires_at, revoked: bool,
                state: "active"|"expired"|"used_up"|"revoked",
                created_by, created_at, last_used_at|null,
                downloads }                            // installer downloads through Orbit Setup (0.2.6)
```
- **Code format:** `XXX-XXX-XX`, 8 characters from `0123456789ABCDEFGHJKMNPQRSTVWXYZ` (Crockford base 32: no I, L, O, U; 40 bits). Input ignores case, spaces and dashes, and reads O as 0 and I / L as 1. Stored: SHA-256 of the 8 characters (upper case, no dashes) + the last 2 as `hint`.
- **What a code offers:** the rooms its creator can manage **now** (all-scope users: every room), narrowed to the code's branch, or to its room when it has one. A creator who was disabled or lost `devices.install` makes the code stop working (`code_revoked`). Branches without an offered room are left out.

**Orbit Setup** (`routers/setup.py`; **no session**: the install code is the key. Rate limits in memory, never per IP (every PC comes from the VirtualBox NAT address): wrong codes 30 per 10 minutes for all PCs together (then wrong codes get 429, valid codes keep working, and one `setup_code_guessing` warning event is raised at most once an hour) and the same wrong code 5 times; 300 calls per 10 minutes per code; package downloads at most `max_uses × 3` per code, counted in the database (`InstallCode.downloads`, survives a deploy; over it: 429 with `Retry-After: 3600`); 600 calls per minute in total. Over a limit: `429 too_many_requests` with `Retry-After`.)
| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | `/setup/info` | `?code=` (a `device_key` is ignored since 0.2.6) | `SetupInfo`. The EXE's first call after the code is typed. |
| GET | `/setup/package` | `?code=` (a used-up or expired code no longer serves it, whatever device comes with it) | The installer zip chosen for new installs, else the newest (`application/zip`, attachment, same file as "Install agent"; see "Agent releases"). 404 `no_installer`. Audit `agent.installer_download` (`via: "setup"`, as "Orbit Setup (code …M2)"). |
| GET | `/setup/package?os=linux` | `?os=windows\|linux` (default `windows`: the row above, unchanged), with `code=` as above | **Orbit Linux Setup:** the newest `Orbit-Agent-Linux-<version>.tar.gz` (`application/gzip`, attachment; it carries the Zabbix PSK, so the same code rules, the same per-code download count (`max_uses × 3`, shared with the zip) and the same limits as the zip). 404 `no_installer` ("…no Linux installer yet…"); another `os` → 422. Audit `agent.installer_download` as above plus `os: "linux"`. |
| POST | `/setup/enroll` | `EnrollIn` + header `Authorization: Orbit-Agent <id>` (the PC's update identity from `C:\ProgramData\Orbit\update-id.txt`, readable by admins only; Orbit Setup 0.2.6+) | `EnrollOut`. Sent after the install, when `C:\ProgramData\Orbit\installed.json` has the PC's `device_key`. No header: 426 `setup_outdated` (an older Orbit Setup); malformed: 401 `agent_auth_required`; another identity than the device's: 403 `agent_identity_mismatch` (audit `setup.enroll_refused`, the device's `identity_mismatch_at` is set, no use counted). |
| GET | `/setup/download-info` | – | `{available, filename: "Orbit Setup.exe", version\|null, size_bytes\|null, sha256\|null, built_at\|null}` for the public `/get` page. |
| GET | `/setup/Orbit-Setup.exe` | – | The newest `Orbit-Setup*.exe` in `ORBIT_AGENT_INSTALLER_DIR` (`Orbit-Setup.exe` or `Orbit-Setup-<x.y.z>.exe`; highest version, then newest file; at most 100 MB) as the attachment `Orbit Setup.exe`. Missing: 404 with a plain-text message (a browser shows it). 120 downloads per 10 minutes in total. |
| GET | `/setup/orbit-linux-setup.py` | – | **Orbit Linux Setup** (`agent/linux/orbit-linux-setup.py`) with this server's Orbit root CA in place of `{{ORBIT_ROOT_CA}}`, both read from the newest Linux tarball that has them (`<top>/orbit-linux-setup.py`, `<top>/bin/orbit-root-ca.crt`; nothing else of the tarball is read; the CA must be one PEM certificate without a key, else that tarball is skipped). `text/plain; charset=utf-8`, `Content-Disposition: inline; filename="orbit-linux-setup.py"`, nosniff. No secrets inside, so no code or session. Missing: 404 plain text. 120 downloads per 10 minutes in total (its own count). The public page serves the same script (CA filled in by `Publish-OrbitSetupSite.ps1`). |

```
SetupInfo = { orbit: {version},                                 // the Orbit backend's version
              code: {label, expires_at, uses_left},
              branches: [{id, name, code, rooms: [{id, name, code}]}],   // only what the code offers (above)
              defaults: {branch_id|null, room_id|null},          // the code's branch / room (or the only one offered)
              consent: {version, title, sections: [{title, items: string[]}], text: string[], agree},
              package: {version, sha256, size_bytes, filename}|null,     // null: no installer zip on the server yet
              package_linux: {version, sha256, size_bytes, filename}|null,   // the newest Linux agent tarball, for
                                                                 // Orbit Linux Setup (checks size + SHA-256); null: none
              mesh_id: string|null,   // MeshCentral device group id ("mesh//..."): Orbit Linux Setup passes it to
                                      // install-orbit-linux.sh --mesh-id (Linux tarball has no Mesh agent). Same code gate
                                      // as the rest of /setup/info; null: no device group or MeshCentral down (Setup warns)
              limits: {alias: 64, assigned_user: 120, department: 80, asset_tag: 64, notes: 2000, consent_name: 120} }
EnrollIn  = { code, device_key (1–128), hostname (1–128), alias (1–64), branch_id, room_id,
              assigned_user?, department?, asset_tag?, notes?,   // optional; empty = not given
              consent: {accepted: bool, name (1–120), version},
              agent_version?, setup_version? }                   // ≤ 32, for the access history (Setup 0.4+ sends
                                                                 // them; a value that isn't a version is dropped; without
                                                                 // them: Setup's from "User-Agent: OrbitSetup/x.y.z", the
                                                                 // agent's from the device Orbit knows)
EnrollOut = { enrollment_id, device_id|null, counted: bool, uses_left,
              state: "waiting"|"pending"|"approved",             // waiting: Orbit hasn't seen the PC's agent yet
              message }                                          // plain English for the EXE's last page
```
- **Errors** (`{detail, code}`, plain English): 403 `code_unknown`, `code_expired`, `code_used_up`, `code_revoked`, `agent_identity_mismatch`; 426 `setup_outdated`; 422 `invalid_room` (not offered by this code, or not in that branch), `consent_required` (`accepted` false, or a consent `version` other than the current one: show the text again), `validation_error` (lengths, control characters, an empty alias after trimming).
- **Enroll:** counts one use of the code in one database update (`uses < max_uses`), upserts the **enrollment** by `device_key` and records the consent (`consent_at`, `consent_by` = the typed name, `consent_version`). Running Setup again on the same PC updates its enrollment and doesn't count again (a new code counts once for that code); Setup again on a PC needs a code with uses left (a used-up code no longer serves info or the package); an enroll re-run with the PC's own identity still works with a used-up code.
- **The PC's identity (security review B1/B2, 0.2.6):** a device Orbit knows must send its own update identity; a device without one yet gets it claimed by this enroll (the install code authenticates that first claim); for a PC Orbit hasn't seen, the identity hash is stored on the enrollment (`identity_hash`) and an enrollment is never replaced by a request with another identity. The sync and the approval apply an enrollment only when the identity matches (or claim it when the device has none); a mismatched one is never applied and raises one warning event `setup_identity_mismatch`. Enrollments made before 0.2.6 (no identity) still apply but don't put the PC in branch staff's scope (`asked_ids` counts only Setup enrollments with the device's identity).
- **Applied at once** when Orbit already knows the PC (same `device_key`, or the same after removing characters outside `[A-Za-z0-9._:-]`): a **pending** device gets the alias, user, department, asset tag, notes and consent and keeps the room as its request (`suggested_room_id`); an **approved** device gets the consent and only the details it has none of (its room never changes). Otherwise the Zabbix sync applies it when the agent first reports (the PC then lands on Pending with its details). An enrollment is applied once: a later edit on the dashboard is never overwritten by it; only a newer enrollment (Setup again, or "Change details" on the PC) is applied again.
- Audit `setup.enroll` by "Orbit Setup (code …M2)" `{code_id, label, hostname, device_key, alias, branch_id, room_id, room, counted, state, consent_version}` (target the device when known).
- **Access history** (T2, `GET /devices/{id}/access-history`): each enroll adds a row: `requested` the first time a PC asks, `rejoined` when it asked before (an enrollment exists, an earlier Setup row, or the PC was retired / turned down / deleted for good), with the code's name, `agent_version`, `setup_version`, the request's address and the room asked for.

**PC details from the tray icon** (`GET` / `POST /agent/details`, same `Authorization: Orbit-Agent <id>` as the update check, which must match an identity the updater or an enroll already set: this route never claims one (403 `agent_identity_unknown` when the device has none); agent devices only, other or unknown device keys → 404 `unknown_device`; 20 calls per 10 minutes per device key). Only a Windows administrator on the PC can read the update identity, so only they can change the details.
| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | `/agent/details` | `?device_key=` | `PcDetails` |
| POST | `/agent/details` | `{device_key, alias (1–64), assigned_user?, department?, asset_tag?, notes?, branch_id?, room_id?}` | `PcDetails`. The four optional details are replaced (missing or empty clears them). `branch_id` + `room_id` null or missing = keep the room. A pending device: its request changes (the room stays a request). An approved device is **not** moved: the new room becomes a request IT approves (kept on the enrollment, returned as `requested_branch_id` / `requested_room_id`, one info event `room_change_requested`; choosing its current room again withdraws it). 422 `invalid_room`. Audit `device.update` by "Changed on the PC" `{via: "pc", changes: {field: {from, to}}}` (a room request as `requested_room`). |

```
PcDetails = { device_id, hostname, state: "pending"|"approved", alias|null, assigned_user|null, department|null,
              asset_tag|null, notes|null, branch_id|null, room_id|null,   // pending: the requested room
              requested_branch_id|null, requested_room_id|null,           // approved: a room change waiting for IT
              branches: [{id, name, code, rooms: [{id, name, code}]}],   // every branch with rooms
              consent: {at, by, version}|null, limits }
```

**Consent text** lives in `app/setup.py` (`CONSENT_VERSION`, now `2026-09-30`): what IT can do (remote help with a notice, screenshots, restart / shut down with a warning, install software and Windows updates, send messages), what Orbit collects (hardware and software list, logins, work hours = active / idle time, app usage time, USB devices plugged in, crashes, printers, network use) and what it never does (no keystrokes, no reading chats, email or files, no screen recording). A new wording gets a new version; devices keep the version their user agreed to.

### Device fields (all devices)
`DeviceDetail` / `DeviceSummary` gain `alias|null`, `assigned_user|null`, `department|null`, `asset_tag|null`, `consent: {at, by, version}|null`. `PATCH /devices/{id}` accepts `alias`, `assigned_user`, `department`, `asset_tag` (and `notes` as before). `hostname` stays the Windows name.
- `DeviceDetail.enrollment: {source: "setup"|"pc"|"admin", created_at, updated_at, branch_name|null, room_name|null}|null`: what Orbit Setup (or the PC's "Change details") last sent; the room is the one the PC asked for ("admin": IT chose it on Pending, `PATCH /devices/{id}/request`).
- **Pending:** a pending device with an enrollment gets `suggested_room_id` = the requested room and `placement_note` "Requested in Orbit Setup: <branch> → <room>" ("Chosen on the PC: …" after a change on the PC, "Chosen by IT: …" after a change on Pending). The Pending page preselects it.
- `PATCH /devices/{id}`: `alias` ≤ 64, `assigned_user` ≤ 120, `department` ≤ 80, `asset_tag` ≤ 64 characters; empty or null clears; trimmed; control characters → 422. `devices.manage` + manage scope, audited in `device.update`.
- **Approval** applies an enrollment that wasn't applied yet (the fields and the consent). `POST /devices/{id}/approve` may leave out `room_id` when the device has a requested room (else 422 "room_id: choose a room"). `POST /devices/approve-bulk` takes `use_requested_room: bool` (default false): each device then goes to its requested room, after the naming rule (when on) and before `room_id`; a device without one falls back to `room_id` or is skipped (`no_room`).
- **Search:** `GET /devices?q=` also matches `alias`, `assigned_user`, `department` and `asset_tag`.
- **Remote sessions:** a device with recorded consent never gets `prompt`: a `prompt` setting becomes `notify` there (its user agreed to remote help at install).

### New agent data (agent 0.2.4) — shapes shared by the agent, the backend and the dashboard
In `orbit.inventory` → `DeviceDetail.hardware`:
```
monitors: [{manufacturer|null, model|null, serial|null, year|null}]
peripherals: {keyboards: [{name}], mice: [{name}]}
printers: [{name, driver|null, port|null, network: bool, default: bool, shared: bool}]
network_link: {kind: "ethernet"|"wifi"|"both"|"none", wifi: {ssid|null, signal_pct|null, band|null, rx_mbps|null, tx_mbps|null}|null}
```
In `orbit.security` → `DeviceDetail.security`:
```
bitlocker: {volumes: [{drive, protection: "on"|"off"|"unknown", status|null, method|null}], system_drive: "on"|"off"|"unknown",
            reason: "not_installed"|"access_denied"|"error"|null}      // not_installed (no BitLocker on this Windows) = off
local_admins: [{name, kind: "user"|"group", source: "local"|"domain"|"azure"|"unknown"}] | null   // null: could not be read
screen_lock: {enabled: bool|null, timeout_seconds: int|null, source: "policy"|"user"|"none"|"unknown",
              users_checked: int|null, users_without_lock: int|null}
firewall: {domain: bool|null, private: bool|null, public: bool|null, active: ("domain"|"private"|"public")[]}   // active = in use now
```
- A key is present only when the agent sent it (`app/pc_inventory.py`): **missing = not reported yet** (agent older than 0.2.4), which the device page, the Security page and the compliance report show as "Not reported"; a present key with `unknown` / `null` = the agent could not read that part. Strings are clipped and odd enum values become `unknown`; the agent's extra `sid` of an admin is not kept.
- `local_admins` source `unknown` = an orphaned SID (a deleted account), listed by its SID. `screen_lock`: `policy` = the machine inactivity limit or the user's Group Policy screen saver; `user` = the users' own screen-saver lock; the device is "on" only when every signed-in user's screen locks (the longest timeout counts).

T11, from the item `orbit.antivirus` (Windows, every 10 min) → `DeviceDetail.security.orbit_av` (`app/orbit_av.py`; null / missing = not reported yet):
```
orbit_av: {exclusion: {state: "yes"|"no"|"blocked"|"off"|"no_defender"|"unknown"|"unsafe", reason|null, paths: [str],
                       missing: [str], unsafe: [str], choice: "on"|"off"|null, set_at|null},
           defender: {present: bool, mode|null, real_time: bool|null, tamper_protected: bool|null}|null,
           other_av: [{name, enabled: bool, up_to_date: bool}],
           detections: [{at|null, event_id: 1116|1117, threat|null, action|null, path|null}],   // newest first, 30 days, max 20
           exclusion_changes: [{at|null, change: "added"|"removed", path}], events: "ok"|"missing"|"denied"|"error"|null, collected_at|null}
```
- Stored only next to `orbit.security` (never alone). Every value is clipped and checked on arrival. Device page: "Orbit allowed", "Other antivirus", "Antivirus actions". Alert rule `pc.av_orbit` "Antivirus acted on an Orbit file" (newest detection within 7 days; a newer one bumps it; a person's close stands until a newer one; closes itself after 7 quiet days). Steps: `docs/setup/antivirus-allow-pc-helper.md`.

Request 142, from the item `orbit.doctor` (PC Helper 0.7.3+, every 5 min, `agent/collectors/doctor.ps1`, `docs/orbit-doctor.md`; read with the 30-second refresh) → `Device.hardware.doctor` → `DeviceDetail.orbit_doctor` (`app/orbit_doctor.py`; null = not reported):
```
orbit_doctor: {doctor: bool,   // false = Orbit Doctor has not run yet
               version|null, last_run_at|null, last_result|null, checks: {name: status},
               backoff: [{check, fails, next_at|null, detail|null}],    // waiting after a repair that did not work
               repairs: [{at|null, check, ok, detail|null}],             // newest first, max 10
               reported: [{at|null, check, detail|null}],                // only reported (a person disabled it), max 5
               remote_stuck: bool, checked_at|null, error|null}
```
- Stored next to the inventory (like `wake`). Check names are short words (`data`, `files`, `hosts`, `tasks`, `monitor`, `remote`, `install`, `clock`, `wmi`); bad ones are dropped. Device page card "Orbit Doctor". Alert rule `health.doctor_backoff` (Orbit health) at `fails >= 4`.

New item `orbit.activity` (every 5 min; today's totals, IST day) → tables `user_activity_days`, `app_usage_days`:
```
{day: "2026-09-30", users: [{username, domain|null, first_active_at|null, last_active_at|null, active_seconds, idle_seconds,
                             apps: [{app, title|null, seconds}]}], collected_at}
```
(active = keyboard / mouse within the last 5 minutes, measured by the session helper; idle = the gaps between activity during the
day, not the time after the last activity; apps = foreground time while active, process name + the program's description, top 50
per user.) Each value is today's total: the backend overwrites that day's rows with the newest value, never adds.
New item `orbit.events` (every 5 min; new since the last run) → table `device_events`:
```
{events: [{kind: "usb_connected"|"bsod"|"app_crash"|"app_hang", at, title, detail: {...}, key}], collected_at, sources: {...}}
```
- `detail`: usb `{vendor, model, serial, size_gb, source}`, bsod `{code, name, parameters, dump_file}`, app_crash `{app, version, module, exception_code, path}`, app_hang `{app, version, path}`. The backend keeps short scalar values only.
- `key` is stored once per device (a re-sent event is dropped). Keys starting with `admin` belong to the backend: it adds `admin_added` (detail `{name, kind, source}`, plus an Event, severity warning, "New admin account on <PC>: <name>") and `admin_removed` (`{name}`) when `local_admins` changes. The first list seen of a device is only remembered (snapshot in `app_settings` key `pc_data.local_admins`).

### PC data on the device page (`routers/pc_data.py`)
`devices.view` + the device in the user's see scope (404 otherwise, like `/devices/{id}`).

| Method | Path | Returns |
|---|---|---|
| GET | `/devices/{id}/activity?days=7` | `DeviceActivity` (`days` 1–31, else 422) |
| GET | `/devices/{id}/events?kind=&from=&to=&limit=50&offset=0` | `DeviceEventList`. `kind`: one kind or several, comma-separated (unknown → 422); `from` / `to`: ISO times, events at or after / at or before (the PDF export's dates; `total` counts within them, `counts` stay unfiltered; a bad time → 422); `limit` 1–200 |

```
DeviceActivity = { device_id, work_hours: bool, app_usage: bool, needs_agent: bool, last_update|null,
                   days: [{ day,                                     // every IST day of the range, today first
                            totals: { users, first_active_at|null, last_active_at|null, active_seconds, idle_seconds },
                            users: [{ username, first_active_at|null, last_active_at|null, active_seconds|null, idle_seconds|null,
                                      apps: [{app, title|null, seconds}] }] }] }     // users: most active first; apps: top 10
DeviceEventList = { items: [{ id, at, kind, title, detail }],   // newest first
                    total,                                     // matching the kind filter
                    counts: {usb_connected, bsod, app_crash, app_hang, admin_added, admin_removed},   // unfiltered
                    needs_agent: bool }
```
- **Personal data rule:** per-user work hours (first / last activity, active / idle) need `reports.work_hours`; per-user app lists need `reports.app_usage`. `work_hours` / `app_usage` in the answer say what the caller got. Without either right `users` is empty for every day: only the day's `totals` (no names, no apps). With `reports.app_usage` only, the users come with `apps` and `null` work hours; with `reports.work_hours` only, with hours and empty `apps`.
- `needs_agent`: the device has no rows at all and its agent is older than 0.2.4 ("Needs agent 0.2.4").
- Demo mode: the seed writes 30 days of work hours, app usage and events (`app/demo_pc_data.py`; the PC `HO-R1-PC01` has every kind).

### Reports
Work hours, app usage and the compliance report (`app/reports.py`, `routers/reports.py`, `routers/compliance.py`). Personal and sensitive data: one right per report (`reports.work_hours`, `reports.app_usage`, `reports.compliance`; 403 without it), and only devices in the user's **see** scope (super admins: everything). Every Excel download is audited: `report.work_hours_download` / `report.app_usage_download` (`{from, to, branch_id?, room_id?, username?, device_id?, rows, users, apps?}`), `report.compliance_download` (`{scope, devices}`).

Filters (work hours and app usage): `from`, `to` = IST days `YYYY-MM-DD`, both included (default: today; only `from`: until today; at most 366 days; 422 otherwise), `branch_id`, `room_id`, `username` (contains, any case), `device_id` (work hours only). A branch or room outside the scope just gives no rows.

| Method | Path | Returns |
|---|---|---|
| GET | `/reports/work-hours` | `WorkHours` |
| GET | `/reports/work-hours.xlsx` | Excel: sheets **Daily** (Date, User, PC, PC name (alias), Branch, Room, First / Last activity (IST, time), Active / Idle hours), **Summary** (User, Days present, Average start / end (IST), Active / Idle hours, Average active hours a day, PCs), **About** (who, when, the filters, the note) |
| GET | `/reports/app-usage` | `AppUsage` |
| GET | `/reports/app-usage.xlsx` | Excel: **Top apps** (App, Name, Hours, Share %, Users, PCs), **By user** (User, App, Name, Hours, Share of the user's time %), **Daily** (Date, User, PC, Branch, Room, App, Name, Minutes), **About** |
| GET | `/reports/compliance` | `Compliance` |
| GET | `/reports/compliance.xlsx` | Excel: **Summary**, **Assets** (Name, Alias, Type, Branch → Room, User, Department, Asset tag, Serial, Make, Model, CPU, RAM GB, Disk GB, OS, OS build, IP addresses, Last seen (IST)), **Patches**, **Antivirus**, **Encryption** (a row per BitLocker / LUKS volume), **Local admins** (a row per member), **Screen lock + firewall** (per profile), **Logins (30 days)** (per PC and user), **Risky ports**, **Restrictions**, **Unlocks** (Phase 3: see "Restrictions" → "Compliance report") |
| PATCH | `/reports/settings` | `{firm_name}` (≤ 120, one line; spaces collapsed) → `{firm_name}`. Super admin + step-up. Audit `report.settings` `{firm_name: {from, to}}`. |

```
WorkHours = { start, end, as_of,
              rows: [{ day, username, device_id, hostname, alias|null, branch_name|null, room_name|null,
                       first_active_at|null, last_active_at|null, active_seconds, idle_seconds }],  // newest day first, ≤ 5000
              total_rows, truncated: bool,          // truncated: the Excel file has every row
              users: [{ username, days_present, pcs: string[], first_day|null, last_day|null,
                        avg_start|null, avg_end|null,     // "09:12" IST over the days present
                        active_seconds, idle_seconds, avg_active_seconds }],   // most active first
              note }                                // "Active = keyboard or mouse used within 5 minutes; needs agent 0.2.4"
AppUsage  = { start, end, as_of, total_seconds,
              apps: [{ app, title|null, seconds, users, pcs }],   // biggest first, ≤ 100; more_apps = the rest
              more_apps,
              users: [{ username, seconds, app_count, apps: [{ app, title|null, seconds }] (top 5) }],
              note }
Compliance = { as_of, firm_name, generated_by, scope,   // scope: "All branches" or "Branch 1; Head Office → Dealing"
               login_days: 30, not_reporting_hours: 24, max_local_admins, screen_lock_max_minutes, can_edit_firm_name,
               summary: { devices, linux, by_type, os: [{name, count}], not_reporting,
                          updates: {up_to_date, pending, overdue, unknown},
                          antivirus: {ok, off, outdated, none, not_reported, not_applicable},
                          encryption: {on, off, unknown, not_reported}, local_admins: {ok, too_many, unknown, not_reported},
                          screen_lock: {ok, off, long, unknown, not_reported, not_applicable},
                          firewall: {on, off, unknown, not_reported},
                          activation: {licensed, not_licensed, unknown, not_applicable}, logins, failed_logins,
                          risky_port_devices, risky_port_critical },
               devices: ComplianceDevice[],   // the Security page's devices, by branch, room, name
               logins: [{ device_id, hostname, username, logins, failed, last_login_at|null }],   // most failed first
               restrictions: ComplianceRestrictions|null }   // Phase 3 ("Restrictions" → "Compliance report")
ComplianceDevice = { id, hostname, alias, type, branch_name, room_name, assigned_user, department, asset_tag, serial,
                     manufacturer, model, cpu, ram_gb, disk_gb, os_name, os_build, os_family: "windows"|"linux"|null,
                     ips: string[], last_seen_at, reporting: bool, agent_version,
                     updates: { pending|null, last_installed_at|null, state: "up_to_date"|"pending"|"overdue"|"unknown" },
                     antivirus: { state, name|null }, encryption: { state, volumes: [{drive, protection, status, method}] },
                     local_admins: { state, count|null, members: [{name, kind, source}] },
                     screen_lock: { state: "ok"|"off"|"long"|"unknown"|"not_reported"|"not_applicable", minutes|null },
                     firewall: { state, off_profiles: string[], profiles: {domain, private, public: bool|null}, tool|null },
                     activation: "licensed"|"not_licensed"|"unknown"|"not_applicable",
                     risky_ports: [{ port, name, severity, protos, process }],   // critical and warning only
                     logins, failed_logins, login_users, last_login_at|null }    // the last 30 days
```
- **Linux devices** (`os_family: "linux"`, `app/linux.py`) get their own rules, never the Windows ones: `updates` from `linux_updates` (the security updates when the distribution tells them apart, else every pending update; `overdue` = 10+ or no upgrade for 30 days, the Security page's rule; `last_installed_at` = the last upgrade), `encryption` = LUKS on `/` (`volumes`: `drive` = mount point, `status` = device, `method` "LUKS"), `firewall` = the Linux firewall (`tool` ufw / firewalld / nftables / iptables; `profiles` all null, `off_profiles` empty), `local_admins` = the sudo / wheel / admin members. `antivirus.state`, `screen_lock.state` and `activation` are `"not_applicable"`. Excel: "Not applicable (Linux)" in those cells, firewall "Off (ufw)" with empty profile cells. When the report has Linux devices, the Summary says so ("Linux devices (the Windows-only checks are not applicable)") and the rows that count both systems are named for both ("Updates (Windows and Linux): …", "Disk encrypted (BitLocker / LUKS)", "Firewall off (Windows: any profile; Linux)"); a Windows-only report keeps the Windows names. The page does the same with its tile and section labels.
- Work hours summary: a day on two PCs counts once (start = the earliest, end = the latest). Its active time is at most the day's span (first to last activity + 5 minutes), so a PC and the RDP server it works on, which both see the same keyboard, are not added up; idle fills at most the rest. The daily rows stay per PC as the agents sent them.
- `overdue` = 10+ pending updates or none installed in 30 days (the Security page's critical rule). `reporting` = seen within 24 hours. The status fields use the Security page's rules (`risk.py`).
- Logins count like the Login history page (duplicates, RDP reconnect checks and password checks left out).
- Excel: strings are always text cells (a value like `=cmd` never becomes a formula), characters Excel can't store are dropped, times are IST, the header row is frozen and has a filter.
- The work-hours and app-usage files are written by a small streaming writer (`reports.XlsxStream`: plain SpreadsheetML, inline strings, rows streamed into the zip): a month of the whole office (57,000 app rows) takes about 0.6 s instead of 3.8 s with openpyxl. Same sheets, headers, formats and column widths. The compliance file keeps openpyxl.

### Copy-paste report (`app/clipboard.py`, `routers/clipboard.py`, migration `0025`; `docs/clipboard-report.md`)
What was copied on the Windows PCs (the Orbit tray app, every session) and which files went to USB drives. **Copies only: Windows has no paste event.** Right `reports.clipboard` (group Reports); only devices in the user's **manage** scope (personal data, like work hours). Dates are IST days, both included; default today; at most 366 days.

| Method | Path | Query | Returns |
|---|---|---|---|
| GET | `/reports/clipboard` | `from, to, branch_id?, room_id?, device_id?, username?` (contains, any case), `kind?`; IST days, at most 92 (no dates = the last 7 days) | `ClipboardReport` (422 for a bad date range, more than 92 days, or a bad kind) |
| GET | `/reports/clipboard.xlsx` | the same | Excel: sheets **Copies** (every row, oldest first, at most 500,000; IST time, user, PC, branch, room, session, app, window, type, size, characters, files, bytes, USB drive, file names, format, SHA-256, preview), **By user**, **By app**, **About**. Audit `report.clipboard_download {from, to, …filters, rows, previews, kind?}` |
| GET | `/reports/clipboard/{id}` | – | `ClipDetail`; 404 when unknown or outside the manage scope. A record **with a preview**: audit `report.clipboard_preview_view` (target device) `{id, at, user, hostname}` |

```
ClipKind = "text" | "files" | "image" | "other" | "excluded" | "throttled" | "usb" | "unsupported"   // unsupported: a Linux session where copies can't be recorded
ClipRow = { id, at, device_id, hostname, alias|null, branch_name|null, room_name|null, username, session_id|null, kind: ClipKind,
            app|null,                       // process name; "rdpclip" = came from the PC the user connects from, "mstsc" = came from an RDP session
            length|null,                    // text: characters
            files_count|null, files_bytes|null,   // files / usb (bytes of the listed files)
            image_w|null, image_h|null, drive|null,   // drive: usb, "E: (KINGSTON)"
            has_preview: bool,              // the list never carries the text
            reason|null }                   // unsupported: "wayland" | "no_x11"
ClipDetail = ClipRow & { window_title|null, sha256|null, files: [{name, size|null}] (≤ 50), format|null, preview|null }
ClipboardReport = { start, end, as_of,
                    summary: { copies, usb_files, pcs, users, excluded, throttled },   // copies = text + files + image + other + excluded
                    by_kind: { <ClipKind>: n },
                    per_day: [{ day, copies, usb_files }],      // every IST day of the range, oldest first
                    top_users: [{ username, copies, usb_files }] (≤ 10), top_apps: [{ app, copies }] (≤ 10),
                    items: ClipRow[] (newest first, ≤ 2000), total_rows, truncated, note }
```
- Linux PCs (X11 sessions; agent `agent/linux/clip`): the records come by push (`POST /agent/push` "clipboard"), checked and stored the same way; a Wayland session is one `unsupported` row (reason `wayland`).
- Data: the agent item `orbit.clipboard` (`docs/zabbix-items.md`), read every minute by `clipboard_loop` (zabbix mode), each record kept once per device (`key`). A preview is kept only while the device's `clipboard_log` is `preview` (enforced); it is dropped on arrival otherwise. The restriction setting `clipboard_log` (off | metadata | preview, default metadata): `docs/policy-contract.md` section 6.

### Message to PCs, Windows Update install
Two more control job kinds with the control guard rails (right → devices → approved → manage scope → step-up), the Jobs page (`kind=message` → `messages.send`, `windows.update` → `updates.install`; `GET /control/devices?right=` takes both) and **Retry**.

Targets (both endpoints): `device_ids`, `branch_ids` (≤ 200) and / or `room_ids` (≤ 500). A branch or room adds its approved PCs and servers with the Orbit agent. A whole branch needs the whole branch in the user's scope (403 "You can manage only some rooms of Branch 1: pick those rooms instead of the whole branch"); an unknown or unseen branch / room: 404; nothing to send to: 422.

| Method | Path | Body | Returns |
|---|---|---|---|
| POST | `/messages` | `{device_ids?, branch_ids?, room_ids?, text, minutes?: 1–60 (5)}` | `201 Job` of kind `message`, titled `Message to 12 devices: "…"`, params `{text, minutes, branch_ids, room_ids}`. Right `messages.send`. The text is normalised first (line breaks → spaces, `"` → `'`, control characters and a trailing `\` dropped) and must then be 1–500 characters (422). **Expires after 30 minutes** (a PC that was off never shows an old message). Audit `message` per PC `{target, result, job_id, text, minutes}`. |
| GET | `/windows-updates` | – | `UpdatesPage` (right `updates.install`; the manage scope). |
| POST | `/windows-updates` | `{device_ids?, branch_ids?, room_ids?, scope: "all"\|"security" ("all"), restart_after?: false, force?: false}` | `201 Job` of kind `windows.update`, titled "Windows updates on 12 devices" / "Windows security updates on …" (+ " + restart"), params `{scope, restart_after, guard}`. Right `updates.install`; `restart_after` also needs `power.control` (403 "Restart after install needs the right to restart PCs (power.control)"); `force` by anyone but a super admin: 403 "Only a super admin can force a Windows Update install during market hours" (audited `force_not_allowed`). Audit `windows.update` per PC `{target, result: "ok"\|"refused", reason?, job_id, scope, restart_after, forced?, overrode?}`. |

```
UpdatesPage = { as_of, guard: bool, can_force: bool, can_restart: bool,
                market: { open: bool, segments: string[], until: "23:30"|null },
                totals: { pending, overdue, up_to_date, unknown },
                items: [{ id, hostname, alias|null, type, branch_id|null, branch_name|null, room_id|null, room_name|null,
                          pending|null, last_installed_at|null, state: "up_to_date"|"pending"|"overdue"|"unknown",
                          linked: bool, online: bool|null, trading: bool,
                          refusal|null }] }   // "Trading PC during market hours (MCX open until 23:30)" right now
```

**Message on each PC** (as SYSTEM, `app/messages.py`): no `msg.exe` (Windows Home) → `failed` "This Windows edition has no msg.exe"; `quser.exe` lists nobody → `skipped` "Nobody is signed in"; else `msg.exe * /TIME:<seconds> <text>` (the text is a single-quoted PowerShell literal, one argument) → `ok` "Shown to ramesh, neha". msg.exe's title on the PC is "Message from SYSTEM", so the text starts with the sender: "Orbit message from <full name or username>: <text>" (`params.text`, the audit entries and the dashboard's preview hold exactly that; the job title keeps the message alone).

**Windows Update on each PC** (as SYSTEM, `app/windows_updates.py`, at most 2 hours): the Windows Update Agent (`Microsoft.Update.Session`) searches `IsInstalled=0 and Type='Software' and IsHidden=0`, leaves out feature upgrades (a new Windows version) and updates that need someone at the PC, with `scope: "security"` also everything but security, critical and antivirus definition updates; accepts the licence terms, downloads, installs. **It never restarts.** Results: all installed → `ok` (reason "Installed; a restart is needed to finish" when Windows wants one); some failed → `failed` "2 of 5 updates failed"; nothing to install → `skipped` "No pending updates (3 left out)"; a Windows Update error → `failed` with the code in words (e.g. "0x8024402C: the PC can't reach Windows Update (no internet, or a proxy blocks it)"). The output lists every update ("Installed: KB5043064 …", "Failed: KB… (0x80070643: …)", "Left out: …"). While it runs, other Orbit scripts on that PC wait (one script per PC at a time).

**Guard rule** (setting `updates.market_hours_guard`, default on): a device marked "Trading PC" or with an address on a trading network is `refused` while a segment the office trades is open (the segments of the trading lines; with no trading line entered, NSE only, `windows_updates.market_sessions`), with power's wording "Trading PC during market hours (MCX open until 23:30)" ("Trading server" for servers). The job keeps a snapshot (`params.guard` = the trading device ids and the market sessions), so a PC that was off and comes back during market hours is refused then too. A super admin's `force` marks the job `forced` and skips the rule (also on the PC's turn); a retry re-checks the rule, and the force carries over only for a super admin.

**Restart after install:** `restart_followups()` (run every minute by `restart_followup_loop`) makes one `power.restart` job per update job for its devices that finished with "…a restart is needed to finish" in the last hour and have no follow-up yet: params `{action: "restart", warn_minutes: <power.warn_minutes>, after_update_job}`, titled "Restart after Windows updates: …", created by the update job's creator, expiring after 30 minutes. The power rules decide, never forced ("Marked never switch off", users on an RDP server or shared PC, trading PCs in market hours → `refused`; "The PC is off" → `skipped`). Audit `power.restart` per device `{target, result, reason?, job_id, after_update_job, warn_minutes}`.

### Data kept (retention; Settings → Data kept)
Old history is deleted once a night (`app/retention.py`, `retention_loop`, demo and zabbix mode): the first check after **01:30 IST** (until 06:00), once per night, in batches of 5,000 rows (each its own short transaction, a short pause after a full one), at most 200 batches per kind and night (the rest goes the next night). Days per kind: app_settings `retention.days`.

| Kind (`key`) | Rows | Default | Min | Counted from |
|---|---|---|---|---|
| `logons` | `logon_events` (login history) | 365 | 30 | the event |
| `events` | `events` (online / offline, lines, new devices …) | 365 | 30 | the event |
| `audit` | `audit_log` | 730 | 365 | the entry |
| `rdp_sessions` | `rdp_sessions` that ended (open ones never) | 365 | 30 | `ended_at` |
| `jobs` | finished `control_jobs` (done / cancelled, no device queued, waiting or running) + their `control_job_targets` | 180 | 30 | `created_at` |
| `device_events` | `device_events` (USB, crashes, admin changes) | 365 | 30 | the event |
| `pc_activity` | `user_activity_days` + `app_usage_days` (work hours, app usage) | 400 | 30 | the IST day |
| `clipboard` | `clipboard_events` (the copy-paste report) | 90 | 30 | the copy |
| `restrictions` | `restriction_requests` (USB access requests; each expires after an hour, so old ones are answered or expired), then `restriction_unlocks` that ended and that no kept request points at | 365 | 30 | request `created_at` / unlock `until` |

Maximum 3650 days each. Jobs kept whatever their age: one a stored screenshot points at, and the newest job of each power schedule. The same night also deletes screenshots older than `screenshots.keep_days`. Kept by their own rule (not here): sites per device 90 days, data used per card 400 days. `pc_data`'s daily clean-up (zabbix mode) uses the same settings.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/settings/retention` | – | `Retention` (super admin; staff `403 forbidden`) |
| PATCH | `/settings/retention` | `{days: {<key>: n}}` (only the kinds to change) | `Retention`. Super admin + step-up. 422 `validation_error` for an unknown kind, a value that isn't a whole number, or one out of range ("Audit log: a whole number of days from 365 to 3650"). Audit `retention.settings` `{<key>: {from, to}}` (changed kinds only). |

```
Retention = { kinds: [{ key, label, help, days, default_days, min_days, max_days }],
              fixed: [{ label, days }],            // kept by their own rule: sites, data used, screenshots
              run_at: "01:30",                     // IST
              last_run: { at, seconds, removed, more: bool } | null }   // removed = rows, every kind together
```

## Implementation notes (v0.1 backend)
- **Extra error codes:**
  - Auth:
    - 401 `invalid_totp` for a wrong 2FA code
    - 429 `too_many_attempts` (with `Retry-After`) for the login lockout
    - 400 `wrong_password` for change-password and totp-disable
    - 400 `same_password` for change-password
    - 403 `password_change_required` (temporary password not replaced yet)
    - `totp_not_setup`, 409 `totp_already_enabled`
    - 403 `step_up_required` (confirm it's you first), 400 `totp_not_enabled` (a code sent to step-up without 2FA on)
  - Control and identity: 409 `device_not_approved`, 409 `no_identity_claim`
  - Requests: 403 `bad_origin`, 415 `unsupported_media_type` (see Conventions)
  - Create/edit:
    - `username_taken`
    - `cannot_modify_self`
    - `code_exists`, `serial_exists`, `cidr_exists`
    - 502 `zabbix_error`, 409 `zabbix_host_linked` (adding a switch in zabbix mode)
    - `not_empty`
    - `not_pending`
    - 404 `room_not_found`
  - Validation: 422 `validation_error`, with an `errors` list.
- **Pending and unknown devices:** `/devices/pending` also lists scan-found `unknown` devices. Overview `pending_devices` counts only PCs that asked to join (agent, Orbit Setup, PC Helper); `rdp_pending_devices` counts RDP-only records (`discovered_by: "rdp"`); `unknown_devices` counts the scan finds. The Pending page lists them in three sections: "Asked to join", "Seen only through Remote Desktop", "Unknown devices".
- **Bulk approve:**
  - The naming rule is tried first, then `room_id`.
  - Skip reasons are `not_found`, `not_pending`, `naming_rule_no_match` and `no_room`.
- **Permissions:**
  - Branch, room, line and network writes need `devices.manage`, as do firewall add, edit, delete and test.
  - Scoped staff can only write lines and firewalls of branches fully in their scope, and networks on such a branch or on a room in their scope. An object with no branch needs the "all branches" scope. Otherwise 403 `forbidden` (404 when the branch/room/firewall isn't visible at all).
  - `/overview` and `/tree` need only a login, and their results are scope-filtered.
- **Firewall routes:** `PATCH` and `DELETE /firewalls/{id}` exist.
- **Manual add and edit:** `POST /devices` and `PATCH /devices/{id}` return `DeviceDetail`.
- **Device identity:** the unique identity is `device_key`. It is the first real value of BIOS serial → UUID → board serial → MAC. `serial` is display only.
- **Counting:**
  - "Systems" counts include `rdp_client`.
  - Branch and room `online/total` count every approved device.
- **Logout:** logout ends that user's sessions on every browser.

## Health
`GET /health` → `{status: "ok", version, data_source: "demo"|"zabbix", db: "ok"}`

## Agent releases (signed release bundles uploaded on the dashboard)
Admin → Agent updates → **Releases** (`app/agent_releases.py`, routes in `routers/agent_updates.py`). The operator builds `Orbit-Release-<x.y.z>.zip` on the host PC with `infra/tools/New-OrbitRelease.ps1`; a super admin uploads it. **The server never signs anything**: it checks the bundle with the update public key(s) it already trusts for `manifest.sig` (`<ORBIT_AGENT_PACKAGES_DIR>/update-pubkey.txt`, plus `update-pubkey.previous.txt` during a key rotation; both in the read-only host-published folder).

**The bundle** (exact member names; nothing else is unpacked):
| Member | What |
|---|---|
| `release.json` | `{format: 1, kind: "release", product: "orbit-agent", version, created_at, created_by, notes, key_id, update: {manifest_sha256}, installer: {filename: "Orbit-Agent-Installer-<v>.zip", size, sha256}}` |
| `release.sig` | `{alg: "RSA-PKCS1-SHA256", key_id, sig}` over the exact bytes of `release.json` (same key and scheme as `manifest.sig`) |
| `update/manifest.json`, `update/manifest.sig`, `update/orbit-agent-<v>.zip` | the signed update package, checked exactly like `agent_update_cli register` |
| `installer/Orbit-Agent-Installer-<v>.zip` | the installer zip for new PCs: size and SHA-256 as `release.json` names; it must hold `agent/VERSION` = `<v>` and an `agent/installer/update-pubkey.txt` Orbit trusts |

**Linux releases** (`New-OrbitRelease.ps1 -Linux` → `Orbit-Release-Linux-<v>.zip`): the same 6 members and checks with `product: "orbit-agent-linux"`, `update/orbit-agent-linux-<v>.tar.gz` (a Linux update package, see Agent updates → Platforms) and `installer/Orbit-Agent-Linux-<v>.tar.gz`, which must hold `Orbit-Agent-Linux-<v>/VERSION` = `<v>` and `Orbit-Agent-Linux-<v>/bin/update-pubkey.txt` with a key Orbit trusts. Stored as `packages/linux/<v>/` and `installers/Orbit-Agent-Linux-<v>.tar.gz` + `.release.json` / `.release.sig`; registered with `platform: "linux"`.

Storage: the Docker volume `orbit-releases` (`ORBIT_AGENT_RELEASES_DIR`, `/srv/orbit-releases`, read-write for the backend only): `packages/<v>/` and `installers/Orbit-Agent-Installer-<v>.zip` + `.release.json` / `.release.sig`. Nothing is pruned. Everything that serves packages or installers (update check, `/agent/files/{version}/{name}`, `/agent-installer*`, `/setup/*`) looks in the host-published folder first, then here; for installers, a copy with a matching signed release wins.

| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | `/agent-updates/releases` | – | `{as_of, installer_version\|null, installer_in_use\|null, warning\|null, trusted_key_ids[], max_upload_bytes, releases[]}`. Each release: `{version, source: "host"\|"uploaded", published_at\|null, published_by\|null, built_at\|null, built_by\|null, notes, key_id\|null, demo, update_registered, update_present, installer: {filename, size_bytes, sha256, built_at, source, signed}\|null, used_for_new_installs, devices_on, rollouts, platform: "windows"\|"linux"}`, Windows releases newest first, then Linux releases newest first (their installer is the `.tar.gz`; `used_for_new_installs` = the newest Linux installer). No IPs. Super admin. |
| POST | `/agent-updates/releases/preflight` | `{size_bytes, filename?}` | `{ok: true, max_bytes}`. Asks "confirm it's you" before the browser sends the big file (super admin + step-up); 413 `too_large`, 507 `not_enough_space`, 422 for 0 bytes. |
| POST | `/agent-updates/releases` | the bundle, `Content-Type: application/octet-stream` (streamed to disk, at most 300 MB) | `201 {version, result: "uploaded", message, registered, update: "added"\|"same", installer: "added"\|"same", key_id, installer_sha256}`, or `200` with `result: "already_uploaded"` for an identical upload. Super admin + step-up; 10 uploads per admin per hour (429). Refusals (nothing is stored): 422 `not_a_release`, `bad_signature`, `bad_release`, `wrong_files`, `bad_package`, `release_mismatch`, `installer_mismatch`, `bad_installer`, `unsafe_path`, `unexpected_file`, `damaged`; 413 `too_large`; 409 `version_exists` / `release_exists` / `installer_exists` (that version is already on the server with other content, host-published or uploaded), 409 `no_trusted_key`. Audit `agent_update.release_upload` (target `agent_version`) or `agent_update.release_refused` (`code`, `reason`). |
| POST | `/agent-updates/installer-version` | `{version: "x.y.z"\|null}` | The releases page. Which installer "Install agent", new 1-hour links and Orbit Setup give out (`null` = always the newest; app setting `agent.installer_version`). Super admin + step-up; 404 `no_installer` for a version with no zip. Audit `agent_update.installer_version` (`from`, `to`). If the chosen zip disappears later, everything falls back to the newest and `warning` says so. |
| GET | `/agent-updates/releases/{version}/roll-out` | – | Request 142, the "Roll out to all PCs" confirm dialog: `{version, pcs, trading_pcs, pilots, pilot_source: "picked"\|"lab"\|"auto"\|"none", automatic_on, max_failures, soak_hours, new_installs_version\|null, ready, why_not\|null}`. `pcs` = Windows agent devices below `version`; `ready` false when the installer zip or the update package is missing (`why_not` says which). Super admin; 422 for a bad version. |
| POST | `/agent-updates/releases/{version}/roll-out` | – | `{version, message}`. Sets `agent.installer_version` = `version`, turns automatic updates on when they are off, and runs the automatic step at once (pilot → 25 % → all; trading PCs after the close; pauses on a refused package or `max_failures`). Super admin + step-up; 409 `not_ready` (`why_not`). Audit `agent_update.roll_out` (`version`, `new_installs_from`, `automatic_turned_on`, `pcs`, `trading_pcs`, `pilots`). |

Request 142, **upload only changes nothing**: with "Always use the newest" (`agent.installer_version` = ""), `POST /agent-updates/releases` (and the Orbit Signer's upload without "use for new installs") first sets `agent.installer_version` to the version new installs get now (committed before the files land, so the automatic run never takes the upload by itself), and undoes that when the upload is refused, is a Linux release, or is not newer. The answer adds `kept_version` (that version, else null), `new_installs_version` and `can_roll_out` (a Windows release with its installer and package, not yet what new installs get); `message` then says "Nothing changes on the PCs yet …". The upload audit adds `new_installs_kept`. The dashboard then offers **Upload only** (nothing more) or **Roll out to all PCs** (the routes above).

Request 142, **fair pausing** (`GET /agent-updates/auto`, `app/agent_auto.py`): a failed update whose error shows the PC's own trouble — "interrupted", "Access to the path … is denied" / access denied / virus / quarantine / file in use, or a full disk — no longer counts in `run.failed` or toward `max_failures` (a refused package still pauses at once). Such PCs are listed in `run.needs_look: [{hostname, reason}]` ("the antivirus (360 Total Security) or a permission blocked a file of the update: …", the name from `security.orbit_av.other_av` or `security.antivirus`), shown as "Needs a look on the PC (does not pause the update)". They still block "done" until they update.

Changes to existing routes:
- `GET /agent-installer` adds `chosen` (a super admin picked this version), `signed` (it has a signed release) and `warning` (the chosen zip is gone). It, the download and new links use the version chosen for new installs, else the newest.
- `GET /agent-installer/download?version=x.y.z` and `POST /agent-installer/link {version}`: super admins only (others 403), a specific version from the history; 404 `no_installer` when it has no zip. Audit details carry `source: "host"|"uploaded"`.
- `GET /setup/info`: `package` adds `release: {json_b64, sig}|null` (the exact `release.json` bytes as base64, and `release.sig`). Orbit Setup checks it with the update key(s) built into it and refuses a package without a valid release that names exactly its version, file name, size and SHA-256 ("This installer package is not signed by IT. Ask IT to upload it as a release."). `/setup/package` serves the zip chosen for new installs.
- The API's JSON-only body rule allows `application/octet-stream` on `POST /agent-updates/releases` (as on `/software/upload` and `/agent/screenshots`).

## Signing (request 138: `app/release_signing.py`, `routers/signing.py`, migration `0038`)
Admin → Agent updates → **Signing**: a super admin signs and publishes a PC Helper release by typing the signing key's passphrase. The **Orbit Signer** (`infra/host/signer/Orbit-Signer.ps1`, the operator's at-logon task on the host PC) does the work and only connects out. The update signing key never leaves the host PC; the server never sees the passphrase in clear text: the browser encrypts it with the signer's public key (WebCrypto **RSA-OAEP, SHA-256**, over the UTF-8 bytes, base64; the signer decrypts with .NET `RSACng` + `OaepSHA256`), the server stores that ciphertext only until the signer picks the job up (then deletes it) and never writes it to the audit log or the server log. Guide: `docs/setup/signing-from-the-dashboard.md`. None of these routes is passed by the outside door (8444 / 8445 allow lists), and each refuses a request marked `X-Orbit-Entrance: outside` (403 `office_only`).

Dashboard (super admins only; staff 403):
| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/agent-updates/signing` | – | `{as_of, paired, signer\|null, job\|null, locked_until\|null, pair_code_expires_at\|null, server_url}`. `signer`: `{id, key_id, key_n, key_e (base64 RSA modulus / exponent), host_name, user_name, paired_at, paired_by, last_seen_at\|null, online (heartbeat within 90 s), signer_version, main_version\|null (agent/VERSION on origin/main), main_version_released\|null, suggested_notes, key_has_passphrase\|null, problem\|null}`. `job` (the running one, else the newest): `{id, version, notes, use_for_new_installs, publish_setup, state: waiting\|running\|done\|failed\|expired\|cancelled, steps: [{step: prepare\|build\|sign\|upload\|setup_server\|setup_site, state: waiting\|running\|done\|failed\|skipped, text}], error_code\|null, error\|null, cancel_requested, created_at, created_by, picked_at\|null, updated_at, finished_at\|null, result\|null}`. Reading it ends jobs not picked up within 10 minutes (`expired`, `not_picked_up`) and running jobs silent for 30 minutes (`failed`, `signer_silent`). The tab polls it every 2 s while a job runs, else every 10 s. |
| POST | `/agent-updates/signing/pair-code` | – | `201 {code: "XXXX-XXXX-XXXX-XXXX", expires_at, command}`: one-time pairing code (10 minutes, single use; only its SHA-256 is stored; a new code ends the older unused one). Step-up. Audit `agent_update.signer_pair_code`. |
| POST | `/agent-updates/signing/unpair` | – | The signing status. Forgets the active signer (its token stops working; running jobs fail with `unpaired`). Step-up. 404 `not_paired`. Audit `agent_update.signer_unpaired`. |
| POST | `/agent-updates/signing/jobs` | `{version, notes (≤ 2000), use_for_new_installs, publish_setup, enc_passphrase (base64, one RSA block for the signer's key), key_id (the signer's)}` | `201` the job (`waiting`, no ciphertext in the answer). Step-up. Refusals: 409 `not_paired`, `signer_changed` (another key id), `signer_offline`, `job_running` (one job at a time), `version_changed` (main moved on), `already_released` (that version is on the server in any form: versions never change); 429 `too_many_wrong_passphrases` (5 wrong passphrases within an hour lock new jobs for an hour; audit `agent_update.signing_locked`); 422 `validation_error`. Audit `agent_update.sign_job` (version, ticks, notes; never the passphrase or its ciphertext). |
| POST | `/agent-updates/signing/jobs/{id}/cancel` | – | The job: a waiting one ends at once (`cancelled`, ciphertext deleted); a running one gets `cancel_requested` and the signer stops before its next step. 409 `job_ended`. Audit `agent_update.sign_job_cancel`. |

The Orbit Signer (`Authorization: Orbit-Signer <token>`; the token is compared by its SHA-256 in constant time; 401 `signer_auth_required`; 120 calls per minute):
| Method | Path | Body | Returns |
|---|---|---|---|
| POST | `/signer/pair` | `{code, key_n, key_e (RSA 3072 or 4096), host_name, user_name, signer_version}` (no token) | `201 {signer_id, token, key_id}`; the new signer replaces the active one (its waiting / running jobs fail with `replaced`). 403 `bad_pair_code` (wrong, used or expired; audit `agent_update.signer_pair_refused`), 422 `bad_key`. 10 attempts per 15 minutes. Audit `agent_update.signer_paired` (`key_id`, `host`, `user`, `code_by`, `replaced`). |
| POST | `/signer/heartbeat` | `{signer_version, main_version, suggested_notes, key_has_passphrase\|null, problem, host_name, user_name}` | 204. Every ~30 s. |
| POST | `/signer/unpair` | – | 204 (`Install-OrbitSigner.ps1 -Uninstall`). |
| POST | `/signer/jobs/next` | – | 204 when nothing waits, else `200 {id, version, notes, use_for_new_installs, publish_setup, enc_passphrase}` and the job is `running`; the ciphertext is deleted from the database in the same commit (handed out once). Every ~3 s. |
| POST | `/signer/jobs/{id}/progress` | `{step, state, text}` | `{cancel}` (true: the super admin asked to stop). 409 `job_ended`. |
| POST | `/signer/jobs/{id}/release` | the signed `Orbit-Release-<v>.zip`, `Content-Type: application/octet-stream` | `201` (or `200` already uploaded) `{version, result, message, key_id, installer_sha256, used_for_new_installs}`. Exactly the checks of `POST /agent-updates/releases` (`agent_releases.import_release`), plus: only the job's Windows version (409 `wrong_version`, nothing stored). Published by the super admin who asked. With `use_for_new_installs`, sets the installer for new installs (audit `agent_update.installer_version` with `via: "signer"`). Audit `agent_update.release_upload` / `release_refused` with `via: "signer"`. |
| POST | `/signer/jobs/{id}/finish` | `{ok, error_code?, error?}` | `{cancel: false}`. `ok` needs the release uploaded first (409 `not_uploaded`). `error_code: "wrong_passphrase"` shows "Wrong passphrase" and counts towards the lock; `"cancelled"` ends the job as cancelled. Audit `agent_update.sign_job_done` / `sign_job_failed`. |

## Linux devices

Linux PCs and servers run the Orbit Linux agent (`agent/linux`): Zabbix Agent 2 with the same `orbit.*` keys and JSON shapes as Windows (`docs/zabbix-items.md`), except `orbit.activity` and `orbit.events` (not on Linux yet), plus MeshCentral's Linux agent. Backend: `app/linux.py`; risk rules: `app/risk.py` ("Linux devices").

**Is it Linux?** No database column: `Device.os.family` (`"linux"` from `orbit.inventory os.family`), else a distribution name in `os.name` ("Ubuntu …", "Debian …", "Rocky Linux …"). An OS that is not known yet is never treated as Linux.

**Zabbix.** Template **Orbit Linux** (`infra/zabbix/orbit-linux-template.yaml`): `agent.ping`, `system.uptime`, `system.cpu.util`, `vm.memory.size[pused]`, the `orbit.*` items with the Windows intervals and timeouts, and `net.if.discovery` with `net.if.in/out["{#IFNAME}"]` (tag `interface` = the Linux interface name, e.g. `enp3s0`; data used per card matches it to `orbit.ips`). Auto-registration action **Orbit - Linux**: host metadata contains `orbit;linux` (`orbit;linux;<pc|server>;key=<device_key>`) → add host, group `Orbit/Pending`, link "Orbit Linux", inventory automatic. The Windows actions also get "does not contain `orbit;linux`". `zabbix-api-setup.py` (first setup) and `import-templates.py` (re-import) both create / fix them (`infra/zabbix/orbit_autoreg.py`); `zabbix-psk-setup.py` sets PSK on "Orbit Linux" hosts too. Linux hosts sync like Windows ones (device_key, Pending, approval).

**Changed responses**
- `DeviceSummary.os_family`: `"windows" | "linux" | null` (every device list, the device page).
- `DeviceDetail.os` adds, for Linux only: `family: "linux"`, `kernel` (e.g. `"6.8.0-45-generic"`), `desktop` (desktop environment or null). `build` holds the kernel on Linux.
- `DeviceDetail.security` adds (Linux only; `null` / missing = not reported): `linux_updates {pending_count, security_count|null, reboot_required, last_upgrade_at, manager}`, `linux_firewall {enabled|null, tool|null}`, `luks {root: "on"|"off"|"unknown", volumes: [{device, mount, encrypted}]}`. `local_admins` holds the sudo / wheel / admin members (and root when its password can be used). `antivirus` and `windows_update` are always null on Linux.
- Linux devices: `antivirus` and `windows_activation` (list columns) are null; `remote.rdp_address` is null (no Remote Desktop: the Remote button opens MeshCentral's desktop / terminal / files).
- `GET /security`: `totals.linux` = Linux devices among `totals.devices`. They count in `updates` (from `linux_updates`), `encryption` (LUKS), `firewall`, `local_admins`, risky ports / software and disks, never in `antivirus`, `activation` or `screen_lock`. `/devices?not_reported=antivirus` never lists them; `not_reported=updates` uses `linux_updates`.
- `GET /control/devices`: items add `os_family`. For the Windows-only rights (`remote.screenshot`, `messages.send`, `updates.install`, `software.install`) Linux devices are left out.
- `GET /windows-updates` leaves Linux devices out. `GET /agent-updates` (devices) and rollouts by device: Windows devices only (a Linux device id → 422 "Unknown Windows devices with the Orbit agent"); a Linux agent is updated by running the newer Linux installer again.
- `GET /devices/{id}` type guess (Pending): Linux is `server` (product type "server" / server distribution, rack chassis, no desktop, a virtual machine without desktop data) or `pc` (a desktop, a graphical session in `orbit.users` (`session_type` x11 / wayland), product type "workstation", a laptop). Never `rdp_server` or `shared_pc`.

**Security issues on Linux** (same kinds as Windows): `updates_pending` (security updates waiting, or every pending update when the distribution can't tell; warning, critical at 10+ or no upgrade in 30 days; only non-security updates: info), `firewall_off` (warning), `disk_not_encrypted` (root not on LUKS: info, warning on a laptop), `too_many_admins` (more than 2 sudo members: warning), plus risky ports, risky software and low disk space. Antivirus, Windows Update, Windows activation, BitLocker, screen lock and Windows Firewall profiles never apply.

**Control on Linux**
- Remote desktop / terminal / files, sleep, wake and power "at once": MeshCentral, like Windows.
- Warned restart / shutdown: bash as root `shutdown -r|-h +<minutes> "<message>"` (job output "Restarting in 5 min (the logged-in users get a warning)"); a pending systemd shutdown → "A restart or shutdown is already pending on this PC (cancel it first)". Cancel: `shutdown -c` ("Nothing to cancel" when none is pending).
- Scripts: `shell` `"bash"` (new) runs only on Linux devices, `"powershell"` / `"cmd"` only on Windows ones: `POST /scripts/{id}/run` (and the Jobs page retry) answers 409 `wrong_os` naming the devices ("This is a bash script: it runs only on Linux devices. Not Linux: …"); audit reason `wrong_os`. MeshCentral `runcommands` type 3 (Linux shell); "run as SYSTEM" is root there.
- Windows-only actions answer 409 `windows_only` for a Linux device, before the step-up, with what to use instead: screenshot ("…open Remote and choose Desktop…"), message ("…run a bash script (wall or notify-send)…"), Windows updates ("…apt-get upgrade or dnf upgrade…"), software install ("…apt-get install or dnf install…"); audit reason `windows_only`. A message or Windows-update request by branch / room leaves its Linux devices out.

**Installer.** `infra/tools/New-OrbitLinuxInstaller.ps1` builds `Orbit-Agent-Linux-<version>.tar.gz` (folder `Orbit-Agent-Linux-<version>/` with `install-orbit-linux.sh`, `bin/orbit-root-ca.crt`, `bin/orbit-zabbix.psk`, Linux file modes); `-Upload` copies it into the server's installer folder (as for the zip).
- `GET /agent-installer` adds `linux: {available, version, filename, size_bytes, sha256, built_at, reason, root_ca_pem, site_name}` (the newest tarball; `reason` when none). `root_ca_pem`: the Orbit root CA read from the tarball's `bin/orbit-root-ca.crt` (public; exactly one certificate, else null); `site_name`: the name the dashboard's certificate is for (`ORBIT_PUBLIC_URL`'s host, `orbit` by default).
- `GET /agent-installer/download?os=linux` (`application/gzip`) and `POST /agent-installer/link {os: "linux"}` (the token carries `os: "linux"`): the same right (`devices.install`), 1-hour links, rate limits and audit (`os: "linux"` in the details) as the zip; `version=` for super admins only.
- **Orbit Linux Setup** (`agent/linux/orbit-linux-setup.py`, on the public page and at `GET /setup/orbit-linux-setup.py`) installs from the same tarball the way Orbit Setup.exe does: `GET /setup/info` (`code_required`, `package_linux`), `GET /setup/package?os=linux`, then `POST /setup/enroll` with the update identity from `/var/lib/orbit/update-id` (see "Orbit Setup: install codes and enrollment").
- The dashboard's Install agent dialog has a Linux tab: the network check (`timeout 3 bash -c '</dev/tcp/<orbit>/10051' && echo "Orbit reachable"`), then (security review C11, never `curl -k`): with `root_ca_pem` and a SHA-256, the 1-hour link and **one block** to paste: `set -euo pipefail` in a private temporary folder, the CA written from a here-doc, `curl --proto =https --tlsv1.2 --cacert orbit-root-ca.crt --resolve <site_name>:<port>:<host IP>`, `sha256sum -c`, then `tar`, `cd`, `sudo bash install-orbit-linux.sh`; the folder is always removed. Without the CA there is no link: the tarball is copied by hand and one `&&` chain checks the SHA-256 before it unpacks and installs, then a line removes the files.

## Restrictions (Phase 3)
USB storage, downloads, copy-paste in RDP sessions and the other blocks (`app/restrictions.py`, `routers/restrictions.py`, migration `0017`). The agent side (the fixed setting list, the policy format, the `orbit.policy` report) is **docs/policy-contract.md**; this section is the dashboard API.

**Model.** A *profile* holds all 16 settings, each `{mode: "off"|"report"|"enforce", value, ssids?, sites?}` (`ssids` for `wifi_office_only` only; `sites` for `websites` only: up to 900 site patterns, saved normalized, see `docs/policy-contract.md` "Websites"). *Assignments*: `default` (everyone), `rdp_hosts` (RDP servers and shared PCs), `branch`, `room`, `device`. RDP-only settings (`rdp_clipboard`, `rdp_drives`, `rdp_devices`) apply to RDP hosts only. Restrictions apply to approved Windows devices with the Orbit agent (`applies_to`); Linux hosts get none.

**Precedence** (`restrictions.PRECEDENCE = ("device", "rdp_hosts", "room", "branch", "default")`, `Assignments.for_device`). A device takes **one whole profile**, the first that exists in this order:
1. **device**: the profile set on this PC itself;
2. **rdp_hosts**: the RDP-host profile, for types `rdp_server` and `shared_pc` only;
3. **room**: its room's profile;
4. **branch**: its branch's profile;
5. **default**: the profile for everyone (always set; it can't be cleared).

The RDP-host profile comes **before** room and branch on purpose: RDP servers sit in the server room and shared PCs in ordinary rooms, and a room profile written for desk PCs (no RDP clipboard rules, Wi-Fi only, screen lock) must never land on a server many people work on; a profile set on that one server still wins. Profiles never merge: settings a profile has "off" stay off even if a less specific profile enforces them. Then **exceptions** (`restriction_exceptions`, one per device and setting, with a note) replace **single settings** of that one device on top of whichever profile won (source `exception`); everything else comes from the profile. The device page and the compliance list show where each setting came from (`source`: `exception`, `device`, `rdp_hosts`, `room`, `branch`, `default`, `none`). Last, while an **unlock** is active the agent treats that one setting as off until its end time, and the **emergency pause** sends every PC an empty policy.

**First start** (no profile yet, `ensure_defaults`): the plan's five profiles **IT (open)**, **Standard office**, **Back office / KYC**, **Dealer desk (Trading PC)**, **RDP servers / shared PCs**, every setting in **report** mode (except `websites`: off, it has no site list yet); `default` = Standard office, `rdp_hosts` = RDP servers / shared PCs. Nothing is enforced until a super admin switches a setting to Enforce.

**Record-only setting `clipboard_log`** (the copy-paste report, policy-contract §6): `off` · `metadata` · `preview`; default profiles `metadata` (report). It blocks nothing: never stricter or looser (no loosening confirmation, applied in market hours), unlocks refused (409 `nothing_to_unlock`), and it is sent only to devices whose `orbit.policy` has reported it once (`PolicyContext.capable`), so older engines never see it.

**App settings** (super admin + step-up): `restrictions.change_window` `{start: "23:45", end: "08:00", weekends: true}` (IST; start after end = overnight), `restrictions.unlock_max_minutes` (240; 5–1440), `restrictions.never_block` (list of sites, at most 50, that no website list can block; Orbit itself is always added), `restrictions.paused` `{on, by, at, reason}`.

**Rights.** Reading (summary, profiles, assignments, compliance, device detail, exceptions, unlocks, blocked): any of `restrictions.view`, `restrictions.assign`, `restrictions.unlock` (else 403), with devices in the user's **see** scope. `restrictions.assign`: assignments on branches the user fully owns, rooms and devices in the **manage** scope, exceptions and "Apply now" (control guard rails: approved, manage scope; step-up last; refusals audited). `restrictions.unlock`: unlocks (same guard rails, reason required) and deciding USB access requests from the tray (approve = an unlock with step-up; decline without). Profiles, the `default` / `rdp_hosts` assignments, the emergency pause and the settings: super admins + step-up.

| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | `/agent/policy?device_key=` | header `Authorization: Orbit-Agent <update identity>` | The policy (policy-contract §2), signed: `{policy: "<the policy JSON as text>", sig: "<base64 RSASSA-PKCS1-v1_5 SHA-256 over the UTF-8 bytes of policy>"}` (security review C8; the agent applies nothing unsigned). The identity must be the one the device already has (never claimed: 403 `agent_identity_unknown` / `agent_identity_mismatch`); 401 without it; 404 `unknown_device` for an unknown key; 429 after 12 fetches in 10 minutes per key. A device Orbit knows that gets no policy (retired, pending, Linux) gets an **all-off policy** (`settings: {}`), because the agent keeps its cached policy on any error answer. Paused: `paused: true`, `settings: {}`. Records `last_fetch_at` / `served_version`. A device that gets a policy also gets `request_token` (fresh each answer, hashed on the server, the one before stays valid; policy-contract §5); an all-off answer has none and deletes the stored one. |
| GET | `/agent/policy-key[?format=json]` | – | **Public.** The RSA-3072 public key that verifies `sig` (PEM text, or `{alg, key_id, n, e}` (base64, the `update-pubkey.txt` format) with `format=json`; the installer stores it as `C:\ProgramData\Orbit\policy-pubkey.txt`). The private key is made on the first start in `ORBIT_POLICY_KEY_DIR` (Docker volume `orbit-policy-key`), never served, never in git. |
| POST | `/agent/usb-requests` | `{device_key, username, reason, minutes}` (minutes 30 / 60 / 120 / 240), header `Authorization: Orbit-Request <request_token>` | The tray's "Ask IT for USB access" (policy-contract §5). `201 {id, state: "pending", minutes, created_at, expires_at, decided_at, note, until, active, poll_seconds}`. 401 `request_token_required`, 403 `request_token_invalid`, 404 `unknown_device`, 409 `not_applicable` / `usb_not_blocked` (USB storage not enforced as read only, company only or blocked here, or paused) / `already_unlocked`, 422 (minutes, the unlock limit, reason 3–200), 429 `too_many_open` (3 open per device) / `daily_limit` (10 per device in 24 hours) / `too_many_requests` (6 tries per key in 10 minutes). Event `usb_access_requested` (info). Messages are for the PC user. Expires after an hour unanswered. |
| GET | `/agent/usb-requests/{id}` | same header (the token of the request's device) | The request's status as above: `approved` (`until`, `active`, IT's `note`), `declined` (`note`), `expired`; never who decided. 404 `unknown_request`; 429 after 40 checks in 10 minutes. |
| GET | `/restrictions/summary` | – | `{as_of, paused: {on, by, at, reason}, window: {start, end, weekends}, in_window, unlock_max_minutes, never_block: [site], market: {open, segments[], until}, catalog: [{key, label, help, rdp_only, values: [{value, label}], programs?: [{key, label, group, group_label}], max_custom?}], rights: {view, assign, unlock, edit_profiles}}`. `programs` / `max_custom` only for `remote_tools` and `cloud_drives` (request 143): the programs one can tick (the agent's catalog keys) and the limit of own programs (50). |
| PATCH | `/restrictions/settings` | `{window?, unlock_max_minutes?, never_block?}` | Summary. Super admin + step-up; audit `restrictions.settings {window?: {from, to}, unlock_max_minutes?: {from, to}, never_block?: {from, to}}`; 422 for a bad time or a refused site. |
| POST | `/restrictions/pause` | `{on, reason}` (reason ≥ 3 characters to pause) | `{paused, job_id|null, devices}`. Pausing starts a `policy.apply` job on every online linked device (the rest within 15 minutes). Audit `restrictions.pause` / `restrictions.resume {reason, job_id, devices}`. |
| GET | `/restrictions/profiles` | – | `{items: [{id, name, description, settings: {key: {mode, value, ssids, sites, items, custom}}, version, created_by, created_at, updated_by, updated_at, used_by: ["Room: Head Office → IT", …] (the ones the user sees), devices}], catalog}` |
| POST | `/restrictions/profiles` | `{name, description?, settings?}` (missing settings = off) | `201 Profile`. 409 `name_taken` (any case); 422 for an unknown setting or value, or `wifi_office_only` enforced "on" without an SSID (it would cut every PC off its Wi-Fi). `remote_tools` / `cloud_drives` take `items` (the ticked catalog keys; left out or null = every program, also ones added later; every key ticked is saved as null) and `custom` (at most 50 `{name, exe}`: a plain `.exe` file name, no folder, at most 64 characters; Windows and Orbit programs refused); 422 for an unknown program or a refused own program (policy-contract "Program lists"). A missing `hotspot` takes `tethering`'s mode and value. Audit `restrictions.profile_create`. |
| PATCH | `/restrictions/profiles/{id}` | `{name?, description?, settings?}` (settings merge into the stored ones) | Profile; `version` +1 when something changed. Audit `restrictions.profile_update {name, renamed?, description?, settings: {key: {from, to}}}`. |
| DELETE | `/restrictions/profiles/{id}` | – | 204; 409 `profile_in_use` while assigned anywhere. Audit `restrictions.profile_delete`. |
| GET | `/restrictions/assignments` | – | `{default, rdp_hosts: {profile_id, profile_name, source}, can_assign_base, branches: [{id, name, code, profile_id|null, effective, can_assign, rooms: [{id, name, code, profile_id|null, effective, devices, can_assign}]}], devices: [{device_id, hostname, type, branch_name, room_name, profile_id, profile_name, can_assign}], profiles: [{id, name}]}` |
| POST | `/restrictions/assignments` | `{target, target_id?, profile_id|null}` (null clears; `default` can't be cleared: 422) | The tree again. Step-up. Audit `restrictions.assign {target, label, from, to}`. A branch the user owns only partly: 403 ("set the profile on those rooms"); a device must be approved with the agent (409 `not_applicable`). |
| GET | `/restrictions/compliance` | `state?, branch_id?, room_id?, profile_id?, setting?` | `{as_of, items: [{device_id, hostname, alias, type, branch_id, branch_name, room_id, room_name, profile_id, profile, profile_source, state, settings: {key: {mode, required, actual, state, detail}}, checked_at, policy_current, agent_version, unlocks, trading, can_manage, silent_since|null}], totals: {devices, silent, compliant, drift, error, pending, not_supported, not_reported, paused, report_only, off}}`. `state` filters the device's overall state (also `silent`), or with `setting` that setting's state (`not_reported` when the PC sent nothing). `totals` count before the state / profile / setting filters. `silent_since`: state `silent`, the PC's last report. |
| GET | `/restrictions/devices/{id}` | – | `{device_id, hostname, applies, reason, profile_id, profile, profile_source, profile_source_label, state, reported, agent_version, edition, checked_at, last_fetch_at, policy_version, applied_version, policy_current, paused, trading, stricter_allowed, settings: [{key, label, mode, value, ssids, sites, items, custom, source, source_label, note, exception_id, required, actual, state, detail, checked_at, unlock_id, unlocked_until}], unlocks (active), unlock_history (20), exceptions, history (the last 50 state changes), blocked (20), usb_devices, errors, unlock_max_minutes, can_assign, can_unlock, silent_since|null, silent_detail|null}` (`silent_detail`: state `silent` in plain English with what to do; the card shows it as a red banner) |
| GET | `/restrictions/exceptions?device_id=` | – | `[{id, device_id, hostname, branch_name, room_name, setting, setting_label, mode, value, value_label, ssids, sites, items, custom, note, created_by, created_at, can_change}]` |
| POST | `/restrictions/devices/{id}/exceptions` | `{setting, mode, value, ssids?, sites?, items?, custom?, note, until}` (note ≥ 3) | `201 Exception` (one per device and setting; a second replaces it). `items` / `custom` as for profiles (`remote_tools` / `cloud_drives` only; stored in `restriction_exceptions.programs`); unticking a program or removing an own one is "looser" (needs `restrictions.unlock`). Audit `restrictions.exception {target, result, setting, from, to}`. |
| DELETE | `/restrictions/devices/{id}/exceptions/{setting}` | – | 204. Audit `restrictions.exception_delete`. |
| GET | `/restrictions/unlocks?status=active|history&device_id=` | – | `{items: [Unlock], as_of}` (history: newest first, ≤ 500). `Unlock = {id, device_id, hostname, branch_name, room_name, setting, setting_label, starts_at, until, reason, created_by, created_at, ended_at, ended_by, active, can_end, job_id?}` |
| POST | `/restrictions/devices/{id}/unlocks` | `{setting, minutes | until, reason}` | `201 Unlock`. Only an **enforced** setting (409 `nothing_to_unlock` for report / off); 5 minutes to the limit (422); reason ≥ 3. An active unlock of the same setting is ended and replaced. Starts a `policy.apply` job when the PC has a remote-control link (`job_id`), raises event `restriction_unlocked` (info). Audit `restrictions.unlock {setting, minutes, until, reason, unlock_id, replaced, job_id}`. The PC ends it on its own clock. |
| POST | `/restrictions/devices/{id}/unlocks/{unlock_id}/end` | – | Unlock (ended now); 409 `unlock_ended`. Starts a `policy.apply` job when linked. Audit `restrictions.unlock_end`. |
| GET | `/restrictions/requests?status=pending|history&device_id=` | – | USB access requests from the tray (Restrictions → USB requests). `{items: [Request], pending, as_of}`; pending oldest first, history (approved / declined / expired) newest first, ≤ 500; `pending` = waiting now in the user's view (the tab's count). Stale pending requests are marked expired on read. `Request = {id, device_id, hostname, alias, branch_name, room_name, username, username_signed_in, reason, minutes, state, created_at, expires_at, decided_by, decided_at, note, unlock_id, until, active, can_decide}` (`username`: the name typed on the PC, invisible characters removed; `username_signed_in`: true / false whether that user is signed in on the PC now (from `orbit.users`), null when not known; `can_decide`: `restrictions.unlock`, manage scope, still pending). |
| GET | `/restrictions/requests/count` | – | `{pending, as_of}`: the number waiting now in the user's view, the same as the list's `pending` (the menu's Restrictions badge, polled every 30 s; asked only by users with `restrictions.unlock`). Same read rights (else 403); no rows, no monitoring call, no write. |
| POST | `/restrictions/requests/{id}/approve` | `{minutes?, note?}` (minutes default: what was asked; note ≤ 200, shown to the PC user) | Request (`approved`, `unlock_id`, `until`). Makes the unlock through `POST /restrictions/devices/{id}/unlocks` (right `restrictions.unlock`, guard rails, step-up, limit, `restriction_unlocked` event, `policy.apply` job, audit `restrictions.unlock` with reason "Asked on the PC by <user>: <reason>") plus audit `restrictions.request_approve {request_id, username, reason, asked_minutes, minutes, note, unlock_id, job_id}`. 409 `request_decided` / `request_expired`; a refused unlock (e.g. 409 `nothing_to_unlock`) leaves the request pending. |
| POST | `/restrictions/requests/{id}/decline` | `{note?}` (≤ 200, shown to the PC user) | Request (`declined`). `restrictions.unlock` + manage scope (refusals audited), no step-up (nothing changes on the PC). Audit `restrictions.request_decline {request_id, username, reason, note}`. 409 `request_decided` / `request_expired`. |
| GET | `/restrictions/blocked?device_id&setting&days=30` | – | `{items: [{id, device_id, hostname, branch_name, room_name, at, setting, setting_label, what, would}], as_of}` newest first, ≤ 500; `would` = report mode ("would have been blocked"). |
| POST | `/restrictions/apply` | `{device_ids?, branch_ids?, room_ids?}` | `201 Job` of kind **`policy.apply`** ("Apply restrictions now on 12 devices"): MeshCentral runs `schtasks /run /tn "\Orbit\Orbit Policy"` as SYSTEM; exit 0 → ok, 1 → failed "The Orbit Policy task is not on this PC (it comes with Orbit agent 0.3.0)". Linux hosts are skipped. Expires after 30 minutes; Retry works. Audit `policy.apply` per device. Jobs page right: `restrictions.assign`. |

**Device states** (`state`, worst first): `silent` (it stopped reporting after a drift, see below) · `compliant` (every enforced setting OK) · `drift` (a setting in drift or conflict) · `error` · `pending` (restart pending / waiting for the window) · `not_supported` (an *enforced* setting can't work there) · `report_only` (nothing enforced) · `off` (every setting off) · `paused` · `not_reported` (no `orbit.policy` yet, or from an agent older than 0.3.0). `policy_current`: the version the PC applied equals the one it should have now.

**`stricter_allowed`** = not (Trading PC — a device category protected during market hours or an address on a trading network, the power rule — and (a segment is open, `power.market_open_now`, which knows MCX's 23:30 / 23:55 close, or now is outside the change window)).

**The `orbit.policy` loop** (zabbix mode, every 5 minutes, `policy_loop`): every value since the previous run, oldest first (the first run: the latest). Per device the status row, the latest state per setting (every setting is stored; views show the ones that apply; `hotspot` and the record-only `clipboard_log` go into a PC's policy only once its agent has reported them, and `items` / `custom` only to agents that report `hotspot`, PC Helper 0.7.2+), a `restriction_state_changes` row on every state change, and blocked items once each (key = SHA-256 of time, setting, what). **Events only on a change**: into `drift` → `restriction_drift` (warning; critical at the third drift in 24 hours), into `conflict` → critical; new blocked storage items (`usb_storage`, `cd_dvd`, `phones_storage`, not in report mode) → one `usb_blocked` (info) per device and run. A device whose inventory says agent < 0.3.0 and whose last report is over an hour old is reset to "not reported". State changes and blocked rows are kept 400 days. Demo mode seeds believable states instead (no events; one PC, the first drifting office PC, is `silent`).

**Agent silent after a drift** (PHASE3-PLAN §8 and §10; `restrictions.check_silent`, run by the loop after the reports). A PC that changed a restriction back (drift / conflict) or really blocked something (not "would be blocked"), and then stops sending `orbit.policy`, may have had its policy task stopped or its agent tampered with by a local admin. Thresholds (constants in `app/restrictions.py`):

| Constant | Value | Meaning |
|---|---|---|
| `SILENT_AFTER` | 30 minutes | no `orbit.policy` for this long (6 missed 5-minute reports) |
| `SILENT_LOOKBACK` | 24 hours | Zabbix agent still running: a drift / conflict or a blocked item in the 24 hours before the PC's last report counts |
| `SILENT_SOON` | 1 hour | the PC went fully silent (offline): only a drift or a blocked item in the last hour before its last report counts (a PC switched off at the end of the day hours after a drift is not flagged) |
| `ALIVE_WINDOW` | 10 minutes | the Zabbix agent counts as running when `Device.last_seen_at` is this recent and the device isn't offline; it must also have been back online (its latest `device_online` event) for `SILENT_AFTER`, so a PC that has just started has time to report |
| `LOOP_GAP` | 10 minutes | only silence Orbit watched itself counts: after an Orbit restart, a paused VM or two failed loop runs the 30 minutes start again (a backlog Zabbix still has to pass on never looks like silence) |

When it applies: `restriction_device_status.silent_at` is set and **one** event `restriction_drift`, severity **critical**, is raised ("Restrictions silent on HO-R2-PC11: the Orbit agent runs, but no restriction report since 05 Oct 14:05 IST, after USB storage was changed on it" / "…: the PC went silent at 05 Oct 14:05 IST, soon after SanDisk Cruzer 32 GB was blocked"). No repeats while it stays silent; the PC's next report clears `silent_at` (a later silence is a new one). The device's state is `silent` (worst first) on Control → Restrictions (own filter and total), on its Restrictions card (banner with `silent_detail`), in the compliance report and on the Security page.

**Security page** (`GET /security`): `restrictions: {devices, silent, compliant, drift, error, pending, not_supported, report_only, off, not_reported, paused}` and issues of kind `restriction_drift`: one per drifting setting (warning; critical for a conflict) and one critical "Stopped reporting restrictions after a drift" for a `silent` device.

**Compliance report** (`GET /reports/compliance`, `reports.compliance` right and scope; `restrictions.report_rows`). `restrictions` (null on older servers):
```
ComplianceRestrictions = { drift_days: 30, unlock_days: 365,
  summary: { devices, silent, drift, error, pending, not_supported, not_reported, paused, report_only, compliant, off,
             not_applicable,     // Linux devices of the report (no restriction engine)
             drift_changes,      // changes into drift or conflict in the last drift_days, all devices
             active_unlocks, unlocks },   // unlocks: started in the last unlock_days
  devices: [{ id, hostname, alias, type, branch_name, room_name, profile|null, profile_source, state,
              drift_count,       // this device's changes into drift or conflict in the last drift_days
              drifting: string[],   // the settings in drift or conflict now (labels)
              active_unlocks: [{setting, setting_label, until}], checked_at|null, silent_since|null }] }
```
The device states and counts are the same as Control → Restrictions (`totals`). The page shows a "Restrictions compliant" tile and a **Restrictions** table (state worst first, drifts, unlocked now, last checked; printable like the rest). Excel: Summary rows "Restrictions: compliant / drift (changed on the PC) or error / silent after a drift (stopped reporting) / waiting (restart or change window) / not supported / report only / not reported (agent older than 0.3.0)", "Restrictions: not applicable (Linux)" (only with Linux devices), "Restriction drifts in the last 30 days", "Restrictions unlocked now", "Restriction unlocks in the last 365 days"; the sheets **Restrictions** (Name, Branch → Room, Profile, PC state, Setting, Mode, Required, Actual, State, Last checked (IST); one row per PC and active setting, one row for a PC without a report, one "Not applicable (Linux: no restriction engine)" row per Linux device) and **Unlocks** (Name, Branch → Room, Setting, Unlocked by, From, Until, Ended early, Ended by, Minutes, Reason; the last 365 days).


## Alerts (`app/alerts.py`, `routers/alerts.py`, migration `0020`)
The in-dashboard Alerts tab: one row per thing that needs a person's eye. Reading needs `alerts.view`, changing `alerts.manage`. Staff see the alerts of devices in their scope; alerts about a line or firewall (no device) are for users with the "all" scope. Every change is audited (`alerts.ack`, `alerts.resolve`, `alerts.mute`, `alerts.rules`).

`Alert = {id, rule, rule_label, severity: "critical"|"warning"|"info", status: "open"|"acked"|"resolved", key, title, summary|null, device_id|null, device_name|null, room_id|null, branch_id|null, line_id|null, firewall_id|null, detail, first_at, last_at, count, acked_at|null, acked_by|null, ack_note|null, resolved_at|null, resolved_by|null, resolve_reason|null, muted_until|null}`. A repeat of the same `key` raises `count` and `last_at` instead of adding a row.

| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | `/alerts` | `status` (repeatable; default `open` + `acked`), `severity`, `rule`, `group` (a Rules group, e.g. `Orbit health`), `device_id`, `q`, `limit` (1-200, default 50), `offset` | `{total, items: Alert[]}`, worst severity first, then newest |
| GET | `/alerts/summary` | - | `{critical, warning, info, resolved_today, badge}` (open counts; `badge` = open critical + warning that are not muted) |
| GET | `/alerts/health` | - | `{total, rules: [{rule, label, count, severity|null, enabled}]}`: open + acked counts of every "Orbit health" rule in the user's scope, in the Rules order (the Overview card, request 117) |
| GET | `/alerts/rules` | - | `[{id, label, group, default_severity, severity, enabled}]` |
| PUT | `/alerts/rules` | `{rules: {<rule id>: {enabled?, severity?}}}` (super admin) | the rules as above; 422 for an unknown rule |
| GET | `/alerts/{id}` | - | `Alert`; 404 if missing or out of scope |
| POST | `/alerts/{id}/ack` | `{note?}` (max 500) | `Alert` |
| POST | `/alerts/{id}/resolve` | `{note?}` (max 500) | `Alert` |
| POST | `/alerts/{id}/mute` | `{hours}` (> 0, max 720) | `Alert` with `muted_until` |
| POST | `/alerts/bulk` | `{ids: number[] (1-500), action: "ack"|"resolve", note?}` | `{changed}` |

Rule `pc.remote_link` "Remote control broken" (warning, T7): an approved agent device whose `remote_link.broken` has lasted over an hour (when it started is kept in app setting `alerts.remote_link_since`); summary = its reason and fix; resolved by itself ("Remote control works again"; a retired or unapproved device: "The device was retired or is no longer approved"). When at least 20 % of the linked devices (and at least 10) are due at once: one critical alert "MeshCentral link down for N PCs" (key `remote_link:fleet`) instead of one per PC. The rule runs in its own savepoint.

**Orbit health** (request 117, `app/orbit_health.py`): the Rules group "Orbit health" holds `health.monitoring_missing`, `pc.remote_link` (label "Online but remote control broken"), `health.updater_silent`, `health.update_failed` and the agent rules `agent.update_paused`, `agent.update_pilot_off` (22 Oct 2026: the automatic run's pilot PCs that don't run the new version yet have all been off or silent for 6 hours; key `auto_pilot_off:<run id>`; the run's "why" names it too), `agent.service_stopped`, `agent.helper_ended`. All are warnings and resolve by themselves.
- `health.monitoring_missing` "{host} is online, monitoring agent missing": Zabbix reports the device `offline` while its own MeshCentral node is connected and MeshCentral's list is current (never on `unknown`, i.e. Zabbix unreachable), for 15 minutes in a row (first seen kept in app setting `alerts.monitoring_missing_since`). Skipped (alerts kept) when the sync has no provider. The same check runs in `fleet_live`, so every list returns such a device as `online` with `monitoring_missing: true` (`DeviceSummary.monitoring_missing`, default false), with no Zabbix values (CPU, users, internet unknown) and `last_seen_at` = MeshCentral's last sync. The dashboard shows "Online, monitoring agent missing", never Offline.
- `health.updater_silent`: an online device whose `agent_update_status.last_check_at` is over 1 hour old, counted from the later of that check-in and the device's last "back online" event (the updater runs every 15 minutes). No row: `health.updater_never` below.
- `health.updater_never` "PC Helper never checked in on {host}" (request 142, PRIYANSHU-IT): an approved, online Windows agent device (not RDP-only) with its own MeshCentral node connected (MeshCentral's list current) and **no** `agent_update_status` row, for over 1 hour since the later of its last "back online" event, `approved_at` and `created_at`. Key `updater_never:<id>`; detail `{version, online_since}`; its text offers Repair PC Helper.
- `health.doctor_backoff` "Orbit Doctor could not repair {checks} on {host}" (request 142): a check in `hardware.doctor.backoff` with `fails >= 4` (the 24-hour step). Key `doctor_backoff:<id>`; detail `{checks, last_run_at}`; resolves when the check leaves the back-off.
- **Autofix ladder** (`app/monitoring_autofix.py`, every 5 min; user "Orbit (autofix)"): `health.monitoring_missing` and `health.updater_silent` get step 1 "Restart Orbit services" (at most 2 per alert, 1 h apart; audit `agent.restart_services` with `step: "restart"`) and step 2 "Repair PC Helper" (1 h after the last restart, at most once per PC per 24 h; a control job `agent.repair_helper` made by "Orbit (autofix)", audit `agent.repair_helper` with `step: "repair"`); `health.updater_never` gets step 2 only. Never while an install runs or within 30 min after it; trading PCs after the market close; PCs whose remote control isn't connected are skipped. After the last step the alert stays; the alert's summary says what was already tried ("Orbit already restarted its Orbit services at …, then started Repair PC Helper at … Every automatic step was tried: it needs a person."). App settings `alerts.monitoring_autofix` (`{alert key: {restart: [iso], repair: [iso]}}`) and `alerts.autofix_repairs` (`{device id: iso}`).
- **Self-heal → Repair remote control** (`app/self_heal.py`): when 2 heals were offered at check-ins and the node still hasn't reconnected, the third offer also stores a "Repair remote control" request (`mesh_repair`, requested by "Orbit (autofix)"; trading PCs get it after the close as usual), at most once per PC per 24 h and never over an open request. Audit `remote_link.repair` (user "Orbit (autofix)"), event `self_heal`. App settings `self_heal.history`, `self_heal.auto_repair`.
- **Old MeshCentral nodes** (`app/mesh_cleanup.py`, at most once an hour after the autofix pass): a node a device was moved away from (audit `device.mesh_relink`, `device.identity_accept_mesh` or `device.identity_move` with `from_mesh_node_id`) more than 7 days ago, still listed by MeshCentral, offline, not connected since the move, linked to no device (retired ones included), while the device's current node is listed: first planned (audit `mesh.old_node_planned`, app setting `mesh.old_nodes_planned`), removed from MeshCentral 24 h later if it still matches (MeshCentral action `removedevices`; audit `mesh.old_node_removed`, or `mesh.old_node_remove_failed` with the error, tried again next pass); at most 20 per pass. User "Orbit (clean-up)".
- **USB hubs** (O79): `usb.peripheral` and `usb.offline_plug` raise nothing for hubs and composite parents (class `hub`, or a name with "hub", "USB Composite Device", "host controller"; never storage or phones; the Events tab keeps them). Once, the open alerts of such devices are closed with the reason "USB hubs are not reported any more" (app setting `alerts.usb_hub_cleanup`).
- `health.update_failed`: `agent_update_status.status` is `failed` (title says "rolled back" when the error does), `rejected` ("refused") or `started` with no report for over 1 hour ("stuck"); detail `{status, target_version, installed_version, reported_at}`.

## PC placement (`app/placement.py`, `routers/placement.py`, migration `0021`)
Finds PCs in the wrong room (their IP is in another room's IP range) and PCs used in the wrong role. Reading needs `placement.view`; actions and room IP ranges need `placement.manage`. Staff see the PCs in their scope; an action needs the PC in their manage scope (for "change room" the new room too); IP ranges need the room's whole branch. Every action is audited.

Statuses: `ok`, `possible_move`, `moved`, `role_misuse`, `unknown`, `snoozed`.

| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | `/placement/summary` | - | `{counts: {ok, possible_move, moved, role_misuse, unknown, snoozed}, total, last_checked_at|null, rooms_with_ranges, trading_rooms, server_rooms, as_of}` |
| GET | `/placement/devices` | `status` = `attention` (default: possible_move, moved, role_misuse) \| `ok` \| `possible_move` \| `moved` \| `role_misuse` \| `unknown` \| `snoozed` \| `all` | `{items: Row[], total, as_of}`; `Row = {device_id, hostname, user_name|null, alias, type, status, snoozed, assigned_room_id|null, assigned_room|null, seen_room_id|null, seen_room|null, confidence, since|null, last_checked_at|null, headline}` |
| POST | `/placement/evaluate` | - | the summary; "Check all now" |
| GET | `/devices/{id}/placement/chip` | - | `{device_id, status, snoozed, last_checked_at|null, headline}` (light, for the chip on the device page) |
| GET | `/devices/{id}/placement` | - | `Row` plus `{room_status, role_text|null, evidence[], role[], role_check_active, mismatch_streak, baseline_at|null, snooze_until|null, snooze_reason|null, snoozed_by|null, move_back_requested_at|null, move_back_requested_by|null, history[], can_manage}`; `evidence` / `role` items are `{signal, room_id|null, room|null, weight, against, text}`, `history` items `{id, at, kind, from_room|null, to_room|null, by_user, note|null}` |
| POST | `/devices/{id}/placement/evaluate` | - | the detail |
| POST | `/devices/{id}/placement/move-back` | `{note?}` | the detail (asks to move the PC back) |
| POST | `/devices/{id}/placement/change-room` | `{room_id, note?}` | the detail (accepts the new room) |
| POST | `/devices/{id}/placement/rebaseline` | `{note?}` | the detail (the current place becomes the normal one) |
| POST | `/devices/{id}/placement/snooze` | `{hours (0-720; 0 ends it), reason?}` | the detail |
| POST | `/devices/{id}/placement/keep-in-room` | `{on: bool, note?}` | the detail. Request 102, "Keep in this room": while on, the PC stays in its room whatever its IP and is never flagged as in the wrong room (`confidence` 0, the evidence is still listed; wrong-role checks still run); an open wrong-room alert closes at once. Needs `placement.manage` and the PC in the manage scope (409 `not_checked` for a PC placement does not check). Audit `placement.keep_in_room` `{on, room_id, note}`; history kinds `keep_in_room` / `keep_in_room_off`. `Row` and the chip carry `keep_in_room`; the detail also `keep_in_room_by`, `keep_in_room_at`. Columns `devices.keep_in_room` (default false), `keep_in_room_by`, `keep_in_room_at` (migration `0037`). |
| GET | `/placement/settings` | - | `{use_ip_ranges: bool}` (default true). Needs `placement.view`. |
| PATCH | `/placement/settings` | `{use_ip_ranges?: bool}` | `{use_ip_ranges}`. Request 101: super admin only, needs a step-up ("Confirm it's you"). Off: the room IP-range signal is dropped from every check, so it raises no wrong-room alert and moves nothing; the other signals keep working; open flagged alerts resolve at once. App setting `placement.use_ip_ranges`. Audit `placement.settings` `{use_ip_ranges: {from, to}}`. |
| GET | `/rooms/{id}/ip-ranges` | - | `{items: [{id, room_id, start_ip, end_ip, label, size, created_by, created_at}]}` |
| POST | `/rooms/{id}/ip-ranges` | `{start_ip, end_ip?, label?}` (`start_ip` may be a CIDR such as `192.168.5.0/26`, or one address) | `201` the range |
| DELETE | `/rooms/{id}/ip-ranges/{range_id}` | - | `204` |

## Live updates (`app/live_events.py`, `routers/live.py`, docs/live-updates.md)
Tiny "this changed" messages, never data: the browser refetches through the normal routes above (their permission checks stay the only way to read data). No migration, no new port.

| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | `/live/stream` | `last?` (the last message id this tab saw; an automatic reconnect sends `Last-Event-ID` instead) | `text/event-stream` (`Cache-Control: no-cache, no-transform`). Session cookie like every dashboard route (401 without; the sign-in is checked again every minute and the stream ends when it is no longer valid). Starts with `retry: 5000`, then `{"t":"hello"}`, or `{"t":"resync"}` when messages were sent since `last`. Frames `id: <n>` + `data: <Message>`; a comment `: hb` every 20 s. Ends after 30 minutes (the browser reconnects). 429 `too_many_streams` past 8 per user or 300 in all. |
| POST | `/agent/push` | `{device_key, kinds: ("usb"\|"sessions"\|"idle"\|"logons"\|"clipboard")[] (1-6), at?, usb?: <the orbit.usb JSON, {events: [...]}>, logons?: <orbit.logons entries, at most 100>, clipboard?: <the orbit.clipboard JSON, {records: [...]}>}`, or `{device_key, kinds: ["details"], details: {inventory: <orbit.inventory>, ips?: <orbit.ips>}}`; at most 64 KB; `Authorization: Orbit-Agent <update identity>` (as `/agent/policy`: never claimed here, failed checks counted apart) | `{stored}` (new USB events); a details push `{stored: 0, details: "created"\|"updated"\|"known"\|"waiting"}`. 401 no identity; 403 `agent_identity_mismatch` / `agent_identity_unknown`; 404 `unknown_device`; 409 (details) `identity_in_use`, `key_in_use` (another device has this key in another spelling) or `identity_conflict` (the sync would have touched another device or opened an identity claim); 413 `too_large`; 422 an unknown kind, a bad body, "details" with another kind, or an inventory that doesn't name exactly the device's (or the enrollment's) key; 429 past 20 per device per minute or 600 in all (`Retry-After`; details: 6 per device per hour, 120 per minute in all, failures in their own bucket, the outside entrance's in buckets of their own; new devices from the outside entrance: 5 per source address and 30 in all per hour, then one alert `device.pending_flood`). Only the USB kinds of `usb.events` are stored, deduplicated by `key` with the Zabbix item `orbit.usb`, and turned into alerts at once. "sessions" / "idle" only tell open dashboards to refresh. "logons": only `lock` / `unlock` are stored (Windows Orbit Live, Security 4800 / 4801, with `session_id` = the Windows session, kept in `logon_events.session_id`, migration 0034), by the orbit.logons code (`map_logons`, `store_logons`: the item's copy is stored once). "clipboard": the Linux copy records, stored like the Zabbix ones (`clipboard.store_pushed`: the device's `clipboard_log` level, dedupe by `key`). "details": the PC's orbit.inventory + orbit.ips right after its install (`app/agent_details.py`): applied by the Zabbix host sync itself (`sync_hosts` with a one-host stand-in), only while Orbit has no inventory for it (else `known`); only to the device the identity owns, or to the one new Pending device Orbit Setup enrolled for it (an identity another device has: 409); never through another device's Zabbix host or a `ZABBIX-<name>` placeholder (the sync drops that placeholder once the host's own inventory names the key). |
| GET | `/agent/live-settings` | `?device_key=`; `Authorization: Orbit-Agent <update identity>` | `{clipboard_log: "off"\|"metadata"\|"preview"}`: what the Linux copy recorder may record (restrictions' effective `clipboard_log`, else `metadata`). 401 / 403 / 404 as above; 429 past 10 per device per 10 minutes or 300 per minute in all. |

`Message`: `{"t":"device","id":<device id>,"what":["status"|"events"|"sessions"|"logons"|"idle"]}` (only for devices in the user's scope, with `devices.view` or `rdp.view`), `{"t":"devices"}` (more than 50 devices changed at once; same rights), `{"t":"alerts"}` (`alerts.view`), `{"t":"placement"}` (`placement.view`), `{"t":"sessions"}` (`rdp.view`), `{"t":"resync"}`, `{"t":"hello"}`.

## Outside door (`app/door.py`, `app/door_ca.py`, `app/door_tunnel.py`, `routers/door.py`, migration `0035`)
PCs on other networks through one forwarded port, each with its own certificate (docs/setup/outside-door-safety.md, docs/setup/outside-networks.md). The PC routes have no user session; Caddy's door site (port 8444) passes only them. `X-Orbit-Entrance: outside` and `X-Orbit-Door-Cert` are set by Caddy only (the office site removes them).

`DoorCert = {id, serial, fingerprint, hostname, device_id|null, key_type, state: "active"|"expired"|"revoked", issued_at, not_after, renew_from, revoked_at|null, revoked_by|null, revoked_reason|null, last_used_at|null, last_ip|null, uses}`.

| Method | Path | Body / query | Returns |
|---|---|---|---|
| POST | `/door/certificate` | `{device_key, csr}` (PEM or base64 PKCS#10, RSA 2048-4096 or EC P-256/P-384) + `Authorization: Orbit-Agent <update identity>`; no client certificate needed | `{state: "issued", certificate (PEM), serial, fingerprint, not_after, renew_from, scope: "full"\|"monitoring"}`. Signed when the device is approved (`full`) or pending, or (no device yet) it enrolled with an install code in the last 14 days with this identity (`monitoring`: Zabbix only until approval). 401 no identity; 403 `door_revoked` (Revoke, until "Allow again") / `door_not_allowed` / `agent_identity_mismatch` / `agent_identity_unknown` / `door_blocked`; 422 `bad_csr`; 429 past 10 per PC per 10 min or 120 in all; 503 `door_unavailable` (no CA). At most 3 active certificates per PC (older ones revoked "replaced"). Audited `door.certificate`. |
| WS | `/door/tunnel?to=web\|zabbix` | Caddy sends `X-Orbit-Door-Cert` (the client certificate's SHA-256) | Denial (HTTP) 403 `door_certificate_required` / `door_unknown_certificate` / `door_revoked` / `door_expired` / `door_waiting_for_approval` (web before approval) / `door_blocked`, 400 `bad_target`, 429. Else binary messages both ways to `door_web_target` (Caddy :8445, a PROXY v1 line with the PC's address and source port 0 first) or `door_zabbix_target`. Close 4403 when the certificate is revoked (at once on Revoke, or the tunnel's own re-check every 30 s), 4502 target unreachable. Retired / deleted PCs and PCs with another identity get their certificates revoked automatically (here and by the loop's sweep). |
| GET | `/door/guard` | the guard's counters as query (`v, port, up, open, accepted, refused, blocked, top`); only from 127.0.0.1 through the door | `text/plain`: `orbit-door-guard 1`, `now <unix>`, `limit <name> <n>` lines, `block <ip> <unix until>` lines, `end` |
| GET | `/door/status` | `firewalls.view` | `{ready, ca|null, ca_error, guard|null ({seen_at, running, version, up_seconds, open, accepted, refused, blocked_refused, listen}), tunnels_open, pcs_connected, certificates: {active, pcs, used_7d, revoked, expiring_30d}, refused_24h, addresses_24h, top_refused: [{ip, count, last_at, reasons: [{reason, label, count}]}], blocked: [{ip, until, level, duration_minutes, reason, times, first_blocked_at, last_blocked_at}], never_block, rules: {block_after, window_minutes, block_steps_minutes, cert_days, renew_days}, can_unblock, can_edit_never_block}` |
| GET | `/door/certificates` | `state` = `active` (default) \| `revoked` \| `all`; `firewalls.view` (devices outside the user's scope left out) | `DoorCert[]` |
| DELETE | `/door/blocks/{ip}` | `firewall.control` + confirm it's you | `204`; 404 when not blocked. Audited `door.unblock` |
| PUT | `/door/never-block` | `{addresses: string[]}` (addresses or CIDR ranges, max 100); super admin + confirm it's you | `{addresses}`; 422 for one that isn't. Audited `door.never_block` |
| GET | `/devices/{id}/door` | `devices.view`, device in scope | `{state: "none"\|"active"\|"expired"\|"revoked"\|"revoked_auto", blocked, blocked_at, blocked_by, blocked_reason, last_used_at, last_ip, tunnels_open, certificates: DoorCert[], can_revoke, can_allow}` |
| POST | `/devices/{id}/door/revoke` | `{reason?}` (max 200); `devices.manage` + manage scope (no step-up: it only takes access away) | the card; every certificate revoked, open tunnels closed at once, no new certificate until "Allow again". Audited `door.revoke` |
| POST | `/devices/{id}/door/allow` | super admin + confirm it's you | the card; 409 `not_revoked`. Audited `door.allow` |

Attempts: refused requests and failed handshakes are counted per address and reason (`door_attempts`, from the backend's own refusals and Caddy's door logs `tls.log` / `access.log`); 20 within 10 minutes block the address (15 min, 1 h, 6 h, 1 day, 7 days on repeats; `door_blocks`). Never counted: `door_ignore_nets` (the VM's NAT, Docker, loopback); never blocked: the never-block list. Alert rules: `door.refused` (daily summary, info), `door.blocked` (warning), `door.revoked_use` (critical).
