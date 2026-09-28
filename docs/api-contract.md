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
  systems:      { total, online, offline },          // pcs + servers + rdp_servers + shared_pcs + rdp_clients (approved);
                                                     // agentless RDP clients without a session are neither online nor offline
  rdp_servers:  { total, online, offline, sessions_active, sessions_idle, sessions_disconnected },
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
Event = { id, at, severity: "info"|"warning"|"critical", kind, title, device_id|null, line_id|null, firewall_id|null }
```
Event kinds: `device_offline`, `device_online`, `line_down`, `line_up`, `room_switch_suspect`, `new_device`, `firewall_health`, and for trading lines `exchange_on_backup` (warning), `exchange_lost` (critical), `exchange_restored` (info). Trading-line events are critical/warning only inside the market hours of the segments carried, `info` outside them; a single-line group raises `line_down` / `line_up` with the same rule.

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
  placement_note|null,               // why the placement rule left an RDP client where it is
  internet_expected: bool,           // false when every IP is in a trading network (management IPs are neutral):
                                     // internet "lan_only" is then normal and shown neutral ("LAN only (expected)");
                                     // the Zabbix "LAN only" trigger (tag scope=internet) doesn't count in health
  type_guess: device_type|null,      // agent devices: Orbit's guess from OS, chassis and users (Pending page)
  type_guess_reason|null             // e.g. "Rack chassis, 3 RDP users", "Desktop chassis with Windows Server, 3 users seen"
}

DeviceDetail = DeviceSummary + {
  hardware: { manufacturer, model, cpu, cpu_cores, ram_gb, disks: [{name, size_gb, free_gb, media}], bios_serial,
              chassis },             // rack | server | desktop | laptop | vm | other | unknown; "" from an older agent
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
- Only `pc`, `server`, `rdp_server`, `shared_pc` and `rdp_client` devices with the agent have them; agentless (`discovered_by: "rdp"`) PCs, switches, printers etc. always get `[]` / `null`.
- On an `rdp_server` the RDP session list (`sessions`, `/rdp/sessions`) is built from the same data, so both views agree. The client PC is taken from the open RDP session; elsewhere it is matched by host name.
- Ports come from the provider (demo data, or Zabbix SNMP: see `infra/zabbix/README.md` "Managed switches"); MACs are matched against every device's `ips[].mac`.
- `connected_switch_port` is null when the switch isn't visible in the user's scope, the port is an uplink, or the device's MAC isn't on any managed switch.

| Method | Path | Body | Notes |
|---|---|---|---|
| GET | `/devices/{id}` | – | `DeviceDetail` |
| GET | `/devices/{id}/metrics?metric=cpu\|ram\|rx\|tx\|latency&range=1h\|24h\|7d` | – | `{metric, unit, points: [[ts, value]]}` |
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

`GET /security` (needs `devices.view`, scope-filtered like `/devices`; approved `pc`, `shared_pc`, `server`, `rdp_server`, `rdp_client` only, and only devices with the Orbit agent: `discovered_by` `rdp`, `scan` and `manual` report nothing, so they are left out) →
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
- The devices behind `antivirus.unknown` / `updates.unknown` ("not reported"): `GET /devices?not_reported=antivirus|updates`.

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
- `GET /audit?user_id=&action=&from=&to=&limit=&offset=` → `{items: [{id, at, user_id, username, action, target_type|null, target_id|null, detail: object, ip}], total}` (needs `audit.view`). `action` matches any part of the key (`login` finds `auth.login` and `auth.login_failed`).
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
| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/agent-updates` | – | `AgentUpdatesPage` |
| POST | `/agent-updates/rollouts` | `{version, kind: "update"\|"rollback", target: "devices"\|"branches"\|"rooms"\|"all", target_ids: int[], percent: 1..100}` | `201 AgentRollout`. 404 unknown version; 422 empty or unknown targets (devices must be agent devices); 409 `rollback_not_signed` for a rollback without a valid authorization. Audit `agent_update.rollout` / `agent_update.rollback` (target `agent_rollout`). |
| POST | `/agent-updates/rollouts/{id}/pause` · `/resume` | – | `AgentRollout`. Audit `agent_update.pause` / `agent_update.resume`. |
| PATCH | `/agent-updates/rollouts/{id}` | `{percent: 1..100}` | `AgentRollout`. 422 for a `devices` rollout. Audit `agent_update.percent` (with `from_percent`). |
| POST | `/agent-updates/devices/{device_id}/reset-identity` | – | `204`. The next identity is trusted. Audit `agent_update.reset_identity`. |

```
AgentUpdatesPage = { as_of, latest_version|null, versions: AgentVersion[], rollouts: AgentRollout[] (newest first),
                     devices: AgentDevice[], totals: {devices, updated, pending, failed, not_checking_in, no_rollout} }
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
- Demo mode seeds versions 0.1.0 (with a rollback authorization) and 0.2.0 (both `demo: true`, no files), a rollout of 0.2.0 to three test PCs and status rows.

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
