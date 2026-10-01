"""Single-request timings of the heavy endpoints on the scale data (tests/load/scale_seed.py).

Every endpoint is called once "cold" (its first call since the server started) and then --repeat times "warm"; the
table shows the cold time, the warm median and max, and the response size. With --inprocess the app runs inside this
script (no server needed) and the table also counts the SQL statements of each call (to spot N+1 queries); the live
refresh is timed on its own there.

    # against a running server (tests/load/scale_server.py, ORBIT_REFRESH_SECONDS=86400 keeps the live refresh out)
    .\\.venv\\Scripts\\python.exe -m tests.load.scale_measure --base-url http://127.0.0.1:8095 --json before.json
    # in-process with SQL counts (ORBIT_DATABASE_URL set)
    .\\.venv\\Scripts\\python.exe -m tests.load.scale_measure --inprocess --stored
    # compare two runs
    .\\.venv\\Scripts\\python.exe -m tests.load.scale_measure --compare before.json after.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

SLOW_MS = 500  # the target: p95 under 500 ms (Excel downloads under 5 s)
SLOW_XLSX_MS = 5000


@dataclass
class Result:
    label: str
    status: int
    cold_ms: float
    warm_ms: float  # median of the warm calls
    warm_max_ms: float
    kb: float
    queries: int | None = None


def _ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def endpoints(get: Callable[..., Any]) -> list[tuple[str, str, dict[str, str]]]:
    """(label, path, query) for the pages people open, with the parameters the UI sends."""
    devs = get("/api/devices", params={"limit": "500"}).json()["items"]
    ids = {d["hostname"]: d["id"] for d in devs}

    def first(*names: str) -> int:
        return next(int(ids[n]) for n in [*names, *ids] if n in ids)

    pc = first("HO-R1-PC01")
    rdp = first("HO-SR-RDP01")
    shared = first("HO-R1-SPC01")
    client = first("BR1-R1-PC03")
    jobs = get("/api/jobs", params={"kind": "power.shutdown", "limit": "1"}).json().get("items") or []
    now = datetime.now(UTC)
    today = (now + timedelta(hours=5, minutes=30)).date()
    d30 = (today - timedelta(days=29)).isoformat()
    since7, since30 = _ts(now - timedelta(days=7)), _ts(now - timedelta(days=30))
    month = {"from": d30, "to": today.isoformat()}
    out: list[tuple[str, str, dict[str, str]]] = [
        ("overview", "/api/overview", {}),
        ("tree", "/api/tree", {}),
        ("devices (page, 500)", "/api/devices", {"limit": "500"}),
        ("devices (default 100)", "/api/devices", {}),
        ("devices sort=data_today", "/api/devices", {"limit": "500", "sort": "data_today"}),
        ("devices sort=data_30d", "/api/devices", {"limit": "500", "sort": "data_30d"}),
        ("devices q=br1", "/api/devices", {"limit": "500", "q": "br1"}),
        ("devices online=offline", "/api/devices", {"limit": "500", "online": "offline"}),
        ("devices/pending", "/api/devices/pending", {}),
        ("device: PC", f"/api/devices/{pc}", {}),
        ("device: RDP server", f"/api/devices/{rdp}", {}),
        ("device: shared PC", f"/api/devices/{shared}", {}),
        ("device: branch PC", f"/api/devices/{client}", {}),
        ("device metrics cpu 24h", f"/api/devices/{pc}/metrics", {"metric": "cpu", "range": "24h"}),
        ("device logons 7d", "/api/logons", {"device_id": str(pc), "from": since7, "limit": "100"}),
        ("RDP server logons 7d", "/api/logons", {"device_id": str(rdp), "from": since7, "limit": "100"}),
        ("RDP server logons 30d", "/api/logons", {"device_id": str(rdp), "from": since30, "limit": "100"}),
        ("RDP server history", "/api/rdp/history", {"server_id": str(rdp), "limit": "200"}),
        ("device data-usage 30d", f"/api/devices/{pc}/data-usage", {"range": "30d"}),
        ("device sites today", f"/api/devices/{pc}/sites", {"range": "today"}),
        ("device sites 30d", f"/api/devices/{pc}/sites", {"range": "30d"}),
        ("device activity 7d", f"/api/devices/{pc}/activity", {"days": "7"}),
        ("RDP server activity 31d", f"/api/devices/{rdp}/activity", {"days": "31"}),
        ("device events", f"/api/devices/{pc}/events", {}),
        ("device disk-health", f"/api/devices/{pc}/disk-health", {}),
        ("device power", f"/api/devices/{pc}/power", {}),
        ("rdp/sessions", "/api/rdp/sessions", {}),
        ("rdp/servers", "/api/rdp/servers", {}),
        ("rdp/history (200)", "/api/rdp/history", {"limit": "200"}),
        ("rdp/history username", "/api/rdp/history", {"username": "neha", "limit": "200"}),
        ("logons 7d (page)", "/api/logons", {"from": since7, "limit": "100"}),
        ("logons 30d", "/api/logons", {"from": since30, "limit": "100"}),
        ("logons 30d event=logon", "/api/logons", {"from": since30, "event": "logon", "limit": "100"}),
        ("logons 30d username", "/api/logons", {"from": since30, "username": "neha", "limit": "100"}),
        ("logons 30d page 6", "/api/logons", {"from": since30, "limit": "100", "offset": "500"}),
        ("security", "/api/security", {}),
        ("disk-health", "/api/disk-health", {}),
        ("windows-updates", "/api/windows-updates", {}),
        ("work-hours today", "/api/reports/work-hours", {}),
        ("work-hours 30d", "/api/reports/work-hours", month),
        ("work-hours.xlsx 30d", "/api/reports/work-hours.xlsx", month),
        ("app-usage today", "/api/reports/app-usage", {}),
        ("app-usage 30d", "/api/reports/app-usage", month),
        ("app-usage.xlsx 30d", "/api/reports/app-usage.xlsx", month),
        ("compliance", "/api/reports/compliance", {}),
        ("compliance.xlsx", "/api/reports/compliance.xlsx", {}),
        ("jobs (page 25)", "/api/jobs", {"limit": "25"}),
        ("jobs kind=power", "/api/jobs", {"kind": "power", "limit": "25"}),
        ("jobs status=open", "/api/jobs", {"status": "open", "limit": "25"}),
        ("jobs device_id", "/api/jobs", {"device_id": str(pc), "limit": "25"}),
        ("messages (recent 20)", "/api/jobs", {"kind": "message", "limit": "20"}),
        ("control/devices", "/api/control/devices", {"right": "power.control"}),
        ("usage/top today", "/api/usage/top", {}),
        ("usage/top 30d", "/api/usage/top", {"range": "30d", "limit": "10"}),
        ("sites today", "/api/sites", {}),
        ("sites 30d", "/api/sites", {"range": "30d"}),
        ("audit (500)", "/api/audit", {"limit": "500"}),
        ("audit action=login", "/api/audit", {"action": "login", "limit": "500"}),
        ("audit page 20", "/api/audit", {"limit": "500", "offset": "10000"}),
        ("lines", "/api/lines", {}),
        ("firewalls", "/api/firewalls", {}),
        ("networks", "/api/networks", {}),
        ("install-codes", "/api/install-codes", {}),
        ("users", "/api/users", {}),
        ("power/schedules", "/api/power/schedules", {}),
    ]
    if jobs:
        out.append(("job: night shutdown", f"/api/jobs/{jobs[0]['id']}", {}))
    return out


def measure(
    get: Callable[..., Any], repeat: int, counter: Callable[[], int] | None = None, only: str | None = None
) -> list[Result]:
    results = []
    for label, path, params in endpoints(get):
        if only and only.lower() not in label.lower():
            continue
        before = counter() if counter else 0
        t0 = time.perf_counter()
        r = get(path, params=params)
        cold = (time.perf_counter() - t0) * 1000
        queries = counter() - before if counter else None
        warm = []
        for _ in range(repeat if r.status_code == 200 else 0):
            t0 = time.perf_counter()
            get(path, params=params)
            warm.append((time.perf_counter() - t0) * 1000)
        res = Result(
            label,
            r.status_code,
            round(cold, 1),
            round(statistics.median(warm), 1) if warm else 0.0,
            round(max(warm), 1) if warm else 0.0,
            round(len(r.content) / 1024, 1),
            queries,
        )
        results.append(res)
        print(_row(res), flush=True)
    return results


def _limit(label: str) -> int:
    return SLOW_XLSX_MS if ".xlsx" in label else SLOW_MS


def _row(r: Result) -> str:
    flag = " SLOW" if max(r.cold_ms, r.warm_max_ms) > _limit(r.label) else ""
    q = f"{r.queries:>6}" if r.queries is not None else ""
    return f"{r.label:<28}{r.status:>5}{r.cold_ms:>9.0f}{r.warm_ms:>9.0f}{r.warm_max_ms:>9.0f}{r.kb:>9.0f}{q}{flag}"


def header(with_queries: bool) -> str:
    q = f"{'SQL':>6}" if with_queries else ""
    return f"{'endpoint':<28}{'HTTP':>5}{'cold ms':>9}{'warm ms':>9}{'max ms':>9}{'KB':>9}{q}"


def run_http(args: argparse.Namespace) -> list[Result]:
    with httpx.Client(base_url=args.base_url, timeout=120) as c:
        r = c.post("/api/auth/login", json={"username": args.user, "password": args.password})
        r.raise_for_status()
        print(header(False))
        return measure(c.get, args.repeat, only=args.only)


def run_inprocess(args: argparse.Namespace) -> list[Result]:
    """The app in this process (TestClient) with a SQL statement counter; the live refresh is timed on its own."""
    from fastapi.testclient import TestClient
    from sqlalchemy import event

    from app.config import Settings, get_settings
    from app.live import LiveState, refresh
    from app.main import create_app

    base = get_settings()
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=base.database_url,
        refresh_seconds=86400,
        control_loops=False,
        auto_migrate=False,
        auto_seed=False,
    )
    app = create_app(settings)
    if args.stored:
        from tests.load.scale_server import StoredUsageDemo

        app.state.provider = StoredUsageDemo()
    count = {"n": 0}

    @event.listens_for(app.state.engine, "before_cursor_execute")
    def _count(*_args: Any) -> None:
        count["n"] += 1

    with TestClient(app, base_url="http://testserver", raise_server_exceptions=False) as c:
        r = c.post("/api/auth/login", json={"username": args.user, "password": args.password})
        r.raise_for_status()
        for n in range(2):
            with app.state.sessionmaker() as db:
                before = count["n"]
                t0 = time.perf_counter()
                refresh(db, app.state.provider, LiveState(0), force=True)
                ms = (time.perf_counter() - t0) * 1000
            print(f"live refresh {'(first)' if n == 0 else '(again)':<15}{ms:>9.0f} ms{count['n'] - before:>6} SQL")
        app.state.live_state.last = time.monotonic()  # the requests below never refresh again
        print(header(True))
        return measure(c.get, args.repeat, counter=lambda: count["n"], only=args.only)


def compare(before_path: str, after_path: str) -> None:
    def load(p: str) -> dict[str, dict[str, Any]]:
        with open(p, encoding="utf-8") as fh:
            return {r["label"]: r for r in json.load(fh)}

    before, after = load(before_path), load(after_path)
    print(f"{'endpoint':<28}{'before cold':>12}{'before warm':>12}{'after cold':>11}{'after warm':>11}")
    for label, b in before.items():
        a = after.get(label)
        if a is None:
            continue
        print(f"{label:<28}{b['cold_ms']:>12.0f}{b['warm_ms']:>12.0f}{a['cold_ms']:>11.0f}{a['warm_ms']:>11.0f}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Orbit single-request timings on the scale data")
    ap.add_argument("--base-url", default="http://127.0.0.1:8095")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password", default="orbit-admin-123")
    ap.add_argument("--repeat", type=int, default=5, help="warm calls per endpoint")
    ap.add_argument("--only", help="only endpoints whose label contains this text")
    ap.add_argument("--inprocess", action="store_true", help="run the app here and count SQL statements")
    ap.add_argument("--stored", action="store_true", help="in-process: read the stored data-usage and site rows")
    ap.add_argument("--json", help="save the results to this file")
    ap.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"), help="compare two saved runs")
    args = ap.parse_args()
    if args.compare:
        compare(*args.compare)
        return 0
    results = run_inprocess(args) if args.inprocess else run_http(args)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump([asdict(r) for r in results], fh, indent=1)
    slow = [r for r in results if r.status == 200 and max(r.cold_ms, r.warm_max_ms) > _limit(r.label)]
    bad = [r for r in results if r.status != 200]
    print(f"\n{len(results)} endpoints, {len(slow)} over the limit, {len(bad)} not 200")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
