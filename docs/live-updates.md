# Live updates

Changes on a PC show on the dashboard at once, instead of after the next poll. Polling stays as it was: when any part
of this is down, the dashboard simply falls back to its normal speed (pages every 30 s, Zabbix data every minute).

## How it works

```
PC (SYSTEM task "Orbit Live")  --POST /api/agent/push-->  backend  --SSE /api/live/stream-->  open dashboards
   USB plug / sign-in / away        (pinned HTTPS,           stores USB events,          refetch the pages
                                     update identity)        publishes "X changed"       that show X
```

1. **PC → server.** `agent/updater/OrbitLive.ps1` runs as SYSTEM from the task `\Orbit\Orbit Live` (at start-up; every
   5 minutes it is started again when it is not running; below-normal priority; one copy at a time). It waits for
   Windows events and uses almost no CPU:
   - USB devices and drives: WMI `Win32_DeviceChangeEvent` / `Win32_VolumeChangeEvent` (notifications, not polling).
     On a change it runs `collectors/usb.ps1 -KeepPending` at once (the collector Zabbix runs every minute) and sends the
     new USB events in the push.
   - Sign-in, sign-out, disconnect, reconnect: the `TerminalServices-LocalSessionManager/Operational` log (21, 23, 24, 25).
   - In use / away: the session helper's files in `C:\ProgramData\Orbit\idle\`. A push only when a session appears or
     goes, or crosses 5 minutes without input.
   - Lock / unlock: the Security log (4800 locked, 4801 unlocked), through an event log watcher. Each
     event goes in the push itself ("logons", the orbit.logons entry `collectors/logons.ps1` makes of it, with its
     Windows session, `session_id`), so the login lists and the Users tab ("Locked", since when, for that session) show
     it at once. Windows writes these events only with the audit subcategory **"Other Logon/Logoff Events" (Success)**.
     The installer turns on only that subcategory (by its GUID), only Success, and keeps in
     `C:\ProgramData\Orbit\lock-audit.json` whether it did: when it was already on before Orbit, Orbit never touches it
     again; when Orbit turned it on, each update turns it on again and `-Uninstall` turns it off. It also logs RDP
     reconnect / disconnect (4778 / 4779) and the screen saver (4802 / 4803): a few events a day per user. The
     orbit.logons item reports the same lock / unlock events again within 5 minutes (stored once), so a PC whose Orbit
     Live is down still gets them.
   - The PC's details: see "Details at registration" below.

   The push is `POST /api/agent/push` over the updater's channel: HTTPS pinned to the Orbit root CA, the header
   `Authorization: Orbit-Agent <update identity>` (the same per-PC identity as the updater and the policy fetch), no
   proxy, 3 s timeout, at most one push per kind every 5 s (changes in between go together). A failed push is not
   repeated (the data still comes through Zabbix); after a refusal it waits 10 minutes, after 429 the server's
   `Retry-After`. Log: `C:\ProgramData\Orbit\live.log`.
2. **Server.** `POST /api/agent/push` checks the identity (never claims a new one), stores the USB events
   (deduplicated by `key` with the `orbit.usb` Zabbix item, which reports the same events again a minute later:
   `-KeepPending` leaves them pending in the collector's state, so a lost push loses nothing) and turns them into
   alerts at once. "sessions" and "idle" pokes only tell the open dashboards to refresh; that data still comes through
   Zabbix within a minute. "logons" (lock / unlock only) are stored by the orbit.logons code (`map_logons`,
   `store_logons`), "clipboard" (Linux copy records) by the copy-paste report's (`clipboard.store_pushed`: the
   device's `clipboard_log` level, dedupe by `key`), both in `app/agent_push_data.py`.
   Every commit in the backend publishes what changed (`app/live_events.py`, an SQLAlchemy hook): new USB and other PC
   events, logons, device status (online/offline, approved, room, type, name), RDP sessions starting, ending or changing
   state, alert status and placement status. Columns that change on every refresh (last seen, idle seconds, process
   lists) send nothing. The bus is in-process: the backend runs one uvicorn worker (its loops and limits are in-process
   too), so no PostgreSQL LISTEN/NOTIFY is needed. A second worker would need it.
3. **Server → browser.** One Server-Sent Events stream per tab, `GET /api/live/stream` (session cookie). Messages are
   invalidations only (`{"t":"device","id":538,"what":["events"]}`, `{"t":"alerts"}`, ...), filtered per user: device
   messages only for devices in the user's scope. `frontend/src/lib/live.ts` marks the matching TanStack Query keys stale,
   so the open page refetches through the normal API. The header dot is green while the stream is open, grey while the
   pages only poll. On an error the browser tries again after 2 s, 4 s, ... up to 60 s; when it missed messages it
   refetches everything once (`resync`).

## Details at registration

Before, a PC that Orbit Setup had just installed was on Pending only when Zabbix had its host **and** its first
`orbit.inventory` value (the item runs every 5 minutes, at a moment Zabbix spreads per item), plus up to a minute for the
host sync: until then it showed as `ZABBIX-<name>` without details. Now the PC sends them itself:

- **When.** Right after Orbit Setup has sent the PC's details (Windows: it writes `C:\ProgramData\Orbit\details.json`;
  Linux: Orbit Linux Setup touches `/var/lib/orbit/enrolled-at`), and once at the start of the live task after each
  install or update. A marker (`live-details.json` on Windows, `/var/lib/orbit/live-state.json` on Linux) keeps it to
  once per device key and agent version.
- **What.** The two collectors Zabbix runs, `orbit.inventory` and `orbit.ips` (Linux: as the zabbix user), their JSON as
  they printed it: `{device_key, kinds: ["details"], details: {inventory, ips}}` (at most 60 KB; the ips part is left
  out first).
- **Only its own device** (security review D1, audit of 14 Oct 2026). A push updates the device its own update
  identity owns (checked as strictly as every push, never claimed here), or creates the one Pending device Orbit Setup
  enrolled for it: an enrollment for its key sent with this identity (Setup's enroll checked the install code, or the
  code switch is off) and an identity no other device has (409 `identity_in_use`). Without one (a manual install): 404,
  and it comes through Zabbix as before. The inventory must name exactly that key (the device's own, or the
  enrollment's; else 422), and no other device may have the key in any spelling, letter case included (409
  `key_in_use`). It never follows a Zabbix host, claims, merges or opens an identity claim: a MeshCentral node id another
  device has (or that differs from the device's own) is left out, an OS family that differs from the device's is not
  applied (`known`), and a guard refuses the whole push (409 `identity_conflict`) if the sync would still add an identity
  claim or event or change any other device.
- **Limits.** 6 pushes per PC per hour, 120 a minute in all. Failed checks count in their own bucket, and those from
  the outside entrance (8444) in buckets of their own, so a flood from the internet never makes the office PCs' answers
  429. New devices from the outside entrance: at most `OUTSIDE_NEW_PER_SOURCE` (5) per source address and
  `OUTSIDE_NEW_TOTAL` (30) in all per hour; past that 429 and one summarised alert (rule "Many new PCs from outside the
  office", Alerts tab).
- **How it is applied.** Through the Zabbix host sync itself (`sync_hosts`, with a stand-in for the Zabbix client that
  returns this one PC's values): the same parsing, new-device rules, hardware change events, type guess, networks and
  the Setup enrollment (alias, user, room request, consent). Only while Orbit has no inventory for the PC (else the
  answer is `known` and the sync keeps it current).
- **Its Zabbix host.** A new PC made this way has no Zabbix host yet; it is bound when its host's own inventory names
  its key, never by the name. Until then the sync doesn't add a second `ZABBIX-<name>` device for that host. When the
  host was already on Pending as `ZABBIX-<name>` (the sync was quicker), the push leaves it alone and makes the PC's
  own device; when the host's inventory names the key, the sync binds the host to that device and drops the
  placeholder (a pending one; an approved one stays for an admin).
- **Answers.** `created` / `updated` / `known`: done. `waiting` (a retired PC, or the sync made it in the same moment):
  a few more tries a minute apart. 404 (Setup has not sent the details yet): a few tries (Windows 30 s, 2 and 5 min;
  Linux 15 s to 5 min), then only the next trigger. Refused (401 / 403 / 409 / 413 / 422): until the next trigger.

## Linux

`orbit-live.service` (root, `agent/linux/updater/orbit_live.py`; restarted by systemd when it ends, after 12 hours or
when its file changed) does what the Windows task does, with the same push, identity (`/var/lib/orbit/update-id`, the
updater's) and limits, over the updater's pinned HTTPS code:

| Change | How it is seen | Push |
|---|---|---|
| Sign-in, sign-out | logind's session files (`/run/systemd/sessions`) and `/run/utmp`, compared every 2 s | "sessions" |
| USB devices | `/sys/bus/usb/devices`, compared every 2 s; then `orbit.usb --keep-pending` runs at once as the zabbix user | "usb" + events |
| In use / away | logind's idle hint of the desktop sessions (the collector's own code), every 15 s while one is open | "idle" |
| The machine's details | after the install / an update, and after Orbit Linux Setup (`/var/lib/orbit/enrolled-at`) | "details" |
| Copies (X11) | the recorder of each desktop session (`/opt/orbit/clip/orbit_clip.py`) over `/run/orbit/clip.sock` | "clipboard" |

No network port is opened: only the local socket `/run/orbit/clip.sock` (0666 in the root-owned `/run/orbit`) for the
copy recorders (docs/clipboard-report.md "Linux"). Lock / unlock is not reported on Linux. Log: `/var/log/orbit/live.log`;
`journalctl -u orbit-live`. `sudo python3 -I /opt/orbit/updater/orbit_live.py --once` looks once and prints what it did.

## Ports and proxy

No new port. PCs use the dashboard port they already use for updates (8443, or 8444 through the outside entrance:
`/api/agent/*` passes there). Caddy proxies `/api/live/stream` without buffering (`flush_interval -1`), and the backend
marks the stream `no-transform` so the compression leaves it alone. The backend container stops with
`--timeout-graceful-shutdown 5`: open streams are cut after 5 s on a deploy and the browsers reconnect.

## Failure = polling

| What is down | What the user sees |
|---|---|
| The stream (proxy, backend restart, too many tabs) | Grey dot; pages refresh every 30 s as before; the stream comes back by itself |
| The Orbit Live task on a PC (not installed yet, stopped, old agent) | That PC's changes come at the normal speed (Zabbix, ~1-5 minutes) |
| A push (network, server busy) | Same: that change comes at the normal speed |

## Limits and what is not covered

- Lock / unlock: Windows only (the audit subcategory above). A PC where the policy could not be set (a domain policy
  that turns it off) simply sends none.
- Sessions and idle data themselves still come through Zabbix (about a minute); the push makes the dashboard pick them
  up as soon as the backend has them. USB events, lock / unlock, Linux copy records and the details arrive with the
  push itself.
- The Users tab's "Locked" is the session's newest lock with no unlock after it, since its logon. Events from older
  agents carry no session: they count for the user's sessions, and only within a day when the logon time is unknown.
- Automated browsers (`navigator.webdriver`, e.g. the Playwright suite) stay on polling; `window.__orbitLive = true`
  turns the stream on for a test.

## Lab checks

- On a test PC (0.3.1 with this change): plug a pen drive; the USB event and its alert show on the device page within
  a few seconds; `live.log` has no errors; `Orbit Live` shows "Running" in Task Scheduler; CPU of its `powershell.exe`
  stays near 0.
- Through Caddy: the header dot turns green, and `curl -N` on `/api/live/stream` (with a session cookie) prints `: hb`
  every 20 s (no buffering).
- A deploy: the backend stops within a few seconds and the dots come back green.
- Lock / unlock: `auditpol /get /subcategory:{0CCE921C-69AE-11D9-BED3-505054503030}` says Success; lock the
  PC (Win+L) and sign in again: the device's Logins tab shows "Locked" / "Unlocked" within a few seconds, and while
  locked its Users tab says "Locked".
- Details at registration: install a fresh test PC with Orbit Setup: it is on Pending with its model, OS and IP within
  about 10 seconds of Setup's "Done" (not `ZABBIX-<name>`); `live.log` says `details: sent to Orbit (created)`; a
  minute or two later the device has its Zabbix host (its status turns online) and there is no second device for it.
- Linux (ORBIT-LAB-LNX): `systemctl status orbit-live` is active; plug a USB stick: the event and its alert in seconds;
  `/run/orbit/clipboard-log` holds `metadata`; a fresh install with Orbit Linux Setup is on Pending with its details
  within about 20 seconds.
