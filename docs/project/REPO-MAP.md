# Orbit — repository map

*Last updated: 2026-09-25*

```
Orbit/
├── CLAUDE.md              Full working context: requirements, architecture, hosting, rules
├── features.txt / main.txt  The user's original requirement notes
├── chat-backup/           Backup of the first planning chat (history only)
│
├── docs/
│   ├── project/           ← these living docs: overview, phases, progress, decisions, map
│   ├── api-contract.md    The API shared by frontend and backend (change here first)
│   ├── zabbix-items.md    The orbit.* agent items: interval, JSON shape, which fields they feed
│   └── setup/             Step-by-step guides: 01 admin one-time · 02 create VM · 03 inside VM ·
│                          04 firewall prep · 05 first test PCs · 06 move to Xeon
│
├── design-system/orbit/MASTER.md   Colours, type, spacing, components, rules (source of truth)
│
├── frontend/              Dashboard (React + TypeScript + Vite + Tailwind)
│   └── src/
│       ├── pages/         One file per screen (overview, devices, device-detail, pending, rdp,
│       │                  security, logins, lines, firewalls, networks, locations, staff, audit, settings, login)
│       ├── components/    ui/ (buttons, tables, dialogs, badges…), layout/ (sidebar, top bar),
│       │                  charts, hierarchy tree
│       ├── lib/           API client, types (mirror the contract), auth, formatting, status mapping
│       └── styles/        tokens.css (design tokens), index.css
│
├── backend/               API (FastAPI)
│   ├── app/
│   │   ├── routers/       One file per API area (auth, users, devices, rdp, lines…)
│   │   ├── providers/     demo.py (fake data), zabbix.py (real data), base.py (interface)
│   │   ├── models.py      Database tables · schemas.py response shapes
│   │   ├── security.py    Passwords, sessions, 2FA · permissions.py, scope.py rights
│   │   ├── live.py        Session history and online/offline events
│   │   ├── risk.py        Risky-port rules and security issues
│   │   ├── logons.py      Login history storage · demo_logons.py demo history
│   │   └── discovery.py   Network scan for devices without the agent
│   ├── alembic/           Database migrations
│   └── tests/             pytest
│
├── agent/                 What gets installed on every Windows PC and server
│   ├── collectors/        PowerShell scripts behind the orbit.* Zabbix items
│   ├── helper/            Runs in each user session (idle time, window titles; screenshots later)
│   ├── zabbix/            Agent 2 config template + UserParameters
│   ├── installer/         Install-Orbit.ps1 (+ .cmd), Push-OrbitInstall.ps1 (mass install)
│   └── tests/             Test-Collectors.ps1 (read-only local test)
│
└── infra/                 Server side
    ├── host/              Windows host: Setup-OrbitHost.ps1 (admin, once), New-OrbitVM.ps1,
    │                      VM control, backup pull
    ├── vm/bootstrap.sh    Run once inside the Ubuntu VM
    ├── docker-compose.yml The stack: Postgres, Zabbix, MeshCentral, backend, Caddy, n8n (later)
    ├── caddy/ meshcentral/ postgres/ syslog/ zabbix/ backup/   Config for each service
    └── probe/             Optional fallback only: cloud Zabbix proxy (the plan uses a branch PC instead)
```

## Outside the repo
| Path | What |
|---|---|
| `C:\Users\SUJEET\tools\` | Portable Node.js, Git and GitHub CLI (no admin needed) |
| `C:\Users\SUJEET\Downloads\Orbit-installers\` | VirtualBox + VC++ installers and the admin run script |
| `E:\Orbit-VM\` | VM files, backups and control folder (created by the admin script) |
| GitHub | https://github.com/white-venom/orbit (private) |
