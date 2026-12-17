"""MCP tools over the catalogue API, so a customer's own AI agent can read search analytics and work with merchandising.

The Model Context Protocol's Streamable HTTP transport, implemented directly (no SDK): one route, ``POST /v1/mcp``,
taking one JSON-RPC 2.0 message and answering with ``application/json``. It is stateless: no session ID, no SSE
stream, no server-to-client requests. It follows the 2025-11-25 revision (and accepts 2025-06-18 and 2025-03-26):
``initialize``, ``notifications/initialized``, ``ping``, ``tools/list`` and ``tools/call``. A request that names a
newer revision in ``MCP-Protocol-Version`` gets 400 with a plain JSON-RPC error, which tells a newer client to fall back
to ``initialize``.

Off unless ``DISCOVERY_MCP_ENABLED`` is true; while off the route answers 404. Authentication is the account's secret
API key, as ``X-API-Key`` or ``Authorization: Bearer``; public (``dpk_``) keys are refused, and every tool sees only the
key's account. A request with an ``Origin`` header is refused (403): this endpoint is for agents, not browsers.

No model runs here, and nothing changes how search runs. Every tool calls the same handler or store function as the
REST route it mirrors, with the same validation models. The one write tools can do is propose: ``propose_rewrite``
stores a ``suggested`` rewrite (search ignores it until a person approves it through the REST routes) and
``create_rule`` stores a disabled rule (it changes no search until a person enables it), and ``create_synonym_set``
stores a disabled synonym set (search ignores it until a person enables it). There is no tool that approves, rejects,
enables, replaces or deletes anything.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from app.accounts import Account
from app.accounts.store import PUBLIC_KEY_PREFIX
from app.merchandising import RewriteBody, RuleBody, SynonymBody
from app.routes import catalog, merchandising
from app.routes.products import ProductSearchRequest
from app.security import public_keys

logger = logging.getLogger(__name__)

# Set by ``create_app`` from DISCOVERY_MCP_ENABLED.
enabled: bool = False

LATEST_PROTOCOL_VERSION = "2025-11-25"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
SERVER_INFO = {"name": "agentic-search-discovery", "title": "Catalogue search and merchandising", "version": "0.1.0"}
INSTRUCTIONS = (
    "Tools over one catalogue account: search analytics, merchandising rules, synonyms and zero-result rewrites. "
    "Reading is free. Writing is proposal-only: propose_rewrite stores a suggested rewrite, create_rule stores a "
    "disabled rule and create_synonym_set stores a disabled synonym set; none changes search until a person approves "
    "or enables it in the account's dashboard or REST API."
)

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602

router = APIRouter(tags=["mcp"])


# Tool arguments ---------------------------------------------------------------------------------------------------

class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class NoArgs(_Args):
    pass


class DaysArgs(_Args):
    days: int = Field(default=7, ge=1, le=365, description="How many days back to look.")


class QueryListArgs(DaysArgs):
    limit: int = Field(default=20, ge=1, le=100, description="Most queries returned.")


class LowEngagementArgs(QueryListArgs):
    min_searches: int = Field(default=5, ge=1, le=1000, description="Ignore queries searched fewer times than this.")


class RuleIdArgs(_Args):
    rule_id: str = Field(min_length=1, max_length=64)


class RewriteListArgs(_Args):
    status: Literal["suggested", "approved", "rejected"] | None = Field(
        default=None, description="Only rewrites in this state; all when omitted."
    )


class DraftRuleBody(RuleBody):
    """A rule as the REST API takes it, except that it is always created disabled."""

    enabled: Literal[False] = Field(
        default=False, description="Always false: a rule made through MCP is disabled until a person enables it."
    )


class DraftSynonymBody(SynonymBody):
    """A synonym set as the REST API takes it, except that it is always created disabled."""

    enabled: Literal[False] = Field(
        default=False,
        description="Always false: a synonym set made through MCP is not used in search until a person enables it.",
    )


# Tools ------------------------------------------------------------------------------------------------------------

class ToolFailed(Exception):
    """A tool ran and could not do what was asked; reported as a tool result with ``isError``, not a protocol error."""


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    args: type[BaseModel]
    run: Callable[[Account, Any], BaseModel]
    read_only: bool = True

    def definition(self) -> dict[str, Any]:
        annotations: dict[str, Any] = {"title": self.title, "readOnlyHint": self.read_only, "openWorldHint": False}
        if not self.read_only:
            # Writes only add a proposal, a disabled rule or a disabled synonym set; repeating one adds another (or a
            # duplicate error).
            annotations |= {"destructiveHint": False, "idempotentHint": False}
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.args.model_json_schema(),
            "annotations": annotations,
        }


def _summary(account: Account, args: DaysArgs) -> BaseModel:
    return catalog.analytics_summary(days=args.days, account=account)


def _top_queries(account: Account, args: QueryListArgs) -> BaseModel:
    return catalog.analytics_top_queries(days=args.days, limit=args.limit, account=account)


def _zero_result_queries(account: Account, args: QueryListArgs) -> BaseModel:
    return catalog.analytics_zero_result_queries(days=args.days, limit=args.limit, account=account)


def _low_engagement_queries(account: Account, args: LowEngagementArgs) -> BaseModel:
    return catalog.analytics_low_engagement_queries(
        days=args.days, limit=args.limit, min_searches=args.min_searches, account=account
    )


def _list_rules(account: Account, _: NoArgs) -> BaseModel:
    return merchandising.list_rules(account=account)


def _get_rule(account: Account, args: RuleIdArgs) -> BaseModel:
    return merchandising.get_rule(args.rule_id, account=account)


def _list_synonyms(account: Account, _: NoArgs) -> BaseModel:
    return merchandising.list_synonyms(account=account)


def _list_rewrites(account: Account, args: RewriteListArgs) -> BaseModel:
    return merchandising.list_rewrites(status=args.status, account=account)


def _search_preview(account: Account, args: ProductSearchRequest) -> BaseModel:
    """The REST preview (with and without merchandising, not logged), counted as one search against the plan's
    monthly limit so an agent's loop cannot search past the quota."""
    if catalog._search_quota(account) is not None:  # noqa: SLF001 - the same quota check as the search route
        raise ToolFailed(
            "The monthly search limit for this plan is reached; it resets at the start of next month (UTC)."
        )
    return merchandising.preview(args, account=account)


def _propose_rewrite(account: Account, args: RewriteBody) -> BaseModel:
    proposed = merchandising.add_checked_rewrite(account, args, status="suggested", source="mcp")
    logger.info("mcp write: propose_rewrite account=%s rewrite=%s", account.account_id, proposed.rewrite_id)
    return proposed


def _create_rule(account: Account, args: DraftRuleBody) -> BaseModel:
    body = RuleBody.model_validate(args.model_dump())
    assert not body.enabled
    rule = merchandising.create_rule(body, account=account)
    logger.info("mcp write: create_rule account=%s rule=%s (disabled)", account.account_id, rule.rule_id)
    return rule


def _create_synonym_set(account: Account, args: DraftSynonymBody) -> BaseModel:
    body = SynonymBody.model_validate(args.model_dump())
    assert not body.enabled
    created = merchandising.create_synonyms(body, account=account)
    logger.info(
        "mcp write: create_synonym_set account=%s synonym=%s (disabled)", account.account_id, created.synonym_id
    )
    return created


TOOLS: dict[str, Tool] = {tool.name: tool for tool in (
    Tool("analytics_summary", "Search analytics summary",
         "Totals for the account's searches over the last `days`: searches, unique queries, zero-result rate, "
         "latency, rescued searches, click-through and conversion.", DaysArgs, _summary),
    Tool("top_queries", "Top queries",
         "The most searched queries over the last `days`, normalised (case, width and spacing ignored).",
         QueryListArgs, _top_queries),
    Tool("zero_result_queries", "Zero-result queries",
         "Queries that found nothing at least once, most frequent first: candidates for synonyms, rewrites or new "
         "products.", QueryListArgs, _zero_result_queries),
    Tool("low_engagement_queries", "Low-engagement queries",
         "Queries that return results but are rarely clicked, lowest click-through first: candidates for rules.",
         LowEngagementArgs, _low_engagement_queries),
    Tool("list_rules", "List merchandising rules",
         "Every merchandising rule (pin, boost, bury, hide) on the account, enabled or not.", NoArgs, _list_rules),
    Tool("get_rule", "Get a merchandising rule", "One merchandising rule by its ID.", RuleIdArgs, _get_rule),
    Tool("list_synonyms", "List synonym sets",
         "Every synonym set on the account, enabled or not; search uses only enabled ones.", NoArgs, _list_synonyms),
    Tool("list_rewrites", "List zero-result rewrites",
         "Zero-result rewrites, optionally only those suggested, approved or rejected. Search uses only approved ones.",
         RewriteListArgs, _list_rewrites),
    Tool("search_preview", "Preview a search",
         "Run a catalogue search and return the results with and without the account's synonyms and rules, to see "
         "what merchandising does to a query. Not recorded in analytics; counts as one search toward the plan's "
         "monthly limit.", ProductSearchRequest, _search_preview),
    Tool("propose_rewrite", "Propose a zero-result rewrite",
         "Propose different wording to search when `query` finds nothing. The rewrite must find at least one product. "
         "It is stored as 'suggested' and search ignores it until a person approves it; this tool cannot approve it.",
         RewriteBody, _propose_rewrite, read_only=False),
    Tool("create_rule", "Create a disabled merchandising rule",
         "Create a merchandising rule (pins, boosts, hidden products) in the disabled state. It changes no search "
         "until a person enables it; this tool cannot enable, change or delete rules.",
         DraftRuleBody, _create_rule, read_only=False),
    Tool("create_synonym_set", "Create a disabled synonym set",
         "Create a synonym set (two_way terms, or a one_way input and synonyms) in the disabled state. Search "
         "ignores it until a person enables it; this tool cannot enable, change or delete synonym sets.",
         DraftSynonymBody, _create_synonym_set, read_only=False),
)}


# Transport --------------------------------------------------------------------------------------------------------

def _error(message_id: object, code: int, message: str, status: int = 200, data: object = None) -> JSONResponse:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return JSONResponse({"jsonrpc": "2.0", "id": message_id, "error": error}, status_code=status)


def _result(message_id: object, result: dict[str, Any]) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": message_id, "result": result})


def _api_key(request: Request) -> str | None:
    key = request.headers.get("x-api-key")
    if key:
        return key
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer":
        return None
    return token.strip() or None


def _authenticate(request: Request) -> Account:
    key = _api_key(request)
    if key and key.startswith(PUBLIC_KEY_PREFIX):  # X-API-Key is refused earlier by the global guard; Bearer here
        raise public_keys.KeyRefused(403, "key_scope", public_keys.SCOPE_REFUSAL)
    store = catalog._store()  # noqa: SLF001 - 503 when the catalogue API is not configured
    account = store.authenticate(key) if key else None
    if account is None:
        raise HTTPException(
            status_code=401, detail="A valid secret API key is required (X-API-Key or Authorization: Bearer).",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return account


@router.get("/v1/mcp", include_in_schema=False)
def mcp_get() -> Response:
    """No server-to-client stream: this server only answers POSTs."""
    if not enabled:
        raise HTTPException(status_code=404, detail="Not found")
    return Response(status_code=405, headers={"Allow": "POST"})


@router.post("/v1/mcp")
async def mcp_post(request: Request) -> Response:
    """One JSON-RPC 2.0 message per POST (MCP Streamable HTTP, stateless, JSON responses only)."""
    if not enabled:
        raise HTTPException(status_code=404, detail="Not found")
    if request.headers.get("origin") is not None:
        return _error(None, INVALID_REQUEST, "Browser origins are not allowed on this endpoint.", status=403)
    account = await run_in_threadpool(_authenticate, request)
    version = request.headers.get("mcp-protocol-version")
    if version is not None and version not in SUPPORTED_PROTOCOL_VERSIONS:
        # A plain -32600, not a 2026-era error code, so a newer client falls back to initialize.
        return _error(
            None, INVALID_REQUEST, f"Unsupported MCP-Protocol-Version; supported: {', '.join(SUPPORTED_PROTOCOL_VERSIONS)}",
            status=400,
        )
    try:
        message = json.loads(await request.body())
    except (ValueError, UnicodeDecodeError):
        return _error(None, PARSE_ERROR, "Parse error: the body is not JSON.", status=400)
    if isinstance(message, list):
        return _error(None, INVALID_REQUEST, "Batches are not supported; send one JSON-RPC message per request.", 400)
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _error(None, INVALID_REQUEST, "Invalid request: expected one JSON-RPC 2.0 object.", status=400)
    method = message.get("method")
    if "id" not in message:
        if isinstance(method, str):
            return Response(status_code=202)  # a notification, such as notifications/initialized: nothing to answer
        return _error(None, INVALID_REQUEST, "Invalid request: no method and no id.", status=400)
    message_id = message["id"]
    if not isinstance(message_id, (str, int)) or isinstance(message_id, bool):
        return _error(None, INVALID_REQUEST, "Invalid request: id must be a string or a number.", status=400)
    if method is None and ("result" in message or "error" in message):
        return Response(status_code=202)  # a response to a request this server never sends; accepted and ignored
    if not isinstance(method, str):
        return _error(message_id, INVALID_REQUEST, "Invalid request: method must be a string.", status=400)
    params = message.get("params", {})
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return _error(message_id, INVALID_PARAMS, "Invalid params: params must be an object.")
    return await run_in_threadpool(_dispatch, account, message_id, method, params)


def _dispatch(account: Account, message_id: str | int, method: str, params: dict[str, Any]) -> Response:
    if method == "initialize":
        requested = params.get("protocolVersion")
        if not isinstance(requested, str):
            return _error(message_id, INVALID_PARAMS, "Invalid params: protocolVersion must be a string.")
        return _result(message_id, {
            "protocolVersion": requested if requested in SUPPORTED_PROTOCOL_VERSIONS else LATEST_PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
            "instructions": INSTRUCTIONS,
        })
    if method == "ping":
        return _result(message_id, {})
    if method == "tools/list":
        cursor = params.get("cursor")
        if cursor is not None and not isinstance(cursor, str):
            return _error(message_id, INVALID_PARAMS, "Invalid params: cursor must be a string.")
        return _result(message_id, {"tools": [tool.definition() for tool in TOOLS.values()]})  # one page, no cursor
    if method == "tools/call":
        return _call(account, message_id, params)
    return _error(message_id, METHOD_NOT_FOUND, f"Method not found: {method}")


def _tool_error(message_id: str | int, text: str) -> JSONResponse:
    return _result(message_id, {"content": [{"type": "text", "text": text}], "isError": True})


def _call(account: Account, message_id: str | int, params: dict[str, Any]) -> Response:
    name = params.get("name")
    arguments = params.get("arguments", {})
    if arguments is None:
        arguments = {}
    if not isinstance(name, str):
        return _error(message_id, INVALID_PARAMS, "Invalid params: name must be a string.")
    if not isinstance(arguments, dict):
        return _error(message_id, INVALID_PARAMS, "Invalid params: arguments must be an object.")
    tool = TOOLS.get(name)
    if tool is None:
        return _error(message_id, INVALID_PARAMS, f"Unknown tool: {name}")
    try:
        # As JSON, so the arguments are validated exactly as the REST body or query would be.
        args = tool.args.model_validate_json(json.dumps(arguments))
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or 'arguments'}: {error['msg']}" for error in exc.errors()
        )
        return _tool_error(message_id, f"Invalid arguments: {problems}")
    try:
        output = tool.run(account, args)
    except ToolFailed as exc:
        return _tool_error(message_id, str(exc))
    except HTTPException as exc:
        return _tool_error(message_id, str(exc.detail))
    except Exception:  # noqa: BLE001 - an unexpected failure is reported to the agent, never as a stack trace
        logger.exception("mcp tool %s failed", name)
        return _tool_error(message_id, "The tool failed unexpectedly.")
    structured = output.model_dump(mode="json")
    return _result(message_id, {
        "content": [{"type": "text", "text": json.dumps(structured, ensure_ascii=False)}],
        "structuredContent": structured,
        "isError": False,
    })


__all__ = ["router", "TOOLS"]
