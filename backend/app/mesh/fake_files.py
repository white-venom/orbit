"""An in-memory PC file system for demo mode and the tests: the fake MeshCentral's file sessions (FakeFiles, used by
app/mesh/fake.py) and the test relay server (tests/mesh_fake_server.py) both use MemFS.

It behaves like MeshCentral's agent (agents/meshcore.js, protocol 5) where Orbit depends on it:
- paths in the agent's form ("" = the drives, "C:/Users/x", "/home/x" on Linux), Windows names compare without case;
- mkdir / rename / delete fail silently (the agent sends no answer), so Orbit's "list again and check" is exercised;
- C:/Windows (and /etc, /usr on Linux) refuse writes, like folders a PC protects; names starting with "~$" are
  "open in a program" and can't be read, deleted or renamed;
- a listing of a missing folder is None.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from .files import BLOCK, FilesError, RemoteFileEntry

GB = 1000**3
MAX_FAKE_FILE = 64 * 1024 * 1024  # demo PCs keep uploads in memory


def _now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


@dataclass
class _Node:
    name: str
    folder: bool
    data: bytearray = field(default_factory=bytearray)
    children: dict[str, _Node] = field(default_factory=dict)
    mtime: datetime = field(default_factory=_now)
    size: int = 0  # drives: total size


class MemFS:
    def __init__(self, *, linux: bool = False, users: tuple[str, ...] | list[str] = ()) -> None:
        self.linux = linux
        self.lock = threading.RLock()
        self.drives: dict[str, _Node] = {}
        self.root = _Node("/", True)
        self._seed(list(users))

    # -- names and paths

    def _key(self, name: str) -> str:
        return name if self.linux else name.lower()

    def _split(self, path: str) -> tuple[_Node | None, list[str]] | None:
        """(drive or root node, segments); (None, []) = the drive list; None = not a path."""
        p = (path or "").replace("\\", "/")
        if self.linux:
            p = p or "/"
            if not p.startswith("/"):
                p = "/" + p
            return self.root, [s for s in p.split("/") if s]
        if p.strip("/") == "":
            return None, []
        parts = [s for s in p.split("/") if s]
        drive = parts[0].upper()
        if len(drive) != 2 or drive[1] != ":" or not drive[0].isalpha():
            return None
        node = self.drives.get(drive)
        if node is None:
            return None
        return node, parts[1:]

    def _find(self, path: str) -> _Node | None:
        split = self._split(path)
        if split is None:
            return None
        node, parts = split
        if node is None:
            return None
        for part in parts:
            if not node.folder:
                return None
            nxt = node.children.get(self._key(part))
            if nxt is None:
                return None
            node = nxt
        return node

    def _parent_and_name(self, path: str) -> tuple[_Node | None, str]:
        p = (path or "").replace("\\", "/").rstrip("/")
        cut = p.rfind("/")
        if cut < 0:
            return None, ""
        folder, name = p[:cut] or "/", p[cut + 1 :]
        return self._find(folder), name

    def protected(self, path: str) -> bool:
        p = (path or "").replace("\\", "/").lower()
        if self.linux:
            return p == "/etc" or p.startswith(("/etc/", "/usr/", "/bin/", "/sbin/")) or p in ("/usr", "/bin", "/sbin")
        return p.startswith("c:/windows")

    @staticmethod
    def locked(name: str) -> bool:
        return name.startswith("~$")

    # -- seed

    def _add(self, parent: _Node, name: str, *, folder: bool = False, data: bytes = b"", days: int = 0) -> _Node:
        node = _Node(name, folder, bytearray(data), mtime=_now() - timedelta(days=days, hours=days * 3))
        parent.children[self._key(name)] = node
        return node

    def _profile(self, parent: _Node, user: str, days: int) -> None:
        home = self._add(parent, user, folder=True, days=days)
        desk = self._add(home, "Desktop", folder=True, days=days)
        self._add(desk, "Orbit notes.txt", data=b"Notes kept on the desktop.\r\n", days=days + 1)
        self._add(desk, "Daily report.xlsx", data=b"PK\x03\x04 demo spreadsheet", days=days)
        docs = self._add(home, "Documents", folder=True, days=days)
        reports = self._add(docs, "Reports", folder=True, days=days + 2)
        self._add(reports, "Q2 summary.pdf", data=b"%PDF-1.7 demo", days=40)
        self._add(reports, "Client list.csv", data=b"name,branch\r\nA. Kumar,HO\r\n", days=12)
        self._add(docs, "Letter.docx", data=b"PK\x03\x04 demo document", days=3)
        self._add(docs, "~$Letter.docx", data=b"lock", days=0)
        down = self._add(home, "Downloads", folder=True, days=days)
        self._add(down, "statement.pdf", data=b"%PDF-1.7 statement", days=5)
        self._add(down, "photo.jpg", data=b"\xff\xd8\xff demo photo", days=9)
        self._add(down, "tools.zip", data=b"PK\x05\x06" + bytes(18), days=20)
        self._add(down, "setup.exe", data=b"MZ demo installer", days=30)

    def _seed(self, users: list[str]) -> None:
        names = [u for u in dict.fromkeys(u.strip() for u in users) if u and "/" not in u and "\\" not in u]
        if self.linux:
            home = self._add(self.root, "home", folder=True, days=100)
            for i, u in enumerate(names or ["orbit"]):
                self._profile(home, u, i)
            for top in ("etc", "usr", "var", "tmp", "opt"):
                self._add(self.root, top, folder=True, days=100)
            self._add(self.root.children["etc"], "hostname", data=b"demo-linux\n", days=100)
            return
        c = _Node("C:", True, size=256 * GB)
        d = _Node("D:", True, size=1000 * GB)
        self.drives = {"C:": c, "D:": d}
        users_dir = self._add(c, "Users", folder=True, days=200)
        self._add(users_dir, "Public", folder=True, days=200)
        self._add(users_dir, "Default", folder=True, days=200)
        self._profile(users_dir, "Administrator", 60)
        for i, u in enumerate(names):
            self._profile(users_dir, u, i)
        program_files = self._add(c, "Program Files", folder=True, days=150)
        self._add(program_files, "Orbit", folder=True, days=10)
        windows = self._add(c, "Windows", folder=True, days=300)
        self._add(windows, "System32", folder=True, days=300)
        self._add(windows, "win.ini", data=b"; for 16-bit app support\r\n", days=300)
        data = self._add(d, "Data", folder=True, days=30)
        self._add(data, "Backups", folder=True, days=30)
        self._add(data, "trade-log.csv", data=b"time,symbol,qty\r\n09:15,NIFTY,50\r\n", days=1)

    # -- what the agent does

    def _used(self, node: _Node) -> int:
        if not node.folder:
            return len(node.data)
        return sum(self._used(c) for c in node.children.values())

    def ls(self, path: str) -> list[RemoteFileEntry] | None:
        with self.lock:
            split = self._split(path)
            if split is not None and split[0] is None and not self.linux:
                return [
                    RemoteFileEntry(
                        name=n,
                        kind="drive",
                        size=d.size,
                        free=max(0, d.size - self._used(d) - d.size // 2),
                        drive_type="FIXED",
                    )
                    for n, d in sorted(self.drives.items())
                ]
            node = self._find(path)
            if node is None or not node.folder:
                return None
            return [
                RemoteFileEntry(
                    name=c.name,
                    kind="folder" if c.folder else "file",
                    size=None if c.folder else len(c.data),
                    modified=c.mtime,
                )
                for c in node.children.values()
            ]

    def mkdir(self, path: str) -> None:
        with self.lock:
            parent, name = self._parent_and_name(path)
            if parent is None or not parent.folder or not name or self.protected(path):
                return
            if self._key(name) in parent.children:
                return
            self._add(parent, name, folder=True)

    def rename(self, folder: str, old: str, new: str) -> None:
        with self.lock:
            parent = self._find(folder)
            if parent is None or not parent.folder or self.protected(folder) or self.locked(old) or not new:
                return
            node = parent.children.get(self._key(old))
            if node is None:
                return
            clash = parent.children.get(self._key(new))
            if clash is not None and clash is not node:
                return
            del parent.children[self._key(old)]
            node.name = new
            node.mtime = _now()
            parent.children[self._key(new)] = node

    def _locked_inside(self, node: _Node) -> bool:
        return any(self.locked(c.name) or (c.folder and self._locked_inside(c)) for c in node.children.values())

    def delete(self, folder: str, names: list[str], recursive: bool) -> None:
        with self.lock:
            parent = self._find(folder)
            if parent is None or not parent.folder or self.protected(folder):
                return
            for name in names:
                node = parent.children.get(self._key(name))
                if node is None or self.locked(name):
                    continue
                if node.folder:
                    if node.children and not recursive:
                        continue
                    if self._locked_inside(node):
                        # Like Windows: what can be deleted goes, the folder stays with the locked file in it.
                        self._delete_unlocked(node)
                        continue
                del parent.children[self._key(name)]

    def _delete_unlocked(self, node: _Node) -> None:
        for key, child in list(node.children.items()):
            if child.folder:
                self._delete_unlocked(child)
                if not child.children:
                    del node.children[key]
            elif not self.locked(child.name):
                del node.children[key]

    def open_write(self, folder: str, name: str) -> _Node | None:
        """The file to upload into (created or emptied), None when the PC refuses."""
        with self.lock:
            parent = self._find(folder)
            if parent is None or not parent.folder or self.protected(folder) or self.locked(name):
                return None
            node = parent.children.get(self._key(name))
            if node is not None and node.folder:
                return None
            if node is None:
                node = self._add(parent, name)
            node.data = bytearray()
            node.mtime = _now()
            return node

    def remove_file(self, folder: str, name: str) -> None:
        with self.lock:
            parent = self._find(folder)
            if parent is not None and parent.folder:
                node = parent.children.get(self._key(name))
                if node is not None and not node.folder:
                    del parent.children[self._key(name)]

    def read(self, path: str) -> bytes | None:
        """The file's bytes; None when it is missing, a folder, or "open in a program" (a "~$" name)."""
        with self.lock:
            node = self._find(path)
            if node is None or node.folder or self.locked(node.name):
                return None
            return bytes(node.data)


class _FakeUpload:
    def __init__(self, files: FakeFiles, folder: str, name: str, node: object) -> None:
        self.files = files
        self.folder = folder
        self.name = name
        self.node = node
        self.buf = bytearray()
        self.done = False

    def write(self, data: bytes) -> None:
        self.files._check()
        if len(self.buf) + len(data) > MAX_FAKE_FILE:
            raise FilesError("failed", "The demo PC has no room for a file this big")
        self.buf += data

    def finish(self) -> None:
        self.files._check()
        with self.files.fs.lock:
            node = self.node
            assert isinstance(node, _Node)
            node.data = bytearray(self.buf)
            node.mtime = _now()
        self.done = True
        self.files._transfer.release()

    def cancel(self) -> None:
        if not self.done:
            self.done = True
            self.files.fs.remove_file(self.folder, self.name)
            self.files._transfer.release()


class _FakeDownload:
    def __init__(self, files: FakeFiles, data: bytes) -> None:
        self.files = files
        self.data = data
        self.released = False

    def chunks(self) -> Iterator[bytes]:
        try:
            for start in range(0, len(self.data), BLOCK):
                self.files._check()
                yield self.data[start : start + BLOCK]
        finally:
            self.close()

    def close(self) -> None:
        if not self.released:
            self.released = True
            self.files._transfer.release()


class FakeFiles:
    """FilesChannel over a MemFS (no network)."""

    def __init__(self, fs: MemFS, *, share_id: str | None, expires_at: datetime) -> None:
        self.fs = fs
        self.share_id = share_id
        self.expires_at = expires_at
        self.closed = False
        self._transfer = threading.Lock()

    def _check(self) -> None:
        if self.closed:
            raise FilesError("ended", "The file session with the PC ended. Reconnect to go on.")

    def ls(self, path: str, *, timeout: float | None = None) -> list[RemoteFileEntry] | None:
        self._check()
        return self.fs.ls(path)

    def mkdir(self, path: str) -> None:
        self._check()
        self.fs.mkdir(path)

    def rename(self, folder: str, old: str, new: str) -> None:
        self._check()
        self.fs.rename(folder, old, new)

    def delete(self, folder: str, names: list[str], recursive: bool) -> None:
        self._check()
        self.fs.delete(folder, names, recursive)

    def upload(self, folder: str, name: str, size: int) -> _FakeUpload:
        self._check()
        if not self._transfer.acquire(blocking=False):
            raise FilesError("busy", "Another file transfer with this PC is still running: wait for it to finish")
        node = self.fs.open_write(folder, name)
        if node is None:
            self._transfer.release()
            raise FilesError("access_denied", "Windows did not let Orbit write this file (demo: a protected folder)")
        return _FakeUpload(self, folder, name, node)

    def download(self, path: str) -> _FakeDownload:
        self._check()
        if not self._transfer.acquire(blocking=False):
            raise FilesError("busy", "Another file transfer with this PC is still running: wait for it to finish")
        data = self.fs.read(path)
        if data is None:
            self._transfer.release()
            raise FilesError("access_denied", "Windows did not let Orbit read this file")
        return _FakeDownload(self, data)

    def alive(self) -> bool:
        return not self.closed

    def close(self) -> None:
        self.closed = True
