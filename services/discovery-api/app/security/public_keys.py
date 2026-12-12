"""Public (browser) API keys: origin rules, the default-deny scope guard and CORS for the two routes they may call.

A public key (``dpk_``) may only call routes marked with ``public_key_allowed``; every other route refuses it. CORS
headers are added only on those routes, only for an origin that some active public key lists, and the browser's
``Origin`` is checked against the calling key's own list by ``catalog.require_search_account``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute, APIRouter
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.accounts.store import PUBLIC_KEY_PREFIX

MAX_ORIGINS = 20
_MAX_ORIGIN_LENGTH = 255
_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_ALLOWED_REQUEST_HEADERS = frozenset({"x-api-key", "content-type"})
_DEFAULT_PORTS = {"https": 443, "http": 80}


def normalize_origin(value: str) -> str:
    """The canonical form of a browser origin (``scheme://host[:port]``), or ValueError saying what is wrong."""
    if not isinstance(value, str) or not value:
        raise ValueError("an origin must be a non-empty string")
    if len(value) > _MAX_ORIGIN_LENGTH:
        raise ValueError(f"an origin must be at most {_MAX_ORIGIN_LENGTH} characters")
    if "*" in value:
        raise ValueError("wildcards are not allowed in an origin")
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise ValueError(f"not a valid origin: {value!r}") from None
    scheme = parts.scheme.lower()
    if scheme not in ("https", "http"):
        raise ValueError("an origin must start with https:// (or http:// for localhost)")
    if "@" in parts.netloc:
        raise ValueError("an origin must not contain a username or password")
    if parts.path or parts.query or parts.fragment or value.endswith(("/", "?", "#")):
        raise ValueError("an origin must be scheme, host and optional port only: no path, query or fragment")
    host = (parts.hostname or "").lower()
    if not host or "[" in parts.netloc or ":" in host:
        raise ValueError("an origin needs a DNS host name (IPv6 addresses are not allowed)")
    labels = host.split(".")
    if host != "127.0.0.1":
        if all(label.isdigit() for label in labels):
            raise ValueError("IP addresses are not allowed in an origin (except 127.0.0.1)")
        if not all(_LABEL.match(label) for label in labels):
            raise ValueError(f"not a valid host name: {host!r}")
    if scheme == "http" and host not in ("localhost", "127.0.0.1"):
        raise ValueError("http:// is allowed only for localhost and 127.0.0.1")
    if parts.netloc.endswith(":"):
        raise ValueError("the port is empty")
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("the port must be 1 to 65535")
    origin = f"{scheme}://{host}"
    if port is not None and port != _DEFAULT_PORTS[scheme]:
        origin += f":{port}"
    return origin


def normalize_origins(values: Sequence[str]) -> tuple[str, ...]:
    """1 to ``MAX_ORIGINS`` distinct normalised origins, in the order given."""
    origins = tuple(dict.fromkeys(normalize_origin(value) for value in values))
    if not 1 <= len(origins) <= MAX_ORIGINS:
        raise ValueError(f"give 1 to {MAX_ORIGINS} distinct origins")
    return origins


class KeyRefused(Exception):
    def __init__(self, status_code: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.code = code
        self.detail = detail


def key_refused_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, KeyRefused)
    return JSONResponse({"detail": exc.detail, "code": exc.code}, status_code=exc.status_code)


def public_key_allowed(fn):  # type: ignore[no-untyped-def]
    """Mark a route function as callable with a public key. Unmarked routes refuse public keys."""
    fn.public_key_allowed = True
    return fn


SCOPE_REFUSAL = "This route needs a secret key; public keys may only search and send events."


def key_scope(request: Request) -> None:
    """Global guard: a public key is refused on every route not marked ``public_key_allowed``. No database lookup."""
    if request.headers.get("x-api-key", "").startswith(PUBLIC_KEY_PREFIX) and not getattr(
        request.scope.get("endpoint"), "public_key_allowed", False
    ):
        raise KeyRefused(403, "key_scope", SCOPE_REFUSAL)


class PublicCorsMiddleware:
    def __init__(self, app: ASGIApp, paths: frozenset[str], origin_known: Callable[[str], bool]) -> None:
        self.app = app
        self.paths = paths
        self.origin_known = origin_known

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] not in self.paths:
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        origin = headers.get("origin")
        if scope["method"] == "OPTIONS" and origin is not None and "access-control-request-method" in headers:
            await self._preflight(headers, origin, scope, receive, send)
            return

        async def send_with_cors(message: Message) -> None:
            if message["type"] == "http.response.start":
                out = MutableHeaders(scope=message)
                out.append("Vary", "Origin")
                allowed = scope.get("state", {}).get("public_cors_origin")
                if allowed:
                    out.append("Access-Control-Allow-Origin", allowed)
                    out.append("Access-Control-Expose-Headers", "Retry-After")
            await send(message)

        await self.app(scope, receive, send_with_cors)

    def _allowed(self, headers: Headers, origin: str) -> bool:
        if headers.get("access-control-request-method", "").strip().upper() != "POST" or origin == "null":
            return False
        requested = [name.strip().lower() for name in headers.get("access-control-request-headers", "").split(",")]
        if any(name and name not in _ALLOWED_REQUEST_HEADERS for name in requested):
            return False
        try:
            return bool(self.origin_known(origin))
        except Exception:  # noqa: BLE001 - an unreadable store means "not allowed", never an error page
            return False

    async def _preflight(self, headers: Headers, origin: str, scope: Scope, receive: Receive, send: Send) -> None:
        # The store may be a database across the network, so do not block the event loop on it.
        if not await run_in_threadpool(self._allowed, headers, origin):
            response = Response(status_code=403, headers={"Vary": "Origin"})
        else:
            response = Response(status_code=204, headers={
                "Access-Control-Allow-Origin": origin,
                "Access-Control-Allow-Methods": "POST",
                "Access-Control-Allow-Headers": "Content-Type, X-API-Key",
                "Access-Control-Max-Age": "600",
                "Vary": "Origin",
            })
        await response(scope, receive, send)


def _public_paths(routes: Sequence[object], prefix: str = "") -> set[str]:
    return {
        prefix + route.path for route in routes
        if isinstance(route, APIRoute) and getattr(route.endpoint, "public_key_allowed", False)
    }


def install(
    app: FastAPI, origin_known: Callable[[str], bool], *, routers: Sequence[APIRouter] = (), prefix: str = ""
) -> None:
    """Handle ``KeyRefused`` and add CORS for the routes marked ``public_key_allowed``.

    ``routers`` are the routers included in ``app`` at ``prefix``. They are named here because current FastAPI (0.167)
    keeps an included router as one entry in ``app.routes`` instead of copying its routes there, so the app's own
    route list only shows routes added to the app directly.
    """
    app.add_exception_handler(KeyRefused, key_refused_handler)
    paths = _public_paths(app.routes)
    for router in routers:
        paths |= _public_paths(router.routes, prefix)
    app.add_middleware(PublicCorsMiddleware, paths=frozenset(paths), origin_known=origin_known)
