"""Tests for bounded target health checks and the target inventory tool (S4).

Covers ``health.check_target`` (healthy, down, timeout) and
``comfyui_list_targets`` (all targets, secret-free metadata, per-target
health with one instance down).
"""

from __future__ import annotations

import asyncio
import json

import httpx
import respx
from fastmcp import FastMCP

from comfyui_mcp.client import ComfyUIClient
from comfyui_mcp.health import check_target
from comfyui_mcp.target_router import DEFAULT_SESSION_KEY, TargetRouter
from comfyui_mcp.targets import TargetAuth, TargetConfig, TargetRegistry
from comfyui_mcp.tools.targets import register_target_tools


def _client(base_url: str = "http://test:8188") -> ComfyUIClient:
    # One attempt keeps the "down" cases fast; the tool path exercises the
    # normal client defaults.
    return ComfyUIClient(base_url=base_url, max_retries=1)


def _registry() -> TargetRegistry:
    return TargetRegistry(
        {
            "default": TargetConfig(name="default", url="http://default:8188"),
            "staging": TargetConfig(
                name="staging",
                url="http://staging:8188",
                auth=TargetAuth(type="bearer", token="staging-secret"),
                policy_profile="strict",
            ),
            "production": TargetConfig(
                name="production",
                url="http://production:8188",
                auth=TargetAuth(type="basic", username="alice", password="prod-secret"),
                tls_verify=False,
            ),
        }
    )


class TestCheckTarget:
    @respx.mock
    async def test_healthy_target_reports_version_and_latency(self):
        respx.get("http://test:8188/system_stats").mock(
            return_value=httpx.Response(200, json={"system": {"comfyui_version": "0.3.40"}})
        )

        result = await check_target(_client())

        assert result["healthy"] is True
        assert result["comfyui_version"] == "0.3.40"
        assert result["error"] is None
        assert isinstance(result["latency_ms"], float | int)
        assert result["latency_ms"] >= 0

    @respx.mock
    async def test_down_target_is_unhealthy_without_raising(self):
        respx.get("http://test:8188/system_stats").mock(
            side_effect=httpx.ConnectError("connection refused")
        )

        result = await check_target(_client(), timeout=1.0)

        assert result["healthy"] is False
        assert result["comfyui_version"] is None
        assert "connection refused" in result["error"]
        assert len(result["error"]) <= 200

    async def test_timeout_is_bounded_and_reported(self):
        class SlowClient:
            async def get_system_stats(self):
                await asyncio.sleep(1)
                return {}

        result = await check_target(SlowClient(), timeout=0.05)

        assert result["healthy"] is False
        assert "timed out" in result["error"]


class TestListTargets:
    async def test_lists_every_target_without_secrets_or_health(self):
        mcp = FastMCP("test")
        router = TargetRouter(_registry())
        router.select(DEFAULT_SESSION_KEY, "staging")
        fns = register_target_tools(mcp, router)

        result = await fns["comfyui_list_targets"]()

        assert result["ok"] is True
        assert result["selected"] == "staging"
        assert result["default"] == "default"
        assert [t["name"] for t in result["targets"]] == ["default", "staging", "production"]

        by_name = {t["name"]: t for t in result["targets"]}
        assert by_name["default"]["selected"] is False
        assert by_name["staging"]["selected"] is True
        assert by_name["staging"]["policy_profile"] == "strict"
        assert by_name["production"]["tls_verify"] is False
        assert by_name["staging"]["has_credentials"] is True
        assert by_name["default"]["has_credentials"] is False

        # Health is opt-in only.
        assert all("health" not in target for target in result["targets"])

        serialized = json.dumps(result)
        for secret in ("staging-secret", "alice", "prod-secret", "password", "username", "token"):
            assert secret not in serialized

    @respx.mock
    async def test_health_reports_one_down_target_and_the_rest_healthy(self):
        respx.get("http://default:8188/system_stats").mock(
            return_value=httpx.Response(200, json={"system": {"comfyui_version": "0.3.40"}})
        )
        respx.get("http://production:8188/system_stats").mock(
            return_value=httpx.Response(200, json={"system": {"comfyui_version": "0.3.39"}})
        )
        respx.get("http://staging:8188/system_stats").mock(
            side_effect=httpx.ConnectError("target is down")
        )

        mcp = FastMCP("test")
        fns = register_target_tools(mcp, TargetRouter(_registry()))

        result = await fns["comfyui_list_targets"](include_health=True)

        health = {t["name"]: t["health"] for t in result["targets"]}
        assert health["default"]["healthy"] is True
        assert health["default"]["comfyui_version"] == "0.3.40"
        assert health["production"]["healthy"] is True
        assert health["staging"]["healthy"] is False
        assert "target is down" in health["staging"]["error"]
