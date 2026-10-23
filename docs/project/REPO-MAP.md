# Orbit — repository map

*Last updated: 2026-10-14 (release 0.6.0 on top of 0.5.0: remote-control link repair, automatic updates, Orbit names, live-updates leftovers, the outside door; docs/setup/outside-door-safety.md = the one-page sheet for the firewall team; e2e/remote-link.spec.ts and e2e/agent-auto.spec.ts. Before that, release 0.5.0: folder transfers, access history, Pending upgrade, remote view on servers,
PDF export; before that 0.4.0: Alerts, placement, USB events, PC categories, website lists, intake limits,
instant updates, helper update check, Network devices, copy-paste report, firewall connection)*

```
Orbit/
├── CLAUDE.md              Full working context: requirements, architecture, hosting, rules
├── features.txt / main.txt  The user's original requirement notes
├── chat-backup/           Backup of the first planning chat (history only)
│
├── docs/
│   ├── project/           ← these living docs (README.md lists them): overview, phases, progress, decisions, map,
│   │                      BEFORE-ROLLOUT.md (testing shortcuts to change before the rollout),
│   │                      HANDOFF-PHASE2.md (the Phase 1 → 2 handoff: rules, cheat sheet), COORDINATION.md (the board
│   │                      every session and helper reads first: live lock, file claims, live state, queue, log),
│   │                      PHASE3-PLAN.md (Phase 3, restrictions), PHASE4-PLAN.md (firewall control, moved up),
│   │                      PHASE5-RESEARCH.md (alerts research, kept for the last phase), REQUESTS.md (every user
│   │                      request with its status, and the work queue), AUDIT.md (the auditor's verdicts),
│   │                      OPEN-ITEMS.md (every open item in one list: effort, who, blocked by, keys)
│   │                      SECURITY-TEST-PLAN.md (scope, rules and checks for the security test, request 149g)
│   ├── api-contract.md    The API shared by frontend and backend (change here first)
│   ├── policy-contract.md Phase 3: the agent ⇄ server contract (policy JSON + signature, orbit.policy report)
│   ├── usb-events.md      The orbit.usb events: kinds, how each layer works, accuracy and limits
│   ├── live-updates.md    Instant updates: PC push (Orbit Live task) → backend bus → dashboard SSE stream; lab checks
│   ├── clipboard-report.md The copy-paste report: what the tray records, policy levels, limits, lab checks
│   ├── zabbix-items.md    The orbit.* agent items: interval, JSON shape, which fields they feed
│   ├── security-review.md How safe the dashboard, network and PCs are; what is left; live steps (sections 5, 6, 6.1)
│   └── setup/             Step-by-step guides: 01 admin one-time · 02 create VM · 03 inside VM (+ backup copy to
│                          GitHub) · 04 firewall prep · 05 agent on the PCs (Orbit Setup, zip, Install by IP, copied PC
│                          images) · 06 move to Xeon · 07 agent updates and releases · 08-linux-agent.md (Linux agent)
│                          · 08-updates-and-restarts.md (the "Orbit is being updated" page) · outside-networks.md
│                          (PCs on other networks: the office port-forward, preconditions) · lab-cleanup.md ·
│                          fortigate-orbit-access.md (what the firewall team sets on a FortiGate for Orbit; checked
│                          read-only with infra/tools/Test-OrbitFirewall.ps1)
│
├── design-system/orbit/MASTER.md   Colours, type, spacing, components, rules (source of truth)
│
├── frontend/              Dashboard (React + TypeScript + Vite + Tailwind)
│   ├── e2e/               Playwright browser tests (one spec file per feature; own throw-away backend + SQLite)
│   ├── e2e-selenium/      Selenium smoke tests against a running Orbit (also the live VM, read-only)
│   └── src/
│       ├── pages/         One file per screen (overview, devices, device-detail, pending, rdp,
│       │                  security, logins, lines, firewalls, networks, locations, staff, audit, settings,
│       │                  agent-updates, internet-usage, alerts, placement, login) plus dialogs (line-dialog, network-dialog, firewall-dialog,
│       │                  unknown-devices, install-agent-dialog…; device-retired = banner on retired devices,
│       │                  device-pending = "Waiting for approval" banner); Phase 2 control pages: jobs
│       │                  (/control/jobs + job detail), scripts, software, power-schedules, messages, windows-updates;
│       │                  Phase 2b: get (public /get install page, no sign-in; get-sky.tsx + get-page.css = its
│       │                  night-sky look), install-codes, work-hours, app-usage, compliance; agent-releases (the
│       │                  Releases card on Agent updates); agent-signing (the Signing tab on Agent updates, request 138;
│       │                  lib/signing.ts encrypts the passphrase in the browser); Phase 3: restrictions (/control/restrictions: profiles,
│       │                  assignments, exceptions, unlocks, USB requests); device-files (/devices/:id/files: Orbit's
│       │                  file explorer); push-install-dialog (Install by IP); device-purge-dialog (delete for good);
│       │                  0.4.0: categories (Admin › Categories), network-devices (switches and routers per
│       │                  network), clipboard (Reports › Copy-paste)
│       ├── components/    ui/ (buttons, tables, dialogs, badges, Banner…), layout/ (sidebar, top bar),
│       │                  charts, hierarchy tree, column-chooser ("Columns" menu of a table),
│       │                  data-usage (Data used / Sites cards, daily bar chart, Top data users), purpose-split,
│       │                  step-up-dialog ("Confirm it's you", mounts itself), device-identity-alert (two agents
│       │                  claim one device: keep / move / accept the new remote-control link);
│       │                  Phase 2: device-controls (the device header's Remote / Screenshot / Power buttons:
│       │                  remote-button, screenshot-button, power-menu), remote-settings-card, device-picker
│       │                  ("Run on…" / "Install on…"), disk-health-card; Phase 2b: device-assignment-card (alias,
│       │                  user, department, asset tag, consent), pc-activity / pc-events / pc-hardware (device tabs),
│       │                  qr-code, report-filters; Phase 3: restrictions-card (device page), restriction-requests;
│       │                  retention-settings-card ("Data kept"), sign-in-settings-card ("Remember me"), linux-security,
│       │                  ui/password-input (the eye on every password field), updating-overlay ("Orbit is being
│       │                  updated" while the backend restarts); 0.4.0: placement-dialog + room-ip-ranges (PC
│       │                  placement), category-pill + device-category (PC categories), site-list-editor (website
│       │                  lists), platform-badge (Windows / Linux on Agent updates), program-list-editor (which
│       │                  remote tools / cloud drives a restriction blocks, request 143)
│       ├── lib/           API client (+ step-up.ts: one shared confirm dialog, then the request is sent again),
│       │                  types (mirror the contract), auth, formatting, status mapping, staff.ts (Staff page edits);
│       │                  device-columns.ts (saved column choice, inventory/activation labels; the Devices
│       │                  table's column registry itself is DEVICE_COLUMNS in pages/devices.tsx);
│       │                  data-usage.ts (+ -queries.ts): bytes formatting, site names, help texts, hooks;
│       │                  Phase 2: control.ts (JOB_PERMS) and one file per feature with its API calls and types:
│       │                  jobs.ts, remote.ts, power.ts, scripts.ts, software.ts, screenshots.ts, disk-health.ts;
│       │                  Phase 2b: setup.ts (+ qr.ts), pc-data.ts, reports.ts, messages.ts, windows-updates.ts;
│       │                  later: restrictions.ts, restriction-requests.ts, files.ts, linux.ts, push-install.ts,
│       │                  retention.ts, sign-in.ts, pending.ts, device-purge.ts, updating.ts (when the "being
│       │                  updated" card shows), audit.ts (action labels); 0.4.0: alerts.ts, placement.ts,
│       │                  categories.ts, live.ts (the live-update stream), network-devices.ts, clipboard.ts;
│       │                  0.6.0: remote-link.ts (link states and reasons), door.ts (outside door); components
│       │                  0.6.0: remote-link-chip.tsx (+ Repair remote control), door-card.tsx, door-panel.tsx;
│       │                  pages/agent-auto.tsx (the Automatic updates card);
│       │                  request 142: helper-repair.ts + components/helper-repair-button.tsx (Repair PC Helper),
│       │                  orbit-doctor.ts + components/orbit-doctor-card.tsx (Orbit Doctor card); the Releases upload's
│       │                  "Upload only / Roll out to all PCs" (pages/agent-releases.tsx, lib/agent-releases.ts);
│       │                  0.5.0: access-history.ts, pending-request.ts, list-filters.ts (the shared search / sort /
│       │                  filter chips), export/ (PDF export: registry.ts, model.ts, fields.ts, page-filters.ts,
│       │                  pdf-definition.ts, pdf-render.ts, pdf.worker.ts, pdf-client.ts, pdf-fonts.ts, and
│       │                  specs/ = one file per exported page); components 0.5.0: pending-list.tsx (the shared list on
│       │                  the three Pending lists), pending-request-dialog.tsx ("Request of …"), approve-to-dialog.tsx,
│       │                  access-history-card.tsx, remote-sessions.tsx (the session picker on RDP servers),
│       │                  export/ (export-button, export-dialog, pdf-preview)
│       └── styles/        tokens.css (design tokens), index.css
│
├── backend/               API (FastAPI)
│   ├── app/
│   │   ├── main.py        The app: routers and background loops · config.py settings (ORBIT_* variables) ·
│   │   │                  middleware.py (Origin check, JSON-only bodies, security headers)
│   │   ├── routers/       One file per API area (auth, users, devices, rdp, lines…)
│   │   ├── providers/     demo.py (fake data), zabbix.py (real data), base.py (interface), zabbix_firewall.py
│   │   ├── firewalls/     FortiGate / Sophos read-only API test, syslog threat counter, encrypted logins,
│   │   │                  snmp.py (SNMPv3 settings checks and names), intake.py (the syslog / trap intake counters)
│   │   ├── models.py      Database tables · schemas.py response shapes
│   │   ├── security.py    Passwords, sessions, 2FA, step-up tokens · permissions.py, scope.py rights
│   │   ├── control.py     Guard rails for every Phase 2 control action: right → device → manage scope →
│   │   │                  step-up, one audit entry per device with the result
│   │   ├── device_identity.py  A second agent claiming a device (claims, events, the admin's decision)
│   │   ├── live.py        Session history and online/offline events
│   │   ├── risk.py        Risky-port rules and security issues; antivirus state + Windows activation rules
│   │   ├── logons.py      Login history storage · demo_logons.py demo history
│   │   ├── discovery.py   Devices without the agent: from the PCs' ARP tables (`orbit.neighbors`, default) or the VM's
│   │   │                  probe (off: NAT answers every address; a guard marks such runs unreliable) ·
│   │   │                  discovery_cli.py (`purge-scan-run`: deletes a bad run's untouched rows, dry run first)
│   │   ├── rdp_clients.py Branch PCs seen only as RDP clients (no agent), placed by server / naming rule
│   │   ├── exchange_lines.py  Trading line states, member groups, events · market_hours.py IST sessions
│   │   ├── agent_networks.py  Networks listed from the IPs agents report · net_purpose.py trading/office…
│   │   ├── type_guess.py  Device type guess on Pending (OS + chassis + users)
│   │   ├── agent_installer.py  Installer zip download + 1-hour links for PCs without the agent ("Install agent")
│   │   ├── data_usage.py  Data used per device + network card + IST day (Zabbix NIC counters), the usage loop
│   │   ├── site_usage.py  Data used per site from firewall traffic / web filter logs (syslog reader, parsers)
│   │   │                  · usage_schemas.py + routers/usage.py: /devices/{id}/data-usage, /sites, /usage/top
│   │   ├── agent_updates.py  Signed agent updates: package checks, rollouts (+ agent_update_cli.py), watchdog flag
│   │   ├── agent_releases.py  Signed release bundles uploaded in Agent updates → Releases (verify only, never sign;
│   │   │                  stored in the `orbit-releases` volume), release history, "Use for new installs"
│   │   ├── mesh/          Phase 2: MeshCentral. base.py (the MeshApi interface), client.py (control WebSocket,
│   │   │                  self-signed login cookies), fake.py (demo + tests), sync.py (node list → mesh_nodes),
│   │   │                  check.py (`python -m app.mesh.check`)
│   │   ├── jobs.py        Phase 2: control jobs, one target per device; the runner (waits for offline PCs)
│   │   ├── app_settings.py  Small dashboard settings with defaults (remote consent, warn minutes…)
│   │   └── remote.py · power.py · scripts.py · software.py · screenshots.py · disk_health.py
│   │                      Phase 2 features (each with its router in routers/)
│   │   ├── setup.py       Phase 2b: Orbit Setup's server side: install codes, enrollment, consent text, the tray's
│   │   │                  PC details (routers/setup.py, install_codes.py)
│   │   ├── pc_data.py     Agent 0.2.4 data into work hours / app usage / device events (the loop) · pc_inventory.py
│   │   │                  (new hardware + security fields) · demo_pc_data.py · routers/pc_data.py
│   │   ├── reports.py · messages.py · windows_updates.py   Reports (Excel), message and Windows Update jobs
│   │   ├── alerts.py · routers/alerts.py   The Alerts tab: alert rules, one row per key, ack / resolve / mute
│   │   │                  (migration 0020) · hw_change.py (RAM / disk removed, needs 2 inventories in a row)
│   │   ├── placement.py · routers/placement.py   PC placement: wrong room (room IP ranges) and wrong role
│   │   │                  (migration 0021) · usb_events.py (titles of the orbit.usb events)
│   │   ├── restrictions.py (+ restrictions_schemas.py, routers/restrictions.py)  Phase 3: profiles, assignments,
│   │   │                  exceptions, unlocks, the agent's policy (GET /api/agent/policy) and its reports, the
│   │   │                  "silent after a drift" check · policy_signing.py (the policy's RSA signing key, made on
│   │   │                  first start) · restriction_requests.py ("Ask IT for USB access") · text_rules.py ·
│   │   │                  restriction_programs.py (the program catalog of remote tools / cloud drives, the same keys
│   │   │                  as the agent's list; own programs; migration 0039, request 143)
│   │   ├── linux.py · os_family.py · linux_setup_script.py · linux_installer_ca.py   Linux agent devices
│   │   ├── remote_files.py + mesh/files.py (+ mesh/fake_files.py) + routers/files.py   Remote → Files explorer
│   │   ├── remote_folders.py   Folder download as a server-built .zip and folder upload (limits, conflicts, audit)
│   │   ├── access_history.py + alembic 0027   Lifetime access history per PC (append-only, never deleted)
│   │   ├── routers/exports.py   Audit call for PDF exports (`export.pdf`)
│   │   ├── push_install.py + routers/agent_push.py   Install Orbit by IP through a relay PC
│   │   ├── retention.py   Nightly clean-up of old history (Settings → Data kept) · device_purge.py (delete for good)
│   │   ├── totp_secrets.py  2-step secrets encrypted at rest · entrance.py (own rate limits for the outside entrance)
│   │   ├── device_categories.py + routers/device_categories.py   PC categories (the only source of "Trading PC")
│   │   ├── live_events.py + routers/live.py   Instant updates: the in-process bus, POST /api/agent/push, the SSE
│   │   │                  stream /api/live/stream
│   │   ├── network_devices.py  Switches and routers per network, their ports and the PCs behind them
│   │   ├── clipboard.py + routers/clipboard.py   The copy-paste report (orbit.clipboard → clipboard_events)
│   │   ├── remote_link.py + mesh_repair.py   0.6.0 (T7): MeshCentral link states with reasons, the vouched
│   │   │                  automatic re-link, "Repair remote control" (capability-gated; alembic 0028)
│   │   ├── agent_auto.py   0.6.0 (T1b): automatic updates (5 non-trading pilots → 25 % → all, pauses on failures,
│   │   │                  market-hours and session guards; alembic 0031) · routers/agent_watchdog.py (watchdog reports
│   │   │                  from the PCs, T12) · agent_details.py + agent_push_data.py (details pushed at registration,
│   │   │                  exact-key rules; lock / unlock per session, alembic 0034)
│   │   ├── door.py + door_ca.py + door_models.py + door_tunnel.py + routers/door.py   0.6.0: the outside door (mutual
│   │   │                  TLS per PC, tunnel, Revoke, block ladder, alerts; alembic 0035; off until the firewall forward)
│   │   ├── release_signing.py + routers/signing.py   Request 138: Agent updates → Signing (pairing codes, the Orbit
│   │   │                  Signer's token auth, sign jobs; the passphrase only as RSA-OAEP ciphertext, deleted at pickup;
│   │   │                  alembic 0038) · tests/test_release_signing.py
│   │   ├── helper_repair.py + routers/helper_repair.py   Request 142: "Repair PC Helper" (reinstall through MeshCentral
│   │   │                  as SYSTEM, one-time download token) · monitoring_autofix.py (the autofix ladder: restart, then
│   │   │                  repair) · orbit_doctor.py (PC Helper 0.7.3's orbit.doctor report + its alert) · mesh_cleanup.py
│   │   │                  (old MeshCentral nodes replaced > 7 days ago: planned, then removed) · self_heal.py (also
│   │   │                  "Repair remote control" by itself after 2 heals without a reconnect)
│   ├── alembic/           Database migrations (0.6.0 adds 0028 link vouched, 0031 automatic update runs, 0034 logon
│   │                      session id, 0035 outside door; no 0029–0030 or 0032–0033 on this branch; 0027 = access history;
│   │                      older head `0026`: 0017 restrictions, 0018 install codes kept encrypted,
│   │                      0019 wider 2-step secret columns, 0020 alerts, 0021 PC placement, 0022 device categories,
│   │                      0024 agent versions per platform, 0025 clipboard events, 0026 website lists; no 0023)
│   └── tests/             pytest (fixtures/: sample FortiGate + Sophos traffic logs, fake addresses only;
│                          load/: the load test, and the scale test at the office's real size: scale_seed.py (220 devices,
│                          30 days or a year), scale_server.py, scale_measure.py, scale-results.md)
│
├── agent/                 What gets installed on every Windows PC and server
│   ├── collectors/        PowerShell scripts behind the orbit.* Zabbix items (linecheck.ps1 = trading
│   │                      line pings from a PC on the trading network; neighbors.ps1 = the PC's ARP table for
│   │                      network discovery; activity.ps1 / events.ps1 = agent 0.2.4 PC data; usb.ps1 = orbit.usb, USB and peripheral events;
│   │                      clipboard.ps1 = orbit.clipboard, the copy-paste records the tray writes;
│   │                      MeshAgentStatus.ps1 = 0.6.0, the state of "Orbit Remote" for the link checks;
│   │                      sessions.ps1 got the 20 s budget, the background GPU read and one-run-at-a-time, request 96)
│   ├── helper/            Runs in each user session (idle time, window titles, today's active time and foreground
│   │                      apps for work hours / app usage; screenshots are taken by a SYSTEM job through
│   │                      MeshCentral instead, see backend/app/screenshots.py)
│   ├── updater/           updater.ps1: installs signed agent updates (task, SYSTEM, every 15 min) and
│   │                      restarts a silent Zabbix agent when Orbit says so (watchdog); SessionRelaunch.ps1 (old
│   │                      session helpers and trays restarted after an update); CopyGuard.ps1 (a copied PC image
│   │                      gets its own Orbit identity, lab bug L10); OrbitLive.ps1 (SYSTEM task "Orbit Live": pushes
│   │                      USB, sign-in and away changes to the dashboard at once); 0.6.0: ServiceGuard.ps1 (the Orbit names,
│   │                      restart actions and the watchdog: two-look rule, boot grace), SessionGuard.ps1, OrbitDoor.ps1
│   │                      (the PC side of the outside door); tests: Test-ServiceGuard, Test-SessionsBudget,
│   │                      Test-MeshAgentStatus, Test-LiveLeftovers, Test-Door (+ door_test_server.py);
│   │                      0.7.3: OrbitHosts.ps1 (the one hosts-line copy: installer, door, Doctor), OrbitTasks.ps1
│   │                      (tasks through the Task Scheduler's COM object: the Doctor task, the one-time "Orbit Install"
│   │                      task, task XML backups); updater.ps1 keeps the last 2 verified releases in
│   │                      ProgramData\Orbit\cache\<version> and installs through "Orbit Install" (60 min)
│   ├── doctor/            0.7.3 (request 142): Orbit-Doctor.ps1 + OrbitDoctor.Common.ps1, task "\Orbit\Orbit Doctor"
│   │                      (SYSTEM, every 5 min): data files, program files from the verified cache, hosts line, tasks,
│   │                      monitoring service, Orbit Remote, cut-off installs, clock, WMI; collectors/doctor.ps1 =
│   │                      orbit.doctor (template "Orbit Doctor"); docs/orbit-doctor.md; test: Test-Doctor
│   ├── policy/            Phase 3 engine (agent 0.3.0, not released yet): Orbit-Policy.ps1 + OrbitPolicy.Common.ps1
│   │                      apply the signed policy (task "\Orbit\Orbit Policy"); collectors/policy.ps1 = orbit.policy
│   ├── linux/             The Linux agent: collectors/orbit_collect.py, install-orbit-linux.sh, orbit-linux-setup.py
│   │                      (the public setup script), updater/orbit_updater.py (signed updates, systemd timer
│   │                      orbit-agent-update), systemd/, zabbix/, tests/ (python -m unittest); own VERSION (0.1.1);
│   │                      0.6.0: updater/orbit_live.py + systemd/orbit-live.service (Linux push), clip/orbit_clip.py +
│   │                      orbit-clip.desktop (X11 copy-paste), tests/test_live.py
│   ├── VERSION            Windows agent version (0.3.2; released with server 0.4.0)
│   ├── setup/             Orbit Setup.exe (the installer window) + Orbit.exe (tray icon): C# for .NET Framework 4,
│   │                      built by infra/tools/New-OrbitSetupExe.ps1 with Windows' own csc.exe (README inside);
│   │                      the update public key(s) are built in, ReleaseCheck.cs refuses unsigned installers;
│   │                      Tray/ClipboardLog.cs = the copy-paste listener in each session
│   ├── zabbix/            Agent 2 config template + UserParameters
│   ├── installer/         Install-Orbit.ps1 (+ .cmd), Push-OrbitInstall.ps1 (mass install), update-pubkey.txt (the
│   │                      key every update must be signed with); bin/ is not in git (Zabbix MSI, MeshCentral agent,
│   │                      root CA, Zabbix PSK key, tray/ = Orbit.exe + Orbit-Setup.exe from New-OrbitSetupExe.ps1;
│   │                      list in bin/README.md)
│   └── tests/             Test-Collectors.ps1 (read-only local test), Test-Updater.ps1 (temp folder only),
│                          Test-AgentHardening.ps1 (agent config allow-list, PSK, data-folder repair),
│                          Test-SetupBuild.ps1 (builds Orbit Setup + tray, checks TLS, the signed-release check and the
│                          install-code switch against setup-test-server.js on 127.0.0.1), Test-Policy.ps1 (the
│                          Phase 3 engine on a throw-away HKCU key), Test-CopiedPc.ps1, Test-Relaunch.ps1,
│                          Test-PushInstall.ps1, Test-Usb.ps1, Test-Live.ps1 (push to a local test server),
│                          Test-HelperUpdate.ps1, Test-Clipboard.ps1
│
├── web/setup-site/        The public Orbit Setup download page (Vercel project orbit-setup): index.html + style.css
│                          + vercel.json + fonts/; the Linux section serves agent/linux/orbit-linux-setup.py
│
└── infra/                 Server side
    │                      caddy/Caddyfile: the dashboard, the agents-only :8444 entrance for PCs on other networks
    │                      (Test-OutsideEntrance.ps1) and the "Orbit is being updated" page (Test-MaintenancePage.ps1),
    │                      both checked with a real Caddy and stand-in services; agent/installer/orbit-public-address.txt
    │                      = the office's public address built into Setup
    ├── host/              Windows host: Setup-OrbitHost.ps1 (admin, once), New-OrbitVM.ps1,
    │                      VM control, backup pull; live tools: Update-OrbitVM.ps1 (deploy HEAD),
    │                      Import-OrbitZabbixTemplates.ps1, Get-OrbitLiveStatus.ps1, Get-OrbitZabbixItems.ps1,
    │                      Set-OrbitAdminPassword.ps1, Clear-OrbitDemoData.ps1, Set-OrbitZabbixPsk.ps1 (agent encryption),
    │                      Test-OrbitMeshTls.ps1 (read-only: is MeshCentral's agent certificate check healthy?),
    │                      Test-OrbitMeshLink.ps1 (read-only: can the backend reach and sign in to MeshCentral?),
    │                      Clear-OrbitScanFinds.ps1 (one-time purge of a bad network-scan run; dry run by default),
    │                      Clear-OrbitLabData.ps1 (removes the test lab's devices, codes, room and networks; preview
    │                      first, typed CLEAN LAB), Push-OrbitBackupToGitHub.ps1 / Get-OrbitBackupFromGitHub.ps1
    │                      (encrypted backup copy in a private GitHub repo; OrbitBackup.Common.ps1), OrbitPrivateFolder.ps1
    │                      (secret folders made and kept private; tools/Test-HostSecretAcl.ps1); tests in host/tests and
    │                      infra/tests; 0.6.0: Orbit-DoorGuard.ps1 (the host guard that drops blocked addresses before TLS
    │                      on the door's port), Test-OrbitDoor.ps1, tools/Test-OrbitDoorFromOutside.ps1 (the outside scan),
    │                      tests/Test-OutsideDoorEndToEnd.ps1, host/tests/Test-OrbitDoorGuard.ps1;
    │                      signer/ (request 138): Install-OrbitSigner.ps1 (pair with the dashboard's one-time code, or
    │                      -Uninstall), Orbit-Signer.ps1 (the operator's at-logon task "Orbit Signer": builds, signs and
    │                      publishes a release when the Signing tab asks; only connects out), OrbitSigner.Common.ps1;
    │                      host/tests/Test-OrbitSigner.ps1 (+ fake_signer_server.py, a fake API on 127.0.0.1)
    ├── vm/                bootstrap.sh (once inside the VM) and the helper scripts the host tools run there;
    │                      orbit-mesh-cert.sh (fixed mesh.orbit certificate), orbit-mesh-hashcheck.sh (on/off
    │                      rollback switch, installed as `orbit-mesh-hashcheck`), orbit-meshtls-check.sh,
    │                      orbit-meshlink-check.sh, orbit-clear-scan-finds.sh (run by Clear-OrbitScanFinds.ps1)
    ├── tools/             Test-ScriptParameters.ps1; New-OrbitInstallerZip.ps1 (zip for the PCs; -Upload puts it
    │                      in the VM for the dashboard's "Install agent"); agent update
    │                      signing: New-OrbitAgentSigningKey.ps1, New-OrbitAgentPackage.ps1, Publish-OrbitAgentUpdate.ps1,
    │                      New-OrbitRelease.ps1 (one signed Orbit-Release-<v>.zip to upload in Agent updates → Releases);
    │                      New-OrbitSetupExe.ps1 (builds Orbit Setup.exe + the tray, -Upload), Publish-OrbitSetupSite.ps1
    │                      (the public Vercel page from web/setup-site/), New-OrbitLinuxInstaller.ps1 (the Linux
    │                      agent tarball, -Upload); Test-OrbitFirewall.ps1 (read-only: can Orbit reach a firewall's
    │                      SNMP and API?); Test-OrbitOpenItems.ps1 (read-only: every open doc row is on
    │                      OPEN-ITEMS.md?); Test-OrbitSecrets.ps1 + Install-OrbitGitHooks.ps1 (gitleaks secret check,
    │                      blocks a commit; config .gitleaks.toml), Test-OrbitDependencies.ps1 (pip-audit, npm audit,
    │                      Trivy image scan before a release); zabbix/orbit-linux-template.yaml = the "Orbit Linux" template
    ├── docker-compose.yml The stack: Postgres, Zabbix, MeshCentral, backend, Caddy, n8n (later)
    │                      (0.5.0: MeshCentral pinned to 1.2.6 through MESHCENTRAL_IMAGE; vm/bootstrap.sh sets it)
    ├── caddy/ meshcentral/ postgres/ syslog/ zabbix/ backup/   Config for each service; meshcentral/web/public/scripts/
    │                      custom.js = the read-only add-on that passes the chosen Windows session (0.5.0); snmptraps/ = the trap
    │                      receiver's config + orbit-trap-limit.sh (intake limits, infra/tests/Test-OrbitTrapLimit.ps1)
    └── probe/             Optional fallback only: cloud Zabbix proxy (the plan uses a branch PC instead)
```

## Outside the repo
| Path | What |
|---|---|
| `C:\Users\SUJEET\tools\` | Portable Node.js, Git and GitHub CLI (no admin needed) |
| `C:\Users\SUJEET\Downloads\Orbit-installers\` | VirtualBox + VC++ installers and the admin run script |
| `E:\Orbit-VM\` | VM files, backups and control folder (created by the admin script); `secrets\orbit-agent-signing.*` = the update signing key (back it up offline), `agent-packages\` = built update packages |
| `%USERPROFILE%\Orbit-releases\` | Signed release bundles `Orbit-Release-<v>.zip` made by `New-OrbitRelease.ps1` (on C:, not E:), uploaded in Agent updates → Releases. They hold the Zabbix key: keep them on this PC |
| `C:\Users\SUJEET\Downloads\Orbit-release\` | The Orbit Signer's clean git worktree (detached at origin/main, reset on every job; request 138). Don't work in it |
| `%LOCALAPPDATA%\Orbit\Signer\` | The installed Orbit Signer (copied by `Install-OrbitSigner.ps1`) and its `logs\` (signer.log, job-<id>.log; never the passphrase). Its key, token (DPAPI) and `orbit-signer.json` are in `E:\Orbit-VM\secrets\` |
| `%USERPROFILE%\Downloads\` | Build output: `Orbit-Agent-Installer-<v>.zip`, `Orbit-Setup-<v>.exe` / `Orbit-Setup.exe` |
| `C:\Orbit-Backups\backups\` | The VM's nightly backups pulled to the host (`Pull-OrbitBackup.ps1 -Destination …`; on C: because E: is filling up) |
| `C:\Orbit-Lab\` | Disks of the ops session's Windows lab VMs `ORBIT-LAB-01/02` (tests only; never on E:) |
| `%USERPROFILE%\Documents\Orbit-Progress\` | The user's progress board (`data.js` + `build.ps1`), built into `Desktop\Orbit-Progress.html` |
| GitHub | https://github.com/white-venom/orbit (private) |
| Vercel | Project `orbit-setup` (account white-venom): the public Orbit Setup download page https://orbitsetup.vercel.app, published by `infra\tools\Publish-OrbitSetupSite.ps1` |
