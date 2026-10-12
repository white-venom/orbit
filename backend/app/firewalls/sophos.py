"""Sophos Firewall (SFOS) XML API, read-only: a Login request only.

API: POST https://<fw>:4444/webconsole/APIController with the form field `reqxml` (SFOS API help,
"Sophos Firewall API": https://docs.sophos.com/nsg/sophos-firewall/21.0/api/). The API must be switched on
under Backup & firmware > API with 192.168.5.67 as the allowed IP (docs/setup/04-firewall-prep.md).

The official SDK (github.com/sophos/sophos-firewall-sdk, PyPI `sophosfirewall-python`) wraps the same
endpoint with `requests`. Orbit sends the one read-only request itself with httpx so it gets the same
5 s timeouts, certificate pinning and httpx test mocks as the FortiGate client (see DECISIONS.md)."""

from __future__ import annotations

import re
from xml.etree import ElementTree
from xml.sax.saxutils import escape

from .base import ApiError, ApiProbe, HttpsApiClient

API_PATH = "/webconsole/APIController"
LOGIN_OK = "authentication successful"


def api_version_to_firmware(version: str | None) -> str | None:
    """APIVersion "2000.1" / "1905.1" / "2100.1" -> "SFOS 20.0" / "SFOS 19.5" / "SFOS 21.0" (major.minor only)."""
    m = re.match(r"^(\d{2})(\d{2})\.\d+$", version or "")
    return f"SFOS {int(m.group(1))}.{int(m.group(2))}" if m else None


class SophosClient(HttpsApiClient):
    brand = "sophos"

    def _post(self, inner: str) -> ElementTree.Element:
        if not self.creds.username:
            raise ApiError("No API username saved (Sophos needs the API admin's username and password).")
        login = (
            f"<Login><Username>{escape(self.creds.username)}</Username>"
            f"<Password>{escape(self.creds.secret or '')}</Password></Login>"
        )
        xml = f"<Request>{login}{inner}</Request>"
        resp = self.request("POST", API_PATH, data={"reqxml": xml}, headers={"Accept": "application/xml"})
        if resp.status_code != 200:
            raise ApiError(f"SFOS API answered HTTP {resp.status_code}.")
        if b"<!DOCTYPE" in resp.content or b"<!ENTITY" in resp.content:
            raise ApiError("SFOS API answer contains a DTD; refused.")
        try:
            return ElementTree.fromstring(resp.content)
        except ElementTree.ParseError as exc:
            raise ApiError("SFOS API did not return XML (is the API switched on?).") from exc

    def probe(self) -> ApiProbe:
        try:
            root = self._post("")
        except ApiError as exc:
            return ApiProbe(ok=False, message=f"SFOS API: {exc}", kind=exc.kind)
        api_version = root.get("APIVersion")
        status = (root.findtext("Login/status") or "").strip()
        if status.lower() == LOGIN_OK:
            firmware = api_version_to_firmware(api_version)
            return ApiProbe(
                ok=True,
                message=f"SFOS API OK: login accepted (API version {api_version or 'unknown'}).",
                firmware=firmware,
                extra={"api_version": api_version},
            )
        # e.g. <Status code="534">API operations are not allowed from the requester IP address.</Status>
        error = (root.findtext("Status") or "").strip()
        detail = status or error or "no login status in the answer"
        return ApiProbe(ok=False, message=f"SFOS API: login failed ({detail}).", extra={"api_version": api_version})
