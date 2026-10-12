"""Read-only firewall helpers: API login storage, FortiOS REST and SFOS XML API clients, syslog threat counts.

Phase 1 only reads. Nothing in this package changes a firewall (control comes in phase 4)."""

from __future__ import annotations

from .base import ApiError, ApiProbe
from .credentials import ApiCredentials

__all__ = ["ApiCredentials", "ApiError", "ApiProbe", "probe_api"]


def probe_api(brand: str, host: str, creds: ApiCredentials, **kwargs: object) -> ApiProbe:
    """Log in with the saved read-only API login and read model/firmware. Never raises."""
    if brand == "fortigate":
        from .fortigate import FortiGateClient as Client
    elif brand == "sophos":
        from .sophos import SophosClient as Client  # type: ignore[assignment]
    else:
        return ApiProbe(ok=False, message=f"No API client for brand {brand!r}.")
    try:
        client = Client(host, creds, **kwargs)  # type: ignore[arg-type]
    except ApiError as exc:
        return ApiProbe(ok=False, message=str(exc), kind=exc.kind)
    try:
        return client.probe()
    finally:
        client.close()
