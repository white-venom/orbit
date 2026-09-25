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
| POST | `/auth/logout` | – | `204` |
| GET | `/auth/me` | – | `User` |
| POST | `/auth/change-password` | `{current_password, new_password}` | `204` |
| POST | `/auth/totp/setup` | – | `{secret, otpauth_uri}` (not active until verified) |
| POST | `/auth/totp/enable` | `{code}` | `204` |
| POST | `/auth/totp/disable` | `{password}` | `204` |

```
User = {
  id, username, full_name, designation, role, is_active, totp_enabled,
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
| POST | `/users/{id}/reset-password` | `{new_password}` | `204` |
| GET | `/permissions` | – | `[{key: permission, label, group, phase}]` (the catalog for the UI checkboxes) |

Rules:
- Passwords must be at least 10 characters.
- A user can't deactivate or demote themselves.
- Creating a 3rd active super admin gives `409 {code:"super_admin_limit"}`.

## Overview
`GET /overview` →
```
{
  as_of,
  systems:      { total, online, offline },          // pcs + servers + rdp_servers (approved)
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
- `POST /branches {name, code, is_head_office}` · `PATCH /branches/{id}` · `DELETE /branches/{id}` (409 if it isn't empty)
- `POST /rooms {branch_id, name, code}` · `PATCH /rooms/{id}` · `DELETE /rooms/{id}` (409 if it isn't empty)
- These routes need `devices.manage`.

## Devices
`GET /devices?branch_id=&room_id=&type=&online=&internet=&state=approved&q=&limit=&offset=` → `{items: DeviceSummary[], total, as_of}`

```
DeviceSummary = {
  id, hostname, serial, type, state, online, internet, health,
  branch_id|null, room_id|null, branch_name|null, room_name|null,
  primary_ip|null, os_name|null, logged_in_user|null,
  uptime_seconds|null, last_seen_at|null, last_input_at|null,
  rx_bps|null, tx_bps|null,          // current network usage
  sessions_count|null                // rdp_server only
}

DeviceDetail = DeviceSummary + {
  hardware: { manufacturer, model, cpu, cpu_cores, ram_gb, disks: [{name, size_gb, free_gb, media}], bios_serial },
  os: { name, version, build, install_date|null, last_boot_at|null },
  ips: [{ interface, ip, prefix, mac, gateway|null, dhcp: bool }],
  open_ports: [{ proto: "tcp"|"udp", port, address, process }],
  software: [{ name, version, publisher, installed_on|null }],
  security: { antivirus: {name, enabled, up_to_date}|null, windows_update: {pending_count, last_installed_at|null}|null },
  sessions: RdpSession[],            // rdp_server: its sessions; rdp_client: sessions it opened
  remote: { mesh_node_id|null, rdp_address|null },
  zabbix_host_id|null, agent_version|null, notes|null
}
```

| Method | Path | Body | Notes |
|---|---|---|---|
| GET | `/devices/{id}` | – | `DeviceDetail` |
| GET | `/devices/{id}/metrics?metric=cpu\|ram\|rx\|tx\|latency&range=1h\|24h\|7d` | – | `{metric, unit, points: [[ts, value]]}` |
| GET | `/devices/pending` | – | `{items: DeviceSummary[], total}` |
| POST | `/devices/{id}/approve` | `{room_id, type?}` | `DeviceSummary`. Needs `devices.manage`. |
| POST | `/devices/approve-bulk` | `{ids: int[], room_id? , use_naming_rule: bool}` | `{approved: int, skipped: [{id, reason}]}` |
| POST | `/devices` | `{hostname, type, ip, room_id, serial?, notes?}` | Manual add (agentless: switch, printer…) |
| PATCH | `/devices/{id}` | `{hostname?, type?, room_id?, notes?}` | |
| DELETE | `/devices/{id}` | – | Retire (soft delete, history kept) |

Naming rule: `^(?<branch>[A-Z0-9]+)-(?<room>[A-Z0-9]+)-` maps to branch code and room code, e.g. `BR1-R2-PC05`, `HO-R3-PC12`.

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
- `GET /rdp/servers` → `{items: [DeviceSummary + {sessions_active, sessions_idle, sessions_disconnected, cpu_pct, ram_pct}], as_of}`

## Lines
```
Line = {
  id, name, kind, isp, circuit_id|null, speed_mbps|null, branch_id|null, branch_name|null,
  gateway_ip|null, static_ips: string[], firewall_id|null, firewall_port|null, support_phone|null,
  state, latency_ms|null, loss_pct|null, rx_bps|null, tx_bps|null,
  inside_ok: bool|null, outside_ok: bool|null,      // inside = from office, outside = from cloud probe
  static_ip_checks: [{ ip, outside_ok: bool|null, latency_ms|null }],
  uptime_pct_30d|null, last_change_at|null
}
```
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
  threats_24h|null, api_connected: bool, snmp_connected: bool
}
```
- `GET /firewalls` → `{items: Firewall[], as_of}`
- `GET /firewalls/{id}` → `Firewall`
- `POST /firewalls {name, brand, mgmt_ip, branch_id, snmp: {...}, api_token?}` → the secrets are stored encrypted and never returned
- `POST /firewalls/{id}/test` → `{snmp_ok, api_ok, message}`

## Networks
```
Network = { id, cidr, name|null, source: "firewall"|"manual"|"agent", firewall_id|null, branch_id|null, room_id|null,
            gateway|null, vlan|null, devices_total, devices_online }
```
- `GET /networks` → `{items: Network[]}`
- `POST /networks` · `PATCH /networks/{id}` · `DELETE /networks/{id}`

## Audit
- `GET /audit?user_id=&action=&from=&to=&limit=&offset=` → `{items: [{id, at, user_id, username, action, target_type|null, target_id|null, detail: object, ip}], total}` (needs `audit.view`)
- Every write (POST/PATCH/DELETE), every login (success or fail) and every logout is audited.

## Implementation notes (v0.1 backend)
- **Extra error codes:**
  - Auth:
    - 401 `invalid_totp` for a wrong 2FA code
    - 429 `too_many_attempts` (with `Retry-After`) for the login lockout
    - 400 `wrong_password` for change-password and totp-disable
    - `totp_not_setup`
  - Create/edit:
    - `username_taken`
    - `cannot_modify_self`
    - `code_exists`, `serial_exists`, `cidr_exists`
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
