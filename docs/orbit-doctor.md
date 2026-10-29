# Orbit Doctor (PC Helper 0.7.3)

Request 142: "everything must heal itself as much as possible; PC Helper is installed only once per PC". Orbit Doctor
checks the PC Helper on each Windows PC and repairs what broke, also when Orbit's server can't be reached.

- **Where:** `C:\Program Files\Orbit\doctor\Orbit-Doctor.ps1` + `OrbitDoctor.Common.ps1`.
- **When:** the SYSTEM task `\Orbit\Orbit Doctor`, 3 minutes after start-up and every 5 minutes, at most 10 minutes a run,
  one run at a time. The installer registers it; the updater (every run) and Orbit Live (every 30 minutes) put it back
  when it is gone or disabled. All task work goes through the Task Scheduler's COM object, not the ScheduledTasks
  cmdlets (they hang when WMI hangs).
- **By hand** (as an administrator):
  `powershell -ExecutionPolicy Bypass -File "C:\Program Files\Orbit\doctor\Orbit-Doctor.ps1" -Only hosts,files -IgnoreBackoff`

## What it checks, in order

| Check | Looks at | Repairs |
|---|---|---|
| data | `installed.json`, `update-id.txt`, the pinned root CA, the update key | from `installed.json.bak` / `update-id.txt.bak`, `doctor\backup\`, or the verified local copy |
| files | every program file against the signed manifest of the installed version | a missing or changed file comes back from the verified local copy |
| hosts | the `orbit` line of the hosts file answers as Orbit (`/api/health`, TLS pinned to the Orbit root CA) | points it at the first address that answers: the installed one, the office ones, the ones the PC found, then the public one. Left alone while the outside door runs |
| tasks | Update, Live, Door, Policy, Policy Sign-in, Session Helper, Tray, WU Scan exist and are on | re-created from the XML the installer saved (`doctor\tasks\`), or turned on |
| monitor | OrbitMonitor / "Zabbix Agent 2" | one Orbit left disabled (a cut-off install) is turned on and started; one a person disabled is only reported; both gone: the monitoring part is reinstalled from the local copy and the kept Zabbix MSI |
| monitor_hung | (0.7.9) the monitor is Running, but no collector ran for 10 minutes (`C:\ProgramData\Orbit\collector-heartbeat`, written by every collector the monitor starts) after it ran some since its own start; not in the first 10 minutes after Windows started, a wake from sleep or the monitor's start, never while an install or the updater runs | the WMI provider hosts and the monitor's own collector processes older than 3 minutes (found in the process tree, no WMI) are stopped, then the service is stopped and started (the side-step when its process can't be ended); at most once per 15 minutes and 24 times a day, then only reported; a monitor that ran no collector since its restart is reported, never restarted again |
| remote | Orbit Remote (the MeshCentral agent) | a removed agent is put back from the kept copy; one that runs but is not connected for two runs is restarted, twice at most, then reported ("Repair remote control") |
| install | an update cut off half-way (`update-state.json` "pending") | finished from the local copy (2 tries), else rolled back to the version before, even with no rollout offered |
| clock | (0.7.9) Windows Time (W32Time) runs; the clock against the Orbit server: the median of 3 requests (the `Date` header against each round trip) | a disabled or stopped Windows Time is set to Automatic and started; more than 60 s off: `w32tm /resync /rediscover` (Windows' own time sources are kept), measured again; still off (no internet): the clock is set from the Orbit server's time, only when it looks right (year 2026 or later, 2+ samples within 5 s, a move of 24 hours at most), at most once an hour, before/after in the log |
| wmi | WMI answers within 15 s | its provider processes are stopped (at most once an hour) |

## The local copy

The updater keeps the verified package, manifest and signature of the last 2 versions in
`C:\ProgramData\Orbit\cache\<version>` (SYSTEM and Administrators only, on Windows Security's allowed list); the
installed version's copy is fetched once when it is missing. The installer keeps the signed Zabbix MSI
(`cache\monitor`) and the MeshCentral agent (`cache\remote`, also from a signed "Repair remote control" release).
Nothing is trusted because it is in the cache: every use checks the signature, the package SHA-256 and each file's
hash again. Before anything else, each run checks the updater's own files (its trust code) against the signed copy and
uses the copy when they differ.

## Back-off

A repair that did not work makes its check wait: 15 minutes, then 1 hour, 4 hours, and 24 hours. A check that is fine
or repaired ends the wait. Each check has its own.

## Safety

- Never a reboot. Never while an Orbit install runs (`install.lock`, the task "Orbit Install") or the updater runs
  (`update.lock`, which the Doctor holds for its run, so the updater waits).
- A heavy repair (an MSI reinstall, finishing or rolling back an install) waits for the market close on a Trading PC:
  the signed restriction policy says so (`stricter_allowed` false = a Trading PC outside its change window); when that
  is older than an hour on a PC seen as a Trading PC before, the default window counts (weeknights 23:45-08:00 IST,
  weekends).
- A service a person disabled is only reported (event 7040 names the account).
- Updates themselves run as the one-time task "Orbit Install" (60 minutes at most, not the updater's 25), and the
  installer copies each program folder to `<name>.new`, checks every file, then swaps it in with `<name>.old` as the
  way back.

## Reports

- `C:\ProgramData\Orbit\doctor\doctor.log`: one line per repair, failure or report, and `run: <result> (<check>
  <status>, ...)` when something happened (512 KB, one old copy `doctor.log.1`). A quiet run writes nothing.
- The Zabbix item `orbit.doctor` (every 5 minutes, from `doctor\state.json`): last run, result, each check's last
  status, the checks in back-off, the newest repairs, what was only reported, `remote_stuck`; since 0.7.9 also
  `monitor_hung_24h` and `monitor_hung_last_at` (restarts of a hung monitor), `clock_skew_seconds` (the last measure, positive = the PC is behind) and `clock_fixed_at`. It arrives through Zabbix even when HTTPS
  is down.
- Repairs of the monitoring service and Orbit Remote also go to the Alerts tab through the watchdog queue (kinds
  `service_restarted` / `service_down`; the server knows only those, so the other repairs are in `orbit.doctor`).

Reading `doctor.log`: `files: repaired: restored from the local copy of 0.7.3: collectors/ips.ps1` = fixed;
`hosts: failed: ...` = it waits (back-off) and tries again; `monitor: reported: ... disabled by OFFICE\amit` = left for
IT; `skipped: the updater runs` = busy (logged once an hour).
