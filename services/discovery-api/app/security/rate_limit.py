"""Rate limits for the self-serve catalogue API, built on slowapi.

Sign-up is limited per client IP and key creation per account. Counts live in ``storage_uri``: the default
``memory://`` counts per process, so set it to a Redis URL when running more than one API process. Behind a proxy,
set uvicorn's ``FORWARDED_ALLOW_IPS`` to the proxy's address (never ``*``) so the client IP is the real one.

Requests that use a public (browser) key are also limited per key and per client IP (``check_public``); both counters
are hit on every request. Only a hash of the key is used as a counter identifier.
"""

from __future__ import annotations

import inspect
import logging
import math
import time

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from limits import parse
from limits.storage import storage_from_string
from limits.strategies import FixedWindowRateLimiter
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from app.accounts.store import hash_key

logger = logging.getLogger(__name__)

# Read by the route decorators at request time, so ``create_app`` and tests can change them.
signup_limit: str = "5/hour"
key_create_limit: str = "20/hour"
events_limit: str = "600/minute"
public_key_limit: str = "600/minute"
public_ip_limit: str = "60/minute"
suggestion_refresh_limit: str = "10/hour"  # per account: "Refresh now" for query completions
rewrite_run_limit: str = "4/hour"  # per account: "Run now" for model-proposed rewrites (each run may call a model)

limiter = Limiter(key_func=get_remote_address, storage_uri="memory://", headers_enabled=False)


def configure(
    *, signup: str, key_create: str, storage_uri: str, events: str = "600/minute",
    public_key: str = "600/minute", public_ip: str = "60/minute",
) -> None:
    """Set the limits and swap in fresh counter storage (routes keep the same limiter object). Counts start at zero."""
    global signup_limit, key_create_limit, events_limit, public_key_limit, public_ip_limit
    for value in (signup, key_create, events, public_key, public_ip):
        parse(value)
    signup_limit, key_create_limit, events_limit = signup, key_create, events
    public_key_limit, public_ip_limit = public_key, public_ip
    storage = storage_from_string(storage_uri)
    limiter._storage = storage  # noqa: SLF001 - slowapi has no public way to change storage after construction
    limiter._limiter = FixedWindowRateLimiter(storage)  # noqa: SLF001


def reset() -> None:
    limiter.reset()


def rewrite_run_limit_value() -> str:
    return rewrite_run_limit


def suggestion_refresh_limit_value() -> str:
    return suggestion_refresh_limit


def signup_limit_value() -> str:
    return signup_limit


def key_create_limit_value() -> str:
    return key_create_limit


def events_limit_value() -> str:
    return events_limit


def check_public(key_hash: str, client_ip: str) -> None:
    """Count one public-key request against the per-key and per-IP limits; 429 with Retry-After if either is spent."""
    per_key, per_ip = parse(public_key_limit), parse(public_ip_limit)
    key_ok = limiter.limiter.hit(per_key, "public-key", key_hash)  # both are hit every time
    ip_ok = limiter.limiter.hit(per_ip, "public-ip", client_ip)
    if key_ok and ip_ok:
        return
    retry_after = 60  # a safe guess if the window cannot be read
    try:
        waits = []
        if not key_ok:
            waits.append(limiter.limiter.get_window_stats(per_key, "public-key", key_hash)[0])
        if not ip_ok:
            waits.append(limiter.limiter.get_window_stats(per_ip, "public-ip", client_ip)[0])
        retry_after = max(1, math.ceil(max(waits) - time.time()))
    except Exception:  # noqa: BLE001 - a missing estimate must not turn a 429 into a 500
        logger.warning("could not read the public rate limit window")
    raise HTTPException(429, detail="rate limit exceeded", headers={"Retry-After": str(retry_after)})


def account_key(request: Request) -> str:
    """Fallback limiter key: a hash of the API key, so the raw key never enters the counter storage."""
    return "key:" + hash_key(request.headers.get("x-api-key", ""))


def rate_limit_exceeded(request: Request, exc: RateLimitExceeded) -> Response:
    retry_after = 60  # a safe guess if the window cannot be read
    current = getattr(request.state, "view_rate_limit", None)
    if current is not None:
        try:
            reset_at = limiter.limiter.get_window_stats(current[0], *current[1])[0]
            retry_after = max(1, math.ceil(reset_at - time.time()))
        except Exception:  # noqa: BLE001 - a missing estimate must not turn a 429 into a 500
            logger.warning("could not read the rate limit window")
    return JSONResponse({"detail": "rate limit exceeded"}, status_code=429, headers={"Retry-After": str(retry_after)})


def install(app: FastAPI) -> None:
    """Attach the limiter and the 429 handler to ``app``."""
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded)


def limit(value, *, key_func=None):
    """``limiter.limit`` for a FastAPI route in a module that uses ``from __future__ import annotations``.

    slowapi's wrapper lives in another module, so FastAPI could not resolve the route's string annotations against
    the route's own module. They are resolved here, on the route function, before wrapping.
    """

    def decorate(fn):
        signature = inspect.signature(fn, eval_str=True)
        wrapped = limiter.limit(value, key_func=key_func)(fn)
        wrapped.__signature__ = signature  # type: ignore[attr-defined]
        return wrapped

    return decorate
