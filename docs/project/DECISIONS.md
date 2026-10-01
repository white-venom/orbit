# Orbit — decision log

*Newest first. Each entry records what was decided, why, and what else was considered.*

### 2026-10-01 · Agent releases: one signed bundle per version, uploaded in the dashboard, checked by Orbit Setup
- **What the user asked** (through the ops session): upload new agent builds from the dashboard, keep a release history with an installer per version, and choose which installer new PCs get.
- **One file per version**, `Orbit-Release-<v>.zip`, made on the host by `infra\tools\New-OrbitRelease.ps1`: `release.json` + `release.sig` (the same RSA key and scheme as the update packages' `manifest.sig`), the signed update package, and the installer zip. The private key never leaves the host; **the server only verifies**, with the trusted key(s) in the read-only agent-packages folder (`update-pubkey.txt`, plus `update-pubkey.previous.txt` during a key change), so nobody can add a key from the dashboard.
- **Upload:** super admins, "Confirm it's you", 300 MB at most, streamed to disk (a preflight call asks for the confirmation before the big body is sent), audited including refusals; zip members checked (names, paths, sizes). A version never changes: the same bundle again says "already uploaded", other content for that version gets 409.
- **Storage:** a new read-write volume `orbit-releases` (`/srv/orbit-releases`); the host-published folders stay read-only and are read first. Installer zips are never pruned now (`New-OrbitInstallerZip.ps1 -Upload` keeps every version). The nightly backup includes the uploaded update packages but not the installer zips (they carry the Zabbix PSK).
- **"Use for new installs"** (setting `agent.installer_version`, empty = newest) decides "Install agent", 1-hour links and Orbit Setup; a missing zip falls back to the newest with a warning on the page.
- **Orbit Setup checks the signature:** the trusted public key(s) are built into the EXE, and Setup refuses an installer zip without a matching signed release ("This installer package is not signed by IT…"). A compromised Orbit server can't hand PCs a different installer to run as admin. Consequence: rebuild Orbit Setup after a key change, and upload installers as releases (the old `-Upload` zips still work for the manual "Install agent" download).
- Considered: signing on the server (the key would sit on the machine that serves PCs, the very thing the signature protects against); only Setup's TLS pin (protects the connection, not a server that was taken over).

### 2026-09-30 · Phase 2b as built: install codes, consent, the new PC data, reports and rights
- **Every feature has its own switch on the Staff page** (the user's request): new rights `devices.install` (install codes, installer downloads), `power.schedule` (split from `power.control`), `messages.send`, `updates.install`, and three report rights `reports.work_hours`, `reports.app_usage`, `reports.compliance` (personal / sensitive data). Migration `0015` gives `devices.install` to everyone with `devices.manage` and `power.schedule` to everyone with `power.control`, so nobody loses anything.
- **Install codes:** 8 characters `XXX-XXX-XX` (Crockford base 32, 40 bits; typing ignores case, spaces and dashes), only the SHA-256 kept; valid for a time and a number of PCs; a code offers only the rooms its creator can manage and stops working when the creator loses the right. Rate limits never count per IP (VirtualBox NAT). Enroll counts one use in one conditional update; running Setup again on the same PC doesn't count twice.
- **Enrollment is applied once:** a pending PC gets all details and the consent, with its requested room preselected ("Approve to requested rooms"); an approved PC only gets the consent and details it lacks, never a new room. `alias` is shown next to the Windows name, which stays the identity for RDP matching. Consent text version `2026-09-30`; recorded consent turns the "prompt" remote-session mode into "notify".
- **Orbit Setup.exe / tray:** C# for .NET Framework 4 compiled by Windows' own `csc.exe` (no tools to install), unsigned (the user won't buy a certificate); its own small HTTP client over SslStream so it can send the name `orbit` while connecting to an IP and pin the Orbit root CA; the package holds the Zabbix key, so its run folder is always deleted; `details.json` (readable by users) is written by Setup only; the tray shows status from local facts and never talks to the network; "Change details…" re-opens Setup elevated.
- **New PC data (agent 0.2.4):** USB drives from the Partition/Diagnostic log (on by default; one plug-in counts once per 15 minutes); printers from the registry (Win32_Printer took 0.7 s); screen lock counts as on only when every signed-in user's screen locks; idle = the gaps between activity; the local-admin snapshot lives in `app_settings` (no extra table); the session helper restarts itself when an update replaces its script (from 0.2.4 on; older helpers keep running until the next sign-in). Also fixed: `[IO.File]::Replace(..., $null)` always failed in PowerShell (the null became ""), so every file swap in the agent failed up to 0.2.3 (stale Windows Update status, a logons cursor that never moved, a new helper file every 30 s).
- **Security status rules:** more than 2 local admins; screen lock off or later than 15 minutes (info on servers); an unencrypted disk is a warning, critical on a laptop; firewall off is a warning, critical when all three profiles are off. "Not reported" (older agents) is counted apart from "could not read".
- **Reports:** see-scope only, every Excel download audited, all Excel cells written as text (no formulas can run), a day on two PCs counts once. The compliance report prints to PDF from the browser.
- **Messages:** `msg.exe` as SYSTEM, jobs expire after 30 minutes, line breaks and double quotes are replaced because `msg.exe` can't show them (the preview shows exactly what the PC shows).
- **Windows Update install:** the Windows Update Agent API as SYSTEM, never restarts by itself, never installs feature upgrades or drivers; trading PCs are refused in market hours unless a super admin forces it; "restart after install" becomes a power job through the power rules (a follow-up loop, never forced).
- **Branch staff and new PCs:** a pending PC has no room, so scope rules hid it from everyone but full-scope admins. A PC whose Orbit Setup asked for a room in a staff member's scope now counts as in that scope while it waits (see, approve into their own rooms; other branches don't see it). Control actions still need an approved PC. Considered: letting only the code's creator approve (too narrow when that person is away).
- **Network discovery from the agents' ARP tables; the VM's own scan is off behind NAT.** The first live scan (run `9e9de74d0a80`) "found" 490 of 508 addresses and listed 484 unknown devices: the probe runs inside the VM, and VirtualBox NAT completes the TCP handshake (and may answer ping) for addresses that don't exist. Now the default source is `orbit.neighbors` (agent 0.2.4, every 15 min): one device per MAC across the approved PCs (pending PCs' tables are not read, so a new PC can't inject entries), known devices matched by MAC and IP, only "reachable" entries count as seen, 7-day expiry. The VM probe and Zabbix discovery rules are "active", off by default; a guard marks an implausible network unreliable and adds or retires nothing from it. The bad rows are **deleted, not retired** (a retired scan row keeps its IP hidden for good) by a backend command over SSH: dry run first, a database backup before deleting, and it refuses when anything else points at a row. Not chosen: bridged VM networking (needs the bridged driver on the in-use host, rejected before), the firewalls' ARP tables (good later; no firewall access yet), switch MAC tables (managed switches only, no IPs), ping sweeps from agents (noise that security tools flag).
- **Trading PCs on the office LAN (live QA):** the market-hours power rule only knew trading PCs by a trading-network address, but the trader PC sits on 192.168.5.x. A per-device **"Trading PC"** flag (Power menu, audited) now marks it. With no trading line entered, the rule uses every segment's hours (MCX until 23:30), not NSE only: a restart of a dealer PC in the evening session is the costlier mistake.

### 2026-09-30 · Phase 2b: an installer non-technical staff can use, consent once, more PC data
- **What the user asked:** a real installer window instead of PowerShell lines, with the PC's alias, branch, room and other details; easy sharing (a link that opens in a browser, and a pendrive); a one-time permission from the PC's user so the dashboard can do more.
- **Decisions (the user's answers):** alias, branch and room are required, user's name, department, asset tag and notes optional, all editable later (device page and the PC's tray icon); new PCs go to **Pending** first; consent covers both control (remote help, screenshots, restarts, installs) and more data (app usage, printers, USB history); sharing through Orbit's own page, a pendrive **and a public Vercel link** (the user prefers its short address).
- **How (lead's call):** one small `Orbit Setup.exe` (C# WinForms, built with the .NET Framework compiler that ships with Windows, no extra tools) that holds **no secrets**: an install code made on the dashboard (valid for a time and a number of PCs) unlocks the install, and the Zabbix PSK and the MeshCentral agent come from the Orbit server over HTTPS pinned to the Orbit root CA. That is why it may be public: without the office network and a valid code it does nothing.
- **Known limit:** an unsigned program downloaded from the web shows "Windows protected your PC" (SmartScreen). Files copied from a pendrive usually don't. A code-signing certificate (about ₹20–30k a year) removes it; optional.
- **More features chosen by the user (from 15 ideas):** compliance report, disk encryption, local admins, screen lock + firewall status, message to PCs, work hours per user, crash history, monitors and peripherals, Windows Update install, Wi-Fi vs cable. Not chosen now: clock drift, help button, startup programs / extensions, websites per user, pages printed.
- **Never, even with consent:** keylogging, reading chats or email, recording the screen all day (legal risk, staff trust).

### 2026-09-30 · Phase 2 control: how Orbit drives MeshCentral, and the defaults for the user's open questions
- **The user said "start" without answering the 4 open questions,** so each was built with the suggested answer as a default a super admin can change: remote sessions show a notice + bar on PCs and nothing on servers (per device type, Settings → Remote control); power actions are refused on hosts with users logged in, on trading PCs in market hours and on "never switch off" devices unless a super admin forces them, and warn the logged-in user 5 minutes first; the software library starts empty; wake-on-LAN is built and works per PC once its BIOS/network card allows it.
- **One MeshCentral account, short self-made login cookies.** The backend talks to MeshCentral's control WebSocket (`control.ashx`) inside the Docker network as one MeshCentral site admin, with cookies it signs itself with MeshCentral's login token key (AES-256-GCM, the format checked against MeshCentral 1.2.6's own code in both directions). The key is copied into `.env` by bootstrap **read-only from MeshCentral's database file**: `meshcentral --logintokenkey` would start a second MeshCentral that rewrites that file while the server runs. Only devices in the "Orbit" device group are used. Staff never get MeshCentral accounts.
- **Remote sessions are MeshCentral guest links** for one device (desktop, view-only desktop, terminal, files), valid 60 minutes, returned only to the person who asked and never stored or logged; "End now" removes them. `remote.view` gets a view-only desktop only, enforced on the server; MeshCentral's `desktopMultiplex` is on, because without it MeshCentral's server doesn't enforce view-only (only its page hides the input).
- **Every control action is a job** (`app/jobs.py`): one target per device with its own state, output and exit code; PCs that are off wait until the job expires (24 h; power jobs 30 minutes, so a PC off at 21:00 never shuts down the next morning). A device is controlled only through the MeshCentral node id its own Orbit agent reported (security review D1). Results are written one at a time and every round settles open jobs again (two PCs finishing together left a job "running" for ever in the first build).
- **Scripts run from a temp file** (a one-line PowerShell launcher sends the script base64-encoded, runs it in a child process): real exit codes and multi-line scripts (about 45 KB at most). A job keeps a snapshot of the script (body, version, SHA-256), so an edit never changes a queued job, and a retry of an edited script is refused.
- **Software installs:** super admins upload installers (≤ 2 GB, stored once as `<sha256>.<msi|exe>` in a backend-only volume, first bytes checked). Each PC downloads its package once with a one-time token over HTTPS pinned to the Orbit root CA, checks the SHA-256, installs silently as SYSTEM, and is skipped when the program is already installed. Uploads need no step-up (a 2 GB body is never sent twice); installs do.
- **Power:** a warned restart/shutdown runs Windows' own `shutdown.exe /t <seconds> /c "<message>"` as SYSTEM, so every logged-in user sees a countdown; without a warning MeshCentral's power action (2 shutdown, 3 restart, 4 sleep). Schedules run once a day at most 5 minutes late, never twice, never hours late; a run is claimed with one database update. A retry from the Jobs page re-checks the rules.
- **Screenshots without an agent update:** one SYSTEM script (through MeshCentral) lists the sessions, captures each active one inside it with that user's token (`WTSQueryUserToken` + `CreateProcessAsUser`), shrinks it to a JPEG and uploads each picture with the job's one-time token over the pinned HTTPS. Disconnected or locked sessions say "no picture". Kept 7 days. Considered: the session helper taking the picture on request (needs agent 0.2.3 on every PC first).
- **Disk health** comes from the agent's inventory (0.2.3: health, predictive failure on single-disk PCs, wear, temperature, errors); older agents show "Needs agent 0.2.3", never "OK".
- **Agent watchdog (the 34-hour silence):** the update check tells the updater `zabbix_stale` when the PC's Zabbix data is older than 20 minutes while the updater reaches Orbit; the updater then restarts Zabbix Agent 2, at most once an hour.
- **Alternatives:** a MeshCentral account per staff user (more accounts that can control every PC, rights to keep in sync); Zabbix `system.run` for scripts (remote commands on every agent); screenshots via the session helper (agent rollout first); storing installers in the database (hundreds of MB per row).

### 2026-09-28 · MeshCentral: agent certificate check back on with a fixed certificate for mesh.orbit; 2FA forced
- **What happened:** `ignoreAgentHashCheck: true` let MeshCentral sign whatever TLS certificate hash an agent reported, so a man-in-the-middle on the LAN could relay agent connections and send commands that run as SYSTEM (security review N1). It was set because Caddy's internal CA rotates the mesh.orbit leaf every few hours.
- **Decision (N1 option A):** a fixed RSA 2048 certificate for `mesh.orbit`, valid 2 years, signed directly by the Orbit root CA (Caddy's local root, not its short-lived intermediate). `infra/vm/orbit-mesh-cert.sh` makes it and renews it 60 days before expiry, or when the key, SAN or signing root changes. Caddy serves it for mesh.orbit only (`MESH_TLS_MODE=file`; `internal` on a fresh VM until the root exists). MeshCentral reads what Caddy really serves through the domain setting `certUrl: https://caddy:443/` (SNI comes from `settings.cert`, so no network alias). `ignoreAgentHashCheck` is false.
- **Checked in the source (MeshCentral 1.2.6 and MeshAgent):** agents verify the server's signature against the `ServerID` from their `.msh`, not the TLS certificate, so **no agent reinstall**. Relay tunnels (desktop, files) are pinned to the certUrl hash, which is why a rotating certificate plus certUrl alone would break remote desktop after each rotation.
- **Restarts:** bootstrap restarts MeshCentral only when its rendered config, the certificate or the mode changed (state file `/opt/orbit/meshcentral/.applied`). After a VM reboot MeshCentral may start before Caddy; it then rejects agents once and re-fetches the certificate (at most every 2 minutes), and the agents reconnect by themselves. Compose `depends_on` isn't used for this, because Docker ignores it when it starts containers at boot.
- **Rollback in one step:** `sudo orbit-mesh-hashcheck off` in the VM (kept across deploys through `MESH_AGENT_HASH_CHECK` in `.env`).
- **2FA:** `passwordRequirements.force2factor` is on now. In MeshCentral it only makes the web UI keep an account without 2FA on *My Account* until it enrols; it can't lock anyone out, and login tokens (for Orbit's Phase 2 service account) skip 2FA. `skip2factor` is not used: behind the NAT every browser has the same IP.
- **Alternatives:** option B (a separate agent port with MeshCentral's own TLS: one more port forward and firewall rule, agents must move); certUrl with Caddy's rotating certificate (breaks relay tunnels); waiting with force2factor until the admin enrolled (not needed, it can't lock out).

### 2026-09-28 · Step-up confirmation, control rights and the control guard rails (before any Phase 2 control feature)
- **Step-up ("Confirm it's you"):** `POST /api/auth/step-up` with the user's password, or a one-time 2FA code for a super admin who has 2FA on. It sets a 5-minute cookie `orbit_stepup` bound to the user, `session_version` and a hash of this browser's session cookie (session tokens now carry a random `jti`), so it dies with logout, a password change or another sign-in and never works in another browser. Wrong passwords and codes count towards the sign-in lockout. The check runs last, after rights, scope and validation, so nobody is asked for a password for something they may not do anyway.
- **Where it applies now:** creating or promoting a super admin and any real change to another super admin (plus an `admin_account_changed` warning event; password resets keep their own password check and also raise the event); agent-update actions that push code (create, rollback, resume, widen, reset identity; pausing or narrowing never asks); device identity decisions; every Phase 2 control action.
- **Dashboard:** one shared dialog for any request that answers `step_up_required`, then the request is sent again once. It mounts itself, so future control endpoints need no page code.
- **Rights:** `remote.view`, `remote.control` (replaces `remote.connect`; the old key is accepted on input for one release, migration `0013` renames stored rights), `remote.screenshot`, `power.control`, `scripts.run`, `software.install`. Editing the script and software library stays super-admin only, because those scripts run as SYSTEM on the PCs.
- **Guard rails (`backend/app/control.py`):** right → device visible (404) → approved (409) → **manage** scope (403; servers a branch only *sees* are refused) → step-up. One audit entry per device and action with the target and the result (ok / failed / refused + reason); refusals are audited too.
- **Alternatives:** a per-action password prompt (too many prompts for a batch of restarts); a token in a header instead of a cookie (readable by page scripts); TOTP required for staff (the user decided 2FA stays optional and super-admin only).

### 2026-09-28 · A second agent can no longer take over a device (security review D1)
- **What:** Orbit matched agents by `device_key` only, so a LAN device registering in Zabbix with a copied key was linked to the real device, and its IPs replaced the real ones ("Open RDP", and later remote control, would go to the attacker's PC).
- **Decision:** an approved or retired device never moves to another Zabbix host by itself. The second host becomes a **claim** (own table `device_identity_claims`, because the sync rewrites `hardware` every run) with one critical `duplicate_device` event per device and host; nothing is copied from it. A pending device may follow a new host only when its old host has been silent for 30+ minutes (a reinstall). `mesh_node_id` is set only while empty; a different value becomes a claim with a `mesh_link_changed` warning. A new primary IP on a server, RDP server or shared PC raises one `ip_changed` info event. An admin decides on the device page: keep the current agent (ignore the claim for good), move to the new agent, or accept the new MeshCentral link (`devices.manage` + manage scope + step-up, audited).
- **Known limit:** an agent that reuses the same Zabbix host *name* reports into the same Zabbix host. The Zabbix PSK switch to `psk-only` and the pinned MeshCentral link limit that.
- **Alternatives:** trust the newest reporter (the old behaviour); match on IP as well (DHCP changes and the VirtualBox NAT make it useless).

### 2026-09-28 · Phase 1 closed from the software side; Phase 2 starts with security prerequisites
- **What happened:** the user asked for a full Phase 1 audit and a green flag before Phase 2. Two read-only audits of the live dashboard with real PCs, all test suites green, every Phase 1 requirement checked against code, tests and live data (`HANDOFF-PHASE2.md` §5).
- **Decision:** green flag for Phase 2. The Phase 1 items still open depend on the office (firewall logins, a checker PC on the trading network, the network-scan OK, a 3rd test PC, the demo), so they run alongside Phase 2 instead of blocking it.
- **Order:** Phase 2 begins with the security items that matter once Orbit can control PCs: MeshCentral agent certificate check + 2FA, protection against a fake agent taking over a device record, step-up confirmation for control actions, fine-grained control rights, then the Zabbix PSK switch-over. Remote access, screenshots, power, scripts and installs build on that.
- **Alternatives:** wait for the Phase 1 demo and the firewall logins first (would stall for days on things outside our control); start control features first and harden later (remote control on an unverified MeshCentral channel is the biggest risk in the system).

### 2026-09-28 · "RDP hosts": shared PCs and PCs with remote sessions count like RDP servers
- **What happened:** on the live office the only machine people RDP into is WIN-OBU4J742GQC, a Windows Server desktop (shared PC). The Overview said "RDP servers 0 of 0" next to "RDP sessions 3", because only `rdp_server` hosts were refreshed and counted.
- **Decision:** one term everywhere, **RDP hosts** = approved rack RDP servers and shared PCs, plus any PC / server while someone from another machine is connected to it; the kinds are spelled out next to it ("20 RDP servers · 1 shared PC"). "RDP server" stays the name of the rack-server type. A PC / server records only sessions that came from another machine (they carry a client name), so a normal PC's console user never becomes an "RDP session"; RDP servers and shared PCs record all sessions (the console one says "At the machine", the one label used everywhere for a session or logon with no client PC since 2026-09-28).
- **Type stays the admin's:** a PC that looks like a shared PC (Windows Server, desktop chassis, several users) gets a hint with a "Change type" button, never an automatic change.
- **Per-user CPU:** the agent keeps the 60 s average from the previous run's sample, but takes a 1.5 s sample in the same run when that sample can't be used, and says why (`cpu_note`), instead of reporting nothing.

### 2026-09-28 · Data used: per PC from the network cards, per site from the firewall
- **What happened:** the user asked which PC uses how much internet, to sort by it, and to see per site how much data went where.
- **Per PC (agent counters):** the agent already sends every card's traffic (`net.if.in/out`, bits/s, 1-minute values, hourly trends). The backend turns them into bytes per device + card + IST day (`device_data_usage`, 400 days) every 15 minutes: trend average × the seconds the hour really has values for, the current hour from history, gaps longer than 3 intervals not filled in. Today and yesterday are recomputed (overwritten), so a run never counts twice. The list response only reads the stored totals (one query), never Zabbix.
- **Honest label:** the counters are **all** traffic of the cards: internet, but also RDP to the rack servers, file shares and, on the trading LAN, market data. Every card is matched to its Orbit network, so the UI shows the split per purpose ("Trading 38 GB · Office 1.2 GB") and says that exact internet use per site comes from the firewall.
- **Per site from the firewall, not the agent:** the firewall already sees every connection of every device, agentless ones included, with exact byte counts and usually the site's name (SNI / HTTP host). The agent can't give bytes per site without an always-on packet capture or ETW network tracing on every PC (heavy, needs admin rights in the session, fragile), and it would still miss agentless devices and phones on the Wi-Fi. So: FortiGate traffic logs (+ web filter logs for names, matched by `sessionid`) and Sophos Firewall logs (+ Content Filtering logs by `con_id`) over the existing syslog path.
  - Bytes come only from traffic logs; web filter logs name sites. A firewall that sends only web filter logs is counted from those (no double counting either way). FortiGate interim logs use their deltas; without deltas Orbit subtracts what it already counted for the session.
  - The reader stores its file offsets in the same transaction as the counts (restart-safe, no double counting), skips lines over 8 KB, reads at most 256 MB per run and caps the sites per run (rest → "(other)").
  - Site = registrable domain (a small built-in list of two-label suffixes such as `co.in`; no internet download of the Public Suffix List); private destinations without a name → "(internal)". Only connections from private addresses count. Days are the IST day the log arrived (a long session counts when it ends, or per interim log).
  - Sources are matched to devices by their current IPs; the reporting firewall's branch wins when two branches use the same IP. Unknown IPs are kept (device_id 0) and shown to "all branches" users only.
- **syslog-ng routes traffic / web filter logs to their own files** (`usage/`, 3 days): with traffic logging on, the daily file would grow by hundreds of MB a day and the "threats blocked 24h" counter (which rereads the last days every 5 minutes) and the Zabbix logrt items would slow down. The totals live in the database (90 days, finished days compacted to the 99 biggest sites per source).
- **Alternatives:** agent-side per-process network tracing (see above); Zabbix `net.if` items per site (impossible); FortiAnalyzer / Sophos Central reports (extra licences, a second tool); NetFlow/sFlow from the firewalls (more setup, no host names, a collector to run).
- **Known limits:** needs the firewall syslog settings (guide 04 step 5); traffic that never passes a firewall (same LAN) has no site; internal traffic seen by two firewalls (branch + head office over a VPN) can count twice under "(internal)"; card numbers are up to 15 minutes old.

### 2026-09-28 · Trading lines: per member, checked from a PC on the trading network
- **What:** the office's "exchange lines" go to trading members' networks (Share India, CNB Finwiz) or a BSE colo, over Airtel and Tata. A line has a `member`, the `segments` it carries (NSE/BSE/MCX/NCDEX, several allowed), a provider and gateway IPs. Lines group by member (a group may have one line). API kind stays `exchange`; UI name "Trading line". Kind `leased` became `internet` (still accepted on input).
- **Market hours:** severity and uptime use the union of the carried segments' sessions (NSE/BSE 09:00–15:30, MCX to 23:30, NCDEX to 17:00, Mon–Fri IST), editable per line. Holidays are not modelled yet.
- **Who pings:** from the Orbit host (192.168.5.67) all five gateways time out, so the **agent method is the default**: a chosen PC on the trading network runs `orbit.linecheck`. The IP list travels as the Zabbix host macro `{$ORBIT.LINE.TARGETS}`, set by the backend (with the template link) on every line save. Considered: an installer switch writing a targets file (needs a re-run for every IP change; kept only as a manual fallback) and a backend endpoint the PC polls (a second channel to secure). Zabbix simple checks from the VM stay as the optional "server" method.
- **Items:** one master text item plus LLD-dependent numeric items per IP, so uptime uses Zabbix trends like any other item.

### 2026-09-28 · Agent auto-update: operator-signed packages, staged rollouts from the dashboard
- **What happened:** the user wants every PC to take new agent features straight from the dashboard. That channel runs code as SYSTEM on about 170 machines, so it is designed so that a compromised dashboard or VM still can't push its own code.
- **Signing:** RSA-3072, RSASSA-PKCS1-v1_5 with SHA-256. Ed25519 was the first choice, but .NET Framework under PowerShell 5.1 (Windows 10/11, Server 2016+) can't verify it without extra code; RSA verifies everywhere with built-in classes. The private key is made once on the host PC (`New-OrbitAgentSigningKey.ps1`), stored DPAPI-protected for the operator's Windows user (optional passphrase as extra entropy) in `E:\Orbit-VM\secrets`, and never goes into git or the VM. The public key is committed (`agent/installer/update-pubkey.txt`) and installed on every PC.
- **What is signed:** `manifest.json` (version, package SHA-256 and size, every file with SHA-256, minimum updater version). The PC checks signature → package hash → extracts only listed files (no `..`, no extras) → every file hash, then runs the package's own `Install-Orbit.ps1 -Upgrade`. Versions are immutable (the backend and the build script refuse to re-publish a version with other content).
- **No upload endpoint (refinement):** the brief said "register with the backend API". Instead the publish script copies the files over the existing SSH trust and runs a backend CLI in the container (`python -m app.agent_update_cli register`). The dashboard can only choose among versions already signed and registered, so a stolen super admin session can't add code. The backend re-checks the signature on registration as a sanity check; the security rests on the PC-side check.
- **Downgrades:** refused unless the rollout is a rollback **and** there is a signed `rollback.json` for exactly that package, valid at most 31 days (`Publish-OrbitAgentUpdate.ps1 -RollbackTo`). Without the expiry, anyone controlling the server could push an old, vulnerable but validly signed version forever.
- **Transport:** HTTPS to `https://orbit:<port>` must chain to the Orbit root CA pinned at install (`C:\Program Files\Orbit\orbit-root-ca.crt` + thumbprint in `installed.json`), not to any CA in the Windows store; host name checked; no proxy; no redirects; downloads only from `/api/agent/files/<version>/`. Files are served by the backend (small, public but signed), so Caddy needed no change.
- **PC identity:** `device_key` + a random 32-byte update identity created at install (`C:\ProgramData\Orbit\update-id.txt`, admin-only), trusted on first use. Another identity for the same device gets 403 and shows "Identity mismatch" until a super admin resets it (audited). Unknown device keys get `update:false` with no DB write. Rate limits are per device key plus one global cap, never per IP (every PC arrives from the VirtualBox NAT address).
- **Rollout rules:** rollouts are a stack, newest first; the first that matches a device decides (a paused one makes the device wait). Targets: picked devices (test PCs), branches, rooms, all; a share (10/25/50/100 %) uses a stable hash bucket, so widening only adds devices.
- **On the PC:** task `\Orbit\Orbit Agent Update` (SYSTEM, every 15 min + 5 min after boot, random 0–5 min wait in the script, 30 min limit), a lock file in the admin-only data folder (a named mutex could be squatted by any user), back-off 15 min → 24 h per failed version, interrupted installs reported on the next run. `-Upgrade` keeps role/port set/server from `installed.json` and does not re-register the update task it runs in. `version.txt` is now written last, so a half-finished install is never reported as done.
- **Found and fixed on the way (privilege escalation):** `OrbitCommon.ps1` compiled helper DLLs to a predictable name in `%TEMP%` and loaded an existing file with that name. As SYSTEM that is `C:\Windows\Temp`, where any user can create files, so a user could plant a DLL that SYSTEM loads. DLLs are now built with a random name in the admin-only `C:\ProgramData\Orbit\cache` (or compiled in memory). The installer's MeshCentral download moved from `%TEMP%` to the data folder for the same reason.
- **Alternatives:** Authenticode-signing the scripts with a code-signing certificate (needs a PKI or a paid certificate, and PowerShell's signature check alone doesn't cover the package as a whole); MeshCentral's own "run script" for updates (no signature, no staging, no rollback); Zabbix `system.run` (remote commands would be enabled on every agent); a Windows service instead of a task (more code running permanently as SYSTEM).
- **Known limits:** the session helper runs until the user's next logon, so a helper change takes effect then. A PC that is off during a rollout updates when it comes back. The whole fleet needs one manual install of 0.2.0 (older agents have no updater).

### 2026-09-25 · Shared PC type, the Pending type guess, and network purpose for "LAN only"
- **What happened:** the office (a stock broker) has rack RDP servers, but also "shared PCs": Windows Server desktops that several people use (e.g. this dev PC, 3 users). The old guess called anything with RDP sessions an RDP server. The trading LAN (192.168.72.x) has no gateway on purpose, so every device only on it showed a "LAN only" warning.
- **New device type `shared_pc` ("Shared PC"):** counts as a system in the overview, has the Users tab and an "Open RDP" button (Windows Server takes several RDP users, so RDP logs nobody off), gets the **PC** port rules except Remote Desktop (3389), which is expected there, and can't serve a branch (only `server`/`rdp_server` can). CSV import accepts `shared_pc` / "Shared PC" / `shared` / `shared_desktop` / `multi_user_pc`.
- **Type guess (`backend/app/type_guess.py`),** from new `orbit.inventory.chassis` (`Win32_SystemEnclosure.ChassisTypes`: 23 → rack; 17, 18–22, 25, 28, 29 → server; desktop/tower/mini → desktop; portable → laptop; a VM model/manufacturer → vm first), the OS product type, the RDP role (`orbit.sessions` item), users now (`orbit.users`) plus the logon history, and RDP sessions on Orbit's servers:
  1. no inventory yet → `rdp_server` with the RDP role, else `pc`
  2. client Windows → `rdp_client` when it opens sessions on our RDP servers, else `pc`
  3. Windows Server + rack/server/blade chassis or VM → `rdp_server` with RDP users or the RDP role, else `server`
  4. Windows Server + desktop/tower/laptop/other chassis → `shared_pc` with more than one user seen, else `server`
  5. Windows Server, chassis not reported (older agent) → `rdp_server` with the RDP role, else `server`
  - The sync keeps `type` on the guess while pending, unless an admin picked another type; after approval the admin's type is final. The Pending page shows the guess with a short reason ("Rack chassis, 3 RDP users") and a per-device type select that starts on it; `approve-bulk` takes `types`. Stored in `devices.type_guess` / `type_guess_reason` (migration `0009`).
  - A tower server reports "tower" (7) and can come out as desktop → `server`/`shared_pc`; the admin confirms on approval anyway.
- **Network purpose:** `networks.purpose` = `trading | internet | office | branch | management | unknown` (migration `0009`, existing rows `office`; networks created with `source: agent` default to `unknown` with a "set the purpose" hint). A device's `internet_expected` is false when it has an IP in a trading network and every other IP is trading or management (management NICs are neutral, so a rack server with a trading NIC + an iLO NIC is a trading device). The most specific network wins; unplanned IPv6 and link-local addresses are ignored. Then `lan_only` shows neutral "LAN only (expected)", is counted apart in `/overview` (`lan_only_expected`), is left out of the `internet=lan_only` filter, and the Zabbix "LAN only" trigger (tag `scope=internet`) doesn't count in the device's health. Devices on both trading and internet/office networks still expect internet (the dev PC: 192.168.72.67 + 192.168.5.67).
- **Why:** purpose belongs to the network, not the device: one change on the Networks page fixes every device on it, and new devices on the trading LAN are right from the start.
- **Alternatives:** a per-device "internet not needed" flag (hundreds of clicks, forgotten for new PCs); treating "no gateway on the NIC" as "no internet expected" (a PC with a broken DHCP gateway would then hide a real fault); a Zabbix host macro per trading host to silence the trigger in Zabbix too (planned as a follow-up, needs the backend to write macros).

### 2026-09-25 · Per-user resources: no per-user network speed, open TCP connections instead
- **What happened:** the user asked to show how many users are on each PC and how much each one uses. CPU, RAM, process I/O and GPU per user can be measured reliably (per-process counters summed per session); network bytes per user cannot.
- **Decision:** Orbit does **not** show a per-user network speed. It shows `connections` = the established TCP connections (loopback excluded) owned by the user's processes, labelled "Open connections" with a tooltip and footnote saying it is a hint of activity, not a speed. The machine's real traffic stays per PC (`net.if.in/out`). Disk numbers are labelled as file/device I/O, because the Windows process I/O counters also count some network I/O.
- **Why:** Windows has no per-process or per-user byte counter in the normal APIs. Getting one needs ETW kernel network tracing running all the time, a WFP/NDIS filter driver, or the SRUM database (per app, about an hour late). All are heavy, fragile or not live, and a wrong number is worse than none on a dashboard people trust.
- **Other choices in the same feature:**
  - New item `orbit.users` on every machine, from the same script as `orbit.sessions` (`-Users`). `orbit.sessions` stays on RDP servers for backward compatibility and to mark a host as an RDP server; it reuses the last `orbit.users` result (< 90 s) so RDP servers are measured once a minute, not twice. The backend prefers `orbit.users` for the RDP session list.
  - GPU = the busiest GPU engine of the session (Task Manager style), `null` without "GPU Engine" counters.
  - The TCP table is read with `GetExtendedTcpTable` (the same data as `Get-NetTCPConnection`, about 0.4 s faster), process CPU/I/O with one limited-access handle per process.
- **Alternatives:** ETW network tracing in the session helper (needs admin rights in the user session and constant tracing), SRUM (hourly and per app, not per session), showing nothing about network per user (the user asked for as much as possible).

### 2026-09-25 · RDP server serves a branch: placement rule order and read-only scope
- **What happened:** the user asked that a server like S1, used by Branch 1, and everything related to it (the PCs connecting to it) go to Branch 1 automatically.
- **Data:** `devices.serves_branch_id` and optional `serves_room_id` (a default room, which must be in that branch), only on `server`/`rdp_server`. Migration `0007`. The server itself stays in its own room (e.g. head office → server room).
- **Placement rule order** (one function, `rdp_clients.decide_placement`), only for an RDP client with no room yet:
  1. Naming rule (`BR1-R2-PC05` → BR1 / R2) when that branch + room exist.
  2. Server rule: the servers it used in the last 30 days that serve a branch. The branch with the most sessions wins; a tie goes to the most recently used. Room = the default room of that branch's most used server that has one → else the branch's first room named "General" → else Pending with the note "Connects to <server> (serves <branch>) — choose a room".
  3. Nothing matches → Pending, "Seen as an RDP client".
  - Servers of two or more branches: still placed by rule 2, but flagged (`rdp_multi_branch` in `hardware.discovery` and a note). A client still pending gets the flag later too, when it first uses a second branch's server; the Pending page filters on it.
  - A device an admin has placed is never moved. "Re-apply server rule" (dry run, then apply; audited `device.serves_rule`) only touches the server's clients that are pending or have no room.
- **Scope:** two levels. *See* = own rooms + servers serving one of the user's branches (`branch_ids`) or default rooms (`room_ids`), read-only, including their sessions, logons and security issues and the overview counts. *Manage* = own rooms only; every write uses it (403 on a served server). Changing `serves_*` needs `devices.manage`, manage rights on the server, and the whole old and new branch in scope.
- **Why:** branch staff need to watch the servers their users work on without being able to change head office servers; the rule order keeps the explicit naming rule on top and never undoes an admin's choice.
- **Alternatives:** moving the server's room into the branch (wrong physical location, loses head-office scope); an "Unassigned (via S1)" room per server (clutters the tree); always sending several-branches PCs to Pending (the user asked for automatic placement).

### 2026-09-25 · Firewall stats: SNMP through Zabbix first, the API only for a read-only check
- **What:** Phase 1 firewall stats come from SNMPv3 polled by Zabbix. FortiGate uses Zabbix 7.0's official **FortiGate by SNMP** template unchanged; Sophos uses Orbit's **Orbit Sophos SFOS by SNMP**, because Zabbix ships no Sophos template. The Sophos template reuses the FortiGate key names, so the backend has one small per-brand key table. Threats blocked in 24 h are counted from syslog (both brands), with the FortiGate SNMP IPS counter as a fallback.
- **API:** the FortiOS REST and SFOS XML API are only used by *Test* (read-only login, model/firmware). Orbit calls the SFOS API with httpx instead of the official `sophos-firewall-sdk`: the SDK is built on `requests`, so it would not share the 5 s timeouts, the certificate pinning or the httpx test mocks, and Orbit only needs one Login request.
- **Self-signed certificates:** TLS is verified by default. An admin can pin the certificate's SHA-256; the pin is checked in a bare TLS handshake before the token/password is sent, and again on each response. The pin, API username and port are stored inside the existing encrypted API secret, so no migration was needed and a changed management IP drops them with the login.
- **Linking:** a firewall is matched to its Zabbix host by SNMP interface IP (= `mgmt_ip`), else host name, so nothing extra has to be typed.
- **Why:** SNMP works with a read-only user, has no session limits, and Zabbix keeps the history and alerts. The API adds little for read-only stats and is kept for phase 4 control.
- **Alternatives:** "FortiGate by HTTP" (the token would live in Zabbix, and there's no Sophos equivalent); polling both APIs from the backend (more code, more secrets in use, no history).
- **Known gaps:** Sophos has no session-count OID (`sessions` is null); the Sophos template and the syslog parsing need a check on the real devices.

### 2026-09-25 · Managed switches: standard MIBs through Zabbix, MAC matching in Orbit
- **What:** switch ports come from Zabbix SNMP. The stock "Network Generic Device by SNMP" template (or a vendor one) gives ping, uptime and per-port traffic/errors; a small Orbit template adds the full port list (IF-MIB, including disabled ports), the MAC forwarding table (BRIDGE-MIB + Q-BRIDGE-MIB) and LLDP neighbours as JSON items (`walk[]` + JavaScript). The backend joins them on ifIndex and matches port MACs to the MACs each PC reports in `orbit.ips`.
- **Uplink rule:** a port with more than 3 MACs, or whose LLDP neighbour is a bridge (not an IP phone), or that carries a known switch/firewall MAC, is an uplink and gets no "connected PC". This also shows rooms behind an unmanaged switch.
- **Adding a switch:** from Orbit's Add device. In zabbix mode the backend creates (or links by name) the Zabbix host with an SNMP interface and templates. SNMP secrets go only to Zabbix as secret macros; they are not stored in Orbit or the audit log. If Zabbix refuses, nothing is created (502).
- **Why:** the MIBs are the same on Cisco, HP/Aruba, TP-Link and D-Link, so one code path covers every brand; vendor templates are optional extras (CPU, fans). No DB change: the port table is live data, not inventory.
- **Alternatives:** Zabbix LLD item per port only (hides admin-down ports and has no MAC table), a separate SNMP poller in the backend (duplicates Zabbix, more open ports), storing FDB history in Orbit (not needed for Phase 1).

### 2026-09-25 · Agentless RDP clients: branch PCs appear from RDP session data
- **What happened:** the user asked why PCs that connect to the RDP servers don't show up on their own. Only PCs with the Orbit agent became devices, so agentless branch PCs were missing from counts, the tree and the device lists.
- **What:** the live refresh turns every session client (CLIENTNAME + IP) that matches no device into a device with `type="rdp_client"`, `discovered_by="rdp"` and key `RDP-<NAME>`.
  - Matching order: hostname (case-insensitive, also the first 15 characters because CLIENTNAME is a NetBIOS name), then the client's own earlier record, then IP. IP matching only targets agent/manual devices seen in the last 24 h, only private IPs, and never an IP that several client names share in one refresh (NAT).
  - Placement: a name that fits the naming rule (`BR1-R2-PC05`) with an existing branch + room is approved there. Otherwise it goes to Pending with the note "Seen as an RDP client". One `new_device` event per new client.
  - Status: "online" while the PC has an active or idle session, otherwise "unknown". Never "offline", because Orbit can't know. Internet is "unknown". These PCs don't count for the "room switch down?" check or the Security page.
  - When the agent is installed later, the agent device (same hostname) wins: session links move to it and the RDP-only record is retired automatically. An RDP-only record that an admin retires stays hidden.
- **Why:** no agent rollout is needed on branch PCs just to count and place them. The RDP servers already report who connects from where.
- **Limits:** no hardware, software, screenshots or power state for these PCs until the agent is installed. A PC that never opens an RDP session is not seen. A branch behind NAT with RDP exposed on a public IP gives the NAT IP, so matching falls back to names only.
- **Alternatives:** install the agent on every branch PC (more rollout work; still the way to get full data); a network scan of the branches (needs routing/VPN into each branch and gives no names behind NAT).

### 2026-09-25 · Give orbitsvc COM launch rights on VirtualBox (instead of changing the run model)
- **What happened:** VBoxManage under `orbitsvc` (scheduled task, "run whether logged on or not") failed with "Failed to create the VirtualBox object ... E_ACCESSDENIED".
  - The VirtualBox COM AppIDs (VBoxSDS, VBoxSVC) have no own launch permission, so Windows' default applies: Administrators, INTERACTIVE, SYSTEM.
  - A task's batch logon is not INTERACTIVE.
- **What:** `Setup-OrbitHost.ps1` v1.1.0 adds one ACE for `orbitsvc` (local launch and activation; access on VBoxSDS) and keeps the existing entries. `-ComPermissionOnly` applies just this on an already set-up host.
- **Why:** it's the smallest change that keeps the agreed design (hidden account, VM survives RDP logoffs), and it's easy to undo (`-Uninstall` removes the ACE).
- **Alternatives:**
  - Run the VM as `sujeet`: it stops when `sujeet` logs off. Used only as the stop-gap until an admin applies the fix.
  - Give orbitsvc interactive logon: weakens the account and still needs a logged-on session.
  - Add BATCH or Everyone to the machine-wide COM defaults: too broad.
  - VBoxAutostartSvc: needs admin setup too and has known Windows problems.

### 2026-09-25 · orbit-test gets 6 GB RAM, not 8
- **Why:** this PC is also an in-use RDP server and had only ~9.5 GB free. The whole stack used about 1.1 GB in the VM right after the start, and the compose limits are caps.
- **Cost:** with the VM on, host free RAM dropped to about 3 GB. Watch it; stop the test VM when not testing (as planned).

### 2026-09-25 · Configure Zabbix through its API with a script
- **What:** `infra/zabbix/zabbix-api-setup.py` does the template import, host groups, the 4 auto-registration actions, the `orbit-api` user (Admin role; read-write on the Orbit host groups since 2026-09-28, because the backend links the line checker template and adds switch and line hosts; read on the template groups) and its token, and replaces the default Admin password. It's safe to re-run.
- **Why:** it's the same steps for orbit-test and orbit-live, with no clicking and no secrets on screen (the output goes into DPAPI files in `E:\Orbit-VM\secrets\`).
- **Admin role, not User role:** the backend also calls `drule.get`/`dhost.get` (network discovery), which need Admin.

### 2026-09-25 · Outside line check from a branch PC, not a cloud server
- **What:** one branch PC checks the 15 head-office static IPs "from outside". It has its own broadband and runs the Orbit agent with an extra collector. There's no cloud VPS.
- **Why:** it's free, adds no outside server to maintain, and the results travel over the normal agent connection. It's not needed for the Phase 1 demo; the firewall already shows line status from inside.
- **Alternative:** a passive Zabbix proxy on a small VPS (about ₹400/month). It stays in `infra/probe/` as an optional fallback.

### 2026-09-25 · Check every script parameter before an admin runs anything
- **What happened:** the first real run of `Setup-OrbitHost.ps1` stopped twice.
  - A user-account description was longer than Windows' 48-character limit.
  - `Set-LocalUser` was given `-UserMayNotChangePassword`, a parameter that only `New-LocalUser` has.
  - The `-DryRun` didn't catch either, because it only prints the steps; the commands inside them never run.
- **What:** `infra/tools/Test-ScriptParameters.ps1` parses every `.ps1` in `infra/` and `agent/` and checks each cmdlet parameter against the real cmdlet, plus the 48-character limit. Run it, and get zero problems, before any script is handed to an admin.
- **Limit:** it catches wrong names, not wrong logic. Steps that need admin rights are only truly tested on the first real run, and every script is written to be safe to re-run.

### 2026-09-25 · 2-step verification: optional, super admins only
- **What:**
  - The Settings card for 2-step verification shows only for super admins, and for anyone who still has it on so they can turn it off.
  - The backend refuses setup and enable for staff.
  - The "Required for admins" text was removed, because it was never enforced. It's now shown as optional.
  - No 2FA code is asked on the password forms.
- **Why:** the user's choice. Staff access is limited by rights and scope, and the dashboard is reachable only from the LAN or VPN.
- **Alternatives:** required for admins, available for everyone, or removed completely.

### 2026-09-25 · PostgreSQL is the reference database for tests
- **What:** the test suite also runs on PostgreSQL 16 (`ORBIT_TEST_DATABASE_URL`). Each test gets its own schema, which is dropped afterwards. SQLite stays the default for quick runs.
  - **Why:** production uses PostgreSQL, and SQLite hid real bugs: it doesn't enforce `VARCHAR` lengths or the `\` LIKE escape.
  - Rejected: truncating all tables between tests (slower, and it leaves sequences and the Alembic state behind), and a separate database per test (much slower to create).
- **Search text is literal:** `%`, `_` and `\` typed in a search box match those characters. They are not wildcards.
- **Input sizes follow the columns:** the API returns 422 for text longer than its column, instead of storing it (SQLite) or failing with a 500 (PostgreSQL).

### 2026-09-25 · Security review: temporary passwords and access rules
- **Temporary passwords:** a password typed by an admin (new account, reset) is temporary. The user must choose a new one at the next sign-in; until then the API allows only `/auth/me`, `/auth/logout` and `/auth/change-password`. The start-up super admin is also flagged, except in demo mode (so previews stay one-click).
  - The new password must differ from the temporary one.
  - Rejected: a per-account "temporary" checkbox. An admin-known password should never stay in use.
- **Scope on writes:** a branch-limited manager can only change what sits in branches fully in their scope. Branches themselves, network scans, and objects with no branch need the "all branches" scope.
  - **Why:** before this, a branch manager could move another branch's room into their own branch and so see its PCs.
- **Step-up passwords share the login lock:** wrong passwords on change-password, 2FA-off and reset-password count as failed logins for that user. A stolen session can't be used to guess the password.
- **2FA codes are single-use** (remembered in memory; a restart forgets them, which only reopens the same 90-second window).
- **Firewall logins follow the address:** changing a firewall's IP without re-entering its logins deletes the saved ones, so they can't be redirected to another machine. Loopback and link-local addresses are refused.
- **CSRF:** SameSite=Strict cookies, plus an Origin check on every write and JSON-only bodies. The Origin must match the address the browser used (`https://orbit:8443`, `https://<host-ip>:8443`, the Vite proxy), or `ORBIT_ALLOWED_ORIGINS`. Needed because mesh.orbit, zabbix.orbit and n8n.orbit count as the same "site" as orbit.
- **Headers:** the API sends nosniff, `X-Frame-Options: DENY`, no-referrer, no-store and a deny-all CSP. Caddy sends a strict CSP for the dashboard. The theme script moved from inline to `/theme-init.js` so no inline script is allowed.
- **Prod start-up:** Orbit refuses to start with `ORBIT_ENV=prod` and a default or short (<32 characters) `ORBIT_SECRET_KEY`, because anyone who knows the key can forge an admin session. The API docs are off in prod.
- **Not done (known limits):** with VirtualBox NAT, every client reaches the VM from one address, so the lockout is effectively per username and audit IPs all show the NAT address. A per-IP lockout was not added, because it would lock out the whole office. Sessions have a fixed 12-hour life with no idle timeout.

### 2026-09-25 · How a PC finds and registers with Orbit behind NAT
- **Server address:** the installer tries the candidates `192.168.5.67` and `192.168.72.67`, with those on the PC's own subnet first. The first that answers on the Zabbix port wins. It writes one tagged hosts line: `<IP> orbit mesh.orbit zabbix.orbit n8n.orbit  # orbit-agent`.
- **ServerActive:** `orbit:10051` (Alt port set: `orbit:20051`), with one entry only.
  - Both host IPs lead to the same VM.
  - Using the name means a move to the Xeon is only a hosts change.
  - Rejected: a `;` failover list of IPs, which adds nothing for a single VM, and raw IPs, which would need a reinstall on a move.
- **HostMetadata:** `orbit;<role>;key=<device_key>`, where `device_key` comes from `inventory.ps1`. It replaces the earlier `serial=<BIOS serial>` idea, because the BIOS serial is often a placeholder. The auto-registration actions still match `orbit;<role>`.
- **HostInterface:** the PC's own IPv4 that routes to the chosen Orbit IP, fixed at install time. The backend takes live IPs from `orbit.ips`, so a DHCP change only makes the Zabbix interface stale.
- **Template follows the collectors and backend:**
  - `orbit.internet` is a plain Character value, not JSON.
  - `orbit.sessions` is a bare JSON array.
  - Items carry their own timeouts, because in Zabbix 7.0 the server's 3s default would otherwise apply.
- **MSI trust:** the Zabbix MSI must have a valid Authenticode signature from Zabbix SIA. On a PC that can't build the chain (offline), the signer name must still be Zabbix SIA and the SHA256 must be a known release.
- **Root CA:** imported into LocalMachine\Root from `bin\orbit-root-ca.crt`. Uninstall removes it only if the installer added it.
  - **Changed 2026-09-28 (security review):** only with `-TrustRootCa`, on the PCs of dashboard users. A root CA trusted by every PC lets whoever gets its key fake any website there, and the agent doesn't need it (the updater pins its own copy; MeshCentral checks its server key). Alternatives: keep it everywhere (rejected, see above), or a GPO for admin PCs (fine too).
  - **Also 2026-09-28:** the Zabbix agent listens on no port (`Server=` empty) and answers only the keys the Orbit templates use (allow-list). Before, any local user of a shared PC or RDP server could ask it, as SYSTEM, for any file. Zabbix PSK encryption is switched on in three steps (`both` → reinstall agents with the key → `psk-only`), so no PC stops reporting. Details: `docs/security-review.md`.

### 2026-09-25 · Two password forms, both equally strict
- **What:** "Change password" (Settings) is for yourself. "Reset password" (Staff) is for another person who forgot theirs.
  - Both need the acting person's password, plus a confirm field.
  - No 2FA code is asked on these forms; the user decided it isn't needed.
  - Both log the target out of other sessions.
  - Reset can't be used on your own account.
- **Why:** reset used to need nothing but a new password. That let an unattended admin session take over any account, including the other super admin's.
- **Alternative:** a single form. It was rejected because admins still need a way to help staff who forgot their password.
- **Later (small):** make a reset password temporary, so the user must change it on the next login. This needs a DB column, which will be added after the current migrations land.

### 2026-09-25 · Orbit uses host port 8443, not 443
- **Why:** IIS on the host PC already serves RD Web Access and RD Gateway on port 443 (`/RDWEB`, `/RPC`). Staff may depend on it, so it must not be touched.
- **What:** VirtualBox forwards host 8443 to the VM's 443. The test VM uses 9443. The dashboard is at `https://orbit:8443`.

### 2026-09-25 · English everywhere
- **What:** all product text, docs and commits are in plain English. Chat is in English too.
- **Why:** the user asked for it.

### 2026-09-25 · Device identity is `device_key`
- **What:** `device_key` is the first real value of: BIOS serial → system UUID → baseboard serial → first physical NIC MAC.
- **Why:** the host PC's Gigabyte board reports its BIOS serial as "Default string", so the BIOS serial alone isn't unique.

### 2026-09-25 · VirtualBox instead of Hyper-V
- **Why:** on Server 2022 with a hybrid P/E-core CPU, many people report the host won't boot after Hyper-V is enabled. Recovery needs someone at the console, and this PC is a shared RDP server.
- **Constraints from the user:** no BIOS changes and minimal admin use.
- **What:** VirtualBox installs without a reboot and without network drivers. The VM uses NAT with port forwarding. It runs as a hidden `orbitsvc` account, so a user logging off can't stop it.
- **Alternatives:**
  - Hyper-V: boot risk.
  - WSL2: uses the same hypervisor.
  - Native Windows stack with no Zabbix: kept as plan B, about +1–2 weeks.

### 2026-09-25 · Run Orbit on this PC for now
- **What:** the host is `WIN-OBU4J742GQC` (i5-14600K, 32 GB).
- **Why:** the user chose this. It moves to the Xeon server if it gets slow; Zabbix will show when.
- **Known risk:** the i5-14600K is on Intel's instability list (microcode 0x11D, and the fix needs a BIOS update, which isn't allowed). Mitigations: nightly VM backups, and watching the host for errors.

### 2026-09-24 · Build on free tools, with a custom dashboard on top
- **What:** Zabbix for monitoring, MeshCentral for remote control, and the Orbit app as the single screen.
- **Why:** these are proven and free, and only the dashboard is custom work. Zabbix and MeshCentral also work on their own as a fallback.

### 2026-09-24 · Phase-wise delivery with a demo after each phase
- **Why:** it's safer to commit to management this way than to promise one big deadline.

### 2026-09-24 · n8n only for automations (phase 5)
- **Why:** alerts, reports and backups are easy to change there. Core control stays in Orbit, so Orbit keeps working if n8n is down.
