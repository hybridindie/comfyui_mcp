"""FastMCP 4 middleware: centralized rate limiting, audit logging, and error handling.

Phase 3 of the FastMCP 4 migration. Replaces the hand-rolled cross-cutting
boilerplate (``limiter.check("tool_name")`` + ``audit.async_log(...,
action="called")``) that was repeated in every tool body. Per architecture.md
"Cross-cutting concerns: middleware vs. in-tool calls", the security
invariants (rules 2-5) hold regardless of *where* they are enforced.

This middleware enforces:
  - **Rate limiting** (security rule 3) — per-category token-bucket via the
    existing ``RateLimiter``, keyed by tool name. The category for each tool
    is supplied via ``tool_categories`` (built from config.py rate_limits.*).
  - **Entry audit logging** (security rule 4) — one structured record per
    tool call with the tool name and redacted arguments, action="called".

Tools retain their domain-specific lifecycle audit logs (``submitted``,
``completed``, ``inspected``, etc.) — those carry context the middleware
cannot synthesize (prompt_id, elapsed, node counts). The middleware only
replaces the generic *entry* audit + the rate-limit check.
"""

from __future__ import annotations

from fastmcp.exceptions import PromptError, ResourceError, ToolError
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import Middleware, MiddlewareContext

from comfyui_mcp.audit import AuditLogger, _redact_sensitive
from comfyui_mcp.policy import POLICY_PROFILE_STATE_KEY, PolicyDecision, PolicyEngine
from comfyui_mcp.security.rate_limit import RateLimiter, RateLimitError
from comfyui_mcp.target_router import TargetRouter, derive_session_key

# The default category for a tool not in tool_categories. "read" is the
# least-privileged bucket — safer than defaulting to an uncategorized/unlimited path.
_DEFAULT_CATEGORY = "read"


def _caller_identity() -> str:
    """Return the authenticated client's identity label, or ``""``.

    ``get_access_token()`` reads the request scope on HTTP transports and
    returns ``None`` on stdio. Never let auth inspection break a tool call.
    """
    try:
        token = get_access_token()
    except Exception:  # identity is best-effort, never fatal
        return ""
    return (getattr(token, "client_id", "") or "") if token is not None else ""


class PolicyMiddleware(Middleware):
    """Expose the active policy profile to every tool call.

    The submission path receives the :class:`PolicyEngine` directly (injected
    through ``register_generation_tools``); this middleware makes the same
    engine and the active profile name reachable from any tool through the
    request-scoped FastMCP context state, and centralises the redacted
    ``policy_decision`` audit record.
    """

    ENGINE_STATE_KEY = "policy_engine"
    PROFILE_STATE_KEY = POLICY_PROFILE_STATE_KEY

    def __init__(
        self,
        *,
        audit: AuditLogger,
        policy_engine: PolicyEngine,
        default_profile: str = "default",
        target_router: TargetRouter | None = None,
    ) -> None:
        self._audit = audit
        self._policy_engine = policy_engine
        self._default_profile = default_profile
        self._target_router = target_router

    @property
    def policy_engine(self) -> PolicyEngine:
        """The engine shared with the submission path."""
        return self._policy_engine

    @property
    def active_profile(self) -> str:
        """The profile bound to the currently-selected target."""
        return self._profile_for_current_target()

    def _profile_for_current_target(self) -> str:
        """The selected target's explicit ``policy_profile``, or the server default.

        ``TargetConfig.policy_profile`` has a model default of ``"default"``,
        so reading it unconditionally would let a synthesised target (the
        legacy ``comfyui`` block) silently downgrade an explicitly configured
        ``security.default_profile``. Only a profile the operator actually set
        on the target overrides the server default.
        """
        if self._target_router is None:
            return self._default_profile
        target_name = self._target_router.current_name(self._target_router.bound_session_id)
        target = self._target_router.registry.get(target_name)
        if target is None or "policy_profile" not in target.model_fields_set:
            return self._default_profile
        return target.policy_profile or self._default_profile

    async def on_call_tool(self, context: MiddlewareContext, call_next):
        # Publish the engine and active profile on the request-scoped context
        # so any tool can resolve them with ``ctx.get_state(...)``. The state
        # lives for the duration of the request only. TargetRoutingMiddleware
        # runs before this one, so the bound session (and therefore the
        # selected target's profile) is already known.
        fastmcp_context = context.fastmcp_context
        if fastmcp_context is not None:
            try:
                has_session = bool(fastmcp_context.session_id)
            except AttributeError:
                # Test contexts implement set_state without a session_id.
                has_session = True
            except RuntimeError:
                # Calls made outside an MCP session (e.g. the hidden-tool
                # profile test) cannot carry request state; skip publishing it.
                has_session = False
            if has_session:
                await fastmcp_context.set_state(
                    self.ENGINE_STATE_KEY, self._policy_engine, serializable=False
                )
                await fastmcp_context.set_state(
                    self.PROFILE_STATE_KEY,
                    self._profile_for_current_target(),
                    serializable=False,
                )
        return await call_next(context)

    async def audit_decision(
        self,
        *,
        tool: str,
        decision: PolicyDecision,
        arguments: dict[str, object] | None = None,
    ) -> None:
        """Record a policy decision with sensitive arguments redacted.

        Callers own the decision (the submission path evaluates the workflow);
        this helper guarantees the audit shape — profile, rule, decision and
        node types — and never writes a secret from the tool arguments.
        """
        redacted: dict[str, object] = (
            _redact_sensitive(dict(arguments)) if isinstance(arguments, dict) else {}
        )
        await self._audit.async_log(
            tool=tool,
            action="policy_decision",
            nodes_used=decision.node_types,
            extra={
                "decision": decision.decision,
                "profile": decision.profile,
                "rule": decision.rule,
                "node_types": decision.node_types,
                "warnings": decision.warnings,
                "arguments": redacted,
            },
        )


class SecurityMiddleware(Middleware):
    """Centralized rate limiting + entry audit logging for every tool call.

    Combines security rules 3 (rate limit) and 4 (audit log) into a single
    ``on_call_tool`` hook so the per-tool boilerplate can be dropped. Tools
    keep their domain-specific lifecycle audit calls.
    """

    def __init__(
        self,
        audit: AuditLogger,
        rate_limiters: dict[str, RateLimiter],
        tool_categories: dict[str, str],
    ) -> None:
        self._audit = audit
        self._rate_limiters = rate_limiters
        self._tool_categories = tool_categories

    def _limiter_for(self, tool_name: str) -> RateLimiter:
        # Tools are registered as `comfyui_*`; the category map is keyed by the
        # unprefixed name. Try the full name first (resources/prompts), then the
        # tool name without its registration prefix (issue #238).
        category = self._tool_categories.get(tool_name)
        if category is None and tool_name.startswith("comfyui_"):
            category = self._tool_categories.get(tool_name.removeprefix("comfyui_"))
        if category is None:
            category = _DEFAULT_CATEGORY
        limiter = self._rate_limiters.get(category)
        if limiter is None:
            # Fall back to the read bucket if a category is missing — never
            # silently allow an unlimited path.
            limiter = self._rate_limiters.get(_DEFAULT_CATEGORY)
        if limiter is None:
            # No limiters configured at all — refuse to run rather than skip.
            raise ToolError(f"No rate limiter configured for tool '{tool_name}'")
        return limiter

    async def on_call_tool(self, context: MiddlewareContext, call_next):
        # For on_call_tool, context.message is the CallToolRequestParams
        # directly — it carries `name` and `arguments` as top-level fields.
        message = context.message
        tool_name = getattr(message, "name", None) or "<unknown>"
        arguments = getattr(message, "arguments", None) or {}
        identity = _caller_identity()

        # Security rule 3: rate limit. A ToolError surfaces to the client as an
        # error result; RateLimitError is caught and converted so the client
        # sees a clean error rather than an internal traceback.
        limiter = self._limiter_for(tool_name)
        try:
            limiter.check(tool_name, identity=identity)
        except RateLimitError as e:
            raise ToolError(str(e)) from e

        # Security rule 4: entry audit. Redact sensitive arguments before
        # logging — never log raw secrets. _redact_sensitive drops keys
        # matching sensitive patterns (token, password, api_key, ...).
        redacted: dict[str, object] = (
            _redact_sensitive(dict(arguments)) if isinstance(arguments, dict) else {}
        )
        await self._audit.async_log(
            tool=tool_name,
            action="called",
            identity=identity,
            extra={"arguments": redacted},
        )

        return await call_next(context)

    async def on_read_resource(self, context: MiddlewareContext, call_next):
        # Closes the #136 gap: on_call_tool fires for tools only, so resources
        # need their own hook for security rules 3 and 4. The message is a
        # ReadResourceRequestParams carrying `uri`.
        message = context.message
        uri = str(getattr(message, "uri", None) or "<unknown>")
        component_name = f"resource:{uri}"
        identity = _caller_identity()

        limiter = self._limiter_for(component_name)
        try:
            limiter.check(component_name, identity=identity)
        except RateLimitError as e:
            raise ResourceError(str(e)) from e

        await self._audit.async_log(
            tool=component_name,
            action="called",
            identity=identity,
            extra={"uri": uri},
        )
        return await call_next(context)

    async def on_get_prompt(self, context: MiddlewareContext, call_next):
        # Closes the #136 gap for prompts. The message is a
        # GetPromptRequestParams carrying `name` and `arguments`.
        message = context.message
        prompt_name = getattr(message, "name", None) or "<unknown>"
        arguments = getattr(message, "arguments", None) or {}
        component_name = f"prompt:{prompt_name}"
        identity = _caller_identity()

        limiter = self._limiter_for(component_name)
        try:
            limiter.check(component_name, identity=identity)
        except RateLimitError as e:
            raise PromptError(str(e)) from e

        redacted: dict[str, object] = (
            _redact_sensitive(dict(arguments)) if isinstance(arguments, dict) else {}
        )
        await self._audit.async_log(
            tool=component_name,
            action="called",
            identity=identity,
            extra={"arguments": redacted},
        )
        return await call_next(context)


class TargetRoutingMiddleware(Middleware):
    """Bind the calling session to the target router for each request.

    The router keys its selection map by a transport-stable session key, so
    this middleware derives that key (the HTTP ``mcp-session-id`` header, the
    stdio constant, or the no-context default) and binds it in a ``ContextVar``
    around the downstream handler. Context variables are task-local, which is
    what keeps concurrent sessions from observing each other's selection.
    """

    def __init__(self, router: TargetRouter) -> None:
        self._router = router

    @staticmethod
    def _session_key(fastmcp_context: object | None) -> str:
        return derive_session_key(fastmcp_context)

    async def on_call_tool(self, context: MiddlewareContext, call_next):
        session_key = self._session_key(context.fastmcp_context)
        with self._router.bind(session_key):
            return await call_next(context)

    async def on_read_resource(self, context: MiddlewareContext, call_next):
        session_key = self._session_key(context.fastmcp_context)
        with self._router.bind(session_key):
            return await call_next(context)

    async def on_get_prompt(self, context: MiddlewareContext, call_next):
        session_key = self._session_key(context.fastmcp_context)
        with self._router.bind(session_key):
            return await call_next(context)


def build_middleware_stack(
    *,
    audit: AuditLogger,
    rate_limiters: dict[str, RateLimiter],
    tool_categories: dict[str, str],
    policy_engine: PolicyEngine | None = None,
    default_profile: str = "default",
    target_router: TargetRouter | None = None,
) -> list[Middleware]:
    """Build the ordered middleware stack for the server.

    Order matters: the first added runs first on the way in, last on the way
    out. SecurityMiddleware runs early so rate limiting + audit apply to every
    call before the tool body executes. The built-in middleware (#139) adds:
    - ResponseCachingMiddleware: caches read-only tools + the 4 resources with
      a short TTL so the bespoke _OBJECT_INFO_TTL cache in client.py can be
      dropped once object_info-backed tools are covered.
    - ResponseLimitingMiddleware: caps large list_nodes/list_models/get_history
      payloads so they cannot blow an LLM context window.
    - PingMiddleware: keeps long-lived HTTP connections alive (no-op on stdio).
    - StructuredLoggingMiddleware: general request/response logging for ops,
      distinct from the security AuditLogger. include_payloads=False to avoid
      double-redaction work.
    """
    from fastmcp.server.middleware import PingMiddleware
    from fastmcp.server.middleware.caching import (
        CallToolSettings,
        ReadResourceSettings,
        ResponseCachingMiddleware,
    )
    from fastmcp.server.middleware.logging import StructuredLoggingMiddleware
    from fastmcp.server.middleware.response_limiting import ResponseLimitingMiddleware

    policy_middleware: list[Middleware] = []
    if policy_engine is not None:
        # Runs after SecurityMiddleware (rate limit + entry audit) and before
        # the built-ins so the active profile is available to the tool body.
        policy_middleware.append(
            PolicyMiddleware(
                audit=audit,
                policy_engine=policy_engine,
                default_profile=default_profile,
                target_router=target_router,
            )
        )

    # The response cache is keyed only by tool/resource + arguments, not by the
    # selected target. With more than one target configured, two sessions
    # could read each other's cached ComfyUI data, so caching is disabled
    # rather than leaking across targets.
    cache_middleware: list[Middleware] = []
    if target_router is None or len(target_router.names()) <= 1:
        cache_middleware.append(
            ResponseCachingMiddleware(
                call_tool_settings=CallToolSettings(
                    included_tools=[
                        "comfyui_list_nodes",
                        "comfyui_get_node_info",
                        "comfyui_list_model_folders",
                        "comfyui_list_extensions",
                        "comfyui_get_server_features",
                    ],
                    ttl=30,
                ),
                read_resource_settings=ReadResourceSettings(ttl=30),
            )
        )

    return [
        SecurityMiddleware(
            audit=audit, rate_limiters=rate_limiters, tool_categories=tool_categories
        ),
        *([TargetRoutingMiddleware(target_router)] if target_router is not None else []),
        *policy_middleware,
        *cache_middleware,
        ResponseLimitingMiddleware(
            max_size=500_000,
            tools=[
                "comfyui_list_nodes",
                "comfyui_get_node_info",
                "comfyui_list_models",
                "comfyui_get_history",
            ],
        ),
        PingMiddleware(interval_ms=30000),
        StructuredLoggingMiddleware(include_payloads=False),
    ]
