# Scale test: results (2026-10-01)

Question: does the dashboard stay fast at the office's real size (about 170 PCs, 20 RDP servers, a few shared PCs, 5 branches) with 30 days of history, and later with a year of it?

## Dataset (`scale_seed.py`)

| | 30 days (`--reset`) | one year (`--reset --days 365`) |
|---|---|---|
| Branches / rooms | head office + 5 branches, 12 rooms | same |
| Devices | 220: 66 office PCs, 107 RDP-connected branch PCs, 4 shared PCs, 20 RDP servers, 2 servers, 6 switches, 5 printers, pending and unknown ones | same |
| Inventory per agent device | about 105 installed programs, 41 listening ports (real PC size; the demo has ~7 and ~5) | same |
| Logon events | 34,900 (screen locks, RDP reconnects and unlocks included) | 424,000 |
| RDP sessions (ended) | 3,100 | 39,200 |
| Events | 7,900 (PCs off every evening, on every morning) | 97,500 |
| Data used per card and day | 5,700 | 69,000 |
| Sites per device and day (firewall logs) | 124,400 | 370,000 (90 days, their retention) |
| Work hours / app usage rows | 5,600 / 56,000 (about a dozen apps per user and day) | same (30 days) |
| Control jobs / their devices | 3,100 / 23,100 (a night shutdown of every PC, screenshots, scripts, installs, messages, updates) | 37,500 / 278,000 |
| Audit log | 25,600 | 308,000 |
| Database size | 84 MB | 414 MB |

## Method

- PostgreSQL 16.15 with default settings (shared_buffers 128 MB, work_mem 4 MB), one uvicorn worker bound to 127.0.0.1, on the shared host (i5-14600K).
- `scale_server.py`: demo live values (no Zabbix), but data used and sites are read from the stored rows, as in Zabbix mode.
- Single requests (`scale_measure.py`): every endpoint once cold and 5 times warm, live refresh off during the run (timed on its own: about 180 ms every 30 s). `--inprocess` also counts SQL statements: no N+1 was found (the busiest lists run 3 to 15 statements whatever the data size; the job list runs 29 for a page of 25, a small fixed cost).
- Load (`loadtest.py`): 10 users polling every 6 s for 2 minutes (about 50 users at the UI's real 30 s), and 10 users at the real 30 s for 3 minutes.

## Single requests, 30 days (HTTP, ms; "before" = the code before this test, with demo-size inventories)

Warm medians; `scale_measure.py --compare` prints the whole list (66 calls).

| Endpoint | before | after |
|---|---|---|
| Devices page (500) | 110 | 32 |
| Overview | 30 | 26 |
| Security | 41 (322 with real-size inventories) | 57 |
| Login history, 7 days (the page's default) | 349 | 75 |
| Login history, 30 days | 1,135 | 117 |
| Login history, 30 days, event = logon | 762 | 74 |
| Sites, 30 days | 1,433 | 95 |
| App usage report, 30 days | 722 | 344 |
| App usage Excel, 30 days | 4,735 | 4,214 |
| Work hours report / Excel, 30 days | 163 / 672 | 70 / 577 |
| Compliance report / Excel | 388 / 546 | 98 / 256 |
| Device page (PC / RDP server) | 38 / 59 | 50 / 56 (bigger inventories) |
| Every other call | under 60 | under 60 |

## One year of history (in-process, ms)

| Endpoint | code before this test | after |
|---|---|---|
| Login history, 7 days: its two queries in the database | 11,500 | 60 (the whole call 79) |
| Login history, 30 days: its two queries in the database | 45,000 | 190 (the whole call 209) |
| Compliance report / Excel | over 4,000 / over 4,000 | 146 / 304 |
| Everything else | | under 400 (Excel: work hours 0.6 s, app usage 4.1 s) |

The only unbounded call left: `/api/logons` without `from` counts every stored row (1.1 s at a year; the page itself takes 1 ms). The UI always sends a range.

## Load

p95 in ms, 0 errors in every run.

| Endpoint | stress, before (demo inventories) | stress, after (real-size inventories) | UI rate, after |
|---|---|---|---|
| overview | 675 | 527 | 245 |
| devices | 730 | 443 | 241 |
| security | 489 | 704 | 276 |
| rdp/sessions | 419 | 525 | 219 |
| rdp/servers | 490 | 416 | 199 |
| devices/{id} | 545 | 562 | 215 |
| logons (no range: all rows) | 1,390 | 438 | 268 |
| lines / firewalls | 356 / 376 | 332 / 376 | 172 / 152 |

Stress = 10 users polling every 6 s (about 50 users at the UI's rate); UI rate = 10 users every 30 s. Under stress the single worker is the limit: `lines` takes 5 ms alone but waits about 330 ms in the queue, and the Security page (57 ms of Python alone, with 15 times bigger inventories than before) waits longest.

## What was changed

1. `app/logons.py` (login history, the device page's last logons, the compliance report's login counts): the reconnect / password-check rules compared `extract(epoch …)` differences, so PostgreSQL read every event of a user on a machine for each row; the "already had a session" rule read the user's whole history. Now: plain ranges on `at` on PostgreSQL (the same test; SQLite keeps the epoch form), the duplicate rule as "no earlier duplicate" (a newest-first page stops after its rows), and only the latest earlier logon is checked (a real logoff after it is also after every older one). The same rows on 35,000 and 424,000 events (old and new SQL compared on one snapshot). `visible_conditions` no longer takes the list's filters (callers in `routers/logons.py`, `views.py`, `reports.py` updated).
2. `app/data_usage.py`: the device list's data totals are added up per device in the database (one row per device instead of 5,600 ORM objects on every refresh); daily rows are read as plain columns.
3. `app/site_usage.py` + `routers/usage.py`: the fleet sites page adds up per source and site in the database (`by_day=False`): 124,000 rows became about 10,000.
4. `app/reports.py` (performance only): work-hours and app-usage rows are read as plain columns.
5. `app/risk.py`: the rule lookups per installed program and open port are cached (`lru_cache`): with real-size inventories the Security page ran about 750,000 regular-expression searches per call.
6. `app/views.py` `device_list_query()` (used by overview, devices list and pending, RDP servers, tree, usage, reports): the lists don't load the installed-program and open-port JSON (most of a device row) they never show.

No index or migration was needed: the remaining lookups on columns without an index (`events.device_id`, `rdp_sessions.client_device_id`, the audit target) take at most 16-270 ms at a year and only on rare paths.

Tests: `tests/test_scale_queries.py` (the new data totals and site sums give the same answer as the per-row versions; the duplicate rule shows each group's first row). The existing login, report, data-usage and site tests pass on SQLite and PostgreSQL 16.

## Open points (decisions)

- App usage Excel for 30 days takes about 4.2 s (under the 5 s target) and grows with the range (up to 366 days allowed). It is openpyxl itself (about 7 µs per cell, 450,000 cells); lxml or write-only mode save under 0.5 s (measured). A faster writer (XlsxWriter) or a shorter allowed range for the Daily sheet would fix it.
- One uvicorn worker: fine at the UI's rate (every p95 under 280 ms with 10 viewers); under the 5x stress load the polled pages reach a p95 of 450-700 ms. More workers need the in-memory state (live lock, login limiter, job runner) moved out first; a short cache (e.g. 30 s) of the Security page's result would also cut its share, as its inputs change only with the 5-minute inventory sync.
- Logons, events, the audit log, RDP sessions and jobs are never pruned. A year is fine now; a retention rule (like the 400 days of work hours) keeps it that way.
- Zabbix mode adds its own cost (item.get for every host, 30 s cache), which this test can't measure without Zabbix.
