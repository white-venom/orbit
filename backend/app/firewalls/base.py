"""Shared HTTPS plumbing for the read-only firewall API clients: 5 s timeouts, TLS verification on by
default, and optional pinning of a self-signed certificate by its SHA-256 fingerprint.

Every failure is one plain-English line that says what is wrong and what to ask the firewall team for
(no route, timeout, refused, reset, TLS, certificate). `source_ip` is the address the firewall sees Orbit
come from (the host's IP behind the VM's NAT, ORBIT_FIREWALL_SOURCE_IP), so the line can name it."""

from __future__ import annotations

import errno
import hashlib
import ipaddress
import socket
import ssl
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from .credentials import ApiCredentials, pretty_fingerprint

DEFAULT_TIMEOUT = 5.0
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
DEFAULT_SOURCE = "the Orbit server"

CertFetcher = Callable[[str, int, float], str]

# errno values on Linux (the Orbit VM) and Windows (WSA*), so the same words come out on both.
_REFUSED = {errno.ECONNREFUSED, 10061}
_NO_ROUTE = {errno.EHOSTUNREACH, errno.ENETUNREACH, 10065, 10051}
_RESET = {errno.ECONNRESET, errno.ECONNABORTED, errno.EPIPE, 10054, 10053}
_TIMED_OUT = {errno.ETIMEDOUT, 10060}


class ApiError(RuntimeError):
    """`kind`: timeout | no_route | refused | reset | tls | cert_untrusted | cert_mismatch | auth | forbidden |
    locked | wrong_port | http | answer | setup | other."""

    def __init__(self, message: str, kind: str = "other") -> None:
        super().__init__(message)
        self.kind = kind


@dataclass
class ApiProbe:
    ok: bool
    message: str
    firmware: str | None = None
    model: str | None = None
    hostname: str | None = None
    serial: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    kind: str | None = None  # ApiError.kind of a failed probe


def fetch_cert_sha256(host: str, port: int, timeout: float = DEFAULT_TIMEOUT) -> str:
    """SHA-256 of the certificate the server presents. No verification and nothing is sent but the TLS
    handshake, so it is safe to call before any secret goes out."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with socket.create_connection((host, port), timeout=timeout) as raw, ctx.wrap_socket(raw) as tls:
        der = tls.getpeercert(binary_form=True)
    if not der:
        raise ApiError("The firewall sent no TLS certificate.", "tls")
    return hashlib.sha256(der).hexdigest()


def _peer_sha256(resp: httpx.Response) -> str | None:
    stream = resp.extensions.get("network_stream")
    if stream is None:
        return None
    ssl_obj = stream.get_extra_info("ssl_object")
    if ssl_obj is None:
        return None
    der = ssl_obj.getpeercert(binary_form=True)
    return hashlib.sha256(der).hexdigest() if der else None


def _url_host(host: str) -> str:
    try:
        return f"[{host}]" if ipaddress.ip_address(host).version == 6 else host
    except ValueError:
        return host


def _causes(exc: BaseException) -> list[BaseException]:
    """The exception and what it was raised from (httpx -> httpcore -> OSError)."""
    out: list[BaseException] = []
    cur: BaseException | None = exc
    while cur is not None and cur not in out and len(out) < 8:
        out.append(cur)
        cur = cur.__cause__ or cur.__context__
    return out


def classify_network_error(exc: BaseException) -> str:
    """timeout | no_route | refused | reset | tls | other, from the exception chain (errno first, then text)."""
    chain = _causes(exc)
    for e in chain:
        if isinstance(e, httpx.TimeoutException | TimeoutError | socket.timeout):
            return "timeout"
        if isinstance(e, ssl.SSLError):
            return "tls"
        if isinstance(e, ConnectionRefusedError):
            return "refused"
        if isinstance(e, ConnectionResetError | ConnectionAbortedError | BrokenPipeError):
            return "reset"
        if isinstance(e, OSError) and e.errno is not None:
            code = int(e.errno)
            if code in _REFUSED:
                return "refused"
            if code in _NO_ROUTE:
                return "no_route"
            if code in _RESET:
                return "reset"
            if code in _TIMED_OUT:
                return "timeout"
    text = " ".join(str(e) for e in chain).lower()
    if "timed out" in text or "timeout" in text:
        return "timeout"
    if "no route" in text or "unreachable" in text:
        return "no_route"
    if "refused" in text:
        return "refused"
    if "reset" in text or "aborted" in text:
        return "reset"
    if "ssl" in text or "tls" in text or "handshake" in text:
        return "tls"
    return "other"


def network_message(kind: str, host: str, port: int, timeout: float, source: str, detail: str = "") -> str:
    """One line per network failure, with what to ask the firewall / network team for."""
    if kind == "timeout":
        return (
            f"No answer from {host}:{port} within {timeout:g} s (timeout). Ask the firewall team to allow HTTPS "
            f"admin access from {source} on the interface that has {host}, and to allow TCP {port} from {source} "
            f"to {host} on any firewall in between."
        )
    if kind == "no_route":
        return (
            f"No network route from Orbit to {host}. Ask the network team for a route and an allow rule from "
            f"{source} to {host}, TCP {port}."
        )
    if kind == "refused":
        return (
            f"{host} refused TCP {port}: HTTPS admin access is off on that interface, or {port} is not the admin "
            f"port. Ask the firewall team to allow HTTPS admin access from {source} and for the HTTPS admin port."
        )
    if kind == "reset":
        return (
            f"{host}:{port} closed the connection: a firewall rule or the admin trusted-host list blocks {source}. "
            f"Ask the firewall team to allow {source}."
        )
    if kind == "tls":
        return (
            f"The TLS handshake with {host}:{port} failed{f' ({detail})' if detail else ''}: {port} may not be the "
            "firewall's HTTPS admin port. Ask the firewall team for the HTTPS admin port."
        )
    return f"Could not reach {host}:{port}{f' ({detail})' if detail else ''}."


class HttpsApiClient:
    """TLS rules:
    - No pin saved: normal certificate verification (a self-signed firewall cert fails with a clear message
      that shows the fingerprint seen, so an admin can compare it with the firewall and pin it).
    - Pin saved: the certificate is checked against the pin in a bare TLS handshake before any request that
      carries the token/password, and again on every response."""

    brand = ""

    def __init__(
        self,
        host: str,
        creds: ApiCredentials,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        verify: bool = True,
        transport: httpx.BaseTransport | None = None,
        cert_fetcher: CertFetcher | None = None,
        source_ip: str | None = None,
    ) -> None:
        if not creds.secret:
            raise ApiError("No API login saved.", "setup")
        self.host = host
        self.port = creds.port_for(self.brand)
        self.creds = creds
        self.timeout = timeout
        self.source = source_ip or DEFAULT_SOURCE
        self._pin = creds.cert_sha256
        self._pin_checked = False
        self._cert_fetcher = cert_fetcher or fetch_cert_sha256
        self.base_url = f"https://{_url_host(host)}:{self.port}"
        self._http = httpx.Client(
            timeout=timeout,
            verify=False if self._pin else verify,
            transport=transport,
            follow_redirects=False,
            limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
        )

    def close(self) -> None:
        self._http.close()

    def _network_error(self, exc: BaseException) -> ApiError:
        kind = classify_network_error(exc)
        detail = ""
        if kind in ("tls", "other"):
            detail = str(getattr(exc, "reason", "") or exc).strip()[:120]
        return ApiError(network_message(kind, self.host, self.port, self.timeout, self.source, detail), kind)

    def _mismatch(self, seen: str, when: str = "") -> ApiError:
        return ApiError(
            f"The HTTPS certificate on {self.host}:{self.port}{when} does not match the saved SHA-256 fingerprint: "
            f"the firewall shows {pretty_fingerprint(seen)}, Orbit has {pretty_fingerprint(self._pin or '')}. "
            "Nothing was sent. Ask the firewall team which certificate the HTTPS admin page uses and its SHA-256; "
            "if they confirm the one shown here, save it in Edit.",
            "cert_mismatch",
        )

    def _check_pin_first(self) -> None:
        if not self._pin or self._pin_checked:
            return
        try:
            seen = self._cert_fetcher(self.host, self.port, self.timeout)
        except OSError as exc:  # also socket.timeout and ssl.SSLError
            raise self._network_error(exc) from exc
        if seen != self._pin:
            raise self._mismatch(seen)
        self._pin_checked = True

    def _check_pin_after(self, resp: httpx.Response) -> None:
        if not self._pin:
            return
        seen = _peer_sha256(resp)
        if seen is not None and seen != self._pin:
            raise self._mismatch(seen, " changed during the request and")

    def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        self._check_pin_first()
        try:
            resp = self._http.request(method, self.base_url + path, **kwargs)
        except httpx.ConnectError as exc:
            if "CERTIFICATE_VERIFY_FAILED" in str(exc):
                raise ApiError(self._untrusted_message(), "cert_untrusted") from exc
            raise self._network_error(exc) from exc
        except httpx.HTTPError as exc:  # timeouts, resets, protocol errors
            raise self._network_error(exc) from exc
        self._check_pin_after(resp)
        if len(resp.content) > MAX_RESPONSE_BYTES:
            raise ApiError("The firewall's answer is too large.", "answer")
        return resp

    def _untrusted_message(self) -> str:
        msg = f"The HTTPS certificate of {self.host}:{self.port} is not trusted (self-signed)."
        try:
            seen = self._cert_fetcher(self.host, self.port, self.timeout)
            msg += (
                f" Its SHA-256 fingerprint is {pretty_fingerprint(seen)}. Ask the firewall team to confirm it, "
                'then paste it as "Certificate SHA-256" in Edit.'
            )
        except (OSError, ApiError):
            msg += ' Ask the firewall team for its SHA-256 fingerprint and paste it as "Certificate SHA-256" in Edit.'
        return msg

    def probe(self) -> ApiProbe:  # pragma: no cover - implemented by each brand
        raise NotImplementedError
