"""Wake-on-LAN (queue item T10, app/wake.py, power.py, routers/power.py): the agent's orbit.power value, "Can be woken"
(yes / no / unknown with the reason), the extra confirm before Sleep, the wake-up senders on the PC's subnet, the watch
that records "woke / didn't wake", "Already on" right after a sleep, "Fix wake settings" (rights, confirm, Wi-Fi,
market hours, audit) and the Devices list filter. PowerShell checks of the generated scripts run where PowerShell is."""

from __future__ import annotations

import ipaddress
import shutil
import subprocess
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import branch_id, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import jobs as jobs_mod
from app import power, wake
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.mesh import CommandResult, FakeMesh, MeshNodeInfo, MeshUnavailableError
from app.mesh.sync import sync_nodes
from app.models import AuditLog, ControlJob, Device
from app.providers import zabbix as zbx

WED_MARKET = datetime(2026, 9, 30, 5, 30, tzinfo=UTC)  # Wednesday 11:00 IST: the market is open
SATURDAY = datetime(2026, 10, 3, 6, 0, tzinfo=UTC)

GOOD: dict[str, Any] = {
    "v": 1,
    "link": "ethernet",
    "wired_present": True,
    "nic": {
        "name": "Ethernet",
        "description": "Realtek PCIe GbE Family Controller",
        "mac": "10-ff-e0-06-9e-85",
        "ip": "192.168.5.67",
        "prefix": 24,
        "gateway": "192.168.5.1",
        "speed_mbps": 1000,
    },
    "wol": {"magic": "on", "shutdown": "on", "modern_standby": "off"},
    "wake_armed": True,
    "magic_only": None,
    "sleep": {
        "s3": True,
        "s0_low_power_idle": False,
        "hibernate": False,
        "hybrid_sleep": False,
        "hibernate_after_s": 0,
    },
    "fast_startup": False,
    "last_sleep": None,
    "last_wake": None,
    "errors": [],
}


def sm(c: TestClient) -> Any:
    return c.app.state.sessionmaker  # type: ignore[attr-defined]


def dev(c: TestClient, hostname: str) -> int:
    with sm(c)() as db:
        found = db.scalar(select(Device.id).where(Device.hostname == hostname, Device.state != "retired"))
        assert found is not None, hostname
        return int(found)


def node(c: TestClient, hostname: str) -> str:
    with sm(c)() as db:
        d = db.scalar(select(Device).where(Device.hostname == hostname))
        assert d is not None and d.mesh_node_id
        return str(d.mesh_node_id)


def step_up(c: TestClient, password: str = DEV_ADMIN_PASSWORD) -> None:
    assert c.post("/api/auth/step-up", json={"password": password}).status_code == 200


def audit(c: TestClient, action: str) -> list[dict[str, Any]]:
    with sm(c)() as db:
        rows = db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)).all()
        return [{"target_id": r.target_id, **r.detail} for r in rows]


def set_wake(c: TestClient, hostname: str, value: dict[str, Any] | None, **changes: Any) -> None:
    """Gives the device this orbit.power value (cleaned, like the Zabbix sync), with top-level changes."""
    with sm(c)() as db:
        d = db.scalar(select(Device).where(Device.hostname == hostname))
        assert d is not None
        hw = dict(d.hardware or {})
        if value is None:
            hw.pop("wake", None)
        else:
            cleaned = wake.clean({**value, **changes})
            assert cleaned is not None
            # Keep the device on its own network (the demo addresses), so the senders are its real neighbours.
            first = next(e for e in d.ips or [] if e.get("ip"))
            if cleaned["nic"]:
                mac = wake.norm_mac(first.get("mac")) or "AA:00:00:00:00:01"
                cleaned["nic"] = {**cleaned["nic"], "ip": first["ip"], "prefix": 24, "mac": mac}
            hw["wake"] = cleaned
        d.hardware = hw
        db.commit()


def readiness(c: TestClient, hostname: str) -> wake.WakeReadinessOut:
    with sm(c)() as db:
        d = db.scalar(select(Device).where(Device.hostname == hostname))
        assert d is not None
        r = wake.readiness(d, wake.PeerIndex(db))
        assert r is not None
        return r


@pytest.fixture
def mesh(admin: TestClient) -> FakeMesh:
    fake = FakeMesh()
    admin.app.state.mesh = fake  # type: ignore[attr-defined]
    admin.app.state.jobs.mesh = fake  # type: ignore[attr-defined]
    with sm(admin)() as db:
        for d in db.scalars(select(Device).where(Device.mesh_node_id.is_not(None))):
            fake.nodes[str(d.mesh_node_id)] = MeshNodeInfo(node_id=str(d.mesh_node_id), name=d.hostname, online=True)
        sync_nodes(db, fake)
    return fake


@pytest.fixture
def now(monkeypatch: pytest.MonkeyPatch, admin: TestClient) -> Iterator[Callable[[datetime], None]]:
    """One clock for the power rules and the job runner. Nobody is logged in (no fresh user data)."""
    current = {"t": SATURDAY}

    def set_now(t: datetime) -> None:
        current["t"] = t

    monkeypatch.setattr(power, "utcnow", lambda: current["t"])
    monkeypatch.setattr(jobs_mod, "utcnow", lambda: current["t"])
    monkeypatch.setattr(admin.app.state.provider, "users", lambda devices: {})  # type: ignore[attr-defined]
    yield set_now


def run_jobs(c: TestClient) -> None:
    c.app.state.jobs.run_due(wait_for_results=True)  # type: ignore[attr-defined]


def target(c: TestClient, job_id: int) -> Any:
    with sm(c)() as db:
        j = db.get(ControlJob, job_id)
        assert j is not None
        t = j.targets[0]
        return type("T", (), {"status": t.status, "reason": t.reason, "output": t.output})()


def offline(c: TestClient, mesh: FakeMesh, hostname: str) -> str:
    nid = node(c, hostname)
    mesh.nodes[nid].online = False
    with sm(c)() as db:
        sync_nodes(db, mesh)
        d = db.scalar(select(Device).where(Device.hostname == hostname))
        assert d is not None
        d.last_seen_at = SATURDAY - timedelta(hours=1)
        d.last_online_state = "offline"
        db.commit()
    return nid


# ---- the agent's value -------------------------------------------------------------------------------------------


def test_clean_keeps_the_known_fields_and_drops_junk() -> None:
    out = wake.clean(GOOD)
    assert out is not None
    assert out["nic"]["mac"] == "10:FF:E0:06:9E:85" and out["nic"]["ip"] == "192.168.5.67" and out["link"] == "ethernet"
    assert out["wol"] == {"magic": "on", "shutdown": "on", "modern_standby": "off"} and out["wake_armed"] is True
    junk = wake.clean(
        {
            "link": "satellite",
            "nic": {"mac": "01:00:5E:00:00:01", "ip": "127.0.0.1", "prefix": 99, "name": "x" * 500},
            "wol": {"magic": "maybe"},
            "wake_armed": "yes",
            "sleep": {"s3": 1, "hibernate_after_s": -5},
            "last_sleep": {"at": "not a time"},
            "last_wake": {"at": "2026-10-13T13:02:00Z", "source": "Power\x00Button" + "y" * 300},
            "errors": ["a", 5, None] + ["b"] * 20,
        }
    )
    assert junk is not None
    assert junk["link"] == "none" and junk["nic"]["mac"] is None and junk["nic"]["ip"] is None
    assert junk["nic"]["prefix"] is None and len(junk["nic"]["name"]) == 64
    assert junk["wol"]["magic"] == "unknown" and junk["wake_armed"] is None and junk["sleep"]["s3"] is None
    assert junk["sleep"]["hibernate_after_s"] is None and junk["last_sleep"] is None
    assert junk["last_wake"]["source"].startswith("Power Button") and len(junk["last_wake"]["source"]) == 120
    assert junk["errors"] == ["a", "5"] + ["b"] * 5  # the first 8 entries, empty ones dropped
    assert wake.clean({"no": "link"}) is None and wake.clean("[]") is None


def test_the_zabbix_sync_keeps_it_with_the_hardware() -> None:
    import json

    items = {
        zbx.KEY_INVENTORY: {"lastvalue": json.dumps({"device_key": "K1", "os": {}}), "lastclock": "1760000000"},
        zbx.KEY_POWER: {"lastvalue": json.dumps(GOOD), "lastclock": "1760000300"},
    }
    inv = zbx.map_inventory(items)
    w = inv["hardware"]["wake"]
    assert w["nic"]["mac"] == "10:FF:E0:06:9E:85" and w["as_of"] == "2025-10-09T08:58:20Z"
    del items[zbx.KEY_POWER]
    assert "wake" not in zbx.map_inventory(items)["hardware"]
    # A broken value is left out, never an error.
    items[zbx.KEY_POWER] = {"lastvalue": "{oops", "lastclock": "1"}
    assert "wake" not in zbx.map_inventory(items)["hardware"]


# ---- "Can be woken" ------------------------------------------------------------------------------------------------


def test_readiness_yes_and_every_reason_for_no_or_unknown(admin: TestClient, mesh: FakeMesh) -> None:
    host = "HO-R1-PC01"
    set_wake(admin, host, GOOD)
    r = readiness(admin, host)
    assert r.state == "yes" and r.network == "192.168.5.0/24" and r.senders > 3 and r.senders_online > 3
    assert "other Orbit PCs on its network can send the wake-up" in r.reason and r.fix is None
    assert {c.key: c.state for c in r.checks} == {
        "cable": "ok",
        "magic": "ok",
        "armed": "ok",
        "sleep": "ok",
        "hibernate": "ok",
        "senders": "ok",
    }
    assert any("BIOS" in n for n in r.notes)

    cases: list[tuple[dict[str, Any], str, str, bool]] = [
        ({"link": "wifi", "nic": None}, "no", "on Wi-Fi", False),
        ({"wol": {**GOOD["wol"], "magic": "off"}}, "no", "'Wake on Magic Packet' is off on Realtek", True),
        ({"wake_armed": False}, "no", "'Allow this device to wake the computer' is off", True),
        (
            {"wol": {**GOOD["wol"], "magic": "not_supported"}},
            "unknown",
            "shows no 'Wake on Magic Packet' setting",
            False,
        ),
        (
            {"sleep": {**GOOD["sleep"], "s3": False, "s0_low_power_idle": True}},
            "unknown",
            "Modern Standby (S0 low power idle)",
            False,
        ),
        (
            {
                "sleep": {**GOOD["sleep"], "hibernate": True, "hibernate_after_s": 7200},
                "wol": {**GOOD["wol"], "shutdown": "off"},
            },
            "unknown",
            "After 2 hours of sleep Windows moves it to hibernate",
            True,
        ),
    ]
    for changes, state, text, fixable in cases:
        set_wake(admin, host, GOOD, **changes)
        r = readiness(admin, host)
        assert (r.state, r.fixable) == (state, fixable), (changes, r)
        assert text in r.reason, r.reason
    # Hibernate after sleep with the card's shutdown wake-on-LAN on is fine.
    set_wake(admin, host, GOOD, sleep={**GOOD["sleep"], "hibernate": True, "hibernate_after_s": 3600})
    assert readiness(admin, host).state == "yes"
    # Fast Startup is only a note (it matters after a shutdown).
    set_wake(admin, host, GOOD, fast_startup=True)
    r = readiness(admin, host)
    assert r.state == "yes" and any("Fast Startup is on" in n for n in r.notes)

    # Not reported yet / Linux / not a PC.
    set_wake(admin, host, None)
    r = readiness(admin, host)
    assert r.state == "unknown" and "hasn't reported its wake settings" in r.reason
    with sm(admin)() as db:
        sw = db.scalar(select(Device).where(Device.type == "switch"))
        assert sw is not None and wake.readiness(sw, wake.PeerIndex(db)) is None
        d = db.scalar(select(Device).where(Device.hostname == host))
        assert d is not None
        d.os = {**(d.os or {}), "family": "linux", "name": "Ubuntu 24.04 LTS"}
        db.commit()
    assert readiness(admin, host).reason == wake.LINUX_TEXT


def test_no_other_orbit_pc_on_its_network_means_no(admin: TestClient, mesh: FakeMesh) -> None:
    host = "HO-R1-PC01"
    set_wake(admin, host, GOOD)
    with sm(admin)() as db:
        d = db.scalar(select(Device).where(Device.hostname == host))
        assert d is not None
        hw = dict(d.hardware or {})
        hw["wake"] = {**hw["wake"], "nic": {**hw["wake"]["nic"], "ip": "10.99.7.20"}}
        d.hardware = hw
        db.commit()
    r = readiness(admin, host)
    assert r.state == "no" and r.network == "10.99.7.0/24" and r.senders == 0
    assert "No other PC with the Orbit agent is on its network (10.99.7.0/24)" in r.reason
    assert "Install the Orbit agent on another PC in that network" in (r.fix or "")

    # Another branch's PCs on the same private range are another LAN: they never count (nor send).
    with sm(admin)() as db:
        d = db.scalar(select(Device).where(Device.hostname == host))
        assert d is not None
        idx = wake.PeerIndex(db)
        mine = idx.branch_of(d)
        peer = next(p for p in idx.peers if p.branch_id is not None and p.branch_id != mine)
        other = db.get(Device, peer.device_id)
        assert other is not None
        other_net = wake.target_network(other)
        assert other_net is not None
        hw = dict(d.hardware or {})
        hw["wake"] = {**hw["wake"], "nic": {**hw["wake"]["nic"], "ip": str(other_net.network_address + 250)}}
        d.hardware = hw
        db.commit()
        idx = wake.PeerIndex(db)
        assert idx.in_network(other_net, exclude_id=d.id) and not idx.peers_of(d, other_net)
    r = readiness(admin, host)
    assert r.state == "no" and r.network == str(other_net) and r.senders == 0


# ---- Sleep: the extra confirm --------------------------------------------------------------------------------------


def test_sleep_needs_a_confirm_when_orbit_may_not_wake_it(
    admin: TestClient, mesh: FakeMesh, now: Callable[[datetime], None]
) -> None:
    step_up(admin)
    bad, good = "HO-R1-PC02", "HO-R1-PC01"
    set_wake(admin, bad, GOOD, wol={**GOOD["wol"], "magic": "off"})
    set_wake(admin, good, GOOD)
    info = admin.get(f"/api/devices/{dev(admin, bad)}/power").json()
    assert info["wake"]["state"] == "no" and info["wake"]["fixable"] is True and info["can_fix_wake"] is True

    r = admin.post(f"/api/devices/{dev(admin, bad)}/power", json={"action": "sleep"})
    assert r.status_code == 201, r.text
    t = r.json()["targets"][0]
    assert t["status"] == "refused"
    assert t["reason"].startswith("Orbit can't wake it again ('Wake on Magic Packet' is off on")
    assert t["reason"].endswith("someone must press the power button. Confirm to put it to sleep anyway")
    assert audit(admin, "power.sleep")[-1]["result"] == "refused"

    # Confirmed: it goes, and the audit says what the user accepted.
    r = admin.post(f"/api/devices/{dev(admin, bad)}/power", json={"action": "sleep", "confirm_no_wake": True})
    assert r.json()["targets"][0]["status"] == "queued"
    last = audit(admin, "power.sleep")[-1]
    assert last["result"] == "ok" and "Wake on Magic Packet" in last["confirmed_no_wake"]

    # Bulk: only the PC that can't be woken is refused; a force doesn't cover it.
    body = {"action": "sleep", "device_ids": [dev(admin, bad), dev(admin, good)], "force": True}
    r = admin.post("/api/power/run", json=body).json()
    by_host = {t["hostname"]: t for t in r["targets"]}
    assert by_host[bad]["status"] == "refused" and by_host[good]["status"] == "queued"
    r = admin.post("/api/power/run", json={**body, "confirm_no_wake": True}).json()
    assert {t["status"] for t in r["targets"]} == {"queued"}


# ---- Wake: the senders, the watch, "Already on" ---------------------------------------------------------------------


def test_wake_asks_up_to_three_online_orbit_pcs_on_its_subnet(
    admin: TestClient, mesh: FakeMesh, now: Callable[[datetime], None]
) -> None:
    host = "HO-R1-PC03"
    set_wake(admin, host, GOOD)
    nid = offline(admin, mesh, host)
    with sm(admin)() as db:
        d = db.scalar(select(Device).where(Device.hostname == host))
        assert d is not None
        net = wake.target_network(d)
        mac = d.hardware["wake"]["nic"]["mac"]
        # One neighbour is off: never asked.
        idx = wake.PeerIndex(db)
        neighbours = idx.peers_of(d, net)
    assert net is not None and len(neighbours) > 4
    off = neighbours[0]
    mesh.nodes[off.node_id].online = False
    with sm(admin)() as db:
        sync_nodes(db, mesh)
    step_up(admin)
    r = admin.post(f"/api/devices/{dev(admin, host)}/power", json={"action": "wake"})
    assert r.status_code == 201, r.text
    job = r.json()
    plan = job["params"]["wake"][str(dev(admin, host))]
    assert plan["network"] == str(net) and plan["macs"][0] == mac
    assert plan["targets"] == [str(net.broadcast_address), "255.255.255.255"]
    senders = plan["senders"]
    assert len(senders) == wake.MAX_SENDERS and off.node_id not in [s["node_id"] for s in senders]
    assert nid not in [s["node_id"] for s in senders]
    assert all(ipaddress.IPv4Address(s["bind"]) in net for s in senders)
    # Servers and shared PCs (on most of the time) come first.
    types = {p.node_id: p.type for p in neighbours}
    kinds = [types[s["node_id"]] in wake.ALWAYS_ON_TYPES for s in senders]
    assert kinds == sorted(kinds, reverse=True)
    assert audit(admin, "power.wake")[-1]["wake_senders"] == [s["hostname"] for s in senders]

    run_jobs(admin)
    t = target(admin, job["id"])
    assert t.status == "running", t.reason
    assert t.output.splitlines()[0] == "MeshCentral sent the wake-up through its agents on that network"
    assert t.output.splitlines()[1] == f"Sent by {', '.join(s['hostname'] for s in senders)} on {net}"
    assert t.output.endswith("Waiting up to 3 minutes for the PC to come online")
    calls = [c for c in mesh.calls_of("run_command") if "ORBIT-WOL" in c.args["script"]]
    assert [c.node_ids[0] for c in calls] == [s["node_id"] for s in senders]
    script = calls[0].args["script"]
    assert f"'{mac}'" in script and f"'{net.broadcast_address}'" in script and f"'{senders[0]['bind']}'" in script
    assert calls[0].args["as_user"] is False


def test_the_job_records_woke_up_or_did_not_wake_with_the_likely_reason(
    admin: TestClient, mesh: FakeMesh, now: Callable[[datetime], None]
) -> None:
    t0 = SATURDAY
    step_up(admin)
    host = "HO-R1-PC03"
    set_wake(admin, host, GOOD)
    nid = offline(admin, mesh, host)
    first = admin.post(f"/api/devices/{dev(admin, host)}/power", json={"action": "wake"}).json()
    run_jobs(admin)
    assert target(admin, first["id"]).status == "running"
    now(t0 + timedelta(seconds=60))
    run_jobs(admin)
    assert target(admin, first["id"]).status == "running"  # still waiting
    # The PC's MeshCentral agent connects again 40 s after the wake-up.
    mesh.nodes[nid].online = True
    mesh.nodes[nid].last_connect_at = t0 + timedelta(seconds=40)
    with sm(admin)() as db:
        sync_nodes(db, mesh)
    now(t0 + timedelta(seconds=90))
    run_jobs(admin)
    t = target(admin, first["id"])
    assert t.status == "ok" and t.output.endswith("Woke up: online again about 40 s after the wake-up")
    assert "Waiting up to" not in t.output

    # A PC whose card has wake-on-LAN off doesn't come back: after 3 minutes the job says so, with the reason.
    other = "HO-R1-PC04"
    set_wake(admin, other, GOOD, wol={**GOOD["wol"], "magic": "off"})
    offline(admin, mesh, other)
    now(t0 + timedelta(minutes=10))
    second = admin.post(f"/api/devices/{dev(admin, other)}/power", json={"action": "wake"}).json()
    run_jobs(admin)
    now(t0 + timedelta(minutes=10, seconds=170))
    run_jobs(admin)
    assert target(admin, second["id"]).status == "running"
    now(t0 + timedelta(minutes=13, seconds=5))
    run_jobs(admin)
    t = target(admin, second["id"])
    assert t.status == "failed"
    assert t.reason.startswith("Didn't wake in 3 minutes: 'Wake on Magic Packet' is off on")
    assert t.output.endswith(t.reason)
    with sm(admin)() as db:
        assert db.get(ControlJob, second["id"]).status == "done"  # type: ignore[union-attr]

    # Settings that look right: the likely reasons Orbit can't see (BIOS, fully off, hibernate).
    set_wake(admin, other, GOOD)
    now(t0 + timedelta(minutes=20))
    third = admin.post(f"/api/devices/{dev(admin, other)}/power", json={"action": "wake"}).json()
    run_jobs(admin)
    now(t0 + timedelta(minutes=24))
    run_jobs(admin)
    assert "the BIOS may have wake-on-LAN off" in target(admin, third["id"]).reason


def test_wake_fails_at_once_when_nothing_could_send_it(
    admin: TestClient, mesh: FakeMesh, now: Callable[[datetime], None]
) -> None:
    host = "HO-R1-PC03"
    set_wake(admin, host, GOOD)
    nid = offline(admin, mesh, host)
    # Nobody else on its network is on, and MeshCentral finds no agent to send it either.
    for n in list(mesh.nodes.values()):
        n.online = False
    with sm(admin)() as db:
        sync_nodes(db, mesh)
    mesh.fail_nodes.add(nid)
    step_up(admin)
    info = admin.get(f"/api/devices/{dev(admin, host)}/power").json()
    assert info["wake"]["senders_online"] == 0 and info["skips"]["wake"] is None
    job = admin.post(f"/api/devices/{dev(admin, host)}/power", json={"action": "wake"}).json()
    assert job["params"]["wake"][str(dev(admin, host))]["senders"] == []
    run_jobs(admin)
    t = target(admin, job["id"])
    assert t.status == "failed" and t.reason.startswith("Nothing could send the wake-up: MeshCentral:")
    assert "No other Orbit PC in 192.168.5.0/24 was on to send it" in t.reason


def test_a_sender_that_fails_is_reported_and_the_others_still_send(
    admin: TestClient, mesh: FakeMesh, now: Callable[[datetime], None]
) -> None:
    host = "HO-R1-PC03"
    set_wake(admin, host, GOOD)
    offline(admin, mesh, host)
    step_up(admin)
    job = admin.post(f"/api/devices/{dev(admin, host)}/power", json={"action": "wake"}).json()
    senders = job["params"]["wake"][str(dev(admin, host))]["senders"]
    mesh.outputs[senders[0]["node_id"]] = CommandResult(
        ok=False, error="Another Orbit script is still running on this PC"
    )
    run_jobs(admin)
    t = target(admin, job["id"])
    assert t.status == "running"
    assert f"{senders[0]['hostname']} could not send it: Another Orbit script is still running on this PC" in t.output
    assert f"Sent by {senders[1]['hostname']}, {senders[2]['hostname']}" in t.output


def test_wake_right_after_sleep_is_not_skipped_as_already_on(
    admin: TestClient, mesh: FakeMesh, now: Callable[[datetime], None]
) -> None:
    host = "HO-R1-PC01"
    set_wake(admin, host, GOOD)
    pc = dev(admin, host)
    step_up(admin)
    # MeshCentral still shows the PC online (it hasn't noticed the sleep yet).
    assert admin.get(f"/api/devices/{pc}/power").json()["skips"]["wake"] == "Already on"
    sleep = admin.post(f"/api/devices/{pc}/power", json={"action": "sleep"}).json()
    run_jobs(admin)
    assert target(admin, sleep["id"]).status == "ok"
    now(SATURDAY + timedelta(minutes=2))
    assert admin.get(f"/api/devices/{pc}/power").json()["skips"]["wake"] is None
    w = admin.post(f"/api/devices/{pc}/power", json={"action": "wake"}).json()
    assert w["targets"][0]["status"] == "queued"
    # Long after the sleep, MeshCentral's online state counts again.
    now(SATURDAY + timedelta(minutes=40))
    assert admin.get(f"/api/devices/{pc}/power").json()["skips"]["wake"] == "Already on"


# ---- Fix wake settings -----------------------------------------------------------------------------------------------


def test_fix_wake_settings_runs_one_script_and_says_what_changed(
    admin: TestClient, mesh: FakeMesh, now: Callable[[datetime], None]
) -> None:
    host = "HO-R1-PC02"
    set_wake(admin, host, GOOD, wol={**GOOD["wol"], "magic": "off"})
    pc = dev(admin, host)
    step_up(admin)
    r = admin.post(f"/api/devices/{pc}/wake-fix", json={"fast_startup_off": True})
    assert r.status_code == 422 and "confirm_network_drop" in r.json()["detail"]
    r = admin.post(f"/api/devices/{pc}/wake-fix", json={"fast_startup_off": True, "confirm_network_drop": True})
    assert r.status_code == 201, r.text
    job = r.json()
    assert job["kind"] == "power.fix_wake" and job["title"] == f"Fix wake settings on {host}"
    mac = readiness(admin, host).mac
    assert job["params"] == {"action": "fix_wake", "mac": mac, "fast_startup_off": True, "hibernate_after_off": False}
    assert audit(admin, "power.fix_wake")[-1] | {"job_id": 0} == {
        "target_id": pc,
        "target": {"id": pc, "name": host},
        "result": "ok",
        "job_id": 0,
        "fast_startup_off": True,
        "hibernate_after_off": False,
    }
    run_jobs(admin)
    t = target(admin, job["id"])
    assert t.status == "ok"
    assert t.output.startswith("Turned on / changed: Wake on Magic Packet. Already right: Allow this device")
    assert "The network card restarts about 8 seconds after this" in t.output
    script = mesh.calls_of("run_command")[-1].args["script"]
    assert (
        f"$mac = '{mac}'" in script and "$fastStartupOff = $true" in script and "$hibernateAfterOff = $false" in script
    )

    # A setting that could not be changed fails the job with the reason.
    answer = '{"card":"X","changed":[],"already":[],"failed":["Wake on Magic Packet: access denied"],"restart":false}'
    mesh.outputs[node(admin, host)] = CommandResult(ok=True, output=f"ORBIT-WAKEFIX {answer}", exit_code=0)
    job = admin.post(f"/api/devices/{pc}/wake-fix", json={"confirm_network_drop": True}).json()
    run_jobs(admin)
    t = target(admin, job["id"])
    assert (t.status, t.reason) == ("failed", "Could not change: Wake on Magic Packet: access denied")
    # No answer line: failed, with the output kept.
    mesh.outputs[node(admin, host)] = CommandResult(
        ok=False, output="something else", error="The script ended with exit code 1"
    )
    job = admin.post(f"/api/devices/{pc}/wake-fix", json={"confirm_network_drop": True}).json()
    run_jobs(admin)
    t = target(admin, job["id"])
    assert (t.status, t.reason, t.output) == ("failed", "The script ended with exit code 1", "something else")


def test_fix_wake_settings_refusals(admin: TestClient, mesh: FakeMesh, now: Callable[[datetime], None]) -> None:
    host = "HO-R1-PC02"
    pc = dev(admin, host)
    step_up(admin)
    body = {"confirm_network_drop": True}
    # Wi-Fi and no data: nothing to fix from Orbit.
    set_wake(admin, host, GOOD, link="wifi", nic=None)
    r = admin.post(f"/api/devices/{pc}/wake-fix", json=body)
    assert r.status_code == 409 and r.json()["code"] == "on_wifi"
    set_wake(admin, host, None)
    r = admin.post(f"/api/devices/{pc}/wake-fix", json=body)
    assert r.status_code == 409 and r.json()["code"] == "no_wake_data"
    assert [a["reason"] for a in audit(admin, "power.fix_wake")] == ["on_wifi", "no_wake_data"]

    # A trading PC in market hours: the card restart would drop its network.
    set_wake(admin, host, GOOD)
    assert admin.post(f"/api/devices/{pc}/trading-pc", json={"on": True}).status_code == 200
    now(WED_MARKET)
    info = admin.get(f"/api/devices/{pc}/power").json()
    assert info["fix_wake_refusal"].startswith("Trading PC during market hours")
    r = admin.post(f"/api/devices/{pc}/wake-fix", json=body)
    assert r.status_code == 409 and r.json()["code"] == "market_hours"
    assert "drops the network for a few seconds" in r.json()["detail"]
    assert audit(admin, "power.fix_wake")[-1]["result"] == "refused"
    now(SATURDAY)
    assert admin.post(f"/api/devices/{pc}/wake-fix", json=body).status_code == 201

    # A Linux device: Windows only.
    with sm(admin)() as db:
        d = db.get(Device, pc)
        assert d is not None
        d.os = {**(d.os or {}), "family": "linux", "name": "Ubuntu 24.04 LTS"}
        db.commit()
    r = admin.post(f"/api/devices/{pc}/wake-fix", json=body)
    assert r.status_code == 409 and r.json()["code"] == "windows_only" and "ethtool" in r.json()["detail"]


def test_fix_wake_settings_needs_devices_manage_and_power_control(
    admin: TestClient, mesh: FakeMesh, now: Callable[[datetime], None]
) -> None:
    host = "HO-R1-PC02"
    set_wake(admin, host, GOOD, wake_armed=False)
    pc = dev(admin, host)
    scope = {"all": False, "branch_ids": [branch_id(admin, "HO")], "room_ids": []}
    power_only = staff_client(admin, "poweronly", ["devices.view", "power.control"], scope)
    step_up(power_only, "staff-password-2")
    info = power_only.get(f"/api/devices/{pc}/power").json()
    assert info["can_fix_wake"] is False and info["wake"]["state"] == "no"
    r = power_only.post(f"/api/devices/{pc}/wake-fix", json={"confirm_network_drop": True})
    assert r.status_code == 403 and r.json()["detail"] == "Missing permission: devices.manage"
    manage_only = staff_client(admin, "manageonly", ["devices.view", "devices.manage"], scope)
    step_up(manage_only, "staff-password-2")
    r = manage_only.post(f"/api/devices/{pc}/wake-fix", json={"confirm_network_drop": True})
    assert r.status_code == 403 and r.json()["detail"] == "Missing permission: power.control"
    both = staff_client(admin, "fixer", ["devices.view", "devices.manage", "power.control"], scope)
    step_up(both, "staff-password-2")
    r = both.post(f"/api/devices/{pc}/wake-fix", json={"confirm_network_drop": True})
    assert r.status_code == 201, r.text
    reasons = [a.get("reason") for a in audit(admin, "power.fix_wake")]
    assert reasons == ["missing_permission:devices.manage", "missing_permission:power.control", None]
    # Retry (Jobs page) asks for devices.manage again.
    run_jobs(admin)
    with sm(admin)() as db:
        j = db.get(ControlJob, r.json()["id"])
        assert j is not None
        j.targets[0].status = "failed"
        db.commit()
    r2 = power_only.post(f"/api/jobs/{r.json()['id']}/retry", json={"which": "failed"})
    assert r2.status_code == 403 and r2.json()["detail"] == "Missing permission: devices.manage"
    assert both.post(f"/api/jobs/{r.json()['id']}/retry", json={"which": "failed"}).status_code == 201


# ---- the Devices list and the device page ------------------------------------------------------------------------


def test_devices_list_filter_and_device_page(admin: TestClient, mesh: FakeMesh) -> None:
    set_wake(admin, "HO-R1-PC02", GOOD, wol={**GOOD["wol"], "magic": "off"})
    set_wake(admin, "HO-R1-PC01", GOOD)
    set_wake(admin, "HO-R1-PC03", None)

    def names(state: str) -> set[str]:
        r = admin.get("/api/devices", params={"wake": state, "limit": 500})
        assert r.status_code == 200, r.text
        return {d["hostname"] for d in r.json()["items"]}

    no, yes, unknown = names("no"), names("yes"), names("unknown")
    assert "HO-R1-PC02" in no and "HO-R1-PC01" in yes and "HO-R1-PC03" in unknown
    assert not (no & yes) and not (no & unknown)
    with sm(admin)() as db:
        switches = set(db.scalars(select(Device.hostname).where(Device.type == "switch")))
    assert switches and not (switches & (no | yes | unknown))
    assert admin.get("/api/devices", params={"wake": "maybe"}).status_code == 422

    d = admin.get(f"/api/devices/{dev(admin, 'HO-R1-PC02')}").json()
    assert d["wake"]["state"] == "no" and d["wake"]["card"] == "Realtek PCIe GbE Family Controller"
    assert [c["key"] for c in d["wake"]["checks"]][:3] == ["cable", "magic", "armed"]
    with sm(admin)() as db:
        sw = db.scalar(select(Device.id).where(Device.type == "switch"))
    assert admin.get(f"/api/devices/{sw}").json()["wake"] is None


def test_demo_data_has_every_kind(admin: TestClient) -> None:
    with sm(admin)() as db:
        idx = wake.PeerIndex(db)
        states: dict[str, list[str]] = {}
        for d in db.scalars(select(Device).where(Device.state == "approved")):
            r = wake.readiness(d, idx)
            if r is not None:
                states.setdefault(r.state, []).append(d.hostname)
    assert set(states) == {"yes", "no", "unknown"} and len(states["yes"]) > len(states["no"]) > 0
    # The fixed examples: Wake on Magic Packet off, not allowed to wake the PC, Wi-Fi; the showcase PC can be woken.
    assert {"HO-R2-PC05", "HO-R2-PC09", "HO-R2-PC04"} <= set(states["no"]) and "HO-R1-PC01" in states["yes"]


# ---- the scripts ---------------------------------------------------------------------------------------------------


def test_scripts_only_take_checked_values() -> None:
    s = wake.magic_script(
        ["aa-bb-cc-dd-ee-01", "junk"], ["192.168.5.255", "255.255.255.255", "1.2.3.4'; evil"], "192.168.5.9"
    )
    assert "$macs = @('AA:BB:CC:DD:EE:01')" in s and "$targets = @('192.168.5.255', '255.255.255.255')" in s
    assert "$bind = '192.168.5.9'" in s and "evil" not in s
    assert "$bind = $null" in wake.magic_script(["AA:BB:CC:DD:EE:01"], ["255.255.255.255"], "x")
    with pytest.raises(ValueError):
        wake.magic_script(["nope"], ["255.255.255.255"], None)
    with pytest.raises(ValueError):
        wake.fix_script("'; Remove-Item C:\\ -Recurse", fast_startup_off=False, hibernate_after_off=False)
    assert wake.packets_sent("x\nORBIT-WOL sent 12\n") == 12 and wake.packets_sent(None) == 0
    assert wake.parse_fix("ORBIT-WAKEFIX {bad json").found is False
    assert wake.parse_fix("ORBIT-WAKEFIX []").found is False
    ok = wake.parse_fix(
        'noise\nORBIT-WAKEFIX {"card":"C","changed":["A",3],"already":"x","failed":[],"restart":true}\n'
    )
    assert (ok.found, ok.changed, ok.already, ok.restart) == (True, ["A", "3"], [], True)
    long = wake.WakeReadinessOut(state="unknown", reason="x" * 400)
    assert len(wake.sleep_refusal(long)) <= 255


POWERSHELL = shutil.which("powershell")


@pytest.mark.skipif(POWERSHELL is None, reason="Windows PowerShell is not on this machine")
def test_the_generated_powershell_parses_and_the_sender_sends(tmp_path: Path) -> None:
    fix = tmp_path / "fix.ps1"
    fix.write_text(wake.fix_script("AA:BB:CC:DD:EE:01", fast_startup_off=True, hibernate_after_off=True), "utf-8-sig")
    send = tmp_path / "send.ps1"
    # The sender's template, only to this PC itself (127.0.0.1, which magic_script never allows): no packet leaves
    # the machine.
    script = (
        wake.MAGIC_SCRIPT.replace("__MACS__", "'02:00:00:00:00:01'")
        .replace("__TARGETS__", "'127.0.0.1'")
        .replace("__BIND__", "'127.0.0.1'")
    )
    send.write_text(script, "utf-8-sig")
    parse = (
        "$e = $null; $t = $null; "
        f"[void][System.Management.Automation.Language.Parser]::ParseFile('{fix}', [ref]$t, [ref]$e); "
        "Write-Output ('errors=' + @($e).Count)"
    )
    out = subprocess.run(
        [str(POWERSHELL), "-NoProfile", "-NonInteractive", "-Command", parse],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert "errors=0" in out.stdout, out.stdout + out.stderr
    out = subprocess.run(
        [str(POWERSHELL), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(send)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert wake.packets_sent(out.stdout) == 6, out.stdout + out.stderr  # 3 rounds x 1 MAC x 1 address x 2 ports


# ---- the audit fixes (F1-F7) -----------------------------------------------------------------------------------------


def db_set(c: TestClient, hostname: str, **fields: Any) -> None:
    with sm(c)() as db:
        d = db.scalar(select(Device).where(Device.hostname == hostname))
        assert d is not None
        for k, v in fields.items():
            setattr(d, k, v)
        db.commit()


def iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_wake_is_not_skipped_for_a_pc_that_fell_asleep_by_itself(
    admin: TestClient, mesh: FakeMesh, now: Callable[[datetime], None]
) -> None:
    host = "HO-R1-PC01"
    pc = dev(admin, host)
    step_up(admin)

    def skip() -> Any:
        return admin.get(f"/api/devices/{pc}/power").json()["skips"]["wake"]

    # MeshCentral still shows it online; the agent's last report says it slept 30 minutes ago, after its last sign.
    slept = {"at": iso(SATURDAY - timedelta(minutes=30)), "state": "sleep"}
    set_wake(admin, host, GOOD, last_sleep=slept)
    db_set(admin, host, last_seen_at=SATURDAY - timedelta(minutes=40), last_online_state="online")
    assert skip() is None
    # It woke up since (a later last wake): it is on.
    set_wake(
        admin,
        host,
        GOOD,
        last_sleep=slept,
        last_wake={"at": iso(SATURDAY - timedelta(minutes=5)), "source": "Power Button"},
    )
    assert skip() == "Already on"
    # It reported after the sleep (it is running): on.
    set_wake(admin, host, GOOD, last_sleep=slept)
    db_set(admin, host, last_seen_at=SATURDAY - timedelta(minutes=2))
    assert skip() == "Already on"
    # No sleep report at all, but monitoring says it is offline although MeshCentral's connection is still there.
    set_wake(admin, host, GOOD)
    db_set(admin, host, last_online_state="offline")
    assert skip() is None
    w = admin.post(f"/api/devices/{pc}/power", json={"action": "wake"}).json()
    assert w["targets"][0]["status"] == "queued"


def test_fix_wake_needs_a_tick_when_people_are_signed_in(
    admin: TestClient, mesh: FakeMesh, monkeypatch: pytest.MonkeyPatch, now: Callable[[datetime], None]
) -> None:
    host = "HO-R1-PC02"
    set_wake(admin, host, GOOD, wol={**GOOD["wol"], "magic": "off"})
    pc = dev(admin, host)
    step_up(admin)
    users = [SimpleNamespace(username=u, client_name="CLIENT-1" if u == "b" else None) for u in ("a", "b")]
    monkeypatch.setattr(admin.app.state.provider, "users", lambda devices: {pc: SimpleNamespace(users=users)})  # type: ignore[attr-defined]
    sentence = "2 people are signed in; their session will drop for a few seconds"
    assert admin.get(f"/api/devices/{pc}/power").json()["fix_wake_users"] == sentence
    r = admin.post(f"/api/devices/{pc}/wake-fix", json={"confirm_network_drop": True})
    assert r.status_code == 409 and r.json()["code"] == "users_signed_in" and sentence in r.json()["detail"]
    assert audit(admin, "power.fix_wake")[-1]["reason"] == sentence
    r = admin.post(f"/api/devices/{pc}/wake-fix", json={"confirm_network_drop": True, "confirm_users": True})
    assert r.status_code == 201, r.text
    assert audit(admin, "power.fix_wake")[-1]["confirmed_users"] == sentence
    # The Jobs page's retry never carries the tick: it is refused while people are signed in.
    with sm(admin)() as db:
        j = db.get(ControlJob, r.json()["id"])
        assert j is not None
        j.targets[0].status = "failed"
        db.commit()
    r2 = admin.post(f"/api/jobs/{r.json()['id']}/retry", json={"which": "failed"})
    assert r2.status_code == 201 and r2.json()["counts"]["refused"] == 1
    # Nobody signed in: no tick needed.
    monkeypatch.setattr(admin.app.state.provider, "users", lambda devices: {})  # type: ignore[attr-defined]
    assert admin.get(f"/api/devices/{pc}/power").json()["fix_wake_users"] is None
    assert admin.post(f"/api/devices/{pc}/wake-fix", json={"confirm_network_drop": True}).status_code == 201


def test_a_bulk_wake_plans_the_senders_once_per_network_and_batches_the_macs(
    admin: TestClient, mesh: FakeMesh, monkeypatch: pytest.MonkeyPatch, now: Callable[[datetime], None]
) -> None:
    hosts = ["HO-R1-PC03", "HO-R1-PC04", "HO-R1-PC05", "HO-R1-PC06", "HO-R1-PC07"]
    for h in hosts:
        set_wake(admin, h, GOOD)
        offline(admin, mesh, h)
    ids = [dev(admin, h) for h in hosts]
    step_up(admin)
    # Plans: the first PC of each group carries the one script with every MAC of the group, the others only point to it.
    with sm(admin)() as db:
        devices = [db.get(Device, i) for i in ids]
        assert all(d is not None for d in devices)
        plans = wake.wake_plans([d for d in devices if d is not None], wake.PeerIndex(db))
    lead = plans[ids[0]]
    assert len(lead["senders"]) == wake.MAX_SENDERS and lead["batch_size"] == len(ids)
    assert len(lead["macs"]) == len(set(lead["macs"])) > len(plans[ids[1]]["macs"])
    assert set(plans[ids[1]]["macs"]) <= set(lead["macs"]) and set(plans[ids[4]]["macs"]) <= set(lead["macs"])
    for i in ids[1:]:
        assert plans[i]["senders"] == [] and plans[i]["batched_with"] == hosts[0]
        assert plans[i]["via"] == [s["hostname"] for s in lead["senders"]]
    # A group is capped: two groups, each with its own leader, and the senders are taken in turn.
    monkeypatch.setattr(wake, "WAKE_CHUNK", 2)
    with sm(admin)() as db:
        devices = [d for i in ids if (d := db.get(Device, i)) is not None]
        plans = wake.wake_plans(devices, wake.PeerIndex(db))
    leaders = [i for i in ids if plans[i]["senders"]]
    assert leaders == [ids[0], ids[2], ids[4]] or leaders == [ids[0], ids[2]]
    assert plans[ids[0]]["macs"] != plans[ids[2]]["macs"]
    assert [s["node_id"] for s in plans[ids[0]]["senders"]] != [s["node_id"] for s in plans[ids[2]]["senders"]]

    # Through the API: with the cap back to 20, each sender runs ONE script for all five PCs.
    monkeypatch.setattr(wake, "WAKE_CHUNK", 20)
    r = admin.post("/api/power/run", json={"action": "wake", "device_ids": ids})
    assert r.status_code == 201, r.text
    job = r.json()
    run_jobs(admin)
    calls = [c for c in mesh.calls_of("run_command") if "ORBIT-WOL" in c.args["script"]]
    assert len(calls) == wake.MAX_SENDERS
    assert all(f"'{m}'" in calls[0].args["script"] for m in job["params"]["wake"][str(ids[0])]["macs"])
    with sm(admin)() as db:
        outputs = {t.device_id: t.output or "" for t in db.get(ControlJob, job["id"]).targets}  # type: ignore[union-attr]
    assert f"(for {len(ids)} PCs)" in outputs[ids[0]]
    assert f"Sent in one batch with {hosts[0]} by" in outputs[ids[1]]


def test_a_retried_wake_chooses_its_senders_again(
    admin: TestClient, mesh: FakeMesh, now: Callable[[datetime], None]
) -> None:
    host = "HO-R1-PC03"
    set_wake(admin, host, GOOD)
    offline(admin, mesh, host)
    pc = dev(admin, host)
    step_up(admin)
    first = admin.post(f"/api/devices/{pc}/power", json={"action": "wake"}).json()
    old = [s["node_id"] for s in first["params"]["wake"][str(pc)]["senders"]]
    assert len(old) == wake.MAX_SENDERS
    run_jobs(admin)
    with sm(admin)() as db:
        j = db.get(ControlJob, first["id"])
        assert j is not None
        j.targets[0].status = "failed"
        db.commit()
    # The first sender went off since: the retry must not ask it.
    mesh.nodes[old[0]].online = False
    with sm(admin)() as db:
        sync_nodes(db, mesh)
    r = admin.post(f"/api/jobs/{first['id']}/retry", json={"which": "failed"})
    assert r.status_code == 201, r.text
    new = [s["node_id"] for s in r.json()["params"]["wake"][str(pc)]["senders"]]
    assert old[0] not in new and len(new) == wake.MAX_SENDERS and r.json()["params"]["retry_of"] == first["id"]


def test_readiness_old_report_and_no_sender_online(admin: TestClient, mesh: FakeMesh) -> None:
    host = "HO-R1-PC03"
    set_wake(admin, host, GOOD)
    assert readiness(admin, host).state == "yes"

    def as_of(t: datetime) -> None:
        with sm(admin)() as db:
            d = db.scalar(select(Device).where(Device.hostname == host))
            assert d is not None
            d.hardware = {**d.hardware, "wake": {**d.hardware["wake"], "as_of": iso(t)}}
            db.commit()

    as_of(datetime.now(UTC) - timedelta(hours=1))
    assert readiness(admin, host).state == "yes"
    as_of(datetime.now(UTC) - timedelta(hours=30))
    r = readiness(admin, host)
    assert r.state == "unknown" and r.reason.startswith("Unknown (report is old)")
    # Fresh report, but no other Orbit PC is on right now: still "yes" (a warning, not blocking) and says so.
    as_of(datetime.now(UTC))
    for n in list(mesh.nodes.values()):
        if n.name != host:
            n.online = False
    with sm(admin)() as db:
        sync_nodes(db, mesh)
    r = readiness(admin, host)
    assert r.state == "yes" and r.senders_online == 0 and r.senders > 0
    assert r.reason.startswith("Yes, but no other Orbit PC is online on its network right now")


def test_fix_wake_returns_the_old_values(admin: TestClient, mesh: FakeMesh, now: Callable[[datetime], None]) -> None:
    host = "HO-R1-PC02"
    set_wake(admin, host, GOOD, wol={**GOOD["wol"], "magic": "off"})
    pc = dev(admin, host)
    step_up(admin)
    answer = (
        '{"card":"X","changed":["Wake on Magic Packet","Hibernate after sleep: never"],"already":[],"failed":[],'
        '"before":{"Wake on Magic Packet":"Disabled","Hibernate after sleep: never":"on mains after 10800 s, '
        'on battery after 1800 s (0 = never)"},"restart":true}'
    )
    mesh.outputs[node(admin, host)] = CommandResult(ok=True, output=f"ORBIT-WAKEFIX {answer}", exit_code=0)
    job = admin.post(f"/api/devices/{pc}/wake-fix", json={"confirm_network_drop": True}).json()
    run_jobs(admin)
    t = target(admin, job["id"])
    assert t.status == "ok"
    assert (
        "Old values (to put back by hand): Wake on Magic Packet: Disabled; Hibernate after sleep: never: on mains"
        in t.output
    )
    assert wake.parse_fix(f"ORBIT-WAKEFIX {answer}").before["Wake on Magic Packet"] == "Disabled"
    assert wake.parse_fix('ORBIT-WAKEFIX {"before":[1],"changed":[]}').before == {}
    # The script itself records them.
    script = wake.fix_script("AA:BB:CC:DD:EE:01", fast_startup_off=True, hibernate_after_off=True)
    assert "$before[$label]" in script and "before = $before" in script and "HIBERNATEIDLE" in script


def test_wake_says_so_when_the_pc_never_slept(
    admin: TestClient, mesh: FakeMesh, now: Callable[[datetime], None]
) -> None:
    host = "HO-R1-PC03"
    set_wake(admin, host, GOOD)
    pc = dev(admin, host)
    nid = node(admin, host)
    # MeshCentral lost the PC, but monitoring saw it a minute ago: awake. Wake is still sent (the PC is unknown).
    mesh.nodes[nid].online = False
    with sm(admin)() as db:
        sync_nodes(db, mesh)
    db_set(admin, host, last_online_state="online", last_seen_at=SATURDAY - timedelta(minutes=1))
    step_up(admin)
    job = admin.post(f"/api/devices/{pc}/power", json={"action": "wake"}).json()
    assert job["params"]["wake"][str(pc)]["was_awake"] is True
    run_jobs(admin)
    assert target(admin, job["id"]).status == "running"
    now(SATURDAY + timedelta(seconds=30))
    db_set(admin, host, last_seen_at=SATURDAY + timedelta(seconds=20))
    run_jobs(admin)
    t = target(admin, job["id"])
    assert t.status == "ok" and t.output.endswith(
        "It was already awake: monitoring saw it online when the wake-up was sent, so it never slept"
    )


def test_wake_still_asks_the_orbit_senders_when_meshcentral_is_unavailable(
    admin: TestClient, mesh: FakeMesh, monkeypatch: pytest.MonkeyPatch, now: Callable[[datetime], None]
) -> None:
    host = "HO-R1-PC03"
    set_wake(admin, host, GOOD)
    offline(admin, mesh, host)

    def down(node_ids: list[str]) -> None:
        raise MeshUnavailableError("MeshCentral is not running")

    monkeypatch.setattr(mesh, "wake", down)
    step_up(admin)
    job = admin.post(f"/api/devices/{dev(admin, host)}/power", json={"action": "wake"}).json()
    run_jobs(admin)
    t = target(admin, job["id"])
    assert t.status == "running", t.reason
    assert t.output.splitlines()[0].startswith("Sent by ")
    assert "MeshCentral: MeshCentral is not running" in t.output
    assert [c for c in mesh.calls_of("run_command") if "ORBIT-WOL" in c.args["script"]]
