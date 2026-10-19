"""FortiOS REST API, read-only (GET only), with an API token (Authorization: Bearer).

Endpoints (FortiOS 7.x REST API reference, "Monitor API" and "CMDB API", https://fndn.fortinet.net/):
- GET /api/v2/monitor/system/status          model, hostname, serial, version, build
- GET /api/v2/monitor/system/resource/usage  cpu / mem / session "current" values
- GET /api/v2/monitor/vpn/ipsec              IPsec tunnels with their phase-2 selectors (proxyid[].status)
- GET /api/v2/monitor/system/interface       interfaces with link state and byte counters
- Request 53, the IPs and ports panel (PHASE4-PLAN.md §3.6): GET /api/v2/cmdb/system/interface (IP, role, admin
  access), /cmdb/firewall/vip (port-forwards), /cmdb/firewall/policy (rules), /cmdb/firewall.service/custom (ports)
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

    # ---- Request 53: the read-only panel (IPs, port-forwards, rules and the ports they open) ----

    def _results(self, path: str) -> list[dict[str, Any]]:
        rows = self._get(path).get("results")
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []

    def panel(self) -> dict[str, Any]:
        """The four CMDB tables, mapped (map_panel). A part the read-only profile can't read is left empty with a
        note; the login itself must work (the interfaces' errors about login, network or TLS are raised)."""
        parts: dict[str, list[dict[str, Any]]] = {}
        notes: list[str] = []
        for key, path, what in (
            ("interfaces", "/api/v2/cmdb/system/interface", "interfaces"),
            ("vips", "/api/v2/cmdb/firewall/vip", "port-forwards (virtual IPs)"),
            ("policies", "/api/v2/cmdb/firewall/policy", "firewall rules"),
            ("services", "/api/v2/cmdb/firewall.service/custom", "service ports"),
        ):
            try:
                parts[key] = self._results(path)
            except ApiError as exc:
                if key == "interfaces" and exc.kind != "forbidden":
                    raise
                parts[key] = []
                notes.append(f"{what} not readable ({exc})")
        return map_panel(parts["interfaces"], parts["vips"], parts["policies"], parts["services"], notes)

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


# ---- Request 53: mapping FortiOS CMDB rows to the panel (pure, tested without a firewall) ----


def _names(v: Any) -> list[str]:
    """FortiOS lists of {"name": ...} (srcintf, dstaddr, service...) as plain names."""
    return [str(x.get("name")) for x in v if isinstance(x, dict) and x.get("name")] if isinstance(v, list) else []


def _cidr(ip_mask: Any) -> str | None:
    """ "192.168.5.1 255.255.255.0" -> "192.168.5.1/24"; "0.0.0.0 0.0.0.0" (no address) -> None."""
    parts = str(ip_mask or "").split()
    if len(parts) != 2 or parts[0] == "0.0.0.0":
        return None
    try:
        bits = sum(bin(int(o)).count("1") for o in parts[1].split("."))
    except ValueError:
        return parts[0]
    return f"{parts[0]}/{bits}"


def _ports(svc: dict[str, Any]) -> str:
    """The ports behind a custom service: "TCP 80 443, UDP 53" (FortiOS "dst[-dst2][:src]" ranges, source dropped)."""
    out = []
    for proto, key in (("TCP", "tcp-portrange"), ("UDP", "udp-portrange"), ("SCTP", "sctp-portrange")):
        ranges = [r.split(":")[0] for r in str(svc.get(key) or "").split() if r]
        if ranges:
            out.append(f"{proto} {' '.join(ranges)}")
    if not out and svc.get("protocol"):
        out.append(str(svc["protocol"]))
    return ", ".join(out)


# Built-in FortiOS service names Orbit can name without reading them (the custom table holds only the custom ones).
_BUILTIN_PORTS = {
    "ALL": "all ports",
    "ALL_TCP": "TCP 1-65535",
    "ALL_UDP": "UDP 1-65535",
    "ALL_ICMP": "ICMP",
    "PING": "ICMP echo",
    "HTTP": "TCP 80",
    "HTTPS": "TCP 443",
    "SSH": "TCP 22",
    "RDP": "TCP 3389",
    "DNS": "TCP 53, UDP 53",
    "SMTP": "TCP 25",
    "FTP": "TCP 21",
    "NTP": "UDP 123",
    "SNMP": "UDP 161-162",
}


def map_panel(
    interfaces: list[dict[str, Any]],
    vips: list[dict[str, Any]],
    policies: list[dict[str, Any]],
    services: list[dict[str, Any]],
    notes: list[str] | None = None,
) -> dict[str, Any]:
    ports = {str(s.get("name")): _ports(s) for s in services if s.get("name")}
    return {
        "interfaces": [
            {
                "name": str(i.get("name") or ""),
                "alias": str(i.get("alias") or "") or None,
                "role": str(i.get("role") or "") or None,
                "ip": _cidr(i.get("ip")),
                "vlan": i.get("vlanid") or None,
                # The firewall's own admin access on this interface ("ping https ssh"): HTTPS / SSH on a WAN is a risk.
                "access": [a for a in str(i.get("allowaccess") or "").split() if a],
                "enabled": str(i.get("status") or "up") != "down",
            }
            for i in interfaces
            if i.get("name")
        ],
        "port_forwards": [
            {
                "name": str(v.get("name") or ""),
                "external_ip": str(v.get("extip") or "") or None,
                "external_interface": str(v.get("extintf") or "") or None,
                "external_port": str(v.get("extport") or "") or None if v.get("portforward") == "enable" else None,
                "internal_ip": ", ".join(
                    str(m.get("range")) for m in v.get("mappedip") or [] if isinstance(m, dict) and m.get("range")
                )
                or None,
                "internal_port": str(v.get("mappedport") or "") or None if v.get("portforward") == "enable" else None,
                "protocol": str(v.get("protocol") or "") or None if v.get("portforward") == "enable" else "all",
            }
            for v in vips
            if v.get("name")
        ],
        "rules": [
            {
                "id": p.get("policyid"),
                "name": str(p.get("name") or "") or None,
                "from": _names(p.get("srcintf")),
                "to": _names(p.get("dstintf")),
                "sources": _names(p.get("srcaddr")),
                "destinations": _names(p.get("dstaddr")),
                "services": [
                    {"name": n, "ports": ports.get(n) or _BUILTIN_PORTS.get(n.upper()) or None}
                    for n in _names(p.get("service"))
                ],
                "action": str(p.get("action") or "") or None,
                "enabled": str(p.get("status") or "enable") == "enable",
            }
            for p in policies
        ],
        "notes": list(notes or []),
    }
