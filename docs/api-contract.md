# Orbit API contract (v0.1)

This contract is shared by the backend (`backend/`) and the frontend (`frontend/`). Change it here first, then update both sides.

## Conventions
- **Base path:** `/api`. JSON keys use `snake_case`. Timestamps are ISO-8601 strings in UTC (`2026-09-25T04:12:00Z`). IDs are integers.
- **Auth:** a session cookie `orbit_session` (httpOnly, SameSite=Strict, Secure outside dev) that holds a signed JWT. The browser never reads it.
  - Every route except `POST /api/auth/login` and `GET /api/health` needs a session.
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
device_type     = "pc" | "server" | "rdp_server" | "rdp_client" | "firewall" | "switch" | "printer" | "other" | "unknown"
device_state    = "pending" | "approved" | "retired"
online_state    = "online" | "offline" | "unknown"
internet_state  = "internet_ok" | "lan_only" | "offline" | "unknown"
health          = "ok" | "warning" | "critical" | "unknown"
session_state   = "active" | "idle" | "disconnected"
line_kind       = "leased" | "broadband"
line_state      = "up" | "degraded" | "down" | "unknown"
firewall_brand  = "fortigate" | "sophos"
role            = "super_admin" | "staff"
permission      = "devices.view" | "devices.manage" | "rdp.view" | "lines.view" | "firewalls.view"
                | "networks.view" | "remote.connect" | "remote.screenshot" | "power.control"
                | "firewall.control" | "audit.view"
```
`super_admin` implicitly has every permission, plus user management. At most **2** active super admins can exist.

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

- **Lockout:** 5 failures for the same username and IP within 5 minutes lock it for 5 minutes (`429 too_many_attempts` with `Retry-After`). Wrong passwords on `change-password`, `totp/disable` and `users/{id}/reset-password` (the admin's own password) count towards the same lock.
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

## Overview
`GET /overview` →
```
{
  as_of,
  systems:      { total, online, offline },          // pcs + servers + rdp_servers + rdp_clients (approved);
                                                     // agentless RDP clients without a session are neither online nor offline
  rdp_servers:  { total, online, offline, sessions_active, sessions_idle, sessions_disconnected },
  internet:     { internet_ok, lan_only, offline, unknown },
  lines:        { total, up, degraded, down },
  firewalls:    { total, ok, warning, critical, unknown },
  pending_devices: int,
  unknown_devices: int,
  branches: [ { id, name, code, online, total } ],
  recent_events: Event[]   // latest 20
}
Event = { id, at, severity: "info"|"warning"|"critical", kind, title, device_id|null, line_id|null, firewall_id|null }
```
Event kinds: `device_offline`, `device_online`, `line_down`, `line_up`, `room_switch_suspect`, `new_device`, `firewall_health`.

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

```
DeviceSummary = {
  id, hostname, serial, type, state, online, internet, health,
  branch_id|null, room_id|null, branch_name|null, room_name|null,
  primary_ip|null, os_name|null, logged_in_user|null,
  uptime_seconds|null, last_seen_at|null, last_input_at|null,
  rx_bps|null, tx_bps|null,          // current network usage
  sessions_count|null,               // rdp_server only
  users_count|null,                  // logged-in user sessions now (agent item orbit.users); null = unknown / no agent data
  guessed_kind|null,                 // scan-found devices only: printer|windows|camera|network_device|linux|web_device|unknown
  discovered_by,                     // "agent" | "scan" | "manual" | "rdp" ("rdp" = agentless PC seen only as an RDP client)
  serves_branch_id|null, serves_branch_name|null,   // server/rdp_server: the branch whose PCs use it
  serves_room_id|null, serves_room_name|null,       // …and the default room for its new RDP clients
  rdp_multi_branch: bool,            // RDP client that uses servers of two or more branches
  placement_note|null                // why the placement rule left an RDP client where it is
}

DeviceDetail = DeviceSummary + {
  hardware: { manufacturer, model, cpu, cpu_cores, ram_gb, disks: [{name, size_gb, free_gb, media}], bios_serial },
  os: { name, version, build, install_date|null, last_boot_at|null },
  ips: [{ interface, ip, prefix, mac, gateway|null, dhcp: bool }],
  open_ports: [{ proto: "tcp"|"udp", port, address, process }],
  software: [{ name, version, publisher, installed_on|null }],
  security: { antivirus: {name, enabled, up_to_date}|null, windows_update: {pending_count, last_installed_at|null}|null },
  risky_ports: RiskyPort[],          // open_ports entries that match a risk rule (see Security)
  security_issues: SecurityIssue[],  // most severe first
  sessions: RdpSession[],            // rdp_server: its sessions; rdp_client: sessions it opened
  session_history: RdpSession[],     // latest 20 ended sessions this PC opened (empty for rdp_server)
  users: DeviceUser[],               // everyone logged in on this machine now, busiest CPU first (see below)
  users_totals: UsersTotals|null,    // null = no fresh orbit.users data (no agent, offline, older agent)
  last_logons: LogonEvent[],         // latest 10 logon events of this device (see Login history)
  remote: { mesh_node_id|null, rdp_address|null },
  zabbix_host_id|null, agent_version|null, notes|null,
  switch: Switch|null,               // type=switch with port data, else null
  connected_switch_port: { switch_id, switch_name, port_name }|null,  // the managed switch port this device's MAC is on
  view_only: bool                    // true when the user sees this server only because it serves one of their branches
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
UsersTotals = { cpu_count|null, mem_total_mb|null, gpu_available: bool|null, collected_at|null }
```
- `users` / `users_totals` / `users_count` come from the agent item `orbit.users` (every Windows machine, every 60 s; see `docs/zabbix-items.md`). Values older than 3 minutes count as no data (`users: []`, `users_totals: null`, `users_count: null`). `users: []` with `users_totals` set means no one is logged in.
- Only `pc`, `server`, `rdp_server` and `rdp_client` devices with the agent have them; agentless (`discovered_by: "rdp"`) PCs, switches, printers etc. always get `[]` / `null`.
- On an `rdp_server` the RDP session list (`sessions`, `/rdp/sessions`) is built from the same data, so both views agree. The client PC is taken from the open RDP session; elsewhere it is matched by host name.
- Ports come from the provider (demo data, or Zabbix SNMP: see `infra/zabbix/README.md` "Managed switches"); MACs are matched against every device's `ips[].mac`.
- `connected_switch_port` is null when the switch isn't visible in the user's scope, the port is an uplink, or the device's MAC isn't on any managed switch.

| Method | Path | Body | Notes |
|---|---|---|---|
| GET | `/devices/{id}` | – | `DeviceDetail` |
| GET | `/devices/{id}/metrics?metric=cpu\|ram\|rx\|tx\|latency&range=1h\|24h\|7d` | – | `{metric, unit, points: [[ts, value]]}` |
| GET | `/devices/pending` | – | `{items: DeviceSummary[], total}` |
| POST | `/devices/{id}/approve` | `{room_id, type?}` | `DeviceSummary`. Needs `devices.manage`. |
| POST | `/devices/approve-bulk` | `{ids: int[], room_id? , use_naming_rule: bool}` | `{approved: int, skipped: [{id, reason}]}` |
| POST | `/devices` | `{hostname, type, ip, room_id, serial?, notes?, snmp?}` | Manual add (agentless: switch, printer…). `snmp` (type=switch only): `{version: "2c"\|"3", community?, security_name?, auth_protocol?: md5\|sha1\|sha224\|sha256\|sha384\|sha512, auth_passphrase?, priv_protocol?: des\|aes128\|aes192\|aes256, priv_passphrase?, port?: 161, vendor_template?}`. In zabbix mode a switch gets a Zabbix SNMP host (created, or linked by name) and `zabbix_host_id` is set; secrets go only to Zabbix (secret macros), never to Orbit's DB or audit log. Errors: 502 `zabbix_error` (nothing created), 409 `zabbix_host_linked`. |
| PATCH | `/devices/{id}` | `{hostname?, type?, room_id?, notes?, serves_branch_id?, serves_room_id?}` | `serves_*`: see "RDP server serves a branch". 403 on a server the user sees only through its served branch. |
| POST | `/devices/{id}/serves-rule` | `{dry_run: bool}` | Re-apply the placement rules to this server's RDP clients (last 30 days) that are pending or have no room → `{moves: [{id, hostname, from_label\|null, to_room_id, to_label, rule: "naming"\|"server"\|"general", multi_branch}], stay_pending: [{id, hostname, reason, multi_branch}], applied}`. 409 `not_serving` if the server serves no branch. Needs `devices.manage`, manage rights on the server and the served branch fully in scope. A target room outside the scope → listed in `stay_pending`. Audit `device.serves_rule` (not on dry runs). |
| DELETE | `/devices/{id}` | – | Retire (soft delete, history kept) |

Naming rule: `^(?<branch>[A-Z0-9]+)-(?<room>[A-Z0-9]+)-` maps to branch code and room code, e.g. `BR1-R2-PC05`, `HO-R3-PC12`.

### Agentless RDP-connected PCs (`discovered_by: "rdp"`)
PCs without the Orbit agent that connect to an RDP server are created from the session data (CLIENTNAME + client IP) during the live refresh. No agent is needed on them.
- Matching a session's client to a device: hostname (case-insensitive; also the first 15 characters, since CLIENTNAME is a NetBIOS name) → the client's own earlier record (key `RDP-<NAME>`) → IP. IP matching only targets agent/manual devices seen in the last 24 h, only private IPs, and never an IP used by several client names in the same refresh (NAT). A session with no client name (console) is not linked.
- A new client becomes `type: "rdp_client"`, `discovered_by: "rdp"`, `serial`/key `RDP-<NAME>`, `primary_ip` = last client IP, `ips` = one `"RDP client"` entry, empty hardware/software/ports/security.
  - Placement follows "RDP server serves a branch" below: naming rule → server rule → `state: "pending"`, `notes: "Seen as an RDP client"`.
  - One `new_device` event per new client (with `room_id` when placed; "(via <server>)" when the server rule placed it). Earlier sessions from the same client name with no device link are linked to it.
- Every active/idle session updates `last_seen_at` and `primary_ip`.
- `online` = `"online"` while the PC has an active or idle session, else `"unknown"` (never `"offline"`, so it never raises offline events). `internet` and `health` are `"unknown"`. `logged_in_user` and `last_input_at` come from the session.
- They are left out of `/security` and of the "room switch down?" check. They count in Overview `systems.total` (and in `online` while in a session).
- Merge: when a device with the same hostname (agent or manual) exists, it wins. Session links move to it and the RDP-only record is retired automatically (`hardware.discovery.superseded_by`). An RDP-only record retired by an admin stays hidden: its sessions are not linked and it is not recreated.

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

## Security
Computed from the cached inventory (`open_ports`, `security`, `hardware.disks`), so it works the same in demo and Zabbix mode. The rule table is in `backend/app/risk.py`.
```
risk_severity = "critical" | "warning" | "info"
RiskyPort     = { proto, port, address, process, name, severity: risk_severity, reason, fix }
SecurityIssue = { kind, severity: risk_severity, title, detail, port|null }   // port only for kind risky_port
```
- Issue kinds:
  - `antivirus_off` (critical), `antivirus_outdated` (warning, only when antivirus is on)
  - `updates_pending`: warning when `pending_count > 0`; critical when `pending_count >= 10` or the last install was more than 30 days ago
  - `risky_port`: one per port and service; severity from the rule table
  - `disk_low`: warning below 15% free, critical below 5% free
- Port rules depend on the device type (`server`/`rdp_server` expect RDP, SMB and databases) and ignore ports that listen only on loopback (127.0.0.0/8, ::1). AnyDesk, TeamViewer and VNC are also matched by program name.

`GET /security` (needs `devices.view`, scope-filtered like `/devices`; approved `pc`, `server`, `rdp_server`, `rdp_client` only, without agentless `discovered_by: "rdp"` PCs) →
```
{
  as_of,
  totals:    { devices, with_issues, critical, warning },   // with_issues = devices with a warning or critical issue;
                                                            // critical/warning = devices by their worst issue
  antivirus: { ok, off, outdated, unknown },
  updates:   { up_to_date, pending, unknown },
  risky_ports: [{ port, proto, name, severity, device_count }],   // one row per port + service, worst severity first
  issues: [SecurityIssue + { device_id, hostname, branch_name|null, room_name|null }]   // most severe first
}
```

## RDP
```
RdpSession = {
  id, server_id, server_name, session_id, username, state,
  client_name|null, client_ip|null,
  client_device_id|null, client_branch_name|null, client_room_name|null,
  logon_at, idle_seconds|null, ended_at|null,
  processes: [{ name, title|null, cpu_pct|null, mem_mb|null }]
}
```
- `GET /rdp/sessions?server_id=&branch_id=&q=` → `{items: RdpSession[], total, as_of}` (live only)
- `GET /rdp/history?server_id=&username=&client_name=&from=&to=&limit=&offset=` → `{items: RdpSession[], total}` (ended sessions)
- `GET /rdp/servers` → `{items: [DeviceSummary + {sessions_active, sessions_idle, sessions_disconnected, cpu_pct, ram_pct, user_loads, mem_total_mb|null}], as_of}`
  - `user_loads: [{ session_id, username, state, cpu_pct|null, mem_mb|null, mem_pct|null }]`: each user's slice of the server's CPU and RAM, busiest CPU first (for the stacked bars). Empty when the server is offline or has no fresh `orbit.users` data. The rest of `cpu_pct` / `ram_pct` is the system and services.

## Login history
Who logged in on which PC and when (req 24). Source: the agent item `orbit.logons` (Windows Security log).
```
logon_event = "logon" | "logoff" | "failed" | "lock" | "unlock"
LogonEvent = {
  id, at, event: logon_event, username, domain|null,
  logon_type|null,                   // Windows logon type: 2, 7, 10, 11 (null for logoff via 4647, lock, unlock)
  logon_type_label|null,             // "Console" (2), "Unlock" (7), "Remote Desktop" (10), "Cached" (11), else "Type N"
  source_ip|null, source_host|null,  // Remote Desktop: the client PC's IP and name
  device_id, hostname, branch_name|null, room_name|null   // the PC/server where the event happened
}
```
- `GET /logons?device_id=&username=&event=&from=&to=&limit=&offset=` → `{items: LogonEvent[], total}`
  - Needs `devices.view`. Scope-filtered by the device where the event happened (out-of-scope rows are left out).
  - `username` is a case-insensitive substring match. `from`/`to` filter `at` (inclusive). Newest first.
- Rows are de-duplicated on `(device_id, at, event, username, logon_id)`, so repeated pulls from Zabbix are safe.

## Lines
```
Line = {
  id, name, kind, isp, circuit_id|null, speed_mbps|null, branch_id|null, branch_name|null,
  gateway_ip|null, static_ips: string[], firewall_id|null, firewall_port|null, support_phone|null,
  state, latency_ms|null, loss_pct|null, rx_bps|null, tx_bps|null,
  inside_ok: bool|null, outside_ok: bool|null,      // inside = from office, outside = from the branch-PC outside checker
  static_ip_checks: [{ ip, outside_ok: bool|null, latency_ms|null }],
  uptime_pct_30d|null, last_change_at|null
}
```
- Outside view (Zabbix mode, item `orbit.outside`, see `docs/zabbix-items.md`): a static IP's `outside_ok` is true when it answers ping or any checked TCP port; `latency_ms` is the ping time (null when ping fails). The line's `outside_ok` is true when at least one of its static IPs answers, false when none does, and null when the checker sent nothing in the last 10 minutes.
- `GET /lines` → `{items: Line[], as_of}`
- `GET /lines/{id}` → `Line`
- `GET /lines/{id}/metrics?metric=latency|loss|rx|tx&range=` → as for devices
- `POST /lines` · `PATCH /lines/{id}` · `DELETE /lines/{id}` (these need `devices.manage`)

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
            gateway|null, vlan|null, devices_total, devices_online }
```
- `GET /networks` → `{items: Network[]}` (`devices_total` / `devices_online` count only devices in the user's scope)
- `POST /networks` · `PATCH /networks/{id}` · `DELETE /networks/{id}`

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
- Pending unknown devices not seen for 7 days are retired automatically (and come back as new if seen again). One removed by an admin (`DELETE /devices/{id}`) stays hidden.

## Audit
- `GET /audit?user_id=&action=&from=&to=&limit=&offset=` → `{items: [{id, at, user_id, username, action, target_type|null, target_id|null, detail: object, ip}], total}` (needs `audit.view`)
- Every write (POST/PATCH/DELETE), every login (success or fail) and every logout is audited.

## Implementation notes (v0.1 backend)
- **Extra error codes:**
  - Auth:
    - 401 `invalid_totp` for a wrong 2FA code
    - 429 `too_many_attempts` (with `Retry-After`) for the login lockout
    - 400 `wrong_password` for change-password and totp-disable
    - 400 `same_password` for change-password
    - 403 `password_change_required` (temporary password not replaced yet)
    - `totp_not_setup`, 409 `totp_already_enabled`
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
