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
| A small cloud VPS and the office public IPs | The outside line check |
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
| 10 | Firewall stats | ✅ screen · needs firewall access to go live |
| 11 | Real internet status | ✅ (collector tested with real data) |
| 12 | Open ports | ✅ with risky-port flags (reason + fix) |
| 13 | Uptime and last used | ✅ |
| 14 | Auto-add + manual add/remove | ✅ agent devices, manual add, and a network scan for agentless devices (switched on inside the VM) |
| 15 | 2 super admins + staff rights | ✅ |
| 16 | Full remote access | ⏳ phase 2 |
| 17 | Screenshot button | ⏳ phase 2 |
| 18 | Branch → Room → PC | ✅ |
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
