# Orbit API contract (v0.1)

This contract is shared by the backend (`backend/`) and the frontend (`frontend/`). Change it here first, then update both sides.

## Conventions
- **Base path:** `/api`. JSON keys use `snake_case`. Timestamps are ISO-8601 strings in UTC (`2026-09-25T04:12:00Z`). IDs are integers.
- **Auth:** a session cookie `orbit_session` (httpOnly, SameSite=Strict, Secure outside dev) that holds a signed JWT. The browser never reads it.
  - Every route except `POST /api/auth/login`, `GET /api/health` and the agent routes `/api/agent/*` needs a session. The agent routes use the PC's update identity instead (see "Agent updates").
- **Errors:** HTTP status plus `{"detail": "human readable message", "code": "machine_code"}`.
- **Lists:**
  - Paged lists return `{"items": [...], "total": 123}`.
  - Query params `limit` (default 100, max 500) and `offset`.
- **Freshness:** every live-data response carries `"as_of": "<timestamp>"`. The UI shows it and marks data stale after 3 minutes.
- **Permissions:** a missing permission gives `403` with code `forbidden`. When a staff user has a scope, out-of-scope objects are simply left out of lists, and `GET` by id returns `404`.
- **Temporary passwords:** while the user's `must_change_password` is true, every route except `GET /auth/me`, `POST /auth/logout` and `POST /auth/change-password` returns `403 {code:"password_change_required"}`.
- **Writes from browsers (CSRF):**
  - `POST`/`PATCH`/`PUT`/`DELETE` with an `Origin` header must come from the request's own host (for example `https://orbit:8443` or `https://<host-ip>:8443`) or from `ORBIT_ALLOWED_ORIGINS` / `ORBIT_CORS_ORIGINS`. Otherwise: `403 {code:"bad_origin"}`. A request without `Origin` is refused the same way when `Sec-Fetch-Site` is `cross-site` or `same-site`.
  - A request body must be JSON (`Content-Type: application/json`), otherwise `415 {code:"unsupported_media_type"}`.
- **Response headers on `/api`:** `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store` and a `Content-Security-Policy` of `default-src 'none'; frame-ancestors 'none'`. Unexpected server errors return `500 {code:"server_error"}` with no details.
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
                | "remote.view" | "remote.control" | "remote.screenshot" | "power.control"   // phase 2, group "Remote"
                | "scripts.run" | "software.install"                                         // phase 2, group "Scripts and software"
                | "firewall.control" | "audit.view"
```
`super_admin` implicitly has every permission, plus user management. At most **2** active super admins can exist.
- `remote.connect` was renamed `remote.control` (migration 0013 rewrites stored rights). For one release `remote.connect` is still accepted on input (`POST /users`, `PATCH /users/{id}`) and stored as `remote.control`; responses never contain it.
- Managing the script and software library is super admin only (not a right). Every control action also needs the device in the user's manage scope and a fresh step-up (see "Control actions").

## Auth
| Method | Path | Body | Returns |
|---|---|---|---|
| POST | `/auth/login` | `{username, password, totp_code?}` | `200 {user: User}` and sets the cookie. If 2FA is on and no code was sent: `401 {code:"totp_required"}`. Bad login: `401 {code:"invalid_credentials"}`. |
| POST | `/auth/logout` | – | `204` (also allowed while `must_change_password`) |
| GET | `/auth/me` | – | `User` (also allowed while `must_change_password`) |
| POST | `/auth/change-password` | `{current_password, new_password}` | `204`. Wrong current password: 400 `wrong_password`. Same as the current one: 400 `same_password`. Clears `must_change_password`. Other sessions are logged out; this browser gets a fresh cookie. |
| POST | `/auth/totp/setup` | – | `{secret, otpauth_uri}` (not active until verified). **Super admins only** (403 `forbidden` for staff; `/auth/totp/enable` too). 409 `totp_already_enabled` when 2FA is on (turn it off first). Disable works for anyone who has it on. |
| POST | `/auth/totp/enable` | `{code}` | `204` |
| POST | `/auth/totp/disable` | `{password}` | `204`. Wrong password: 400 `wrong_password`. |
| POST | `/auth/step-up` | `{password}` or `{totp_code}` (exactly one) | "Confirm it's you". `200 {expires_at}` and sets the cookie `orbit_stepup`. Wrong password: 400 `wrong_password`; wrong or reused code: 400 `invalid_totp`; `totp_code` without 2FA on: 400 `totp_not_enabled`; both or neither: 422. Audit `auth.step_up` / `auth.step_up_denied` (`{method, reason}`) / `auth.step_up_locked`. |
| GET | `/auth/step-up` | – | `{active: bool, expires_at\|null, methods: ("password"\|"totp")[]}` — `totp` only for a super admin with 2FA on. |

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
  pending_devices: int,
  unknown_devices: int,
  branches: [ { id, name, code, online, total } ],
  recent_events: Event[]   // latest 20
}
Event = { id, at, severity: "info"|"warning"|"critical", kind, title, device_id|null, line_id|null, firewall_id|null,
          outcome|null }   // what happened since, e.g. "approved" / "retired" on a "… waiting for approval" new_device event
                           // (the stored event is history and is not changed)
```
`device_id` of an event about an RDP-connected PC record that was merged into its agent device (`hardware.discovery.superseded_by`) is that agent device's id, when the user can see it (the stored event keeps the old id).
The live refresh (online/offline, RDP sessions, logons, lines) runs lazily from requests at most every `ORBIT_REFRESH_SECONDS` (30), and in zabbix mode also in the background at that interval, so events are recorded when nobody has the dashboard open. A `device_offline` event's `at` is when the device's data stopped (its last agent ping, else its last `last_seen_at`), not when Orbit noticed; it is never before the device's previous online/offline event. `device_online` is dated when Orbit sees the data again.
Event kinds: `device_offline`, `device_online`, `line_down`, `line_up`, `room_switch_suspect`, `new_device`, `firewall_health`, `duplicate_device` (critical: "Two agents claim to be <name>: <host A> and <host B>"), `mesh_link_changed` (warning: a new MeshCentral node id waits for an admin), `ip_changed` (info: a server / RDP server / shared PC got a new primary IP), `admin_account_changed` (warning, no device), and for trading lines `exchange_on_backup` (warning), `exchange_lost` (critical), `exchange_restored` (info). Trading-line events are critical/warning only inside the market hours of the segments carried, `info` outside them; a single-line group raises `line_down` / `line_up` with the same rule.

## Hierarchy
- `GET /tree` → `[Branch]`, where
  - `Branch = {id, name, code, is_head_office, rooms: Room[], online, total}`
  - `Room = {id, branch_id, name, code, online, total}`
- `POST /branches {name, code, is_head_office}` · `PATCH /branches/{id}` · `DELETE /branches/{id}[?with_empty_rooms=true]`
  - 409 `not_empty` if the branch has rooms. With `with_empty_rooms=true` its rooms are deleted too, but only when none of them holds a device (pending or approved); the 409 detail then names the rooms and counts.
- `POST /rooms {branch_id, name, code}` · `PATCH /rooms/{id} {name?, code?, branch_id?}` (a new `branch_id` moves the room and its devices; 409 `code_exists` if the code is taken there) · `DELETE /rooms/{id}` (409 `not_empty` while it holds devices)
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
  remote: { mesh_node_id|null, rdp_address|null },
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
  session_id, username, domain|null, state: session_state, logon_at|null, idle_seconds|null,
  client_name|null, client_ip|null,                                   // remote sessions (CLIENTNAME + address)
  client_device_id|null, client_branch_name|null, client_room_name|null,   // client PC matched like RDP sessions
  cpu_pct|null,                      // share of the whole machine (all cores), average over the last ~60 s
  mem_mb|null, mem_pct|null,         // working-set sum; mem_pct = share of users_totals.mem_total_mb
  process_count|null,
  disk_read_bps|null, disk_write_bps|null,   // bytes/s from the process I/O counters (file, disk and device I/O)
  gpu_pct|null,                      // busiest GPU engine used by the session; null without GPU counters
  connections|null,                  // established TCP connections of the user's programs: a network-activity
                                     // proxy, NOT bytes (Windows has no reliable per-user network counter)
  top_apps: [{ name, count, cpu_pct|null, mem_mb|null }]   // up to 8, busiest CPU first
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
| GET | `/devices/pending` | – | `{items: DeviceSummary[], total}` |
| POST | `/devices/{id}/approve` | `{room_id, type?, hostname?}` | `DeviceSummary`. Needs `devices.manage`. `hostname` renames it in Orbit (e.g. a printer the scan listed by its IP); the audit entry then has `hostname_from`. |
| GET | `/devices/ignored` | – | `{items: [{id, hostname, primary_ip\|null, guessed_kind\|null, ignored_at\|null, ignored_by\|null, last_seen_at\|null}], total}`: scan-found devices an admin ignored, newest first. Needs `devices.view`; scope-filtered (roomless, so only "all branches" users see them). |
| POST | `/devices/{id}/ignore` | – | The ignored row (as above). Only a pending scan-found device (409 `not_unknown` otherwise, 409 `not_pending` when it isn't pending). It becomes `state: "retired"` with `hardware.discovery.ignored`, leaves Pending, and the network scan never lists its IP again (only its `last_seen_at` moves). Audit `device.ignore`. Needs `devices.manage`. |
| POST | `/devices/{id}/restore` | – | `DeviceSummary`: an ignored device goes back to Pending (409 `not_ignored` otherwise). Audit `device.restore`. Needs `devices.manage`. |
| POST | `/devices/approve-bulk` | `{ids: int[], room_id? , use_naming_rule: bool, types?: {"<id>": device_type}}` | `{approved: int, skipped: [{id, reason}]}`. `types` sets the type of each approved device (the Pending page's type select, which starts on `type_guess`); ids not in it keep their type. Audit `device.approve_bulk` lists the types applied. |
| POST | `/devices` | `{hostname, type, ip, room_id, serial?, notes?, snmp?}` | Manual add (agentless: switch, printer…). `snmp` (type=switch only): `{version: "2c"\|"3", community?, security_name?, auth_protocol?: md5\|sha1\|sha224\|sha256\|sha384\|sha512, auth_passphrase?, priv_protocol?: des\|aes128\|aes192\|aes256, priv_passphrase?, port?: 161, vendor_template?}`. In zabbix mode a switch gets a Zabbix SNMP host (created, or linked by name) and `zabbix_host_id` is set; secrets go only to Zabbix (secret macros), never to Orbit's DB or audit log. Errors: 502 `zabbix_error` (nothing created), 409 `zabbix_host_linked`. |
| PATCH | `/devices/{id}` | `{hostname?, type?, room_id?, notes?, serves_branch_id?, serves_room_id?}` | `serves_*`: see "RDP server serves a branch". 403 on a server the user sees only through its served branch. |
| POST | `/devices/{id}/serves-rule` | `{dry_run: bool}` | Re-apply the placement rules to this server's RDP clients (last 30 days) that are pending or have no room → `{moves: [{id, hostname, from_label\|null, to_room_id, to_label, rule: "naming"\|"server"\|"general", multi_branch}], stay_pending: [{id, hostname, reason, multi_branch}], applied}`. 409 `not_serving` if the server serves no branch. Needs `devices.manage`, manage rights on the server and the served branch fully in scope. A target room outside the scope → listed in `stay_pending`. Audit `device.serves_rule` (not on dry runs). |
| DELETE | `/devices/{id}` | – | Retire (soft delete, history kept) |
| POST | `/devices/{id}/identity` | `{action: "keep"\|"move"\|"accept_mesh", claim_id?}` | `DeviceDetail`. An admin's decision on an identity alert. `keep` = ignore that claim for good (no more events); `move` = link the device to the other Zabbix host (a real rename or reinstall: takes its IPs, agent version and MeshCentral node id; the old host is then ignored); `accept_mesh` = use the claimed MeshCentral node id. Needs `devices.manage`, the device in the manage scope (404 / 403) and a step-up. 409 `no_identity_claim` when no open claim fits the action; 422 when several fit and `claim_id` is missing. Audit `device.identity_keep` / `device.identity_move` / `device.identity_accept_mesh` with the claim's facts and the old values. |

### Device identity (security review D1)
The Zabbix sync (`providers/zabbix.py` `sync_hosts`, `app/device_identity.py`) matches agents by `device_key`:
- A second Zabbix host that reports the key of a device already linked to another host is **never linked automatically** when the device is approved or retired: nothing is copied from it; its facts are kept as an `IdentityClaim` and ONE `duplicate_device` event is raised per device and host (not on every sync). A pending device follows the new host only when its old host has been silent for 30+ minutes (or is gone from Zabbix): a reinstall.
- `mesh_node_id` is set automatically only while it is empty. A different value (from any host) is kept as a `mesh_node` claim with one `mesh_link_changed` event; it is not used until an admin accepts it.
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
  issues: [SecurityIssue + { device_id, hostname, branch_name|null, room_name|null }]   // most severe first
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
  client_device_id|null, client_branch_name|null, client_room_name|null,
  logon_at, idle_seconds|null, ended_at|null,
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
  logon_type|null,                   // Windows logon type: 2, 7, 10, 11 (null for logoff via 4647, lock, unlock)
  logon_type_label|null,             // "Console" (2), "Unlock" (7), "Remote Desktop" (10), "Cached" (11), else "Type N";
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
  market_hours: {start: "HH:MM", end: "HH:MM", days: int[]}|null,   // IST, 0 = Monday; effective value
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
- **Market hours:** IST, Monday–Friday by default: NSE/BSE 09:00–15:30, MCX 09:00–23:30, NCDEX 09:00–17:00; a line carrying several segments uses the union (earliest open, latest close). Exchange holidays are not known (a weekday holiday counts as open).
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
  snmp_saved: bool, api_saved: bool   // only whether they are saved; the values are never returned
}
```
- `GET /firewalls` → `{items: Firewall[], as_of}`
- `GET /firewalls/{id}` → `Firewall`
- `POST /firewalls {name, brand, mgmt_ip, branch_id, snmp: {...}, api_token?, api_username?, api_port?, api_cert_sha256?}` → the secrets are stored encrypted and never returned
  - Read-only API login (optional in Phase 1): FortiGate: `api_token` = REST API key. Sophos: `api_username` + `api_token` = the API admin's password. `api_port` only when the admin HTTPS port isn't the default (FortiGate 443, Sophos 4444). `api_cert_sha256` pins a self-signed HTTPS certificate (64 hex characters, colons allowed; 422 otherwise). All four are stored together in one encrypted value; the audit log only records `api_token_set`, `api_username_set`, `api_cert_pinned`.
  - `PATCH` merges the `api_*` fields into the saved login (e.g. only `api_cert_sha256`); `api_token: null` or `""` deletes the whole login.
  - `PATCH` merges `snmp` the same way: keys that are empty or missing keep their saved values (so the edit form can say "leave empty to keep"); `snmp: null` or `{}` deletes the saved SNMP settings. With a changed `mgmt_ip` nothing is merged.
  - The dashboard uses the SNMPv3 keys of switches: `{version: "3", security_name, auth_protocol, auth_passphrase, priv_protocol, priv_passphrase}`.
  - `mgmt_ip` can't be a loopback, link-local (169.254.x.x), multicast, unspecified or reserved address (422).
  - Changing `mgmt_ip` without sending new `snmp` / `api_token` in the same `PATCH` deletes the saved ones (the API login with its username, port and pin), so saved credentials are only ever sent to the address they were entered for. The audit entry then has `saved_credentials_cleared: true`.
- `POST /firewalls/{id}/test` → `{snmp_ok, api_ok, message, firmware|null, model|null}`
  - `snmp_ok`: the Zabbix host's SNMP interface is available. The host is the one saved on the firewall, else the Zabbix host whose SNMP interface IP is `mgmt_ip`, else the one whose host name is the firewall's name.
  - `api_ok`: the saved login worked (FortiOS: `GET /api/v2/monitor/system/status`; SFOS: XML API `<Login>`), 5 s timeout, TLS verified or pinned. `firmware`/`model` come from the API; `firmware` (and `model` when empty) is saved on the firewall.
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
- `POST /networks` · `PATCH /networks/{id}` · `DELETE /networks/{id}`. Writes need `devices.manage`. `purpose` is optional on create: `"unknown"` for `source: "agent"` (the admin sets it), else `"office"`. Existing networks got `"office"` in migration 0009. Audit `network.update` adds `purpose_from` when the purpose changes.
  - `DELETE`: 409 `network_from_firewall` for `source: "firewall"` (what the firewall reports), 409 `network_in_use` while an approved device (any branch) has an address in it; the `detail` says why in plain words.
- **Networks from agents** (`backend/app/agent_networks.py`, after every Zabbix host sync and once after the demo seed): each IPv4 subnet (`ip` + `prefix` of `orbit.ips`) of a non-retired agent device gets a row with `source: "agent"`, `purpose: "unknown"`, `name: null`, `vlan: null`, `gateway` = the gateway most devices report inside it, `branch_id` = the branch of its devices when all of them (with a room) are in one branch, else null.
  - Skipped: loopback, link-local / APIPA (169.254.x.x), multicast, reserved, public and CGNAT (100.64/10) addresses, prefixes outside /8–/30, IPv6, and VPN / virtual adapters (interface name or `description`: VPN, TAP, TUN, WireGuard, OpenVPN, Forti*, Sophos, AnyConnect, GlobalProtect, ZeroTier, Tailscale, Hamachi, PPP, WAN Miniport, host-only, Hyper-V "Default Switch", WSL, VMware vmnet, Npcap, Bluetooth).
  - A subnet inside a known network of the same size or larger is not added (an admin's `10.0.0.0/8` is never split into "Not set" rows).
  - Existing rows are never overwritten (name, purpose, branch, VLAN are the admin's): the sync only fills an empty `gateway`, and an empty `branch_id` of an agent row that was never edited (`network.update` audit).
  - `orbit.ips` entries now keep the adapter `description` (in `DeviceDetail.ips[]` it is an extra field).
- **Purpose and "LAN only":** a device's `internet_expected` is false when it has an IP in a `trading` network and every other IP is in a `trading` or `management` network (management NICs are neutral). An IP maps to its most specific network; IPv6 addresses outside any known network and link-local addresses are ignored. With no networks at all, internet is expected everywhere. `trading` = exchange/trading LAN (no internet on purpose); `internet`, `office`, `branch` and `unknown` expect internet.

## Discovery (network scan for devices without the agent)
```
DiscoveryRun = { id, trigger: "schedule"|"manual", started_at, finished_at|null, duration_seconds|null,
                 targets: string[], hosts_probed, found, new, known, retired, errors: string[] }
DiscoveryStatus = { enabled, running, interval_minutes, sources: ("probe"|"zabbix")[], next_run_at|null,
                    current_run: {id, trigger, started_at}|null, last_run: DiscoveryRun|null }
```
- `GET /discovery/status` → `DiscoveryStatus` (needs `devices.view`). Status lives in memory, so `last_run` is null after a restart until the next run.
- `POST /discovery/run` → 202 `{run_id, started: bool}` (needs `devices.manage` and the "all branches" scope, else 403 `forbidden`; audited as `discovery.run`).
  - Networks from the Networks page are scanned only when they are private ranges. Public ranges are scanned only if listed in `ORBIT_DISCOVERY_SUBNETS`.
  - `started: false` means a run was already going; `run_id` is that run. Runs never overlap.
  - 409 `discovery_disabled` when `ORBIT_DISCOVERY_ENABLED=false` (the default).
- Finds land in `/devices/pending` as `type: "unknown"`, `state: "pending"`, `discovered_by: "scan"`, key `SCAN-<ip>`, with `guessed_kind`, `open_ports` and `last_seen_at`. A `new_device` event is raised the first time an IP appears.
- An IP that belongs to a known device only updates that device's `last_seen_at`.
- Pending unknown devices not seen for 7 days are retired automatically (and come back as new if seen again). One removed by an admin (`DELETE /devices/{id}`) stays hidden. One **ignored** on the Pending page (`POST /devices/{id}/ignore`) stays hidden by its IP, whatever its key; the scan only updates its `last_seen_at` until it is restored.

## Audit
- `GET /audit?user_id=&action=&from=&to=&limit=&offset=` → `{items: [{id, at, user_id, username, action, target_type|null, target_id|null, target_name|null, detail: object, ip}], total}` (needs `audit.view`). `target_name` = the target's name now: a staff account's username, a device's host name, or for a bulk approval (`target_id` null) the approved devices ("A, B, C and 2 more"); null when unknown or deleted. `action` matches any part of the key (`login` finds `auth.login` and `auth.login_failed`).
- Every write (POST/PATCH/DELETE), every login (success or fail) and every logout is audited.

## Agent updates
Signed, staged updates of the Orbit agent (operator guide: `docs/setup/07-agent-updates.md`). Packages are built and signed on the host PC and registered with `python -m app.agent_update_cli register <folder>` inside the backend container. **There is no upload endpoint.** Files live in `ORBIT_AGENT_PACKAGES_DIR/<version>/` (`orbit-agent-<v>.zip`, `manifest.json`, `manifest.sig`, optional `rollback.json` + `rollback.sig`).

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
| GET | `/agent/update-check` | `?device_key=&version=x.y.z` | `UpdateCheck` (below). Unknown device key: `{update:false, reason:"unknown_device"}` and nothing is stored. |
| POST | `/agent/report` | `{device_key, version, target_version?, status: "started"\|"updated"\|"failed"\|"rejected", error?}` | `204`. `version` = installed now. `updated` also sets the device's `agent_version`. 404 `unknown_device`. |
| GET | `/agent/files/{version}/{name}` | – | The file, only for registered versions and only `manifest.json`, `manifest.sig`, `rollback.json`, `rollback.sig`, `orbit-agent-<v>.zip`; else 404. |

```
UpdateCheck = {
  update: bool,
  reason: null | "no_rollout" | "paused" | "up_to_date" | "newer_installed" | "rollback_not_signed" | "package_missing" | "unknown_device",
  version: "x.y.z"|null,            // the target version of the rollout that governs this device
  kind: "upgrade"|"rollback"|null,
  manifest_url, signature_url, package_url,            // relative: /api/agent/files/<v>/...
  rollback_url|null, rollback_signature_url|null,      // only for kind "rollback"
  check_after_seconds: 900
}
```
- **Which rollout governs a device:** rollouts are checked newest first; the first that matches wins, even when paused (the device then waits). `devices` targets match by id (always 100 %); `branches` by the device's room's branch; `rooms` by room; `all` = every non-retired agent device (`pc`, `server`, `rdp_server`, `rdp_client` with `discovered_by: "agent"`). A share below 100 % takes the devices whose stable bucket `SHA-256("<rollout id>:<device_key>") mod 100` is below it, so widening only adds devices.
- **Offer:** target > installed → `upgrade`. Target < installed → only for a `rollback` rollout with a valid (unexpired) signed rollback authorization, else `newer_installed` / `rollback_not_signed`. Files missing on disk → `package_missing` (always the case for demo versions).
- The device key matches `devices.device_key` exactly, or after removing characters outside `[A-Za-z0-9._:-]` (the installer's HostMetadata spelling).

### Admin routes (super admin only; staff get `403 forbidden`; every write is audited)
Everything that sends code to PCs needs a step-up (`403 step_up_required`, see Auth): creating a rollout or rollback, resuming one, widening its share (a higher `percent`) and resetting a PC's update identity. Pausing and narrowing never ask. Staff always get `forbidden` first, never the password prompt.
| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/agent-updates` | – | `AgentUpdatesPage` |
| POST | `/agent-updates/rollouts` | `{version, kind: "update"\|"rollback", target: "devices"\|"branches"\|"rooms"\|"all", target_ids: int[], percent: 1..100}` | `201 AgentRollout`. 404 unknown version; 422 empty or unknown targets (devices must be agent devices); 409 `rollback_not_signed` for a rollback without a valid authorization. Audit `agent_update.rollout` / `agent_update.rollback` (target `agent_rollout`). |
| POST | `/agent-updates/rollouts/{id}/pause` · `/resume` | – | `AgentRollout`. Audit `agent_update.pause` / `agent_update.resume`. |
| PATCH | `/agent-updates/rollouts/{id}` | `{percent: 1..100}` | `AgentRollout`. 422 for a `devices` rollout. Audit `agent_update.percent` (with `from_percent`). |
| POST | `/agent-updates/devices/{device_id}/reset-identity` | – | `204`. The next identity is trusted. Audit `agent_update.reset_identity`. |

```
AgentUpdatesPage = { as_of, latest_version|null, versions: AgentVersion[], rollouts: AgentRollout[] (newest first),
                     devices: AgentDevice[], totals: {devices, updated, pending, failed, not_checking_in, no_rollout,
                     no_agent_version} }
AgentVersion = { id, version, built_at|null, published_at, published_by, notes, file_count, package_size, package_sha256,
                 key_id, min_installer_version, source_commit|null, demo: bool, files_present: bool,
                 rollback_available: bool, rollback_expires_at|null, devices_on: int }
AgentRollout = { id, version, kind, target, target_ids, target_labels: string[], percent, paused, created_at, created_by,
                 updated_at, devices_governed, devices_updated, devices_failed }
AgentDevice  = { device_id, hostname, type, branch_id|null, branch_name|null, room_id|null, room_name|null,
                 current_version|null, target_version|null,
                 state: "identity_mismatch"|"rejected"|"failed"|"updating"|"pending"|"paused"|"updated"|"no_rollout"|"not_checking_in",
                 error|null, rollout_id|null, last_check_at|null, last_report_at|null }
```
- `current_version` = what the PC's updater last reported, else the inventory's `agent_version`. `totals.pending` counts pending + updating + paused; `totals.failed` counts failed + rejected + identity_mismatch.
- A device that never reported an Orbit agent version and whose updater never checked in (e.g. a Linux host from Zabbix approved by mistake) is not in `devices` and not in the other totals; `totals.no_agent_version` counts them. Room target labels read "Branch → Room".
- The page shows "Not checking in" with a reason: agents below 0.2.0 have no updater ("Agent 0.1.0 has no updater — reinstall with the current installer").
- Demo mode seeds versions 0.1.0 (with a rollback authorization) and 0.2.0 (both `demo: true`, no files), a rollout of 0.2.0 to three test PCs and status rows.

## Agent installer ("Install agent" on PCs without the agent)
The installer zip `Orbit-Agent-Installer-<x.y.z>.zip` (built by `infra/tools/New-OrbitInstallerZip.ps1`, copied into the VM with `-Upload`, newest 3 kept) lives in `ORBIT_AGENT_INSTALLER_DIR` (VM: `/opt/orbit/agent-installer`, mounted read-only). The backend only reads it; the newest version (by version number) is offered. Other files, folders and zips over 200 MB are ignored. **There is no upload endpoint.** Errors never show folder or file paths.

| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | `/agent-installer` | – | `{available, version\|null, filename\|null, size_bytes\|null, sha256\|null, built_at\|null, reason\|null}`. No folder or no zip: `available: false` + a plain `reason` naming `New-OrbitInstallerZip.ps1 -Upload`. Needs `devices.manage`. |
| GET | `/agent-installer/download` | `?device_id=` (optional, audit only) | The zip (`application/zip`, attachment, `Cache-Control: no-store`). Session + `devices.manage`; 404 `no_installer`; 404 for a device the user can't see. Audit `agent.installer_download` (`via: "dashboard"`). |
| POST | `/agent-installer/link` | `{device_id?}` | `{url, expires_at, version, filename}`: `url` is relative (`/api/agent-installer/download?token=…`), valid 1 hour. Needs `devices.manage`. 404 `no_installer`. Audit `agent.installer_link` (`link_id`, `expires_at`). |
| GET | `/agent-installer/download` | `?token=` | The zip, **without a session** (a browser on the PC itself). The token is signed with its own key (derived from `ORBIT_SECRET_KEY`, audience `orbit:agent-installer`), bound to one zip version and to the user who made it. 403 `link_expired` / `link_invalid` (tampered, another purpose, a session cookie) / `link_revoked` (maker disabled or lost `devices.manage`), plain messages; 404 `no_installer` when that version is gone. Audit `agent.installer_download` (`via: "link"`, `link_id`, as the maker). |

- Rate limits (in memory, never per IP because of the VirtualBox NAT): 10 downloads per link per hour, 30 downloads + links per user per 10 min, 120 installer downloads in total per 10 min → `429 too_many_requests` with `Retry-After`.
- The dashboard builds the link for the PC's own LAN: `https://192.168.72.67:<port>` for a 192.168.72.x PC, else `https://192.168.5.67:<port>` (the PC has no `orbit` hosts entry before the install).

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
- **Pending and unknown devices:** `/devices/pending` also lists scan-found `unknown` devices. Overview `pending_devices` counts only agent devices; `unknown_devices` counts the rest.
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
