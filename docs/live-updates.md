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

   The push is `POST /api/agent/push` over the updater's channel: HTTPS pinned to the Orbit root CA, the header
   `Authorization: Orbit-Agent <update identity>` (the same per-PC identity as the updater and the policy fetch), no
   proxy, 3 s timeout, at most one push per kind every 5 s (changes in between go together). A failed push is not
   repeated (the data still comes through Zabbix); after a refusal it waits 10 minutes, after 429 the server's
   `Retry-After`. Log: `C:\ProgramData\Orbit\live.log`.
2. **Server.** `POST /api/agent/push` checks the identity (never claims a new one), stores the USB events
   (deduplicated by `key` with the `orbit.usb` Zabbix item, which reports the same events again a minute later:
   `-KeepPending` leaves them pending in the collector's state, so a lost push loses nothing) and turns them into
   alerts at once. "sessions" and "idle" pokes only tell the open dashboards to refresh; that data still comes through
   Zabbix within a minute.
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

- Lock / unlock is not watched (it needs an audit policy); sign-in, sign-out, disconnect and reconnect are.
- Sessions and idle data themselves still come through Zabbix (about a minute); the push makes the dashboard pick them
  up as soon as the backend has them, and USB events arrive with the push itself.
- Linux agents: not yet. They need the update identity the Linux updater creates; then a small udev watcher can send
  the same push.
- Automated browsers (`navigator.webdriver`, e.g. the Playwright suite) stay on polling; `window.__orbitLive = true`
  turns the stream on for a test.

## Lab checks

- On a test PC (0.3.1 with this change): plug a pen drive; the USB event and its alert show on the device page within
  a few seconds; `live.log` has no errors; `Orbit Live` shows "Running" in Task Scheduler; CPU of its `powershell.exe`
  stays near 0.
- Through Caddy: the header dot turns green, and `curl -N` on `/api/live/stream` (with a session cookie) prints `: hb`
  every 20 s (no buffering).
- A deploy: the backend stops within a few seconds and the dots come back green.
