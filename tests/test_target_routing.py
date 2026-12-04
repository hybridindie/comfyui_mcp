"""Tests for session-scoped target routing (story S3, track main).

Covers the router itself (selection, default fallback, unknown names,
context-variable binding), the transport-stable session-key derivation, cache
isolation between targets, per-target policy profiles, and the end-to-end
middleware + tool path where two concurrent MCP sessions must never observe
each other's selected target.
"""

from __future__ import annotations

import asyncio
import contextvars
import json

import pytest
from fastmcp import Client, Context, FastMCP
from fastmcp.exceptions import ToolError

import comfyui_mcp.target_router as target_router_mod
from comfyui_mcp.audit import AuditLogger
from comfyui_mcp.client import TargetClientPool
from comfyui_mcp.config import Settings
from comfyui_mcp.middleware import (
    PolicyMiddleware,
    TargetRoutingMiddleware,
    build_middleware_stack,
)
from comfyui_mcp.policy import PolicyEngine, PolicyProfile
from comfyui_mcp.security.inspector import WorkflowInspector
from comfyui_mcp.security.rate_limit import RateLimiter
from comfyui_mcp.target_router import (
    DEFAULT_SESSION_KEY,
    STDIO_SESSION_KEY,
    TargetRouter,
    UnknownTargetError,
    derive_session_key,
)
from comfyui_mcp.targets import TargetAuth, TargetConfig, TargetRegistry
from comfyui_mcp.tools import generation
from comfyui_mcp.tools.targets import register_target_tools


def _registry(default_name: str = "default") -> TargetRegistry:
    return TargetRegistry(
        {
            "default": TargetConfig(name="default", url="http://default:8188"),
            "staging": TargetConfig(
                name="staging",
                url="http://staging:8188",
                auth=TargetAuth(type="bearer", token="staging-token"),
                policy_profile="strict",
            ),
            "production": TargetConfig(
                name="production",
                url="http://production:8188",
                auth=TargetAuth(type="bearer", token="production-token"),
            ),
        },
        default_name=default_name,
    )


@pytest.fixture
def router() -> TargetRouter:
    return TargetRouter(_registry())


@pytest.fixture
def rate_limiters() -> dict[str, RateLimiter]:
    return {
        "read": RateLimiter(max_per_minute=600),
        "workflow": RateLimiter(max_per_minute=600),
        "generation": RateLimiter(max_per_minute=600),
        "file": RateLimiter(max_per_minute=600),
    }


class TestTargetRouterSelection:
    def test_no_selection_uses_default(self, router):
        assert router.current_name("session-a") == "default"
        assert router.client_for("session-a").base_url == "http://default:8188"

    def test_select_updates_current_name(self, router):
        target = router.select("session-a", "staging")
        assert target.name == "staging"
        assert router.current_name("session-a") == "staging"
        assert router.client_for("session-a").base_url == "http://staging:8188"

    def test_selection_is_per_session(self, router):
        router.select("session-a", "staging")
        router.select("session-b", "production")
        assert router.current_name("session-a") == "staging"
        assert router.current_name("session-b") == "production"
        assert router.current_name("session-c") == "default"

    def test_unknown_target_lists_valid_names_and_keeps_previous(self, router):
        router.select("session-a", "staging")
        with pytest.raises(UnknownTargetError) as excinfo:
            router.select("session-a", "does-not-exist")

        error = excinfo.value
        assert error.name == "does-not-exist"
        assert sorted(error.valid_names) == ["default", "production", "staging"]
        assert error.previous == "staging"
        assert "does-not-exist" in str(error)
        # The failed selection did not replace the working one.
        assert router.current_name("session-a") == "staging"

    def test_clear_falls_back_to_default(self, router):
        router.select("session-a", "staging")
        router.clear("session-a")
        assert router.current_name("session-a") == "default"

    def test_default_name_comes_from_registry(self):
        router = TargetRouter(_registry(default_name="production"))
        assert router.default_name == "production"
        assert router.current_name("unseen") == "production"


class TestSessionKeyDerivation:
    """Keys must survive across requests, unlike ``Context.session_id``."""

    def test_http_key_uses_mcp_session_id_header(self, monkeypatch):
        monkeypatch.setattr(target_router_mod, "_http_session_id", lambda: "abc-123")
        assert derive_session_key(object()) == "http:abc-123"
        # The key does not depend on whether a context object was supplied:
        # both requests in one HTTP session share the header.
        assert derive_session_key(None) == "http:abc-123"

    def test_stdio_key_is_a_single_constant(self, monkeypatch):
        monkeypatch.setattr(target_router_mod, "_http_session_id", lambda: None)
        assert derive_session_key(object()) == STDIO_SESSION_KEY
        assert derive_session_key(object()) == STDIO_SESSION_KEY

    def test_no_context_key_is_the_default_bucket(self, monkeypatch):
        monkeypatch.setattr(target_router_mod, "_http_session_id", lambda: None)
        assert derive_session_key(None) == DEFAULT_SESSION_KEY

    def test_http_session_id_changes_do_not_follow_context_session_id(self, monkeypatch):
        """A new ``Context.session_id`` per request must not create a new key."""
        monkeypatch.setattr(target_router_mod, "_http_session_id", lambda: "stable")

        class _ChangingContext:
            def __init__(self, session_id: str) -> None:
                self.session_id = session_id

        assert derive_session_key(_ChangingContext("request-1")) == "http:stable"
        assert derive_session_key(_ChangingContext("request-2")) == "http:stable"


class TestTargetRouterBinding:
    def test_attribute_access_delegates_to_bound_client(self, router):
        router.select("session-a", "staging")
        with router.bind("session-a"):
            assert router.base_url == "http://staging:8188"
            assert router.headers == {"Authorization": "Bearer staging-token"}
            assert router.target_name == "staging"

        # Outside the binding the default client is resolved again.
        assert router.base_url == "http://default:8188"

    def test_unbound_access_uses_default(self, router):
        router.select("session-a", "staging")
        assert router.bound_session_id is None
        assert router.base_url == "http://default:8188"

    async def test_bindings_are_isolated_between_concurrent_tasks(self, router):
        router.select("session-a", "staging")
        router.select("session-b", "production")

        async def resolve(session_id: str) -> tuple[str, str]:
            with router.bind(session_id):
                # Yield so both tasks interleave while bound.
                await asyncio.sleep(0)
                return session_id, router.base_url

        a, b = await asyncio.gather(resolve("session-a"), resolve("session-b"))
        assert a == ("session-a", "http://staging:8188")
        assert b == ("session-b", "http://production:8188")

    def test_pool_creates_clients_lazily(self):
        registry = _registry()
        pool = TargetClientPool(registry)
        router = TargetRouter(pool=pool)
        assert pool.names() == []
        router.client_for("session-a")
        assert pool.names() == ["default"]


def _build_app(router: TargetRouter) -> FastMCP:
    """Minimal server: the selection tool plus a stand-in for a real tool."""
    mcp = FastMCP("target-routing-test")
    register_target_tools(mcp, router)

    @mcp.tool
    async def comfyui_run_workflow() -> dict:
        # Resolving these inside the tool proves the middleware bound the
        # session before the tool body ran.
        return {
            "target": router.target_name,
            "url": router.base_url,
            "authorization": router.headers.get("Authorization"),
        }

    mcp.add_middleware(TargetRoutingMiddleware(router))
    return mcp


class _FakeFastMCPContext:
    """Stand-in for FastMCP's context in the low-level harness.

    The router no longer reads ``session_id``; the transport key is derived
    from the HTTP header (simulated with a ContextVar) or the stdio constant.
    The attribute is kept so the fake still resembles the real object.
    """

    def __init__(self, session_id: str | None) -> None:
        self.session_id = session_id


class _FakeMessage:
    def __init__(self, name: str, arguments: dict) -> None:
        self.name = name
        self.arguments = arguments


class _FakeMiddlewareContext:
    def __init__(self, session_id: str | None, tool: str = "comfyui_run_workflow") -> None:
        self.fastmcp_context = _FakeFastMCPContext(session_id) if session_id is not None else None
        self.message = _FakeMessage(tool, {})


# Simulated ``mcp-session-id`` header for the low-level concurrency harness.
_TEST_HTTP_SESSION: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "test_http_session", default=None
)


@pytest.fixture
def http_session(monkeypatch) -> contextvars.ContextVar[str | None]:
    """Route ``derive_session_key`` through a per-task ContextVar.

    This models the real HTTP transport, where each session has a stable
    header and each request runs in its own task.
    """
    monkeypatch.setattr(target_router_mod, "_http_session_id", lambda: _TEST_HTTP_SESSION.get())
    return _TEST_HTTP_SESSION


async def _run_tool(
    router: TargetRouter,
    session_id: str | None,
) -> dict:
    """Invoke the run-workflow stand-in through the routing middleware."""

    async def call_next(_context):
        return {
            "target": router.target_name,
            "url": router.base_url,
            "authorization": router.headers.get("Authorization"),
        }

    middleware = TargetRoutingMiddleware(router)
    return await middleware.on_call_tool(_FakeMiddlewareContext(session_id), call_next)


class TestTargetRoutingIntegration:
    async def test_select_target_then_tool_uses_that_target(self, router, http_session):
        http_session.set("session-a")
        mcp = FastMCP("select-test")
        tools = register_target_tools(mcp, router)
        select = tools["comfyui_select_target"]

        selected = await select(name="staging", ctx=_FakeFastMCPContext("session-a"))
        assert selected["ok"] is True
        assert selected["selected"] == "staging"

        result = await _run_tool(router, "session-a")
        assert result == {
            "target": "staging",
            "url": "http://staging:8188",
            "authorization": "Bearer staging-token",
        }

    async def test_stdio_selection_persists_across_tool_calls(self, router):
        """stdio has one client per process, so a selection must survive.

        The in-memory client transport has no HTTP request; the derived key is
        the stdio constant for both calls, which is what makes this a
        persistent-client test.
        """
        mcp = _build_app(router)
        async with Client(mcp) as client:
            selected = await client.call_tool("comfyui_select_target", {"name": "staging"})
            assert selected.data["selected"] == "staging"

            result = await client.call_tool("comfyui_run_workflow", {})
            assert result.data["target"] == "staging"
            assert result.data["url"] == "http://staging:8188"

    async def test_no_selection_uses_default_target(self, router):
        # The tool is registered on a real server and runs without a
        # selection under the default target.
        mcp = _build_app(router)
        async with Client(mcp) as client:
            result = await client.call_tool("comfyui_run_workflow", {})
            assert result.data["target"] == "default"
            assert result.data["url"] == "http://default:8188"

    async def test_missing_session_falls_back_to_default(self, router):
        assert await _run_tool(router, None) == {
            "target": "default",
            "url": "http://default:8188",
            "authorization": None,
        }

    async def test_unknown_selection_is_structured_and_keeps_previous(self, router, http_session):
        http_session.set("session-a")
        mcp = FastMCP("select-test")
        select = register_target_tools(mcp, router)["comfyui_select_target"]
        ctx = _FakeFastMCPContext("session-a")

        assert (await select(name="staging", ctx=ctx))["ok"] is True

        error = await select(name="not-a-target", ctx=ctx)
        assert error["ok"] is False
        assert error["error"] == "unknown_target"
        assert error["valid_targets"] == ["default", "production", "staging"]
        assert error["selected"] == "staging"

        result = await _run_tool(router, "session-a")
        assert result["target"] == "staging"

    async def test_two_concurrent_sessions_do_not_share_targets(self, router, http_session):
        mcp = FastMCP("select-test")
        select = register_target_tools(mcp, router)["comfyui_select_target"]

        http_session.set("session-a")
        await select(name="staging", ctx=_FakeFastMCPContext("session-a"))
        http_session.set("session-b")
        await select(name="production", ctx=_FakeFastMCPContext("session-b"))

        # Interleave both requests so a shared, non-task-local binding would
        # let one session clobber the other's selection.
        async def resolve(session_id: str) -> dict:
            http_session.set(session_id)
            await asyncio.sleep(0)
            return await _run_tool(router, session_id)

        first_result, second_result = await asyncio.gather(
            resolve("session-a"), resolve("session-b")
        )

        assert first_result["target"] == "staging"
        assert first_result["url"] == "http://staging:8188"
        assert first_result["authorization"] == "Bearer staging-token"

        assert second_result["target"] == "production"
        assert second_result["url"] == "http://production:8188"
        assert second_result["authorization"] == "Bearer production-token"


class TestResponseCacheIsolation:
    @staticmethod
    def _stack(router, tmp_path, rate_limiters):
        return build_middleware_stack(
            audit=AuditLogger(audit_file=tmp_path / "audit.log"),
            rate_limiters=rate_limiters,
            tool_categories={},
            target_router=router,
        )

    def test_multi_target_stack_disables_response_caching(self, router, tmp_path, rate_limiters):
        from fastmcp.server.middleware.caching import ResponseCachingMiddleware

        stack = self._stack(router, tmp_path, rate_limiters)
        assert not any(isinstance(m, ResponseCachingMiddleware) for m in stack)

    def test_single_target_stack_keeps_response_caching(self, tmp_path, rate_limiters):
        from fastmcp.server.middleware.caching import ResponseCachingMiddleware

        single = TargetRouter(
            TargetRegistry(
                {"only": TargetConfig(name="only", url="http://only:8188")},
                default_name="only",
            )
        )
        stack = self._stack(single, tmp_path, rate_limiters)
        assert any(isinstance(m, ResponseCachingMiddleware) for m in stack)

    async def test_two_targets_do_not_share_cached_tool_data(
        self, router, tmp_path, rate_limiters, monkeypatch
    ):
        # Force the no-header path so both calls share one stdio session and
        # only the selected target differs.
        monkeypatch.setattr(target_router_mod, "_http_session_id", lambda: None)

        mcp = FastMCP("cache-isolation-test")
        register_target_tools(mcp, router)

        @mcp.tool
        async def comfyui_list_nodes() -> dict:
            return {"url": router.base_url}

        for middleware in self._stack(router, tmp_path, rate_limiters):
            mcp.add_middleware(middleware)

        async with Client(mcp) as client:
            await client.call_tool("comfyui_select_target", {"name": "staging"})
            first = await client.call_tool("comfyui_list_nodes", {})
            await client.call_tool("comfyui_select_target", {"name": "production"})
            second = await client.call_tool("comfyui_list_nodes", {})

        assert first.data["url"] == "http://staging:8188"
        assert second.data["url"] == "http://production:8188"


class _FakeGenerationClient:
    """Minimal client for ``_submit_workflow`` — no network."""

    async def get_node_replacements(self) -> None:
        return None

    async def post_prompt(self, wf: dict, **kwargs: object) -> dict:
        return {"prompt_id": "prompt-1"}


class TestTargetPolicyProfile:
    async def test_selected_target_policy_profile_is_applied(
        self, router, tmp_path, rate_limiters, monkeypatch
    ):
        """A strict target denies a node the default target allows."""
        monkeypatch.setattr(target_router_mod, "_http_session_id", lambda: None)

        engine = PolicyEngine(
            {
                "default": PolicyProfile(name="default"),
                "strict": PolicyProfile(name="strict", mode="enforce", denied_nodes=["Terminal"]),
            },
            default_profile="default",
        )
        audit = AuditLogger(audit_file=tmp_path / "audit.log")
        inspector = WorkflowInspector(mode="audit", dangerous_nodes=[])

        mcp = FastMCP("policy-target-test")
        register_target_tools(mcp, router)

        @mcp.tool
        async def comfyui_run_workflow(workflow: str, ctx: Context | None = None) -> dict:
            return await generation._submit_workflow(
                wf=json.loads(workflow),
                tool_name="comfyui_run_workflow",
                success_message="submitted",
                wait=False,
                client=_FakeGenerationClient(),  # type: ignore[arg-type]
                audit=audit,
                inspector=inspector,
                progress=None,
                ctx=ctx,
                policy_engine=engine,
            )

        for middleware in build_middleware_stack(
            audit=audit,
            rate_limiters=rate_limiters,
            tool_categories={},
            policy_engine=engine,
            default_profile="default",
            target_router=router,
        ):
            mcp.add_middleware(middleware)

        workflow = json.dumps({"1": {"class_type": "Terminal", "inputs": {}}})

        async with Client(mcp) as client:
            # The default target's profile allows the node.
            allowed = await client.call_tool("comfyui_run_workflow", {"workflow": workflow})
            assert allowed.data["status"] == "submitted"

            # Selecting the strict target switches the evaluation profile.
            await client.call_tool("comfyui_select_target", {"name": "staging"})
            with pytest.raises(ToolError, match="denied by policy profile 'strict'"):
                await client.call_tool("comfyui_run_workflow", {"workflow": workflow})


class TestLegacyDefaultProfile:
    @pytest.mark.parametrize("env_override", [False, True])
    async def test_legacy_default_profile_applies_without_explicit_target_profile(
        self, tmp_path, rate_limiters, monkeypatch, env_override
    ):
        """``security.default_profile`` must not be downgraded by a synthesised target.

        A legacy single-target config has no ``targets`` block, so the
        implicit target never explicitly sets ``policy_profile``. The
        middleware must fall back to the configured strict profile rather than
        the target model's ``"default"`` default. The env-override case
        re-validates the target and must preserve the original explicitness.
        """
        monkeypatch.setattr(target_router_mod, "_http_session_id", lambda: None)
        if env_override:
            monkeypatch.setenv("COMFYUI_URL", "http://example.test:8188")

        settings = Settings(
            security={
                "default_profile": "strict",
                "profiles": {
                    "default": {"mode": "audit", "allow_paid_nodes": True},
                    "strict": {
                        "mode": "enforce",
                        "denied_nodes": ["Terminal"],
                        "allow_paid_nodes": True,
                    },
                },
            }
        )
        target = settings.target_registry.default
        assert "policy_profile" not in target.model_fields_set
        if env_override:
            assert target.url == "http://example.test:8188"

        router = TargetRouter(settings.target_registry)
        engine = PolicyEngine(
            settings.security.profiles,
            default_profile=settings.security.default_profile,
        )
        audit = AuditLogger(audit_file=tmp_path / "audit.log")
        inspector = WorkflowInspector(mode="audit", dangerous_nodes=[])

        mcp = FastMCP("legacy-default-profile-test")
        register_target_tools(mcp, router)

        @mcp.tool
        async def comfyui_run_workflow(workflow: str, ctx: Context | None = None) -> dict:
            return await generation._submit_workflow(
                wf=json.loads(workflow),
                tool_name="comfyui_run_workflow",
                success_message="submitted",
                wait=False,
                client=_FakeGenerationClient(),  # type: ignore[arg-type]
                audit=audit,
                inspector=inspector,
                progress=None,
                ctx=ctx,
                policy_engine=engine,
            )

        for middleware in build_middleware_stack(
            audit=audit,
            rate_limiters=rate_limiters,
            tool_categories={},
            policy_engine=engine,
            default_profile=settings.security.default_profile,
            target_router=router,
        ):
            mcp.add_middleware(middleware)

        policy_middleware = PolicyMiddleware(
            audit=audit,
            policy_engine=engine,
            default_profile=settings.security.default_profile,
            target_router=router,
        )
        assert policy_middleware.active_profile == "strict"

        workflow = json.dumps({"1": {"class_type": "Terminal", "inputs": {}}})
        async with Client(mcp) as client:
            with pytest.raises(ToolError, match="denied by policy profile 'strict'"):
                await client.call_tool("comfyui_run_workflow", {"workflow": workflow})


def test_policy_middleware_publishes_selected_profile(router, tmp_path):
    """The middleware reads the bound target, not just the server default."""
    engine = PolicyEngine(
        {
            "default": PolicyProfile(name="default"),
            "strict": PolicyProfile(name="strict", mode="enforce"),
        },
        default_profile="default",
    )
    middleware = PolicyMiddleware(
        audit=AuditLogger(audit_file=tmp_path / "audit.log"),
        policy_engine=engine,
        default_profile="default",
        target_router=router,
    )

    router.select("session-a", "staging")
    with router.bind("session-a"):
        assert middleware.active_profile == "strict"

    assert middleware.active_profile == "default"
