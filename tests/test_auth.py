"""Tests for target authentication headers and secret-free errors."""

import base64

import httpx
import pytest
import respx

from comfyui_mcp.client import (
    ComfyUIClient,
    TargetClientPool,
    TargetRequestError,
    build_auth_headers,
    create_target_client,
)
from comfyui_mcp.targets import TargetAuth, TargetConfig, TargetRegistry


class TestBuildAuthHeaders:
    def test_bearer(self):
        headers = build_auth_headers(TargetAuth(type="bearer", token="tok-123"))
        assert headers == {"Authorization": "Bearer tok-123"}

    def test_basic(self):
        headers = build_auth_headers(TargetAuth(type="basic", username="alice", password="s3cret"))
        encoded = headers["Authorization"].removeprefix("Basic ")
        assert base64.b64decode(encoded).decode() == "alice:s3cret"

    def test_basic_without_password(self):
        headers = build_auth_headers(TargetAuth(type="basic", username="alice"))
        encoded = headers["Authorization"].removeprefix("Basic ")
        assert base64.b64decode(encoded).decode() == "alice:"

    def test_none(self):
        assert build_auth_headers(TargetAuth()) == {}

    def test_bearer_without_token_does_not_echo_anything(self):
        with pytest.raises(ValueError, match="bearer auth requires a token") as excinfo:
            build_auth_headers(TargetAuth(type="bearer"))
        assert "None" not in str(excinfo.value)

    def test_basic_without_username_does_not_echo_anything(self):
        with pytest.raises(ValueError, match="basic auth requires a username") as excinfo:
            build_auth_headers(TargetAuth(type="basic"))
        assert "None" not in str(excinfo.value)


class TestClientAuthHeaders:
    @respx.mock
    async def test_bearer_header_is_sent(self):
        client = ComfyUIClient(
            base_url="http://bearer:8188",
            headers=build_auth_headers(TargetAuth(type="bearer", token="tok-123")),
        )
        route = respx.get("http://bearer:8188/queue").mock(
            return_value=httpx.Response(200, json={"queue_running": [], "queue_pending": []})
        )
        await client.get_queue()
        assert route.calls.last.request.headers["Authorization"] == "Bearer tok-123"

    @respx.mock
    async def test_basic_header_is_sent(self):
        client = ComfyUIClient(
            base_url="http://basic:8188",
            headers=build_auth_headers(
                TargetAuth(type="basic", username="alice", password="s3cret")
            ),
        )
        route = respx.get("http://basic:8188/queue").mock(
            return_value=httpx.Response(200, json={"queue_running": [], "queue_pending": []})
        )
        await client.get_queue()
        header = route.calls.last.request.headers["Authorization"]
        assert header.startswith("Basic ")
        assert base64.b64decode(header.removeprefix("Basic ")).decode() == "alice:s3cret"

    def test_no_shared_header_mutation(self):
        first = ComfyUIClient(headers={"Authorization": "Bearer one"})
        second = ComfyUIClient(headers={"Authorization": "Bearer two"})
        exposed = first.headers
        exposed["Authorization"] = "Bearer tampered"
        assert first.headers == {"Authorization": "Bearer one"}
        assert second.headers == {"Authorization": "Bearer two"}


def _registry(*targets: TargetConfig, default_name: str) -> TargetRegistry:
    return TargetRegistry({target.name: target for target in targets}, default_name)


class TestTargetClientPoolAuth:
    def test_clients_get_their_own_auth_headers(self):
        registry = _registry(
            TargetConfig(
                name="bearer",
                url="http://bearer:8188",
                auth=TargetAuth(type="bearer", token="tok-123"),
            ),
            TargetConfig(
                name="basic",
                url="http://basic:8188",
                auth=TargetAuth(type="basic", username="alice", password="s3cret"),
            ),
            default_name="bearer",
        )
        pool = TargetClientPool(registry)
        assert pool.get("bearer").headers == {"Authorization": "Bearer tok-123"}
        basic_header = pool.get("basic").headers["Authorization"]
        assert base64.b64decode(basic_header.removeprefix("Basic ")).decode() == "alice:s3cret"
        # Mutating one client's exposed headers cannot reach the other.
        pool.get("bearer").headers["Authorization"] = "Bearer tampered"
        assert pool.get("bearer").headers == {"Authorization": "Bearer tok-123"}

    @respx.mock
    async def test_unreachable_target_error_names_target_and_hides_secret(self, monkeypatch):
        import asyncio

        async def _no_sleep(_seconds):
            return None

        monkeypatch.setattr(asyncio, "sleep", _no_sleep)
        registry = _registry(
            TargetConfig(
                name="dead",
                url="http://dead:8188",
                auth=TargetAuth(type="bearer", token="super-secret-token"),
            ),
            TargetConfig(
                name="live",
                url="http://live:8188",
                auth=TargetAuth(type="basic", username="alice", password="hunter2"),
            ),
            default_name="dead",
        )
        pool = TargetClientPool(registry)
        respx.get("http://dead:8188/queue").mock(
            side_effect=httpx.ConnectError("connection refused")
        )
        respx.get("http://live:8188/queue").mock(
            return_value=httpx.Response(200, json={"queue_running": [], "queue_pending": []})
        )

        with pytest.raises(TargetRequestError) as excinfo:
            await pool.get("dead").get_queue()

        message = str(excinfo.value)
        assert "dead" in message
        assert "super-secret-token" not in message
        assert isinstance(excinfo.value.__cause__, httpx.ConnectError)

        # The failing target does not disturb the healthy one.
        assert await pool.get("live").get_queue() == {
            "queue_running": [],
            "queue_pending": [],
        }
        assert pool.get("live") is pool.get("live")
        assert "hunter2" not in str(excinfo.value)

    def test_create_target_client_uses_target_settings(self):
        target = TargetConfig(
            name="remote",
            url="https://remote.example:8443",
            auth=TargetAuth(type="bearer", token="tok"),
            tls_verify=False,
            timeout_connect=5,
            timeout_read=9,
        )
        client = create_target_client(target)
        assert client.base_url == "https://remote.example:8443"
        assert client.target_name == "remote"
        assert client.headers == {"Authorization": "Bearer tok"}


class TestServerPoolWiring:
    def test_build_server_exposes_pool_and_router(self, monkeypatch):
        from comfyui_mcp import dependencies
        from comfyui_mcp.config import ComfyUISettings, Settings
        from comfyui_mcp.server import _build_server
        from comfyui_mcp.target_router import TargetRouter

        for var in (
            "COMFYUI_URL",
            "COMFYUI_TLS_VERIFY",
            "COMFYUI_TIMEOUT_CONNECT",
            "COMFYUI_TIMEOUT_READ",
        ):
            monkeypatch.delenv(var, raising=False)

        settings = Settings(
            comfyui=ComfyUISettings(url="http://legacy:8188"),
            targets={
                "bearer": TargetConfig(
                    name="bearer",
                    url="http://bearer:8188",
                    auth=TargetAuth(type="bearer", token="tok-123"),
                ),
                "basic": TargetConfig(
                    name="basic",
                    url="http://basic:8188",
                    auth=TargetAuth(type="basic", username="alice", password="s3cret"),
                ),
            },
            targets_default="bearer",
        )
        _, _, client, _ = _build_server(settings)

        # The registration path receives a router that proxies to the pooled
        # client for the calling session (default target when unbound).
        assert isinstance(client, TargetRouter)

        pool = dependencies.get_client_pool()
        assert pool is client.pool
        assert pool.registry is client.registry
        assert client.current_name(None) == pool.registry.default_name == "bearer"
        assert client.client_for(None) is pool.default()
        assert client.base_url == "http://bearer:8188"
        assert client.headers == {"Authorization": "Bearer tok-123"}
        # Clients are lazy: only the default exists until another target is used.
        assert pool.names() == ["bearer"]

    async def test_lifespan_closes_every_pool_client(self):
        from comfyui_mcp.server import _lifespan

        registry = _registry(
            TargetConfig(name="alpha", url="http://alpha:8188"),
            TargetConfig(name="beta", url="http://beta:8188"),
            default_name="alpha",
        )
        pool = TargetClientPool(registry)
        alpha = pool.get("alpha")
        beta = pool.get("beta")
        await alpha._get_client()
        await beta._get_client()
        search = httpx.AsyncClient()

        async with _lifespan(None, pool=pool, client=alpha, search_http=search):
            pass

        assert alpha._client is None
        assert beta._client is None
        assert len(pool) == 0
        assert search.is_closed

    @respx.mock
    async def test_http_error_names_target_and_hides_secret(self):
        registry = _registry(
            TargetConfig(
                name="remote",
                url="http://remote:8188",
                auth=TargetAuth(type="bearer", token="super-secret-token"),
            ),
            default_name="remote",
        )
        pool = TargetClientPool(registry)
        respx.get("http://remote:8188/queue").mock(return_value=httpx.Response(500, text="boom"))

        with pytest.raises(httpx.HTTPStatusError) as excinfo:
            await pool.default().get_queue()

        message = str(excinfo.value)
        assert "remote" in message
        assert "super-secret-token" not in message
        assert excinfo.value.response.status_code == 500
