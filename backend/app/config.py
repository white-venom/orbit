"""Application settings, read from environment variables with the ORBIT_ prefix."""

from __future__ import annotations

import base64
import hashlib
from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_SECRET = "orbit-dev-secret-change-me-before-going-live"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ORBIT_", env_file=".env", extra="ignore")

    env: Literal["dev", "prod"] = "dev"
    database_url: str = "sqlite:///./orbit-dev.db"
    secret_key: str = DEV_SECRET
    cookie_secure: bool = False
    data_source: Literal["demo", "zabbix"] = "demo"
    zabbix_url: str = ""
    zabbix_token: str = ""
    zabbix_verify_tls: bool = True
    # Zabbix host (monitored by the cloud proxy) that pings the static IPs from outside.
    zabbix_probe_host: str = "orbit-probe"
    # How often (seconds) Zabbix auto-registered hosts are copied into Orbit as pending devices (minimum 30). A run
    # never overlaps the next: the wait starts when a run ends. One run reads every Orbit host's orbit.* items (not
    # only the changed ones) but writes only what changed; ~0.5 s for 170 PCs on test data, so 60 s is safe.
    zabbix_sync_seconds: int = 60
    # Switches added from Orbit's "Add device" get a Zabbix host with these templates (comma separated)
    # in this host group. See infra/zabbix/README.md "Managed switches".
    zabbix_switch_templates: str = "Network Generic Device by SNMP,Orbit Switch SNMP"
    zabbix_switch_group: str = "Orbit/Switches"
    # Exchange lines get a Zabbix host ("orbit-line-<id>", ping checks of their probe IPs) in this group.
    zabbix_line_group: str = "Orbit/Lines"
    # Firewalls with SNMP settings in Orbit get a Zabbix host ("orbit-fw-<id>", template "FortiGate by SNMP" or
    # "Orbit Sophos SFOS by SNMP") in this group.
    zabbix_firewall_group: str = "Orbit/Firewalls"
    # The address firewalls see Orbit's SNMP and API traffic come from: the host's LAN IP behind the VM's NAT.
    # Only used in the "ask the firewall team to allow ..." hints. Change it when Orbit moves to another host.
    firewall_source_ip: str = "192.168.5.67"
    # Firewall syslog files (infra/syslog/syslog-ng.conf), read for "threats blocked 24h". Empty = off.
    syslog_dir: str = "/var/log/orbit-syslog"
    # The SNMP trap receiver's volume (read-only): only its intake counters (orbit-intake/, infra/snmptraps/
    # orbit-trap-limit.sh) are read, for the Firewalls page's "Log intake" line. Empty = off.
    snmptrap_dir: str = "/var/lib/orbit-snmptraps"
    # Comma separated list, e.g. "http://localhost:5173,https://orbit.office.lan"
    cors_origins: str = ""
    # Extra browser origins allowed to send POST/PATCH/DELETE (CSRF check), comma separated,
    # e.g. "https://orbit:8443,https://192.168.5.67:8443". A request whose Origin matches its own
    # Host header is always allowed, so this is only needed behind proxies that rewrite Host.
    allowed_origins: str = ""
    session_hours: int = 12
    # Days a sign-in with "Remember me on this computer" lasts (1-30). Without it the cookie ends when the browser
    # closes, and after session_hours at most.
    remember_days: int = Field(default=7, ge=1, le=30)
    # The key of every stored secret (2-step secrets, firewall logins, install codes): a Fernet key, or any long random
    # text (a key is derived from it). Empty = derived from secret_key (dev only). Values from before it was set are
    # still read with the derived key and locked again with this one at start-up (app/secret_rekey.py).
    encryption_key: str = ""
    bootstrap_admin_user: str | None = None
    bootstrap_admin_password: str | None = None
    # Run Alembic migrations on start-up.
    auto_migrate: bool = True
    # Seed demo data when the database is empty and data_source is "demo".
    auto_seed: bool = True
    # Seconds between live refreshes (session sync, online/offline events).
    refresh_seconds: int = 30
    # Network discovery of devices without the agent (see app/discovery.py). Off by default:
    # enable it only inside the Orbit VM.
    discovery_enabled: bool = False
    discovery_interval_minutes: int = 30
    # Comma separated CIDRs to scan. Empty = every network on the Networks page.
    discovery_subnets: str = ""
    # Networks of /16 or larger are skipped unless this is true. At most max_hosts IPs per run.
    discovery_allow_large: bool = False
    discovery_max_hosts: int = 4096
    discovery_timeout_ms: int = 600
    discovery_concurrency: int = 64
    # Where discovery finds devices, comma separated. "agents" = the neighbour (ARP) tables the Orbit agents report
    # (orbit.neighbors, zabbix mode; works behind the VM's NAT). "active" = probes from the Orbit VM plus Zabbix
    # network discovery rules: behind VirtualBox NAT almost every address seems to answer, so it is off by default.
    discovery_sources: str = "agents"
    # Unknown devices not seen for this many days are retired; agent neighbour tables older than this are not read.
    discovery_max_age_days: int = 7
    # Signed agent updates (app/agent_updates.py): one sub-folder per published version with
    # orbit-agent-<v>.zip, manifest.json, manifest.sig (+ rollback.json/.sig), plus update-pubkey.txt.
    # Written over SSH by infra/tools/Publish-OrbitAgentUpdate.ps1; the backend only reads it.
    agent_packages_dir: str = "./agent-packages"
    # The installer zip for new PCs (Orbit-Agent-Installer-<version>.zip, app/agent_installer.py): built on the
    # host by infra/tools/New-OrbitInstallerZip.ps1 and copied here over SSH with -Upload. The backend only
    # reads it and offers the newest version on the device page ("Install agent").
    agent_installer_dir: str = "./agent-installer"
    # Signed release bundles uploaded on the dashboard (Admin > Agent updates > Releases, app/agent_releases.py):
    # packages/<version>/ (the update package, like the folder above) and installers/ (installer zips with their
    # signed release.json / .sig). Read-write for the backend only; the two folders above stay read-only. Everything
    # that serves packages or installers looks in the host-published folder first, then here.
    agent_releases_dir: str = "./agent-releases"

    # ---- Phase 2: control through MeshCentral (app/mesh/) ----
    # MeshCentral inside the Docker network (plain HTTP; Caddy does TLS for everyone else).
    mesh_url: str = "http://meshcentral:4430"
    # MeshCentral's login token key (`meshcentral --logintokenkey`, hex). Orbit signs its own short login cookies
    # with it for the control WebSocket. Empty = remote control is off (zabbix mode). Written by bootstrap.sh.
    mesh_token_key: str = ""
    # The MeshCentral account Orbit acts as (its actions show under this name in MeshCentral's own log).
    mesh_user: str = "admin"
    # MeshCentral device group(s) Orbit uses, comma separated (the installer puts every PC into "Orbit").
    mesh_groups: str = "Orbit"
    # The address browsers and PCs use for MeshCentral (guest links for remote sessions).
    mesh_public_url: str = "https://mesh.orbit:8443"
    # The address PCs use for Orbit itself (software downloads, screenshot uploads with one-time tokens).
    public_url: str = "https://orbit:8443"
    # The restriction policy's signing key (app/policy_signing.py): made on first start, private file mode 600. In
    # Docker its own volume. Never in git, never served; only the public key is (GET /api/agent/policy-key).
    policy_key_dir: str = "./policy-key"
    # Uploaded software installers (app/software.py). Read-write for the backend only.
    package_store_dir: str = "./package-store"
    # Seconds between control job runs (app/jobs.py) and MeshCentral device syncs.
    jobs_seconds: int = 5
    mesh_sync_seconds: int = 60
    # Run the MeshCentral sync, job runner and power schedule loops (tests turn them off and call them directly).
    control_loops: bool = True

    # ---- The outside door (request 71, app/door.py, docs/setup/outside-door-safety.md) ----
    # The door's own CA: its private key (backend only; volume orbit-door-ca, in the nightly backup) and the public
    # certificate Caddy trusts for client certificates (volume orbit-door-pub, read-only in Caddy).
    door_ca_dir: str = "./door-ca"
    door_pub_dir: str = "./door-pub"
    # Caddy's door logs (handshake errors, the door's requests; volume orbit-door-logs, read-only here). Empty = off.
    door_log_dir: str = ""
    # Where a PC's tunnel leads: Caddy's inside-only agent site (Orbit API, MeshCentral agents) and the Zabbix server.
    door_web_target: str = "caddy:8445"
    door_zabbix_target: str = "zabbix-server:10051"
    # How long a PC's door certificate lasts (the PC renews it 30 days before the end).
    door_cert_days: int = Field(default=90, ge=7, le=397)
    # Addresses never counted or blocked: the VM's NAT gateway, Docker's networks, this machine (comma separated CIDRs).
    door_ignore_nets: str = "127.0.0.0/8,10.0.2.0/24,172.16.0.0/12,::1/128"
    # A secret the door guard sends (header X-Orbit-Guard) with its block-list question; the guard reads it from
    # control\door-guard.secret on the host. Without it any local user of the host could fake the guard's status
    # through 127.0.0.1:18444. Empty = not required (tests, first rollout).
    door_guard_secret: str = ""
    # The door's background loop (log reading, auto-block, alerts, automatic revoke). Tests call it directly.
    door_loop: bool = True

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def allowed_origin_list(self) -> list[str]:
        raw = [o.strip().rstrip("/").lower() for o in self.allowed_origins.split(",") if o.strip()]
        return raw + [o.rstrip("/").lower() for o in self.cors_origin_list]

    @property
    def fernet_key(self) -> bytes:
        """The key new secrets are encrypted with."""
        return self.fernet_keys[0]

    @property
    def fernet_keys(self) -> list[bytes]:
        """Keys secrets are read with, newest first: encryption_key, then the old one derived from secret_key."""
        derived = _derive_key("orbit-fernet:" + self.secret_key)
        own = self.encryption_key.strip()
        if not own:
            return [derived]
        return [own.encode() if _is_fernet_key(own) else _derive_key("orbit-encryption-key:" + own), derived]


def _derive_key(text: str) -> bytes:
    return base64.urlsafe_b64encode(hashlib.sha256(text.encode()).digest())


def _is_fernet_key(text: str) -> bool:
    try:
        return len(base64.urlsafe_b64decode(text.encode())) == 32 and len(text) == 44
    except (ValueError, TypeError):
        return False


@lru_cache
def get_settings() -> Settings:
    return Settings()
