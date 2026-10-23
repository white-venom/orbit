# Orbit — demo guide (Phase 1 + Phase 2)

*Updated 2026-10-14 (later): release 0.6.0 (branch `release/0.6.0`, deploys together with 0.5.0) adds the "0.6.0" rows 35–38 of section 3 (remote link chip + Repair, Automatic updates card, Orbit names, Outside door panel). Earlier on 2026-10-14: release 0.5.0 (branch `integrate/phase2`) adds the "0.5.0" rows 29–33 of section 3 once it is deployed (server only, no new agent). 2026-10-12: release 0.4.0 (branch `release/0.4.0`) adds the "0.4.0" rows of section 3 once it is deployed; the PCs keep agent 0.2.6 until agent 0.3.2 is released, so the rows that need the PC side say so. 6 Oct: the ship (server 0.3.0, live) added the "New" rows. Before that: agent 0.2.6 live since 4 Oct, the screenshot fix and the script "Show free disk space" since 1 Oct, a ready demo PC (ORBIT-LAB-02). A plain-text copy is `demo.txt` in the repo root; keep both the same.*

> **Drive E: fills up around 2–3 pm on 2 Oct.** Another program writes market-data files to `E:\nsedata` (about 3.4 GB per hour in market hours); when E: is full the Orbit VM pauses. Do the demo in the morning, or have the owner of `E:\nsedata` delete old captures, or ask the ops session to move the Orbit VM to C: after office hours. Check: `Get-PSDrive E` (Free well above 10 GB).

## 1. Before the demo (about 5 minutes)

| Check | How |
|---|---|
| Orbit is up | Open `https://192.168.5.67:8443` on this PC and sign in as `admin` (your password). If it doesn't load: `powershell -File C:\Users\SUJEET\Downloads\Orbit\infra\host\Get-OrbitLiveStatus.ps1` and look at the VM line. The VM starts by itself after a Windows restart. |
| Drive E: has space | See the note above. |
| Already done | The screenshot fix is live and "Show free disk space" is in Control → Scripts (both checked on ORBIT-LAB-02 on 1 Oct night). |
| Which version | The bottom of your user menu (top right): **Orbit 0.4.0** = release 0.4.0 is live (the "0.4.0" rows work too); **Orbit 0.3.0** = the "New" rows work, skip the "0.4.0" ones. During a deploy the page shows "Orbit is being updated" for a minute and comes back by itself (since 0.4.0 it never shows at other times). |

## 2. A demo PC with the agent

**Easiest: ORBIT-LAB-02** is ready: a test PC (a small VM on this PC) in the room "Lab (test PCs)", approved, with Remote, Screenshot, Message and Scripts working. Ask the ops session to keep it running during the demo. Its IP shows `10.0.2.15`: normal for the test VM.

**Or your own PC** (looks more real; do it before the demo, about 10 minutes, Windows admin password needed). A normal Windows 10/11 PC on the office LAN (192.168.5.x) — **not** this PC (WIN-OBU4J742GQC already has it); the trader PC only outside market hours.

1. Dashboard → **Admin → Install codes** → **New code**: pick the branch / room, valid 1 day, a few PCs → copy the code (like `K7P-4QX-M2`).
2. On the demo PC open **https://orbitsetup.vercel.app** (or `https://192.168.5.67:8443/get`; at the certificate warning click Advanced → Continue) → **Download Orbit Setup**.
3. Run it. Windows says "Windows protected your PC" → **More info → Run anyway** → **Yes** (admin password).
4. Type the install code (the dashes come by themselves with the next Orbit Setup) → fill in the PC's name (alias), branch, room (user / department optional) → read the consent → **Install**. Takes 2–3 minutes.
5. The old "Zabbix Agent 2 cannot be stopped" first-install bug is fixed in 0.2.6 (live since 4 Oct). Use the Orbit Setup from the page above: older copies (0.2.5) install but can't send the PC's details.
6. Dashboard → **Pending**: the PC shows when it asked (**Requested**) and the room it asked for → click **Approve** on its row (or tick it → **Approve to room**). Data shows within 5–10 minutes; **Remote** and **Screenshot** work once the device page no longer says "No remote-control link yet" (a few minutes).

Other way if Setup won't run: the PC's page **Install agent** (zip + 3 PowerShell lines), guide `docs/setup/05-first-test-pcs.md`.

## 3. Demo order (15–20 minutes)

| # | Show | Where | Say |
|---|---|---|---|
| 1 | Overview | Home | Systems up, RDP servers, sessions, trading lines, internet status — one screen for the whole office |
| 2 | Devices list | Devices | Every PC with IP, room, internet, last used; filter, sort by IP, Columns (RAM, CPU, antivirus, Windows activation) |
| 3 | A device page | click the demo PC | Hardware (incl. monitors, printers, Wi-Fi), software, open ports, users, network data used, security (BitLocker, admins, firewall), **Activity** (work hours, apps), **Events** (USB, crashes) |
| 4 | RDP sessions | RDP sessions | Who works on which server from which branch PC, live and history |
| 5 | Login history | Login history | Who signed in where and when |
| 6 | Security | Security | Antivirus, updates, risky software (AnyDesk/TeamViewer), disk health, encryption |
| 7 | **Remote help** | demo PC → **Remote** → View only | See the screen without disturbing the user (desktop / terminal / files) |
| 8 | **Screenshot** | demo PC → **Screenshot** | One picture per signed-in session |
| 9 | **Message** | Control → Messages | Pop-up "Orbit message from <you>: …" on the demo PC |
| 10 | Power | demo PC → **Power** | Restart with a warning countdown; "Trading PC" and "Never switch off" protect trading desks (show the menu; restart only the demo PC) |
| 11 | Scripts | Control → Scripts | "Show free disk space" → Run on the demo PC; result per PC in Jobs |
| 12 | Reports | Reports → Work hours / App usage / Compliance | Excel download; compliance report for the SEBI audit |
| 13 | New PC install | Admin → Install codes + the public link | Non-technical staff install it themselves; new PCs wait on Pending |
| 14 | Staff rights + audit | Admin → Staff, Audit log | Staff get only the rights you tick; every action is logged |
| 15 | **New:** Files | demo PC → Remote → **Files** | Orbit's own file explorer (folders, upload, download, rename); every action is in the Audit log |
| 16 | **New:** Restrictions | Control → **Restrictions** | USB / downloads / copy-paste profiles per room or PC. Everything is "Report only": nothing is blocked; PCs report from agent 0.3.0 (next release), so devices show "not reported" today |
| 17 | **New:** Install by IP | Pending → Install agent → **Install on PCs by IP…** | A PC with Orbit installs it on another PC (its admin password is typed, never stored). Show the dialog only |
| 18 | **New:** Sign-in | Sign-in page | "Remember me on this computer" and the eye on every password field |
| 19 | **New:** Install codes | Admin → Install codes | **Show code** brings a code back; the switch "Ask for an install code" (leave it on) |
| 20 | **0.4.0:** Alerts | **Alerts** (bell badge in the menu) | Every alert in one place (USB, PC offline, hardware change, wrong room, lines / servers down, disk, antivirus, new Pending PCs): acknowledge, resolve, mute; Telegram / WhatsApp later send the same list |
| 21 | **0.4.0:** Placement | **Placement**, and Admin → Locations → a room → IP ranges + room kind | "This PC is in the wrong room / doing the wrong job" (e.g. a server-room PC used as a trading PC): Move back, Change room, Allow for a while. Needs room IP ranges; with none set, show the page and the room settings |
| 22 | **0.4.0:** PC categories | Admin → **Categories**; a device page; the Devices filter | What each PC is used for (Trading, Dealer desk, Accounts, KYC, IT…). "Protect during market hours" on a category = the Trading PC rules; the Power menu's "Trading PC" moves a PC into "Trading" |
| 23 | **0.4.0:** PC helper user | Devices | The new "User" column: who uses the PC, as typed in Orbit Setup (on by default on wide screens; at 1440 px tick "User (from PC helper)" in Columns, with Name and Department; the search finds them) |
| 24 | **0.4.0:** Network devices | Network → **Network devices** | Each network's switches and routers, their ports and the PCs behind them (live data needs switch SNMP; the demo data shows the idea) |
| 25 | **0.4.0:** Website lists | Control → Restrictions → a profile → **Websites** | Block list or "only these sites" per room / PC; Orbit and the never-block list always open. Report only; PCs apply it from agent 0.3.2 |
| 26 | **0.4.0:** Copy-paste report | Reports → **Copy-paste** | What was copied, by whom, from which app; files copied to USB. Metadata only by default; empty until the PCs run agent 0.3.2 |
| 27 | **0.4.0:** Instant updates | the Overview or a device page, then plug a USB stick into the demo PC | The page changes within seconds instead of the next refresh (needs agent 0.3.2 on the demo PC; without it the change still shows within a minute) |
| 28 | **0.4.0:** Firewalls | Firewalls → **Test connection** | Each failed check says exactly what to ask the firewall team for (the FortiGate waits for their access settings) |
| 29 | **0.5.0:** Folders | demo PC → Remote → **Files** | Download a whole folder as one .zip (nothing is written on the PC); upload a folder with its sub-folders; on a name clash choose Replace all or Skip. Limits: 5,000 files, 2 GB. Every transfer is in the Audit log |
| 30 | **0.5.0:** Pending page | **Pending** | Search, sort and filters (chips with Clear) on all three lists; click a PC → "Request of …" shows everything the PC sent, editable before you approve; the agent / Setup version shows on each row |
| 31 | **0.5.0:** Access history | a device page → **Access history** | When the PC asked, with which install code (name only), who approved it and when. Never deleted, even if the PC is retired. The source IP shows only to staff with the audit right |
| 32 | **0.5.0:** Remote on a server | an RDP server → **Remote** | Pick which user's session to open (the user sees a notice), or copy the "Shadow this session" command. One desktop stream per server: a second viewer joins the first one's session. Use WIN-4MAVCETH9KR only with a user signed in; not this PC in office hours |
| 33 | **0.5.0:** PDF export | any page → **Export** → PDF | Choose sections and fields, set filters, check the live preview, Download. Hindi names print correctly; tables stop at 5,000 rows and say so |
| 34 | **0.5.0:** Sleep and wake | demo PC → **Power** | Sleep (a warning tick says if wake may not work), then Wake: never skipped as "already on". The device page shows "Can be woken" yes / no / unknown with reasons, and "Fix wake settings" (not in market hours, nobody signed in). Full data needs the next agent release |
| 35 | **0.6.0:** Remote link | a device page → the remote-link chip | The chip says whether remote control is linked and, if not, why (with an honest antivirus answer). **Repair remote control** shows only when the PC can be repaired; "Replace anyway" asks "Confirm it's you"; trading PCs are repaired after the close |
| 36 | **0.6.0:** Automatic updates | Admin → **Agent updates** → **Automatic updates** | Off by default. When on: 5 non-trading pilot PCs first, then 25 %, then all; it pauses on failures and never touches trading PCs in market hours. Show it off; don't switch it on in the demo |
| 37 | **0.6.0:** Orbit names | a PC with the new agent → Task Manager / Services | "OrbitMonitor", "Orbit Remote" and "Orbit PC Helper" instead of "zabbix" and "meshagent"; a stopped Orbit service is restarted by a watchdog. The Processes tab still shows `zabbix_agent2.exe` (no certificate). Needs PC Helper 0.6.0 |
| 38 | **0.6.0:** Outside door | **Firewalls** page → Outside door | One port-forward to this PC lets PCs outside the office join safely (a certificate per PC, Revoke, blocks for refused attempts, alerts). It shows **off** until the firewall team forwards the port; the one-page safety sheet for them is `docs/setup/outside-door-safety.md` |
| 39 | **0.6.4:** Ctrl+Alt+Del | a locked PC → Remote → the **Ctrl+Alt+Del** button next to Disconnect | Opens the remote lock screen (your own keyboard's Ctrl+Alt+Del stays on your PC). Hidden on view-only links |
| 40 | **0.6.4–0.6.5:** Lists and Pending | any list → **Sort by**; **Pending** | Every list sorts by any column from one menu. Pending shows "Asked to join" apart from PCs seen only through Remote Desktop and unknown network devices; the Overview banner counts only PCs that asked to join |
| 41 | **0.6.6:** Undo retire | a device → **Retire** (type a reason) → **Undo** in the message | The device comes back exactly as it was (room and all) within a minute; the reason is in the Audit log and the device's history |
| 42 | **0.6.7:** Orbit health | **Overview** → Orbit health card → Alerts | Shows PCs whose PC Helper stopped checking in, whose update failed, whose remote control is down, or whose monitoring agent is missing while the PC is on (shown as "Online, monitoring agent missing", never Offline) |
| 43 | **0.6.7:** File access with permission | Settings → **Remote** → File access | Off by default. When on, opening a PC's Files asks the user at the PC (Allow / Deny, auto-deny after 60 s) or just shows a notice; servers only get the notice. Every open and every answer is in the Audit log |
| 44 | **0.6.8:** Map | **Map** (under Devices) | A diagram of every branch → room → device, coloured by status; hover for details, search, zoom, click a device to open it |
| 45 | **0.6.8:** Duplicates | Devices → **Duplicates** | Records that are likely the same PC (name, MAC, remote-control node, IP); **Merge** keeps the PC Helper record and its history, audited |
| 46 | **0.6.8:** Update now / Restart services | a PC page → **Update** (when its helper is old) or the **Restart Orbit services** icon | The update starts within a minute or two instead of up to 15; Restart stops a hung WMI helper and restarts Orbit Monitor and Orbit Remote (a remote session drops for ~30 s). Trading PCs wait for the market close |
| 47 | **0.6.8:** Staged rollouts | Admin → Agent updates → **Roll out** | Stage buttons: 1. two test PCs (picked for you) → 2. one room → 3. all; the rollouts table offers "Next: one room / all devices" once every PC updated and none failed |
| 49 | **0.6.9:** Install / update PC Helper | Admin → **Install / update PC Helper** | Update every PC with an older helper, those older than a version, or picked ones (more than 10 PCs needs a tick), with live progress per PC; new PCs through Install by IP |
| 50 | **0.6.9:** Firewall IPs and ports | Firewalls → **IPs and ports** on a FortiGate card | Read-only: interfaces and who can reach the admin page (a warning for HTTPS / SSH / SNMP on a WAN), port-forwards, rules and ports. Needs the firewall's API login |
| 48 | **0.6.8:** Sidebar | the side menu headings | Network, Control, Reports and Admin open and close; a closed section shows its waiting count |
| 51 | **0.6.11–0.6.13:** Tidy pages | any page | Every page is lighter: fewer boxes, quieter tiles, one action row; nothing removed or renamed |
| 51 | **0.6.10:** Recovery menu | **Orbit-Recover** on the host's Desktop (double-click, no admin) | 1 Check, 2 Start Orbit, 3 Restart the services in the VM, 4 Go back to the last working version; asks before each step, never restarts the host. One-page guide: `docs/setup/if-orbit-is-down.md` |
| 52 | **0.6.11:** Tidier pages | **RDP sessions**, **Lines**, **Placement** | RDP host tiles are quieter (a coloured edge only when a host needs a look, CPU / RAM values beside their bars), Lines has no boxes inside boxes, Placement shows its IP-range switch under the list; nothing removed or renamed |
| 53 | **19 Oct:** Blocks on a pilot room | Restrictions → profile **Pilot blocks** (room UG-103 SISL); a PC page → Restrictions card | USB pen drives, phones as storage, all downloads and Windows copy-paste history blocked on that room's PCs; each block shows ok / restart pending / error per PC |
| 54 | **0.6.16:** Upload release | Admin → Agent updates → **Upload release** | Pick the file, type the signing password (and your admin password if asked), then "Upload only" or "Roll out to all PCs" |
| 55 | **0.6.17:** Update to latest | a PC page → **Update to latest** by the PC Helper version | Type `update`: it runs now, even on a trading PC (audited); the PC's users get a message first |
| 56 | **0.6.17:** Fair rollouts | Admin → Agent updates → Automatic updates | One PC failing never stops the rollout: it is skipped and listed; only the same error on 3 PCs pauses it ("a problem with this version") |
| 57 | **PC Helper 0.7.3:** Orbit Doctor | **Overview** → Orbit health | PCs repair Orbit by themselves every 5 minutes (files, tasks, services, remote link); a repair that keeps failing shows here |
| 58 | **0.6.18:** Orbit server | **Overview** → Orbit server card | Orbit's own CPU, RAM, disk and database sizes, and the host's C: / E: free space; amber / red, and an alert before space runs out |
| 59 | **0.6.18:** Server errors | Admin → **Server errors** | Orbit's own errors grouped with a count; search, full details, Mark resolved / Delete ("Confirm it's you"); an alert when errors pile up |
| 60 | **0.6.18:** Pending in rollouts | Admin → Agent updates | "8 of 21 updated (4 waiting in Pending)": new PCs that still wait for approval are updated too; the link opens Pending |

**Don't, during the demo:** restart / shut down / Windows-update **WIN-OBU4J742GQC** (this PC: 3 people work on it and it runs Orbit itself) · take a **screenshot of this PC** (it shows other people's sessions; screenshot the demo PC only) · restart the trader PC in market hours (Orbit refuses anyway).

## 4. Optional: the full demo data (looks like 188 devices)

The live dashboard has 2–3 real PCs. To show how it looks for the whole office (branches, many RDP servers, 30 days of reports), run Orbit with built-in demo data on this PC, in two PowerShell windows (nothing touches the live system):

```powershell
# window 1: the backend with demo data
cd C:\Users\SUJEET\Downloads\Orbit\backend
$env:ORBIT_DATABASE_URL = "sqlite:///" + ($env:TEMP -replace '\\', '/') + "/orbit-demo.db"
.\.venv\Scripts\uvicorn.exe app.main:app --port 8000

# window 2: the dashboard
$env:Path = "C:\Users\SUJEET\tools\node-v24.21.0-win-x64;" + $env:Path
cd C:\Users\SUJEET\Downloads\Orbit\frontend
npm run dev
```

Open **http://localhost:5173**, sign in `admin` / `orbit-admin-123` (demo only). Remote, screenshots and power run on a simulated MeshCentral there, so they "work" at once. Close both windows (Ctrl+C) after the demo.

## 5. If something goes wrong

| Problem | Do |
|---|---|
| Dashboard doesn't load | `Get-OrbitLiveStatus.ps1` (section 1); check drive E: |
| Demo PC not on Pending after 10 min | On the PC: `C:\ProgramData\Orbit\install.log`; run Orbit Setup again |
| Remote says "No remote-control link yet" | Wait 5 minutes; the MeshCentral agent links itself |
| A control action is refused | The reason is shown (users logged in, market hours, never switch off). That is the safety rule working — say so. |
| ORBIT-LAB-02 not reachable | Ask the ops session to start it (it runs only when needed) |
