"""Live data providers."""

from __future__ import annotations

from ..config import Settings
from .base import Provider


def build_provider(settings: Settings) -> Provider:
    if settings.data_source == "zabbix":
        from .zabbix import ZabbixClient, ZabbixProvider

        client = ZabbixClient(settings.zabbix_url, settings.zabbix_token, verify=settings.zabbix_verify_tls)
        return ZabbixProvider(
            client,
            probe_host=settings.zabbix_probe_host,
            switch_templates=[t.strip() for t in settings.zabbix_switch_templates.split(",") if t.strip()],
            switch_group=settings.zabbix_switch_group,
            syslog_dir=settings.syslog_dir or None,
            line_group=settings.zabbix_line_group,
            firewall_group=settings.zabbix_firewall_group,
            firewall_source_ip=settings.firewall_source_ip,
        )
    from .demo import DemoProvider

    return DemoProvider()
