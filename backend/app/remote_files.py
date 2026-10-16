"""Orbit's file explorer (Remote -> Files): the file sessions, path rules and the quick folders.

A file session (FilesSession) is one MeshCentral relay tunnel to one PC (app/mesh/files.py) for one Orbit user. It
is opened once ("Confirm it's you", the PC's consent mode, one Allow prompt when the mode is "prompt") and then used
by every list / upload / download / rename / delete call until it is closed, idle for IDLE_MINUTES, or its share
ends (remote.session_minutes). Sessions live in this server process only (Orbit runs one backend process); a backend
restart ends them and the page offers "Reconnect".

Paths as the API shows them: Windows "C:\\Users\\sujeet" ("" = the drive list, "C:\\" = a drive), Linux "/home/x"
("/" = the root). The agent gets forward slashes ("C:/Users/sujeet"), like MeshCentral's own file page sends.
"""

from __future__ import annotations

import contextlib
import logging
import re
import secrets
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .mesh.files import FilesChannel, FilesError, RemoteFileEntry
from .models import Device, LogonEvent, RdpSession
from .timeutil import as_utc, utcnow

log = logging.getLogger("orbit.files")

OsKind = Literal["windows", "linux"]

IDLE_MINUTES = 10  # a session nobody used for this long is closed
MAX_SESSIONS_PER_USER = 3  # the oldest of a user's sessions closes when a 4th opens
MAX_SESSIONS = 30  # on the whole server
MAX_UPLOAD_BYTES = 2 * 1024**3  # 2 GiB per file
MAX_PATH = 1024
MAX_NAME = 255
SWEEP_SECONDS = 30.0

WINDOWS_BAD_CHARS = set('<>:"/\\|?*')
WINDOWS_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
_DRIVE = re.compile(r"^([A-Za-z]):$")
# Profile folders under C:\Users that are no person's.
SYSTEM_PROFILES = {"public", "default", "default user", "all users", "defaultapppool", "wdagutilityaccount"}
STANDARD_FOLDERS = ("Desktop", "Documents", "Downloads")
MAX_PLACE_USERS = 4


class PathError(ValueError):
    """A path or name the explorer refuses (the message is shown as is)."""


# ---- paths --------------------------------------------------------------------------------------------------------


def root_of(os_kind: OsKind) -> str:
    return "/" if os_kind == "linux" else ""


def _has_control(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def normalize(os_kind: OsKind, path: str | None) -> str:
    """The canonical form of a path the user typed or clicked. PathError when it isn't one."""
    raw = (path or "").strip()
    if len(raw) > MAX_PATH:
        raise PathError("This path is too long")
    if _has_control(raw):
        raise PathError("This path has characters a path can't have")
    if os_kind == "linux":
        if raw in ("", "/"):
            return "/"
        if not raw.startswith("/"):
            raise PathError("A Linux path starts with / (for example /home)")
        parts = [p for p in raw.split("/") if p]
        if any(p in (".", "..") for p in parts):
            raise PathError("Use the folder names (. and .. are not allowed)")
        return "/" + "/".join(parts)
    text = raw.replace("/", "\\")
    if text in ("", "\\"):
        return ""
    parts = [p for p in text.split("\\") if p]
    m = _DRIVE.match(parts[0]) if parts else None
    if m is None or text.startswith("\\\\"):
        raise PathError("A Windows path starts with a drive letter, for example C:\\Users")
    drive = f"{m.group(1).upper()}:"
    rest = parts[1:]
    for p in rest:
        if p in (".", "..") or any(ch in WINDOWS_BAD_CHARS for ch in p):
            raise PathError(f'"{p}" is not a valid folder name')
    return drive + "\\" + "\\".join(rest)


def to_agent(os_kind: OsKind, path: str) -> str:
    """The path in the form the agent wants (forward slashes; "" stays the drive list)."""
    if os_kind == "linux":
        return path or "/"
    return path.replace("\\", "/")


def parent(os_kind: OsKind, path: str) -> str | None:
    """The folder above; None at the top ("" on Windows, "/" on Linux)."""
    if os_kind == "linux":
        if path in ("", "/"):
            return None
        cut = path.rstrip("/").rfind("/")
        return path[:cut] or "/"
    if path == "":
        return None
    if re.fullmatch(r"[A-Z]:\\", path):
        return ""
    cut = path.rstrip("\\").rfind("\\")
    head = path[:cut]
    return head + "\\" if re.fullmatch(r"[A-Z]:", head) else head


def join(os_kind: OsKind, folder: str, name: str) -> str:
    if os_kind == "linux":
        return ("" if folder == "/" else folder.rstrip("/")) + "/" + name
    if folder == "":  # a drive in the drive list: "C:" -> "C:\"
        return name.rstrip("\\/") + "\\"
    return folder.rstrip("\\") + "\\" + name


def base_name(os_kind: OsKind, path: str) -> str:
    sep = "/" if os_kind == "linux" else "\\"
    return path.rstrip(sep).rsplit(sep, 1)[-1]


def is_top(os_kind: OsKind, path: str) -> bool:
    """The drive list (Windows) or the root (Linux): nothing can be created, renamed or deleted there on Windows."""
    return path == root_of(os_kind)


def check_name(os_kind: OsKind, name: str | None, *, new: bool) -> str:
    """A file or folder name. `new`: a name Orbit will create (stricter on Windows: no reserved names, no trailing
    dot or space). PathError with a plain reason otherwise."""
    value = (name or "").strip() if new else (name or "")
    if not value:
        raise PathError("Type a name")
    if len(value) > MAX_NAME:
        raise PathError("This name is too long (at most 255 characters)")
    if value in (".", "..") or _has_control(value):
        raise PathError(f'"{value}" can\'t be used as a name')
    if os_kind == "linux":
        if "/" in value:
            raise PathError("A name can't contain /")
        return value
    if "\\" in value or "/" in value:
        raise PathError("A name can't contain \\ or /")
    if new:
        bad = sorted({ch for ch in value if ch in WINDOWS_BAD_CHARS})
        if bad:
            raise PathError(f"A name can't contain {' '.join(bad)}")
        if value.endswith((".", " ")):
            raise PathError("A name can't end with a dot or a space")
        if value.split(".", 1)[0].lower() in WINDOWS_RESERVED:
            raise PathError(f'Windows keeps "{value}" for itself: pick another name')
    return value


def same_name(os_kind: OsKind, a: str, b: str) -> bool:
    return a == b if os_kind == "linux" else a.lower() == b.lower()


def find(entries: Sequence[RemoteFileEntry], os_kind: OsKind, name: str) -> RemoteFileEntry | None:
    exact = next((e for e in entries if e.name == name), None)
    if exact is not None or os_kind == "linux":
        return exact
    return next((e for e in entries if e.name.lower() == name.lower()), None)


def sort_entries(entries: Sequence[RemoteFileEntry]) -> list[RemoteFileEntry]:
    """Drives and folders first, then by name (no case)."""
    rank = {"drive": 0, "folder": 1, "file": 2}
    return sorted(entries, key=lambda e: (rank.get(e.kind, 3), e.name.lower(), e.name))


def content_disposition(name: str) -> str:
    """attachment; filename="<ASCII fallback>"; filename*=UTF-8''<the real name> (RFC 6266)."""
    from urllib.parse import quote

    ascii_name = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\' else "_" for ch in name) or "download"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name, safe='')}"


# ---- quick folders ----------------------------------------------------------------------------------------------


@dataclass
class PlaceGroup:
    user: str
    signed_in: bool
    home: str  # the profile folder (display path)
    folders: list[tuple[str, str]] = field(default_factory=list)  # (label, display path)


def _bare_user(name: str) -> str:
    """The bare user name: "OFFICE\\sujeet" / "sujeet@office" -> "sujeet"."""
    n = name.strip().split("\\")[-1].split("@")[0]
    return n.strip()


def signed_in_users(db: Session, device: Device, *, days: int = 7) -> list[tuple[str, bool]]:
    """People who use this device, newest first: (username, signed in now). Signed in now = an open Remote Desktop
    session on it; then logons of the last `days` days (Windows logon history), then its assigned user."""
    out: dict[str, bool] = {}
    for (username,) in db.execute(
        select(RdpSession.username)
        .where(RdpSession.server_id == device.id, RdpSession.ended_at.is_(None))
        .order_by(RdpSession.logon_at.desc())
    ):
        name = _bare_user(username or "")
        if name and name.lower() not in {k.lower() for k in out}:
            out[name] = True
    since = utcnow() - timedelta(days=days)
    for (username,) in db.execute(
        select(LogonEvent.username)
        .where(LogonEvent.device_id == device.id, LogonEvent.event == "logon", LogonEvent.at >= since)
        .order_by(LogonEvent.at.desc())
        .limit(200)
    ):
        name = _bare_user(username or "")
        if not name or name.endswith("$") or name.lower() in {"system", "local service", "network service"}:
            continue
        if name.lower() not in {k.lower() for k in out}:
            out[name] = False
    if device.assigned_user:
        name = _bare_user(device.assigned_user)
        if name and " " not in name and name.lower() not in {k.lower() for k in out}:
            out[name] = False
    return list(out.items())


def match_profiles(
    profiles: Sequence[RemoteFileEntry], users: Sequence[tuple[str, bool]], limit: int = MAX_PLACE_USERS
) -> list[tuple[str, str, bool]]:
    """(user, profile folder name, signed in) for the users whose profile folder is there: "sujeet" or
    "sujeet.OFFICE" (Windows adds the domain or PC name when the name was taken). Without any match: the most
    recently changed real profiles (not signed in)."""
    folders = [p for p in profiles if p.kind == "folder" and p.name.lower() not in SYSTEM_PROFILES]
    found: list[tuple[str, str, bool]] = []
    used: set[str] = set()
    for user, now in users:
        u = user.lower()
        match = next((f for f in folders if f.name.lower() == u), None) or next(
            (f for f in folders if f.name.lower().startswith(u + ".")), None
        )
        if match is not None and match.name not in used:
            used.add(match.name)
            found.append((user, match.name, now))
        if len(found) >= limit:
            break
    if found:
        return found
    recent = sorted(folders, key=_sort_key_modified, reverse=True)
    return [(f.name, f.name, False) for f in recent[: min(limit, 3)]]


def _sort_key_modified(e: RemoteFileEntry) -> float:
    return e.modified.timestamp() if e.modified else 0.0


def build_places(channel: FilesChannel, os_kind: OsKind, users: Sequence[tuple[str, bool]]) -> list[PlaceGroup]:
    """The quick folders: Desktop, Documents and Downloads of the people who use the PC, when their profile folder
    is found (C:\\Users on Windows, /home on Linux). Best effort: a folder the PC can't list just gives fewer."""
    homes = "C:\\Users" if os_kind == "windows" else "/home"
    try:
        profiles = channel.ls(to_agent(os_kind, homes)) or []
    except FilesError as exc:  # quick folders never stop the explorer from opening, a dead session does
        if exc.code in ("ended", "consent_denied"):
            raise
        log.debug("quick folders: could not list %s", homes, exc_info=True)
        return []
    profiles = sorted(profiles, key=_sort_key_modified, reverse=True)
    groups: list[PlaceGroup] = []
    for user, folder, now in match_profiles(profiles, users):
        home = join(os_kind, homes, folder)
        try:
            inside = channel.ls(to_agent(os_kind, home)) or []
        except FilesError as exc:
            if exc.code in ("ended", "consent_denied"):
                raise
            inside = []
        g = PlaceGroup(user=user, signed_in=now, home=home)
        for label in STANDARD_FOLDERS:
            e = find(inside, os_kind, label)
            if e is not None and e.kind == "folder":
                g.folders.append((label, join(os_kind, home, e.name)))
        groups.append(g)
    return groups


# ---- sessions ---------------------------------------------------------------------------------------------------


class SessionGoneError(Exception):
    """The session ended (closed, idle, its time ran out, or the PC went away)."""


class SessionNotYoursError(Exception):
    """Another user's session, or one for another device."""


class TooManySessionsError(Exception):
    pass


@dataclass
class FilesSession:
    id: str
    user_id: int
    device_id: int
    hostname: str
    os_kind: OsKind
    channel: FilesChannel
    consent: str
    opened_at: datetime
    expires_at: datetime
    last_used: float = field(default_factory=time.monotonic)
    busy: int = 0  # transfers running now (a running transfer is never idle)
    # Folder work of this session (app/remote_folders.py): .zip downloads (ZipJob) and folder uploads (FolderUpload).
    zips: dict[str, Any] = field(default_factory=dict)
    folder_uploads: dict[str, Any] = field(default_factory=dict)
    # Request 99: when this session last put a "copied from this PC" message on the PC (monotonic; 0 = never).
    copy_notice_at: float = 0.0

    def touch(self) -> None:
        self.last_used = time.monotonic()

    def idle_seconds(self, now: float | None = None) -> float:
        return 0.0 if self.busy else (now or time.monotonic()) - self.last_used

    def seconds_left(self) -> int:
        """Until MeshCentral ends the session (expires_at)."""
        return max(0, int((as_utc(self.expires_at) - utcnow()).total_seconds()))

    def end_jobs(self) -> None:
        """The session is closing: a running .zip stops (its stream completes its audit entry), one that was asked
        for but never started is audited as not started, and an unfinished folder upload writes its audit entry."""
        for job in list(self.zips.values()):
            with contextlib.suppress(Exception):
                job.expire()
        for up in list(self.folder_uploads.values()):
            with contextlib.suppress(Exception):
                up.finish("session_ended")
        self.folder_uploads.clear()


class FilesSessions:
    """The open file sessions of this server process. A background thread closes idle and ended ones."""

    def __init__(self, idle_minutes: float = IDLE_MINUTES) -> None:
        self.idle_seconds = idle_minutes * 60
        self._items: dict[str, FilesSession] = {}
        self._lock = threading.Lock()
        self._sweeper: threading.Thread | None = None
        self._stop = threading.Event()

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)

    def new_id(self) -> str:
        return secrets.token_urlsafe(18)

    def room_for(self, user_id: int) -> None:
        """TooManySessionsError when the server is full (a user's own oldest session makes room for them instead)."""
        self.sweep()
        with self._lock:
            mine = [s for s in self._items.values() if s.user_id == user_id]
            if len(self._items) >= MAX_SESSIONS and not mine:
                raise TooManySessionsError

    def add(self, session: FilesSession) -> list[FilesSession]:
        """Registers the session; returns the user's sessions closed to make room (oldest first)."""
        evicted: list[FilesSession] = []
        with self._lock:
            mine = sorted((s for s in self._items.values() if s.user_id == session.user_id), key=lambda s: s.opened_at)
            while len(mine) >= MAX_SESSIONS_PER_USER or (len(self._items) >= MAX_SESSIONS and mine):
                old = mine.pop(0)
                self._items.pop(old.id, None)
                evicted.append(old)
            self._items[session.id] = session
            self._start_sweeper()
        for old in evicted:
            _close_quietly(old)
        return evicted

    def get(self, session_id: str, user_id: int, device_id: int) -> FilesSession:
        with self._lock:
            s = self._items.get(session_id)
        if s is None:
            raise SessionGoneError
        if s.user_id != user_id or s.device_id != device_id:
            raise SessionNotYoursError
        if not self._usable(s):
            self.remove(session_id)
            raise SessionGoneError
        return s

    def remove(self, session_id: str) -> FilesSession | None:
        with self._lock:
            s = self._items.pop(session_id, None)
        if s is not None:
            _close_quietly(s)
        return s

    def _usable(self, s: FilesSession, now: float | None = None) -> bool:
        if not s.channel.alive():
            return False
        if utcnow() >= as_utc(s.expires_at):
            return False
        return s.idle_seconds(now) < self.idle_seconds

    def sweep(self) -> int:
        """Closes ended, expired and idle sessions; returns how many."""
        now = time.monotonic()
        with self._lock:
            gone = [s for s in self._items.values() if not self._usable(s, now)]
            for s in gone:
                self._items.pop(s.id, None)
        for s in gone:
            _close_quietly(s)
        return len(gone)

    def close_all(self) -> None:
        with self._lock:
            items = list(self._items.values())
            self._items.clear()
        self._stop.set()
        for s in items:
            _close_quietly(s)

    def _start_sweeper(self) -> None:
        if self._sweeper is not None and self._sweeper.is_alive():
            return
        self._stop.clear()
        self._sweeper = threading.Thread(target=self._sweep_loop, name="orbit-files-sweeper", daemon=True)
        self._sweeper.start()

    def _sweep_loop(self) -> None:
        while not self._stop.wait(SWEEP_SECONDS):
            try:
                self.sweep()
            except Exception:  # the sweeper must keep going
                log.exception("file session sweep failed")
            with self._lock:
                if not self._items:
                    self._sweeper = None
                    return


def _close_quietly(s: FilesSession) -> None:
    s.end_jobs()
    with contextlib.suppress(Exception):
        s.channel.close()


_REGISTRY_LOCK = threading.Lock()


def sessions_for(app: Any) -> FilesSessions:
    """The app's file sessions (made on first use)."""
    with _REGISTRY_LOCK:
        reg = getattr(app.state, "files_sessions", None)
        if reg is None:
            reg = FilesSessions()
            app.state.files_sessions = reg
        return reg  # type: ignore[no-any-return]
