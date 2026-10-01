# Orbit — demo guide (Phase 1 + Phase 2)

*Written 2026-10-01 for the Phase 2 demo. Everything here works on what is live today; nothing needs building. A plain-text copy is `demo.txt` in the repo root; keep both the same.*

> **Drive E: fills up around 2–3 pm on 2 Oct.** Another program writes market-data files to `E:\nsedata` (about 3.4 GB per hour in market hours); when E: is full the Orbit VM pauses. Do the demo in the morning, or have the owner of `E:\nsedata` delete old captures, or ask the ops session to move the Orbit VM to C: after office hours.

## 1. Before the demo (the evening before, or 30 minutes before)

| Check | How |
|---|---|
| Orbit is up | Open `https://192.168.5.67:8443` in a browser on this PC and sign in as `admin` (your password). If it doesn't load: run `powershell -File C:\Users\SUJEET\Downloads\Orbit\infra\host\Get-OrbitLiveStatus.ps1` and look at the VM line. The VM starts by itself after a Windows restart. |
| Drive E: has space | `Get-PSDrive E` → Free should be well above 10 GB. Another program fills E: with market-data captures (~50 GB a day); when E: is full the Orbit VM pauses. If it is low, free space on E: (not Orbit's folders) before the demo. |
| A demo PC with the agent | Section 2. Do it the day before, not in front of the boss. |

## 2. Put the agent on one demo PC (about 10 minutes, Windows admin password needed)

Use a normal Windows 10/11 PC on the office LAN (192.168.5.x) — your own PC or laptop is best. **Not** this PC (WIN-OBU4J742GQC already has it). On the trader PC only outside market hours.

1. Dashboard → **Admin → Install codes** → **New code**: pick the branch / room, valid 1 day, a few PCs → copy the code (like `K7P-4QX-M2`).
2. On the demo PC open **https://orbit-setup-taupe.vercel.app** (or `https://192.168.5.67:8443/get`; at the certificate warning click Advanced → Continue) → **Download Orbit Setup**.
3. Run it. Windows says "Windows protected your PC" → **More info → Run anyway** → **Yes** (admin password).
4. Type the install code → fill in the PC's name (alias), branch, room (user / department optional) → read the consent → **Install**. Takes 2–3 minutes.
5. **If it ends with an error about "Zabbix Agent 2 cannot be stopped"** (a known first-install bug, fixed in the next version): run Orbit Setup again, then in an **admin PowerShell** on that PC run `Restart-Service 'Zabbix Agent 2'`. Without the restart the PC never appears in Orbit.
6. Dashboard → **Pending** → tick the PC → **Approve to room**. Within 5 minutes it shows data; **Remote** and **Screenshot** work once the device page no longer says "No remote-control link yet" (a few minutes).

Other ways if Setup won't run: the PC's page **Install agent** (zip + 3 PowerShell lines), guide `docs/setup/05-first-test-pcs.md`.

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
| 11 | Scripts / software | Control → Scripts | "Show free disk space" on the demo PC; result per PC in Jobs |
| 12 | Reports | Reports → Work hours / App usage / Compliance | Excel download; compliance report for the SEBI audit |
| 13 | New PC install | Admin → Install codes + the public link | Non-technical staff install it themselves; new PCs wait on Pending |
| 14 | Staff rights + audit | Admin → Staff, Audit log | Staff get only the rights you tick; every action is logged |

**Don't, during the demo:** restart / shut down / Windows-update **WIN-OBU4J742GQC** (this PC: 3 people work on it and it runs Orbit itself) · take a **screenshot of this PC** (it shows other people's sessions) · restart the trader PC in market hours (Orbit refuses anyway). A test PC "ORBIT-LAB-01" may show on Pending (offline): harmless, the ops session removes it after the demo.

## 4. Optional: the full demo data (looks like 188 devices)

The live dashboard has 2–3 real PCs. To show how it looks for the whole office (branches, many RDP servers, 30 days of reports), run Orbit with built-in demo data on this PC, in a separate PowerShell window (nothing touches the live system):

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
| Demo PC not on Pending after 5 min | On the PC: `C:\ProgramData\Orbit\install.log`; run Orbit Setup again |
| Remote says "No remote-control link yet" | Wait 5 minutes; the MeshCentral agent links itself |
| A control action is refused | The reason is shown (users logged in, market hours, never switch off). That is the safety rule working — say so. |
