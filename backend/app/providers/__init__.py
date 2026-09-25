"""Live data providers."""

from __future__ import annotations

from ..config import Settings
from .base import Provider


def build_provider(settings: Settings) -> Provider:
    if settings.data_source == "zabbix":
        from .zabbix import ZabbixClient, ZabbixProvider

        client = ZabbixClient(settings.zabbix_url, settings.zabbix_token, verify=settings.zabbix_verify_tls)
        return ZabbixProvider(client, probe_host=settings.zabbix_probe_host)
    from .demo import DemoProvider

    return DemoProvider()
