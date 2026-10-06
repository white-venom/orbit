# Orbit — demo guide (Phase 1 + Phase 2)

*Updated 2026-10-06: the 6 Oct ship (server 0.3.0) adds the "New" rows of section 3 once orbit-d6 has deployed it; the PCs keep agent 0.2.6 until the next agent release. Before that: agent 0.2.6 live since 4 Oct, the screenshot fix and the script "Show free disk space" since 1 Oct, a ready demo PC (ORBIT-LAB-02). A plain-text copy is `demo.txt` in the repo root; keep both the same.*

> **Drive E: fills up around 2–3 pm on 2 Oct.** Another program writes market-data files to `E:\nsedata` (about 3.4 GB per hour in market hours); when E: is full the Orbit VM pauses. Do the demo in the morning, or have the owner of `E:\nsedata` delete old captures, or ask the ops session to move the Orbit VM to C: after office hours. Check: `Get-PSDrive E` (Free well above 10 GB).

## 1. Before the demo (about 5 minutes)

| Check | How |
|---|---|
| Orbit is up | Open `https://192.168.5.67:8443` on this PC and sign in as `admin` (your password). If it doesn't load: `powershell -File C:\Users\SUJEET\Downloads\Orbit\infra\host\Get-OrbitLiveStatus.ps1` and look at the VM line. The VM starts by itself after a Windows restart. |
| Drive E: has space | See the note above. |
| Already done | The screenshot fix is live and "Show free disk space" is in Control → Scripts (both checked on ORBIT-LAB-02 on 1 Oct night). |
| Which version | The bottom of your user menu (top right): **Orbit 0.3.0** = the 6 Oct ship is live (the "New" rows work); **Orbit 0.2.6** = not yet (skip them). During a deploy the page shows "Orbit is being updated" for a minute and comes back by itself. |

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
