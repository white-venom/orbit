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
| `ORBIT_ENCRYPTION_KEY` | derived | Fernet key for firewall secrets. Set it in production and never change it afterwards. |
| `ORBIT_COOKIE_SECURE` | `false` | `true` when served over HTTPS (Caddy) |
| `ORBIT_SESSION_HOURS` | `12` | How long a login lasts |
| `ORBIT_DATA_SOURCE` | `demo` | `demo` or `zabbix` |
| `ORBIT_ZABBIX_URL` | – | e.g. `http://zabbix-web:8080` (`/api_jsonrpc.php` is added automatically) |
| `ORBIT_ZABBIX_TOKEN` | – | A Zabbix API token (Users → API tokens) |
| `ORBIT_ZABBIX_VERIFY_TLS` | `true` | Set to `false` only for a self-signed Zabbix certificate |
| `ORBIT_ZABBIX_PROBE_HOST` | `orbit-probe` | The Zabbix host on the cloud proxy that pings the static IPs (`icmpping[<ip>]`) |
| `ORBIT_ZABBIX_SYNC_SECONDS` | `300` | How often Zabbix hosts are copied into Orbit as pending devices |
| `ORBIT_CORS_ORIGINS` | empty | Comma-separated origins, only if needed |
| `ORBIT_BOOTSTRAP_ADMIN_USER` / `_PASSWORD` | – | The first super admin (password: 10+ characters) |
| `ORBIT_AUTO_MIGRATE` | `true` | Run the Alembic migrations on start-up |
| `ORBIT_AUTO_SEED` | `true` | Seed the demo data into an empty DB in demo mode |
| `ORBIT_REFRESH_SECONDS` | `30` | The minimum gap between live refreshes (session sync, online/offline events) |
| `ORBIT_DISCOVERY_ENABLED` | `false` | Network scan for devices without the agent. Turn it on **only inside the Orbit VM**. |
| `ORBIT_DISCOVERY_INTERVAL_MINUTES` | `30` | Gap between scheduled scans (minimum 5). The first run starts 1 minute after start-up. |
| `ORBIT_DISCOVERY_SUBNETS` | empty | Comma-separated CIDRs to scan, e.g. `192.168.5.0/24,10.10.2.0/24`. Empty = every network on the Networks page. |
| `ORBIT_DISCOVERY_ALLOW_LARGE` | `false` | Networks of /16 or larger are skipped unless this is `true` |
| `ORBIT_DISCOVERY_MAX_HOSTS` | `4096` | Most IPs probed in one run (across all networks) |
| `ORBIT_DISCOVERY_TIMEOUT_MS` | `600` | Timeout for each ICMP / TCP / NetBIOS probe |
| `ORBIT_DISCOVERY_CONCURRENCY` | `64` | Probes in flight at the same time |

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
- 5 lines and 4 firewalls
- 6 subnets
- 6 pending devices and 3 unknown devices
- live RDP sessions from branch PCs, plus 7 days of session history

The values change slowly over time.

To start over completely, stop the server and delete `orbit-dev.db`.

## Tests and lint

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
```

Each test uses its own temporary SQLite database. The Zabbix client is tested with mocked HTTP responses (`httpx.MockTransport`).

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
  - Optional TOTP 2FA.
  - After 5 failed logins for the same username and IP, that pair is locked for 5 minutes (429 `too_many_attempts`). The lock is kept in memory.
  - Logout, a password change or deactivation ends the user's existing sessions.
- **Permissions:**
  - `super_admin` has everything. At most 2 can be active.
  - Staff get the permissions picked from `GET /api/permissions`, plus a scope (`all`, or `branch_ids` / `room_ids`).
  - Anything out of scope is left out of lists. Asking for it by id gives 404.
- **Audit:** every write, every login (success or failure) and every logout is written to `audit_log`.
- **Live refresh** (`app/live.py`): runs at most every `ORBIT_REFRESH_SECONDS`, triggered by dashboard requests. It:
  - copies the RDP sessions into the DB. When a session disappears, it is ended, which builds the history.
  - raises `device_offline` / `device_online` / `line_down` / `line_up` events.
  - raises `room_switch_suspect` when every PC (3 or more) in a room goes offline.
- **Zabbix mode:**
  - A background loop (`sync_hosts`) copies auto-registered agent hosts into Orbit as **pending** devices. The identity is `orbit.inventory.device_key`: BIOS serial → SMBIOS UUID → baseboard serial → NIC MAC.
  - Live values are read with `item.get` (30 s cache), `trigger.get`, `history.get` and `trend.get`.
  - Lines are linked through `lines.zabbix_host_id` (items `icmpping`, `icmppingsec`, `icmppingloss`). The outside checks come from the probe host (`icmpping[<ip>]`).
  - Firewalls are linked through `firewalls.zabbix_host_id` (SNMP interface availability plus `system.cpu.util`, `vm.memory.util`, `fw.sessions`, `fw.threats.24h`, `vpn.tunnel.status[<name>]`).
- **Network discovery** (`app/discovery.py`, off by default):
  - The VM is behind NAT, so ARP/MAC addresses of the office LANs are not visible. Discovery uses routed probes: ICMP echo (`icmplib`, unprivileged; skipped if the OS does not allow it), TCP connect on 22, 23, 80, 135, 139, 443, 445, 515, 554, 631, 3389, 8080, 9100, then reverse DNS and a NetBIOS name query (UDP 137) for hosts that answered.
  - In Zabbix mode it also reads Zabbix network discovery (`drule.get`, `dhost.get` with services) when an enabled discovery rule exists.
  - A new IP becomes a pending `unknown` device (`SCAN-<ip>`) with a guessed kind (printer, windows, camera, network_device, linux, web_device, unknown) and a `new_device` event. Known IPs only update `last_seen_at`. Pending unknown devices unseen for 7 days are retired; one whose IP now belongs to an agent device is retired at once.
  - A background loop runs it every `ORBIT_DISCOVERY_INTERVAL_MINUTES`; `POST /api/discovery/run` starts one by hand. Only one run at a time.
  - Tests use a fake prober. The only real socket test connects to a listener on 127.0.0.1.
