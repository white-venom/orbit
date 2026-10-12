"""FortiOS REST API, read-only (GET /api/v2/monitor/... only), with an API token (Authorization: Bearer).

Endpoints (FortiOS 7.x REST API reference, "Monitor API", https://fndn.fortinet.net/):
- GET /api/v2/monitor/system/status          model, hostname, serial, version, build
- GET /api/v2/monitor/system/resource/usage  cpu / mem / session "current" values
- GET /api/v2/monitor/vpn/ipsec              IPsec tunnels with their phase-2 selectors (proxyid[].status)
- GET /api/v2/monitor/system/interface       interfaces with link state and byte counters
The token belongs to a REST API admin with a read-only profile and trusted host 192.168.5.67
(docs/setup/04-firewall-prep.md)."""

from __future__ import annotations

from typing import Any

import httpx

from .base import ApiError, ApiProbe, HttpsApiClient

STATUS_PATH = "/api/v2/monitor/system/status"


class FortiGateClient(HttpsApiClient):
    brand = "fortigate"

    def _wrong_port(self, what: str) -> ApiError:
        return ApiError(
            f"{self.host}:{self.port} {what}: this is not the FortiOS HTTPS admin port (it may be the SSL-VPN "
            'portal). Ask the firewall team for the HTTPS admin port ("admin-sport") and enter it as API port.',
            "wrong_port",
        )

    def _status_error(self, resp: httpx.Response, path: str, first: bool) -> ApiError:
        """One line per HTTP answer that isn't 200. `first`: the login check (system/status); later calls only
        read optional extras, where a 403 means a missing read permission, not a trusted-host problem."""
        code = resp.status_code
        if code == 401:
            return ApiError(
                "The firewall did not accept the API token (HTTP 401). Ask the firewall team to check the REST API "
                "admin's key (generate a new one if unsure and send it) and that its trusted hosts include "
                f"{self.source}.",
                "auth",
            )
        if code == 403 and first:
            return ApiError(
                f"The firewall refused the API request (HTTP 403): the REST API admin's trusted hosts must include "
                f"{self.source}, and its admin profile needs read access. Ask the firewall team to check both.",
                "forbidden",
            )
        if code == 403:
            return ApiError("no read permission for this in the API admin's profile (HTTP 403)", "forbidden")
        if code == 429:
            return ApiError(
                f"The firewall has locked out {self.source} after failed logins (HTTP 429). Wait a few minutes, "
                "check the token, then test again.",
                "locked",
            )
        if first and 300 <= code < 400:
            where = resp.headers.get("location") or "another page"
            return self._wrong_port(f"redirects to {where[:80]} (HTTP {code})")
        if first and code in (404, 405):
            return self._wrong_port(f"has no FortiOS REST API (HTTP {code})")
        if code >= 500:
            return ApiError(
                f"The FortiOS API answered HTTP {code} (an error on the firewall). Test again; if it repeats, ask "
                "the firewall team to check the REST API.",
                "http",
            )
        return ApiError(f"FortiOS API {path} answered HTTP {code}.", "http")

    def _get(self, path: str) -> dict[str, Any]:
        first = path == STATUS_PATH
        resp = self.request(
            "GET", path, headers={"Authorization": f"Bearer {self.creds.secret}", "Accept": "application/json"}
        )
        if resp.status_code != 200:
            raise self._status_error(resp, path, first)
        try:
            data = resp.json()
        except ValueError as exc:
            if first:
                raise self._wrong_port("answered with a web page, not FortiOS JSON") from exc
            raise ApiError(f"FortiOS API {path} did not return JSON.", "answer") from exc
        if not isinstance(data, dict):
            raise ApiError(f"FortiOS API {path} returned an unexpected answer.", "answer")
        return data

    def status(self) -> dict[str, Any]:
        data = self._get(STATUS_PATH)
        res = data.get("results") if isinstance(data.get("results"), dict) else {}
        version = str(data.get("version") or "").strip()
        build = data.get("build")
        firmware = f"{version} build{int(build):04d}" if version and isinstance(build, int) else (version or None)
        model = " ".join(x for x in (str(res.get("model_name") or ""), str(res.get("model_number") or "")) if x)
        return {
            "firmware": firmware,
            "model": model or (str(res.get("model") or "") or None),
            "hostname": str(res.get("hostname") or "") or None,
            "serial": str(data.get("serial") or "") or None,
        }

    def resource_usage(self) -> dict[str, float | None]:
        res = self._get("/api/v2/monitor/system/resource/usage").get("results") or {}

        def current(name: str) -> float | None:
            rows = res.get(name) if isinstance(res, dict) else None
            if isinstance(rows, list) and rows and isinstance(rows[0], dict):
                try:
                    return float(rows[0].get("current"))
                except (TypeError, ValueError):
                    return None
            return None

        return {"cpu_pct": current("cpu"), "mem_pct": current("mem"), "sessions": current("session")}

    def ipsec_tunnels(self) -> list[dict[str, Any]]:
        """[{name, up}] - a tunnel is up when any of its phase-2 selectors is up."""
        rows = self._get("/api/v2/monitor/vpn/ipsec").get("results") or []
        out = []
        for t in rows if isinstance(rows, list) else []:
            if not isinstance(t, dict) or not t.get("name"):
                continue
            p2 = t.get("proxyid") if isinstance(t.get("proxyid"), list) else []
            up = any(isinstance(p, dict) and str(p.get("status")).lower() == "up" for p in p2)
            out.append({"name": str(t["name"]), "up": up})
        return out

    def interfaces(self) -> dict[str, dict[str, Any]]:
        """name -> {link: bool|None, speed_mbps, rx_bytes, tx_bytes, alias}."""
        res = self._get("/api/v2/monitor/system/interface").get("results") or {}
        out: dict[str, dict[str, Any]] = {}
        for key, i in res.items() if isinstance(res, dict) else []:
            if not isinstance(i, dict):
                continue
            name = str(i.get("name") or key)
            out[name] = {
                "link": i.get("link") if isinstance(i.get("link"), bool) else None,
                "speed_mbps": i.get("speed"),
                "rx_bytes": i.get("rx_bytes"),
                "tx_bytes": i.get("tx_bytes"),
                "alias": str(i.get("alias") or ""),
            }
        return out

    def probe(self) -> ApiProbe:
        try:
            st = self.status()
        except ApiError as exc:
            return ApiProbe(ok=False, message=f"FortiOS API: {exc}", kind=exc.kind)
        parts = [f"FortiOS API OK: {st['model'] or 'FortiGate'}, {st['firmware'] or 'unknown firmware'}"]
        if st["hostname"]:
            parts[0] += f", hostname {st['hostname']}"
        extra: dict[str, Any] = {}
        # The rest is optional: a missing permission is reported, not treated as a failed login.
        try:
            usage = self.resource_usage()
            extra.update(usage)
            if usage["cpu_pct"] is not None:
                parts.append(f"CPU {usage['cpu_pct']:g} %, memory {usage['mem_pct'] or 0:g} %")
        except ApiError as exc:
            parts.append(f"resource usage not readable ({exc})")
        try:
            tunnels = self.ipsec_tunnels()
            extra["vpn_tunnels"] = tunnels
            parts.append(f"{sum(t['up'] for t in tunnels)}/{len(tunnels)} IPsec tunnels up")
        except ApiError as exc:
            parts.append(f"IPsec status not readable ({exc})")
        try:
            ifaces = self.interfaces()
            extra["interfaces"] = sorted(ifaces)
            parts.append(f"{len(ifaces)} interfaces")
        except ApiError as exc:
            parts.append(f"interfaces not readable ({exc})")
        return ApiProbe(
            ok=True,
            message=". ".join(parts) + ".",
            firmware=st["firmware"],
            model=st["model"],
            hostname=st["hostname"],
            serial=st["serial"],
            extra=extra,
        )
