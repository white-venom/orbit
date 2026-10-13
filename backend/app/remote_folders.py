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
    WINDOWS_RESERVED,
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
PLAN_SECONDS = 120.0  # time to count a pick's files, or to check and make a folder upload's folders
KEEP_SECONDS = 300.0  # a planned .zip nobody fetched (or never started), or a finished one, is forgotten after this
BUSY_WAIT_SECONDS = 120.0  # a .zip waits this long for another transfer on the same tunnel (another tab) to end
MAX_NO_ANSWER = 3  # files in a row the PC did not answer for: then the .zip stops ("the PC stopped answering")
ZIP_LEVEL = 1  # deflate level: the PC's tunnel is the bottleneck, so keep Orbit's CPU use low
SKIPPED_NAME = "_skipped.txt"
MAX_JOBS = 4  # .zip downloads and folder uploads a session keeps at once
# The DOS date in a .zip covers 1980-01-01 to 2107-12-31 (2-second steps); other file dates are clamped to it.
DOS_FIRST = (1980, 1, 1, 0, 0, 0)
DOS_LAST = (2107, 12, 31, 23, 59, 58)
# Characters that never go into a name inside the .zip: path separators, a drive's colon, and the ones Windows
# refuses in names (a Linux PC may have them); control characters too.
ARC_BAD = set('\\/:<>"|?*')

ZipState = Literal["ready", "running", "done", "failed", "cancelled"]
UploadMode = Literal["replace", "skip"]

CANT_LIST = "could not be opened (no access, or it was moved)"
TOO_DEEP = "left out: too many folders inside each other"
CANT_READ = "could not be read (open in a program, or no access)"
NO_ANSWER = "the PC did not answer in time"
CUT_SHORT = "incomplete: the PC stopped sending it after {sent} (the copy in this .zip is cut short)"
STOPPED_ANSWERING = "The PC stopped answering, so the .zip stopped after {done} of {count} files. Try again later."


class LimitError(Exception):
    """Over a folder limit; the message says which one and what to do."""


class TooSlowError(LimitError):
    """Counting, checking or making folders took longer than PLAN_SECONDS (the message says what to do)."""


class TooManyJobsError(Exception):
    """A session already runs MAX_JOBS .zip downloads: a new one waits until one ends."""


class ZipStoppedError(Exception):
    """The .zip stopped before its end on purpose (cancelled, or the session ended): the browser must see a broken
    download. The ASGI server would log it with a traceback; QuietZipStops keeps it to the one line Orbit logs."""


def _stops_quietly(exc: BaseException | None, depth: int = 0) -> bool:
    if exc is None or depth > 8:
        return False
    if isinstance(exc, ZipStoppedError):
        return True
    if isinstance(exc, BaseExceptionGroup):
        return all(_stops_quietly(e, depth + 1) for e in exc.exceptions)
    return False


class QuietZipStops(logging.Filter):
    """Drops the ASGI server's "Exception in ASGI application" record (with its traceback) for a .zip stopped on
    purpose; the router has already logged one line about it."""

    def filter(self, record: logging.LogRecord) -> bool:
        exc = record.exc_info[1] if record.exc_info else None
        return not _stops_quietly(exc)


def install_quiet_zip_stops(names: Sequence[str] = ("uvicorn.error",)) -> None:
    for name in names:
        logger = logging.getLogger(name)
        if not any(isinstance(f, QuietZipStops) for f in logger.filters):
            logger.addFilter(QuietZipStops())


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
    top: set[str] = {SKIPPED_NAME}  # _skipped.txt keeps its name; a picked file of that name becomes " (2)"
    for e in picked:
        path = join(os_kind, folder, e.name)
        arc = unique_segment(e.name, top)
        if e.kind == "file":
            plan.add_file(ZipItem(to_agent(os_kind, path), arc, e.size or 0, e.modified))
        elif e.kind == "folder":
            plan.dirs.append((arc + "/", e.modified))
            todo.append((path, arc, 1))
    walked = 0
    while todo:
        path, arc, depth = todo.popleft()
        walked += 1
        if walked > MAX_FOLDERS:
            raise LimitError(
                f"This has more than {MAX_FOLDERS:,} folders. Pick fewer folders, or do the folders one at a time."
            )
        if clock() > deadline:
            raise TooSlowError(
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
        used: set[str] = set()
        for e in sort_entries(entries):
            child = join(os_kind, path, e.name)
            child_arc = f"{arc}/{unique_segment(e.name, used)}"
            if e.kind == "file":
                plan.add_file(ZipItem(to_agent(os_kind, child), child_arc, e.size or 0, e.modified))
            elif e.kind == "folder":
                if depth >= MAX_DEPTH:
                    plan.skipped.append((child_arc + "/", TOO_DEEP))
                    continue
                plan.dirs.append((child_arc + "/", e.modified))
                todo.append((child, child_arc, depth + 1))
    return plan


def arc_segment(name: str) -> str:
    """One name made safe for a .zip: no path separators, no drive colon, no control characters, nothing a Windows
    PC refuses in a name, and never ".", ".." or empty. So a name from a Linux PC such as "..\\..\\run.bat" can't
    make an unzip program write outside the folder it unzips into. Names Windows can't make are changed too:
    trailing dots and spaces become "_" (Windows would drop them, so "a." and "a" would be one file), and the
    names Windows keeps for itself (CON, PRN, AUX, NUL, COM1-9, LPT1-9, with or without an extension) get a "_"
    in front ("_con.txt")."""
    clean = "".join("_" if ch in ARC_BAD or ord(ch) < 32 or ord(ch) == 127 else ch for ch in name)
    kept = clean.rstrip(". ")
    if not kept:  # "", ".", "..", "   "
        return "_" * max(1, len(clean))
    clean = kept + "_" * (len(clean) - len(kept))
    if kept.split(".", 1)[0].lower() in WINDOWS_RESERVED:
        clean = "_" + clean
    return clean


def unique_segment(name: str, used: set[str]) -> str:
    """arc_segment(name), with " (2)", " (3)"... when another name in the same folder became the same (compared
    without case, like Windows does when it unzips)."""
    base = arc_segment(name)
    out, n = base, 1
    while out.lower() in used:
        n += 1
        stem, dot, ext = base.rpartition(".")
        out = f"{stem} ({n}).{ext}" if dot and stem else f"{base} ({n})"
    used.add(out.lower())
    return out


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
    claimed: float | None = None  # when its one download was asked for (the GET); None = not yet
    # Completes the download's audit entry (set by the router when the download is asked for); runs once.
    on_end: Callable[[ZipJob], None] | None = None
    _reported: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def shown_state(self) -> ZipState:
        """What the progress shows: asked for counts as running (the stream is about to start)."""
        return "running" if self.state == "ready" and self.claimed is not None else self.state

    def claim(self) -> bool:
        """Takes the one download of this plan; False when it was taken (or the plan ended) already."""
        with self._lock:
            if self.state != "ready" or self.claimed is not None:
                return False
            self.claimed = time.monotonic()
            return True

    def start(self) -> bool:
        with self._lock:
            if self.state != "ready":
                return False
            self.state = "running"
            return True

    def finish(self, state: ZipState, error: str | None = None, code: str | None = None) -> None:
        with self._lock:
            if self.state in ("ready", "running"):
                self.state = state
                self.error = error
                self.error_code = code
                self.ended = time.monotonic()

    def expire(self) -> None:
        """A plan that will never run (never fetched, never started, or pushed out): it ends, and a download that
        was asked for but never started gets its audit entry completed."""
        self.cancel.set()
        with self._lock:
            if self.state != "ready":
                return  # running: the stream sees the cancel and ends it itself
        if self.claimed is not None:
            self.finish("failed", "The download never started (the browser did not fetch it)", "not_started")
        else:
            self.finish("cancelled", "The download was cancelled", "cancelled")
        self.report()

    def report(self) -> None:
        """Completes the audit entry of the download, once."""
        with self._lock:
            if self._reported or self.on_end is None:
                return
            self._reported = True
        try:
            self.on_end(self)
        except Exception:  # the audit must not break the download's clean-up
            log.exception("could not audit a .zip download")


def new_id() -> str:
    return secrets.token_urlsafe(12)


def remember(jobs: dict[str, Any], job: ZipJob, now: float | None = None) -> None:
    """Keeps `job` in a session's .zip jobs. Forgets finished ones and ones that waited too long (never fetched, or
    asked for but never started: those are audited as not started). A running one is never pushed out: with
    MAX_JOBS running, TooManyJobsError."""
    t = time.monotonic() if now is None else now
    for key, j in list(jobs.items()):
        if j.ended is not None and t - j.ended > KEEP_SECONDS:
            jobs.pop(key, None)
        elif j.state == "ready" and t - (j.claimed if j.claimed is not None else j.created) > KEEP_SECONDS:
            j.expire()
            jobs.pop(key, None)
    while len(jobs) >= MAX_JOBS:
        idle = [j for j in jobs.values() if j.ended is not None or (j.state == "ready" and j.claimed is None)]
        if not idle:
            raise TooManyJobsError
        oldest = min(idle, key=lambda j: j.created)
        oldest.expire()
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
    """A .zip keeps local wall-clock time (the office's, IST) as a DOS date: 1980 to 2107. Dates outside (a PC's
    clock was wrong, or a program wrote a bogus date such as 9999-12-31) are clamped, so one odd file never breaks
    the .zip. Late years are capped before the change to IST, which can't go past the year 9999."""
    if when is not None and when.year > DOS_LAST[0]:
        return DOS_LAST
    try:
        t = (when or utcnow()).astimezone(IST)
    except (OverflowError, ValueError):
        return DOS_FIRST  # only the earliest dates are left here (year 1 and the like)
    value = (t.year, t.month, t.day, t.hour, t.minute, t.second)
    return min(max(value, DOS_FIRST), DOS_LAST)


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


def _open_file(channel: FilesChannel, item: ZipItem, job: ZipJob) -> DownloadStream | str:
    """The PC's stream of one file, or why it is skipped. Waits while another transfer on this tunnel runs (a
    download in another tab); FilesError when the session ends or stays busy."""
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
    listed in _skipped.txt. Cancelled (job.cancel): ZipStoppedError; a session that ended, a busy tunnel, or a PC
    that stopped answering (MAX_NO_ANSWER files in a row): FilesError. Either way the stream breaks off, so the
    browser sees a broken download instead of a .zip that looks complete. The job's counters and state follow
    along (the progress endpoint shows them)."""
    if not job.start():
        raise ZipStoppedError("not ready")
    job.skipped = list(job.plan.skipped)
    sink = _Sink()
    zf = zipfile.ZipFile(sink, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=ZIP_LEVEL, allowZip64=True)
    no_answer = 0  # files in a row the PC did not answer for

    def quiet_pc(reason: str) -> None:
        nonlocal no_answer
        no_answer += 1
        if no_answer >= MAX_NO_ANSWER:
            raise FilesError("timeout", STOPPED_ANSWERING.format(done=job.files_done, count=len(job.plan.files)))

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
                if opened == NO_ANSWER:
                    quiet_pc(opened)
                continue
            got = 0
            cut: FilesError | None = None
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
                cut = exc
                job.skipped.append((item.arcname, CUT_SHORT.format(sent=size_text(got))))
            finally:
                opened.close()
            job.files_done += 1
            if cut is not None and cut.code == "timeout":
                quiet_pc(NO_ANSWER)
            else:
                no_answer = 0
            piece = sink.take()
            if piece:
                yield piece
        if job.skipped:
            zf.writestr(_file_info(SKIPPED_NAME, utcnow(), 0), skipped_text(job, hostname).encode("utf-8"))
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
    deadline: float | None = None,
) -> TreePlan:
    """Fills in what is already on the PC: files of the tree that are there (`existing`), clashes (`blocked`) and the
    folders still to make (`missing`). Lists only folders that exist. FilesError (not_found: the target folder
    itself is gone) or TooSlowError (past `deadline`, by default PLAN_SECONDS from now)."""
    until = clock() + PLAN_SECONDS if deadline is None else deadline
    cache: dict[str, list[RemoteFileEntry]] = {}

    def listing(path: str) -> list[RemoteFileEntry]:
        k = key_of(os_kind, path)
        if k not in cache:
            if clock() > until:
                raise TooSlowError(TOO_SLOW_CHECK)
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


TOO_SLOW_CHECK = (
    "Checking what is already on the PC took too long (the folder is very big, or the PC is slow). "
    "Upload its folders one at a time."
)
TOO_SLOW_MAKE = (
    "Making the folders on the PC took too long (there are very many, or the PC is slow). The ones made so far "
    "stay; upload the folder again, or its folders one at a time."
)


def make_folders(
    channel: FilesChannel,
    os_kind: OsKind,
    missing: Sequence[str],
    *,
    clock: Callable[[], float] = time.monotonic,
    deadline: float | None = None,
) -> list[str]:
    """Makes the folders (parents first) and returns the ones the PC did not make. The agent answers mkdir with
    nothing but runs commands in order, so one listing per parent afterwards shows what is there. TooSlowError past
    `deadline` (by default PLAN_SECONDS from now)."""
    until = clock() + PLAN_SECONDS if deadline is None else deadline
    for d in missing:
        if clock() > until:
            raise TooSlowError(TOO_SLOW_MAKE)
        channel.mkdir(to_agent(os_kind, d))
    by_parent: dict[str, list[str]] = {}
    for d in missing:
        by_parent.setdefault(parent(os_kind, d) or "", []).append(d)
    failed: list[str] = []
    for up, children in by_parent.items():
        if clock() > until:
            raise TooSlowError(TOO_SLOW_MAKE)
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
    failed: dict[str, None] = field(default_factory=dict)  # rel paths of files that failed (in order)
    done: bool = False
    files: dict[str, TreeFile] = field(default_factory=dict)  # by key_of(path)
    existing: set[str] = field(default_factory=set)  # keys of files that were there before
    sent: set[str] = field(default_factory=set)  # keys uploaded already: each file goes once
    sending: set[str] = field(default_factory=set)  # keys being uploaded now
    # Writes the one audit entry (set by the router): (result, reason, detail).
    on_finish: Callable[[str, str | None, dict[str, Any]], None] | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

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

    def take(self, f: TreeFile) -> str | None:
        """Reserves the file for one upload; why not, when it went already or is going now."""
        k = key_of(self.os_kind, f.path)
        with self._lock:
            if k in self.sent:
                return f'"{f.rel}" was already uploaded in this folder upload'
            if k in self.sending:
                return f'"{f.rel}" is being uploaded already'
            self.sending.add(k)
            return None

    def release(self, f: TreeFile) -> None:
        """The upload of the file did not happen (cancelled, or the tunnel was busy): it may go again."""
        with self._lock:
            self.sending.discard(key_of(self.os_kind, f.path))

    def file_done(self, f: TreeFile, size: int) -> None:
        k = key_of(self.os_kind, f.path)
        with self._lock:
            self.sending.discard(k)
            self.sent.add(k)
            self.failed.pop(f.rel, None)
            self.uploaded += 1
            self.bytes += size

    def file_failed(self, f: TreeFile) -> None:
        with self._lock:
            self.sending.discard(key_of(self.os_kind, f.path))
            self.failed[f.rel] = None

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
                "failed_names": list(self.failed)[:20],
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
