"""SNMPv3 settings of a firewall: the protocol names Orbit accepts and their Zabbix 7.0 codes.

Zabbix 7.0 host interface `details` (API reference, "Host interface object"):
- authprotocol: 0 MD5, 1 SHA1, 2 SHA224, 3 SHA256, 4 SHA384, 5 SHA512
- privprotocol: 0 DES, 1 AES128, 2 AES192, 3 AES256, 4 AES192C, 5 AES256C ("C" = the Cisco key extension)

The names firewalls show differ from Zabbix's (FortiOS `set priv-proto aes|aes256|aes256cisco|des`, Sophos
"AES" / "SHA256"), so common spellings are accepted and stored in Orbit's own form: on a FortiGate and a
Sophos, plain "AES" is AES-128."""

from __future__ import annotations

import re
from typing import Any

AUTH_CODES: dict[str, int] = {"md5": 0, "sha1": 1, "sha224": 2, "sha256": 3, "sha384": 4, "sha512": 5}
PRIV_CODES: dict[str, int] = {"des": 0, "aes128": 1, "aes192": 2, "aes256": 3, "aes192c": 4, "aes256c": 5}

_AUTH_ALIASES = {"sha": "sha1", "hmacsha": "sha1", "hmacmd5": "md5"}
_PRIV_ALIASES = {
    "aes": "aes128",  # FortiGate and Sophos "AES" = CFB128-AES-128
    "cfbaes128": "aes128",
    "aes256cisco": "aes256c",
    "aes192cisco": "aes192c",
    "cbcdes": "des",
}

# The SNMP keys a firewall's settings may carry (the switch form's SNMPv3 keys, plus the port).
SNMP_KEYS = {
    "version",
    "security_name",
    "auth_protocol",
    "auth_passphrase",
    "priv_protocol",
    "priv_passphrase",
    "port",
    "community",
}


def _squash(value: str) -> str:
    return re.sub(r"[\s_\-]", "", value.strip().lower())


def normalize_auth(value: str) -> str:
    """'SHA-256' / 'sha256' / 'SHA' -> 'sha256' / 'sha256' / 'sha1'. ValueError if unknown."""
    text = _squash(value)
    text = _AUTH_ALIASES.get(text, text)
    if text not in AUTH_CODES:
        raise ValueError("snmp.auth_protocol: use one of " + ", ".join(AUTH_CODES))
    return text


def normalize_priv(value: str) -> str:
    """'AES' / 'AES-128' / 'aes256cisco' -> 'aes128' / 'aes128' / 'aes256c'. ValueError if unknown."""
    text = _squash(value)
    text = _PRIV_ALIASES.get(text, text)
    if text not in PRIV_CODES:
        raise ValueError(
            "snmp.priv_protocol: use one of " + ", ".join(PRIV_CODES) + ' (a FortiGate or Sophos "AES" is aes128)'
        )
    return text


# The first API contract's names, still accepted and stored under the names the Zabbix mapping reads.
KEY_ALIASES = {
    "username": "security_name",
    "user": "security_name",
    "auth_password": "auth_passphrase",
    "priv_password": "priv_passphrase",
}


def clean_settings(snmp: dict[str, Any]) -> dict[str, Any]:
    """Check and normalise the SNMP settings of a create/PATCH body. Empty values stay empty (in an edit
    they mean "keep the saved one"). ValueError with a field-level message for anything Orbit can't use."""
    renamed: dict[str, Any] = {}
    for key, value in snmp.items():
        name = KEY_ALIASES.get(key, key)
        if name not in renamed or renamed[name] in (None, ""):
            renamed[name] = value
    unknown = sorted(set(renamed) - SNMP_KEYS)
    if unknown:
        raise ValueError("snmp: unknown field " + ", ".join(unknown))
    out: dict[str, Any] = {}
    for key, value in renamed.items():
        if value is None or value == "":
            out[key] = value
            continue
        if key == "port":
            if isinstance(value, bool) or not isinstance(value, int | str) or not str(value).strip().isdigit():
                raise ValueError("snmp.port: a number from 1 to 65535")
            port = int(str(value).strip())
            if not 0 < port < 65536:
                raise ValueError("snmp.port: a number from 1 to 65535")
            out[key] = port
            continue
        if not isinstance(value, str):
            raise ValueError(f"snmp.{key}: text expected")
        if key == "version":
            v = value.strip().lower().removeprefix("v")
            if v not in ("2c", "3"):
                raise ValueError('snmp.version: "3" (SNMPv3) or "2c"')
            out[key] = v
        elif key == "auth_protocol":
            out[key] = normalize_auth(value)
        elif key == "priv_protocol":
            out[key] = normalize_priv(value)
        elif key == "security_name":
            if len(value.strip()) > 64:
                raise ValueError("snmp.security_name: at most 64 characters")
            out[key] = value.strip()
        else:  # passphrases, community: kept exactly as typed
            if len(value) > 128:
                raise ValueError(f"snmp.{key}: at most 128 characters")
            out[key] = value
    return out


def is_v3(snmp: dict[str, Any] | None) -> bool:
    return bool(snmp) and str((snmp or {}).get("version") or "3") == "3"


def usable(snmp: dict[str, Any] | None) -> bool:
    """Enough to poll: an SNMPv3 user name (with its passwords, if the user has them), or a v2c community."""
    if not snmp:
        return False
    if is_v3(snmp):
        return bool(str(snmp.get("security_name") or "").strip())
    return bool(snmp.get("community"))
