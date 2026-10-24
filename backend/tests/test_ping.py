"""The Ping tab: option limits, the private-range rule, job limits, audit, port check, mocked ICMP, the PC source."""

from __future__ import annotations

import socket
import time
from typing import Any

import pytest
from conftest import staff_client
from control_helpers import audit_rows, dev_id, link_devices, step_up
from fastapi.testclient import TestClient

from app import ping as pg
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.errors import ApiError
from app.mesh import CommandResult

PC = "HO-R1-PC01"


def opts(**kw: Any) -> pg.Options:
    base: dict[str, Any] = dict(
        source="server", kind="ping", targets=["192.168.1.5"], port=None, count=4, interval=1.0, timeout=2.0, size=32
    )
    base.update(kw)
    return pg.check_options(**base)


def test_option_limits() -> None:
    assert opts().count == 4
    assert opts(count=None).count is None
    for bad in (
        dict(count=0),
        dict(count=501),
        dict(interval=0.1),
        dict(interval=11),
        dict(timeout=0.4),
        dict(timeout=11),
        dict(size=31),
        dict(size=1473),
        dict(targets=[]),
        dict(targets=[f"10.0.0.{i}" for i in range(11)]),
        dict(kind="port", port=0),
        dict(kind="port", port=70000),
        dict(kind="port", port=None),
        dict(kind="trace", targets=["10.0.0.1", "10.0.0.2"]),
        dict(kind="trace", source="pc"),
        dict(source="cloud"),
        dict(kind="nmap"),
    ):
        with pytest.raises(ApiError):
            opts(**bad)
    assert opts(count=500, interval=0.2, timeout=0.5, size=1472).size == 1472


def test_private_range_rule() -> None:
    fake = lambda name: ["8.8.8.8"] if name == "google.example" else ["192.168.5.9"]  # noqa: E731
    own = {"203.0.113.9"}
    for ok in ("10.1.2.3", "172.16.0.1", "172.31.255.1", "192.168.5.1", "100.64.1.1", "203.0.113.9", "pc01"):
        assert pg.check_target(ok, own, False, fake) == ok
    for bad in (
        "8.8.8.8",
        "172.32.0.1",
        "100.128.0.1",
        "google.example",
        "127.0.0.1",
        "169.254.169.254",
        "0.0.0.0",
        "224.0.0.1",
        "bad name!",
    ):
        with pytest.raises(ApiError):
            pg.check_target(bad, own, False, fake)
    # A super admin may use public addresses, but loopback and the cloud metadata address stay refused.
    assert pg.check_target("8.8.8.8", own, True, fake) == "8.8.8.8"
    for bad in ("127.0.0.1", "169.254.169.254"):
        with pytest.raises(ApiError):
            pg.check_target(bad, own, True, fake)


def test_stats_and_jitter() -> None:
    s = pg.Stat()
    for ms in (10.0, 20.0, 15.0):
        s.add(True, ms, None)
    s.add(False, None, "No answer")
    out = s.out()
    assert (out["sent"], out["received"], out["loss_pct"]) == (4, 3, 25.0)
    assert (out["min_ms"], out["avg_ms"], out["max_ms"]) == (10.0, 15.0, 20.0)
    assert out["jitter_ms"] == 7.5  # |20-10| and |15-20|, mean
    assert out["last_error"] == "No answer"


def test_port_check_against_a_local_socket() -> None:
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    p = pg.server_tcp("127.0.0.1", port, 2.0)
    assert p.status == "open" and p.ok and p.ms is not None
    srv.close()
    closed = pg.server_tcp("127.0.0.1", port, 2.0)
    assert closed.status in ("closed", "timeout") and not closed.ok


def test_parse_pc_output_samples() -> None:
    out = (
        "noise\r\n"
        "ORBIT-PING|192.168.1.5|ok|3|128|\r\n"
        "ORBIT-PING|192.168.1.5|timeout|||No answer\r\n"
        "ORBIT-PING|192.168.1.6|open|12.5||\r\n"
        "ORBIT-PING|192.168.1.6|closed|||Refused\r\n"
        "ORBIT-PING|pc9|error|||No such host is known\r\n"
        "ORBIT-PING|broken\r\n"
    )
    rows = pg.parse_pc_output(out)
    assert [(t, p.status) for t, p in rows] == [
        ("192.168.1.5", "ok"),
        ("192.168.1.5", "timeout"),
        ("192.168.1.6", "open"),
        ("192.168.1.6", "closed"),
        ("pc9", "error"),
    ]
    assert rows[0][1].ms == 3.0 and rows[0][1].ttl == 128 and rows[2][1].ms == 12.5
    assert rows[4][1].detail == "No such host is known"


def test_pc_script_has_the_numbers_and_no_stray_quotes() -> None:
    s = pg.pc_script(opts(source="pc", targets=["10.0.0.5", "pc'01"], size=64, interval=0.5, timeout=1.5), 3)
    assert "$rounds = 3; $gap = 500; $wait = 1500" in s and "byte[] 64" in s and "'pc01'" in s
    s2 = pg.pc_script(opts(source="pc", kind="port", port=3389), 1)
    assert "$port = 3389" in s2 and "ConnectAsync" in s2


def wait_done(c: TestClient, job_id: str, timeout: float = 10.0) -> dict[str, Any]:
    end = time.time() + timeout
    while time.time() < end:
        body = c.get(f"/api/ping/jobs/{job_id}").json()
        if body["state"] != "running":
            return body  # type: ignore[no-any-return]
        time.sleep(0.05)
    raise AssertionError("ping job did not end")


def device_ip(c: TestClient) -> str:
    d = c.get(f"/api/devices/{dev_id(c, PC)}").json()
    assert d["ips"], "the demo PC has no IPs"
    return str(d["ips"][0]["ip"])


def test_server_ping_job_audit_and_polling(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    answers = iter(
        [pg.Probe(True, "ok", ms=5.0), pg.Probe(False, "timeout", detail="No answer"), pg.Probe(True, "ok", ms=9.0)]
    )
    monkeypatch.setattr(pg, "server_icmp", lambda t, timeout, size: next(answers))
    ip = device_ip(admin)
    device = dev_id(admin, PC)
    r = admin.post(f"/api/devices/{device}/ping", json={"device_ips": [ip], "count": 3, "interval": 0.2})
    assert r.status_code == 200, r.text
    job = r.json()["id"]
    body = wait_done(admin, job)
    assert body["state"] == "done" and body["next_seq"] == 3
    s = body["summary"][ip]
    assert (s["sent"], s["received"], s["loss_pct"], s["min_ms"], s["max_ms"]) == (3, 2, 33.3, 5.0, 9.0)
    # "after" returns only the newer replies.
    later = admin.get(f"/api/ping/jobs/{job}", params={"after": 2}).json()
    assert [x["seq"] for x in later["replies"]] == [3]
    row = audit_rows(admin, "ping.start")[-1]
    assert row["result"] == "ok" and row["source"] == "server" and row["kind"] == "ping"
    assert row["targets"] == [ip] and row["count"] == 3 and row["username"]


def test_typed_address_rules_and_audit_of_refusal(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pg, "server_icmp", lambda t, timeout, size: pg.Probe(True, "ok", ms=1.0))
    device = dev_id(admin, PC)
    staff = staff_client(admin, "ping.viewer", ["devices.view"], {"all": True})
    r = staff.post(f"/api/devices/{device}/ping", json={"extra": "8.8.8.8"})
    assert r.status_code == 422 and "office" in r.json()["detail"]
    assert audit_rows(admin, "ping.start")[-1]["result"] == "refused"
    ok = staff.post(f"/api/devices/{device}/ping", json={"extra": "192.168.99.9, 10.9.9.9", "count": 1})
    assert ok.status_code == 200 and ok.json()["targets"] == ["192.168.99.9", "10.9.9.9"]
    assert admin.post(f"/api/devices/{device}/ping", json={"extra": "8.8.8.8", "count": 1}).status_code == 200
    # An address that is not the PC's own can't be passed as "its address".
    assert staff.post(f"/api/devices/{device}/ping", json={"device_ips": ["10.200.200.200"]}).status_code == 422


def test_job_limits_and_stop(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pg, "server_icmp", lambda t, timeout, size: pg.Probe(True, "ok", ms=1.0))
    device = dev_id(admin, PC)
    ids = []
    for _ in range(3):
        r = admin.post(f"/api/devices/{device}/ping", json={"extra": "192.168.1.1", "count": None, "interval": 10})
        assert r.status_code == 200, r.text
        ids.append(r.json()["id"])
    r = admin.post(f"/api/devices/{device}/ping", json={"extra": "192.168.1.1", "count": None})
    assert r.status_code == 429 and r.json()["code"] == "too_many_pings"
    stopped = admin.post(f"/api/ping/jobs/{ids[0]}/stop").json()
    assert wait_done(admin, ids[0])["state"] == "stopped" and stopped["id"] == ids[0]
    assert admin.post(f"/api/devices/{device}/ping", json={"extra": "192.168.1.1", "count": 1}).status_code == 200
    for i in ids[1:]:
        admin.post(f"/api/ping/jobs/{i}/stop")
    # Someone else's job is not visible.
    other = staff_client(admin, "ping.other", ["devices.view"], {"all": True})
    assert other.get(f"/api/ping/jobs/{ids[1]}").status_code == 404


def test_overall_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    m = pg.PingManager()
    monkeypatch.setattr(pg, "run_server", lambda job: job.stop.wait(5))
    o = opts(count=None)
    for u in range(pg.MAX_JOBS_ALL):
        m.start(u, f"u{u}", 1, o)
    with pytest.raises(ApiError) as e:
        m.start(99, "x", 1, o)
    assert e.value.status == 429
    for j in m.jobs.values():
        j.stop.set()


def test_jobs_are_forgotten_after_ten_minutes() -> None:
    m = pg.PingManager()
    job = pg.Job("a", 1, "u", 1, opts())
    job.ended = time.time() - pg.KEEP_AFTER_END - 1
    m.jobs["a"] = job
    assert m.get("a") is None


def test_from_this_pc(admin: TestClient) -> None:
    mesh = link_devices(admin, [PC])
    device = dev_id(admin, PC)
    ip = device_ip(admin)
    node = next(iter(mesh.nodes))
    mesh.outputs[node] = CommandResult(
        ok=True, output=f"ORBIT-PING|{ip}|ok|2|128|\r\nORBIT-PING|{ip}|timeout|||No answer\r\n", exit_code=0
    )
    step_up(admin, DEV_ADMIN_PASSWORD)
    r = admin.post(
        f"/api/devices/{device}/ping", json={"source": "pc", "device_ips": [ip], "count": 2, "interval": 0.2}
    )
    assert r.status_code == 200, r.text
    body = wait_done(admin, r.json()["id"])
    assert body["state"] == "done" and body["summary"][ip]["received"] == 1 and body["summary"][ip]["sent"] == 2
    script = mesh.calls_of("run_command")[-1].args["script"]
    assert "System.Net.NetworkInformation.Ping" in script and ip in script
    assert audit_rows(admin, "ping.start")[-1]["source"] == "pc"


def test_from_this_pc_rights_and_offline(admin: TestClient) -> None:
    mesh = link_devices(admin, [PC])
    device = dev_id(admin, PC)
    step_up(admin, DEV_ADMIN_PASSWORD)
    viewer = staff_client(admin, "ping.noremote", ["devices.view"], {"all": True})
    assert viewer.post(f"/api/devices/{device}/ping", json={"source": "pc", "extra": "10.1.1.1"}).status_code == 403
    nobody = staff_client(admin, "ping.noview", ["remote.control"], {"all": True})
    assert nobody.post(f"/api/devices/{device}/ping", json={"extra": "10.1.1.1"}).status_code == 403
    mesh.nodes[next(iter(mesh.nodes))].online = False
    from app.mesh.sync import sync_nodes

    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        sync_nodes(db, mesh)
    r = admin.post(f"/api/devices/{device}/ping", json={"source": "pc", "extra": "10.1.1.1"})
    assert r.status_code == 409 and r.json()["code"] == "device_offline"


def test_pc_gives_no_answer_ends_in_error(admin: TestClient) -> None:
    mesh = link_devices(admin, [PC])
    device = dev_id(admin, PC)
    mesh.outputs[next(iter(mesh.nodes))] = CommandResult(ok=False, error="The script failed on this PC", exit_code=1)
    step_up(admin, DEV_ADMIN_PASSWORD)
    r = admin.post(f"/api/devices/{device}/ping", json={"source": "pc", "extra": "10.1.1.1", "count": 1})
    body = wait_done(admin, r.json()["id"])
    assert body["state"] == "error" and "failed" in body["error"]


TRACE_REACHED = """\
 1?: [LOCALHOST]                      pmtu 1500
 1:  192.168.5.1                                           0.512ms
 1:  192.168.5.1                                           0.480ms
 2:  no reply
 2:  no reply
 3:  10.0.0.1                                              1.200ms asymm  4
 3:  10.0.0.1                                              1.400ms asymm  4
 4:  192.168.22.1                                          3.100ms reached
     Resume: pmtu 1500 hops 4 back 4
"""

TRACE_UNREACHABLE = """\
 1?: [LOCALHOST]                      pmtu 1500
 1:  192.168.5.1                                           0.400ms
 2:  192.168.5.1                                           0.900ms !H
     Resume: pmtu 1500
"""

TRACE_TOO_MANY = (
    " 1?: [LOCALHOST]  pmtu 1500\n"
    + "".join(f" {i}:  no reply\n" for i in range(1, 4))
    + "     Too many hops: pmtu 1500\n     Resume: pmtu 1500\n"
)


def test_parse_tracepath_samples() -> None:
    hops = pg.parse_tracepath(TRACE_REACHED)
    assert [(h["hop"], h["address"]) for h in hops] == [
        (1, "192.168.5.1"),
        (2, None),
        (3, "10.0.0.1"),
        (4, "192.168.22.1"),
    ]
    assert hops[0]["avg_ms"] == 0.5 and hops[1]["avg_ms"] is None and hops[1]["loss_pct"] == 100.0
    assert hops[2]["avg_ms"] == 1.3
    un = pg.parse_tracepath(TRACE_UNREACHABLE)
    assert [h["hop"] for h in un] == [1, 2] and un[1]["note"] == "Host unreachable"
    many = pg.parse_tracepath(TRACE_TOO_MANY)
    assert len(many) == 3 and all(h["address"] is None for h in many)
    assert pg.parse_tracepath("") == [] and pg.parse_tracepath(None) == []


def test_tracepath_missing_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    import shutil

    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(RuntimeError, match="Trace route isn't available on this server"):
        pg.run_tracepath("192.168.1.5")


def test_trace_job_through_the_api(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pg, "run_tracepath", lambda target, seconds=25.0: TRACE_REACHED)
    device = dev_id(admin, PC)
    r = admin.post(f"/api/devices/{device}/ping", json={"kind": "trace", "extra": "192.168.22.1"})
    assert r.status_code == 200, r.text
    body = wait_done(admin, r.json()["id"])
    assert body["state"] == "done" and len(body["hops"]) == 4
    assert body["hops"][-1]["address"] == "192.168.22.1"


def test_trace_job_without_tracepath_ends_in_error(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    import shutil

    monkeypatch.setattr(shutil, "which", lambda name: None)
    device = dev_id(admin, PC)
    r = admin.post(f"/api/devices/{device}/ping", json={"kind": "trace", "extra": "192.168.22.1"})
    body = wait_done(admin, r.json()["id"])
    assert body["state"] == "error" and "isn't available" in body["error"]


def test_pc_output_first_line_with_a_byte_order_mark_is_kept() -> None:
    out = '\ufeffORBIT-PING|192.168.5.1|ok|0|255|\nORBIT-PING|192.168.5.1|timeout|||No answer\n'
    rows = pg.parse_pc_output(out)
    assert [r[1].status for r in rows] == ['ok', 'timeout']
