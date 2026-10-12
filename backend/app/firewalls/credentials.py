"""The saved API login of a firewall, kept Fernet-encrypted in `Firewall.api_token_secret`.

Stored value (after decryption):
- a plain string: just the FortiGate REST API token (the original format, still used when nothing else is set);
- or a JSON object marked with "orbit_api": 1 when more is saved:
  {"orbit_api": 1, "secret": "...", "username": "...", "port": 4444, "cert_sha256": "ab12..."}
  - secret: FortiGate API token, or the Sophos API admin's password
  - username: Sophos API admin (FortiGate tokens have no username)
  - port: HTTPS admin port when it isn't the brand default (FortiGate 443, Sophos 4444)
  - cert_sha256: pinned SHA-256 fingerprint of the firewall's self-signed HTTPS certificate (not secret,
    but kept here so that a changed management IP drops it together with the login)
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

MARKER = "orbit_api"
DEFAULT_PORTS = {"fortigate": 443, "sophos": 4444}
_HEX = re.compile(r"^[0-9a-f]{64}$")
_SHA1 = re.compile(r"^[0-9a-f]{40}$")
# Invisible marks that come along when a fingerprint is copied (the Windows certificate dialog adds U+200E).
_INVISIBLE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")
# A leading label as browsers, openssl and FortiOS print it: "SHA-256", "SHA256 Fingerprint=", "sha256/".
_LABEL = re.compile(r"^(?:sha[\s\-]?256)?\s*(?:fingerprint)?\s*[:=/]?\s*")


def normalize_fingerprint(value: str) -> str:
    """'AB:CD:..' / 'ab cd ..' / 'sha256/abcd..' / 'SHA256 Fingerprint=AB:..' -> 64 lowercase hex characters.
    ValueError if it is not a SHA-256 fingerprint."""
    text = _LABEL.sub("", _INVISIBLE.sub("", value).strip().lower(), count=1)
    text = re.sub(r"[\s:\-]", "", text)
    if _SHA1.match(text):
        raise ValueError(
            "api_cert_sha256: that is a SHA-1 fingerprint (40 hex characters); Orbit needs the SHA-256 one (64)"
        )
    if not _HEX.match(text):
        raise ValueError("api_cert_sha256 must be a SHA-256 fingerprint (64 hex characters, colons allowed)")
    return text


def pretty_fingerprint(hex_value: str) -> str:
    """'ab12..' -> 'AB:12:..', the way browsers and FortiOS show it, so people can compare it by eye."""
    v = hex_value.upper()
    return ":".join(v[i : i + 2] for i in range(0, len(v), 2))


@dataclass
class ApiCredentials:
    secret: str | None = None
    username: str | None = None
    port: int | None = None
    cert_sha256: str | None = None

    def port_for(self, brand: str) -> int:
        return self.port or DEFAULT_PORTS.get(brand, 443)

    def is_empty(self) -> bool:
        return not (self.secret or self.username or self.port or self.cert_sha256)


def encode(creds: ApiCredentials) -> str:
    if creds.secret and not (creds.username or creds.port or creds.cert_sha256):
        return creds.secret
    data: dict[str, Any] = {MARKER: 1, "secret": creds.secret}
    if creds.username:
        data["username"] = creds.username
    if creds.port:
        data["port"] = creds.port
    if creds.cert_sha256:
        data["cert_sha256"] = creds.cert_sha256
    return json.dumps(data)


def decode(raw: str | None) -> ApiCredentials | None:
    if raw is None:
        return None
    if raw.startswith("{"):
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if isinstance(data, dict) and data.get(MARKER) == 1:
            port = data.get("port")
            return ApiCredentials(
                secret=data.get("secret") or None,
                username=data.get("username") or None,
                port=int(port) if isinstance(port, int) and 0 < port < 65536 else None,
                cert_sha256=data.get("cert_sha256") or None,
            )
    return ApiCredentials(secret=raw)


def merge(current: ApiCredentials | None, changes: dict[str, Any]) -> ApiCredentials | None:
    """Apply the api_* fields of a create/PATCH body. `api_token: null/""` clears the whole login."""
    if "api_token" in changes and not changes["api_token"]:
        return None
    out = ApiCredentials(**vars(current)) if current else ApiCredentials()
    if changes.get("api_token"):
        out.secret = changes["api_token"]
    if "api_username" in changes:
        out.username = changes["api_username"] or None
    if "api_port" in changes:
        out.port = changes["api_port"] or None
    if "api_cert_sha256" in changes:
        value = changes["api_cert_sha256"]
        out.cert_sha256 = normalize_fingerprint(value) if value else None
    return None if out.is_empty() else out
