"""The Ping tab on a device page: ping, port check and trace route, from the Orbit server or from the PC itself.

A job is a thread that probes the targets round by round and keeps the replies in memory. The page polls
GET /ping/jobs/{id}?after=<seq> once a second (routers/ping.py). Nothing is stored in the database except the audit
entry of every start. Jobs end by themselves (count reached, 30 minutes at most) or when the user stops them; they are
forgotten 10 minutes after they end.

From the Orbit server: ICMP through icmplib in its unprivileged mode (a Linux ICMP datagram socket; the backend
container sets net.ipv4.ping_group_range in infra/docker-compose.yml, so no root and no extra capability). The port
check opens a TCP connection and times it. From the PC: one PowerShell script through MeshCentral (as SYSTEM) per small
batch of rounds; it prints one line per probe (`ORBIT-PING|target|status|ms|ttl|detail`, parse_pc_output)."""

# ruff: noqa: E501  (the PowerShell script lines below are long strings)
from __future__ import annotations

import ipaddress
import re
import socket
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .errors import ApiError

# ---- limits (the user's safe limits) ----------------------------------------------------------------------------
MAX_COUNT = 500
MAX_RUN_SECONDS = 30 * 60  # "non-stop" ends after 30 minutes
INTERVAL = (0.2, 10.0)
TIMEOUT = (0.5, 10.0)
SIZE = (32, 1472)
MAX_TARGETS = 10
MAX_JOBS_PER_USER = 3
MAX_JOBS_ALL = 10
KEEP_AFTER_END = 600.0  # seconds
KEEP_REPLIES = 3000
MAX_HOPS = 20
PC_BATCH_SECONDS = 10.0  # one MeshCentral call covers about this much probing
MARK = "ORBIT-PING|"
KINDS = ("ping", "port", "trace")
SOURCES = ("server", "pc")

PRIVATE_NETS = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")]
_NAME = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]{0,251}[A-Za-z0-9])?$")


@dataclass
class Options:
    source: str
    kind: str
    targets: list[str]
    port: int | None
    count: int | None  # None = non-stop
    interval: float
    timeout: float
    size: int


def _bad(message: str) -> ApiError:
    return ApiError(422, "validation_error", message)


def check_options(
    source: str,
    kind: str,
    targets: list[str],
    port: int | None,
    count: int | None,
    interval: float,
    timeout: float,
    size: int,
) -> Options:
    if source not in SOURCES:
        raise _bad("Pick where to ping from: the Orbit server or this PC")
    if kind not in KINDS:
        raise _bad("Pick Ping, Port check or Trace route")
    if kind == "trace" and source != "pc":
        raise _bad(TRACE_SERVER_REFUSAL)
    if not targets:
        raise _bad("Pick at least one address")
    if len(targets) > MAX_TARGETS:
        raise _bad(f"At most {MAX_TARGETS} addresses at a time")
    if kind == "trace" and len(targets) != 1:
        raise _bad("Trace route takes one address")
    if kind == "port" and (port is None or not 1 <= port <= 65535):
        raise _bad("Port must be a number from 1 to 65535")
    if count is not None and not 1 <= count <= MAX_COUNT:
        raise _bad(f"Count must be from 1 to {MAX_COUNT}, or non-stop")
    if not INTERVAL[0] <= interval <= INTERVAL[1]:
        raise _bad(f"Wait between pings must be from {INTERVAL[0]} to {INTERVAL[1]:g} seconds")
    if not TIMEOUT[0] <= timeout <= TIMEOUT[1]:
        raise _bad(f"Time to wait for an answer must be from {TIMEOUT[0]} to {TIMEOUT[1]:g} seconds")
    if not SIZE[0] <= size <= SIZE[1]:
        raise _bad(f"Packet size must be from {SIZE[0]} to {SIZE[1]} bytes")
    return Options(source, kind, targets, port if kind == "port" else None, count, interval, timeout, size)


def split_typed(text: str | None) -> list[str]:
    return [t for t in re.split(r"[\s,;]+", text or "") if t]


def check_target(
    target: str, own_ips: set[str], super_admin: bool, resolver: Callable[[str], list[str]] | None = None
) -> str:
    """The target as it will be used, or a 422. The PC's own IPs are always fine. A typed address must be a private
    address (10/8, 172.16/12, 192.168/16, 100.64/10); a super admin may also use public addresses. Loopback,
    link-local (the cloud metadata address), multicast and "any" are refused for everyone."""
    t = target.strip()
    if t in own_ips:
        return t
    try:
        addrs = [ipaddress.ip_address(t)]
    except ValueError:
        if not _NAME.match(t):
            raise _bad(f"'{t[:60]}' is not an IP address or a name") from None
        try:
            addrs = [ipaddress.ip_address(a) for a in (resolver or _resolve)(t)]
        except OSError:
            addrs = []
        if not addrs:
            if super_admin:
                return t  # the PC may know a name the server doesn't
            raise _bad(f"The server can't find '{t}'. Type its IP address instead") from None
    for a in addrs:
        if a.is_loopback or a.is_link_local or a.is_multicast or a.is_unspecified or a.is_reserved:
            raise _bad(f"'{t}' is not an address you can ping from here")
        if not super_admin and not (a.version == 4 and any(a in n for n in PRIVATE_NETS)):
            raise _bad(f"'{t}' is outside the office. Only office (private) addresses can be pinged")
    return t


def _resolve(name: str) -> list[str]:
    return sorted({str(i[4][0]) for i in socket.getaddrinfo(name, None)})


# ---- numbers ---------------------------------------------------------------------------------------------------
@dataclass
class Stat:
    sent: int = 0
    received: int = 0
    min: float | None = None
    max: float | None = None
    total: float = 0.0
    last: float | None = None
    jitter_sum: float = 0.0
    jitter_n: int = 0
    last_error: str | None = None

    def add(self, ok: bool, ms: float | None, error: str | None) -> None:
        self.sent += 1
        if not ok or ms is None:
            self.last_error = error or self.last_error
            return
        self.received += 1
        self.total += ms
        self.min = ms if self.min is None else min(self.min, ms)
        self.max = ms if self.max is None else max(self.max, ms)
        if self.last is not None:
            self.jitter_sum += abs(ms - self.last)
            self.jitter_n += 1
        self.last = ms

    def out(self) -> dict[str, Any]:
        loss = round(100.0 * (self.sent - self.received) / self.sent, 1) if self.sent else 0.0
        return {
            "sent": self.sent,
            "received": self.received,
            "loss_pct": loss,
            "min_ms": None if self.min is None else round(self.min, 2),
            "avg_ms": round(self.total / self.received, 2) if self.received else None,
            "max_ms": None if self.max is None else round(self.max, 2),
            "jitter_ms": round(self.jitter_sum / self.jitter_n, 2) if self.jitter_n else None,
            "last_error": self.last_error,
        }


@dataclass
class Probe:
    ok: bool
    status: str  # ok | timeout | error | open | closed
    ms: float | None = None
    ttl: int | None = None
    detail: str | None = None


# ---- the probes from the Orbit server --------------------------------------------------------------------------
def server_icmp(target: str, timeout: float, size: int) -> Probe:
    from icmplib import ping  # type: ignore[import-untyped]

    try:
        host = ping(target, count=1, interval=0, timeout=timeout, payload_size=size, privileged=False)
    except Exception as exc:  # noqa: BLE001 - every icmplib error becomes a plain line
        name = type(exc).__name__
        if name == "NameLookupError":
            return Probe(False, "error", detail="Name not found")
        if name == "SocketPermissionError":
            return Probe(False, "error", detail="The Orbit server is not allowed to send ping")
        if name in ("DestinationUnreachable", "TimeExceeded"):
            return Probe(False, "error", detail="Destination unreachable" if name[0] == "D" else "Time exceeded")
        return Probe(False, "error", detail=str(exc)[:120] or name)
    if host.is_alive and host.rtts:
        return Probe(True, "ok", ms=float(host.rtts[0]))
    return Probe(False, "timeout", detail="No answer")


def server_tcp(target: str, port: int, timeout: float) -> Probe:
    t0 = time.perf_counter()
    try:
        with socket.create_connection((target, port), timeout=timeout):
            return Probe(True, "open", ms=(time.perf_counter() - t0) * 1000.0)
    except socket.gaierror:
        return Probe(False, "error", detail="Name not found")
    except TimeoutError:
        return Probe(False, "timeout", detail="Timed out")
    except ConnectionRefusedError:
        return Probe(
            False, "closed", ms=(time.perf_counter() - t0) * 1000.0, detail="Refused: nothing listens on this port"
        )
    except OSError as exc:
        return Probe(False, "error", detail=(exc.strerror or str(exc))[:120])


# ---- the probes from the PC (PowerShell through MeshCentral) ---------------------------------------------------
def pc_script(opts: Options, rounds: int) -> str:
    """One batch: `rounds` rounds over all targets. The targets and numbers are validated, so they are safe inside quotes."""
    targets = ",".join("'" + t.replace("'", "") + "'" for t in opts.targets)
    head = (
        "$ErrorActionPreference = 'Continue'\n"
        f"$targets = @({targets})\n"
        f"$rounds = {int(rounds)}; $gap = {int(opts.interval * 1000)}; $wait = {int(opts.timeout * 1000)}\n"
    )
    out = "function Out-Line($t, $s, $ms, $ttl, $d) { [Console]::Out.WriteLine('ORBIT-PING|' + $t + '|' + $s + '|' + $ms + '|' + $ttl + '|' + $d) }\n"
    if opts.kind == "port":
        body = (
            f"$port = {int(opts.port or 0)}\n"
            "for ($i = 0; $i -lt $rounds; $i++) {\n"
            "  $t0 = Get-Date\n"
            "  foreach ($t in $targets) {\n"
            "    $c = New-Object System.Net.Sockets.TcpClient; $sw = [Diagnostics.Stopwatch]::StartNew()\n"
            "    try {\n"
            "      $task = $c.ConnectAsync($t, $port)\n"
            "      if ($task.Wait($wait)) { $sw.Stop(); Out-Line $t 'open' ([math]::Round($sw.Elapsed.TotalMilliseconds, 1)) '' '' }\n"
            "      else { Out-Line $t 'timeout' '' '' 'Timed out' }\n"
            "    } catch {\n"
            "      $m = $_.Exception.InnerException.Message; if (-not $m) { $m = $_.Exception.Message }\n"
            "      if ($m -match 'refused|actively') { Out-Line $t 'closed' '' '' 'Refused' } else { Out-Line $t 'error' '' '' ($m -replace '[\\r\\n|]+', ' ') }\n"
            "    } finally { $c.Close() }\n"
            "  }\n"
            "  $left = $gap - ((Get-Date) - $t0).TotalMilliseconds; if ($left -gt 0 -and $i -lt $rounds - 1) { Start-Sleep -Milliseconds $left }\n"
            "}\n"
        )
    else:
        body = (
            f"$buf = New-Object byte[] {int(opts.size)}\n"
            "$p = New-Object System.Net.NetworkInformation.Ping\n"
            "for ($i = 0; $i -lt $rounds; $i++) {\n"
            "  $t0 = Get-Date\n"
            "  foreach ($t in $targets) {\n"
            "    try {\n"
            "      $r = $p.Send($t, $wait, $buf)\n"
            "      if ($r.Status -eq 'Success') { Out-Line $t 'ok' $r.RoundtripTime $r.Options.Ttl '' }\n"
            "      elseif ($r.Status -eq 'TimedOut') { Out-Line $t 'timeout' '' '' 'No answer' }\n"
            "      else { Out-Line $t 'error' '' '' ([string]$r.Status) }\n"
            "    } catch {\n"
            "      $m = $_.Exception.InnerException.Message; if (-not $m) { $m = $_.Exception.Message }\n"
            "      Out-Line $t 'error' '' '' ($m -replace '[\\r\\n|]+', ' ')\n"
            "    }\n"
            "  }\n"
            "  $left = $gap - ((Get-Date) - $t0).TotalMilliseconds; if ($left -gt 0 -and $i -lt $rounds - 1) { Start-Sleep -Milliseconds $left }\n"
            "}\n"
        )
    return head + out + body


def parse_pc_output(output: str | None) -> list[tuple[str, Probe]]:
    """(target, probe) for every ORBIT-PING line the PC printed, in order. Other lines are ignored."""
    rows: list[tuple[str, Probe]] = []
    for line in (output or "").splitlines():
        # The first line can carry a byte-order mark or other noise before the marker (seen 24 Oct 2026 on a real
        # PC: the first probe of every batch was lost), so look for the marker anywhere in the line.
        at = line.find(MARK)
        if at < 0:
            continue
        parts = line[at + len(MARK) :].strip().split("|", 4)
        if len(parts) < 5:
            continue
        target, status, ms, ttl, detail = parts
        if status not in ("ok", "timeout", "error", "open", "closed"):
            continue
        try:
            ms_v = float(ms) if ms.strip() else None
        except ValueError:
            ms_v = None
        try:
            ttl_v = int(ttl) if ttl.strip() else None
        except ValueError:
            ttl_v = None
        rows.append((target, Probe(status in ("ok", "open"), status, ms_v, ttl_v, detail.strip() or None)))
    return rows


# ---- the job ---------------------------------------------------------------------------------------------------
@dataclass
class Job:
    id: str
    user_id: int
    username: str
    device_id: int
    opts: Options
    started: float = field(default_factory=time.time)
    ended: float | None = None
    state: str = "running"  # running | done | stopped | error
    error: str | None = None
    seq: int = 0
    replies: deque = field(default_factory=lambda: deque(maxlen=KEEP_REPLIES))
    stats: dict[str, Stat] = field(default_factory=dict)
    hops: list[dict[str, Any]] = field(default_factory=list)
    stop: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def add(self, target: str, p: Probe) -> None:
        with self.lock:
            self.seq += 1
            self.stats.setdefault(target, Stat()).add(p.ok, p.ms, p.detail)
            self.replies.append(
                {
                    "seq": self.seq,
                    "target": target,
                    "at": round(time.time() - self.started, 2),
                    "ms": None if p.ms is None else round(p.ms, 2),
                    "ttl": p.ttl,
                    "status": p.status,
                    "detail": p.detail,
                }
            )

    def view(self, after: int = 0) -> dict[str, Any]:
        with self.lock:
            return {
                "id": self.id,
                "state": self.state,
                "kind": self.opts.kind,
                "source": self.opts.source,
                "device_id": self.device_id,
                "targets": self.opts.targets,
                "port": self.opts.port,
                "count": self.opts.count,
                "elapsed": round((self.ended or time.time()) - self.started, 1),
                "error": self.error,
                "summary": {t: s.out() for t, s in self.stats.items()},
                "replies": [r for r in self.replies if r["seq"] > after],
                "next_seq": self.seq,
                "hops": list(self.hops),
            }


class PingManager:
    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()
        self._n = 0

    def purge(self) -> None:
        now = time.time()
        for jid in [j for j, job in self.jobs.items() if job.ended and now - job.ended > KEEP_AFTER_END]:
            self.jobs.pop(jid, None)

    def running(self, user_id: int | None = None) -> int:
        return sum(1 for j in self.jobs.values() if j.state == "running" and (user_id is None or j.user_id == user_id))

    def start(
        self, user_id: int, username: str, device_id: int, opts: Options, mesh: Any = None, node_id: str | None = None
    ) -> Job:
        with self.lock:
            self.purge()
            if self.running(user_id) >= MAX_JOBS_PER_USER:
                raise ApiError(
                    429, "too_many_pings", f"You already have {MAX_JOBS_PER_USER} pings running. Stop one first"
                )
            if self.running() >= MAX_JOBS_ALL:
                raise ApiError(429, "too_many_pings", "Too many pings are running right now. Try again in a minute")
            self._n += 1
            job = Job(f"{int(time.time())}-{self._n}-{id(opts) % 9973}", user_id, username, device_id, opts)
            for t in opts.targets:
                job.stats[t] = Stat()
            self.jobs[job.id] = job
        threading.Thread(target=self._run, args=(job, mesh, node_id), daemon=True, name=f"ping-{job.id}").start()
        return job

    def get(self, jid: str) -> Job | None:
        self.purge()
        return self.jobs.get(jid)

    def _run(self, job: Job, mesh: Any, node_id: str | None) -> None:
        try:
            if job.opts.kind == "trace":
                run_trace(job, mesh, node_id)
            elif job.opts.source == "pc":
                run_pc(job, mesh, node_id)
            else:
                run_server(job)
            job.state = "stopped" if job.stop.is_set() else "done"
        except Exception as exc:  # noqa: BLE001
            job.error = str(exc)[:200] or type(exc).__name__
            job.state = "error"
        finally:
            job.ended = time.time()


def _time_left(job: Job) -> bool:
    return not job.stop.is_set() and time.time() - job.started < MAX_RUN_SECONDS


def run_server(job: Job) -> None:
    o = job.opts
    n = 0
    while _time_left(job) and (o.count is None or n < o.count):
        t0 = time.time()
        for t in o.targets:
            if job.stop.is_set():
                return
            p = server_tcp(t, o.port or 0, o.timeout) if o.kind == "port" else server_icmp(t, o.timeout, o.size)
            job.add(t, p)
        n += 1
        if o.count is None or n < o.count:
            job.stop.wait(max(0.0, o.interval - (time.time() - t0)))


def run_pc(job: Job, mesh: Any, node_id: str | None) -> None:
    o = job.opts
    per_round = len(o.targets) * (o.timeout + o.interval)
    rounds_per_batch = max(1, int(PC_BATCH_SECONDS // max(per_round, 0.1)))
    n = 0
    while _time_left(job) and (o.count is None or n < o.count):
        rounds = rounds_per_batch if o.count is None else min(rounds_per_batch, o.count - n)
        script = pc_script(o, rounds)
        limit = int(rounds * per_round) + 30
        result = mesh.run_command(node_id, script, shell="powershell", timeout_seconds=limit)
        rows = parse_pc_output(getattr(result, "output", None))
        if not rows:
            raise RuntimeError(getattr(result, "error", None) or "The PC gave no answer. Is its remote control online?")
        for target, p in rows:
            job.add(target if target in job.stats else o.targets[0], p)
        n += rounds

TRACE_MARK = "ORBIT-TRACE|"
TRACE_SERVER_REFUSAL = (
    "Trace route runs from the PC: the Orbit server sits behind its virtual machine's network, "
    "so a trace from it can't show the office route."
)


def trace_script(opts: Options) -> str:
    """The PC's trace route: a .NET Ping loop with the TTL going 1..MAX_HOPS (the same on every Windows language, unlike
    tracert's text). The target is validated; quotes are stripped anyway. Prints `ORBIT-TRACE|hop|address-or-*|ms|note`."""
    target = opts.targets[0].replace("'", "")
    wait = int(opts.timeout * 1000)
    return (
        "$ErrorActionPreference = 'Continue'\n"
        f"$target = '{target}'; $wait = {wait}; $max = {MAX_HOPS}\n"
        "function Out-Hop($h, $a, $ms, $n) { [Console]::Out.WriteLine('ORBIT-TRACE|' + $h + '|' + $a + '|' + $ms + '|' + $n) }\n"
        "$p = New-Object System.Net.NetworkInformation.Ping\n"
        "$buf = New-Object byte[] 32\n"
        "for ($h = 1; $h -le $max; $h++) {\n"
        "  $o = New-Object System.Net.NetworkInformation.PingOptions($h, $true)\n"
        "  $r = $null\n"
        "  try {\n"
        # Windows gives no round-trip time for a "TTL expired" reply (it reads 0), so each try is timed here.
        "    for ($k = 0; $k -lt 2; $k++) { $sw = [Diagnostics.Stopwatch]::StartNew(); $r = $p.Send($target, $wait, $buf, $o); $sw.Stop(); if ($r.Status -ne 'TimedOut') { break } }\n"
        "    $el = [math]::Round($sw.Elapsed.TotalMilliseconds, 1)\n"
        "  } catch {\n"
        "    $m = $_.Exception.InnerException.Message; if (-not $m) { $m = $_.Exception.Message }\n"
        "    Out-Hop $h '*' '' ($m -replace '[\\r\\n|]+', ' '); break\n"
        "  }\n"
        "  $a = ''; if ($r.Address) { $a = $r.Address.ToString() }\n"
        "  $ms = $r.RoundtripTime; if (-not $ms) { $ms = $el }\n"
        "  if ($r.Status -eq 'Success') { Out-Hop $h $a $ms 'reached'; break }\n"
        "  elseif ($r.Status -eq 'TtlExpired') { Out-Hop $h $a $ms '' }\n"
        "  elseif ($r.Status -eq 'TimedOut') { Out-Hop $h '*' '' '' }\n"
        "  else { Out-Hop $h $a '' ([string]$r.Status); break }\n"
        "}\n"
    )


_TRACE_NOTES = {
    "DestinationHostUnreachable": "Host unreachable",
    "DestinationNetworkUnreachable": "Network unreachable",
    "DestinationUnreachable": "Destination unreachable",
    "DestinationProtocolUnreachable": "Protocol unreachable",
    "DestinationPortUnreachable": "Port unreachable",
    "BadRoute": "Bad route",
}


def parse_trace_output(output: str | None) -> list[dict[str, Any]]:
    """Hops from the ORBIT-TRACE lines, in order. The marker is looked for anywhere in a line (a byte-order mark or
    noise can sit before it on the first line). A hop printed twice keeps its first line."""
    hops: list[dict[str, Any]] = []
    seen: set[int] = set()
    for line in (output or "").splitlines():
        at = line.find(TRACE_MARK)
        if at < 0:
            continue
        parts = line[at + len(TRACE_MARK) :].strip().split("|", 3)
        if len(parts) < 4:
            continue
        try:
            n = int(parts[0])
        except ValueError:
            continue
        if n in seen or not 1 <= n <= MAX_HOPS:
            continue
        seen.add(n)
        addr = parts[1].strip()
        address = None if addr in ("", "*") else addr
        try:
            ms = float(parts[2]) if parts[2].strip() else None
        except ValueError:
            ms = None
        note = parts[3].strip()
        if note == "reached":
            note = "Reached"
        else:
            note = _TRACE_NOTES.get(note, note)
        hops.append(
            {
                "hop": n,
                "address": address,
                "avg_ms": ms if address else None,
                "loss_pct": 0.0 if address else 100.0,
                "note": note or None,
            }
        )
    return hops


def run_trace(job: Job, mesh: Any, node_id: str | None) -> None:
    o = job.opts
    limit = int(MAX_HOPS * 2 * o.timeout) + 30
    result = mesh.run_command(node_id, trace_script(o), shell="powershell", timeout_seconds=limit)
    hops = parse_trace_output(getattr(result, "output", None))
    if not hops:
        raise RuntimeError(getattr(result, "error", None) or "The PC gave no answer. Is its remote control online?")
    with job.lock:
        job.hops.extend(hops)