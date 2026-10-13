"""Folders in Orbit's file explorer (Remote -> Files): a folder (or a pick of files and folders) downloaded as one
.zip, and a folder uploaded with everything in it. The endpoints are in routers/files.py.

Download as .zip: Orbit first walks the picked folders through the file session (plan_zip), counting files and bytes
against MAX_FOLDER_FILES and MAX_FOLDER_BYTES, so a pick that is too big is refused before anything moves. Then it
builds the .zip while it reads the files one by one through the same MeshCentral tunnel (stream_zip) and streams it
to the browser. Nothing is written on the PC: MeshCentral's agent can zip on the PC itself, but that leaves a
temporary file in the PC's temp folder (deleted only when the agent restarts), needs free disk space there, and
reads every byte twice. Files the PC can't read are left out and listed in _skipped.txt inside the .zip.

Upload a folder: the browser sends the tree (relative paths and sizes). check_tree lists only the folders that are
already on the PC to find files that are there (the browser asks once: replace all, skip them, or cancel) and
clashes (a file where a folder goes, or the other way round). make_folders creates the missing folders, then the
files go one by one through the normal upload with the batch id (FolderUpload), and one audit entry sums the whole
folder up when the browser says it is finished, or when the session ends first.
"""

from __future__ import annotations

import logging
import secrets
import threading
import time
import zipfile
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from .market_hours import IST
from .mesh.files import DownloadStream, FilesChannel, FilesError, RemoteFileEntry
from .remote_files import (
    MAX_PATH,
    MAX_UPLOAD_BYTES,
    OsKind,
    PathError,
    base_name,
    check_name,
    find,
    join,
    parent,
    sort_entries,
    to_agent,
)
from .timeutil import utcnow

log = logging.getLogger("orbit.files")

MAX_FOLDER_FILES = 5000  # files in one .zip or one folder upload
MAX_FOLDER_BYTES = 2 * 1024**3  # bytes in one .zip or one folder upload (2 GiB)
MAX_FOLDERS = 10_000  # folders looked into (a .zip) or made (an upload) in one go
MAX_DEPTH = 64  # folders inside each other (a link that points back at its own folder ends here)
PLAN_SECONDS = 120.0  # time to count a pick's files before Orbit gives up
KEEP_SECONDS = 300.0  # a planned .zip nobody fetched, or a finished one, is forgotten after this
BUSY_WAIT_SECONDS = 30.0  # a .zip waits this long for another transfer on the same session to end
ZIP_LEVEL = 1  # deflate level: the PC's tunnel is the bottleneck, so keep Orbit's CPU use low
SKIPPED_NAME = "_skipped.txt"
MAX_JOBS = 4  # .zip downloads and folder uploads a session keeps at once

ZipState = Literal["ready", "running", "done", "failed", "cancelled"]
UploadMode = Literal["replace", "skip"]

CANT_LIST = "could not be opened (no access, or it was moved)"
TOO_DEEP = "left out: too many folders inside each other"
CANT_READ = "could not be read (open in a program, or no access)"
NO_ANSWER = "the PC did not answer in time"
CUT_SHORT = "incomplete: the PC stopped sending it after {sent} (the copy in this .zip is cut short)"


class LimitError(Exception):
    """Over a folder limit; the message says which one and what to do."""


class ZipStoppedError(Exception):
    """The .zip stopped before its end (cancelled, or the session ended): the browser must see a broken download."""


def size_text(n: int) -> str:
    """Bytes in SI units, like the dashboard: "999 B", "4.2 KB", "1.6 GB"."""
    if n < 1000:
        return f"{n} B"
    value = float(n)
    for unit in ("KB", "MB", "GB", "TB"):
        value /= 1000
        if value < 1000 or unit == "TB":
            return f"{round(value)} {unit}" if value >= 100 else f"{value:.1f} {unit}"
    return f"{n} B"  # pragma: no cover


MAX_BYTES_TEXT = "2 GB"
ONE_AT_A_TIME = "pick fewer folders, or do the folders one at a time."


def too_many_files_text(what: str, count: int | None = None) -> str:
    now = f"This has {count:,} files" if count is not None else f"This is more than {MAX_FOLDER_FILES:,} files"
    return f"{now}. At most {MAX_FOLDER_FILES:,} files {what} at once: {ONE_AT_A_TIME}"


def too_big_text(what: str, size: int | None = None) -> str:
    now = f"This is {size_text(size)}" if size is not None else f"This is more than {MAX_BYTES_TEXT}"
    return f"{now}. At most {MAX_BYTES_TEXT} {what} at once: {ONE_AT_A_TIME}"


ZIP_WHAT = "can go in one .zip"
UPLOAD_WHAT = "can be uploaded"


# ---- download as .zip: the plan ---------------------------------------------------------------------------------


@dataclass
class ZipItem:
    agent_path: str  # where the PC reads it
    arcname: str  # its name in the .zip ("Reports/Q2.pdf")
    size: int
    modified: datetime | None


@dataclass
class ZipPlan:
    folder: str  # the folder the pick was made in (display path)
    names: list[str]  # what was picked
    files: list[ZipItem] = field(default_factory=list)
    dirs: list[tuple[str, datetime | None]] = field(default_factory=list)  # ("Reports/", modified)
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (name in the .zip, why) found while counting
    bytes: int = 0

    def add_file(self, item: ZipItem) -> None:
        self.files.append(item)
        self.bytes += item.size
        if len(self.files) > MAX_FOLDER_FILES:
            raise LimitError(too_many_files_text(ZIP_WHAT))
        if self.bytes > MAX_FOLDER_BYTES:
            raise LimitError(too_big_text(ZIP_WHAT))


def _hard_stop(exc: FilesError) -> bool:
    """Errors after which nothing more can be done in this session."""
    return exc.code in ("ended", "consent_denied")


def plan_zip(
    channel: FilesChannel,
    os_kind: OsKind,
    folder: str,
    picked: Sequence[RemoteFileEntry],
    *,
    touch: Callable[[], None] = lambda: None,
    clock: Callable[[], float] = time.monotonic,
) -> ZipPlan:
    """Walks the picked files and folders (breadth first) and lists what goes in the .zip. LimitError when it is
    more than MAX_FOLDER_FILES files, MAX_FOLDER_BYTES bytes, MAX_FOLDERS folders, or takes over PLAN_SECONDS.
    A folder the PC can't list is noted for _skipped.txt; FilesError when the session ends."""
    deadline = clock() + PLAN_SECONDS
    plan = ZipPlan(folder=folder, names=[e.name for e in picked])
    todo: deque[tuple[str, str, int]] = deque()
    for e in picked:
        path = join(os_kind, folder, e.name)
        if e.kind == "file":
            plan.add_file(ZipItem(to_agent(os_kind, path), e.name, e.size or 0, e.modified))
        elif e.kind == "folder":
            plan.dirs.append((e.name + "/", e.modified))
            todo.append((path, e.name, 1))
    walked = 0
    while todo:
        path, arc, depth = todo.popleft()
        walked += 1
        if walked > MAX_FOLDERS:
            raise LimitError(
                f"This has more than {MAX_FOLDERS:,} folders. Pick fewer folders, or do the folders one at a time."
            )
        if clock() > deadline:
            raise LimitError(
                "Counting the files took too long (the folders are very big, or the PC is slow). "
                "Pick fewer folders, or do the folders one at a time."
            )
        try:
            entries = channel.ls(to_agent(os_kind, path))
        except FilesError as exc:
            if _hard_stop(exc):
                raise
            entries = None
        touch()
        if entries is None:
            plan.skipped.append((arc + "/", CANT_LIST))
            continue
        for e in sort_entries(entries):
            child = join(os_kind, path, e.name)
            child_arc = f"{arc}/{e.name}"
            if e.kind == "file":
                plan.add_file(ZipItem(to_agent(os_kind, child), child_arc, e.size or 0, e.modified))
            elif e.kind == "folder":
                if depth >= MAX_DEPTH:
                    plan.skipped.append((child_arc + "/", TOO_DEEP))
                    continue
                plan.dirs.append((child_arc + "/", e.modified))
                todo.append((child, child_arc, depth + 1))
    return plan


def zip_name(os_kind: OsKind, folder: str, picked: Sequence[RemoteFileEntry]) -> str:
    """ "Reports.zip" for one folder; "<the folder they are in>.zip" for more (or a file)."""
    if len(picked) == 1 and picked[0].kind == "folder":
        raw = picked[0].name
    else:
        raw = base_name(os_kind, folder) if folder not in ("", "/") else ""
    clean = "".join(ch for ch in raw if ch not in '<>:"/\\|?*' and ord(ch) >= 32).strip(" .")
    return f"{clean or 'files'}.zip"


# ---- download as .zip: the job and the stream --------------------------------------------------------------------


@dataclass
class ZipJob:
    id: str
    name: str  # the .zip's file name
    plan: ZipPlan
    created: float = field(default_factory=time.monotonic)
    state: ZipState = "ready"
    files_done: int = 0  # files read (put in the .zip or skipped)
    bytes_done: int = 0  # bytes read from the PC
    skipped: list[tuple[str, str]] = field(default_factory=list)
    error: str | None = None  # why it failed (plain words)
    error_code: str | None = None
    ended: float | None = None
    cancel: threading.Event = field(default_factory=threading.Event)

    def finish(self, state: ZipState, error: str | None = None, code: str | None = None) -> None:
        if self.state in ("ready", "running"):
            self.state = state
            self.error = error
            self.error_code = code
            self.ended = time.monotonic()


def new_id() -> str:
    return secrets.token_urlsafe(12)


def remember(jobs: dict[str, Any], job: Any, now: float | None = None) -> None:
    """Keeps `job` in a session's list of .zip jobs, forgetting old ones (finished, or never fetched)."""
    t = time.monotonic() if now is None else now
    for key, j in list(jobs.items()):
        ended = getattr(j, "ended", None)
        old = (ended is not None and t - ended > KEEP_SECONDS) or (j.state == "ready" and t - j.created > KEEP_SECONDS)
        if old:
            jobs.pop(key, None)
    while len(jobs) >= MAX_JOBS:
        idle = [j for j in jobs.values() if j.state != "running"] or list(jobs.values())
        oldest = min(idle, key=lambda j: j.created)
        oldest.cancel.set()
        jobs.pop(oldest.id, None)
    jobs[job.id] = job


class _Sink:
    """Where zipfile writes: the bytes are taken out after every write and sent to the browser. It has no tell(), so
    zipfile writes a streaming .zip (sizes after each file's data)."""

    def __init__(self) -> None:
        self.buf = bytearray()

    def write(self, data: bytes) -> int:
        self.buf += data
        return len(data)

    def flush(self) -> None:
        pass

    def take(self) -> bytes:
        out = bytes(self.buf)
        self.buf.clear()
        return out


def _dos_time(when: datetime | None) -> tuple[int, int, int, int, int, int]:
    """A .zip keeps local wall-clock time (the office's, IST), from 1980 on."""
    t = (when or utcnow()).astimezone(IST)
    if t.year < 1980:
        return (1980, 1, 1, 0, 0, 0)
    return (t.year, t.month, t.day, t.hour, t.minute, t.second)


def _file_info(name: str, when: datetime | None, size: int) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, _dos_time(when))
    info.compress_type = zipfile.ZIP_DEFLATED
    info._compresslevel = ZIP_LEVEL  # type: ignore[attr-defined]  # what ZipFile.open() reads for a ZipInfo
    info.file_size = size  # a size hint: zipfile picks ZIP64 headers for big files from it
    info.external_attr = 0o644 << 16
    return info


def _dir_info(name: str, when: datetime | None) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, _dos_time(when))
    info.external_attr = (0o40755 << 16) | 0x10
    info.compress_size = 0
    info.file_size = 0
    info.CRC = 0
    return info


def skipped_text(job: ZipJob, hostname: str) -> str:
    made = utcnow().astimezone(IST).strftime("%d %b %Y %H:%M")
    lines = [
        "Orbit could not put these files and folders in this .zip.",
        f"PC: {hostname}",
        f"Folder: {job.plan.folder or 'This PC'}",
        f"Made: {made} (IST)",
        "",
        *(f"{name}    {why}" for name, why in job.skipped),
        "",
    ]
    return "\r\n".join(lines)


def _skipped_entry_name(plan: ZipPlan) -> str:
    taken = {i.arcname.lower() for i in plan.files if "/" not in i.arcname}
    return SKIPPED_NAME if SKIPPED_NAME not in taken else "_skipped (Orbit).txt"


def _open_file(channel: FilesChannel, item: ZipItem, job: ZipJob) -> DownloadStream | str:
    """The PC's stream of one file, or why it is skipped. Waits a little while another transfer on this session
    runs (a download in another tab); FilesError when the session ends or stays busy."""
    give_up = time.monotonic() + BUSY_WAIT_SECONDS
    while True:
        if job.cancel.is_set():
            raise ZipStoppedError("cancelled")
        try:
            return channel.download(item.agent_path)
        except FilesError as exc:
            if exc.code == "busy" and time.monotonic() < give_up:
                time.sleep(0.25)
                continue
            if _hard_stop(exc) or exc.code == "busy":
                raise
            return NO_ANSWER if exc.code == "timeout" else CANT_READ


def stream_zip(
    job: ZipJob,
    channel: FilesChannel,
    *,
    hostname: str,
    touch: Callable[[], None] = lambda: None,
) -> Iterator[bytes]:
    """The .zip, piece by piece, while the files come from the PC one at a time. Unreadable files are skipped and
    listed in _skipped.txt. Cancelled (job.cancel) or a session that ended: ZipStoppedError / FilesError is raised,
    so the browser sees a broken download instead of a .zip that looks complete. The job's counters and state
    follow along (the progress endpoint shows them)."""
    job.state = "running"
    job.skipped = list(job.plan.skipped)
    sink = _Sink()
    zf = zipfile.ZipFile(sink, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=ZIP_LEVEL, allowZip64=True)
    try:
        for name, when in job.plan.dirs:
            zf.mkdir(_dir_info(name, when))
        head = sink.take()
        if head:
            yield head
        for item in job.plan.files:
            opened = _open_file(channel, item, job)
            if isinstance(opened, str):
                job.skipped.append((item.arcname, opened))
                job.files_done += 1
                continue
            got = 0
            try:
                with zf.open(_file_info(item.arcname, item.modified, item.size), "w") as out:
                    for chunk in opened.chunks():
                        if job.cancel.is_set():
                            raise ZipStoppedError("cancelled")
                        if got + len(chunk) > item.size:  # the file grew since it was counted: what was counted
                            chunk = chunk[: item.size - got]
                        got += len(chunk)
                        job.bytes_done += len(chunk)
                        out.write(chunk)
                        touch()
                        piece = sink.take()
                        if piece:
                            yield piece
                        if got >= item.size:
                            break
            except FilesError as exc:
                if _hard_stop(exc):
                    raise
                job.skipped.append((item.arcname, CUT_SHORT.format(sent=size_text(got))))
            finally:
                opened.close()
            job.files_done += 1
            piece = sink.take()
            if piece:
                yield piece
        if job.skipped:
            info = _file_info(_skipped_entry_name(job.plan), utcnow(), 0)
            zf.writestr(info, skipped_text(job, hostname).encode("utf-8"))
        zf.close()
        tail = sink.take()
        job.finish("done")
        yield tail
    except ZipStoppedError:
        job.finish("cancelled", "The download was cancelled", "cancelled")
        raise
    except FilesError as exc:
        job.finish("failed", str(exc), exc.code)
        raise
    except GeneratorExit:  # the browser went away (its download was cancelled or the tab closed)
        job.finish("cancelled", "The download was cancelled", "cancelled")
        raise
    except Exception:
        job.finish("failed", "Orbit could not build the .zip", "failed")
        raise
    finally:
        if job.state != "done":
            zf.fp = None  # the .zip stays unfinished: closing it later must not write anything


# ---- upload a folder ---------------------------------------------------------------------------------------------


@dataclass
class TreeFile:
    rel: str  # as the browser sent it ("Reports/2026/q2.pdf")
    path: str  # its display path on the PC
    folder: str  # the folder it goes into (display path)
    name: str
    size: int


@dataclass
class TreePlan:
    folder: str  # where the tree goes (display path)
    roots: list[str]  # the top names of the tree (what was picked or dropped)
    folders: list[str]  # every folder of the tree, display paths, parents first
    files: list[TreeFile]
    bytes: int
    existing: list[str] = field(default_factory=list)  # rel paths of files already on the PC
    blocked: list[str] = field(default_factory=list)  # rel paths where a file and a folder would clash
    missing: list[str] = field(default_factory=list)  # folders to make (display paths, parents first)


def key_of(os_kind: OsKind, path: str) -> str:
    """Compare paths like the PC does (Windows: without case)."""
    return path if os_kind == "linux" else path.lower()


def _segments(os_kind: OsKind, rel: str) -> list[str]:
    parts = [p for p in rel.replace("\\", "/").split("/") if p]
    if not parts:
        raise PathError("A file or folder in the upload has no name")
    try:
        return [check_name(os_kind, p, new=True) for p in parts]
    except PathError as exc:
        raise PathError(f'"{rel}": {exc}') from None


def parse_tree(
    os_kind: OsKind, folder: str, folders: Sequence[str], files: Sequence[tuple[str, int]], *, what: str = UPLOAD_WHAT
) -> TreePlan:
    """The tree the browser sent, checked: names (the rules of a new name), limits, paths not too long. PathError or
    LimitError otherwise."""
    if len(files) > MAX_FOLDER_FILES:
        raise LimitError(too_many_files_text(what, len(files)))
    total = sum(max(0, size) for _, size in files)
    if total > MAX_FOLDER_BYTES:
        raise LimitError(too_big_text(what, total))
    big = next((rel for rel, size in files if size > MAX_UPLOAD_BYTES), None)
    if big is not None:
        raise LimitError(f'"{big}" is bigger than {MAX_BYTES_TEXT}: files up to {MAX_BYTES_TEXT} can be uploaded')
    dirs: dict[str, str] = {}  # key -> display path
    roots: dict[str, str] = {}

    def add_dir(parts: list[str]) -> None:
        path = folder
        for p in parts:
            path = join(os_kind, path, p)
            if len(path) > MAX_PATH:
                raise PathError(f'"{"/".join(parts)}": the path on the PC would be too long')
            dirs.setdefault(key_of(os_kind, path), path)

    for rel in folders:
        parts = _segments(os_kind, rel)
        roots.setdefault(key_of(os_kind, parts[0]), parts[0])
        add_dir(parts)
    out: list[TreeFile] = []
    seen: set[str] = set()
    for rel, size in files:
        parts = _segments(os_kind, rel)
        roots.setdefault(key_of(os_kind, parts[0]), parts[0])
        add_dir(parts[:-1])
        target = folder
        for p in parts[:-1]:
            target = join(os_kind, target, p)
        path = join(os_kind, target, parts[-1])
        if len(path) > MAX_PATH:
            raise PathError(f'"{rel}": the path on the PC would be too long')
        k = key_of(os_kind, path)
        if k in seen:
            raise PathError(f'"{rel}" is in the upload twice')
        seen.add(k)
        out.append(TreeFile(rel=rel, path=path, folder=target, name=parts[-1], size=max(0, size)))
    if len(dirs) > MAX_FOLDERS:
        raise LimitError(f"This has more than {MAX_FOLDERS:,} folders. Upload its folders one at a time.")
    if not out and not dirs:
        raise PathError("Nothing to upload: the folder is empty")
    clash = next((f.rel for f in out if key_of(os_kind, f.path) in dirs), None)
    if clash is not None:
        raise PathError(f'"{clash}" is both a file and a folder in the upload')
    ordered = sorted(dirs.values(), key=lambda p: (p.count("/" if os_kind == "linux" else "\\"), key_of(os_kind, p)))
    return TreePlan(folder=folder, roots=list(roots.values()), folders=ordered, files=out, bytes=total)


def check_tree(
    channel: FilesChannel,
    os_kind: OsKind,
    plan: TreePlan,
    *,
    touch: Callable[[], None] = lambda: None,
    clock: Callable[[], float] = time.monotonic,
) -> TreePlan:
    """Fills in what is already on the PC: files of the tree that are there (`existing`), clashes (`blocked`) and the
    folders still to make (`missing`). Lists only folders that exist. FilesError (not_found: the target folder
    itself is gone) or LimitError (too slow)."""
    deadline = clock() + PLAN_SECONDS
    cache: dict[str, list[RemoteFileEntry]] = {}

    def listing(path: str) -> list[RemoteFileEntry]:
        k = key_of(os_kind, path)
        if k not in cache:
            if clock() > deadline:
                raise LimitError("Checking what is already on the PC took too long. Upload its folders one at a time.")
            got = channel.ls(to_agent(os_kind, path))
            touch()
            if got is None:
                raise FilesError("not_found", f"Folder not found, or the PC may not open it: {path}")
            cache[k] = got
        return cache[k]

    sep = "/" if os_kind == "linux" else "\\"
    there: dict[str, bool] = {key_of(os_kind, plan.folder): True}  # folder of the tree -> already on the PC
    clashing: list[str] = []  # keys of tree folders where the PC has a file
    listing(plan.folder)
    plan.existing, plan.blocked, plan.missing = [], [], []
    for d in plan.folders:  # parents come first
        k = key_of(os_kind, d)
        there[k] = False
        if any(k.startswith(c + sep) for c in clashing):
            continue  # inside a clash: it is reported once, for the clash
        up = parent(os_kind, d) or ""
        if not there.get(key_of(os_kind, up), False):
            plan.missing.append(d)  # inside a new folder: new too
            continue
        e = find(listing(up), os_kind, base_name(os_kind, d))
        if e is None:
            plan.missing.append(d)
        elif e.kind == "folder":
            there[k] = True
        else:
            clashing.append(k)
            plan.blocked.append(_rel(os_kind, plan.folder, d))
    for f in plan.files:
        if not there.get(key_of(os_kind, f.folder), False):
            continue  # a new folder has nothing in it yet
        e = find(listing(f.folder), os_kind, f.name)
        if e is None:
            continue
        if e.kind == "file":
            plan.existing.append(f.rel)
        else:
            plan.blocked.append(f.rel)
    return plan


def _rel(os_kind: OsKind, folder: str, path: str) -> str:
    """`path` relative to `folder`, with "/" (how the browser names the tree)."""
    sep = "/" if os_kind == "linux" else "\\"
    head = folder.rstrip(sep) + sep if folder not in ("", "/") else folder
    rest = path[len(head) :] if key_of(os_kind, path).startswith(key_of(os_kind, head)) else path
    return rest.replace("\\", "/")


def make_folders(channel: FilesChannel, os_kind: OsKind, missing: Sequence[str]) -> list[str]:
    """Makes the folders (parents first) and returns the ones the PC did not make. The agent answers mkdir with
    nothing but runs commands in order, so one listing per parent afterwards shows what is there."""
    for d in missing:
        channel.mkdir(to_agent(os_kind, d))
    by_parent: dict[str, list[str]] = {}
    for d in missing:
        by_parent.setdefault(parent(os_kind, d) or "", []).append(d)
    failed: list[str] = []
    for up, children in by_parent.items():
        entries = channel.ls(to_agent(os_kind, up)) or []  # None: the parent is not there either
        for d in children:
            e = find(entries, os_kind, base_name(os_kind, d))
            if e is None or e.kind != "folder":
                failed.append(d)
    return failed


@dataclass
class FolderUpload:
    """One folder upload in a session: the plan, and what the per-file uploads of its batch did."""

    id: str
    plan: TreePlan
    os_kind: OsKind
    mode: UploadMode
    folders_created: int
    created: float = field(default_factory=time.monotonic)
    uploaded: int = 0
    bytes: int = 0
    failed: list[str] = field(default_factory=list)
    done: bool = False
    files: dict[str, TreeFile] = field(default_factory=dict)  # by key_of(path)
    existing: set[str] = field(default_factory=set)  # keys of files that were there before
    # Writes the one audit entry (set by the router): (result, reason, detail).
    on_finish: Callable[[str, str | None, dict[str, Any]], None] | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        self.files = {key_of(self.os_kind, f.path): f for f in self.plan.files}
        rels = {f.rel: key_of(self.os_kind, f.path) for f in self.plan.files}
        self.existing = {rels[r] for r in self.plan.existing if r in rels}

    @property
    def skipped(self) -> int:
        return len(self.existing) if self.mode == "skip" else 0

    def file_for(self, folder: str, name: str) -> TreeFile | None:
        return self.files.get(key_of(self.os_kind, join(self.os_kind, folder, name)))

    def overwrite(self, f: TreeFile) -> bool | None:
        """True = replace it, False = a new file; None = it is there and the choice was to skip it."""
        there = key_of(self.os_kind, f.path) in self.existing
        if not there:
            return False
        return True if self.mode == "replace" else None

    def file_done(self, f: TreeFile, size: int) -> None:
        with self._lock:
            self.uploaded += 1
            self.bytes += size

    def file_failed(self, f: TreeFile) -> None:
        with self._lock:
            self.failed.append(f.rel)

    def summary(self) -> dict[str, Any]:
        return {
            "files": len(self.plan.files),
            "uploaded": self.uploaded,
            "skipped": self.skipped,
            "failed": len(self.failed),
            "bytes": self.bytes,
        }

    def finish(self, why: str | None = None) -> dict[str, Any]:
        """Ends the upload once and writes its audit entry; later calls only return the summary. `why`: "cancelled"
        (by the person), "session_ended" or "not_finished" (the browser never said it was done)."""
        with self._lock:
            first = not self.done
            self.done = True
        out = self.summary()
        if first and self.on_finish is not None:
            expected = len(self.plan.files) - self.skipped
            reason = why or ("some_failed" if self.failed or self.uploaded < expected else None)
            detail = {
                "path": self.plan.folder,
                "names": self.plan.roots[:20],
                "count": out["files"],
                "size": self.plan.bytes,
                "uploaded": out["uploaded"],
                "uploaded_size": out["bytes"],
                "skipped": out["skipped"],
                "failed": out["failed"],
                "failed_names": self.failed[:20],
                "folders_created": self.folders_created,
                "mode": self.mode,
            }
            try:
                self.on_finish("ok" if reason is None else "failed", reason, detail)
            except Exception:  # the audit must not break the upload's clean-up
                log.exception("could not audit a folder upload")
        return out


def remember_upload(uploads: dict[str, FolderUpload], up: FolderUpload) -> None:
    """Keeps `up` in a session's folder uploads; finished ones go, and the oldest unfinished one is closed (its
    audit entry says "not_finished") when there are too many."""
    for key, u in list(uploads.items()):
        if u.done:
            uploads.pop(key, None)
    while len(uploads) >= MAX_JOBS:
        oldest = min(uploads.values(), key=lambda u: u.created)
        oldest.finish("not_finished")
        uploads.pop(oldest.id, None)
    uploads[up.id] = up
