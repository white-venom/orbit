"""The real MeshCentral client (app/mesh/client.py) against a fake MeshCentral that replays MeshCentral 1.2.6's
message shapes (tests/mesh_fake_server.py): login cookies, refusals, each action, timeouts, and that the login
cookie never reaches the log."""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from conftest import make_settings
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from mesh_fake_server import OTHER_PC, PC1, PC2, SERVER1, FakeMeshCentral

from app.config import Settings
from app.mesh import DisabledMesh, FakeMesh, MeshError, MeshUnavailableError, MeshUnknownNodeError, build_mesh
from app.mesh.client import (
    MeshClient,
    build_launcher,
    consent_flags,
    mesh_user_id,
    mint_login_cookie,
    parse_command_output,
    parse_token_key,
    read_login_cookie,
)

KEY = bytes(range(80))  # MeshCentral's key is 80 random bytes; only the first 32 are the AES key


@pytest.fixture
def mc() -> Iterator[FakeMeshCentral]:
    with FakeMeshCentral(KEY) as server:
        yield server


def client_for(tmp_path: Path, mc: FakeMeshCentral, **overrides: Any) -> MeshClient:
    values: dict[str, Any] = {
        "data_source": "zabbix",
        "mesh_url": mc.url,
        "mesh_token_key": KEY.hex(),
        "mesh_user": "orbitadmin",
        "mesh_public_url": "https://mesh.orbit:8443",
    }
    return MeshClient(make_settings(tmp_path, **(values | overrides)), connect_timeout=2, call_timeout=1)


# ---- login cookies ------------------------------------------------------------------------------------------------


def test_login_cookie_has_meshcentral_layout() -> None:
    cookie = mint_login_cookie(KEY, "user//orbitadmin", now=1_790_000_000)
    assert "+" not in cookie and "/" not in cookie  # MeshCentral's alphabet swap: + -> @, / -> $
    raw = base64.b64decode(cookie.replace("@", "+").replace("$", "/"))
    iv, tag, ciphertext = raw[:12], raw[12:28], raw[28:]  # iv, then the GCM tag, then the data (not tag last)
    dec = Cipher(algorithms.AES(KEY[:32]), modes.GCM(iv, tag)).decryptor()
    payload = json.loads(dec.update(ciphertext) + dec.finalize())
    assert payload == {"u": "user//orbitadmin", "a": 3, "time": 1_790_000_000, "expire": 2}
    assert read_login_cookie(KEY, cookie) == payload
    with pytest.raises(ValueError):
        read_login_cookie(bytes(80), cookie)  # another key


def test_key_and_user_parsing() -> None:
    assert parse_token_key(KEY.hex().upper()) == KEY
    for bad in ("", "xyz", "abc", "00" * 16):
        with pytest.raises(ValueError):
            parse_token_key(bad)
    assert mesh_user_id("OrbitAdmin") == "user//orbitadmin"
    assert mesh_user_id("user//svc") == "user//svc"
    assert mesh_user_id("") == "user//admin"


def test_build_mesh_picks_the_client(tmp_path: Path) -> None:
    factory: Any = None
    assert isinstance(build_mesh(make_settings(tmp_path), factory), FakeMesh)
    assert isinstance(build_mesh(make_settings(tmp_path, data_source="zabbix"), factory), DisabledMesh)
    real = build_mesh(make_settings(tmp_path, data_source="zabbix", mesh_token_key=KEY.hex()), factory)
    assert isinstance(real, MeshClient)


def test_bad_key_is_reported_not_raised_at_start(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, data_source="zabbix", mesh_token_key="not-hex")
    c = MeshClient(settings)
    st = c.status()
    assert st.configured is False and "not a hex string" in st.message
    with pytest.raises(MeshUnavailableError):
        c.list_nodes()


# ---- login refusals -----------------------------------------------------------------------------------------------


def test_wrong_key_or_unknown_user_is_refused(tmp_path: Path, mc: FakeMeshCentral) -> None:
    wrong_key = client_for(tmp_path, mc, mesh_token_key=bytes(80).hex())
    with pytest.raises(MeshUnavailableError, match=r"refused Orbit's login \(noauth\)"):
        wrong_key.list_nodes()
    st = wrong_key.status()
    assert st.configured and not st.reachable and "Test-OrbitMeshLink" in st.message
    stranger = client_for(tmp_path, mc, mesh_user="someone")
    with pytest.raises(MeshUnavailableError, match="refused"):
        stranger.list_nodes()


def test_expired_cookie_is_refused(mc: FakeMeshCentral) -> None:
    old = mint_login_cookie(KEY, "user//orbitadmin", now=time.time() - 5 * 60)
    assert mc._login(old) is None
    assert mc._login(mint_login_cookie(KEY, "user//orbitadmin")) == "user//orbitadmin"


def test_meshcentral_down(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, data_source="zabbix", mesh_url="http://127.0.0.1:9", mesh_token_key=KEY.hex())
    c = MeshClient(settings, connect_timeout=1, call_timeout=1)
    with pytest.raises(MeshUnavailableError, match=r"Can't reach MeshCentral|did not answer"):
        c.list_nodes()
    assert c.status().reachable is False


# ---- nodes and status ---------------------------------------------------------------------------------------------


def test_list_nodes_only_from_the_orbit_group(tmp_path: Path, mc: FakeMeshCentral) -> None:
    nodes = {n.node_id: n for n in client_for(tmp_path, mc).list_nodes()}
    assert set(nodes) == {PC1, PC2, SERVER1}  # not the "Lab" group's PC
    assert nodes[PC1].online and nodes[PC1].name == "HO-R1-PC01" and nodes[PC1].os_desc == "Windows 10 Pro"
    assert nodes[PC1].last_connect_at is not None and nodes[PC1].mesh_id == "mesh//AAAAORBIT"
    assert nodes[PC2].online is False and nodes[PC2].last_connect_at is None
    assert nodes[SERVER1].online  # agent + relay bits

    everything = client_for(tmp_path, mc, mesh_groups="*") if "mesh_groups" in Settings.model_fields else None
    if everything is not None:
        assert OTHER_PC in {n.node_id for n in everything.list_nodes()}


def test_status_counts_and_missing_group(tmp_path: Path, mc: FakeMeshCentral) -> None:
    st = client_for(tmp_path, mc).status()
    assert (st.configured, st.reachable, st.nodes, st.online) == (True, True, 3, 2)
    assert st.extra["groups_found"] == "Orbit" and st.extra["user"] == "user//orbitadmin"
    mc.meshes = [m for m in mc.meshes if m["name"] != "Orbit"]
    st = client_for(tmp_path, mc).status()
    assert st.reachable and st.nodes == 0 and "no device group named Orbit" in st.message


def test_a_request_without_answer_times_out(tmp_path: Path, mc: FakeMeshCentral) -> None:
    mc.silent.add("nodes")
    with pytest.raises(MeshError, match="did not answer in time"):
        client_for(tmp_path, mc).list_nodes()


# ---- guest links --------------------------------------------------------------------------------------------------


def test_consent_flags() -> None:
    assert consent_flags({"desktop"}, "none") == 0
    assert consent_flags({"desktop"}, "notify") == 0x01 | 0x40  # notice + connection bar
    assert consent_flags({"terminal", "files"}, "notify") == 0x02 | 0x04
    assert consent_flags({"desktop", "files"}, "prompt") == 0x08 | 0x20 | 0x40


def test_share_link(tmp_path: Path, mc: FakeMeshCentral) -> None:
    c = client_for(tmp_path, mc)
    before = time.time()
    link = c.share_link(
        PC1, kinds={"desktop"}, view_only=True, consent="notify", minutes=45, guest_name="Orbit: Ravi Kumar"
    )
    sent = [m for m in mc.received if m["action"] == "createDeviceShareLink"][-1]
    assert (sent["nodeid"], sent["p"], sent["consent"], sent["expire"], sent["viewOnly"]) == (PC1, 2, 0x41, 45, True)
    assert sent["guestname"] == "Orbit: Ravi Kumar"
    # MeshCentral's own host and port are replaced by the address Orbit's users reach.
    assert link.url.startswith("https://mesh.orbit:8443/sharing?c=INVITE") and link.share_id
    assert abs(link.expires_at.timestamp() - (before + 45 * 60)) < 5
    assert link.share_id in mc.shares

    c.share_link(PC1, kinds={"terminal", "files"}, view_only=False, consent="prompt", minutes=10, guest_name="x" * 300)
    sent = [m for m in mc.received if m["action"] == "createDeviceShareLink"][-1]
    assert (sent["p"], sent["consent"], len(sent["guestname"])) == (5, 0x30, 128)


def test_share_link_refusals(tmp_path: Path, mc: FakeMeshCentral) -> None:
    c = client_for(tmp_path, mc)
    with pytest.raises(MeshUnknownNodeError, match="doesn't know this device's MeshCentral agent") as e:
        c.share_link("node//gone", kinds={"desktop"}, view_only=False, consent="none", minutes=5, guest_name="x")
    assert not isinstance(e.value, MeshUnavailableError)
    mc.silent.add("createDeviceShareLink")  # guestDeviceSharing false: MeshCentral says nothing at all
    with pytest.raises(MeshError, match="guest device sharing"):
        c.share_link(PC1, kinds={"desktop"}, view_only=False, consent="none", minutes=5, guest_name="x")


def test_remove_share(tmp_path: Path, mc: FakeMeshCentral) -> None:
    c = client_for(tmp_path, mc)
    link = c.share_link(PC1, kinds={"desktop"}, view_only=False, consent="none", minutes=5, guest_name="x")
    assert link.share_id
    c.remove_share(PC1, link.share_id)
    assert link.share_id not in mc.shares
    c.remove_share(PC1, link.share_id)  # already gone: fine
    with pytest.raises(MeshError):
        c.remove_share("node//gone", "abcd")


# ---- commands -------------------------------------------------------------------------------------------------------


def test_launcher_carries_the_script_and_the_marker() -> None:
    script = "if ($true) {\n  'a'\n}\n'b'\nWrite-Output 'café'\n"
    line = build_launcher(script, "powershell", "ORBIT-EXIT-abc=")
    assert "\n" not in line and "ORBIT-EXIT-abc=" in line and ".ps1" in line
    b64 = re.search(r"FromBase64String\('([^']+)'\)", line)
    assert b64 is not None
    assert base64.b64decode(b64.group(1)) == b"\xef\xbb\xbf" + script.encode()  # UTF-8 with BOM for PowerShell 5.1
    cmd = build_launcher("echo one\necho two", "cmd", "ORBIT-EXIT-abc=")
    b64 = re.search(r"FromBase64String\('([^']+)'\)", cmd)
    assert b64 is not None and base64.b64decode(b64.group(1)) == b"echo one\r\necho two"
    assert ".cmd" in cmd and "cmd.exe" in cmd


def test_parse_command_output() -> None:
    assert parse_command_output("hello\r\nworld\r\n\r\nORBIT-EXIT-1=0\r\n", "ORBIT-EXIT-1=") == ("hello\r\nworld", 0)
    assert parse_command_output("oops\nORBIT-EXIT-1=-1\n", "ORBIT-EXIT-1=") == ("oops", -1)
    assert parse_command_output("cut off", "ORBIT-EXIT-1=") == ("cut off", None)


def _like_the_agent(line: str) -> str:
    """Runs a launcher line the way MeshCentral's Windows agent does (agents/meshcore.js runcommands type 2):
    powershell -noprofile -nologo -command -, the commands on stdin, then "exit"."""
    exe = os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), r"System32\WindowsPowerShell\v1.0\powershell.exe")
    done = subprocess.run(
        [exe, "-noprofile", "-nologo", "-command", "-"],
        input=(line + "\r\nexit\r\n").encode(),
        capture_output=True,
        timeout=120,
        check=False,
    )
    return (done.stdout + done.stderr).decode("utf-8", "replace")


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows PowerShell")
def test_launcher_runs_real_scripts_on_windows() -> None:
    marker = "ORBIT-EXIT-test="
    # A multi-line block (which breaks when piped line by line), stderr, and an exit code.
    script = (
        "if ($true) {\n  Write-Output 'first'\n}\nelse {\n  Write-Output 'never'\n}\n"
        "[Console]::Error.WriteLine('oops')\nexit 7\n"
    )
    output, code = parse_command_output(_like_the_agent(build_launcher(script, "powershell", marker)), marker)
    assert code == 7
    assert "first" in output and "oops" in output and "never" not in output
    output, code = parse_command_output(
        _like_the_agent(build_launcher("Write-Output 'fine'", "powershell", marker)), marker
    )
    assert (output, code) == ("fine", 0)
    output, code = parse_command_output(
        _like_the_agent(build_launcher("@echo off\necho one\nexit /b 4", "cmd", marker)), marker
    )
    assert (output, code) == ("one", 4)


def test_run_command(tmp_path: Path, mc: FakeMeshCentral) -> None:
    c = client_for(tmp_path, mc)
    result = c.run_command(PC1, "Get-Date\nexit 0", timeout_seconds=5)
    assert result.ok and result.exit_code == 0 and result.output == "ran (powershell): Get-Date"
    sent = [m for m in mc.received if m["action"] == "runcommands"][-1]
    assert (sent["type"], sent["runAsUser"], sent["reply"], sent["nodeids"]) == (2, 0, True, [PC1])
    assert mc.scripts[-1] == ("Get-Date\nexit 0", "powershell")

    failed = c.run_command(PC1, "exit 3", timeout_seconds=5)
    assert not failed.ok and failed.exit_code == 3 and "exit code 3" in (failed.error or "")

    as_user = c.run_command(PC1, "echo hi", shell="cmd", as_user=True, timeout_seconds=5)
    assert as_user.ok and mc.scripts[-1] == ("echo hi", "cmd")
    assert [m for m in mc.received if m["action"] == "runcommands"][-1]["runAsUser"] == 2


def test_run_command_refusals_and_silence(tmp_path: Path, mc: FakeMeshCentral) -> None:
    c = client_for(tmp_path, mc)
    with pytest.raises(MeshUnavailableError, match="not connected"):
        c.run_command(PC2, "Get-Date", timeout_seconds=5)  # off: the job runner tries again later
    with pytest.raises(MeshUnknownNodeError, match="doesn't know this device's MeshCentral agent"):
        c.run_command("node//gone", "Get-Date", timeout_seconds=5)
    with pytest.raises(MeshError, match="too long"):
        c.run_command(PC1, "x" * 60_000, timeout_seconds=5)
    mc.silent.add("runcommands")  # the agent is busy, or nobody is logged in for "as the user"
    started = time.monotonic()
    quiet = c.run_command(PC1, "Get-Date", as_user=True, timeout_seconds=1)
    assert not quiet.ok and "nobody may be logged in" in (quiet.error or "")
    assert time.monotonic() - started < 5


def test_power_and_wake(tmp_path: Path, mc: FakeMeshCentral) -> None:
    c = client_for(tmp_path, mc)
    for action, number in (("shutdown", 2), ("restart", 3), ("sleep", 4)):
        c.power([PC1, SERVER1], action)  # type: ignore[arg-type]
        sent = [m for m in mc.received if m["action"] == "poweraction"][-1]
        assert (sent["actiontype"], sent["nodeids"]) == (number, [PC1, SERVER1])

    c.wake([PC2])
    mc.wake_result[PC2] = "Used 0 device(s) to send wake packets"
    with pytest.raises(MeshError, match="No online PC"):
        c.wake([PC2])
    mc.wake_result[PC2] = "No known MAC addresses for this device"
    with pytest.raises(MeshError, match="network card"):
        c.wake([PC2])
    mc.wake_result.pop(PC2)
    with pytest.raises(MeshError, match="node//gone"):
        c.wake([PC2, "node//gone"])  # several: names the ones that failed


# ---- secrets stay out of the log ------------------------------------------------------------------------------------


def test_the_login_cookie_is_never_logged(
    tmp_path: Path, mc: FakeMeshCentral, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    c = client_for(tmp_path, mc)
    c.list_nodes()
    c.share_link(PC1, kinds={"desktop"}, view_only=False, consent="none", minutes=5, guest_name="x")
    assert mc.cookies and all(len(x) > 40 for x in mc.cookies)
    logged = caplog.text
    for cookie in mc.cookies:
        # Both forms: as MeshCentral reads it, and URL-encoded as it sits in the request line.
        assert cookie not in logged and quote(cookie, safe="") not in logged
    assert KEY.hex() not in logged
