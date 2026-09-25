"""Small load test for the Orbit API: browser-like dashboard polling plus bursts of detail views.

Run it against a running backend that has the demo data (see backend/README.md, "Load test"):

    .\\.venv\\Scripts\\python.exe tests\\load\\loadtest.py --base-url http://127.0.0.1:8060
    .\\.venv\\Scripts\\python.exe tests\\load\\loadtest.py --check   # every GET endpoint once, 200 expected

Each simulated user logs in, then polls the dashboard pages (overview, devices, RDP sessions and servers,
security, lines, firewalls) every --interval seconds. The real UI polls every 30 s; the default interval of
6 s compresses about 10 minutes of use into a 2-minute run. Now and then a user opens a few device pages
(detail + metrics + logons), the RDP history or the login history. Only httpx and asyncio are used.
"""

from __future__ import annotations

import argparse
import asyncio
import random
import statistics
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field

import httpx

DEFAULT_USER = "admin"
DEFAULT_PASSWORD = "orbit-admin-123"

POLL_PAGES: list[tuple[str, str, dict[str, str]]] = [
    ("overview", "/api/overview", {}),
    ("devices", "/api/devices", {"limit": "100"}),
    ("rdp/sessions", "/api/rdp/sessions", {}),
    ("rdp/servers", "/api/rdp/servers", {}),
    ("security", "/api/security", {}),
    ("lines", "/api/lines", {}),
    ("firewalls", "/api/firewalls", {}),
]


@dataclass
class Stats:
    times: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    errors: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    error_samples: list[str] = field(default_factory=list)

    def record(self, label: str, ms: float, ok: bool, note: str = "") -> None:
        self.times[label].append(ms)
        if not ok:
            self.errors[label] += 1
            if len(self.error_samples) < 10:
                self.error_samples.append(f"{label}: {note}")


async def timed_get(
    client: httpx.AsyncClient, stats: Stats, label: str, path: str, params: dict[str, str] | None = None
) -> httpx.Response | None:
    start = time.perf_counter()
    try:
        r = await client.get(path, params=params)
    except httpx.HTTPError as exc:
        stats.record(label, (time.perf_counter() - start) * 1000, False, repr(exc))
        return None
    stats.record(label, (time.perf_counter() - start) * 1000, r.status_code == 200, f"HTTP {r.status_code}")
    return r


async def login(client: httpx.AsyncClient, user: str, password: str) -> None:
    r = await client.post("/api/auth/login", json={"username": user, "password": password})
    r.raise_for_status()


async def device_ids(client: httpx.AsyncClient) -> list[int]:
    r = await client.get("/api/devices", params={"limit": "500"})
    r.raise_for_status()
    return [int(d["id"]) for d in r.json()["items"]]


async def burst(client: httpx.AsyncClient, stats: Stats, rng: random.Random, ids: list[int]) -> None:
    """A user clicks around: a few device pages, then maybe the RDP or login history."""
    for dev in rng.sample(ids, k=min(len(ids), rng.randint(2, 4))):
        await timed_get(client, stats, "devices/{id}", f"/api/devices/{dev}")
        metric = rng.choice(["cpu", "ram", "rx", "tx"])
        await timed_get(
            client, stats, "devices/{id}/metrics", f"/api/devices/{dev}/metrics", {"metric": metric, "range": "24h"}
        )
        await timed_get(client, stats, "logons?device_id", "/api/logons", {"device_id": str(dev), "limit": "50"})
    roll = rng.random()
    if roll < 0.4:
        await timed_get(client, stats, "rdp/history", "/api/rdp/history", {"limit": "100"})
    elif roll < 0.8:
        await timed_get(client, stats, "logons", "/api/logons", {"limit": "100"})
    else:
        await timed_get(client, stats, "logons?username", "/api/logons", {"username": "neha", "limit": "100"})


async def user_loop(args: argparse.Namespace, n: int, stats: Stats, deadline: float) -> None:
    rng = random.Random(1000 + n)
    async with httpx.AsyncClient(base_url=args.base_url, timeout=30) as client:
        await login(client, args.user, args.password)
        ids = await device_ids(client)
        await asyncio.sleep(rng.uniform(0, args.interval))  # users do not all poll at the same moment
        while time.monotonic() < deadline:
            cycle_start = time.monotonic()
            # The dashboard loads its widgets in parallel, like a browser does.
            await asyncio.gather(*(timed_get(client, stats, label, p, q) for label, p, q in POLL_PAGES))
            if rng.random() < args.burst_chance:
                await burst(client, stats, rng, ids)
            await asyncio.sleep(max(0.0, args.interval - (time.monotonic() - cycle_start)))


def percentile(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    k = (len(ordered) - 1) * pct / 100
    lo = int(k)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def report(stats: Stats, seconds: float) -> int:
    total = sum(len(v) for v in stats.times.values())
    errors = sum(stats.errors.values())
    print(f"\n{total} requests in {seconds:.0f} s ({total / seconds:.1f} req/s), {errors} errors\n")
    print(f"{'endpoint':<24}{'count':>7}{'p50 ms':>9}{'p95 ms':>9}{'max ms':>9}{'errors':>8}")
    worst = 0.0
    for label in sorted(stats.times):
        v = stats.times[label]
        p95 = percentile(v, 95)
        worst = max(worst, p95)
        print(f"{label:<24}{len(v):>7}{statistics.median(v):>9.0f}{p95:>9.0f}{max(v):>9.0f}{stats.errors[label]:>8}")
    for s in stats.error_samples:
        print("error:", s)
    return 1 if errors else 0


async def run_load(args: argparse.Namespace) -> int:
    stats = Stats()
    start = time.monotonic()
    deadline = start + args.duration
    await asyncio.gather(*(user_loop(args, n, stats, deadline) for n in range(args.users)))
    return report(stats, time.monotonic() - start)


async def run_check(args: argparse.Namespace) -> int:
    """Every GET endpoint of docs/api-contract.md once, logged in as the given user."""
    async with httpx.AsyncClient(base_url=args.base_url, timeout=30) as c:
        health = await c.get("/api/health")
        await login(c, args.user, args.password)
        dev = (await c.get("/api/devices", params={"limit": "1"})).json()["items"][0]["id"]
        line = (await c.get("/api/lines")).json()["items"][0]["id"]
        fw = (await c.get("/api/firewalls")).json()["items"][0]["id"]
        paths: list[tuple[str, dict[str, str]]] = [
            ("/api/auth/me", {}),
            ("/api/users", {}),
            ("/api/permissions", {}),
            ("/api/overview", {}),
            ("/api/tree", {}),
            ("/api/devices", {}),
            ("/api/devices", {"q": "ho-r1", "type": "pc", "online": "online", "internet": "internet_ok"}),
            ("/api/devices", {"state": "pending"}),
            ("/api/devices/pending", {}),
            (f"/api/devices/{dev}", {}),
            *((f"/api/devices/{dev}/metrics", {"metric": m, "range": "24h"}) for m in ("cpu", "ram", "rx", "tx")),
            (f"/api/devices/{dev}/metrics", {"metric": "latency", "range": "1h"}),
            ("/api/security", {}),
            ("/api/rdp/sessions", {}),
            ("/api/rdp/sessions", {"q": "tally"}),
            ("/api/rdp/history", {}),
            ("/api/rdp/history", {"username": "a", "from": "2020-01-01T00:00:00Z", "to": "2099-01-01T00:00:00Z"}),
            ("/api/rdp/servers", {}),
            ("/api/logons", {}),
            ("/api/logons", {"device_id": str(dev), "event": "logon", "from": "2020-01-01T00:00:00Z"}),
            ("/api/lines", {}),
            (f"/api/lines/{line}", {}),
            *((f"/api/lines/{line}/metrics", {"metric": m, "range": "7d"}) for m in ("latency", "loss", "rx", "tx")),
            ("/api/firewalls", {}),
            (f"/api/firewalls/{fw}", {}),
            ("/api/networks", {}),
            ("/api/discovery/status", {}),
            ("/api/audit", {}),
            ("/api/audit", {"action": "auth"}),
        ]
        bad = 0 if health.status_code == 200 else 1
        print(f"{health.status_code}  /api/health")
        for path, params in paths:
            r = await c.get(path, params=params)
            if r.status_code != 200:
                bad += 1
            query = "&".join(f"{k}={v}" for k, v in params.items())
            print(f"{r.status_code}  {path}{'?' + query if query else ''}")
        print(f"\n{len(paths) + 1} GET requests, {bad} not 200")
        return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Orbit API load test")
    ap.add_argument("--base-url", default="http://127.0.0.1:8060")
    ap.add_argument("--user", default=DEFAULT_USER)
    ap.add_argument("--password", default=DEFAULT_PASSWORD)
    ap.add_argument("--users", type=int, default=10, help="concurrent dashboard users")
    ap.add_argument("--duration", type=float, default=120, help="seconds")
    ap.add_argument("--interval", type=float, default=6, help="seconds between dashboard polls per user")
    ap.add_argument("--burst-chance", type=float, default=0.5, help="chance per poll that a user opens detail pages")
    ap.add_argument("--check", action="store_true", help="call every GET endpoint once and exit")
    args = ap.parse_args()
    return asyncio.run(run_check(args) if args.check else run_load(args))


if __name__ == "__main__":
    sys.exit(main())
