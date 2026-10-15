"""Remote files (Orbit's file explorer, Remote -> Files) through MeshCentral's relay.

Orbit opens the same kind of file session MeshCentral's own guest sharing page opens (checked in MeshCentral 1.2.6:
webserver.js handleSharingRequestEx + PerformWSSessionAuth, meshrelay.js CreateMeshRelayEx, agents/meshcore.js
protocol 5, public/scripts/agent-redir-ws-0.1.1.js, meshctrl.js upload / download):

1. A device share for files only (createDeviceShareLink, p = 4) with the device's consent flags and the guest name
   "Orbit: <name>", valid remote.session_minutes (app/mesh/client.py share_link). The person at the PC sees that
   name in the notice / the Allow prompt, exactly as with the Files link Orbit made before.
2. A relay cookie like the one the sharing page holds (`authCookie`): AES-256-GCM with the login token key over
   {userid, domainid, nid, p: 4, gn, cf, r: 8, pid, expire (ms)}. MeshCentral checks that the share `pid` still
   exists, routes the tunnel to the agent with the share's consent flags and closes it when the share ends.
3. A WebSocket to meshrelay.ashx?browser=1&p=5&id=<random>&auth=<cookie>. MeshCentral sends "c" (or "cr" when it
   records the session) once the agent has connected (it gives up after 15 s), Orbit sends "5" (files).
4. Then JSON commands, one reply type each:
   - {action: "ls", reqid, path}             -> {path, dir: [{n, t: 1 drive | 2 folder | 3 file, s, d, f, dt}] | null,
                                                reqid}, without an "action" ("" = the drives on Windows; null =
                                                missing or no access)
   - {action: "mkdir", path} / {action: "rename", path, oldname, newname} / {action: "rm", path, delfiles, rec}
                                             -> no reply at all: Orbit lists the folder again to see what happened
   - upload: {action: "upload", reqid, path, name, size} -> "uploadstart" | "uploaderror"; then binary frames of at
     most 64 KiB (a frame that starts with 0x00 or "{" gets one extra 0x00 in front), each answered by "uploadack";
     {action: "uploaddone"} -> "uploaddone" (file closed); {action: "uploadcancel"} -> the file is deleted.
   - download: {action: "download", sub: "start", id, path} -> {sub: "start"} | {sub: "cancel"} (can't open);
     {sub: "startack"} and each {sub: "ack"} make the agent send ONE binary block: 4-byte header (0x01000000, the
     last block 0x01000001) + up to 16380 bytes. Orbit keeps DOWNLOAD_WINDOW acks ahead (the agent ignores acks
     after the last block); {sub: "stop"} ends it early.
   - control messages {ctrlChannel: "102938", type: "console", msgid: 1} = waiting for the person to click Allow,
     {msg: null} = allowed, msgid 2 = refused (the agent then closes the tunnel); type "ping" -> answer "pong".

The agent runs one upload and one download per tunnel, so Orbit runs one transfer per session at a time; listings
can go on meanwhile (the agent answers them in order). The cookie is never logged.
"""

from __future__ import annotations

import base64
import contextlib
import itertools
import json
import logging
import queue
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol
from urllib.parse import quote

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from websockets.exceptions import ConnectionClosed, InvalidHandshake, WebSocketException
from websockets.sync.client import ClientConnection, connect

from .base import MeshError, MeshUnavailableError

log = logging.getLogger("orbit.mesh.files")
# The websockets library logs the request line (with the relay cookie) at debug level: keep it quiet.
_WIRE_LOG = logging.getLogger("orbit.mesh.files.wire")
_WIRE_LOG.setLevel(logging.WARNING)

FileKind = Literal["drive", "folder", "file"]
FilesErrorCode = Literal[
    "offline", "consent_denied", "ended", "not_found", "access_denied", "busy", "timeout", "failed", "too_large"
]

CONNECT_TIMEOUT = 20.0  # seconds for MeshCentral to say the agent connected (it gives up itself after 15 s)
CALL_TIMEOUT = 30.0  # seconds the PC has to answer one command
# The Allow prompt waits 60 s (infra/meshcentral/config.json consentMessages.consentTimeout, request 99), then
# MeshCentral denies it; a little more here for slow PCs.
CONSENT_TIMEOUT = 75.0
CHUNK = 65536  # upload frame size (MeshCentral's own page sends 64 KiB)
UPLOAD_WINDOW = 16  # upload frames sent before the first "uploadack" (meshctrl.js uses 16)
DOWNLOAD_WINDOW = 16  # download blocks asked for ahead (16 x 16 KiB)
BLOCK = 16380  # the agent's download block (without the 4-byte header)
MAX_FRAME = 4 * 1024 * 1024
CTRL_CHANNEL = "102938"
FILES_PROTOCOL = 5
SHARE_FILES_BIT = 4  # createDeviceShareLink "p" for files
RIGHT_REMOTE_CONTROL = 8

OFFLINE_TEXT = "The PC's MeshCentral agent did not join the file session: the PC may be off or its agent not connected"
ENDED_TEXT = "The file session with the PC ended (the PC went off, or the session time ran out). Reconnect to go on."
DENIED_TEXT = "The person at the PC did not allow access to the files (or nobody was there to click Allow in time)"
TIMEOUT_TEXT = "The PC did not answer in time"
BUSY_TEXT = "Another file transfer with this PC is still running: wait for it to finish"
CANT_WRITE_TEXT = (
    "Windows did not let Orbit write this file: the folder may be protected or gone, or the file is open in a program"
)
CANT_READ_TEXT = "Windows did not let Orbit read this file: it may be open in a program, or it was moved or deleted"
WRITE_FAILED_TEXT = "The PC stopped the upload: its disk may be full, or the file was locked"
READ_FAILED_TEXT = "The PC stopped sending the file"


class FilesError(MeshError):
    """A file action the PC could not do, with a code the API turns into a status (routers/files.py)."""

    def __init__(self, code: FilesErrorCode, message: str) -> None:
        super().__init__(message)
        self.code: FilesErrorCode = code


@dataclass
class RemoteFileEntry:
    name: str
    kind: FileKind
    size: int | None = None  # bytes (files; drives: total size)
    modified: datetime | None = None
    free: int | None = None  # drives: free bytes
    drive_type: str | None = None  # drives: what the agent says ("FIXED", "REMOVABLE", "NETWORK", "CDROM", ...)


class UploadStream(Protocol):
    def write(self, data: bytes) -> None: ...

    def finish(self) -> None: ...

    def cancel(self) -> None: ...


class DownloadStream(Protocol):
    def chunks(self) -> Iterator[bytes]: ...

    def close(self) -> None: ...


class FilesChannel(Protocol):
    """One open file session with one PC. Paths are in the agent's form: "" = the drives (Windows), "C:/Users/x"
    (forward slashes), "/home/x" on Linux (app/remote_files.py to_agent)."""

    share_id: str | None
    expires_at: datetime

    def ls(self, path: str, *, timeout: float | None = None) -> list[RemoteFileEntry] | None:
        """The folder's content; None when the folder is missing or the PC may not read it."""
        ...

    def mkdir(self, path: str) -> None: ...

    def rename(self, folder: str, old: str, new: str) -> None: ...

    def delete(self, folder: str, names: list[str], recursive: bool) -> None: ...

    def upload(self, folder: str, name: str, size: int) -> UploadStream: ...

    def download(self, path: str) -> DownloadStream: ...

    def alive(self) -> bool: ...

    def close(self) -> None: ...


# ---- cookies and listings -----------------------------------------------------------------------------------------


def encode_cookie(key: bytes, payload: dict[str, Any], *, now: float | None = None) -> str:
    """MeshCentral's encodeCookie: AES-256-GCM, base64(iv + tag + ciphertext) with "+" -> "@" and "/" -> "$"."""
    body = {**payload, "time": int(time.time() if now is None else now)}
    iv = secrets.token_bytes(12)
    sealed = AESGCM(key[:32]).encrypt(iv, json.dumps(body, separators=(",", ":")).encode(), None)
    raw = base64.b64encode(iv + sealed[-16:] + sealed[:-16]).decode("ascii")
    return raw.replace("+", "@").replace("/", "$")


def relay_cookie(
    key: bytes,
    *,
    user_id: str,
    node_id: str,
    share_id: str,
    consent_flags: int,
    guest_name: str,
    expires_at: datetime,
    now: float | None = None,
) -> str:
    """The relay cookie MeshCentral's sharing page gets for a files share (webserver.js handleSharingRequestEx):
    the share's creator, the device, files only, the share's consent flags and guest name, and the share's end in
    milliseconds (MeshCentral closes the relay then)."""
    parts = user_id.split("/")
    domain = parts[1] if len(parts) >= 3 else ""
    payload = {
        "userid": user_id,
        "domainid": domain,
        "nid": node_id,
        "p": SHARE_FILES_BIT,
        "gn": guest_name,
        "cf": int(consent_flags),
        "r": RIGHT_REMOTE_CONTROL,
        "pid": share_id,
        "expire": int(expires_at.timestamp() * 1000),
    }
    return encode_cookie(key, payload, now=now)


def _when(value: Any) -> datetime | None:
    """The agent's file time: an ISO string (a JSON Date), or a number (seconds or milliseconds)."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        seconds = value / 1000 if value > 10**11 else value
        try:
            return datetime.fromtimestamp(seconds, UTC).replace(microsecond=0)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00")
        try:
            t = datetime.fromisoformat(text)
        except ValueError:
            return None
        return (t if t.tzinfo else t.replace(tzinfo=UTC)).astimezone(UTC).replace(microsecond=0)
    return None


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return max(0, int(value))


def parse_entries(items: Any) -> list[RemoteFileEntry]:
    """The agent's `dir` list as entries (unknown shapes are skipped)."""
    out: list[RemoteFileEntry] = []
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        name = it.get("n")
        if not isinstance(name, str) or not name or name in (".", ".."):
            continue
        t = it.get("t")
        if t == 1:
            drive = name.rstrip("\\/")
            dt = it.get("dt")
            out.append(
                RemoteFileEntry(
                    name=drive or name,
                    kind="drive",
                    size=_int(it.get("s")) or None,
                    free=_int(it.get("f")),
                    drive_type=str(dt)[:20] if isinstance(dt, str | int) and str(dt) else None,
                )
            )
        elif t == 2:
            out.append(RemoteFileEntry(name=name, kind="folder", modified=_when(it.get("d"))))
        elif t == 3:
            out.append(RemoteFileEntry(name=name, kind="file", size=_int(it.get("s")), modified=_when(it.get("d"))))
    return out


def _drain(q: queue.Queue[Any]) -> None:
    with contextlib.suppress(queue.Empty):
        while True:
            q.get_nowait()


# ---- the relay session ----------------------------------------------------------------------------------------


_EMPTY = object()
UPLOAD_ACTIONS = frozenset({"uploadstart", "uploadack", "uploaddone", "uploaderror", "uploadcancel"})


class RelayFiles:
    """A FilesChannel over one meshrelay.ashx WebSocket. A reader thread sorts what the PC sends: listing replies by
    request id, upload answers and download blocks into their own queues, control messages (consent, ping)."""

    def __init__(
        self,
        url: str,
        *,
        share_id: str | None,
        expires_at: datetime,
        connect_timeout: float = CONNECT_TIMEOUT,
        call_timeout: float = CALL_TIMEOUT,
        consent_timeout: float = CONSENT_TIMEOUT,
        on_close: Callable[[], None] | None = None,
        secret: str = "",
    ) -> None:
        self._url = url
        self.share_id = share_id
        self.expires_at = expires_at
        self.connect_timeout = connect_timeout
        self.call_timeout = call_timeout
        self.consent_timeout = consent_timeout
        self._on_close = on_close
        self._secret = secret
        self._ws: ClientConnection | None = None
        self._send_lock = threading.Lock()
        self._transfer = threading.Lock()
        self._replies: dict[int, queue.Queue[Any]] = {}
        self._replies_lock = threading.Lock()
        self._upload_q: queue.Queue[Any] = queue.Queue()
        self._download_q: queue.Queue[Any] = queue.Queue()
        self._closed = threading.Event()
        self._close_lock = threading.Lock()
        self._close_done = False
        self._waiting_consent = False
        self._denied: str | None = None
        self._ids = itertools.count(1)
        self._reader: threading.Thread | None = None

    # -- connect

    def _clean(self, exc: BaseException) -> str:
        text = str(exc)
        if self._secret:
            text = text.replace(quote(self._secret, safe=""), "***").replace(self._secret, "***")
        return text[:200]

    def connect(self) -> None:
        try:
            ws = connect(
                self._url,
                open_timeout=self.connect_timeout,
                close_timeout=2,
                max_size=MAX_FRAME,
                compression=None,
                proxy=None,
                logger=_WIRE_LOG,
                user_agent_header="Orbit",
            )
        except TimeoutError as exc:
            raise MeshUnavailableError("MeshCentral did not answer in time (is it running?)") from exc
        # "from None": the original exception can carry the request line with the cookie.
        except InvalidHandshake as exc:
            raise MeshUnavailableError(f"MeshCentral refused the file session ({self._clean(exc)})") from None
        except (OSError, WebSocketException) as exc:
            reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else self._clean(exc)
            raise MeshUnavailableError(f"Can't reach MeshCentral for the file session: {reason}") from None
        self._ws = ws
        deadline = time.monotonic() + self.connect_timeout
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise FilesError("offline", OFFLINE_TEXT)
                try:
                    raw = ws.recv(timeout=remaining)
                except TimeoutError as exc:
                    raise FilesError("offline", OFFLINE_TEXT) from exc
                except ConnectionClosed as exc:
                    raise FilesError("offline", OFFLINE_TEXT) from exc
                text = raw if isinstance(raw, str) else raw.decode("utf-8", "replace")
                if text in ("c", "cr"):  # the agent is there ("cr": MeshCentral records the session)
                    break
            ws.send(str(FILES_PROTOCOL))
        except BaseException:
            with contextlib.suppress(Exception):
                ws.close()
            self._closed.set()
            raise
        self._reader = threading.Thread(target=self._read_loop, name="orbit-files-relay", daemon=True)
        self._reader.start()

    # -- reading

    def _read_loop(self) -> None:
        ws = self._ws
        assert ws is not None
        try:
            while True:
                self._dispatch(ws.recv())
        except ConnectionClosed:
            pass
        except Exception:  # a broken socket; waiters see the session as ended
            log.debug("file relay reader stopped", exc_info=True)
        finally:
            self._closed.set()
            self._wake_all()

    def _wake_all(self) -> None:
        with self._replies_lock:
            waiting = list(self._replies.values())
        for q in [*waiting, self._upload_q, self._download_q]:
            q.put(None)

    def _dispatch(self, raw: str | bytes) -> None:
        if isinstance(raw, str):
            self._message(raw)
        elif raw[:1] == b"{":
            self._message(raw.decode("utf-8", "replace"))
        else:
            self._download_q.put(("data", bytes(raw)))

    def _message(self, text: str) -> None:
        try:
            m = json.loads(text)
        except ValueError:
            return
        if not isinstance(m, dict):
            return
        if str(m.get("ctrlChannel")) == CTRL_CHANNEL:
            kind = m.get("type")
            if kind == "ping":
                with contextlib.suppress(FilesError):
                    self._send_text(json.dumps({"ctrlChannel": CTRL_CHANNEL, "type": "pong"}))
            elif kind == "console":
                if m.get("msgid") == 1:
                    self._waiting_consent = True
                elif m.get("msgid") == 2:
                    self._denied = str(m.get("msg") or "denied")[:200]
                elif m.get("msg") is None:
                    self._waiting_consent = False
            return
        action = m.get("action")
        if action is None and "dir" in m:  # a listing: getDirectoryInfo() answers {path, dir, reqid}, no action
            rid = m.get("reqid")
            with self._replies_lock:
                q = self._replies.get(rid) if isinstance(rid, int) else None
            if q is not None:
                q.put(m)
        elif action in UPLOAD_ACTIONS:
            self._upload_q.put(m)
        elif action == "download":
            self._download_q.put(("ctl", m))

    def _ended(self) -> FilesError:
        if self._denied is not None:
            return FilesError("consent_denied", DENIED_TEXT)
        return FilesError("ended", ENDED_TEXT)

    def _wait(self, q: queue.Queue[Any], timeout: float) -> Any:
        """The next item from `q`. While the person at the PC is asked to allow access, the wait is the consent
        time instead (the agent holds every command until then)."""
        deadline = time.monotonic() + timeout
        consent_deadline: float | None = None
        while True:
            try:
                item = q.get(timeout=0.2)
            except queue.Empty:
                item = _EMPTY
            if item is not _EMPTY and item is not None:
                return item
            if self._closed.is_set() and q.empty():
                raise self._ended()
            now = time.monotonic()
            if self._waiting_consent:
                if consent_deadline is None:
                    consent_deadline = now + self.consent_timeout
                if now > consent_deadline:
                    raise FilesError("consent_denied", DENIED_TEXT)
                continue
            if consent_deadline is not None:  # just allowed: the normal wait starts again
                consent_deadline = None
                deadline = now + timeout
            if now > deadline:
                raise FilesError("timeout", TIMEOUT_TEXT)

    # -- sending

    def _send_text(self, text: str) -> None:
        self._send(text)

    def _send_json(self, message: dict[str, Any]) -> None:
        self._send(json.dumps(message, separators=(",", ":"), ensure_ascii=False))

    def _send(self, data: str | bytes) -> None:
        ws = self._ws
        if ws is None or self._closed.is_set():
            raise self._ended()
        try:
            with self._send_lock:
                ws.send(data)
        except (ConnectionClosed, OSError) as exc:
            self._closed.set()
            raise self._ended() from exc

    # -- FilesChannel

    def alive(self) -> bool:
        return self._ws is not None and not self._closed.is_set()

    def ls(self, path: str, *, timeout: float | None = None) -> list[RemoteFileEntry] | None:
        rid = next(self._ids)
        q: queue.Queue[Any] = queue.Queue()
        with self._replies_lock:
            self._replies[rid] = q
        try:
            self._send_json({"action": "ls", "reqid": rid, "path": path})
            reply = self._wait(q, timeout or self.call_timeout)
        finally:
            with self._replies_lock:
                self._replies.pop(rid, None)
        items = reply.get("dir")
        if items is None:
            return None
        return parse_entries(items)

    def mkdir(self, path: str) -> None:
        self._send_json({"action": "mkdir", "reqid": next(self._ids), "path": path})

    def rename(self, folder: str, old: str, new: str) -> None:
        self._send_json({"action": "rename", "reqid": next(self._ids), "path": folder, "oldname": old, "newname": new})

    def delete(self, folder: str, names: list[str], recursive: bool) -> None:
        self._send_json(
            {"action": "rm", "reqid": next(self._ids), "path": folder, "delfiles": list(names), "rec": bool(recursive)}
        )

    def _take_transfer(self) -> None:
        if not self._transfer.acquire(blocking=False):
            raise FilesError("busy", BUSY_TEXT)

    def upload(self, folder: str, name: str, size: int) -> _RelayUpload:
        self._take_transfer()
        try:
            _drain(self._upload_q)
            rid = next(self._ids)
            self._send_json({"action": "upload", "reqid": rid, "path": folder, "name": name, "size": int(size)})
            while True:
                m = self._wait(self._upload_q, self.call_timeout)
                if m.get("action") == "uploadstart":
                    break
                if m.get("action") == "uploaderror":
                    raise FilesError("access_denied", CANT_WRITE_TEXT)
        except BaseException:
            self._transfer.release()
            raise
        return _RelayUpload(self, rid)

    def download(self, path: str) -> _RelayDownload:
        self._take_transfer()
        try:
            _drain(self._download_q)
            did = secrets.token_hex(6)
            self._send_json({"action": "download", "sub": "start", "id": did, "path": path})
            while True:
                kind, m = self._wait(self._download_q, self.call_timeout)
                if kind != "ctl" or m.get("id") != did:
                    continue  # a late block of an earlier download
                if m.get("sub") == "start":
                    break
                if m.get("sub") == "cancel":
                    raise FilesError("access_denied", CANT_READ_TEXT)
        except BaseException:
            self._transfer.release()
            raise
        return _RelayDownload(self, did)

    def close(self) -> None:
        with self._close_lock:
            if self._close_done:
                return
            self._close_done = True
        ws = self._ws
        if ws is not None:
            with contextlib.suppress(Exception):
                ws.close()
        self._closed.set()
        self._wake_all()
        if self._on_close is not None:
            try:
                self._on_close()
            except Exception:  # removing the share is best effort; it ends by itself
                log.debug("file session clean-up failed", exc_info=True)


class _RelayUpload:
    def __init__(self, tunnel: RelayFiles, rid: int) -> None:
        self.t = tunnel
        self.rid = rid
        self.inflight = 0
        self.sent = 0
        self._released = False

    def _release(self) -> None:
        if not self._released:
            self._released = True
            self.t._transfer.release()

    def _take(self) -> dict[str, Any]:
        m: dict[str, Any] = self.t._wait(self.t._upload_q, self.t.call_timeout)
        if m.get("action") == "uploaderror":
            raise FilesError("failed", WRITE_FAILED_TEXT)
        if m.get("action") == "uploadack":
            self.inflight = max(0, self.inflight - 1)
        return m

    def write(self, data: bytes) -> None:
        view = memoryview(data)
        for start in range(0, len(view), CHUNK):
            piece = bytes(view[start : start + CHUNK])
            while self.inflight >= UPLOAD_WINDOW:
                self._take()
            # A frame starting with 0x00 or "{" would be read as an escape or a JSON command: one 0x00 in front.
            frame = b"\x00" + piece if piece[0] in (0, 123) else piece
            self.t._send(frame)
            self.inflight += 1
            self.sent += len(piece)

    def finish(self) -> None:
        try:
            while self.inflight > 0:
                self._take()
            self.t._send_json({"action": "uploaddone", "reqid": self.rid})
            while self._take().get("action") != "uploaddone":
                pass
        finally:
            self._release()

    def cancel(self) -> None:
        """Stops the upload; the PC deletes the part it wrote."""
        try:
            self.t._send_json({"action": "uploadcancel", "reqid": self.rid})
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                m = self.t._wait(self.t._upload_q, max(0.2, deadline - time.monotonic()))
                if m.get("action") in ("uploadcancel", "uploaderror"):
                    break
        except FilesError:
            pass
        finally:
            self._release()


class _RelayDownload:
    def __init__(self, tunnel: RelayFiles, did: str) -> None:
        self.t = tunnel
        self.did = did
        self.done = False
        self._released = False

    def _ack(self, sub: str = "ack") -> None:
        self.t._send_json({"action": "download", "sub": sub, "id": self.did})

    def chunks(self) -> Iterator[bytes]:
        try:
            self._ack("startack")
            for _ in range(DOWNLOAD_WINDOW - 1):
                self._ack()
            while True:
                kind, m = self.t._wait(self.t._download_q, self.t.call_timeout)
                if kind == "ctl":
                    if m.get("id") == self.did and m.get("sub") == "cancel":
                        raise FilesError("failed", READ_FAILED_TEXT)
                    continue
                block: bytes = m
                if len(block) < 4:
                    continue
                last = bool(block[3] & 1)
                if not last:
                    self._ack()
                if len(block) > 4:
                    yield block[4:]
                if last:
                    self.done = True
                    return
        finally:
            self.close()

    def close(self) -> None:
        if self._released:
            return
        self._released = True
        if not self.done:
            with contextlib.suppress(FilesError):
                self._ack("stop")
        self.t._transfer.release()
