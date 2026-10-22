"""A fake Orbit API for infra/host/tests/Test-OrbitSigner.ps1 (request 138): the /api/signer/* routes only.

    python fake_signer_server.py --port 18765 --dir <folder>

<folder>/requests.jsonl  one line per request: method, path, auth header, JSON body (or the size of a binary body)
<folder>/job-*.json      jobs to hand out on POST /api/signer/jobs/next, oldest first; each is renamed to
                         *.served once handed out
Pairing accepts the code TEST-CODE-AAAA-BBBB only. Standard library only; listens on 127.0.0.1.
"""

from __future__ import annotations

import argparse
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TOKEN = "fake-signer-token-" + "x" * 40
GOOD_CODE = "TEST-CODE-AAAA-BBBB"
LOCK = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    folder: Path

    def log_message(self, *args: object) -> None:  # quiet
        return

    def _record(self, body: object) -> None:
        line = {"method": self.command, "path": self.path, "auth": self.headers.get("Authorization", ""), "body": body}
        with LOCK, (self.folder / "requests.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")

    def _send(self, status: int, payload: object | None = None) -> None:
        data = b"" if payload is None else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if data:
            self.wfile.write(data)

    def do_POST(self) -> None:  # noqa: N802
        size = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(size) if size else b""
        if self.headers.get("Content-Type", "").startswith("application/octet-stream"):
            body: object = {"binary_bytes": len(raw)}
        else:
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                body = {"bad_json": True}
        self._record(body)
        path = self.path
        if path == "/api/signer/pair":
            if isinstance(body, dict) and body.get("code") == GOOD_CODE:
                self._send(201, {"signer_id": 3, "token": TOKEN, "key_id": "0123456789abcdef"})
            else:
                self._send(403, {"detail": "This pairing code is wrong, used or expired.", "code": "bad_pair_code"})
            return
        if self.headers.get("Authorization") != f"Orbit-Signer {TOKEN}":
            self._send(401, {"detail": "This signer is not paired", "code": "signer_auth_required"})
            return
        if path in ("/api/signer/heartbeat", "/api/signer/unpair"):
            self._send(204)
        elif path == "/api/signer/jobs/next":
            with LOCK:
                jobs = sorted(self.folder.glob("job-*.json"))
                if not jobs:
                    self._send(204)
                    return
                job = json.loads(jobs[0].read_text(encoding="utf-8"))
                jobs[0].rename(jobs[0].with_suffix(".served"))
            self._send(200, job)
        elif path.endswith("/progress"):
            self._send(200, {"cancel": False})
        elif path.endswith("/release"):
            self._send(201, {"message": "Release uploaded and checked.", "used_for_new_installs": True})
        elif path.endswith("/finish"):
            self._send(200, {"cancel": False})
        else:
            self._send(404, {"detail": "Not found"})


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--dir", required=True)
    args = p.parse_args()
    Handler.folder = Path(args.dir)
    Handler.folder.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    (Handler.folder / "ready").write_text("ok", encoding="utf-8")
    server.serve_forever()


if __name__ == "__main__":
    main()
