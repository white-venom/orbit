"""The outside door's tunnel (request 71, app/door.py): one WebSocket from a PC's door client carries one of the PC's
own TCP connections into the Orbit VM.

PC side (agent/updater/OrbitDoor.ps1): the Orbit programs connect to 127.0.0.1 (the hosts file points the Orbit names
there while the PC is outside), the door client opens wss://orbit:8443/api/door/tunnel?to=... through the office
firewall with the PC's certificate, and copies bytes both ways. Two targets:
- web    -> Caddy's inside-only agent site (settings.door_web_target, port 8445): the PC's TLS to "orbit" (Orbit API,
            update checks, screenshots...) and "mesh.orbit" (MeshCentral's agent connection and relays) ends there,
            with the same certificates and the same path filters as Orbit's agent entrance. A PROXY protocol line goes
            first, so Orbit sees the PC's real address; its source port 0 marks it as "came through the door"
            (Caddy's handshake errors from these connections are never counted as attacks).
- zabbix -> the Zabbix server (settings.door_zabbix_target): the agent's own encrypted (PSK) Zabbix traffic. So the
            office firewall forwards ONE port, not two.
Binary WebSocket messages carry the bytes. The tunnel ends when either side closes, when its certificate is revoked
(door.DoorRuntime.close_cert: at once), or when its own re-check every door.TUNNEL_RECHECK_SECONDS finds it revoked.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
from collections.abc import Callable

from starlette.websockets import WebSocket, WebSocketDisconnect, WebSocketState

from .door import TUNNEL_RECHECK_SECONDS, DoorRuntime, Grant

log = logging.getLogger("orbit.door")

CHUNK = 64 * 1024
CONNECT_TIMEOUT = 5.0
CLOSE_REVOKED = 4403  # the PC's door client then checks its certificate (it may have been revoked)
CLOSE_UNREACHABLE = 4502


def split_target(value: str, default_port: int) -> tuple[str, int]:
    host, _, port = value.strip().rpartition(":")
    if not host:
        return value.strip(), default_port
    try:
        return host.strip("[]"), int(port)
    except ValueError:
        return value.strip(), default_port


def proxy_line(client_ip: str | None, dest_port: int) -> bytes:
    """PROXY protocol v1 with the PC's address and source port 0 (the door marker)."""
    try:
        a = ipaddress.ip_address((client_ip or "").strip())
    except ValueError:
        return b"PROXY UNKNOWN\r\n"
    if a.version == 4:
        return f"PROXY TCP4 {a} 127.0.0.1 0 {dest_port}\r\n".encode("ascii")
    return f"PROXY TCP6 {a} ::1 0 {dest_port}\r\n".encode("ascii")


async def serve(
    ws: WebSocket,
    rt: DoorRuntime,
    grant: Grant,
    target: str,
    client_ip: str,
    still_open: Callable[[int], bool],
) -> str:
    """Runs one accepted tunnel to its end. `still_open(cert_id)` is the blocking DB re-check (run in a thread).
    Returns why it ended: client | target | revoked | unreachable | busy."""
    settings = rt.settings
    if target == "web":
        host, port = split_target(settings.door_web_target, 8445)
    else:
        host, port = split_target(settings.door_zabbix_target, 10051)
    stop = asyncio.Event()
    tunnel_id = rt.add_tunnel(grant.cert_id, target, client_ip, stop)
    if tunnel_id is None:
        await ws.close(code=1013)  # try again later
        return "busy"
    writer: asyncio.StreamWriter | None = None
    why = "client"
    try:
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=CONNECT_TIMEOUT)
            if target == "web":
                writer.write(proxy_line(client_ip, port))
                await writer.drain()
        except (OSError, TimeoutError) as exc:
            log.warning("outside door: tunnel to %s (%s:%s) failed: %s", target, host, port, exc)
            await ws.close(code=CLOSE_UNREACHABLE)
            return "unreachable"

        async def ws_to_tcp() -> str:
            assert writer is not None
            while True:
                msg = await ws.receive()
                if msg["type"] == "websocket.disconnect":
                    return "client"
                data = msg.get("bytes")
                if data:
                    writer.write(data)
                    await writer.drain()

        async def tcp_to_ws() -> str:
            while True:
                data = await reader.read(CHUNK)
                if not data:
                    return "target"
                await ws.send_bytes(data)

        async def watch() -> str:
            while True:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=TUNNEL_RECHECK_SECONDS)
                    return "revoked"
                except TimeoutError:
                    pass
                ok = await asyncio.to_thread(still_open, grant.cert_id)
                if not ok:
                    return "revoked"

        tasks = [asyncio.create_task(c) for c in (ws_to_tcp(), tcp_to_ws(), watch())]
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
        for t in pending:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        for t in done:
            exc = t.exception()
            if exc is None:
                why = t.result()
            elif isinstance(exc, WebSocketDisconnect):
                why = "client"
            else:
                why = "target" if isinstance(exc, OSError | ConnectionError) else "client"
        return why
    finally:
        rt.remove_tunnel(tunnel_id)
        if writer is not None:
            with contextlib.suppress(Exception):
                writer.close()
                await asyncio.wait_for(writer.wait_closed(), timeout=2)
        if ws.application_state == WebSocketState.CONNECTED and ws.client_state == WebSocketState.CONNECTED:
            with contextlib.suppress(Exception):
                await ws.close(code=CLOSE_REVOKED if why == "revoked" else 1000)
