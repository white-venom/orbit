"""Shared HTTPS plumbing for the read-only firewall API clients: 5 s timeouts, TLS verification on by
default, and optional pinning of a self-signed certificate by its SHA-256 fingerprint."""

from __future__ import annotations

import hashlib
import ipaddress
import socket
import ssl
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from .credentials import ApiCredentials

DEFAULT_TIMEOUT = 5.0
MAX_RESPONSE_BYTES = 2 * 1024 * 1024

CertFetcher = Callable[[str, int, float], str]


class ApiError(RuntimeError):
    pass


@dataclass
class ApiProbe:
    ok: bool
    message: str
    firmware: str | None = None
    model: str | None = None
    hostname: str | None = None
    serial: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def fetch_cert_sha256(host: str, port: int, timeout: float = DEFAULT_TIMEOUT) -> str:
    """SHA-256 of the certificate the server presents. No verification and nothing is sent but the TLS
    handshake, so it is safe to call before any secret goes out."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with socket.create_connection((host, port), timeout=timeout) as raw, ctx.wrap_socket(raw) as tls:
        der = tls.getpeercert(binary_form=True)
    if not der:
        raise ApiError("The firewall sent no TLS certificate.")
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
    ) -> None:
        if not creds.secret:
            raise ApiError("No API login saved.")
        self.host = host
        self.port = creds.port_for(self.brand)
        self.creds = creds
        self.timeout = timeout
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

    def _check_pin_first(self) -> None:
        if not self._pin or self._pin_checked:
            return
        try:
            seen = self._cert_fetcher(self.host, self.port, self.timeout)
        except OSError as exc:
            raise ApiError(f"HTTPS {self.host}:{self.port} not reachable: {exc}") from exc
        if seen != self._pin:
            raise ApiError(f"Certificate fingerprint does not match the pinned one (seen {seen}). Nothing was sent.")
        self._pin_checked = True

    def _check_pin_after(self, resp: httpx.Response) -> None:
        if not self._pin:
            return
        seen = _peer_sha256(resp)
        if seen is not None and seen != self._pin:
            raise ApiError(f"Certificate fingerprint changed during the request (seen {seen}).")

    def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        self._check_pin_first()
        try:
            resp = self._http.request(method, self.base_url + path, **kwargs)
        except httpx.ConnectError as exc:
            if "CERTIFICATE_VERIFY_FAILED" in str(exc):
                raise ApiError(self._untrusted_message()) from exc
            raise ApiError(f"HTTPS {self.host}:{self.port} not reachable: {exc}") from exc
        except httpx.TimeoutException as exc:
            raise ApiError(f"HTTPS {self.host}:{self.port} timed out after {self.timeout:g} s.") from exc
        except httpx.HTTPError as exc:
            raise ApiError(f"HTTPS request failed: {exc}") from exc
        self._check_pin_after(resp)
        if len(resp.content) > MAX_RESPONSE_BYTES:
            raise ApiError("The firewall's answer is too large.")
        return resp

    def _untrusted_message(self) -> str:
        msg = "The firewall's HTTPS certificate is not trusted (self-signed?)."
        try:
            seen = self._cert_fetcher(self.host, self.port, self.timeout)
            msg += f" Its SHA-256 fingerprint is {seen}. Compare it with the firewall, then save it as api_cert_sha256."
        except (OSError, ApiError):
            pass
        return msg

    def probe(self) -> ApiProbe:  # pragma: no cover - implemented by each brand
        raise NotImplementedError
