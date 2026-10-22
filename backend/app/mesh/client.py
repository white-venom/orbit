"""The real MeshCentral client (Phase 2 step 1): one short WebSocket to MeshCentral's control.ashx per call, as the
MeshCentral account ORBIT_MESH_USER, inside the Docker network (ws://meshcentral:4430; Caddy does TLS for browsers
and agents only).

Login (checked in MeshCentral 1.2.6: meshcentral.js encodeCookie / decodeCookieAESGCM, webserver.js
PerformWSSessionAuth):
- MeshCentral keeps an 80-byte "login cookie encryption key" (the record LoginCookieEncryptionKey in its database;
  `meshcentral --logintokenkey` prints it as 160 hex characters). bootstrap.sh copies it into ORBIT_MESH_TOKEN_KEY.
- A login cookie is AES-256-GCM with the key's first 32 bytes over the JSON {"u": "user//admin", "a": 3,
  "time": <unix seconds>, "expire": <minutes>}: base64(iv 12 bytes + tag 16 bytes + ciphertext), then "+" -> "@"
  and "/" -> "$". control.ashx?auth=<cookie> accepts it until `expire` minutes after `time` (and never when it is
  more than 30 s in the future). Orbit makes a new one for every connection, valid 2 minutes, and never logs it
  (the websockets library's own debug log is kept off for the same reason). Login cookies skip MeshCentral's
  2-step verification: they are what its own tools use.
- A bad or expired cookie, or an unknown user, gets {"action": "close", "cause": "noauth"} and the socket closes.

After the login MeshCentral sends "serverinfo" and "userinfo". Each request then carries a random `responseid`
(and `tag`: "meshes" answers only with the tag), and the message with the same id is the answer. Everything else on
the socket (events, output of other sessions' commands) is ignored.

What MeshCentral does not confirm (meshuser.js): "poweraction" always answers "ok" (a missing right is silent), and a
"runcommands" the agent can't start (it is busy with another command, or "as the user" while nobody is logged in)
never answers: run_command() then ends with a timeout result. Orbit runs one command per PC at a time.
"""

from __future__ import annotations

import base64
import contextlib
import json
import logging
import re
import secrets
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote, urlsplit

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from websockets.exceptions import ConnectionClosed, InvalidHandshake, WebSocketException
from websockets.sync.client import ClientConnection, connect

from ..config import Settings
from ..timeutil import utcnow
from .base import (
    CommandResult,
    Consent,
    MeshError,
    MeshNodeInfo,
    MeshStatus,
    MeshUnavailableError,
    MeshUnknownNodeError,
    PowerAction,
    ShareKind,
    ShareLink,
    Shell,
)
from .files import CONNECT_TIMEOUT as FILES_CONNECT_TIMEOUT
from .files import CONSENT_TIMEOUT as FILES_CONSENT_TIMEOUT
from .files import FILES_PROTOCOL, RelayFiles, relay_cookie

log = logging.getLogger("orbit.mesh")
# The websockets library logs the request line (with the login cookie) at debug level: keep it quiet.
_WIRE_LOG = logging.getLogger("orbit.mesh.wire")
_WIRE_LOG.setLevel(logging.WARNING)

CONNECT_TIMEOUT = 5.0  # seconds to connect and log in
CALL_TIMEOUT = 30.0  # seconds MeshCentral has to answer a request
COOKIE_MINUTES = 2  # a login cookie is used once, right away
MAX_MESSAGE = 16 * 1024 * 1024  # command output can be large
MAX_COMMAND_CHARS = 65_535  # MeshCentral silently ignores longer "runcommands"
DEFAULT_GROUPS = ("Orbit",)  # MeshCentral device groups whose devices Orbit uses ("*" = every group)

# createDeviceShareLink "p": which parts of the device the guest link opens.
KIND_BITS: dict[str, int] = {"terminal": 1, "desktop": 2, "files": 4}
# User consent flags (meshuser.js USERCONSENT_*): a notice, an Allow prompt, and the bar on the desktop while
# someone is connected (with a button that ends the session).
NOTIFY_BITS: dict[str, int] = {"desktop": 0x01, "terminal": 0x02, "files": 0x04}
PROMPT_BITS: dict[str, int] = {"desktop": 0x08, "terminal": 0x10, "files": 0x20}
CONNECTION_BAR = 0x40
# poweraction "actiontype" (meshctrl.js DevicePower): 2 = power off, 3 = reset (restart), 4 = sleep.
POWER_ACTIONS: dict[str, int] = {"shutdown": 2, "restart": 3, "sleep": 4}

LOGIN_HINT = "check ORBIT_MESH_TOKEN_KEY and ORBIT_MESH_USER with infra\\host\\Test-OrbitMeshLink.ps1"


# ---- login cookies ----------------------------------------------------------------------------------------------


def mesh_user_id(name: str | None) -> str:
    """MeshCentral's user id for an account name: "admin" -> "user//admin" (default domain, lower case)."""
    value = (name or "").strip() or "admin"
    if value.startswith("user/"):
        return value
    return f"user//{value.lower()}"


def parse_token_key(value: str | None) -> bytes:
    """The login token key as bytes; ValueError with a plain reason when it isn't one."""
    text = (value or "").strip()
    if not text:
        raise ValueError("ORBIT_MESH_TOKEN_KEY is empty")
    if not re.fullmatch(r"[0-9a-fA-F]+", text) or len(text) % 2:
        raise ValueError("ORBIT_MESH_TOKEN_KEY is not a hex string (MeshCentral's key is 160 hex characters)")
    raw = bytes.fromhex(text)
    if len(raw) < 32:
        raise ValueError("ORBIT_MESH_TOKEN_KEY is too short (MeshCentral's key is 160 hex characters)")
    return raw


def mint_login_cookie(key: bytes, user_id: str, *, now: float | None = None, minutes: int = COOKIE_MINUTES) -> str:
    """A MeshCentral login cookie for `user_id`, valid `minutes` from `now` (meshcentral.js encodeCookie)."""
    payload = {"u": user_id, "a": 3, "time": int(time.time() if now is None else now), "expire": minutes}
    iv = secrets.token_bytes(12)
    sealed = AESGCM(key[:32]).encrypt(iv, json.dumps(payload, separators=(",", ":")).encode(), None)
    ciphertext, tag = sealed[:-16], sealed[-16:]  # cryptography appends the tag; MeshCentral puts it first
    raw = base64.b64encode(iv + tag + ciphertext).decode("ascii")
    return raw.replace("+", "@").replace("/", "$")


def read_login_cookie(key: bytes, cookie: str) -> dict[str, Any]:
    """The reverse of mint_login_cookie (for the tests' fake MeshCentral). Raises ValueError when it is not valid."""
    try:
        raw = base64.b64decode(cookie.replace("@", "+").replace("$", "/"))
        iv, tag, ciphertext = raw[:12], raw[12:28], raw[28:]
        data = AESGCM(key[:32]).decrypt(iv, ciphertext + tag, None)
        value = json.loads(data)
    except Exception as exc:
        raise ValueError("not a valid login cookie") from exc
    if not isinstance(value, dict):
        raise ValueError("not a valid login cookie")
    return value


# ---- consent and scripts ----------------------------------------------------------------------------------------


def consent_flags(kinds: set[ShareKind], consent: Consent) -> int:
    """MeshCentral consent bits for a guest link: nothing, a notice, or an Allow prompt for each part shared, plus
    the connection bar on the desktop (notify and prompt)."""
    if consent == "none":
        return 0
    bits = NOTIFY_BITS if consent == "notify" else PROMPT_BITS
    flags = 0
    for k in kinds:
        flags |= bits[k]
    if "desktop" in kinds:
        flags |= CONNECTION_BAR
    return flags


def _ps_quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _sh_quote(text: str) -> str:
    return "'" + text.replace("'", "'\"'\"'") + "'"


def build_sh_launcher(script: str, marker: str) -> str:
    """The one /bin/sh line MeshCentral's Linux agent runs (runcommands type 3): the bash script travels base64-encoded
    (UTF-8, LF line ends), is written to a private temporary file (mktemp: mode 600) and runs with bash (sh where
    bash is missing), its stdin closed; stdout and stderr are returned, then one line `<marker><exit code>`. The file
    is deleted afterwards."""
    body = script.replace("\r\n", "\n").replace("\r", "\n")
    b64 = base64.b64encode(body.encode("utf-8")).decode("ascii")
    return (
        "c=1;f=$(mktemp /tmp/orbit-XXXXXXXXXX)&&"
        f"printf '%s' '{b64}'|base64 -d >\"$f\"&&"
        '{ if command -v bash >/dev/null 2>&1;then bash "$f";else sh "$f";fi;} </dev/null 2>&1;c=$?;'
        '[ -n "$f" ]&&rm -f "$f";'
        f'echo;echo {_sh_quote(marker)}"$c"'
    )


def build_launcher(script: str, shell: Shell, marker: str) -> str:
    """The one PowerShell line MeshCentral sends to the PC (for bash on a Linux device: build_sh_launcher).

    MeshCentral pipes commands into `powershell -command -` (or cmd.exe) line by line: multi-line blocks break, and
    it reports no exit code. So the script travels base64-encoded, is written to a temporary file (UTF-8 with BOM for
    PowerShell 5.1) and runs as a real .ps1 / .cmd file in a child process; stdout and stderr are returned, then one
    line `<marker><exit code>`. The file is deleted afterwards."""
    if shell == "bash":
        return build_sh_launcher(script, marker)
    body = script.replace("\r\n", "\n")
    if shell == "cmd":
        payload = body.replace("\n", "\r\n").encode("utf-8")
        ext = "cmd"
        exe = "(Join-Path $env:SystemRoot 'System32\\cmd.exe')"
        args = "('/d /s /c \"\"' + $f + '\"\"')"
    else:
        payload = b"\xef\xbb\xbf" + body.encode("utf-8")
        ext = "ps1"
        exe = "(Join-Path $env:SystemRoot 'System32\\WindowsPowerShell\\v1.0\\powershell.exe')"
        args = "('-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File \"' + $f + '\"')"
    b64 = base64.b64encode(payload).decode("ascii")
    return (
        "$ErrorActionPreference='Stop';$f=$null;$c=-1;"
        "try{"
        f"$f=Join-Path ([IO.Path]::GetTempPath()) ('orbit-'+[guid]::NewGuid().ToString('N')+'.{ext}');"
        f"[IO.File]::WriteAllBytes($f,[Convert]::FromBase64String('{b64}'));"
        "$i=New-Object Diagnostics.ProcessStartInfo;"
        f"$i.FileName={exe};$i.Arguments={args};"
        "$i.UseShellExecute=$false;$i.CreateNoWindow=$true;"
        "$i.RedirectStandardOutput=$true;$i.RedirectStandardError=$true;"
        "$p=[Diagnostics.Process]::Start($i);"
        "$o=$p.StandardOutput.ReadToEndAsync();$e=$p.StandardError.ReadToEndAsync();"
        "$p.WaitForExit();$c=$p.ExitCode;"
        "[Console]::Out.Write($o.Result);[Console]::Out.Write($e.Result)"
        "}catch{"
        "[Console]::Out.WriteLine('Orbit could not run the script on this PC: '+$_.Exception.Message)"
        "}finally{"
        "if($f){Remove-Item -LiteralPath $f -Force -ErrorAction SilentlyContinue}"
        "};"
        f"[Console]::Out.WriteLine();[Console]::Out.WriteLine({_ps_quote(marker)}+$c)"
    )


def parse_command_output(text: str, marker: str) -> tuple[str, int | None]:
    """Splits the launcher's output into (the script's output, exit code or None when the marker is missing)."""
    pattern = re.compile(r"\r?\n?" + re.escape(marker) + r"(-?\d+)\s*$")
    m = pattern.search(text or "")
    if m is None:
        return (text or "").rstrip(), None
    return text[: m.start()].rstrip(), int(m.group(1))


# ---- the connection ---------------------------------------------------------------------------------------------


class _Conn:
    """One logged-in control.ashx WebSocket."""

    def __init__(self, ws: ClientConnection) -> None:
        self.ws = ws
        self.user: dict[str, Any] = {}

    def send(self, message: dict[str, Any]) -> None:
        self.ws.send(json.dumps(message, separators=(",", ":")))

    def receive(self, deadline: float) -> dict[str, Any] | None:
        """The next JSON object from MeshCentral (None for anything else). TimeoutError after `deadline`."""
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        raw = self.ws.recv(timeout=remaining)
        if isinstance(raw, bytes):
            return None
        try:
            value = json.loads(raw)
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    def wait_login(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while True:
            try:
                m = self.receive(deadline)
            except TimeoutError as exc:
                raise MeshUnavailableError("MeshCentral did not confirm Orbit's login in time") from exc
            except ConnectionClosed as exc:
                raise MeshUnavailableError(f"MeshCentral closed the connection at login: {LOGIN_HINT}") from exc
            if m is None:
                continue
            if m.get("action") == "close":
                raise MeshUnavailableError(_close_reason(m))
            if m.get("action") == "userinfo":
                info = m.get("userinfo")
                self.user = info if isinstance(info, dict) else {}
                return

    def request(self, message: dict[str, Any], timeout: float) -> dict[str, Any]:
        """Sends one request and returns MeshCentral's answer to it. TimeoutError when none comes in time."""
        rid = "orbit-" + secrets.token_hex(8)
        self.send({**message, "responseid": rid, "tag": rid})
        return self.wait_for(rid, timeout)

    def wait_for(self, rid: str, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            m = self.receive(deadline)
            if m is None:
                continue
            if m.get("action") == "close":
                raise MeshUnavailableError(_close_reason(m))
            if m.get("responseid") == rid or m.get("tag") == rid:
                return m


def _close_reason(m: dict[str, Any]) -> str:
    cause = str(m.get("cause") or m.get("msg") or "unknown")[:40]
    if cause == "banned":
        return "MeshCentral blocks logins from Orbit's address for now (too many failed logins); try again later"
    if cause == "expired":
        return "MeshCentral says Orbit's login expired: check that the VM's clock is right"
    return f"MeshCentral refused Orbit's login ({cause}): {LOGIN_HINT}"


def _answer_error(reply: dict[str, Any]) -> str | None:
    """MeshCentral's refusal text in an answer ("result" other than OK / ok), else None."""
    result = reply.get("result")
    if isinstance(result, str) and result.lower() != "ok":
        return result
    return None


UNKNOWN_NODE_TEXTS = ("invalid node id", "invalid nodeid", "invalid device id")
UNKNOWN_NODE = "MeshCentral doesn't know this device's MeshCentral agent"


def _is_unknown_node(error: str) -> bool:
    return error.strip().lower() in UNKNOWN_NODE_TEXTS


def _refusal(error: str) -> MeshError:
    """The exception for one of MeshCentral's refusals. "Invalid node id" becomes MeshUnknownNodeError without
    MeshCentral's own words: the routes replace it with the device's remote-control reason (app/remote_link.py)."""
    if _is_unknown_node(error):
        return MeshUnknownNodeError(UNKNOWN_NODE)
    return MeshError(_friendly(error))


def _friendly(error: str) -> str:
    """MeshCentral's short refusal texts in plain English (its own words kept at the end)."""
    known = {
        "Access denied": "MeshCentral refused: Orbit's MeshCentral account lacks this right on the device group",
        "Agent not connected": "The PC's MeshCentral agent is not connected right now",
        "Invalid group id": "MeshCentral doesn't know that device group",
    }
    text = known.get(error.strip())
    return f"{text} ({error.strip()[:80]})" if text else f"MeshCentral refused: {error.strip()[:200]}"


# ---- the client ---------------------------------------------------------------------------------------------------


class MeshClient:
    """MeshApi over MeshCentral's control WebSocket. Safe to use from several threads: every call has its own
    connection; only commands to the same PC wait for each other (the agent runs one at a time)."""

    def __init__(
        self,
        settings: Settings,
        *,
        connect_timeout: float = CONNECT_TIMEOUT,
        call_timeout: float = CALL_TIMEOUT,
    ) -> None:
        self.base_url = settings.mesh_url.rstrip("/")
        self.ws_url = re.sub(r"^http", "ws", self.base_url, count=1)
        self.public_url = settings.mesh_public_url.rstrip("/")
        self.user_id = mesh_user_id(settings.mesh_user)
        raw_groups = str(getattr(settings, "mesh_groups", "") or "")
        self.groups = tuple(g.strip() for g in raw_groups.split(",") if g.strip()) or DEFAULT_GROUPS
        self.connect_timeout = connect_timeout
        self.call_timeout = call_timeout
        self._key: bytes | None = None
        self.key_error: str | None = None
        try:
            self._key = parse_token_key(settings.mesh_token_key)
        except ValueError as exc:
            self.key_error = f"{exc}. Run the bootstrap again or set it in /opt/orbit/.env"
        self._node_locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    # -- plumbing

    def _node_lock(self, node_id: str) -> threading.Lock:
        with self._locks_guard:
            return self._node_locks.setdefault(node_id, threading.Lock())

    @contextmanager
    def _session(self) -> Iterator[_Conn]:
        if self._key is None:
            raise MeshUnavailableError(self.key_error or "The MeshCentral login token key is missing")
        cookie = mint_login_cookie(self._key, self.user_id)
        host = urlsplit(self.base_url).netloc or self.base_url

        def clean(exc: BaseException) -> str:
            # The cookie can appear raw or URL-encoded (it sits in the request line).
            return str(exc).replace(quote(cookie, safe=""), "***").replace(cookie, "***")[:200]

        try:
            ws = connect(
                f"{self.ws_url}/control.ashx?auth={quote(cookie, safe='')}",
                open_timeout=self.connect_timeout,
                close_timeout=2,
                max_size=MAX_MESSAGE,
                compression=None,
                proxy=None,
                logger=_WIRE_LOG,
                user_agent_header="Orbit",
            )
        except TimeoutError as exc:
            raise MeshUnavailableError(f"MeshCentral at {host} did not answer in time (is it running?)") from exc
        # "from None": the original exception can carry the request line with the cookie; a logged traceback must
        # never show it.
        except InvalidHandshake as exc:
            raise MeshUnavailableError(f"MeshCentral at {host} refused the connection ({clean(exc)})") from None
        except (OSError, WebSocketException) as exc:
            reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else clean(exc)
            raise MeshUnavailableError(f"Can't reach MeshCentral at {host}: {reason}") from None
        conn = _Conn(ws)
        try:
            conn.wait_login(self.connect_timeout)
            yield conn
        except ConnectionClosed as exc:
            raise MeshUnavailableError("MeshCentral closed the connection") from exc
        except TimeoutError as exc:
            raise MeshError("MeshCentral did not answer in time") from exc
        finally:
            with contextlib.suppress(Exception):  # closing a broken socket
                ws.close()

    def _wanted(self, mesh: dict[str, Any]) -> bool:
        if mesh.get("deleted"):
            return False
        if "*" in self.groups:
            return True
        name = str(mesh.get("name") or "").strip().lower()
        return name in {g.lower() for g in self.groups}

    def _orbit_nodes(self) -> tuple[list[MeshNodeInfo], list[str]]:
        """The devices in Orbit's device groups, and the names of the groups found."""
        with self._session() as s:
            meshes = s.request({"action": "meshes"}, self.call_timeout).get("meshes")
            reply = s.request({"action": "nodes"}, self.call_timeout)
        wanted: dict[str, str] = {}
        for m in meshes if isinstance(meshes, list) else []:
            if isinstance(m, dict) and isinstance(m.get("_id"), str) and self._wanted(m):
                wanted[m["_id"]] = str(m.get("name") or "")
        error = _answer_error(reply)
        if error:
            raise _refusal(error)
        groups = reply.get("nodes")
        out: list[MeshNodeInfo] = []
        for mesh_id, docs in groups.items() if isinstance(groups, dict) else []:
            if mesh_id not in wanted or not isinstance(docs, list):
                continue
            for doc in docs:
                info = _node_info(doc, mesh_id)
                if info is not None:
                    out.append(info)
        return out, sorted(wanted.values())

    # -- MeshApi

    def status(self) -> MeshStatus:
        now = utcnow()
        if self._key is None:
            return MeshStatus(configured=False, reachable=False, message=self.key_error or "", checked_at=now)
        extra = {"user": self.user_id, "groups": ", ".join(self.groups)}
        try:
            nodes, found = self._orbit_nodes()
        except MeshUnavailableError as exc:
            return MeshStatus(configured=True, reachable=False, message=str(exc), checked_at=now, extra=extra)
        except MeshError as exc:
            return MeshStatus(configured=True, reachable=True, message=str(exc), checked_at=now, extra=extra)
        online = sum(1 for n in nodes if n.online)
        if not found:
            names = " or ".join(self.groups)
            message = f"Connected, but MeshCentral has no device group named {names} that Orbit's account can see"
        else:
            message = f"Connected as {self.user_id}: {len(nodes)} devices in {', '.join(found)}, {online} online"
        extra["groups_found"] = ", ".join(found)
        return MeshStatus(
            configured=True,
            reachable=True,
            message=message,
            nodes=len(nodes),
            online=online,
            checked_at=now,
            extra=extra,
        )

    def list_nodes(self) -> list[MeshNodeInfo]:
        nodes, _ = self._orbit_nodes()
        return nodes

    def group_id(self) -> str | None:
        with self._session() as s:
            meshes = s.request({"action": "meshes"}, self.call_timeout).get("meshes")
        for m in meshes if isinstance(meshes, list) else []:
            if isinstance(m, dict) and isinstance(m.get("_id"), str) and self._wanted(m):
                return m["_id"]
        return None

    def share_link(
        self,
        node_id: str,
        *,
        kinds: set[ShareKind],
        view_only: bool,
        consent: Consent,
        minutes: int,
        guest_name: str,
    ) -> ShareLink:
        if not kinds:
            raise MeshError("Pick desktop, terminal or files")
        p = 0
        for k in kinds:
            p |= KIND_BITS[k]
        minutes = max(1, int(minutes))
        request = {
            "action": "createDeviceShareLink",
            "nodeid": node_id,
            "guestname": (guest_name.strip() or "Orbit")[:128],
            "p": p,
            "consent": consent_flags(kinds, consent),
            "expire": minutes,
            "viewOnly": bool(view_only),
        }
        with self._session() as s:
            try:
                reply = s.request(request, self.call_timeout)
            except TimeoutError as exc:
                raise MeshError("MeshCentral did not answer (is guest device sharing turned off?)") from exc
        error = _answer_error(reply)
        if error or reply.get("result") != "OK":
            raise _refusal(error or "no link in the answer")
        url = reply.get("url")
        share_id = reply.get("publicid")
        if not isinstance(url, str) or not url:
            raise MeshError("MeshCentral answered without a link")
        expire = reply.get("expire")
        if isinstance(expire, int | float) and expire > 10**11:  # milliseconds since 1970
            expires_at = datetime.fromtimestamp(expire / 1000, UTC).replace(microsecond=0)
        else:
            expires_at = utcnow() + timedelta(minutes=minutes)
        return ShareLink(
            url=self._public(url),
            expires_at=expires_at,
            share_id=share_id if isinstance(share_id, str) else None,
        )

    def _public(self, url: str) -> str:
        """MeshCentral builds the link from its own name and port; use the address Orbit's users reach."""
        parts = urlsplit(url)
        if not self.public_url or not parts.path:
            return url
        return self.public_url + parts.path + (f"?{parts.query}" if parts.query else "")

    def remove_share(self, node_id: str, share_id: str) -> None:
        """Ends a guest link early; MeshCentral also closes sessions that use it. A link that is already gone
        (expired, removed) is not an error."""
        with self._session() as s:
            reply = s.request(
                {"action": "removeDeviceShare", "nodeid": node_id, "publicid": share_id}, self.call_timeout
            )
        if "removed" in reply:
            return  # the first answer: {removed: <share> | null}
        error = _answer_error(reply)
        if error and not error.startswith("Invalid device share"):
            raise _refusal(error)

    def remove_node(self, node_id: str) -> None:
        """Deletes one device (node) from MeshCentral (action "removedevices"). Already gone is not an error."""
        with self._session() as s:
            reply = s.request({"action": "removedevices", "nodeids": [node_id]}, self.call_timeout)
        error = _answer_error(reply)
        if error and "not found" not in error.lower() and "invalid" not in error.lower():
            raise _refusal(error)

    def run_command(
        self,
        node_id: str,
        script: str,
        *,
        shell: Shell = "powershell",
        as_user: bool = False,
        timeout_seconds: int = 300,
    ) -> CommandResult:
        marker = f"ORBIT-EXIT-{secrets.token_hex(6)}="
        command = build_launcher(script, shell, marker)
        if len(command) > MAX_COMMAND_CHARS:
            raise MeshError("The script is too long for MeshCentral (at most about 45 KB)")
        request = {
            "action": "runcommands",
            "nodeids": [node_id],
            # 2 = Windows PowerShell (the launcher; a cmd script runs inside it); 3 = the Linux shell (/bin/sh runs the
            # bash launcher on a Linux device).
            "type": 3 if shell == "bash" else 2,
            "cmds": command,
            "runAsUser": 2 if as_user else 0,  # 0 = as the agent (SYSTEM), 2 = only as the logged-in user
            "reply": True,
        }
        wait = max(1, int(timeout_seconds))
        lock = self._node_lock(node_id)
        if not lock.acquire(timeout=wait):
            return CommandResult(ok=False, error="Another Orbit script is still running on this PC")
        try:
            with self._session() as s:
                try:
                    # The script's own time, plus a little for MeshCentral and the agent to pass the output on.
                    reply = s.request(request, wait + min(5.0, self.call_timeout))
                except TimeoutError:
                    why = "nobody may be logged in to run it as the user" if as_user else "it may be busy"
                    return CommandResult(ok=False, error=f"No answer from the PC in {wait} s ({why})")
        finally:
            lock.release()
        if reply.get("action") == "runcommands":  # MeshCentral's refusal; the output comes as a "msg"
            error = _answer_error(reply) or "unknown answer"
            if error == "Agent not connected":
                raise MeshUnavailableError(_friendly(error))
            raise _refusal(error)
        output, exit_code = parse_command_output(str(reply.get("result") or ""), marker)
        if exit_code is None:
            return CommandResult(ok=False, output=output, error="The PC did not report how the script ended")
        return CommandResult(
            ok=exit_code == 0,
            output=output,
            exit_code=exit_code,
            error=None if exit_code == 0 else f"The script ended with exit code {exit_code}",
        )

    def power(self, node_ids: list[str], action: PowerAction) -> None:
        if not node_ids:
            return
        with self._session() as s:
            reply = s.request(
                {"action": "poweraction", "nodeids": list(node_ids), "actiontype": POWER_ACTIONS[action]},
                self.call_timeout,
            )
        error = _answer_error(reply)
        if error:
            raise _refusal(error)

    def wake(self, node_ids: list[str]) -> None:
        """One request per PC (MeshCentral reports details only for a single device). Raises MeshError naming the
        PCs that could not be woken."""
        failed: list[str] = []
        with self._session() as s:
            for node_id in node_ids:
                reply = s.request({"action": "wakedevices", "nodeids": [node_id]}, self.call_timeout)
                why = _wake_problem(str(reply.get("result") or ""))
                if why:
                    failed.append(why if len(node_ids) == 1 else f"{node_id}: {why}")
        if failed:
            raise MeshError("; ".join(failed)[:500])

    # Orbit's file explorer (app/mesh/files.py). Tests shorten the waits.
    files_connect_timeout: float = FILES_CONNECT_TIMEOUT
    files_consent_timeout: float = FILES_CONSENT_TIMEOUT

    def open_files(
        self,
        node_id: str,
        *,
        consent: Consent,
        minutes: int,
        guest_name: str,
        linux: bool = False,
        users: Sequence[str] = (),
    ) -> RelayFiles:
        """A files-only device share (like the Files link, same consent and guest name), then a relay tunnel to the
        PC's agent with the cookie MeshCentral's sharing page would get for that share. Closing the session removes
        the share (MeshCentral then closes the tunnel too). `linux` / `users` only matter to the fake."""
        if self._key is None:
            raise MeshUnavailableError(self.key_error or "The MeshCentral login token key is missing")
        guest = (guest_name.strip() or "Orbit")[:128]
        share = self.share_link(
            node_id, kinds={"files"}, view_only=False, consent=consent, minutes=minutes, guest_name=guest
        )
        share_id = share.share_id
        if not share_id:
            raise MeshError("MeshCentral answered without a share id")
        cookie = relay_cookie(
            self._key,
            user_id=self.user_id,
            node_id=node_id,
            share_id=share_id,
            consent_flags=consent_flags({"files"}, consent),
            guest_name=guest,
            expires_at=share.expires_at,
        )
        url = (
            f"{self.ws_url}/meshrelay.ashx?browser=1&p={FILES_PROTOCOL}&id={secrets.token_hex(8)}"
            f"&auth={quote(cookie, safe='')}"
        )

        def remove() -> None:
            # In the background: closing a file session must not wait for MeshCentral.
            def run() -> None:
                with contextlib.suppress(MeshError):
                    self.remove_share(node_id, share_id)

            threading.Thread(target=run, name="orbit-files-unshare", daemon=True).start()

        channel = RelayFiles(
            url,
            share_id=share_id,
            expires_at=share.expires_at,
            connect_timeout=self.files_connect_timeout,
            call_timeout=self.call_timeout,
            consent_timeout=self.files_consent_timeout,
            on_close=remove,
            secret=cookie,
        )
        try:
            channel.connect()
        except BaseException:
            channel.close()  # removes the share
            raise
        return channel


def _wake_problem(result: str) -> str | None:
    m = re.match(r"Used (\d+) device", result)
    if m:
        return None if int(m.group(1)) > 0 else "No online PC with a MeshCentral agent could send the wake-up packet"
    if result.lower() == "ok":
        return None
    if "MAC" in result or "network information" in result:
        return "MeshCentral doesn't know this PC's network card yet (it must have been online once with the agent)"
    if _is_unknown_node(result):
        return UNKNOWN_NODE
    return _friendly(result or "no answer")


def _node_info(doc: Any, mesh_id: str) -> MeshNodeInfo | None:
    if not isinstance(doc, dict) or not isinstance(doc.get("_id"), str):
        return None
    conn = doc.get("conn")
    online = isinstance(conn, int) and bool(conn & 1)  # 1 = the MeshCentral agent is connected
    agct = doc.get("agct")
    connected_at = None
    if online and isinstance(agct, int | float) and agct > 0:
        connected_at = datetime.fromtimestamp(agct / 1000, UTC).replace(microsecond=0)
    ip = doc.get("ip")
    osdesc = doc.get("osdesc")
    sessions = doc.get("sessions")
    kvm = sessions.get("kvm") if isinstance(sessions, dict) else None
    return MeshNodeInfo(
        node_id=doc["_id"],
        name=str(doc.get("name") or doc.get("rname") or ""),
        mesh_id=mesh_id,
        online=online,
        last_connect_at=connected_at,
        last_address=ip[:64] if isinstance(ip, str) and ip else None,
        os_desc=osdesc if isinstance(osdesc, str) and osdesc else None,
        desktop_viewers={
            str(k)[:512]: int(v)
            for k, v in (kvm.items() if isinstance(kvm, dict) else [])
            if isinstance(v, int) and v > 0
        },
    )
