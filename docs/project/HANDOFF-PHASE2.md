# Orbit — handoff to Phase 2 (Control)

*Written 2026-09-28, at the end of Phase 1. Kept for its rules (§3) and as history.*

> **Status 2026-10-01: this handoff is done.** Phase 2 steps 0–6 are live since 2026-09-30; Phase 2b and Agent releases since 2026-10-01 (deployed `7ceeac1`, agent 0.2.5). Phase 2 closes after the live check on real PCs and the demo. **A new session starts at `COORDINATION.md`, then `PROGRESS.md`.** §3 (how we work, the cheat sheet) still applies; §4–§6 below are marked with what happened.
>
> *Status 2026-09-28 (evening):* the §5 backlog and §6 step 0 (security prerequisites) are done in `main`; see `PROGRESS.md` for the live steps left and `PHASES.md` for the Phase 2 plan with days. The control features wait for the user's "start".

## 1. Read first, in this order
0. `docs/project/COORDINATION.md` (added 2026-09-30): who does what, the live lock, file claims, the live state and the queue of live steps.
1. `CLAUDE.md` (repo root): the full working context and the user's rules.
2. `docs/project/PROGRESS.md`: "Right now", "Next steps", the requirements table and the latest Log rows.
3. `docs/project/PHASES.md`: the phase plan agreed with management.
4. `docs/security-review.md`: what is protected and what is left (several items matter once Orbit can control PCs).
5. `docs/project/BEFORE-ROLLOUT.md`: testing shortcuts to undo before the department rollout.
6. `docs/project/DECISIONS.md`, `docs/project/REPO-MAP.md`, `docs/api-contract.md` as needed.

## 2. State at handoff (2026-09-28)
- **Phase 1 (Monitoring) is closed from the software side.** See section 5 for the audit verdict. The live system is `orbit-test` (VirtualBox VM on the host WIN-OBU4J742GQC), `https://192.168.5.67:8443` or `https://orbit:8443`, user `admin` (test password; see BEFORE-ROLLOUT).
- **Real devices:** WIN-OBU4J742GQC (host; a Windows Server desktop used by 3 people over RDP; should be typed Shared PC), DESKTOP-1SN61KF (the trader PC, still agent 0.1.0), DESKTOP-EGCKPSS and DESKTOP-E7RVTJK (agentless, found from RDP sessions), `orbit-vm` (the VM itself, approved by mistake: to be retired).
- **Agent:** 0.2.2 is current (signed; key id `3ae7a2c9a01a78c3`). 0.2.1 and 0.2.2 are published but not rolled out yet: rolling out is the user's click in Admin → Agent updates. The installer zip `Orbit-Agent-Installer-0.2.2.zip` is in the user's Downloads and on the server (device page → "Install agent").
- **Tests at handoff:** backend 456, frontend unit 161, Playwright ~100, agent collectors ALL OK, updater 38/38, hardening 26/26, live Selenium smoke 17/17. `main` is pushed; the live VM runs `main`.

## 3. How we work (short; details in CLAUDE.md and the memory files)
- Reply in simple English (the user may write Hinglish). Short lists and tables. Everything in the repo in English. Never write "Claude" anywhere, no co-author line.
- Commit in plain language and push to the private repo `white-venom/orbit` after every piece of work. `main` gets only green commits; snapshot work in progress to a `wip/phase2` branch (temporary GIT_INDEX_FILE + `git commit-tree` + force-push; see the memory note on the repo).
- After every task, update `docs/project/` (PROGRESS: Right now, Next steps, a dated Log row; PHASES, DECISIONS, REPO-MAP when relevant; BEFORE-ROLLOUT for any testing shortcut).
- **Live data** on the dashboard (approve, retire, change type, add lines…) is changed by the user in the UI — give a short click list. Never call `/api/auth/logout` with the admin account (it ends the user's browser session too). Read-only API checks are fine (count logins: a wrong password counts toward lockout).
- **Admin rights** on the host are the user's: never use the Windows admin password; give the user the exact command to run.
- The host is also an RDP server in use: never cause a reboot or a network drop.
- Parallel helpers: about 3–4 at a time, each with clear file ownership; the lead runs the full suites once, fixes cross-helper breakage, commits. Esc from the user stops all helpers.

### Command cheat sheet (host PC, from the repo root)
| What | Command |
|---|---|
| Deploy `main` to the VM | `powershell -File infra\host\Update-OrbitVM.ps1` (`-SkipUiBuild` for backend only) |
| Re-import Zabbix templates + API rights | `powershell -File infra\host\Import-OrbitZabbixTemplates.ps1` |
| Live DB summary (read-only) | `powershell -File infra\host\Get-OrbitLiveStatus.ps1` |
| Zabbix items + discovery rules of a host | `powershell -File infra\host\Get-OrbitZabbixItems.ps1 -HostName <name>` |
| Publish a signed agent update | bump `agent\VERSION` (+ the two defaults in OrbitCommon.ps1 / Install-Orbit.ps1), commit, then `infra\tools\Publish-OrbitAgentUpdate.ps1 -Passphrase <SecureString> -Notes '…'` |
| Agent release (the usual way since 2026-10-01) | bump `agent\VERSION` (+ the two defaults), commit → `infra\tools\New-OrbitSetupExe.ps1` (the tray app) → `infra\tools\New-OrbitRelease.ps1 -Notes '…'` → upload `%USERPROFILE%\Orbit-releases\Orbit-Release-<v>.zip` in Admin → Agent updates → Releases (`docs/setup/07-agent-updates.md`) |
| Orbit Setup on the server and the public page | `infra\tools\New-OrbitSetupExe.ps1 -Upload`, or `-UploadOnly $HOME\Downloads\Orbit-Setup-<v>.exe` for a file already built; `infra\tools\Publish-OrbitSetupSite.ps1` (Vercel) |
| Installer zip (+ upload for the dashboard download) | `infra\tools\New-OrbitInstallerZip.ps1 -Upload [-Force]` (Orbit Setup refuses a zip that isn't part of a signed release) |
| Purge a bad network-scan run | `infra\host\Clear-OrbitScanFinds.ps1 -RunId <id>` (dry run), then the same with `-Apply` |
| MeshCentral checks (read-only) | `infra\host\Test-OrbitMeshTls.ps1`, `infra\host\Test-OrbitMeshLink.ps1` |
| Zabbix PSK (the user runs it) | `infra\host\Set-OrbitZabbixPsk.ps1 -Mode both` / `-Mode psk-only` |
| Checks | backend `pytest -q`, `ruff check .`, `ruff format --check .`, `alembic heads` (one head); frontend `npx tsc -b --noEmit`, `npx eslint .`, `npx vitest run`, `npx vite build`, `npx playwright test`; agent `agent\tests\Test-Collectors.ps1`, `Test-Updater.ps1`, `Test-AgentHardening.ps1`, `Test-SetupBuild.ps1`; `infra\tools\Test-ScriptParameters.ps1`; live smoke `frontend\e2e-selenium` with `ORBIT_E2E_URL=https://192.168.5.67:8443 ORBIT_E2E_INSECURE=1` |

## 4. Phase 1 items that stay open (they wait on the office or the user; run them alongside Phase 2)
| Item | Waiting on | Status 2026-10-01 |
|---|---|---|
| Roll out agent 0.2.2 (host first: closes the local Zabbix agent port on a shared RDP server) | User click, Agent updates | ✅ superseded: the host runs 0.2.5 (signed release, tray app) |
| Trader PC: reinstall with 0.2.2 (0.1.0 has no updater or line checker); check it can ping the trading gateways | User | ⏳ still open, now with the 0.2.5 installer (Orbit Setup or the zip; `COORDINATION.md` queue step 6) |
| The 5 trading lines (Share India 192.168.22.1 Airtel / 192.168.28.1 Tata, CNB Finwiz 192.168.71.1 Airtel / 192.168.75.1 Tata, BSE colo 192.168.10.1) with a checker PC that reaches them | A PC on the trading network | ⏳ |
| Firewall stats + per-site data (traffic logs) | Firewall logins; FortiGate/Sophos count; Sophos model | ⏳ |
| Network scan for agentless devices (built, off on live) | User's OK to scan 192.168.5.x / 72.x every 30 min | ✅ OK given 2026-09-30; on since 2026-10-01, built from the agents' ARP tables (the VM's own scan stays off) |
| Clean-up: retire `orbit-vm`; host → Shared PC; networks 5.x Office, 72.x Trading; approve DESKTOP-E7RVTJK | User, in the UI | ✅ done 2026-09-30 |
| A 3rd test PC; the outside check of the 15 static IPs (a branch PC + the IP list) | User / office | ⏳ (the ops session builds 2 lab VMs for tests meanwhile) |
| Security live steps: Zabbix PSK, remove the root CA from test PCs, MeshCentral 2FA, syslog/trap source limits | `docs/security-review.md` "Live steps" | 🔨 PSK `-Mode both` done 2026-09-30 (`psk-only` after the reinstalls); MeshCentral certificate check on; the rest ⏳ |
| Phase 1 demo to management | User | ⏳ |

## 5. Phase 1 audit verdict (2026-09-28)
**Green flag for Phase 2 from the software side.** Two read-only audits of the live dashboard with real PCs (21 pages, 1440 + 375 px, light + dark): 0 console errors, 0 failed requests, no page-level sideways scroll, 0 colour-contrast problems, numbers agree across pages. Of the ~20 fixes of 2026-09-28, 17 passed on real data; the rest were fixed at handoff (below) or need data the office hasn't provided yet.

Requirements in Phase 1 scope — state on the live system:
| Req | State |
|---|---|
| 1, 2, 3, 9, 13, 19 (up counts, RDP hosts, users, sessions, uptime/last used, apps per session) | ✅ live on real data |
| 4 (network usage) | ✅ live speed + data used per PC; per site waits for firewall logs |
| 5, 8, 11, 12, 24, 25 (hardware/software, IPs, internet status, open ports, login history, WU/AV) | ✅ live; Windows activation arrives with agent 0.2.2 |
| 6, 14, 15, 18 (types, auto-add, staff rights, Branch → Room → PC) | ✅ live; the network scan is built but **off** until the user OKs it |
| 10 (firewall stats), 20 (switches) | ✅ built, tested with mocks · ⏳ need firewall logins / a managed switch |
| 26 (lease/trading lines) | ✅ built · ⏳ the 5 lines need a checker PC that reaches the gateways |
| 22, 23 (hardware / software change data) | ✅ collected; alerts are Phase 5 |

Fixed at handoff (from the second audit): Security no longer advises turning off Remote Desktop on a PC that hosts other people's RDP sessions (it gets the Shared PC rules); the RDP host tile no longer shows "CPU 0.0 %" per user when agents don't measure it yet; the data-used chart says "Sep" not "Sept"; the branch tree's red dot counts only really-offline devices (new `offline` count on `/api/tree`).

**Phase 2 backlog from the audits (small; fix early in Phase 2):** ✅ all fixed on 2026-09-28 (`PROGRESS.md` log, "Phase 1 audit backlog").
- An RDP-connected PC's "last seen" ignores login history (DESKTOP-EGCKPSS shows "3d ago" although Pankaj unlocked from it today): also use the latest logon whose source is that PC.
- The RDP session client IP is what the client reports (DESKTOP-E7RVTJK shows 192.168.0.70, while its unlocks come from 192.168.72.5): prefer the logon event's source IP; the Install agent dialog should show both Orbit addresses when unsure.
- The host's CPU history has a 34-hour hole (26 Sep 21:00Z → 28 Sep 07:00Z) and the offline event came late: check the offline/stale detection (agent.ping history in Zabbix for that window).
- Tables still wider than their card at 1440 px: Devices (by 9 px), Pending (Serial cut; Windows / User / Last seen hidden), Locations, the Software tab.
- Login history: two "Reconnected" rows 17 s apart; a logon and logoff in the same second on the trader PC; "Failed logon · Console" for a user who only works over RDP (check whether these are RDP unlocks).
- Small: Internet usage → Top data users rows not links; agent update notes cut without a tooltip; the Overview top-user line runs "Network purpose not set 36.7 GB" together; the retired device still shows an "Unknown" badge; a pending device's page doesn't say it is waiting for approval; three different labels for "no client PC" ("Console (at the server)", "At this machine", "At the machine") — pick one; `orbit-vm` "Build" row blank.
- "7 days" / "30 days" data used equals today on new PCs: say "since <first day>" when history is shorter than the range.

## 6. Phase 2 (Control): scope and proposed plan
> **What happened:** steps 0–6 were built on 2026-09-28/30 and are live since 2026-09-30; Phase 2b followed (live 2026-10-01). The open questions below were built with the suggested defaults (`DECISIONS.md` 2026-09-30). Screenshots use design (a), a SYSTEM script through MeshCentral, so no agent update was needed. Step 7 (live check and demo) is open: `PHASES.md`.

Scope (from `CLAUDE.md` / `PHASES.md`): remote access, screenshots, restart/shutdown/wake-on-LAN, scheduled shutdown, bulk install/scripts, staff roles and permissions, audit log; views for login history, Windows Update/antivirus status and disk health.
**Already done early (Phase 1):** staff roles + scope, audit log, login history, Windows Update/antivirus views, low-disk warning, "Open RDP" for servers and shared PCs.

Proposed order (discuss with the user, then build; each step ends with tests and a live check):
0. **Security first — before any control action goes live** (from `docs/security-review.md`):
   - MeshCentral: turn the agent certificate check back on (`ignoreAgentHashCheck` off) with a fixed certificate for `mesh.orbit` (item N1, option A; test on 1–2 agents first). Turn on 2FA for MeshCentral admin accounts.
   - Device takeover: `sync_hosts` must never silently move an approved device to a second Zabbix host that claims the same `device_key`; raise a "duplicate device" event; never auto-overwrite `mesh_node_id` / `primary_ip` from an unverified host.
   - Step-up confirmation (own password, or TOTP for super admins) for control actions and for one super admin changing the other.
   - New rights: e.g. `remote.view`, `remote.control`, `power`, `scripts.run`, `software.install` — scoped by branch/room; every action audited with target and result.
   - Zabbix PSK switch-over (`Set-OrbitZabbixPsk.ps1 -Mode both` → reinstall/upgrade → `psk-only`).
1. **MeshCentral integration layer (backend):** a service account + login tokens; device ↔ node by `mesh_node_id` (agent ≥ 0.2.1 reports it); node online state; MeshCentral's control protocol (see `meshctrl.js` in the MeshCentral repo). Staff never get direct MeshCentral accounts.
2. **Remote access (req 7, 16):** "Remote" button on PCs → MeshCentral desktop / terminal / files through a short-lived login for that node only; "Open RDP" stays for servers. Ask the user: should staff PCs show a consent prompt or a notification?
3. **Screenshots (req 17):** MeshCentral has no screenshot API (issue #6884). Spike two designs: (a) MeshCentral runs a capture script as the logged-in user that uploads to a one-time Orbit URL; (b) the Orbit session helper takes it on request (one per RDP session). Pick the simpler reliable one.
4. **Power (req 21, 28):** restart / shut down / sleep via MeshCentral; wake-on-LAN needs a sender on the same subnet (the VM is behind NAT) — use a MeshCentral agent on the LAN as relay. Warn logged-in users; refuse RDP servers with active sessions unless forced; **never during market hours on trading PCs** unless forced. Scheduled shutdown per group with exceptions.
5. **Bulk install and scripts (req 28):** a script library (PowerShell) and software packages (MSI/EXE + silent arguments) in Orbit's file store; run on selected devices/groups via MeshCentral; per-device results and progress; confirmation + audit.
6. **Disk health (req 28):** physical disk health from the inventory (`physical_disks`: health/operational status, predictive failure) as a view; alerts come in Phase 5.
7. **Phase 2 demo.**

Open questions for the user before/while building Phase 2:
- Consent prompt/notification on staff PCs for remote sessions?
- Who may restart/shut down which PCs; scheduled shutdown times; PCs that must never be switched off (trading PCs, RDP servers during market hours)?
- Which software will be installed in bulk; is there a file share? Is there Active Directory; are staff local admins?

## 7. Known limitations / tech debt
- Per-PC "data used" counts all traffic on the network cards (office, RDP, market data), shown split by network purpose; exact internet-only per site needs the firewall logs.
- Exchange holidays aren't modelled (a weekday holiday counts as a market day).
- The main JavaScript bundle is ~750 kB (the chart library now loads with the Overview); lazy-load the chart components.
- `infra/probe/` (cloud proxy) is only a fallback; the outside check runs from a branch PC.
