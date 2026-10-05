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
| `orbit-ba` (was `orbit-b5`, `orbit-81`; names change when a session restarts) | **Build** — Phase 2 / 2b code | The repo: all edits and commits to `main`; its helpers | 2026-09-30 |
| `orbit-b9` (was `orbit-8f`, `orbit-b1`) | **Ops** — live steps on the user's behalf | The live system (deploys, live checks, agent publish/rollout, VM settings); this board | 2026-09-30 |

## Live lock (one live action at a time)
| Held by | What | Since |
|---|---|---|
| — (free) | | |

## Live state (what is true on the live system now)
| Item | State | Updated |
|---|---|---|
| Deployed code | **`af93f33`** = the 0.2.6 batch `158916e` + docs (migration 0016; `Update-OrbitVM.ps1 -Ref af93f33`); health reports version 0.2.6. Phase 3 work in the build session's working tree is **not** deployed | 2026-10-04 12:25 |
| Dashboard | `https://192.168.5.67:8443` healthy (health ok, page served); MeshLink + MeshTls OK. On a lab PC: Screenshot ✅, Message ✅ (new prefix), Script "Show free disk space" ✅ | 2026-10-01 16:55 |
| Scripts library | "Show free disk space" added (id 1, PowerShell, SYSTEM, 60 s), user OK'd — demo step 11 | 2026-10-01 16:55 |
| Agents published | Signed releases **0.2.6** ("used for new installs", uploaded 4 Oct) and 0.2.5; older 0.2.1–0.2.4 over SSH. Bundles on the host: `C:\Users\SUJEET\Orbit-releases\Orbit-Release-0.2.6.zip` / `-0.2.5.zip` (hold the Zabbix key; keep on this PC). 0.2.6 was built from a clean `git archive af93f33` in `C:\Users\SUJEET\Orbit-build-026` (the main tree has Phase 3 edits) | 2026-10-04 12:25 |
| Agents on PCs | WIN-OBU4J742GQC **0.2.6** (rollout #5, updated 4 Oct 12:24, no restart; the tray icons switch to 0.2.6 at each user's next sign-in); lab PCs ORBIT-LAB-02/03 0.2.6, LAB-01 0.2.5 (back on Pending after retire, test E2); DESKTOP-1SN61KF 0.1.0 (needs an admin reinstall; marked **Trading PC**) | 2026-10-04 12:30 |
| Installer on the server | `Orbit-Agent-Installer-0.2.6.zip` (from release 0.2.6, with the Zabbix PSK key) + **`Orbit-Setup-0.2.6.exe`** (SHA-256 `db16a627…`, same file on `/get` and the public page https://orbit-setup-taupe.vercel.app). Setup 0.2.5 still installs but can no longer send a PC's details (HTTP 426, clear message) | 2026-10-04 12:25 |
| Zabbix encryption | PSK mode **both** (the user ran it); `psk-only` after both PCs are reinstalled | 2026-09-30 |
| MeshCentral | Agent certificate check **on** (Test-OrbitMeshTls OK); Orbit acts as `user//orbitadmin`; 1 of 4 devices linked | 2026-09-30 |
| Network scan | **On, agent mode** (`ORBIT_DISCOVERY_SOURCES=agents`, every 30 min, all networks): built from the agents' neighbour tables, no probe from inside the NAT'd VM. The false run `9e9de74d0a80` was purged (457 rows deleted after a DB backup; 27 kept because they answered a name query). First pass 1 Oct 13:12: "no neighbour table yet" (expected) | 2026-10-01 |
| **Host disk E: (the VM's disk)** | **208 GB free on 5 Oct 10:13** (someone cleared the captures). Earlier: 44 GB on 1 Oct; captures add ~3.4 GB/hour on market days: `E:\nsedata\raw\*.cap` (MCX/NSE market-data captures by another program on the host, since 28 Sep; not Orbit's — don't touch). Orbit's VM (`E:\Orbit-VM`, 12.9 GB) pauses when E: is full. User told; possible move of the VM to C: (114 GB free) after hours. Host: no WHEA errors or crashes in 30 days; clean Windows restart 30 Sep 09:20 (VM auto-started) | 2026-09-30 16:40 |
| **Test lab (ops)** | Building 2 Windows test PCs as VirtualBox VMs under user sujeet: `ORBIT-LAB-01` + linked clone `ORBIT-LAB-02` (Windows 11 IoT Enterprise LTSC 2024 evaluation, 2 GB RAM / 2 vCPU each, NAT only, disks in `C:\Orbit-Lab`, never on E:). Guard: no start if the host keeps < 3 GB free RAM; run only while testing. Bugs found → `orbit-ba`. **Now (paused for the demo):** only **ORBIT-LAB-02** runs (demo PC, 0.2.6, Lab room, id 538). Off: LAB-01 (Pending, id 537), LAB-03 (id 540; 3 GB RAM, D: disk, 2nd NIC from tests C1/C5), LAB-04 (E3 clone of LAB-02, not in Orbit as its own device), ORBIT-LAB-LNX (Ubuntu 24.04.5, snapshot `clean-ubuntu`, SSH 127.0.0.1:22223). Host was restarted by Windows Update 5 Oct 00:47, so lab VMs don't autostart. Tools + test plan in `C:\Orbit-Lab` (`orbit_api.py`, `Invoke-OrbitLab.ps1`, `TEST-PLAN.md`). Lab disks use **49 GB of C:** | 2026-10-05 10:30 |
| Dashboard data | `orbit-vm` retired; WIN-OBU4J742GQC = Shared PC; networks named Office / Trading; DESKTOP-E7RVTJK approved; "motorola edge 4" (a phone RDP client) waits in Pending for the user | 2026-09-30 |

## Queue of live steps (in order; the ops session runs them when the build session says the commit is pushed)
| # | Step | Waits for | Who |
|---|---|---|---|
| 1–5c | ✅ Done 1 Oct (deploy f1006e4, purge, templates, 0.2.4, discovery on, Trading PC) — see Log | — | ops |
| 5a–5d | ✅ Done 1 Oct (deploy 78679e8, release 0.2.5 uploaded, Setup EXE uploaded unchanged, 0.2.5 on the host; 5d not needed — no template change) — see Log | — | ops |
| 6 | Trader PC: install Orbit 0.2.5 (Orbit Setup or the 0.2.5 installer zip, as admin). This PC: admin reinstall with the 0.2.5 installer zip (adds the PSK key; auto-update doesn't) | — | user |
| 7 | `Set-OrbitZabbixPsk.ps1 -Mode psk-only` | 6 | user (refused for the sessions) |
| 8 | MeshCentral + dashboard 2FA; delete the stale WIN-OBU4J742GQC node in MeshCentral; decide on "motorola edge 4" | — | user |
| ▶ | Demo pause (5 Oct 10:25) **lifted ~15:40** — the user said the demo is done (relayed by orbit-ba). Rows 9–13 running | — | ops |
| 9 | Lab E3 (imaged PC): finish + report. So far: a clone of an installed PC keeps the computer name, the Zabbix `HostMetadata key=` of the original, the update id and the Mesh identity → Orbit shows ONE device whose serial flips between the two PCs (538 showed LAB-04's serial). Then rename LAB-04 and see if Orbit splits them | resume | ops |
| 10 | Phase 3 lab clone: fresh clone of `clean-windows` → Orbit 0.2.6 via Setup → approve → snapshot `before-policy` (for agent 0.3.0) | resume | ops |
| 11 | Linux agent on ORBIT-LAB-LNX (from snapshot `clean-ubuntu`) and 0.3.0 on the Phase 3 clone — when orbit-ba sends a tested commit on `main` (not `wip/phase3-linux`) | 9–10 + commit | ops |
| 12 | Phase 5 research (n8n, Telegram, WhatsApp, email, Sheets, escalation) → `C:\Orbit-Lab\research\phase5-n8n-research.md` + summary to orbit-ba (helper stopped for the demo) | resume | ops |
| 13 | Trim C: (lab uses 49 GB): revert LAB-01 to `clean-windows`, delete LAB-04 after E3; keep C: ≥ 30 GB free | resume | ops |
| 14 | **Next batch (after the demo), user decisions 5 Oct:** login "Remember me" (ORBIT_REMEMBER_DAYS 7, super-admin "Allow Remember me") + show-password eye **on every password field** (user, 5 Oct: settings, set-password, staff, step-up dialog, firewall secret, SNMP fields — list sent to orbit-ba); install codes **stay** (the user reversed the no-code idea; only the public page won't mention codes); Pending "Requested" time + search + one-click approve; screenshot reasons; MCX 23:55 Nov–Mar; QA-0.2.6 fixes; helper relaunch; Phase 3 (report-only) + agent 0.3.0; Linux agent; retention; new public page design. Deploy order: deploy `-Ref <commit>` → build + upload Setup EXE + release 0.3.0 from a clean `git archive` export → republish the public page → lab tests (0.3.0 on the Phase 3 clone, Linux on ORBIT-LAB-LNX) → check the login page | orbit-ba tested commit on `main` + user's resume | build → ops |

## File claims (build session and its helpers; remove your row when committed)
| Area / files | Owner | Since |
|---|---|---|
| Phase 3 · Windows agent policy engine (agent 0.3.0): agent/policy/**, collectors/policy.ps1, orbit.conf, orbit-windows-template.yaml (orbit.policy item), Install-Orbit.ps1 (policy task), agent tests, docs/zabbix-items.md (policy section). Contract: docs/policy-contract.md | `orbit-b5` helper "P3 agent" | 2026-10-04 |
| Phase 3 · backend + dashboard: restrictions.py, routers/restrictions.py, models (new tables) + migration 0017, permissions (3 rights), main.py, SEPARATELY_READ_KEYS, Security tile, compliance sheets, seed, frontend Restrictions page + device card + nav | `orbit-b5` helper "P3 server" | 2026-10-04 |
| Linux agent · PC side: agent/linux/** (Python collectors, install-orbit-linux.sh), docs/setup/08-linux-agent.md | `orbit-b5` helper "Linux agent" | 2026-10-04 |
| Linux · server side: infra/zabbix/orbit-linux-template.yaml + setup scripts, providers/zabbix.py Linux mapping, type_guess, risk (Linux rules), power/scripts (Linux), installer download, New-OrbitLinuxInstaller.ps1, Linux-aware controls in the dashboard | `orbit-b5` helper "Linux server" | 2026-10-04 |
| Cleanup: L8 screenshot size, data retention (retention.py + loop + Settings card), faster work-hours / app-usage Excel | `orbit-b5` helper "cleanup" | 2026-10-04 |
| QA-0.2.6 bug 1: relaunch old session helpers + trays after an update: agent/updater/** (+ new SessionRelaunch), agent/helper/OrbitSessionHelper.ps1, tray self-restart, small call in Install-Orbit.ps1 | `orbit-b5` helper "relaunch" | 2026-10-04 |
| QA-0.2.6 bugs 2–21 (UI/backend fixes, small local edits across pages; no migration) | `orbit-b5` helper "QA fixes" | 2026-10-04 |
| Install codes STAY (user reversed the no-code change): restoring setup/install-codes/agent-installer routes, install dialog, /get page, lib/setup.ts, lib/install-agent.ts, Install codes page | `orbit-b5` helper "code restore (server)" | 2026-10-05 |
| Install codes STAY: restoring agent/setup/src/Setup/**, Test-SetupBuild.ps1, agent/setup/README.md, docs/setup/05 | `orbit-b5` helper "code restore (Setup)" | 2026-10-05 |
| Remote → Files: Orbit's own file explorer over the MeshCentral relay (files bridge, /devices/:id/files, fake mesh file system) | `orbit-b5` helper "files explorer" | 2026-10-05 |
| Login: Remember me + show-password eye (ops' request) | `orbit-b5` helper "login" | 2026-10-05 |
| Phase 3 finish: silent-after-drift alert, restriction data on the Compliance page, Linux out of Windows compliance rules | `orbit-b5` helper "P3 finish" | 2026-10-05 |
| Phase 3: "Ask IT for USB access" (tray menu, request token, requests tab, table in unreleased 0017) | `orbit-b5` helper "USB request" | 2026-10-05 |
| Linux leftovers (disk health texts, SSH logons, Linux on Agent updates, docs/zabbix-items.md) + session helper version on the Users tab | `orbit-b5` helper "Linux leftovers" | 2026-10-05 |
| web/setup-site/** (new night-sky design, no Questions, no-code wording; published with the no-code Setup), PC details "Signed in now" hint, MCX winter close | `orbit-b5` (lead) | 2026-10-05 |
| docs/policy-contract.md (Phase 3 agent ⇄ server contract), docs/project/*, CLAUDE.md | `orbit-b5` (lead) | 2026-10-04 |
| Bug fixes from the ops VM lab tests (any repo file; told to the board per fix) | `orbit-b5` (lead) | 2026-10-01 |

## Log (newest first; one line per finished item)
| When | Who | Done |
|---|---|---|
| 2026-10-05 | orbit-b9 | Windows Update restarted WIN-OBU4J742GQC at 00:47 (planned OS update); the Orbit VM came back by itself (health 0.2.6, MeshLink OK). E3 started (LAB-02 + its clone LAB-04 together: device 538 took the clone's serial — imaged PCs merge into one device), then **paused for the demo** at the user's request: LAB-04 powered off, Phase 5 research helper stopped; only LAB-02 runs. Queue rows 9–13 hold the paused work. |
| 2026-10-04 | orbit-8f | 0.2.6 batch finished: WIN-OBU4J742GQC on 0.2.6 (no restart). Lab (live data, lab PCs only): D4 PASS (7-Zip 23.01 MSI uploaded to Software, installed on LAB-03, shows in its software list), C2 PASS (simulated AnyDesk entry flagged critical), D6/D7 PASS (restart with 1-min warning, shutdown), E2 PASS (retired LAB-01 back on Pending by itself), L9 found (approved-before-inventory loses Setup details/consent; workaround re-run Setup; fixed in the build tree). Phase 4 firewall research done (scratch file, sent to orbit-b5). Live lock released. |
| 2026-10-04 | orbit-8f | **0.2.6 batch live** (user: "resume"; office closed): deployed `af93f33` (health 0.2.6, db ok); release 0.2.6 uploaded (used for new installs); Setup 0.2.6 on `/get` + public page (hash match); templates re-imported (longer timeouts) — all built from a clean `af93f33` export. Lab: F1 PASS (old Setup → HTTP 426 "too old", agent still installs), F2 PASS (new Setup sends details with identity), F3 LAB-02 → 0.2.6 by rollout (tray swaps at next sign-in), F5 PASS (clearing Trading PC needs step-up; warning on Overview), F6 PASS (LAB-02 details kept), L1/L2 fixed on a fresh PC, L4: 0 timeouts. Rollout #5 → WIN-OBU4J742GQC running (no restart). |
| 2026-10-01 | orbit-8f | **Deployed `4d7ba2a`** (user OK'd; `Update-OrbitVM.ps1 -Ref 4d7ba2a`; a first try stopped in step 4 because I had wrapped the call in `2>&1` — the re-run completed): health OK, page served, MeshLink + MeshTls OK. Added the "Show free disk space" script (user OK'd). Verified on ORBIT-LAB-02: Screenshot 1 picture ✅ (L5 fixed), Message "Orbit message from Super Admin: …" ✅, Script output ✅. ORBIT-LAB-01 shut down + retired for the demo; LAB-02 left running. Live lock released. |
| 2026-10-01 | orbit-b5 | **0.2.6 batch pushed: `158916e`** (security fixes B1–B9 + B12, scale-test query fixes, lab L1–L4; agent 0.2.6, migration 0016; backend 767 on SQLite + PG 16, Playwright 141, agent tests green). **Not for before the demo.** For the demo only the screenshot fix: deploy **`4d7ba2a`** with the new `Update-OrbitVM.ps1 -Ref 4d7ba2a` (pushed after 158916e) if the user OKs it. |
| 2026-10-01 | orbit-8f | Lab resumed (user's go): LAB-02 enrolled with Orbit Setup 0.2.5 + code (details/room/consent arrive once inventory does), both lab PCs approved into "Lab (test PCs)". Message PASS. **L5 (demo-critical): Screenshot fails on every PC** (RunInSession → Process.ExitCode throws; fix verified in the VM, backend-only). **L6: live Scripts library is empty** (demo step 11). L4 item timeouts (fixed in template, not imported). All sent to orbit-b5; hotfix deploy before the demo = user's decision. Live lock released. |
| 2026-10-01 | orbit-8f | Test lab first run: ORBIT-LAB-01 built (Windows 11 IoT LTSC eval), Orbit 0.2.5 installed from the release zip. PASS A5 (hosts → 192.168.5.67 from NAT 10.0.2.x; ports 10051/8443 reachable). Bugs L1 + L2 sent to orbit-b5 (fixed for 0.2.6). Lab paused for the demo; both VMs off; live system untouched (no deploy). |
| 2026-10-01 | orbit-8f | Test lab, dashboard side: room **"Lab (test PCs)"** (code LAB, id 2) added to the head office; install code id 1 "Ops test lab PCs" (5 uses, until 2 Oct 15:23 IST; the code is kept DPAPI-protected on the host). Live lock released. Lab devices get retired when testing ends. |
| 2026-10-01 | orbit-8f | Deployed `7ceeac1` backend-only (`-SkipUiBuild`): health OK, syslog OK, live smoke 17/17. Live lock released. |
| 2026-10-01 | orbit-8f | Tested `New-OrbitSetupExe.ps1 -UploadOnly` (ee7108a) on live with the existing `Orbit-Setup-0.2.5.exe`: upload OK, server SHA-256 `9c161e4d…` (unchanged, same as the public page). |
| 2026-10-01 | orbit-8f | Queue 5a/5b done: deployed `78679e8` (health/syslog/Mesh OK); `New-OrbitRelease.ps1` built + signed release 0.2.5 (reusing orbit-b5's tray build from 78679e8); uploaded in Agent updates → Releases (201, verified, used for new installs); `Orbit-Setup-0.2.5.exe` uploaded to the VM unchanged (same SHA-256 as the public page; no rebuild); 0.2.5 rolled out to WIN-OBU4J742GQC (updated in 6 min, tray running in all 3 sessions); live smoke 17/17. Live lock released. Next: 5d template re-import once PCs run 0.2.5 (done on the host). |
| 2026-10-01 | orbit-b5 | **Agent releases pushed: `78679e8`** (signed release bundles, Releases card, "Use for new installs", Orbit Setup checks signatures; new volume `orbit-releases`, no migration; agent 0.2.5 = first version with the tray app). Suites green: backend 745 on SQLite + PostgreSQL 16, Playwright 141, agent tests. Queue 5a can start. |
| 2026-10-01 | orbit-8f | Queue 1–5c done: deployed `f1006e4` (health OK, syslog OK, MeshLink + MeshTls OK, live smoke 17/17); scan purge (457 deleted, 27 kept, DB backed up); templates re-imported; agent 0.2.4 published (from a clean `f1006e4` export, no tray app) and auto-installed on WIN-OBU4J742GQC in 4 min; discovery on in agent mode; DESKTOP-1SN61KF marked Trading PC. Live lock released. |
| 2026-10-01 | orbit-b5 | **Phase 2b pushed: `f1006e4`** (Orbit Setup + tray, install codes, consent, agent 0.2.4 PC data, reports, messages, Windows updates, IP sort, staff rights, scan fix, live-QA fixes 1–10 incl. the "Trading PC" flag; migration 0015). Full suites green: backend 715 on SQLite + PostgreSQL 16, Playwright 139, agent tests. Queue step 1 can start. |
| 2026-09-30 | orbit-b1 | Backups: the VM's 5 nightly backups pulled to `C:\Orbit-Backups\backups` (checksums OK; C: because E: is filling). Restore test of 30 Sep 01:33 into a throw-away local PostgreSQL: orbit.dump (6 devices, 48 logons, 59 audit rows, migration 0012) and zabbix.dump (417 hosts, 18 609 items) OK. Daily pull task needs the user's Windows password (`Pull-OrbitBackup.ps1 -RegisterTask -Destination C:\Orbit-Backups\backups`). BEFORE-ROLLOUT row 5: copy to another machine still open. |
| 2026-09-30 | orbit-b1 | Helpers done (read-only): Phase 1 demo pack (31 screenshots + demo-script.md in the ops scratch folder); live QA of Phase 2 — 10 bugs sent to orbit-81 (top: no Screenshot button / Disks card on rdp_client PCs; "Available from phase 2" labels in Staff). |
| 2026-09-30 | orbit-b1 | New user request passed to orbit-81: Releases tab in Agent updates (upload a build signed on the host — the server never signs; full release history; installer download per version; "use for new installs"). Auto-update itself already works. |
| 2026-09-30 | orbit-b1 | Created this board at the user's request. |
| 2026-09-30 | orbit-b1 | Network scan turned on (user: "yes for all networks"), found 484 false devices (NAT), turned off again; bug handed to orbit-81. |
| 2026-09-30 | orbit-b1 | Deployed `767a4c9`; MeshLink + MeshTls OK; published 0.2.3, rolled out to WIN-OBU4J742GQC (updated); PSK zip 0.2.3 uploaded; dashboard clean-up done. |
| 2026-09-30 | user | Ran `Set-OrbitZabbixPsk.ps1 -Mode both`. |
