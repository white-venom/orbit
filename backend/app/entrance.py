"""Which entrance a request came through: the office site or the outside entrance (docs/setup/outside-networks.md).

Caddy marks every request from the outside entrance (port 8444: PCs on other networks, through the office firewall's
port-forward) with "X-Orbit-Entrance: outside", and removes that header on the office site, so the office side can't
fake it (and faking it would only move a request into the outside buckets).

Behind the VM's NAT every client has the same IP, so the rate limits are per key plus a global cap. Outside requests
count in their own buckets: a flood from the internet can't use up the limits the office PCs need.
"""

from __future__ import annotations

from typing import Any

from fastapi import Request

HEADER = "x-orbit-entrance"
OUTSIDE = "outside"
_PREFIX = "outside|"


def is_outside(request: Request) -> bool:
    return request.headers.get(HEADER, "").strip().lower() == OUTSIDE


class _OutsideLimiter:
    """The same limiter with every key moved into its own "outside|" bucket."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def hit(self, key: str, *args: Any, **kwargs: Any) -> Any:
        return self._inner.hit(_PREFIX + key, *args, **kwargs)

    def blocked(self, key: str, *args: Any, **kwargs: Any) -> Any:
        return self._inner.blocked(_PREFIX + key, *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def limiter(request: Request, inner: Any) -> Any:
    """`inner` for office requests; for outside ones the same limiter with separate buckets."""
    return _OutsideLimiter(inner) if is_outside(request) else inner
