"""A stand-in for Orbit's outside door, for agent/tests/Test-Door.ps1 (the PC's door client, updater/OrbitDoor.ps1).

python door_test_server.py <work dir> <listen ip>      prints "ready <port>" when it listens.

Writes into <work dir>: root-ca.crt (the "Orbit root CA" the client pins), door-ca.crt (the door CA). Reads
<work dir>/mode.txt on every request: ok (default) | revoked (certificate requests and tunnels refused as revoked) |
waiting (certificate requests refused: not allowed yet). Appends one line per request to <work dir>/requests.log.

TLS like Caddy's door: the server certificate is for "orbit" (signed by the root CA); a client certificate is checked
when given (it must come from the door CA), else the connection goes on without one. Paths:
  GET  /api/health              200 {"status": "ok"}
  POST /api/door/certificate    "Authorization: Orbit-Agent <hex>" + {device_key, csr}: signs the request's key
  GET  /api/door/tunnel?to=...  needs a client certificate; 101 and a WebSocket that echoes every message (it sends a
                                ping first: the client must answer it)
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import json
import os
import socket
import ssl
import struct
import sys
import threading

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

WORK = sys.argv[1]
LISTEN = sys.argv[2] if len(sys.argv) > 2 else "127.0.0.1"
NOW = datetime.datetime.now(datetime.UTC)
LOCK = threading.Lock()


def ca(cn: str) -> tuple[ec.EllipticCurvePrivateKey, x509.Certificate]:
    k = ec.generate_private_key(ec.SECP256R1())
    n = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    c = (
        x509.CertificateBuilder()
        .subject_name(n)
        .issuer_name(n)
        .public_key(k.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(NOW - datetime.timedelta(days=1))
        .not_valid_after(NOW + datetime.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(k, hashes.SHA256())
    )
    return k, c


ROOT_KEY, ROOT = ca("Orbit test root CA")
DOOR_KEY, DOOR = ca("Orbit outside door CA (test)")
SRV_KEY = ec.generate_private_key(ec.SECP256R1())
SRV = (
    x509.CertificateBuilder()
    .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "orbit")]))
    .issuer_name(ROOT.subject)
    .public_key(SRV_KEY.public_key())
    .serial_number(x509.random_serial_number())
    .not_valid_before(NOW - datetime.timedelta(days=1))
    .not_valid_after(NOW + datetime.timedelta(days=7))
    .add_extension(x509.SubjectAlternativeName([x509.DNSName("orbit")]), critical=False)
    .sign(ROOT_KEY, hashes.SHA256())
)
PEM = serialization.Encoding.PEM
open(os.path.join(WORK, "root-ca.crt"), "wb").write(ROOT.public_bytes(PEM))
open(os.path.join(WORK, "door-ca.crt"), "wb").write(DOOR.public_bytes(PEM))
open(os.path.join(WORK, "server.pem"), "wb").write(
    SRV.public_bytes(PEM)
    + SRV_KEY.private_bytes(PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
)
CTX = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
CTX.load_cert_chain(os.path.join(WORK, "server.pem"))
CTX.verify_mode = ssl.CERT_OPTIONAL
CTX.load_verify_locations(os.path.join(WORK, "door-ca.crt"))


def mode() -> str:
    try:
        return open(os.path.join(WORK, "mode.txt"), encoding="utf-8").read().strip() or "ok"
    except OSError:
        return "ok"


def note(text: str) -> None:
    with LOCK, open(os.path.join(WORK, "requests.log"), "a", encoding="utf-8") as f:
        f.write(text + "\n")


def answer(s: ssl.SSLSocket, status: int, body: dict, reason: str = "OK") -> None:
    data = json.dumps(body).encode()
    s.sendall(
        f"HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\nContent-Length: {len(data)}\r\n"
        f"Connection: close\r\n\r\n".encode()
        + data
    )


def sign(csr_pem: str) -> dict:
    csr = x509.load_pem_x509_csr(csr_pem.encode())
    assert csr.is_signature_valid
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Orbit door TEST")]))
        .issuer_name(DOOR.subject)
        .public_key(csr.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(NOW - datetime.timedelta(minutes=10))
        .not_valid_after(NOW + datetime.timedelta(days=90))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
        .sign(DOOR_KEY, hashes.SHA256())
    )
    end = cert.not_valid_after_utc
    return {
        "state": "issued",
        "certificate": cert.public_bytes(PEM).decode(),
        "serial": format(cert.serial_number, "x"),
        "fingerprint": cert.fingerprint(hashes.SHA256()).hex(),
        "not_after": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "renew_from": (end - datetime.timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "scope": "full",
    }


def read_exact(s: ssl.SSLSocket, n: int) -> bytes:
    b = b""
    while len(b) < n:
        d = s.recv(n - len(b))
        if not d:
            raise EOFError
        b += d
    return b


def send_frame(s: ssl.SSLSocket, op: int, data: bytes) -> None:
    n = len(data)
    if n < 126:
        head = struct.pack("!BB", 0x80 | op, n)
    elif n < 65536:
        head = struct.pack("!BBH", 0x80 | op, 126, n)
    else:
        head = struct.pack("!BBQ", 0x80 | op, 127, n)
    s.sendall(head + data)


def websocket_echo(s: ssl.SSLSocket, target: str) -> None:
    send_frame(s, 9, b"are-you-there")  # the client must answer with a pong
    got_pong = False
    while True:
        b0, b1 = read_exact(s, 2)
        op, masked, n = b0 & 0x0F, b1 & 0x80, b1 & 0x7F
        if n == 126:
            n = struct.unpack("!H", read_exact(s, 2))[0]
        elif n == 127:
            n = struct.unpack("!Q", read_exact(s, 8))[0]
        if not masked:
            note("UNMASKED FRAME (a client must mask)")
            return
        mask = read_exact(s, 4)
        data = bytes(c ^ mask[i % 4] for i, c in enumerate(read_exact(s, n)))
        if op == 10:
            got_pong = data == b"are-you-there"
            note(f"pong {got_pong}")
            continue
        if op == 8:
            send_frame(s, 8, data[:2])
            return
        if data == b"close-me-4403":
            send_frame(s, 8, struct.pack("!H", 4403))
            return
        send_frame(s, 2, data)


def handle(raw: socket.socket) -> None:
    try:
        s = CTX.wrap_socket(raw, server_side=True)
    except (ssl.SSLError, OSError) as e:
        note(f"TLS refused: {e}")
        raw.close()
        return
    try:
        head = b""
        while b"\r\n\r\n" not in head:
            d = s.recv(4096)
            if not d:
                return
            head += d
        head, _, rest = head.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        method, path, _ = lines[0].split(" ", 2)
        headers = {k.strip().lower(): v.strip() for k, _, v in (x.partition(":") for x in lines[1:])}
        n = int(headers.get("content-length", "0"))
        body = rest + (read_exact(s, n - len(rest)) if n > len(rest) else b"")
        peer = s.getpeercert(binary_form=True)
        fp = hashlib.sha256(peer).hexdigest() if peer else ""
        note(f"{method} {path} cert={fp[:16]} host={headers.get('host', '')} mode={mode()}")
        if path == "/api/health":
            return answer(s, 200, {"status": "ok", "version": "test"})
        if path == "/api/door/certificate" and method == "POST":
            if not headers.get("authorization", "").startswith("Orbit-Agent "):
                return answer(s, 401, {"code": "agent_auth_required", "detail": "no identity"}, "Unauthorized")
            if mode() == "revoked":
                return answer(s, 403, {"code": "door_revoked", "detail": "revoked"}, "Forbidden")
            if mode() == "waiting":
                return answer(s, 403, {"code": "door_not_allowed", "detail": "not yet"}, "Forbidden")
            j = json.loads(body)
            return answer(s, 200, sign(j["csr"]))
        if path.startswith("/api/door/tunnel"):
            if not fp:
                return answer(s, 403, {"code": "door_certificate_required", "detail": "no certificate"}, "Forbidden")
            if mode() == "revoked":
                return answer(s, 403, {"code": "door_revoked", "detail": "revoked"}, "Forbidden")
            key = headers.get("sec-websocket-key", "")
            accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
            s.sendall(
                b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                + f"Sec-WebSocket-Accept: {accept}\r\n\r\n".encode()
            )
            return websocket_echo(s, path.split("to=", 1)[-1])
        return answer(s, 403, {"code": "forbidden", "detail": "not here"}, "Forbidden")
    except (EOFError, OSError, ssl.SSLError, ValueError) as e:
        note(f"ended: {type(e).__name__}")
    finally:
        try:
            s.close()
        except OSError:
            pass


srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.bind((LISTEN, 0))
srv.listen(64)
print("ready", srv.getsockname()[1], flush=True)
while True:
    c, _ = srv.accept()
    threading.Thread(target=handle, args=(c,), daemon=True).start()
