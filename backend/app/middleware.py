"""HTTP hardening for /api: security headers, a same-origin check and JSON-only request bodies.

The session cookie is SameSite=Strict, which already stops cross-site requests. These checks also cover
same-site pages on other ports or sub-names (mesh.orbit, zabbix.orbit, n8n.orbit share the "orbit" site)
and old browsers:
- POST/PATCH/PUT/DELETE with an Origin header must come from the request's own host (what the browser
  typed, e.g. https://orbit:8443 or https://192.168.5.67:8443) or from ORBIT_ALLOWED_ORIGINS / ORBIT_CORS_ORIGINS.
- Without an Origin header, a browser's Sec-Fetch-Site must not say cross-site/same-site.
- A request body must be JSON, so an HTML form or text/plain post can never reach an endpoint. The binary uploads
  in BINARY_UPLOADS are the only exceptions, and only with their own content types (an HTML form can't send
  application/octet-stream or image/*).
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any
from urllib.parse import urlsplit

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
DOCS_PATHS = ("/api/docs", "/api/openapi.json")
# The only writes that may send a non-JSON body: a super admin uploading an installer to the software library or a
# signed agent release bundle, and a PC uploading a screenshot with its one-time token. The Origin check still
# applies to all of them.
BINARY_UPLOADS: dict[str, set[str]] = {
    "/api/software/upload": {"application/octet-stream"},
    "/api/agent/screenshots": {"application/octet-stream", "image/jpeg", "image/png"},
    "/api/agent-updates/releases": {"application/octet-stream"},
}
# The file explorer's upload (Remote -> Files): a file to a PC, the path carries the device and the file session.
FILES_UPLOAD = re.compile(r"^/api/devices/\d+/files/sessions/[A-Za-z0-9_-]{8,64}/upload$")
# The Orbit Signer on the host PC uploading the release it just signed (request 138, routers/signing.py).
SIGNER_UPLOAD = re.compile(r"^/api/signer/jobs/\d+/release$")


def binary_types(path: str) -> set[str] | None:
    """The non-JSON body types this POST path may send (None: JSON only)."""
    clean = path.rstrip("/")
    if FILES_UPLOAD.match(clean) or SIGNER_UPLOAD.match(clean):
        return {"application/octet-stream"}
    return BINARY_UPLOADS.get(clean)


API_HEADERS: list[tuple[bytes, bytes]] = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"cache-control", b"no-store"),
]
API_CSP = (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'; base-uri 'none'")
# Request state key (scope["state"]): a ready Set-Cookie header value that a dependency wants on the response, e.g. a
# remembered session's renewed cookie (deps.session_user). Added only when the response doesn't set that cookie
# itself, so login, logout and a password change keep the cookie they chose.
SET_COOKIE_STATE = "orbit_set_cookie"


def _with_state_cookie(scope: Scope, raw: list[tuple[bytes, bytes]]) -> None:
    state = scope.get("state")
    cookie = state.get(SET_COOKIE_STATE) if isinstance(state, dict) else None
    if not isinstance(cookie, bytes) or b"=" not in cookie:
        return
    prefix = cookie.split(b"=", 1)[0] + b"="
    if not any(k.lower() == b"set-cookie" and v.startswith(prefix) for k, v in raw):
        raw.append((b"set-cookie", cookie))


def _origin_key(value: str) -> str | None:
    """'https://Orbit:443/' -> 'orbit:443' style host:port key; None if it isn't an http(s) origin."""
    try:
        parts = urlsplit(value.strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return f"{parts.hostname.lower()}:{port}"


def _host_keys(host: str) -> set[str]:
    """Host header 'orbit:8443' -> keys for http and https (the scheme is lost behind the proxy)."""
    host = host.strip().lower()
    if not host:
        return set()
    if host.startswith("[") and "]" in host:  # IPv6 literal
        name, _, rest = host[1:].partition("]")
        port = rest[1:] if rest.startswith(":") else ""
    elif host.count(":") == 1:
        name, _, port = host.partition(":")
    else:
        name, port = host, ""
    if port:
        return {f"{name}:{port}"}
    return {f"{name}:80", f"{name}:443"}


class ApiHardeningMiddleware:
    def __init__(self, app: ASGIApp, allowed_origins: list[str]) -> None:
        self.app = app
        self.allowed = {k for k in (_origin_key(o) for o in allowed_origins) if k}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not str(scope.get("path", "")).startswith("/api"):
            await self.app(scope, receive, send)
            return
        path = str(scope["path"])
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        method = str(scope.get("method", "GET")).upper()

        if method not in SAFE_METHODS:
            problem = self._check_write(headers, binary_types(path) if method == "POST" else None)
            if problem is not None:
                await self._reject(send, *problem)
                return

        is_docs = path.startswith(DOCS_PATHS)

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                raw = list(message.get("headers", []))
                present = {k.lower() for k, _ in raw}
                extra = API_HEADERS if is_docs else [*API_HEADERS, API_CSP]
                raw.extend((k, v) for k, v in extra if k not in present)
                _with_state_cookie(scope, raw)
                message["headers"] = raw
            await send(message)

        await self.app(scope, receive, send_with_headers)

    def _check_write(self, headers: dict[str, str], binary_ok: set[str] | None = None) -> tuple[int, str, str] | None:
        origin = headers.get("origin")
        if origin is not None:
            key = _origin_key(origin)
            host_ok = key is not None and (
                key in _host_keys(headers.get("host", "")) or key in _host_keys(headers.get("x-forwarded-host", ""))
            )
            if not (host_ok or (key is not None and key in self.allowed)):
                return 403, "bad_origin", "This request came from another web page and was blocked"
        elif headers.get("sec-fetch-site", "").lower() in ("cross-site", "same-site"):
            return 403, "bad_origin", "This request came from another web page and was blocked"

        has_body = headers.get("transfer-encoding") is not None or headers.get("content-length", "0") not in ("", "0")
        if has_body:
            ctype = headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if ctype != "application/json" and not (binary_ok and ctype in binary_ok):
                return 415, "unsupported_media_type", "Send the request body as JSON (Content-Type: application/json)"
        return None

    @staticmethod
    async def _reject(send: Send, status: int, code: str, detail: str) -> None:
        body = json.dumps({"detail": detail, "code": code}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    *API_HEADERS,
                    API_CSP,
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
