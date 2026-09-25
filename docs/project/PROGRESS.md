# Orbit — progress

*Last updated: 2026-09-25*

## Right now
- **Phase 1 (Monitoring)** is in progress. All the software runs on **demo data** (preview at http://localhost:5173 on the host PC, user `admin`).
- **Blocked:** the admin one-time host script is waiting for the admin password.
- **Just finished:** the Security page, Login history, Network scan and the safer password forms. All are in the preview.

## Next steps
1. The admin runs `infra/host/Setup-OrbitHost.ps1` (steps in `docs/setup/01-admin-one-time.md`). The run command is ready in `C:\Users\SUJEET\Downloads\Orbit-installers\run-setup.ps1`.
2. Create the test VM (`docs/setup/02-create-vm.md`). Free RAM is about 10 GB, so start `orbit-test` with 6 GB.
3. Bootstrap the VM and start the stack (`docs/setup/03-inside-vm.md`), then switch the backend to `ORBIT_DATA_SOURCE=zabbix`.
4. Install the agent on 2–3 test PCs (`docs/setup/05-first-test-pcs.md`).
5. Firewall prep (`docs/setup/04-firewall-prep.md`). This needs the firewall logins.
6. Phase 1 demo.

## Waiting on the user / office
| Item | Needed for |
|---|---|
| Admin password for the one-time script | Everything real |
| Firewall logins; FortiGate vs Sophos count; Sophos model; which line goes to which firewall | Firewall stats, the network list |
| One branch PC with the agent, plus the list of the 15 office static IPs | The outside line check (after the demo; no cloud server needed) |
| Is there Active Directory? Are staff local admins? | Agent rollout, and phase 3 |
| Branch → head-office connection (VPN or RDP over a static IP) | Branch PC agents |
| Which "other things" to block in phase 3 | Phase 3 |

## Requirements
Status key:
- ✅ **done**: works on demo data; real data comes once the server is up
- 🔨 **building**
- ⏳ **later phase**

| # | Requirement | Status |
|---|---|---|
| 1 | Number of systems up | ✅ |
| 2 | Number of RDP servers up | ✅ |
| 3 | Users on each RDP server | ✅ (collector tested with real data) |
| 4 | Network usage of every PC | ✅ |
| 5 | Hardware and software config | ✅ |
| 6 | Device type | ✅ |
| 7 | One-click connect | ✅ "Open RDP" for servers · ⏳ PCs (phase 2) |
| 8 | All IPs per device | ✅ |
| 9 | RDP connections, live and history | ✅ |
| 10 | Firewall stats | ✅ screen + real SNMP mapping (FortiGate official template, Orbit Sophos template), syslog threat count, read-only API test · needs firewall access to go live |
| 11 | Real internet status | ✅ (collector tested with real data) |
| 12 | Open ports | ✅ with risky-port flags (reason + fix) |
| 13 | Uptime and last used | ✅ |
| 14 | Auto-add + manual add/remove | ✅ agent devices, manual add, and a network scan for agentless devices (switched on inside the VM) |
| 15 | 2 super admins + staff rights | ✅ |
| 16 | Full remote access | ⏳ phase 2 |
| 17 | Screenshot button | ⏳ phase 2 |
| 18 | Branch → Room → PC | ✅ Locations page: add/rename/move/delete branches and rooms, bulk move devices, naming rule, CSV import/export |
| 19 | Which branch PC runs which software on RDP | ✅ |
| 20 | Switches and broadband | ✅ lines, manual switches, "room switch down?" alert · ⏳ switch port stats |
| 21 | Restart and shutdown | ⏳ phase 2 |
| 22 | Hardware change alert | ✅ data collected · ⏳ alert (phase 5) |
| 23 | New software alert | ✅ data collected · ⏳ alert (phase 5) |
| 24 | Login history | ✅ page + per-device tab (the agent part needs a check on a real PC as admin) |
| 25 | Windows Update and antivirus status | ✅ per device and on the Security page |
| 26 | Monthly lease line report | ⏳ phase 5 |
| 27 | Block USB, downloads, copy-paste | ⏳ phase 3 |
| 28 | Alerts, bulk install, scheduled shutdown, disk health | ✅ low-disk warning · ⏳ the rest in phases 2/5 |

## Log (newest first)
| Date | Done |
|---|---|
| 2026-09-25 | Firewall admin on the Firewalls page (read-only monitoring settings; control stays in phase 4): **Add firewall**, and on each card **Edit**, **Test connection** (inline SNMP/API badges with text, firmware, model, message) and **Remove** (confirm dialog naming it). The dialog has name, brand, model, management IP (IPv4 check + public-address hint), branch, SNMPv3 (shared component, now also used by Add device → Switch), the API login (FortiGate token; Sophos username + password; port 443/4444; optional certificate SHA-256 with how-to) and **WAN ports** (link lines, set their firewall interface). Secrets are write-only: edits say "Saved. Leave empty to keep it." API: `Firewall` gains `snmp_saved`/`api_saved` (flags only), and `PATCH /firewalls/{id}` merges `snmp` like the API login. Fixed: the filled red confirm button failed contrast in dark mode (new `--danger` token). 1 new backend test, 13 frontend unit tests, 1 Playwright test. |
| 2026-09-25 | Per-user resources on every PC and server (Phase 1 add-on): new agent item `orbit.users` (same `sessions.ps1`, `-Users`, every 60 s on all Windows machines) reports each logged-in user with state, idle, client PC, CPU % of the machine, RAM, process count, disk/file I/O per second, GPU % (busiest engine) and top 8 apps, plus machine CPU count and RAM. Per-user **network is not measured** (Windows has no reliable per-user counter): the number of open TCP connections is shown as an activity hint instead. `orbit.sessions` on RDP servers reuses the last `orbit.users` result (no double measurement) and the backend builds RDP sessions from `orbit.users`. API: `DeviceDetail.users` + `users_totals`, `DeviceSummary.users_count`, `/rdp/servers` `user_loads` + `mem_total_mb`. UI: device **Users** tab (table sorted by CPU with share bars, hints, empty states), per-user stacked CPU/RAM bars on the RDP server tiles (tile opens the Users tab), Users column on the device list. Demo: RDP servers with Tally/Excel/Chrome loads and one heavy user each; PCs with one user, some with nobody or a disconnected second user. ~0.6 s per run on the host PC. 9 new backend tests, 7 frontend unit tests, 4 Playwright tests. |
| 2026-09-25 | "RDP server serves a branch": a server/RDP server can serve a branch (`serves_branch_id`) with an optional default room (`serves_room_id`, migration `0007`). New RDP clients are placed by the naming rule first, then by the servers they used in the last 30 days (most sessions wins, tie → most recent; server's default room, else the branch's "General" room, else Pending with "Connects to S1 (serves Branch 1) — choose a room"); PCs that use servers of several branches are flagged. Placed devices are never moved; "Re-apply server rule" (preview, then apply) places a server's clients that still have no room. Staff of the served branch see the server, its sessions, logons and counts read-only ("View only"). UI: "Serves branch" card + dialog on server pages, "Servers for this branch" on Locations, "Serves Branch 1" + "Servers of branch…" filter on RDP, "several branches" filter + placement note on Pending. Demo: RDP01–05 → Branch 1, 06–10 → Branch 2, 11–13 → Branch 3. 11 new backend tests, 5 frontend unit tests, 4 Playwright tests. |
| 2026-09-25 | Firewall stats made real (read-only, Phase 1): FortiGates use Zabbix 7.0's official "FortiGate by SNMP"; Sophos gets the new template "Orbit Sophos SFOS by SNMP" (`infra/zabbix/orbit-sophos-sfos-snmp.yaml`, SFOS-FIREWALL-MIB + HOST-RESOURCES-MIB + IF-MIB). Backend maps each brand's keys to the firewall fields, finds the Zabbix host by SNMP IP, takes WAN/line traffic from the interface named in the line's Firewall port, and applies documented health rules. "Threats blocked 24h" counted from syslog (syslog-ng now also writes one folder per firewall). *Test* now logs in to the FortiOS REST / SFOS XML API read-only (5 s timeout, TLS verify or pinned certificate) and reports model/firmware. Setup guide 04 rewritten. 16 new backend tests, all mocked. |
| 2026-09-25 | Managed switch monitoring (req 20, read-only): a switch's detail page has a **Ports** tab with a port map (tiles with text labels Up 1G / Down / Disabled, Errors, Uplink) and a port table (description, status, speed, in/out traffic, errors per second, connected device). Learned MACs are matched to known devices; ports with more than 3 MACs or an LLDP switch neighbour are uplinks. A PC's Status card shows "Connected to HO-SR-SW02 port GE23". New Zabbix template `infra/zabbix/orbit-switch-snmp.yaml` (IF-MIB port list, BRIDGE/Q-BRIDGE forwarding table, LLDP neighbours, ENTITY model; `walk[]` + JavaScript), used with "Network Generic Device by SNMP" or a vendor template. Add device → Switch has SNMP v2c/v3 settings; in zabbix mode the backend creates or links the Zabbix SNMP host (secrets only as Zabbix secret macros). Demo: 4 switches (48/24 ports, disabled ports, one port with errors, an unmanaged room behind one port). 10 new backend tests, 5 frontend unit tests, 3 Playwright tests. No migration. Needs a real switch to verify the SNMP side. |
| 2026-09-25 | Agentless RDP-connected PCs: branch PCs that only use the head office RDP servers now appear automatically, with no agent, built from the RDP servers' session data (CLIENTNAME + IP). Name matches the naming rule → approved in its room; otherwise Pending with "Seen as an RDP client". Status is "online" during a session, else "unknown" (never offline). An agent installed later takes over the record. "No agent · seen via RDP" badge in Devices/Pending/detail; the detail shows RDP session history and the last client IP. Demo: 20 branch PCs in BR1/BR2 rooms R2 are agentless. 4 new backend tests, 2 frontend unit tests, 1 Playwright test. No migration (uses the existing `discovered_by` column). |
| 2026-09-25 | Admin ran `Setup-OrbitHost.ps1 -ComPermissionOnly`. `orbit-test` was handed over to `orbitsvc` (autostart on), so it no longer depends on anyone's login. After the restart: `https://orbit:8443` health OK with `data_source: zabbix`; zabbix.orbit and mesh.orbit return 200; TCP 10051 is open on 192.168.5.67. |
| 2026-09-25 | Test VM `orbit-test` built and the stack is up: Ubuntu 24.04.5 (unattended, 5 min), 4 vCPU / 6 GB / 100 GB, NAT on host ports 8443/10051/514/162 and SSH 127.0.0.1:2222. All 8 containers run; `/api/health` says `data_source: zabbix`. Zabbix configured through its API (template, 4 auto-registration actions, `orbit-api` token, default Admin password replaced; new script `infra/zabbix/zabbix-api-setup.py`). MeshCentral admin, device group "Orbit" and the Windows agent ready; root CA and agent exe in `agent/installer/bin/`. Fixed: control task crashed at start (`$PSScriptRoot` empty in a param default under `-File`), no-timeout waits, "Unknown variable" from a comment in the autoinstall template, first-boot check, and the zabbix-agent container (duplicate ServerActive). **Open (admin, 1 min):** `Setup-OrbitHost.ps1 -ComPermissionOnly`, because `orbitsvc` gets E_ACCESSDENIED from VirtualBox COM. Until then the VM runs under `sujeet` and stops if `sujeet` logs off. |
| 2026-09-25 | Locations page (Admin → Locations): add, rename and delete branches and rooms (delete only when empty, with "move everything to…" first), move a room to another branch, bulk move devices and change their type, rename a device with notes, an "Unassigned" list, "Place devices by name" with a preview, and CSV layout download/import with a preview. New API: `devices/bulk-update`, `place-by-name`, `import-layout`, `export-layout`, `?unassigned=true`, `DELETE /branches/{id}?with_empty_rooms=true`. All scope-checked and audited. 14 new backend tests, 5 frontend unit tests, 3 Playwright tests. |
| 2026-09-25 | Outside line check built: collector `outside.ps1` (`orbit.outside`: ping + TCP ports of the static IPs, every 2 min, from one branch PC), installer `-OutsideChecker -OutsideTargets <IPs> [-OutsidePorts]`, Zabbix template "Orbit Outside Checker" + auto-registration action 5, backend maps it onto each line's outside status. 3 new backend tests, all 10 agent collectors OK. Waiting only for the branch PC and the 15 static IPs. |
| 2026-09-25 | Admin host setup completed: VirtualBox 7.2.20 with no network drivers, 8 firewall rules, `orbitsvc` account, auto-start tasks, `E:\Orbit-VM`. No reboot. Plan change: the outside line check uses a branch PC instead of a cloud server. |
| 2026-09-25 | 2-step verification is now optional and for super admins only: hidden from staff, refused by the backend for staff, and the misleading "Required for admins" text is gone. |
| 2026-09-25 | Test tools ready for every run: Playwright 1.63 (Chromium; Firefox after the VC++ runtime arrives with the admin setup) with 33 browser tests, and Selenium 4.49 + Chrome with 14 smoke tests (`frontend/e2e-selenium/`). Ubuntu 24.04.5 ISO and the Zabbix 7.0.31 agent MSI downloaded and verified. |
| 2026-09-25 | Browser end-to-end tests (Playwright + axe, Chromium, `npm run test:e2e`): 33 tests cover sign-in/out, every screen, pending approval, staff rights and scope, password reset, audit, settings; checks console errors, failed requests, overflow at 375/1440 px, axe in light and dark, English-only text, screenshots. Fixed: dark-theme primary buttons failed contrast (token now `#2563EB`), device tree ARIA and count contrast, theme toggle out of sync with Settings, Esc did not close the phone menu, staff users got a 403 on every page (pending count), quick filter changes undid each other on Devices/Security, raw skip codes in the bulk-approve toast, clipped Mbps labels on charts, an aria-label on a plain span on Staff. |
| 2026-09-25 | Backend checked on real PostgreSQL 16.15 (portable, loopback only). Alembic upgrade/downgrade/upgrade works, the demo seed works, and every GET endpoint returns 200. The full test suite passes on both SQLite and PostgreSQL (`ORBIT_TEST_DATABASE_URL`). Fixed for Postgres: text longer than a column now gets a 422 instead of a 500; `\` in search boxes no longer breaks LIKE; migrations work with `%` in the DB URL; agent/Zabbix strings are clipped to column sizes. Load test (`tests/load/loadtest.py`, 10 users, 2 minutes): 0 errors, every p95 under 250 ms, no new indexes needed. |
| 2026-09-25 | Security review of login and access control, with fixes: branch-limited staff can no longer move rooms or add lines/firewalls/networks outside their branches; wrong passwords on change-password, 2FA-off and reset count towards the login lock; a 2FA code works only once; firewall logins are dropped when the firewall's IP changes; cross-site and non-JSON writes are blocked; security headers on the API and a CSP for the dashboard. Temporary passwords: new accounts and admin resets must pick their own password at first sign-in (migration `0004`). 18 new backend tests, 3 new frontend tests. |
| 2026-09-25 | Agent installer aligned with the server setup:<br>• host IPs 192.168.5.67 / 192.168.72.67, picked by subnet<br>• ports 10051/8443, or `-PortSet Alt` for 20051/9443<br>• hosts line for all 4 names<br>• root CA import<br>• `HostMetadata=orbit;<role>;key=<device_key>` and `HostInterface` (needed behind NAT)<br>• Zabbix MSI auto-detected and checked for the Zabbix SIA signature<br>Zabbix template fixed: `orbit.internet` is plain text, `orbit.sessions` is an array, items have their own timeouts. Setup guide 05 now uses the installer. |
| 2026-09-25 | Security page (risky ports, antivirus, updates, low disk), Login history (agent collector, API, page, device tab), Network scan for agentless devices (off until the VM is up). 151 backend tests, 16 frontend tests, all 9 agent collectors OK. |
| 2026-09-25 | Password safety: admin reset of another user's password now needs the admin's own password and a confirm field, is blocked for your own account, and is audited when refused. (No extra 2FA step on password forms, per the user.) Fixed the "current password is wrong" message not showing. |
| 2026-09-25 | Added these project documents (overview, phases, progress, decisions, repo map) |
| 2026-09-25 | Moved Orbit to host port 8443, because IIS uses 443 for RD Web Access. Dry run of the admin script passed. VirtualBox 7.2.20 and VC++ downloaded and verified. |
| 2026-09-25 | Code pushed to the private GitHub repo white-venom/orbit |
| 2026-09-25 | All UI text, docs and setup guides are now plain English |
| 2026-09-25 | Server setup written: host script, VM scripts, Docker stack, Zabbix template, backups, probe, 6 setup guides |
| 2026-09-25 | Backend API: login, 2FA, staff rights and scope, audit, devices, RDP, lines, firewalls, networks; demo and Zabbix data sources; 50 tests |
| 2026-09-25 | Dashboard: 13 screens, light and dark themes |
| 2026-09-25 | Windows agent: 8 collectors (all pass on the host), session helper, Zabbix config, installer, push script |
| 2026-09-24 | Design system and API contract |
| 2026-09-24 | Planning finished, requirements confirmed, phase plan committed to management |
