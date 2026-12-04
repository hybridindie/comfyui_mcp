"""Tests for session-scoped target routing (story S3, track main).

Covers the router itself (selection, default fallback, unknown names,
context-variable binding) and the end-to-end middleware + tool path where two
concurrent MCP sessions must never observe each other's selected target.
"""

from __future__ import annotations

import asyncio

import pytest
from fastmcp import Client, FastMCP

from comfyui_mcp.client import TargetClientPool
from comfyui_mcp.middleware import TargetRoutingMiddleware
from comfyui_mcp.target_router import TargetRouter, UnknownTargetError
from comfyui_mcp.targets import TargetAuth, TargetConfig, TargetRegistry
from comfyui_mcp.tools.targets import register_target_tools


def _registry(default_name: str = "default") -> TargetRegistry:
    return TargetRegistry(
        {
            "default": TargetConfig(name="default", url="http://default:8188"),
            "staging": TargetConfig(
                name="staging",
                url="http://staging:8188",
                auth=TargetAuth(type="bearer", token="staging-token"),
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
    """Stable session id for the integration harness.

    FastMCP's in-memory transport issues a fresh session id per call, so the
    stable-session behaviour that HTTP transports provide is simulated here.
    """

    def __init__(self, session_id: str | None) -> None:
        self.session_id = session_id


class _FakeMessage:
    def __init__(self, name: str, arguments: dict) -> None:
        self.name = name
        self.arguments = arguments


class _FakeMiddlewareContext:
    def __init__(self, session_id: str | None, tool: str = "comfyui_run_workflow") -> None:
        self.fastmcp_context = _FakeFastMCPContext(session_id)
        self.message = _FakeMessage(tool, {})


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
    async def test_select_target_then_tool_uses_that_target(self, router):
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

    async def test_unknown_selection_is_structured_and_keeps_previous(self, router):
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

    async def test_two_concurrent_sessions_do_not_share_targets(self, router):
        mcp = FastMCP("select-test")
        select = register_target_tools(mcp, router)["comfyui_select_target"]
        await select(name="staging", ctx=_FakeFastMCPContext("session-a"))
        await select(name="production", ctx=_FakeFastMCPContext("session-b"))

        # Interleave both requests so a shared, non-task-local binding would
        # let one session clobber the other's selection.
        async def resolve(session_id: str) -> dict:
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
