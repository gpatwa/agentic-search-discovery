"""Control and data plane roles (``DISCOVERY_ROLE``): which API routes a process mounts.

``all`` (the default, and self-run) mounts every route, as before. ``data`` mounts only what a shop's storefront calls:
catalogue search, autocomplete and events. ``control`` mounts everything else: accounts and keys, merchandising, product loads and
rebuilds, usage, analytics, MCP, sign-up and the demo routes. Every route is listed in ``ROUTE_PLANES``; the route
guard test fails when one is missing, so a new route cannot reach the data plane unnoticed.

The demo routes (``/v1/search``, ``/v1/products/search``, ``/v1/home`` and the demo interactions) serve the fictional
demo catalogue for the console, not shop traffic, and MCP is a secret-key tool surface that also edits merchandising:
both belong to the control plane, which keeps the regional data plane small.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from fastapi.routing import APIRoute, APIRouter

Role = Literal["all", "control", "data"]
Plane = Literal["control", "data"]

DATA: Plane = "data"
CONTROL: Plane = "control"

# (method, path under the API prefix) -> plane. Keep in step with the routers in app.main.API_ROUTERS.
ROUTE_PLANES: dict[tuple[str, str], Plane] = {
    # Data plane: what a storefront calls, with secret or public keys.
    ("POST", "/v1/catalog/search"): DATA,
    ("POST", "/v1/catalog/events"): DATA,
    ("POST", "/v1/catalog/suggest"): DATA,
    # Accounts, keys and sign-up.
    ("POST", "/v1/accounts"): CONTROL,
    ("GET", "/v1/account"): CONTROL,
    ("DELETE", "/v1/account"): CONTROL,
    ("POST", "/v1/account/keys"): CONTROL,
    ("GET", "/v1/account/keys"): CONTROL,
    ("DELETE", "/v1/account/keys/{key_hint}"): CONTROL,
    # Product loads and rebuilds.
    ("PUT", "/v1/account/vector-profile"): CONTROL,
    ("GET", "/v1/account/searchable-attributes"): CONTROL,
    ("PUT", "/v1/account/searchable-attributes"): CONTROL,
    ("POST", "/v1/catalog/reindex"): CONTROL,
    ("GET", "/v1/catalog/rebuilds"): CONTROL,
    ("GET", "/v1/catalog/rebuilds/{job_id}"): CONTROL,
    ("POST", "/v1/catalog/rebuilds/{job_id}/cancel"): CONTROL,
    ("PUT", "/v1/catalog/products"): CONTROL,
    ("PATCH", "/v1/catalog/products"): CONTROL,
    ("POST", "/v1/catalog/products/delete"): CONTROL,
    ("DELETE", "/v1/catalog/products/{product_id}"): CONTROL,
    # Full catalogue sync.
    ("POST", "/v1/catalog/syncs"): CONTROL,
    ("GET", "/v1/catalog/syncs"): CONTROL,
    ("GET", "/v1/catalog/syncs/{sync_id}"): CONTROL,
    ("PUT", "/v1/catalog/syncs/{sync_id}/products"): CONTROL,
    ("POST", "/v1/catalog/syncs/{sync_id}/commit"): CONTROL,
    ("POST", "/v1/catalog/syncs/{sync_id}/cancel"): CONTROL,
    # Usage and analytics reads.
    ("GET", "/v1/usage"): CONTROL,
    ("GET", "/v1/analytics/summary"): CONTROL,
    ("GET", "/v1/analytics/top-queries"): CONTROL,
    ("GET", "/v1/analytics/zero-result-queries"): CONTROL,
    ("GET", "/v1/analytics/low-engagement-queries"): CONTROL,
    ("GET", "/v1/analytics/ubi-export"): CONTROL,
    # Merchandising.
    ("GET", "/v1/merchandising/rules"): CONTROL,
    ("POST", "/v1/merchandising/rules"): CONTROL,
    ("GET", "/v1/merchandising/rules/{rule_id}"): CONTROL,
    ("PUT", "/v1/merchandising/rules/{rule_id}"): CONTROL,
    ("DELETE", "/v1/merchandising/rules/{rule_id}"): CONTROL,
    ("GET", "/v1/merchandising/synonyms"): CONTROL,
    ("POST", "/v1/merchandising/synonyms"): CONTROL,
    ("GET", "/v1/merchandising/synonyms/{synonym_id}"): CONTROL,
    ("PUT", "/v1/merchandising/synonyms/{synonym_id}"): CONTROL,
    ("DELETE", "/v1/merchandising/synonyms/{synonym_id}"): CONTROL,
    ("GET", "/v1/merchandising/rewrites"): CONTROL,
    ("POST", "/v1/merchandising/rewrites"): CONTROL,
    ("POST", "/v1/merchandising/rewrites/{rewrite_id}/approve"): CONTROL,
    ("POST", "/v1/merchandising/rewrites/{rewrite_id}/reject"): CONTROL,
    ("DELETE", "/v1/merchandising/rewrites/{rewrite_id}"): CONTROL,
    ("POST", "/v1/merchandising/preview"): CONTROL,
    ("GET", "/v1/merchandising/suggestion-blocks"): CONTROL,
    ("POST", "/v1/merchandising/suggestion-blocks"): CONTROL,
    ("DELETE", "/v1/merchandising/suggestion-blocks/{block_id}"): CONTROL,
    ("GET", "/v1/merchandising/suggestions/status"): CONTROL,
    ("POST", "/v1/merchandising/suggestions/refresh"): CONTROL,
    ("GET", "/v1/merchandising/rewrite-suggestions"): CONTROL,
    ("PUT", "/v1/merchandising/rewrite-suggestions"): CONTROL,
    ("POST", "/v1/merchandising/rewrite-suggestions/run"): CONTROL,
    # MCP (off by default).
    ("GET", "/v1/mcp"): CONTROL,
    ("POST", "/v1/mcp"): CONTROL,
    # Demo routes over the fictional demo catalogue.
    ("POST", "/v1/search"): CONTROL,
    ("POST", "/v1/products/search"): CONTROL,
    ("POST", "/v1/products/suggest"): CONTROL,
    ("POST", "/v1/home"): CONTROL,
    ("POST", "/interactions"): CONTROL,
    ("POST", "/feedback"): CONTROL,
    ("GET", "/explanations/{decision_ref}"): CONTROL,
}


class UnassignedRoute(RuntimeError):
    """A route has no plane in ``ROUTE_PLANES``, or its methods are split across planes."""


def route_plane(route: APIRoute) -> Plane:
    planes = {ROUTE_PLANES.get((method, route.path)) for method in route.methods}
    if None in planes or len(planes) != 1:
        raise UnassignedRoute(f"assign {sorted(route.methods)} {route.path} to one plane in app.planes.ROUTE_PLANES")
    return planes.pop()  # type: ignore[return-value]


def plane_routers(routers: Sequence[APIRouter], role: Role) -> tuple[APIRouter, ...]:
    """The routers a process in ``role`` mounts: all of them for ``all``, else copies holding that plane's routes."""
    if role == "all":
        return tuple(routers)
    mounted = []
    for router in routers:
        kept = APIRouter()
        kept.routes = [route for route in router.routes if isinstance(route, APIRoute) and route_plane(route) == role]
        if kept.routes:
            mounted.append(kept)
    return tuple(mounted)
