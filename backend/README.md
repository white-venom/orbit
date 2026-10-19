# Orbit backend

The API for the Orbit dashboard. It is built with FastAPI, SQLAlchemy 2 and Alembic. The full API is in [`../docs/api-contract.md`](../docs/api-contract.md). The Zabbix item formats are in [`../docs/zabbix-items.md`](../docs/zabbix-items.md).

- Orbit's own database holds the inventory, the Branch → Room hierarchy, the users, the audit log, the events and the RDP session history.
- Live values (online state, internet state, CPU/RAM, traffic, sessions, line and firewall stats) come from a **provider**:
  - `demo` (the default): built-in, deterministic demo data. The dashboard works without any real servers.
  - `zabbix`: a real Zabbix 7.0 server, reached over its JSON-RPC API with an API token.

## Run in dev (Windows, PowerShell)

```powershell
cd backend
& "C:\Program Files\Python312\python.exe" -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
copy .env.example .env        # optional, the defaults work for dev
.\.venv\Scripts\uvicorn.exe app.main:app --reload --port 8000
```

- On first start, Orbit:
  1. runs the migrations,
  2. seeds the demo data (when the DB is empty and `ORBIT_DATA_SOURCE=demo`),
  3. creates the first super admin.
- Default dev login: **`admin` / `orbit-admin-123`**. A big warning is printed in the log. **Change it right away** (`POST /api/auth/change-password`), or set `ORBIT_BOOTSTRAP_ADMIN_USER` / `ORBIT_BOOTSTRAP_ADMIN_PASSWORD` before the first start.
- The first super admin is created only when the users table is empty.
- API docs (Swagger): http://localhost:8000/api/docs
- Health check: http://localhost:8000/api/health

The frontend dev server should proxy `/api` to `http://localhost:8000`. The session cookie is `SameSite=Strict`, so a proxy is easiest. Otherwise, add the dev origin to `ORBIT_CORS_ORIGINS`.

## Environment variables

All of them use the `ORBIT_` prefix. They can also go in `backend/.env`.

| Variable | Default | Meaning |
|---|---|---|
| `ORBIT_ENV` | `dev` | `dev` or `prod` |
| `ORBIT_DATABASE_URL` | `sqlite:///./orbit-dev.db` | Production: `postgresql+psycopg://user:pass@host:5432/orbit` |
| `ORBIT_SECRET_KEY` | dev value | Signs the session JWT. **Set a long random value in production.** |
| `ORBIT_ENCRYPTION_KEY` | derived | Key of stored secrets (2-step secrets, firewall logins, install codes): a Fernet key or any long random text. The VM's `.env` gets it from `bootstrap.sh`. Values from before it was set are re-locked with it at start-up (`app/secret_rekey.py`). Never change it afterwards. |
| `ORBIT_COOKIE_SECURE` | `false` | `true` when served over HTTPS (Caddy) |
| `ORBIT_SESSION_HOURS` | `12` | How long a login lasts at most (the cookie also ends when the browser closes) |
| `ORBIT_REMEMBER_DAYS` | `7` | How long a login with "Remember me on this computer" lasts (1–30). Super admins can turn the box off in Settings → Sign-in |
| `ORBIT_DATA_SOURCE` | `demo` | `demo` or `zabbix` |
| `ORBIT_ZABBIX_URL` | – | e.g. `http://zabbix-web:8080` (`/api_jsonrpc.php` is added automatically) |
| `ORBIT_ZABBIX_TOKEN` | – | A Zabbix API token (Users → API tokens) |
| `ORBIT_ZABBIX_VERIFY_TLS` | `true` | Set to `false` only for a self-signed Zabbix certificate |
| `ORBIT_ZABBIX_PROBE_HOST` | `orbit-probe` | The Zabbix host on the cloud proxy that pings the static IPs (`icmpping[<ip>]`) |
| `ORBIT_ZABBIX_SYNC_SECONDS` | `60` | How often Zabbix hosts are copied into Orbit as pending devices (minimum 30; a run never overlaps the next) |
| `ORBIT_ZABBIX_SWITCH_TEMPLATES` / `_SWITCH_GROUP` | `Network Generic Device by SNMP,Orbit Switch SNMP` / `Orbit/Switches` | Templates and host group for switches added from Orbit |
| `ORBIT_ZABBIX_LINE_GROUP` | `Orbit/Lines` | Host group for trading lines checked from the server (`orbit-line-<id>`) |
| `ORBIT_ZABBIX_FIREWALL_GROUP` | `Orbit/Firewalls` | Host group for the firewalls' SNMP hosts Orbit creates (`orbit-fw-<id>`) |
| `ORBIT_FIREWALL_SOURCE_IP` | `192.168.5.67` | The address firewalls see Orbit's SNMP/API traffic come from (the host behind the VM's NAT); named in the "ask the firewall team to allow …" hints. Change it when Orbit moves |
| `ORBIT_SYSLOG_DIR` | `/var/log/orbit-syslog` | Firewall syslog files (threats blocked 24h, data used per site). Empty = off |
| `ORBIT_CORS_ORIGINS` | empty | Comma-separated origins, only if needed |
| `ORBIT_ALLOWED_ORIGINS` | empty | Extra browser origins allowed to write (CSRF check), only behind a proxy that rewrites `Host` |
| `ORBIT_BOOTSTRAP_ADMIN_USER` / `_PASSWORD` | – | The first super admin (password: 10+ characters) |
| `ORBIT_AUTO_MIGRATE` | `true` | Run the Alembic migrations on start-up |
| `ORBIT_AUTO_SEED` | `true` | Seed the demo data into an empty DB in demo mode |
| `ORBIT_REFRESH_SECONDS` | `30` | The minimum gap between live refreshes (session sync, online/offline events) |
| `ORBIT_DISCOVERY_ENABLED` | `false` | Network discovery of devices without the agent. Turn it on **only inside the Orbit VM**. |
| `ORBIT_DISCOVERY_SOURCES` | `agents` | `agents` = the PCs' ARP tables (`orbit.neighbors`; works behind the VM's NAT); `active` = probes from the VM + Zabbix discovery rules (off: the NAT answers every address); comma-separated |
| `ORBIT_DISCOVERY_MAX_AGE_DAYS` | `7` | Unknown devices not seen this long are retired; older ARP tables are not read |
| `ORBIT_DISCOVERY_INTERVAL_MINUTES` | `30` | Gap between scheduled runs (minimum 5). The first run starts 1 minute after start-up. |
| `ORBIT_DISCOVERY_SUBNETS` | empty | `active` only: comma-separated CIDRs to scan, e.g. `192.168.5.0/24,10.10.2.0/24`. Empty = every network on the Networks page. |
| `ORBIT_DISCOVERY_ALLOW_LARGE` | `false` | `active` only: networks of /16 or larger are skipped unless this is `true` |
| `ORBIT_DISCOVERY_MAX_HOSTS` | `4096` | `active` only: most IPs probed in one run (across all networks) |
| `ORBIT_DISCOVERY_TIMEOUT_MS` | `600` | `active` only: timeout for each ICMP / TCP / NetBIOS probe |
| `ORBIT_DISCOVERY_CONCURRENCY` | `64` | `active` only: probes in flight at the same time |
| `ORBIT_AGENT_PACKAGES_DIR` | `./agent-packages` | Signed agent update packages published over SSH (read-only; VM: `/srv/agent-packages`) |
| `ORBIT_AGENT_INSTALLER_DIR` | `./agent-installer` | Installer zips and `Orbit-Setup-<v>.exe` copied with `-Upload` (read-only; VM: `/srv/agent-installer`) |
| `ORBIT_AGENT_RELEASES_DIR` | `./agent-releases` | Signed release bundles uploaded on the dashboard (read-write; VM: volume `orbit-releases`) |
| `ORBIT_PACKAGE_STORE_DIR` | `./package-store` | Software library installers (read-write; VM: volume `orbit-packages`) |
| `ORBIT_PUBLIC_URL` | `https://orbit:8443` | The address PCs use for Orbit (software downloads, screenshot uploads) |
| `ORBIT_MESH_URL` | `http://meshcentral:4430` | MeshCentral inside the Docker network |
| `ORBIT_MESH_TOKEN_KEY` | empty | MeshCentral's login token key (written by `bootstrap.sh`). Empty = remote control is off (zabbix mode) |
| `ORBIT_MESH_USER` | `admin` | The MeshCentral account Orbit acts as (bootstrap sets the oldest site admin) |
| `ORBIT_MESH_GROUPS` | `Orbit` | MeshCentral device group(s) Orbit uses |
| `ORBIT_MESH_PUBLIC_URL` | `https://mesh.orbit:8443` | The MeshCentral address in remote-session links |
| `ORBIT_JOBS_SECONDS` / `ORBIT_MESH_SYNC_SECONDS` | `5` / `60` | Control job runner and MeshCentral device sync intervals |
| `ORBIT_CONTROL_LOOPS` | `true` | Run the MeshCentral sync, job runner and schedule loops (tests turn them off) |

The small settings changed in the dashboard (remote-session consent, power warning minutes, market-hours guards, screenshot days, the compliance report's firm name, the public Setup page, the installer for new installs) live in the database, with defaults in `app/app_settings.py`.

Generate the keys:
```powershell
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"
.\.venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

## Demo data

```powershell
.\.venv\Scripts\python.exe -m app.seed          # only when the DB is empty
.\.venv\Scripts\python.exe -m app.seed --force  # wipe the inventory, events and sessions, then seed again (users are kept)
```

The demo data contains:
- Head Office (Accounts R1, Sales R2, IT R3, Server Room SR) and 3 branches
- 150 PCs, 20 RDP servers and 2 other servers
- switches and printers
- 5 internet lines (3 leased, 2 broadband), 5 trading lines (two members with a Tata + Airtel pair, one single BSE colo line) and 4 firewalls
- 6 subnets
- 6 pending devices and 3 unknown devices
- live RDP sessions from branch PCs, plus 7 days of session history
- a shared PC, a trading PC and agentless RDP-connected branch PCs
- 30 days of work hours, app usage and PC events (`app/demo_pc_data.py`), agent update versions with a rollout, and a simulated MeshCentral (`app/mesh/fake.py`), so control actions (remote, screenshots, power, scripts, installs) finish at once

The values change slowly over time.

To start over completely, stop the server and delete `orbit-dev.db`.

## Tests and lint

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
```

Each test uses its own temporary SQLite database. The Zabbix client is tested with mocked HTTP responses (`httpx.MockTransport`).

**The full suite in parallel** (pytest-xdist, request 115): every test has its own database (or its own PostgreSQL schema), so
the tests run side by side. On the dev PC 8 workers took 22 minutes for 1,532 tests (one at a time: about 40). Keep it at 8:
the dev PC is also a Remote Desktop server. `--dist loadfile` keeps a file's tests on one worker (some share module-level
state). Run the browser tests (Playwright) after the backend run, not at the same time: the two slow each other down.

```powershell
.\.venv\Scripts\python.exe -m pytest -n 8 --dist loadfile -q -p no:cacheprovider
```

One file or a few tests: plain `pytest -q <file>` (no `-n`; starting the workers costs more than it saves).

### Tests on PostgreSQL

Production runs PostgreSQL 16, so run the suite on it before a release. Set `ORBIT_TEST_DATABASE_URL` to an empty database that the user owns. Each test then gets a fresh schema, dropped after the test. Without the variable, the tests use SQLite as before.

```powershell
$env:ORBIT_TEST_DATABASE_URL = "postgresql+psycopg://orbit:<password>@127.0.0.1:55432/orbit_test"
.\.venv\Scripts\python.exe -m pytest -q
Remove-Item Env:ORBIT_TEST_DATABASE_URL
```

A PostgreSQL without admin rights on Windows (what was used on the dev PC):
- Get the EnterpriseDB "binaries" zip for 16.x (get.enterprisedb.com) and extract its `pgsql` folder to `C:\Users\<you>\tools\pgsql16`. It needs the VC++ 2015-2022 runtime. If that runtime isn't installed, copy Microsoft-signed `msvcp140.dll`, `vcruntime140.dll` and `vcruntime140_1.dll` into `pgsql16\bin`.
- `initdb -D <dir>\data -U postgres --pwfile=<file> --auth=scram-sha-256 --encoding=UTF8`
- In `postgresql.conf` set `listen_addresses = '127.0.0.1'` and `port = 55432`. Allow only `127.0.0.1/32` in `pg_hba.conf`.
- `pg_ctl -D <dir>\data -l <dir>\server.log start`, then create the role `orbit` and the databases `orbit` and `orbit_test` owned by it. Don't pipe `pg_ctl start` into another command (e.g. `| Select-Object`): the server inherits the pipe, so PowerShell waits for ever. Start it on its own line, then run the tests.
- Stop it with `pg_ctl -D <dir>\data stop` when you are done.

Things that behave differently on PostgreSQL, and are handled in the code:
- `VARCHAR(n)` lengths are enforced. The API schemas have `max_length` values that match the columns, and agent/Zabbix strings are clipped.
- `\` is the default LIKE escape. Search text is always escaped (`app.db.contains_pattern`, `escape=LIKE_ESCAPE`), so `%`, `_` and `\` are matched literally.
- Alembic's config treats `%` specially, so `run_migrations` doubles it in the database URL (for passwords with URL-encoded characters).

### Load test

`tests/load/loadtest.py` simulates 10 dashboard users for 2 minutes. Each user polls overview, devices, RDP sessions and servers, security, lines and firewalls every 6 s (the UI polls every 30 s, so this compresses about 10 minutes of use). Users also open device pages (detail, metrics, logons) and the RDP and login history. It prints p50/p95/max per endpoint.

```powershell
# a server on the demo data, on its own port
$env:ORBIT_DATABASE_URL = "postgresql+psycopg://orbit:<password>@127.0.0.1:55432/orbit"
.\.venv\Scripts\python.exe -m app.seed --force
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8060
# in a second window
.\.venv\Scripts\python.exe tests\load\loadtest.py --check   # every GET endpoint once, all must be 200
.\.venv\Scripts\python.exe tests\load\loadtest.py           # --users, --duration, --interval to change the load
```

Result on 2026-09-25 (PostgreSQL 16.15, demo data with 188 devices and ~7,700 logon events, one uvicorn worker, run on the shared host): about 20 requests/s, 0 errors, and every endpoint had a p95 under 250 ms. The busiest endpoints (overview, devices, security) run 2 to 8 SQL queries each, with no N+1, so no extra indexes were needed.

### Scale test

The office's real size with history: `tests/load/scale_seed.py` builds it on top of the demo seed (head office + 5 branches, 220 devices, real-size inventories of about 100 programs and 40 ports per PC, 30 days of logons, RDP sessions, events, data used, sites, work hours, app usage, jobs and the audit log; `--days 365` for a year of the tables that are never pruned). `tests/load/scale_server.py` runs the backend on it with demo live values but the stored data-usage and site rows (as in Zabbix mode). `tests/load/scale_measure.py` times every heavy endpoint once cold and 5 times warm (`--inprocess` also counts SQL statements, `--compare` sets two runs side by side).

```powershell
# an empty database owned by orbit, e.g. orbit_scale
$env:ORBIT_DATABASE_URL = "postgresql+psycopg://orbit:<password>@127.0.0.1:55432/orbit_scale"
.\.venv\Scripts\python.exe -m tests.load.scale_seed --reset             # about 15 s; --days 365: about 1 min
$env:ORBIT_REFRESH_SECONDS = "86400"                                     # keeps the live refresh out of the timings
.\.venv\Scripts\uvicorn.exe tests.load.scale_server:app --host 127.0.0.1 --port 8095
# in a second window
.\.venv\Scripts\python.exe -m tests.load.scale_measure --base-url http://127.0.0.1:8095 --json after.json
.\.venv\Scripts\python.exe tests\load\loadtest.py --base-url http://127.0.0.1:8095   # with the normal refresh
```

Result on 2026-10-01 (details and the open points in [`tests/load/scale-results.md`](tests/load/scale-results.md)): after the fixes it brought (login history, data totals, sites, reports, the Security page), every call the UI makes is under 500 ms alone, 30 days and a year alike, except the Excel downloads (app usage for 30 days about 4.2 s, the rest under 0.7 s). `/api/logons` without a date range counts every stored row (1.1 s at a year); the UI always sends one. At the UI's 30 s polling with 10 viewers every p95 is under 280 ms, 0 errors.

## Migrations

```powershell
# apply (also runs automatically on start-up)
.\.venv\Scripts\alembic.exe upgrade head
# after changing app/models.py
.\.venv\Scripts\alembic.exe revision --autogenerate -m "what changed"
```

Alembic reads the database URL from `ORBIT_DATABASE_URL`.

## Docker (production VM)

```bash
docker build -t orbit-backend ./backend
docker run -d --name orbit-api -p 8000:8000 \
  -e ORBIT_ENV=prod -e ORBIT_COOKIE_SECURE=true \
  -e ORBIT_DATABASE_URL=postgresql+psycopg://orbit:***@postgres:5432/orbit \
  -e ORBIT_SECRET_KEY=... -e ORBIT_ENCRYPTION_KEY=... \
  -e ORBIT_BOOTSTRAP_ADMIN_USER=... -e ORBIT_BOOTSTRAP_ADMIN_PASSWORD=... \
  -e ORBIT_DATA_SOURCE=zabbix -e ORBIT_ZABBIX_URL=http://zabbix-web:8080 -e ORBIT_ZABBIX_TOKEN=... \
  orbit-backend
```

The container runs as a non-root user. Caddy terminates HTTPS in front of it.

## How it works (short)

- **Auth:**
  - Argon2 password hashes.
  - A signed JWT in the httpOnly cookie `orbit_session` (SameSite=Strict).
  - Optional TOTP 2FA, for super admins only.
  - After 5 failed logins for the same username within 5 minutes, it is locked for 5 minutes (429 `too_many_attempts`). A browser that signed in as that user before (cookie `orbit_device`) has its own counter; all other browsers share their IP's, which behind the VM's NAT is everyone. The lock is kept in memory.
  - "Confirm it's you" (step-up, `POST /api/auth/step-up`): a 5-minute cookie before control actions and other sensitive changes.
  - Logout, a password change or deactivation ends the user's existing sessions.
- **Permissions:**
  - `super_admin` has everything. At most 2 can be active.
  - Staff get the permissions picked from `GET /api/permissions`, plus a scope (`all`, or `branch_ids` / `room_ids`).
  - Anything out of scope is left out of lists. Asking for it by id gives 404.
- **Audit:** every write, every login (success or failure) and every logout is written to `audit_log`.
- **Live refresh** (`app/live.py`): runs at most every `ORBIT_REFRESH_SECONDS`. Dashboard requests trigger it, and in Zabbix mode a background loop also runs it, so events are recorded when nobody has the dashboard open (both share one lock). It:
  - copies the RDP sessions into the DB. When a session disappears, it is ended, which builds the history.
  - raises `device_offline` / `device_online` / `line_down` / `line_up` events. A `device_offline` event is dated when the device's data stopped, not when Orbit noticed.
  - raises `room_switch_suspect` when every PC (3 or more) in a room goes offline.
- **Zabbix mode:**
  - A background loop (`sync_hosts`) copies auto-registered agent hosts into Orbit as **pending** devices. The identity is `orbit.inventory.device_key`: BIOS serial → SMBIOS UUID → baseboard serial → NIC MAC.
  - Live values are read with `item.get` (30 s cache), `trigger.get`, `history.get` and `trend.get`. The regular read asks only for the items it maps (`ORBIT_ITEM_PREFIXES`); `orbit.neighbors`, `orbit.activity` and `orbit.events` are read by their own loops.
  - Trading lines: by default a checker PC on the trading network pings the gateways (`orbit.linecheck`, template "Orbit Line Checker", linked by the backend with the host macro `{$ORBIT.LINE.TARGETS}`); the server method uses a host `orbit-line-<id>` with `icmpping` / `icmppingsec` / `icmppingloss` simple checks. Internet lines' outside view comes from the branch-PC outside checker (`orbit.outside`), else the optional cloud probe (`icmpping[<ip>]` on `orbit-probe`).
  - Firewalls: SNMP through Zabbix ("FortiGate by SNMP" / "Orbit Sophos SFOS by SNMP"); Orbit creates the host `orbit-fw-<id>` from the SNMPv3 settings saved in Orbit (a host made by hand with SNMP interface IP = `mgmt_ip` is used as it is); SNMP/API failures become one plain line each (`app/providers/zabbix_firewall.py` `explain_snmp_error`, `app/firewalls/base.py` / `fortigate.py`); key mapping in `app/providers/zabbix_firewall.py` and `infra/zabbix/README.md` → "Firewalls". Threats blocked 24h from syslog.
  - Background loops (zabbix mode): host sync, live refresh (30 s), data used per card and per site (`app/data_usage.py`, `app/site_usage.py`), PC data from agent 0.2.4 (`app/pc_data.py`: work hours, app usage, PC events).
- **Phase 2 control** (`app/mesh/`, `app/jobs.py`, `app/control.py`): Orbit drives MeshCentral as one account with self-signed short login cookies; every action passes the guard rails (right → device → approved → manage scope → step-up) and becomes a job with one row per device; offline PCs wait until the job expires. Loops: MeshCentral device sync, job runner, power schedules, the restart after Windows updates. Demo mode uses a simulated MeshCentral.
- **Agent updates and releases** (`app/agent_updates.py`, `app/agent_releases.py`, `app/agent_installer.py`, `app/setup.py`): signed packages and release bundles are only verified here, never signed (the key stays on the host PC); the update check, installer downloads, 1-hour links and Orbit Setup's install codes and enrollment.
- **Network discovery** (`app/discovery.py`, off by default; on in agent mode on `orbit-test` since 2026-10-01):
  - **Default source `agents`** (`ORBIT_DISCOVERY_SOURCES=agents`): the ARP tables the approved PCs report (`orbit.neighbors`, agent 0.2.4, every 15 min). One device per MAC (`SCAN-<MAC>`), known devices matched by MAC and IP, a maker hint from the MAC prefix, only "reachable" entries count as seen now, tables older than `ORBIT_DISCOVERY_MAX_AGE_DAYS` (7) are ignored. A new MAC needs two sightings (two PCs, or a later table of one PC); at most 32 new rows per PC and 128 per run; untouched auto-retired rows are deleted after 30 days; neighbour tables refresh `last_seen_at` only of scan-found devices.
  - **`active` (off by default):** routed probes from the VM: ICMP echo (`icmplib`, unprivileged; skipped if the OS does not allow it), TCP connect on 22, 23, 80, 135, 139, 443, 445, 515, 554, 631, 3389, 8080, 9100, then reverse DNS and a NetBIOS name query (UDP 137), plus Zabbix network discovery (`drule.get`, `dhost.get`) when an enabled rule exists. The VM is behind VirtualBox NAT, which completes TCP handshakes for addresses that don't exist: a guard marks a network that answers implausibly as `unreliable` and adds or retires nothing from it.
  - A new device is a pending `unknown` device (`SCAN-<MAC>`, or `SCAN-<ip>` from the probe) with a guessed kind (printer, windows, camera, network_device, linux, web_device, unknown) and a `new_device` event. Known ones only update `last_seen_at`. Pending unknown devices unseen for 7 days are retired; one whose IP now belongs to an agent device is retired at once. `python -m app.discovery_cli purge-scan-run` (host: `infra\host\Clear-OrbitScanFinds.ps1`) deletes the untouched rows of a bad run, dry run first.
  - A background loop runs it every `ORBIT_DISCOVERY_INTERVAL_MINUTES`; `POST /api/discovery/run` starts one by hand. Only one run at a time.
  - Tests use a fake prober. The only real socket test connects to a listener on 127.0.0.1.
