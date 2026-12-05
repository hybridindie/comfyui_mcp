"""Tests for file operation MCP tools."""

import base64
import json
import struct
import zlib

import httpx
import pytest
import respx
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from comfyui_mcp.audit import AuditLogger
from comfyui_mcp.client import ComfyUIClient
from comfyui_mcp.security.rate_limit import RateLimiter
from comfyui_mcp.security.sanitizer import PathSanitizer, PathValidationError
from comfyui_mcp.tools.files import _extract_png_metadata, register_file_tools


def _build_chunk(chunk_type: bytes, data: bytes) -> bytes:
    """Build a PNG chunk: length + type + data + CRC."""
    import binascii

    chunk_body = chunk_type + data
    crc = binascii.crc32(chunk_body) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_body + struct.pack(">I", crc)


def _build_png_with_text_chunks(text_chunks: dict[str, str]) -> bytes:
    """Build a minimal valid PNG with tEXt chunks for testing."""
    png_signature = b"\x89PNG\r\n\x1a\n"

    # Minimal IHDR chunk (13 bytes of data)
    ihdr_data = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)  # 1x1 RGB
    ihdr = _build_chunk(b"IHDR", ihdr_data)

    # tEXt chunks
    text_chunks_bytes = b""
    for key, value in text_chunks.items():
        chunk_data = key.encode("latin-1") + b"\x00" + value.encode("latin-1")
        text_chunks_bytes += _build_chunk(b"tEXt", chunk_data)

    # Minimal IDAT chunk (empty compressed data)
    idat = _build_chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00"))

    # IEND chunk
    iend = _build_chunk(b"IEND", b"")

    return png_signature + ihdr + text_chunks_bytes + idat + iend


def _build_png_with_ztxt_chunks(text_chunks: dict[str, str]) -> bytes:
    """Build a minimal valid PNG with zTXt chunks for testing."""
    png_signature = b"\x89PNG\r\n\x1a\n"

    ihdr_data = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    ihdr = _build_chunk(b"IHDR", ihdr_data)

    ztxt_chunks_bytes = b""
    for key, value in text_chunks.items():
        compressed = zlib.compress(value.encode("utf-8"))
        chunk_data = key.encode("latin-1") + b"\x00" + b"\x00" + compressed
        ztxt_chunks_bytes += _build_chunk(b"zTXt", chunk_data)

    idat = _build_chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00"))
    iend = _build_chunk(b"IEND", b"")

    return png_signature + ihdr + ztxt_chunks_bytes + idat + iend


@pytest.fixture
def components(tmp_path):
    client = ComfyUIClient(base_url="http://test:8188")
    audit = AuditLogger(audit_file=tmp_path / "audit.log")
    limiter = RateLimiter(max_per_minute=60)
    sanitizer = PathSanitizer(
        allowed_extensions=[".png", ".jpg", ".jpeg", ".webp", ".json"],
        max_size_mb=50,
        allowed_media_extensions=[".mp4", ".webm", ".mp3", ".wav"],
    )
    return client, audit, limiter, sanitizer


class TestUploadImage:
    @respx.mock
    async def test_upload_valid_image(self, components):
        client, audit, limiter, sanitizer = components
        respx.post("http://test:8188/upload/image").mock(
            return_value=httpx.Response(
                200, json={"name": "test.png", "subfolder": "", "type": "input"}
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        image_b64 = base64.b64encode(b"fake-png-data").decode()
        result = await tools["comfyui_upload_image"](filename="test.png", image_data=image_b64)
        assert "test.png" in result

    async def test_upload_path_traversal_blocked(self, components):
        client, audit, limiter, sanitizer = components
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        image_b64 = base64.b64encode(b"fake").decode()
        with pytest.raises(ToolError):
            await tools["comfyui_upload_image"](
                filename="../../etc/passwd.png", image_data=image_b64
            )

    async def test_upload_bad_extension_blocked(self, components):
        client, audit, limiter, sanitizer = components
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        image_b64 = base64.b64encode(b"fake").decode()
        with pytest.raises(ToolError):
            await tools["comfyui_upload_image"](filename="malicious.py", image_data=image_b64)


class TestUploadImageMaxUploadSize:
    @respx.mock
    async def test_upload_over_server_limit_rejected_locally(self, components):
        client, audit, limiter, sanitizer = components
        respx.get("http://test:8188/features").mock(
            return_value=httpx.Response(200, json={"max_upload_size": 10})  # 10 bytes
        )
        upload_route = respx.post("http://test:8188/upload/image").mock(
            return_value=httpx.Response(200, json={"name": "big.png"})
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        with pytest.raises(ToolError, match="max_upload_size"):
            await tools["comfyui_upload_image"](
                filename="big.png", image_data=base64.b64encode(b"x" * 50).decode()
            )
        assert not upload_route.calls  # rejected before hitting ComfyUI

    @respx.mock
    async def test_upload_within_server_limit_succeeds(self, components):
        client, audit, limiter, sanitizer = components
        respx.get("http://test:8188/features").mock(
            return_value=httpx.Response(200, json={"max_upload_size": 1000})
        )
        respx.post("http://test:8188/upload/image").mock(
            return_value=httpx.Response(200, json={"name": "ok.png"})
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        result = await tools["comfyui_upload_image"](
            filename="ok.png", image_data=base64.b64encode(b"x" * 100).decode()
        )
        assert "Uploaded" in result

    @respx.mock
    async def test_upload_exactly_at_limit_succeeds(self, components):
        client, audit, limiter, sanitizer = components
        respx.get("http://test:8188/features").mock(
            return_value=httpx.Response(200, json={"max_upload_size": 50})
        )
        respx.post("http://test:8188/upload/image").mock(
            return_value=httpx.Response(200, json={"name": "edge.png"})
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        await tools["comfyui_upload_image"](
            filename="edge.png", image_data=base64.b64encode(b"x" * 50).decode()
        )

    @respx.mock
    async def test_features_unavailable_falls_back_to_config(self, components):
        # /features failing (e.g. old ComfyUI) must not break uploads;
        # sanitizer's configured max still applies.
        client, audit, limiter, sanitizer = components
        respx.get("http://test:8188/features").mock(
            return_value=httpx.Response(404, text="not found")
        )
        respx.post("http://test:8188/upload/image").mock(
            return_value=httpx.Response(200, json={"name": "small.png"})
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        result = await tools["comfyui_upload_image"](
            filename="small.png", image_data=base64.b64encode(b"x" * 10).decode()
        )
        assert "Uploaded" in result

    @respx.mock
    async def test_rejection_audit_logged(self, components, tmp_path):
        client, audit, limiter, sanitizer = components
        respx.get("http://test:8188/features").mock(
            return_value=httpx.Response(200, json={"max_upload_size": 10})
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        with pytest.raises(ToolError, match="max_upload_size"):
            await tools["comfyui_upload_image"](
                filename="big.png", image_data=base64.b64encode(b"x" * 50).decode()
            )
        entries = (tmp_path / "audit.log").read_text().splitlines()
        assert any("upload_rejected" in line for line in entries)

    @respx.mock
    async def test_features_without_max_upload_size_key_skips_check(self, components):
        client, audit, limiter, sanitizer = components
        respx.get("http://test:8188/features").mock(
            return_value=httpx.Response(200, json={"supports_preview_metadata": True})
        )
        respx.post("http://test:8188/upload/image").mock(
            return_value=httpx.Response(200, json={"name": "ok.png"})
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        result = await tools["comfyui_upload_image"](
            filename="ok.png", image_data=base64.b64encode(b"x" * 10).decode()
        )
        assert "Uploaded" in result


class TestUploadImageDestination:
    @respx.mock
    async def test_upload_to_output_dir(self, components):
        client, audit, limiter, sanitizer = components
        route = respx.post("http://test:8188/upload/image").mock(
            return_value=httpx.Response(
                200, json={"name": "x.png", "subfolder": "", "type": "output"}
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        result = await tools["comfyui_upload_image"](
            filename="x.png",
            image_data="ZGF0YQ==",  # base64 "data"
            destination="output",
        )
        body = route.calls.last.request.content
        assert b'name="type"' in body
        assert b"output" in body
        assert "Uploaded" in result

    @respx.mock
    async def test_upload_with_overwrite(self, components):
        client, audit, limiter, sanitizer = components
        route = respx.post("http://test:8188/upload/image").mock(
            return_value=httpx.Response(
                200, json={"name": "x.png", "subfolder": "", "type": "input"}
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        await tools["comfyui_upload_image"](
            filename="x.png",
            image_data="ZGF0YQ==",
            overwrite=True,
        )
        body = route.calls.last.request.content
        assert b'name="overwrite"' in body
        assert b"true" in body

    @respx.mock
    async def test_upload_default_unchanged(self, components):
        # Verify existing default-call behavior is byte-identical to before:
        # no 'type' or 'overwrite' fields in the multipart body.
        client, audit, limiter, sanitizer = components
        route = respx.post("http://test:8188/upload/image").mock(
            return_value=httpx.Response(
                200, json={"name": "x.png", "subfolder": "", "type": "input"}
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        await tools["comfyui_upload_image"](
            filename="x.png",
            image_data="ZGF0YQ==",
        )
        body = route.calls.last.request.content
        assert b'name="type"' not in body
        assert b'name="overwrite"' not in body


class TestGetImage:
    @respx.mock
    async def test_get_image_returns_base64(self, components):
        client, audit, limiter, sanitizer = components
        respx.get("http://test:8188/view").mock(
            return_value=httpx.Response(
                200, content=b"image-bytes", headers={"content-type": "image/png"}
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        result = await tools["comfyui_get_image"](filename="output.png")
        assert "base64" in result or "image" in result.lower()

    @respx.mock
    async def test_get_image_data_uri_uses_internal_client_url(self, components):
        client, audit, limiter, sanitizer = components
        route = respx.get("http://test:8188/view").mock(
            return_value=httpx.Response(
                200, content=b"image-bytes", headers={"content-type": "image/png"}
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(
            mcp,
            client,
            audit,
            limiter,
            sanitizer,
            image_view_base_url="https://images.example.com/comfyui",
        )

        result = await tools["comfyui_get_image"](
            filename="output.png",
            response_format="data_uri",
        )

        assert result.startswith("data:image/png;base64,")
        assert route.calls
        request = route.calls[0].request
        assert request.url.params["type"] == "output"

    @respx.mock
    async def test_get_image_data_uri_ignores_overrides(self, components):
        client, audit, limiter, sanitizer = components
        route = respx.get("http://test:8188/view").mock(
            return_value=httpx.Response(
                200, content=b"image-bytes", headers={"content-type": "image/png"}
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(
            mcp,
            client,
            audit,
            limiter,
            sanitizer,
            image_view_base_url="https://internal.example.com",
        )

        result = await tools["comfyui_get_image"](
            filename="output.png",
            response_format="data_uri",
            base_url_override="https://public.example.com/comfyui",
        )

        assert result.startswith("data:image/png;base64,")
        assert route.calls
        request = route.calls[0].request
        assert request.url.params["type"] == "output"

    async def test_get_image_returns_url_with_config_override(self, components):
        client, audit, limiter, sanitizer = components
        mcp = FastMCP("test")
        tools = register_file_tools(
            mcp,
            client,
            audit,
            limiter,
            sanitizer,
            image_view_base_url="https://images.example.com/comfyui",
        )

        result = await tools["comfyui_get_image"](
            filename="output.png",
            response_format="url",
        )

        assert result == (
            "https://images.example.com/comfyui/view?filename=output.png&subfolder=&type=output"
        )

    async def test_get_image_returns_url_with_per_call_override(self, components):
        client, audit, limiter, sanitizer = components
        mcp = FastMCP("test")
        tools = register_file_tools(
            mcp,
            client,
            audit,
            limiter,
            sanitizer,
            image_view_base_url="https://internal.example.com",
        )

        result = await tools["comfyui_get_image"](
            filename="output.png",
            response_format="url",
            base_url_override="https://public.example.com/comfyui",
        )

        assert result == (
            "https://public.example.com/comfyui/view?filename=output.png&subfolder=&type=output"
        )

    async def test_get_image_traversal_blocked(self, components):
        client, audit, limiter, sanitizer = components
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        with pytest.raises(PathValidationError):
            await tools["comfyui_get_image"](filename="../../../etc/shadow.png")


class TestGetImageContentTypes:
    @respx.mock
    async def test_svg_response_rejected(self, components):
        client, audit, limiter, sanitizer = components
        respx.get("http://test:8188/view").mock(
            return_value=httpx.Response(
                200,
                content=b"<svg xmlns='http://www.w3.org/2000/svg'></svg>",
                headers={"content-type": "image/svg+xml"},
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        with pytest.raises(ValueError, match="non-image"):
            await tools["comfyui_get_image"](filename="out.png")

    @respx.mock
    async def test_svg_with_charset_param_rejected(self, components):
        client, audit, limiter, sanitizer = components
        respx.get("http://test:8188/view").mock(
            return_value=httpx.Response(
                200,
                content=b"<svg/>",
                headers={"content-type": "image/svg+xml; charset=utf-8"},
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        with pytest.raises(ValueError, match="non-image"):
            await tools["comfyui_get_image"](filename="out.png")

    @respx.mock
    async def test_html_response_rejected(self, components):
        client, audit, limiter, sanitizer = components
        respx.get("http://test:8188/view").mock(
            return_value=httpx.Response(
                200,
                content=b"<html><script>alert(1)</script></html>",
                headers={"content-type": "text/html; charset=utf-8"},
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        with pytest.raises(ValueError, match="non-image"):
            await tools["comfyui_get_image"](filename="out.png")

    @respx.mock
    async def test_unknown_content_type_rejected(self, components):
        client, audit, limiter, sanitizer = components
        respx.get("http://test:8188/view").mock(
            return_value=httpx.Response(
                200,
                content=b"opaque-bytes",
                headers={"content-type": "application/octet-stream"},
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        with pytest.raises(ValueError, match="non-image"):
            await tools["comfyui_get_image"](filename="out.png")

    @respx.mock
    async def test_missing_content_type_rejected(self, components):
        client, audit, limiter, sanitizer = components
        respx.get("http://test:8188/view").mock(
            return_value=httpx.Response(200, content=b"mystery-bytes")
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        with pytest.raises(ValueError, match="non-image"):
            await tools["comfyui_get_image"](filename="out.png")

    @respx.mock
    async def test_video_content_type_rejected(self, components):
        client, audit, limiter, sanitizer = components
        respx.get("http://test:8188/view").mock(
            return_value=httpx.Response(
                200,
                content=b"video-bytes",
                headers={"content-type": "video/mp4"},
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        with pytest.raises(ValueError, match="non-image"):
            await tools["comfyui_get_image"](filename="out.png")

    @respx.mock
    async def test_case_insensitive_image_allowlist(self, components):
        client, audit, limiter, sanitizer = components
        respx.get("http://test:8188/view").mock(
            return_value=httpx.Response(
                200,
                content=b"png-bytes",
                headers={"content-type": "IMAGE/PNG"},
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        result = await tools["comfyui_get_image"](filename="out.png")
        assert result.startswith("data:image/png;base64,")

    @respx.mock
    async def test_rejection_audit_logged(self, components, tmp_path):
        client, audit, limiter, sanitizer = components
        respx.get("http://test:8188/view").mock(
            return_value=httpx.Response(
                200,
                content=b"<svg/>",
                headers={"content-type": "image/svg+xml"},
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        with pytest.raises(ValueError, match="non-image"):
            await tools["comfyui_get_image"](filename="out.png")
        entries = (tmp_path / "audit.log").read_text().splitlines()
        assert any("content_type_rejected" in line for line in entries)


class TestGetImagePreview:
    @respx.mock
    async def test_data_uri_with_webp_preview(self, components):
        client, audit, limiter, sanitizer = components
        respx.get("http://test:8188/view").mock(
            return_value=httpx.Response(
                200,
                content=b"webp-bytes",
                headers={"content-type": "image/webp"},
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        result = await tools["comfyui_get_image"](
            filename="out.png",
            preview_format="webp",
            preview_quality=85,
        )
        assert result.startswith("data:image/webp;base64,")

    @respx.mock
    async def test_data_uri_with_jpeg_preview(self, components):
        client, audit, limiter, sanitizer = components
        route = respx.get("http://test:8188/view").mock(
            return_value=httpx.Response(
                200,
                content=b"jpeg-bytes",
                headers={"content-type": "image/jpeg"},
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        await tools["comfyui_get_image"](
            filename="out.png",
            preview_format="jpeg",
            preview_quality=50,
        )
        params = dict(route.calls.last.request.url.params.multi_items())
        assert params["preview"] == "jpeg;50"

    async def test_quality_without_format_rejected(self, components):
        client, audit, limiter, sanitizer = components
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        with pytest.raises(ValueError, match="preview_format"):
            await tools["comfyui_get_image"](
                filename="out.png",
                preview_quality=85,
            )

    async def test_url_format_ignores_preview(self, components):
        client, audit, limiter, sanitizer = components
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        # When response_format='url', preview params should be ignored
        # (the returned /view URL is unchanged; LLMs that want a thumbnail
        # should use response_format='data_uri').
        result = await tools["comfyui_get_image"](
            filename="out.png",
            response_format="url",
            preview_format="webp",
            preview_quality=80,
        )
        assert "/view?" in result
        assert "preview" not in result


class TestExtractPngMetadata:
    def test_extracts_text_chunks(self):
        workflow = json.dumps({"1": {"class_type": "KSampler", "inputs": {}}})
        prompt = json.dumps({"1": {"class_type": "KSampler", "inputs": {}}})
        png_data = _build_png_with_text_chunks({"workflow": workflow, "prompt": prompt})
        result = _extract_png_metadata(png_data)
        assert "workflow" in result
        assert "prompt" in result
        assert result["workflow"] == workflow
        assert result["prompt"] == prompt

    def test_extracts_ztxt_compressed_chunks(self):
        workflow = json.dumps({"1": {"class_type": "KSampler", "inputs": {}}})
        png_data = _build_png_with_ztxt_chunks({"workflow": workflow})
        result = _extract_png_metadata(png_data)
        assert "workflow" in result
        assert result["workflow"] == workflow

    def test_returns_empty_for_no_metadata(self):
        png_data = _build_png_with_text_chunks({})
        result = _extract_png_metadata(png_data)
        assert result == {}

    def test_skips_ztxt_with_invalid_compression_method(self):
        """zTXt chunks with compression method != 0 should be ignored."""
        png_signature = b"\x89PNG\r\n\x1a\n"
        ihdr_data = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
        ihdr = _build_chunk(b"IHDR", ihdr_data)
        # Build a zTXt chunk with compression method = 1 (invalid)
        key = b"workflow"
        compressed = zlib.compress(b'{"test": true}')
        chunk_data = key + b"\x00" + b"\x01" + compressed  # method=1
        ztxt = _build_chunk(b"zTXt", chunk_data)
        idat = _build_chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00"))
        iend = _build_chunk(b"IEND", b"")
        png_data = png_signature + ihdr + ztxt + idat + iend
        result = _extract_png_metadata(png_data)
        assert "workflow" not in result

    def test_limits_decompressed_ztxt_size(self):
        """zTXt decompression should respect max_text_bytes limit."""
        # Create a zTXt chunk whose decompressed data exceeds 100 bytes
        large_value = "x" * 200
        png_data = _build_png_with_ztxt_chunks({"big_key": large_value})
        result = _extract_png_metadata(png_data, max_text_bytes=100)
        # The chunk should be silently skipped (decompression exceeds limit)
        assert "big_key" not in result

    def test_returns_empty_for_non_png(self):
        result = _extract_png_metadata(b"not a png file at all")
        assert result == {}

    def test_returns_empty_for_truncated_png(self):
        result = _extract_png_metadata(b"\x89PNG\r\n\x1a\n\x00")
        assert result == {}


class TestGetWorkflowFromImage:
    @respx.mock
    async def test_extracts_workflow_and_prompt(self, components):
        client, audit, limiter, sanitizer = components
        workflow_json = json.dumps({"1": {"class_type": "KSampler", "inputs": {}}})
        prompt_json = json.dumps({"1": {"class_type": "KSampler", "inputs": {}}})
        png_data = _build_png_with_text_chunks({"workflow": workflow_json, "prompt": prompt_json})
        respx.get("http://test:8188/view").mock(
            return_value=httpx.Response(
                200, content=png_data, headers={"content-type": "image/png"}
            )
        )
        mcp_server = FastMCP("test")
        tools = register_file_tools(mcp_server, client, audit, limiter, sanitizer)
        result = await tools["comfyui_get_workflow_from_image"](filename="test.png")
        assert result["workflow"] == {"1": {"class_type": "KSampler", "inputs": {}}}
        assert result["prompt"] == {"1": {"class_type": "KSampler", "inputs": {}}}
        assert "workflow" in result["message"].lower()
        assert "prompt" in result["message"].lower()

    @respx.mock
    async def test_extracts_ztxt_workflow(self, components):
        client, audit, limiter, sanitizer = components
        workflow_json = json.dumps({"1": {"class_type": "SaveImage", "inputs": {}}})
        png_data = _build_png_with_ztxt_chunks({"workflow": workflow_json})
        respx.get("http://test:8188/view").mock(
            return_value=httpx.Response(
                200, content=png_data, headers={"content-type": "image/png"}
            )
        )
        mcp_server = FastMCP("test")
        tools = register_file_tools(mcp_server, client, audit, limiter, sanitizer)
        result = await tools["comfyui_get_workflow_from_image"](filename="test.png")
        assert result["workflow"] == {"1": {"class_type": "SaveImage", "inputs": {}}}

    @respx.mock
    async def test_returns_none_when_no_metadata(self, components):
        client, audit, limiter, sanitizer = components
        png_data = _build_png_with_text_chunks({})
        respx.get("http://test:8188/view").mock(
            return_value=httpx.Response(
                200, content=png_data, headers={"content-type": "image/png"}
            )
        )
        mcp_server = FastMCP("test")
        tools = register_file_tools(mcp_server, client, audit, limiter, sanitizer)
        result = await tools["comfyui_get_workflow_from_image"](filename="test.png")
        assert result["workflow"] is None
        assert result["prompt"] is None
        assert "no workflow metadata" in result["message"].lower()

    @respx.mock
    async def test_rejects_non_png(self, components):
        client, audit, limiter, sanitizer = components
        respx.get("http://test:8188/view").mock(
            return_value=httpx.Response(
                200, content=b"\xff\xd8\xff\xe0JFIF", headers={"content-type": "image/jpeg"}
            )
        )
        mcp_server = FastMCP("test")
        tools = register_file_tools(mcp_server, client, audit, limiter, sanitizer)
        with pytest.raises(ValueError, match="not a PNG"):
            await tools["comfyui_get_workflow_from_image"](filename="photo.png")

    @respx.mock
    async def test_rejects_oversized_download(self, components):
        client, audit, limiter, _sanitizer = components
        # Create a sanitizer with a tiny max size to trigger the guard
        small_sanitizer = PathSanitizer(
            allowed_extensions=[".png", ".jpg", ".jpeg", ".webp", ".json"],
            max_size_mb=0,  # 0 MB = rejects everything
        )
        png_data = _build_png_with_text_chunks({"workflow": '{"1": {}}'})
        respx.get("http://test:8188/view").mock(
            return_value=httpx.Response(
                200, content=png_data, headers={"content-type": "image/png"}
            )
        )
        mcp_server = FastMCP("test")
        tools = register_file_tools(mcp_server, client, audit, limiter, small_sanitizer)
        with pytest.raises(PathValidationError):
            await tools["comfyui_get_workflow_from_image"](filename="test.png")

    async def test_path_traversal_blocked(self, components):
        client, audit, limiter, sanitizer = components
        mcp_server = FastMCP("test")
        tools = register_file_tools(mcp_server, client, audit, limiter, sanitizer)
        with pytest.raises(PathValidationError):
            await tools["comfyui_get_workflow_from_image"](filename="../../../etc/passwd.png")

    @respx.mock
    async def test_handles_malformed_json_in_chunk(self, components):
        client, audit, limiter, sanitizer = components
        png_data = _build_png_with_text_chunks({"workflow": "not valid json{{"})
        respx.get("http://test:8188/view").mock(
            return_value=httpx.Response(
                200, content=png_data, headers={"content-type": "image/png"}
            )
        )
        mcp_server = FastMCP("test")
        tools = register_file_tools(mcp_server, client, audit, limiter, sanitizer)
        result = await tools["comfyui_get_workflow_from_image"](filename="test.png")
        assert result["workflow"] is None
        assert (
            "malformed" in result["message"].lower() or "no workflow" in result["message"].lower()
        )


class TestListOutputs:
    @respx.mock
    async def test_returns_paginated_envelope(self, components):
        client, audit, limiter, sanitizer = components
        respx.get("http://test:8188/history").mock(
            return_value=httpx.Response(
                200,
                json={
                    "aaaaaaaa-1111-2222-3333-444444444444": {
                        "outputs": {
                            "9": {
                                "images": [
                                    {"filename": "image_001.png", "subfolder": ""},
                                    {"filename": "image_002.png", "subfolder": ""},
                                ]
                            }
                        }
                    },
                    "bbbbbbbb-1111-2222-3333-444444444444": {
                        "outputs": {
                            "9": {
                                "images": [
                                    {"filename": "image_003.png", "subfolder": "", "type": "output"}
                                ]
                            }
                        }
                    },
                },
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        result = await tools["comfyui_list_outputs"]()
        assert result["items"] == [
            {"filename": "image_001.png", "subfolder": ""},
            {"filename": "image_002.png", "subfolder": ""},
            {"filename": "image_003.png", "subfolder": ""},
        ]
        assert result["total"] == 3
        assert result["offset"] == 0
        assert result["limit"] == 25
        assert result["has_more"] is False

    @respx.mock
    async def test_deduplicates_filenames(self, components):
        client, audit, limiter, sanitizer = components
        respx.get("http://test:8188/history").mock(
            return_value=httpx.Response(
                200,
                json={
                    "aaa-1": {"outputs": {"9": {"images": [{"filename": "dup.png"}]}}},
                    "aaa-2": {"outputs": {"9": {"images": [{"filename": "dup.png"}]}}},
                },
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        result = await tools["comfyui_list_outputs"]()
        assert result["items"] == [{"filename": "dup.png", "subfolder": ""}]

    @respx.mock
    async def test_empty_history(self, components):
        client, audit, limiter, sanitizer = components
        respx.get("http://test:8188/history").mock(return_value=httpx.Response(200, json={}))
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        result = await tools["comfyui_list_outputs"]()
        assert result["items"] == []
        assert result["total"] == 0
        assert result["has_more"] is False

    @respx.mock
    async def test_handles_malformed_entries(self, components):
        """Entries missing expected keys should be skipped, not crash."""
        client, audit, limiter, sanitizer = components
        respx.get("http://test:8188/history").mock(
            return_value=httpx.Response(
                200,
                json={
                    "entry-1": {"outputs": {"9": {"images": [{"filename": "ok.png"}]}}},
                    "entry-2": {"outputs": {"9": {"not_images": []}}},
                    "entry-3": "not-a-dict",
                    "entry-4": {"outputs": {"9": {"images": [{"no_filename": True}]}}},
                },
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        result = await tools["comfyui_list_outputs"]()
        assert result["items"] == [{"filename": "ok.png", "subfolder": ""}]


class TestUploadMask:
    @respx.mock
    async def test_upload_valid_mask(self, components):
        client, audit, limiter, sanitizer = components
        respx.post("http://test:8188/upload/mask").mock(
            return_value=httpx.Response(
                200, json={"name": "mask.png", "subfolder": "", "type": "input"}
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        mask_b64 = base64.b64encode(b"fake-mask-data").decode()
        result = await tools["comfyui_upload_mask"](
            filename="mask.png", mask_data=mask_b64, original_image="photo.png"
        )
        assert "mask.png" in result

    @respx.mock
    async def test_upload_mask_path_traversal_blocked(self, components):
        client, audit, limiter, sanitizer = components
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        mask_b64 = base64.b64encode(b"data").decode()
        with pytest.raises(ToolError, match="traversal"):
            await tools["comfyui_upload_mask"](
                filename="../../etc/passwd.png",
                mask_data=mask_b64,
                original_image="photo.png",
            )

    @respx.mock
    async def test_upload_mask_bad_extension_blocked(self, components):
        client, audit, limiter, sanitizer = components
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        mask_b64 = base64.b64encode(b"data").decode()
        with pytest.raises(ToolError, match="extension"):
            await tools["comfyui_upload_mask"](
                filename="evil.py", mask_data=mask_b64, original_image="photo.png"
            )

    @respx.mock
    async def test_upload_mask_with_subfolder(self, components):
        client, audit, limiter, sanitizer = components
        respx.post("http://test:8188/upload/mask").mock(
            return_value=httpx.Response(
                200, json={"name": "mask.png", "subfolder": "masks", "type": "input"}
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        mask_b64 = base64.b64encode(b"fake-mask-data").decode()
        result = await tools["comfyui_upload_mask"](
            filename="mask.png",
            mask_data=mask_b64,
            original_image="photo.png",
            subfolder="masks",
        )
        assert "mask.png" in result

    @respx.mock
    async def test_upload_mask_audit_logged(self, components):
        client, audit, limiter, sanitizer = components
        respx.post("http://test:8188/upload/mask").mock(
            return_value=httpx.Response(
                200, json={"name": "m.png", "subfolder": "", "type": "input"}
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        mask_b64 = base64.b64encode(b"data").decode()
        await tools["comfyui_upload_mask"](
            filename="m.png", mask_data=mask_b64, original_image="photo.png"
        )
        content = audit._audit_file.read_text()
        assert "upload_mask" in content


class TestUploadMaskDestination:
    @respx.mock
    async def test_upload_to_output_dir(self, components):
        client, audit, limiter, sanitizer = components
        route = respx.post("http://test:8188/upload/mask").mock(
            return_value=httpx.Response(
                200, json={"name": "mask.png", "subfolder": "", "type": "output"}
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        mask_b64 = base64.b64encode(b"data").decode()
        result = await tools["comfyui_upload_mask"](
            filename="mask.png",
            mask_data=mask_b64,
            original_image="photo.png",
            destination="output",
        )
        body = route.calls.last.request.content
        assert b'name="type"' in body
        assert b"output" in body
        assert "output" in result.lower()

    @respx.mock
    async def test_upload_with_overwrite(self, components):
        client, audit, limiter, sanitizer = components
        route = respx.post("http://test:8188/upload/mask").mock(
            return_value=httpx.Response(
                200, json={"name": "mask.png", "subfolder": "", "type": "input"}
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        mask_b64 = base64.b64encode(b"data").decode()
        await tools["comfyui_upload_mask"](
            filename="mask.png",
            mask_data=mask_b64,
            original_image="photo.png",
            overwrite=True,
        )
        body = route.calls.last.request.content
        assert b'name="overwrite"' in body
        assert b"true" in body

    @respx.mock
    async def test_upload_default_unchanged(self, components):
        # Verify byte-identical default-call behavior: no type or overwrite fields
        client, audit, limiter, sanitizer = components
        route = respx.post("http://test:8188/upload/mask").mock(
            return_value=httpx.Response(
                200, json={"name": "mask.png", "subfolder": "", "type": "input"}
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        mask_b64 = base64.b64encode(b"data").decode()
        await tools["comfyui_upload_mask"](
            filename="mask.png", mask_data=mask_b64, original_image="photo.png"
        )
        body = route.calls.last.request.content
        assert b'name="type"' not in body
        assert b'name="overwrite"' not in body


class TestUploadMedia:
    @respx.mock
    async def test_upload_valid_media_sends_media_content_type(self, components):
        client, audit, limiter, sanitizer = components
        route = respx.post("http://test:8188/upload/image").mock(
            return_value=httpx.Response(
                200, json={"name": "clip.mp4", "subfolder": "", "type": "input"}
            )
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        media_b64 = base64.b64encode(b"fake-mp4-data").decode()

        result = await tools["comfyui_upload_media"](filename="clip.mp4", media_data=media_b64)

        assert "clip.mp4" in result
        body = route.calls.last.request.content
        assert b"video/mp4" in body

    async def test_upload_image_extension_rejected_by_media_tool(self, components):
        client, audit, limiter, sanitizer = components
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        with pytest.raises(ToolError, match="media extension"):
            await tools["comfyui_upload_media"](
                filename="still.png", media_data=base64.b64encode(b"x").decode()
            )

    async def test_upload_executable_rejected_by_media_tool(self, components):
        client, audit, limiter, sanitizer = components
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        with pytest.raises(ToolError, match="media extension"):
            await tools["comfyui_upload_media"](
                filename="payload.exe", media_data=base64.b64encode(b"x").decode()
            )

    async def test_upload_media_path_traversal_blocked(self, components):
        client, audit, limiter, sanitizer = components
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        with pytest.raises(ToolError, match="traversal"):
            await tools["comfyui_upload_media"](
                filename="../../clip.mp4", media_data=base64.b64encode(b"x").decode()
            )

    @respx.mock
    async def test_upload_media_over_server_limit_rejected_locally(self, components):
        client, audit, limiter, sanitizer = components
        respx.get("http://test:8188/features").mock(
            return_value=httpx.Response(200, json={"max_upload_size": 10})
        )
        upload_route = respx.post("http://test:8188/upload/image").mock(
            return_value=httpx.Response(200, json={"name": "big.mp4"})
        )
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        with pytest.raises(ToolError, match="max_upload_size"):
            await tools["comfyui_upload_media"](
                filename="big.mp4", media_data=base64.b64encode(b"x" * 50).decode()
            )
        assert not upload_route.calls

    @respx.mock
    async def test_upload_media_without_media_allowlist_rejected(self, tmp_path):
        client = ComfyUIClient(base_url="http://test:8188")
        audit = AuditLogger(audit_file=tmp_path / "audit.log")
        limiter = RateLimiter(max_per_minute=60)
        sanitizer = PathSanitizer(allowed_extensions=[".png"], max_size_mb=50)
        mcp = FastMCP("test")
        tools = register_file_tools(mcp, client, audit, limiter, sanitizer)
        with pytest.raises(ToolError, match="media extension"):
            await tools["comfyui_upload_media"](
                filename="clip.mp4", media_data=base64.b64encode(b"x").decode()
            )


class TestUploadErrorsReachTheClient:
    """Issue #307: the server masks non-ToolError exceptions, so the upload tools turn
    failures the caller can fix into ToolError messages we write."""

    @pytest.fixture
    def tools(self, components):
        client, audit, limiter, sanitizer = components
        return register_file_tools(FastMCP("test"), client, audit, limiter, sanitizer)

    async def test_bad_filename_is_a_tool_error(self, tools):
        with pytest.raises(ToolError, match="traversal"):
            await tools["comfyui_upload_image"](
                filename="../../etc/passwd.png", image_data=base64.b64encode(b"x").decode()
            )

    async def test_bad_media_extension_is_a_tool_error(self, tools):
        with pytest.raises(ToolError, match="media extension"):
            await tools["comfyui_upload_media"](
                filename="clip.exe", media_data=base64.b64encode(b"x").decode()
            )

    async def test_invalid_base64_is_a_tool_error(self, tools):
        with pytest.raises(ToolError, match="isn't valid base64"):
            await tools["comfyui_upload_media"](filename="clip.mp4", media_data="not base64!")

    @respx.mock
    async def test_over_server_limit_is_a_tool_error(self, tools):
        respx.get("http://test:8188/features").mock(
            return_value=httpx.Response(200, json={"max_upload_size": 10})
        )
        with pytest.raises(ToolError, match="max_upload_size"):
            await tools["comfyui_upload_image"](
                filename="big.png", image_data=base64.b64encode(b"x" * 50).decode()
            )

    @respx.mock
    async def test_comfyui_refusal_gives_the_status_only(self, tools):
        respx.get("http://test:8188/features").mock(return_value=httpx.Response(200, json={}))
        respx.post("http://test:8188/upload/image").mock(
            return_value=httpx.Response(400, text="internal path /srv/comfy/input leaked")
        )
        with pytest.raises(ToolError, match=r"ComfyUI refused the upload \(HTTP 400\)") as exc:
            await tools["comfyui_upload_media"](
                filename="clip.mp4", media_data=base64.b64encode(b"x").decode()
            )
        assert "/srv/comfy" not in str(exc.value)  # the response body stays out

    @respx.mock
    async def test_unreachable_comfyui_is_a_tool_error(self, tools):
        respx.get("http://test:8188/features").mock(return_value=httpx.Response(200, json={}))
        respx.post("http://test:8188/upload/image").mock(side_effect=httpx.ConnectError("refused"))
        with pytest.raises(ToolError, match="Couldn't reach ComfyUI"):
            await tools["comfyui_upload_image"](
                filename="a.png", image_data=base64.b64encode(b"x").decode()
            )

    @respx.mock
    async def test_mask_refusal_is_a_tool_error(self, tools):
        respx.post("http://test:8188/upload/mask").mock(return_value=httpx.Response(404))
        with pytest.raises(ToolError, match=r"HTTP 404"):
            await tools["comfyui_upload_mask"](
                filename="m.png",
                mask_data=base64.b64encode(b"x").decode(),
                original_image="a.png",
            )

    async def test_unexpected_errors_stay_masked(self, tools, monkeypatch, components):
        client = components[0]

        async def boom(*a, **k):
            raise RuntimeError("internal detail")

        monkeypatch.setattr(client, "get_features", boom)
        monkeypatch.setattr(client, "upload_image", boom)
        with pytest.raises(RuntimeError):  # not converted: mask_error_details hides it
            await tools["comfyui_upload_image"](
                filename="a.png", image_data=base64.b64encode(b"x").decode()
            )
