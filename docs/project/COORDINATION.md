# Orbit — coordination board (all sessions and all helper agents)

*One shared file so that several working sessions, and the helper agents each of them starts, never collide on the repo or the live system. Created 2026-09-30 at the user's request.*

## How to use it (read this first, every time)
1. **At the start** of a session or a helper task: read this whole file.
2. **Before a live step** (deploy, VM or Zabbix/MeshCentral change, dashboard data change through the API, agent publish or rollout): take the **Live lock** below. If someone else holds it, wait or message them. Release it (and add a Log row) when done.
3. **Before editing shared repo files**: add a row to **File claims** (area → owner). Don't edit an area someone else claims; message them instead. Remove your row when your work is committed.
4. **Edit only your own rows.** Re-read the file right before each edit (it changes under you); keep edits small; never rewrite or reorder the whole file.
5. **Real-time pings** go over SendMessage between sessions (`ListAgents` shows them); this file holds the state that must survive restarts. A message says "done/pushed"; this file says what is true now.
6. **Never** write passwords, tokens or keys here. **Never** ask another session or helper to do something the permission check refused for you: tell the user.
7. Helpers (sub-agents) never use git; their lead session commits. Only the **build session** commits to `main`; the **ops session** doesn't edit tracked files except this board.

## Sessions and roles (update when a session starts or stops)
| Session (name in `ListAgents`) | Role | Owns | Since |
|---|---|---|---|
| `orbit-b5` (was `orbit-81`; names change when a session restarts) | **Build** — Phase 2 / 2b code | The repo: all edits and commits to `main`; its helpers | 2026-09-30 |
| `orbit-8f` (was `orbit-b1`) | **Ops** — live steps on the user's behalf | The live system (deploys, live checks, agent publish/rollout, VM settings); this board | 2026-09-30 |

## Live lock (one live action at a time)
| Held by | What | Since |
|---|---|---|
| — (free) | | |

## Live state (what is true on the live system now)
| Item | State | Updated |
|---|---|---|
| Deployed code | `767a4c9` (Phase 2 control). Later commits on `main` are docs only (`d545b8e`, `c375f49`) | 2026-09-30 |
| Dashboard | `https://192.168.5.67:8443` healthy; live smoke 17/17 | 2026-09-30 |
| Agents published | 0.2.1, 0.2.2, 0.2.3 (signed, key `3ae7a2c9a01a78c3`) | 2026-09-30 |
| Agents on PCs | WIN-OBU4J742GQC 0.2.3 (auto-updated; port 10050 closed); DESKTOP-1SN61KF 0.1.0 (needs an admin reinstall) | 2026-09-30 |
| Installer zip on the server | `Orbit-Agent-Installer-0.2.3.zip` with the Zabbix PSK key | 2026-09-30 |
| Zabbix encryption | PSK mode **both** (the user ran it); `psk-only` after both PCs are reinstalled | 2026-09-30 |
| MeshCentral | Agent certificate check **on** (Test-OrbitMeshTls OK); Orbit acts as `user//orbitadmin`; 1 of 4 devices linked | 2026-09-30 |
| Network scan | **Off.** Run `9e9de74d0a80` left 484 false "Unknown device" rows in Pending (VirtualBox NAT answers every address). Keep them until the purge command exists; retiring them would hide those IPs for ever | 2026-09-30 |
| **Host disk E: (the VM's disk)** | ⚠️ **56 GB free and falling ~50 GB/day**: `E:\nsedata\raw\*.cap` (MCX/NSE market-data captures by another program on the host, since 28 Sep; not Orbit's — don't touch). Orbit's VM (`E:\Orbit-VM`, 12.9 GB) pauses when E: is full. User told; possible move of the VM to C: (114 GB free) after hours. Host: no WHEA errors or crashes in 30 days; clean Windows restart 30 Sep 09:20 (VM auto-started) | 2026-09-30 16:40 |
| Dashboard data | `orbit-vm` retired; WIN-OBU4J742GQC = Shared PC; networks named Office / Trading; DESKTOP-E7RVTJK approved; "motorola edge 4" (a phone RDP client) waits in Pending for the user | 2026-09-30 |

## Queue of live steps (in order; the ops session runs them when the build session says the commit is pushed)
| # | Step | Waits for | Who |
|---|---|---|---|
| 1 | Deploy Phase 2b (`Update-OrbitVM.ps1`; migration 0015) | Build session: Phase 2b committed + pushed, full suites green | ops |
| 2 | `infra\host\Clear-OrbitScanFinds.ps1 -RunId 9e9de74d0a80` (dry run), then `-Apply` | 1 | ops |
| 3 | `Import-OrbitZabbixTemplates.ps1` (template for `orbit.neighbors`) | 1 | ops |
| 4 | Publish agent 0.2.4, roll out to WIN-OBU4J742GQC | 1 | ops |
| 5 | Turn the network scan back on (all networks; the user said yes) | 4 on the agents | ops |
| 5c | Tick "Trading PC" on DESKTOP-1SN61KF (new per-device flag; market-hours power rule) — the user OK'd dashboard changes on their behalf | 1 | ops |
| 5a | Deploy the Agent releases commit (signed release bundles; Orbit Setup checks the installer's signature) | Build session: releases committed + pushed | ops |
| 5b | First release upload test: build + sign the bundle on the host, upload it in Agent updates, check the history and the installer download | 5a | ops |
| 6 | Trader PC and this PC: admin reinstall with the PSK installer zip | — | user |
| 7 | `Set-OrbitZabbixPsk.ps1 -Mode psk-only` | 6 | user (refused for the sessions) |
| 8 | MeshCentral + dashboard 2FA; delete the stale WIN-OBU4J742GQC node in MeshCentral; decide on "motorola edge 4" | — | user |

## File claims (build session and its helpers; remove your row when committed)
| Area / files | Owner | Since |
|---|---|---|
| Phase 2b foundation and integration: models / migration 0015, permissions, main.py, App.tsx + nav, jobs.py, mesh/, app_settings, docs/project/* (except this board), CLAUDE.md, agent 0.2.4 collectors from the finished PC-data helper, agent/setup + web/setup-site + setup build scripts from the finished installer helper | `orbit-b5` (lead) | 2026-09-30 |
| Setup server side (helper finished; files now with the lead until committed): backend app/setup.py, routers/setup.py, install_codes.py, agent_installer.py, devices.py, remote.py, tree.py, `sync_hosts` in providers/zabbix.py; frontend pages/get, install-codes, pending, install-agent-dialog, components/device-assignment-card, lib/setup.ts | `orbit-b5` (lead) | 2026-09-30 |
| Reports + controls (helper finished; files with the lead until committed): backend routers/reports, compliance, messages, updates, app/reports, messages, windows_updates, fleet_security, risk; frontend pages/work-hours, app-usage, compliance, messages, windows-updates, security, lib/reports, messages, windows-updates | `orbit-b5` (lead) | 2026-09-30 |
| Scan fix (helper finished; files with the lead until committed): backend app/discovery*.py, routers/discovery.py; agent/collectors/neighbors.ps1, agent/zabbix/*, infra/zabbix/orbit-windows-template.yaml; infra/host/Clear-OrbitScanFinds.ps1, infra/vm/orbit-clear-scan-finds.sh | `orbit-b5` (lead) | 2026-09-30 |
| Live-QA fixes from the ops check: lead did 1–5 (screenshots.ts, disk-health-card, staff, power-menu, power.py "Trading PC" + migration 0015); helper does 6–10: pages/power-schedules.tsx, components/remote-settings-card.tsx, pages/settings.tsx, the Remote menu, Jobs pages, device-picker, routers/jobs.py `control_devices` | `orbit-b5` + helper "live-QA" | 2026-10-01 |
| **Agent releases** (upload a signed release bundle in Admin → Agent updates, release history with installer zips, "use for new installs"): backend agent_updates.py + routers/agent_updates.py + agent_installer.py + setup info, frontend pages/agent-updates.tsx, infra/tools/New-OrbitRelease.ps1 (new) + New-OrbitInstallerZip.ps1 + New-OrbitSetupExe.ps1, agent/setup (Setup checks the installer's signature), docker-compose (new `orbit-releases` volume), docs/setup/07-agent-updates.md. Being built now by a helper in a separate worktree (`..\Orbit-releases`); merged and committed after the Phase 2b push | `orbit-b5` helper "releases" | 2026-09-30 |

## Log (newest first; one line per finished item)
| When | Who | Done |
|---|---|---|
| 2026-09-30 | orbit-b1 | Backups: the VM's 5 nightly backups pulled to `C:\Orbit-Backups\backups` (checksums OK; C: because E: is filling). Restore test of 30 Sep 01:33 into a throw-away local PostgreSQL: orbit.dump (6 devices, 48 logons, 59 audit rows, migration 0012) and zabbix.dump (417 hosts, 18 609 items) OK. Daily pull task needs the user's Windows password (`Pull-OrbitBackup.ps1 -RegisterTask -Destination C:\Orbit-Backups\backups`). BEFORE-ROLLOUT row 5: copy to another machine still open. |
| 2026-09-30 | orbit-b1 | Helpers done (read-only): Phase 1 demo pack (31 screenshots + demo-script.md in the ops scratch folder); live QA of Phase 2 — 10 bugs sent to orbit-81 (top: no Screenshot button / Disks card on rdp_client PCs; "Available from phase 2" labels in Staff). |
| 2026-09-30 | orbit-b1 | New user request passed to orbit-81: Releases tab in Agent updates (upload a build signed on the host — the server never signs; full release history; installer download per version; "use for new installs"). Auto-update itself already works. |
| 2026-09-30 | orbit-b1 | Created this board at the user's request. |
| 2026-09-30 | orbit-b1 | Network scan turned on (user: "yes for all networks"), found 484 false devices (NAT), turned off again; bug handed to orbit-81. |
| 2026-09-30 | orbit-b1 | Deployed `767a4c9`; MeshLink + MeshTls OK; published 0.2.3, rolled out to WIN-OBU4J742GQC (updated); PSK zip 0.2.3 uploaded; dashboard clean-up done. |
| 2026-09-30 | user | Ran `Set-OrbitZabbixPsk.ps1 -Mode both`. |
