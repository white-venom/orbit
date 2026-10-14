"""Rate limits of the restriction agent routes that count only after the caller is verified (security review C21.7).

A request that fails the identity or token check (unknown key, wrong identity, wrong token) never uses the shared
global limiter or a real PC's own budget. It is counted in a separate, small limiter of its own: a few failures per
key, and a cap on all failures together. Past that, the failing caller gets 429, and nobody else is affected.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import FastAPI, Request

from . import entrance
from .agent_updates import RateLimiter
from .errors import ApiError

FAIL_LIMIT = (8, 600.0)  # failed checks per key in 10 minutes
FAIL_GLOBAL_LIMIT = (300, 60.0)  # all failed checks together


def fail_limiter(app: FastAPI) -> RateLimiter:
    lim = getattr(app.state, "agent_fail_limiter", None)
    if lim is None:
        lim = RateLimiter(max_keys=5000)
        app.state.agent_fail_limiter = lim
    return lim  # type: ignore[no-any-return]


@contextmanager
def count_failures(request: Request, key: str) -> Iterator[None]:
    """Wrap the identity / token check: when it raises an ApiError, the failure is counted in the failure limiter and
    the same error is re-raised, or 429 when this key (or everybody) has failed too often."""
    try:
        yield
    except ApiError:
        # Requests from the outside entrance fail in buckets of their own (app/entrance.py): a flood of bad calls from
        # the internet never makes the office PCs' ordinary 403 / 404 answers turn into 429.
        lim = entrance.limiter(request, fail_limiter(request.app))
        wait = lim.hit("fail:global", *FAIL_GLOBAL_LIMIT) or lim.hit(f"fail:{key}", *FAIL_LIMIT)
        if wait:
            raise ApiError(
                429, "too_many_requests", "Too many failed tries. Wait a few minutes.", {"Retry-After": str(wait)}
            ) from None
        raise
