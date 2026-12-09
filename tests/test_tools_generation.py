"""Tests for generation and workflow execution MCP tools."""

import json
import unittest.mock

import httpx
import pytest
import respx
from fastmcp import FastMCP

from comfyui_mcp.audit import AuditLogger
from comfyui_mcp.client import ComfyUIClient
from comfyui_mcp.progress import ProgressState, WebSocketProgress
from comfyui_mcp.security.inspector import WorkflowBlockedError, WorkflowInspector
from comfyui_mcp.security.model_checker import ModelChecker
from comfyui_mcp.security.rate_limit import RateLimiter
from comfyui_mcp.security.sanitizer import PathSanitizer, PathValidationError
from comfyui_mcp.tools.generation import (
    _format_summary,
    register_generation_tools,
)
from comfyui_mcp.workflow.validation import analyze_workflow as _analyze_workflow
from tests.test_workflow_slots import ui_workflow


@pytest.fixture
def components(tmp_path):
    client = ComfyUIClient(base_url="http://test:8188")
    audit = AuditLogger(audit_file=tmp_path / "audit.log")
    limiter = RateLimiter(max_per_minute=60)
    inspector = WorkflowInspector(
        mode="audit",
        dangerous_nodes=["EvalNode"],
        allowed_nodes=[],
    )
    sanitizer = PathSanitizer(allowed_extensions=[".png", ".jpg", ".webp", ".pth", ".safetensors"])
    return client, audit, limiter, inspector, sanitizer


@pytest.fixture
def enforce_components(tmp_path):
    client = ComfyUIClient(base_url="http://test:8188")
    audit = AuditLogger(audit_file=tmp_path / "audit.log")
    limiter = RateLimiter(max_per_minute=60)
    inspector = WorkflowInspector(
        mode="enforce",
        dangerous_nodes=["EvalNode"],
        allowed_nodes=[
            "KSampler",
            "CLIPTextEncode",
            "VAEDecode",
            "SaveImage",
            "CheckpointLoaderSimple",
            "EmptyLatentImage",
        ],
    )
    sanitizer = PathSanitizer(allowed_extensions=[".png", ".jpg", ".webp", ".pth", ".safetensors"])
    return client, audit, limiter, inspector, sanitizer


@pytest.fixture
def progress_components(tmp_path, monkeypatch):
    """Components with progress tracking enabled."""
    client = ComfyUIClient(base_url="http://test:8188")
    audit = AuditLogger(audit_file=tmp_path / "audit.log")
    limiter = RateLimiter(max_per_minute=60)
    inspector = WorkflowInspector(
        mode="audit",
        dangerous_nodes=["EvalNode"],
        allowed_nodes=[],
    )
    sanitizer = PathSanitizer(allowed_extensions=[".png", ".jpg", ".webp", ".pth", ".safetensors"])
    progress = WebSocketProgress(client, timeout=10.0)
    return client, audit, limiter, inspector, sanitizer, progress, monkeypatch


class TestRunWorkflow:
    @respx.mock
    async def test_submits_workflow(self, components):
        client, audit, limiter, inspector, sanitizer = components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(
                200, json={"prompt_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"}
            )
        )
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        workflow = {"1": {"class_type": "KSampler", "inputs": {}}}
        result = await tools["comfyui_run_workflow"](workflow=json.dumps(workflow))
        assert result["status"] == "submitted"
        assert result["prompt_id"] == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

    @respx.mock
    async def test_accepts_ui_export_and_converts_to_api(self, components):
        client, audit, limiter, inspector, sanitizer = components
        respx.get("http://test:8188/object_info").mock(return_value=httpx.Response(200, json={}))
        route = respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(
                200, json={"prompt_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"}
            )
        )
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )

        result = await tools["comfyui_run_workflow"](workflow=json.dumps(ui_workflow()))

        assert result["status"] == "submitted"
        body = json.loads(route.calls.last.request.content)
        assert body["prompt"]["3"]["class_type"] == "KSampler"
        assert body["prompt"]["3"]["inputs"]["seed"] == 42
        assert body["prompt"]["6"]["inputs"]["clip"] == ["4", 1]

    @respx.mock
    async def test_partial_execution_targets_reach_body(self, components):
        """#112: run_workflow(partial_execution_targets=[...]) lands in the
        /prompt body."""
        client, audit, limiter, inspector, sanitizer = components
        route = respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(
                200, json={"prompt_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"}
            )
        )
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        workflow = {"1": {"class_type": "KSampler", "inputs": {}}}
        result = await tools["comfyui_run_workflow"](
            workflow=json.dumps(workflow), partial_execution_targets=["1"]
        )
        assert result["status"] == "submitted"
        import json as _json

        body = _json.loads(route.calls.last.request.content)
        assert body["partial_execution_targets"] == ["1"]

    async def test_partial_execution_targets_unknown_node_rejected(self, components):
        """#112: node IDs not in the workflow are rejected locally."""
        client, audit, limiter, inspector, sanitizer = components
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        workflow = {"1": {"class_type": "KSampler", "inputs": {}}}
        with pytest.raises(ValueError, match="unknown node IDs"):
            await tools["comfyui_run_workflow"](
                workflow=json.dumps(workflow), partial_execution_targets=["99"]
            )

    @respx.mock
    async def test_audit_mode_logs_dangerous_nodes(self, components):
        client, audit, limiter, inspector, sanitizer = components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(
                200, json={"prompt_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"}
            )
        )
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        workflow = {"1": {"class_type": "EvalNode", "inputs": {}}}
        result = await tools["comfyui_run_workflow"](workflow=json.dumps(workflow))
        assert result["status"] == "submitted"
        assert result["prompt_id"] == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        # Inspector warning about EvalNode is now in result["warnings"]:
        assert any("EvalNode" in w for w in result.get("warnings", []))

    async def test_enforce_mode_blocks_unapproved(self, enforce_components):
        client, audit, limiter, inspector, sanitizer = enforce_components
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        workflow = {"1": {"class_type": "MaliciousNode", "inputs": {}}}
        with pytest.raises(WorkflowBlockedError):
            await tools["comfyui_run_workflow"](workflow=json.dumps(workflow))

    @respx.mock
    async def test_missing_prompt_id_raises(self, components):
        """Upstream /prompt response without a prompt_id is a real failure, not
        something we silently paper over with a fabricated 'unknown' id."""
        client, audit, limiter, inspector, sanitizer = components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"node_errors": {"1": "bad"}})
        )
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        workflow = {"1": {"class_type": "KSampler", "inputs": {}}}
        with pytest.raises(RuntimeError, match="did not include a prompt_id"):
            await tools["comfyui_run_workflow"](workflow=json.dumps(workflow))

    @respx.mock
    async def test_empty_prompt_id_raises(self, components):
        """An empty-string prompt_id is also a failure."""
        client, audit, limiter, inspector, sanitizer = components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": ""})
        )
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        workflow = {"1": {"class_type": "KSampler", "inputs": {}}}
        with pytest.raises(RuntimeError, match="did not include a prompt_id"):
            await tools["comfyui_run_workflow"](workflow=json.dumps(workflow))

    @respx.mock
    async def test_wait_true_without_progress_raises(self, components):
        """wait=True with no progress tracker configured is a contract bug —
        we'd silently return a submitted envelope and the wait would be a lie."""
        client, audit, limiter, inspector, sanitizer = components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(
                200, json={"prompt_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"}
            )
        )
        mcp = FastMCP("test")
        # Note: progress is intentionally omitted.
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        workflow = {"1": {"class_type": "KSampler", "inputs": {}}}
        with pytest.raises(RuntimeError, match="Progress tracking is not configured"):
            await tools["comfyui_run_workflow"](workflow=json.dumps(workflow), wait=True)

    @respx.mock
    async def test_run_workflow_stream_returns_events(self, progress_components):
        client, audit, limiter, inspector, sanitizer, progress, monkeypatch = progress_components
        route = respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(
                200, json={"prompt_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"}
            )
        )
        expected_client_id = "stream-client-1"
        monkeypatch.setattr(progress, "new_client_id", lambda: expected_client_id)

        async def fake_wait_with_events(prompt_id: str, *, client_id: str | None = None):
            assert client_id == expected_client_id
            state = ProgressState(
                prompt_id=prompt_id,
                status="completed",
                step=20,
                total_steps=20,
                outputs=[{"node_id": "9", "filename": "out.png", "subfolder": "output"}],
                elapsed_seconds=1.23,
            )
            events = [
                {"type": "progress", "data": {"value": 20, "max": 20}},
                {"type": "execution_success", "data": {"prompt_id": prompt_id}},
            ]
            return state, events

        monkeypatch.setattr(progress, "wait_for_completion_with_events", fake_wait_with_events)

        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp,
            client,
            audit,
            limiter,
            inspector,
            progress=progress,
            sanitizer=sanitizer,
        )

        workflow = {"1": {"class_type": "KSampler", "inputs": {}}}
        result = await tools["comfyui_run_workflow_stream"](workflow=json.dumps(workflow))
        parsed = result  # already a dict — no json.loads needed
        assert parsed["status"] == "completed"
        assert parsed["prompt_id"] == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        assert parsed["events"][0]["type"] == "progress"
        assert parsed["outputs"][0]["filename"] == "out.png"
        req = json.loads(route.calls[0].request.content)
        assert req["client_id"] == expected_client_id


class TestGenerateImage:
    @respx.mock
    async def test_generate_image_submits_default_workflow(self, components):
        client, audit, limiter, inspector, sanitizer = components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "img-001"})
        )
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        result = await tools["comfyui_generate_image"](prompt="a beautiful sunset over mountains")
        assert result["status"] == "submitted"
        assert result["prompt_id"] == "img-001"

    async def test_rejects_invalid_width(self, components):
        client, audit, limiter, inspector, sanitizer = components
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        with pytest.raises(ValueError, match="width"):
            await tools["comfyui_generate_image"](prompt="test", width=10)

    async def test_rejects_invalid_height(self, components):
        client, audit, limiter, inspector, sanitizer = components
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        with pytest.raises(ValueError, match="height"):
            await tools["comfyui_generate_image"](prompt="test", height=5000)

    async def test_rejects_invalid_steps(self, components):
        client, audit, limiter, inspector, sanitizer = components
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        with pytest.raises(ValueError, match="steps"):
            await tools["comfyui_generate_image"](prompt="test", steps=0)

    async def test_rejects_invalid_cfg(self, components):
        client, audit, limiter, inspector, sanitizer = components
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        with pytest.raises(ValueError, match="cfg"):
            await tools["comfyui_generate_image"](prompt="test", cfg=0.5)


class TestAnalyzeWorkflow:
    def test_analyzes_default_txt2img(self):
        workflow = {
            "3": {
                "class_type": "KSampler",
                "inputs": {
                    "seed": 0,
                    "steps": 20,
                    "cfg": 7.0,
                    "sampler_name": "euler",
                    "scheduler": "normal",
                    "denoise": 1.0,
                    "model": ["4", 0],
                    "positive": ["6", 0],
                    "negative": ["7", 0],
                    "latent_image": ["5", 0],
                },
            },
            "4": {
                "class_type": "CheckpointLoaderSimple",
                "inputs": {"ckpt_name": "v1-5-pruned-emaonly.safetensors"},
            },
            "5": {
                "class_type": "EmptyLatentImage",
                "inputs": {"width": 512, "height": 512, "batch_size": 1},
            },
            "6": {
                "class_type": "CLIPTextEncode",
                "inputs": {"text": "a cat", "clip": ["4", 1]},
            },
            "7": {
                "class_type": "CLIPTextEncode",
                "inputs": {"text": "bad quality", "clip": ["4", 1]},
            },
            "8": {
                "class_type": "VAEDecode",
                "inputs": {"samples": ["3", 0], "vae": ["4", 2]},
            },
            "9": {
                "class_type": "SaveImage",
                "inputs": {"filename_prefix": "comfyui-mcp", "images": ["8", 0]},
            },
        }
        result = _analyze_workflow(workflow, object_info=None)

        assert result["node_count"] == 7
        assert "CheckpointLoaderSimple" in result["class_types"]
        assert {"name": "v1-5-pruned-emaonly.safetensors", "type": "checkpoints"} in result[
            "models"
        ]
        assert result["parameters"]["steps"] == 20
        assert result["parameters"]["cfg"] == 7.0
        assert result["parameters"]["sampler"] == "euler"
        assert result["parameters"]["width"] == 512
        assert result["parameters"]["height"] == 512
        # Flow should be topologically sorted
        flow = [n["class_type"] for n in result["flow"]]
        assert flow.index("CheckpointLoaderSimple") < flow.index("KSampler")
        assert flow.index("KSampler") < flow.index("VAEDecode")
        assert flow.index("VAEDecode") < flow.index("SaveImage")
        # Prompt/negative node detection
        assert result["prompt_nodes"] == ["6"]
        assert result["negative_nodes"] == ["7"]

    def test_extracts_multiple_models(self):
        workflow = {
            "1": {
                "class_type": "CheckpointLoaderSimple",
                "inputs": {"ckpt_name": "dreamshaper_v8.safetensors"},
            },
            "2": {
                "class_type": "LoraLoader",
                "inputs": {
                    "lora_name": "add-detail.safetensors",
                    "model": ["1", 0],
                    "clip": ["1", 1],
                },
            },
        }
        result = _analyze_workflow(workflow, object_info=None)
        names = [m["name"] for m in result["models"]]
        assert "dreamshaper_v8.safetensors" in names
        assert "add-detail.safetensors" in names

    def test_uses_display_names_from_object_info(self):
        workflow = {
            "1": {
                "class_type": "CheckpointLoaderSimple",
                "inputs": {"ckpt_name": "model.safetensors"},
            },
        }
        object_info = {
            "CheckpointLoaderSimple": {
                "display_name": "Load Checkpoint",
            },
        }
        result = _analyze_workflow(workflow, object_info=object_info)
        assert result["flow"][0]["display_name"] == "Load Checkpoint"

    def test_falls_back_when_display_name_is_explicit_none(self):
        # Live ComfyUI servers occasionally return {"display_name": None}
        # for nodes (observed on SaveAnimatedWEBP). The analyzer must
        # fall back to class_type rather than propagate None, otherwise
        # downstream ' -> '.join(flow_parts) crashes with
        # "sequence item N: expected str instance, NoneType found".
        workflow = {
            "1": {
                "class_type": "SaveAnimatedWEBP",
                "inputs": {"filename_prefix": "anim"},
            },
        }
        object_info = {"SaveAnimatedWEBP": {"display_name": None}}
        result = _analyze_workflow(workflow, object_info=object_info)
        assert result["flow"][0]["display_name"] == "SaveAnimatedWEBP"

    def test_falls_back_when_display_name_is_empty_string(self):
        workflow = {
            "1": {
                "class_type": "CustomNode",
                "inputs": {},
            },
        }
        object_info = {"CustomNode": {"display_name": ""}}
        result = _analyze_workflow(workflow, object_info=object_info)
        assert result["flow"][0]["display_name"] == "CustomNode"

    def test_handles_empty_workflow(self):
        result = _analyze_workflow({}, object_info=None)
        assert result["node_count"] == 0
        assert result["flow"] == []
        assert result["models"] == []

    def test_detects_pipeline_type_txt2img(self):
        workflow = {
            "1": {
                "class_type": "EmptyLatentImage",
                "inputs": {"width": 512, "height": 512},
            },
            "2": {"class_type": "KSampler", "inputs": {"latent_image": ["1", 0]}},
            "3": {"class_type": "SaveImage", "inputs": {"images": ["2", 0]}},
        }
        result = _analyze_workflow(workflow, object_info=None)
        assert result["pipeline"] == "txt2img"

    def test_detects_pipeline_type_img2img(self):
        workflow = {
            "1": {"class_type": "LoadImage", "inputs": {"image": "input.png"}},
            "2": {"class_type": "KSampler", "inputs": {"latent_image": ["1", 0]}},
            "3": {"class_type": "SaveImage", "inputs": {"images": ["2", 0]}},
        }
        result = _analyze_workflow(workflow, object_info=None)
        assert result["pipeline"] == "img2img"


class TestFormatSummary:
    def test_formats_txt2img_summary(self):
        analysis = {
            "node_count": 7,
            "class_types": [
                "CheckpointLoaderSimple",
                "EmptyLatentImage",
                "CLIPTextEncode",
                "CLIPTextEncode",
                "KSampler",
                "VAEDecode",
                "SaveImage",
            ],
            "flow": [
                {
                    "node_id": "4",
                    "class_type": "CheckpointLoaderSimple",
                    "display_name": "CheckpointLoaderSimple",
                    "inputs": {},
                },
                {
                    "node_id": "5",
                    "class_type": "EmptyLatentImage",
                    "display_name": "EmptyLatentImage",
                    "inputs": {"width": 512, "height": 512},
                },
                {
                    "node_id": "6",
                    "class_type": "CLIPTextEncode",
                    "display_name": "CLIPTextEncode",
                    "inputs": {},
                },
                {
                    "node_id": "7",
                    "class_type": "CLIPTextEncode",
                    "display_name": "CLIPTextEncode",
                    "inputs": {},
                },
                {
                    "node_id": "3",
                    "class_type": "KSampler",
                    "display_name": "KSampler",
                    "inputs": {"steps": 20, "cfg": 7.0},
                },
                {
                    "node_id": "8",
                    "class_type": "VAEDecode",
                    "display_name": "VAEDecode",
                    "inputs": {},
                },
                {
                    "node_id": "9",
                    "class_type": "SaveImage",
                    "display_name": "SaveImage",
                    "inputs": {},
                },
            ],
            "models": [{"name": "v1-5-pruned-emaonly.safetensors", "type": "checkpoints"}],
            "parameters": {
                "steps": 20,
                "cfg": 7.0,
                "sampler": "euler",
                "scheduler": "normal",
                "denoise": 1.0,
                "width": 512,
                "height": 512,
            },
            "pipeline": "txt2img",
            "prompt_nodes": ["6"],
            "negative_nodes": ["7"],
        }
        result = _format_summary(analysis)
        assert "Workflow: 7 nodes" in result
        assert "Pipeline: txt2img" in result
        assert "v1-5-pruned-emaonly.safetensors (checkpoints)" in result
        assert "steps=20" in result
        assert "Prompt: node 6" in result
        assert "Negative: node 7" in result
        # Flow uses -> separator
        assert " -> " in result

    def test_formats_empty_workflow(self):
        analysis = {
            "node_count": 0,
            "class_types": [],
            "flow": [],
            "models": [],
            "parameters": {},
            "pipeline": "unknown",
            "prompt_nodes": [],
            "negative_nodes": [],
        }
        result = _format_summary(analysis)
        assert "Workflow: 0 nodes" in result

    def test_uses_display_names_in_flow(self):
        analysis = {
            "node_count": 1,
            "class_types": ["CheckpointLoaderSimple"],
            "flow": [
                {
                    "node_id": "1",
                    "class_type": "CheckpointLoaderSimple",
                    "display_name": "Load Checkpoint",
                    "inputs": {},
                },
            ],
            "models": [],
            "parameters": {},
            "pipeline": "unknown",
            "prompt_nodes": [],
            "negative_nodes": [],
        }
        result = _format_summary(analysis)
        assert "Load Checkpoint" in result

    def test_omits_prompt_line_when_no_prompt_nodes(self):
        analysis = {
            "node_count": 1,
            "class_types": ["SaveImage"],
            "flow": [
                {
                    "node_id": "1",
                    "class_type": "SaveImage",
                    "display_name": "SaveImage",
                    "inputs": {},
                }
            ],
            "models": [],
            "parameters": {},
            "pipeline": "unknown",
            "prompt_nodes": [],
            "negative_nodes": [],
        }
        result = _format_summary(analysis)
        assert "Prompt:" not in result
        assert "Negative:" not in result

    def test_omits_parameters_line_when_no_params(self):
        analysis = {
            "node_count": 1,
            "class_types": ["SaveImage"],
            "flow": [
                {
                    "node_id": "1",
                    "class_type": "SaveImage",
                    "display_name": "SaveImage",
                    "inputs": {},
                }
            ],
            "models": [],
            "parameters": {},
            "pipeline": "unknown",
            "prompt_nodes": [],
            "negative_nodes": [],
        }
        result = _format_summary(analysis)
        assert "Parameters:" not in result


class TestSummarizeWorkflow:
    @respx.mock
    async def test_summarizes_txt2img_workflow(self, components):
        client, audit, limiter, inspector, sanitizer = components
        read_limiter = RateLimiter(max_per_minute=60)
        respx.get("http://test:8188/object_info").mock(
            return_value=httpx.Response(
                200,
                json={
                    "KSampler": {"display_name": "KSampler"},
                    "CheckpointLoaderSimple": {"display_name": "Load Checkpoint"},
                },
            )
        )
        mcp_server = FastMCP("test")
        tools = register_generation_tools(
            mcp_server,
            client,
            audit,
            limiter,
            inspector,
            read_limiter=read_limiter,
            sanitizer=sanitizer,
        )
        workflow = {
            "4": {
                "class_type": "CheckpointLoaderSimple",
                "inputs": {"ckpt_name": "model.safetensors"},
            },
            "5": {
                "class_type": "EmptyLatentImage",
                "inputs": {"width": 512, "height": 512, "batch_size": 1},
            },
            "3": {
                "class_type": "KSampler",
                "inputs": {
                    "steps": 20,
                    "cfg": 7.0,
                    "sampler_name": "euler",
                    "scheduler": "normal",
                    "denoise": 1.0,
                    "model": ["4", 0],
                    "positive": ["6", 0],
                    "negative": ["7", 0],
                    "latent_image": ["5", 0],
                },
            },
            "6": {
                "class_type": "CLIPTextEncode",
                "inputs": {"text": "a cat", "clip": ["4", 1]},
            },
            "7": {
                "class_type": "CLIPTextEncode",
                "inputs": {"text": "bad", "clip": ["4", 1]},
            },
            "8": {
                "class_type": "VAEDecode",
                "inputs": {"samples": ["3", 0], "vae": ["4", 2]},
            },
            "9": {
                "class_type": "SaveImage",
                "inputs": {"filename_prefix": "test", "images": ["8", 0]},
            },
        }
        result = await tools["comfyui_summarize_workflow"](workflow=json.dumps(workflow))
        assert "7 nodes" in result
        assert "txt2img" in result
        assert "model.safetensors" in result
        assert "Load Checkpoint" in result
        # Verify audit log was written
        audit_lines = audit._audit_file.read_text().strip().split("\n")
        audit_entries = [json.loads(line) for line in audit_lines]
        summary_entries = [e for e in audit_entries if e["tool"] == "summarize_workflow"]
        assert len(summary_entries) == 1
        assert summary_entries[0]["action"] == "summarized"

    @respx.mock
    async def test_fallback_when_object_info_fails(self, components):
        client, audit, limiter, inspector, sanitizer = components
        read_limiter = RateLimiter(max_per_minute=60)
        respx.get("http://test:8188/object_info").mock(side_effect=httpx.ConnectError("offline"))
        mcp_server = FastMCP("test")
        tools = register_generation_tools(
            mcp_server,
            client,
            audit,
            limiter,
            inspector,
            read_limiter=read_limiter,
            sanitizer=sanitizer,
        )
        workflow = {
            "1": {
                "class_type": "CheckpointLoaderSimple",
                "inputs": {"ckpt_name": "model.safetensors"},
            },
        }
        result = await tools["comfyui_summarize_workflow"](workflow=json.dumps(workflow))
        assert "1 node" in result
        assert "CheckpointLoaderSimple" in result

    async def test_rejects_non_object_workflow(self, components):
        client, audit, limiter, inspector, sanitizer = components
        read_limiter = RateLimiter(max_per_minute=60)
        mcp_server = FastMCP("test")
        tools = register_generation_tools(
            mcp_server,
            client,
            audit,
            limiter,
            inspector,
            read_limiter=read_limiter,
            sanitizer=sanitizer,
        )
        with pytest.raises(ValueError, match="JSON object"):
            await tools["comfyui_summarize_workflow"](workflow="[1, 2, 3]")
        with pytest.raises(ValueError, match="JSON object"):
            await tools["comfyui_summarize_workflow"](workflow='"just a string"')

    @respx.mock
    async def test_handles_non_dict_inputs(self, components):
        client, audit, limiter, inspector, sanitizer = components
        read_limiter = RateLimiter(max_per_minute=60)
        respx.get("http://test:8188/object_info").mock(return_value=httpx.Response(200, json={}))
        mcp_server = FastMCP("test")
        tools = register_generation_tools(
            mcp_server,
            client,
            audit,
            limiter,
            inspector,
            read_limiter=read_limiter,
            sanitizer=sanitizer,
        )
        workflow = {
            "1": {
                "class_type": "KSampler",
                "inputs": [1, 2, 3],
            },
        }
        result = await tools["comfyui_summarize_workflow"](workflow=json.dumps(workflow))
        assert "1 node" in result

    async def test_rejects_invalid_json(self, components):
        client, audit, limiter, inspector, sanitizer = components
        read_limiter = RateLimiter(max_per_minute=60)
        mcp_server = FastMCP("test")
        tools = register_generation_tools(
            mcp_server,
            client,
            audit,
            limiter,
            inspector,
            read_limiter=read_limiter,
            sanitizer=sanitizer,
        )
        with pytest.raises(ValueError, match="Invalid JSON"):
            await tools["comfyui_summarize_workflow"](workflow="not json")

    @respx.mock
    async def test_mermaid_escapes_html_characters(self, components):
        """Mermaid labels must HTML-escape <, >, &, and " from workflow values."""
        client, audit, limiter, inspector, sanitizer = components
        read_limiter = RateLimiter(max_per_minute=60)
        respx.get("http://test:8188/object_info").mock(return_value=httpx.Response(200, json={}))
        mcp_server = FastMCP("test")
        tools = register_generation_tools(
            mcp_server,
            client,
            audit,
            limiter,
            inspector,
            read_limiter=read_limiter,
            sanitizer=sanitizer,
        )
        workflow = {
            "4": {
                "class_type": "CheckpointLoaderSimple",
                "inputs": {"ckpt_name": '<script>alert("xss")</script>&model.safetensors'},
            },
        }
        result = await tools["comfyui_summarize_workflow"](
            workflow=json.dumps(workflow),
            output_format="mermaid",
        )
        assert "<script>" not in result
        assert "&lt;script&gt;" in result
        assert "&amp;" in result
        assert "&#34;" in result

    @respx.mock
    async def test_supports_mermaid_output(self, components):
        client, audit, limiter, inspector, sanitizer = components
        read_limiter = RateLimiter(max_per_minute=60)
        respx.get("http://test:8188/object_info").mock(return_value=httpx.Response(200, json={}))
        mcp_server = FastMCP("test")
        tools = register_generation_tools(
            mcp_server,
            client,
            audit,
            limiter,
            inspector,
            read_limiter=read_limiter,
            sanitizer=sanitizer,
        )
        workflow = {
            "4": {
                "class_type": "CheckpointLoaderSimple",
                "inputs": {"ckpt_name": "model.safetensors"},
            },
            "5": {
                "class_type": "EmptyLatentImage",
                "inputs": {"width": 512, "height": 512, "batch_size": 1},
            },
            "3": {
                "class_type": "KSampler",
                "inputs": {
                    "steps": 20,
                    "cfg": 7.0,
                    "model": ["4", 0],
                    "latent_image": ["5", 0],
                },
            },
            "8": {
                "class_type": "VAEDecode",
                "inputs": {"samples": ["3", 0], "vae": ["4", 2]},
            },
            "9": {
                "class_type": "SaveImage",
                "inputs": {"filename_prefix": "test", "images": ["8", 0]},
            },
        }

        result = await tools["comfyui_summarize_workflow"](
            workflow=json.dumps(workflow),
            output_format="mermaid",
        )

        assert "flowchart LR" in result
        assert "-->|MODEL|" in result
        assert "-->|LATENT|" in result
        assert "classDef loader" in result
        assert "classDef sampler" in result
        assert "classDef output" in result

    async def test_rejects_invalid_format(self, components):
        client, audit, limiter, inspector, sanitizer = components
        read_limiter = RateLimiter(max_per_minute=60)
        mcp_server = FastMCP("test")
        tools = register_generation_tools(
            mcp_server,
            client,
            audit,
            limiter,
            inspector,
            read_limiter=read_limiter,
            sanitizer=sanitizer,
        )

        with pytest.raises(ValueError, match='output_format must be either "text" or "mermaid"'):
            await tools["comfyui_summarize_workflow"](workflow="{}", output_format="yaml")

    @respx.mock
    async def test_summarize_survives_unreachable_named_target(self, tmp_path):
        client = ComfyUIClient(base_url="http://test:8188", max_retries=1, target_name="default")
        audit = AuditLogger(audit_file=tmp_path / "audit.log")
        limiter = RateLimiter(max_per_minute=60)
        inspector = WorkflowInspector(mode="audit", dangerous_nodes=[], allowed_nodes=[])
        sanitizer = PathSanitizer(allowed_extensions=[".png", ".safetensors"])
        respx.get("http://test:8188/object_info").mock(
            side_effect=httpx.ConnectError("connection refused")
        )
        mcp_server = FastMCP("test")
        tools = register_generation_tools(
            mcp_server,
            client,
            audit,
            limiter,
            inspector,
            read_limiter=RateLimiter(max_per_minute=60),
            sanitizer=sanitizer,
        )

        workflow = {"1": {"class_type": "KSampler", "inputs": {"cfg": 7.0}}}
        result = await tools["comfyui_summarize_workflow"](workflow=json.dumps(workflow))

        assert "1 node" in result


class TestGenerateImageWait:
    @respx.mock
    async def test_wait_true_returns_structured_result(self, progress_components):
        client, audit, limiter, inspector, sanitizer, progress, monkeypatch = progress_components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "img-wait-1"})
        )

        from comfyui_mcp.progress import ProgressState

        async def fake_wait(prompt_id: str, *, client_id: str | None = None):
            return ProgressState(
                prompt_id=prompt_id,
                status="completed",
                elapsed_seconds=12.3,
                outputs=[{"node_id": "9", "filename": "cat.png", "subfolder": "output"}],
            )

        monkeypatch.setattr(progress, "wait_for_completion", fake_wait)

        mcp_server = FastMCP("test")
        tools = register_generation_tools(
            mcp_server,
            client,
            audit,
            limiter,
            inspector,
            progress=progress,
            sanitizer=sanitizer,
        )
        result = await tools["comfyui_generate_image"](prompt="a cat", wait=True)
        # result is already a dict — no json.loads needed.
        assert result["prompt_id"] == "img-wait-1"
        assert result["status"] == "completed"
        assert len(result["outputs"]) == 1

    @respx.mock
    async def test_wait_false_returns_submitted_envelope(self, progress_components):
        client, audit, limiter, inspector, sanitizer, progress, _ = progress_components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "img-nowait"})
        )
        mcp_server = FastMCP("test")
        tools = register_generation_tools(
            mcp_server,
            client,
            audit,
            limiter,
            inspector,
            progress=progress,
            sanitizer=sanitizer,
        )
        result = await tools["comfyui_generate_image"](prompt="a dog", wait=False)
        assert result["status"] == "submitted"
        assert result["prompt_id"] == "img-nowait"


class TestRunWorkflowWait:
    @respx.mock
    async def test_wait_true_returns_structured_result(self, progress_components):
        client, audit, limiter, inspector, sanitizer, progress, monkeypatch = progress_components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "wait-123"})
        )

        from comfyui_mcp.progress import ProgressState

        async def fake_wait(prompt_id: str, *, client_id: str | None = None):
            return ProgressState(
                prompt_id=prompt_id,
                status="completed",
                elapsed_seconds=5.2,
                outputs=[{"node_id": "9", "filename": "out.png", "subfolder": "output"}],
            )

        monkeypatch.setattr(progress, "wait_for_completion", fake_wait)

        mcp_server = FastMCP("test")
        tools = register_generation_tools(
            mcp_server,
            client,
            audit,
            limiter,
            inspector,
            progress=progress,
            sanitizer=sanitizer,
        )
        result = await tools["comfyui_run_workflow"](
            workflow=json.dumps({"1": {"class_type": "KSampler", "inputs": {}}}),
            wait=True,
        )
        # result is already a dict — no json.loads needed.
        assert result["prompt_id"] == "wait-123"
        assert result["status"] == "completed"
        assert result["elapsed_seconds"] == 5.2
        assert len(result["outputs"]) == 1

    @respx.mock
    async def test_wait_false_returns_submitted_envelope(self, progress_components):
        client, audit, limiter, inspector, sanitizer, progress, _ = progress_components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "nowait-456"})
        )
        mcp_server = FastMCP("test")
        tools = register_generation_tools(
            mcp_server,
            client,
            audit,
            limiter,
            inspector,
            progress=progress,
            sanitizer=sanitizer,
        )
        result = await tools["comfyui_run_workflow"](
            workflow=json.dumps({"1": {"class_type": "KSampler", "inputs": {}}}),
            wait=False,
        )
        assert result["status"] == "submitted"
        assert result["prompt_id"] == "nowait-456"


class TestModelCheckIntegration:
    @respx.mock
    async def test_run_workflow_warns_missing_model(self, components):
        client, audit, limiter, inspector, sanitizer = components
        respx.get("http://test:8188/models/checkpoints").mock(
            return_value=httpx.Response(200, json=["other_model.safetensors"])
        )
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(
                200, json={"prompt_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"}
            )
        )
        mcp_server = FastMCP("test")
        model_checker = ModelChecker()
        tools = register_generation_tools(
            mcp_server,
            client,
            audit,
            limiter,
            inspector,
            model_checker=model_checker,
            sanitizer=sanitizer,
        )
        workflow = json.dumps(
            {
                "4": {
                    "class_type": "CheckpointLoaderSimple",
                    "inputs": {"ckpt_name": "missing_model.safetensors"},
                },
                "3": {
                    "class_type": "KSampler",
                    "inputs": {"model": ["4", 0]},
                },
            }
        )
        result = await tools["comfyui_run_workflow"](workflow=workflow)
        warnings = result.get("warnings", [])
        assert any("Missing model" in w for w in warnings)
        assert any("missing_model.safetensors" in w for w in warnings)
        assert any("comfyui_search_models" in w for w in warnings)

    @respx.mock
    async def test_run_workflow_no_warning_when_model_present(self, components):
        client, audit, limiter, inspector, sanitizer = components
        respx.get("http://test:8188/models/checkpoints").mock(
            return_value=httpx.Response(200, json=["present_model.safetensors"])
        )
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "abc-456"})
        )
        mcp_server = FastMCP("test")
        model_checker = ModelChecker()
        tools = register_generation_tools(
            mcp_server,
            client,
            audit,
            limiter,
            inspector,
            model_checker=model_checker,
            sanitizer=sanitizer,
        )
        workflow = json.dumps(
            {
                "4": {
                    "class_type": "CheckpointLoaderSimple",
                    "inputs": {"ckpt_name": "present_model.safetensors"},
                },
            }
        )
        result = await tools["comfyui_run_workflow"](workflow=workflow)
        assert result["prompt_id"] == "abc-456"
        warnings = result.get("warnings", [])
        assert not any("Missing model" in w for w in warnings)

    @respx.mock
    async def test_generate_image_warns_missing_model(self, components):
        client, audit, limiter, inspector, sanitizer = components
        respx.get("http://test:8188/models/checkpoints").mock(
            return_value=httpx.Response(200, json=["other_model.safetensors"])
        )
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "img-001"})
        )
        mcp_server = FastMCP("test")
        model_checker = ModelChecker()
        tools = register_generation_tools(
            mcp_server,
            client,
            audit,
            limiter,
            inspector,
            model_checker=model_checker,
            sanitizer=sanitizer,
        )
        result = await tools["comfyui_generate_image"](
            prompt="a cat", model="missing_model.safetensors"
        )
        warnings = result.get("warnings", [])
        assert any("Missing model" in w for w in warnings)
        assert any("missing_model.safetensors" in w for w in warnings)

    async def test_run_workflow_enforce_mode_blocks_missing_model(self, tmp_path):
        client = ComfyUIClient(base_url="http://test:8188")
        audit = AuditLogger(audit_file=tmp_path / "audit.log")
        limiter = RateLimiter(max_per_minute=60)
        inspector = WorkflowInspector(
            mode="enforce",
            dangerous_nodes=[],
            allowed_nodes=["CheckpointLoaderSimple", "KSampler"],
        )
        sanitizer = PathSanitizer(
            allowed_extensions=[".png", ".jpg", ".webp", ".pth", ".safetensors"]
        )
        mcp_server = FastMCP("test")
        model_checker = ModelChecker()

        _missing_warning = (
            "Missing model: 'gone.safetensors' not found in checkpoints. "
            "Use search_models to find and download_model to install it."
        )

        async def fake_check_models(wf, cl):
            return [_missing_warning]

        with unittest.mock.patch.object(
            model_checker, "check_models", side_effect=fake_check_models
        ):
            tools = register_generation_tools(
                mcp_server,
                client,
                audit,
                limiter,
                inspector,
                model_checker=model_checker,
                sanitizer=sanitizer,
            )
            workflow = json.dumps(
                {
                    "4": {
                        "class_type": "CheckpointLoaderSimple",
                        "inputs": {"ckpt_name": "gone.safetensors"},
                    },
                }
            )
            with pytest.raises(WorkflowBlockedError, match="missing models"):
                await tools["comfyui_run_workflow"](workflow=workflow)

    @respx.mock
    async def test_run_workflow_no_model_checker_passes_through(self, components):
        client, audit, limiter, inspector, sanitizer = components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "pass-123"})
        )
        mcp_server = FastMCP("test")
        # No model_checker passed — should work fine without checking models
        tools = register_generation_tools(
            mcp_server, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        workflow = json.dumps(
            {
                "4": {
                    "class_type": "CheckpointLoaderSimple",
                    "inputs": {"ckpt_name": "any_model.safetensors"},
                },
            }
        )
        result = await tools["comfyui_run_workflow"](workflow=workflow)
        assert result["prompt_id"] == "pass-123"
        warnings = result.get("warnings", [])
        assert not any("Missing model" in w for w in warnings)


class TestConvenienceTools:
    """Tests for transform_image, inpaint_image, and upscale_image."""

    @pytest.fixture
    def gen_components(self, tmp_path):
        from comfyui_mcp.security.sanitizer import PathSanitizer

        client = ComfyUIClient(base_url="http://test:8188")
        audit = AuditLogger(audit_file=tmp_path / "audit.log")
        limiter = RateLimiter(max_per_minute=60)
        inspector = WorkflowInspector(mode="audit", dangerous_nodes=[], allowed_nodes=[])
        sanitizer = PathSanitizer(allowed_extensions=[".png", ".jpg", ".webp", ".pth"])
        return client, audit, limiter, inspector, sanitizer

    # --- transform_image ---

    @respx.mock
    async def test_transform_image_submits_workflow(self, gen_components):
        client, audit, limiter, inspector, sanitizer = gen_components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "t2i-001"})
        )
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        result = await tools["comfyui_transform_image"](image="input.png", prompt="a cat in a hat")
        assert result["prompt_id"] == "t2i-001"

    @respx.mock
    async def test_transform_image_puts_prompt_in_workflow(self, gen_components):
        client, audit, limiter, inspector, sanitizer = gen_components
        captured: dict = {}

        async def capture(data, **_kwargs):
            captured["workflow"] = data
            return {"prompt_id": "cap-001"}

        import unittest.mock

        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        with unittest.mock.patch.object(client, "post_prompt", side_effect=capture):
            await tools["comfyui_transform_image"](
                image="input.png", prompt="my custom prompt", strength=0.5
            )

        wf = captured["workflow"]
        clip_nodes = [n for n in wf.values() if n["class_type"] == "CLIPTextEncode"]
        prompts = [n["inputs"]["text"] for n in clip_nodes]
        assert "my custom prompt" in prompts
        ksampler = next(n for n in wf.values() if n["class_type"] == "KSampler")
        assert ksampler["inputs"]["denoise"] == 0.5

    async def test_transform_image_rejects_invalid_strength(self, gen_components):
        client, audit, limiter, inspector, sanitizer = gen_components
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        with pytest.raises(ValueError, match="strength"):
            await tools["comfyui_transform_image"](image="x.png", prompt="p", strength=1.5)

    async def test_transform_image_rejects_path_traversal(self, gen_components):
        client, audit, limiter, inspector, sanitizer = gen_components
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        with pytest.raises(PathValidationError, match="traversal"):
            await tools["comfyui_transform_image"](image="../evil.png", prompt="p")

    @respx.mock
    async def test_transform_image_audit_log_written(self, gen_components):
        client, audit, limiter, inspector, sanitizer = gen_components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "audit-t"})
        )
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        await tools["comfyui_transform_image"](image="ref.png", prompt="a landscape")
        lines = audit._audit_file.read_text().strip().split("\n")
        entries = [json.loads(line) for line in lines]
        assert any(e["tool"] == "transform_image" and e["action"] == "submitted" for e in entries)

    # --- inpaint_image ---

    @respx.mock
    async def test_inpaint_image_submits_workflow(self, gen_components):
        client, audit, limiter, inspector, sanitizer = gen_components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "inp-001"})
        )
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        result = await tools["comfyui_inpaint_image"](
            image="scene.png", mask="mask.png", prompt="a blue sky"
        )
        assert result["prompt_id"] == "inp-001"

    @respx.mock
    async def test_inpaint_image_uses_both_filenames(self, gen_components):
        client, audit, limiter, inspector, sanitizer = gen_components
        captured: dict = {}

        async def capture(data, **_kwargs):
            captured["workflow"] = data
            return {"prompt_id": "cap-002"}

        import unittest.mock

        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        with unittest.mock.patch.object(client, "post_prompt", side_effect=capture):
            await tools["comfyui_inpaint_image"](
                image="scene.png", mask="mask.png", prompt="a tree"
            )

        wf = captured["workflow"]
        load_image = next(n for n in wf.values() if n["class_type"] == "LoadImage")
        load_mask = next(n for n in wf.values() if n["class_type"] == "LoadImageMask")
        assert load_image["inputs"]["image"] == "scene.png"
        assert load_mask["inputs"]["image"] == "mask.png"

    async def test_inpaint_image_rejects_mask_traversal(self, gen_components):
        client, audit, limiter, inspector, sanitizer = gen_components
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        with pytest.raises(PathValidationError, match="traversal"):
            await tools["comfyui_inpaint_image"](
                image="ok.png", mask="../../etc/passwd", prompt="p"
            )

    async def test_inpaint_image_rejects_invalid_steps(self, gen_components):
        client, audit, limiter, inspector, sanitizer = gen_components
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        with pytest.raises(ValueError, match="steps"):
            await tools["comfyui_inpaint_image"](image="x.png", mask="m.png", prompt="p", steps=0)

    # --- upscale_image ---

    @respx.mock
    async def test_upscale_image_submits_workflow(self, gen_components):
        client, audit, limiter, inspector, sanitizer = gen_components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "up-001"})
        )
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        result = await tools["comfyui_upscale_image"](image="small.png")
        assert result["prompt_id"] == "up-001"

    @respx.mock
    async def test_upscale_image_uses_custom_model(self, gen_components):
        client, audit, limiter, inspector, sanitizer = gen_components
        captured: dict = {}

        async def capture(data, **_kwargs):
            captured["workflow"] = data
            return {"prompt_id": "cap-003"}

        import unittest.mock

        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        with unittest.mock.patch.object(client, "post_prompt", side_effect=capture):
            await tools["comfyui_upscale_image"](
                image="photo.png", upscale_model="4x-UltraSharp.pth"
            )

        wf = captured["workflow"]
        loader = next(n for n in wf.values() if n["class_type"] == "UpscaleModelLoader")
        assert loader["inputs"]["model_name"] == "4x-UltraSharp.pth"

    async def test_upscale_image_rejects_path_traversal(self, gen_components):
        client, audit, limiter, inspector, sanitizer = gen_components
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        with pytest.raises(PathValidationError, match="traversal"):
            await tools["comfyui_upscale_image"](image="../../secret.png")

    @respx.mock
    async def test_upscale_image_wait_returns_structured_result(self, tmp_path):
        client = ComfyUIClient(base_url="http://test:8188")
        audit = AuditLogger(audit_file=tmp_path / "audit.log")
        limiter = RateLimiter(max_per_minute=60)
        inspector = WorkflowInspector(mode="audit", dangerous_nodes=[], allowed_nodes=[])
        sanitizer = PathSanitizer(allowed_extensions=[".png", ".jpg", ".pth"])
        progress = WebSocketProgress(client, timeout=10.0)

        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "up-wait-1"})
        )

        async def fake_wait(prompt_id: str, *, client_id: str | None = None):
            return ProgressState(
                prompt_id=prompt_id,
                status="completed",
                elapsed_seconds=3.0,
                outputs=[{"node_id": "4", "filename": "upscaled.png", "subfolder": "output"}],
            )

        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer, progress=progress
        )
        with unittest.mock.patch.object(progress, "wait_for_completion", side_effect=fake_wait):
            result = await tools["comfyui_upscale_image"](image="small.png", wait=True)

        assert result["prompt_id"] == "up-wait-1"
        assert result["status"] == "completed"
        assert len(result["outputs"]) == 1

    @respx.mock
    async def test_transform_image_wait_returns_structured_result(self, tmp_path):
        client = ComfyUIClient(base_url="http://test:8188")
        audit = AuditLogger(audit_file=tmp_path / "audit.log")
        limiter = RateLimiter(max_per_minute=60)
        inspector = WorkflowInspector(mode="audit", dangerous_nodes=[], allowed_nodes=[])
        sanitizer = PathSanitizer(allowed_extensions=[".png", ".jpg", ".webp"])
        progress = WebSocketProgress(client, timeout=10.0)

        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "tf-wait-1"})
        )

        async def fake_wait(prompt_id: str, *, client_id: str | None = None):
            return ProgressState(
                prompt_id=prompt_id,
                status="completed",
                elapsed_seconds=8.5,
                outputs=[{"node_id": "9", "filename": "transformed.png", "subfolder": "output"}],
            )

        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer, progress=progress
        )
        with unittest.mock.patch.object(progress, "wait_for_completion", side_effect=fake_wait):
            result = await tools["comfyui_transform_image"](
                image="input.png", prompt="a watercolor painting", wait=True
            )

        assert result["prompt_id"] == "tf-wait-1"
        assert result["status"] == "completed"
        assert result["elapsed_seconds"] == 8.5
        assert len(result["outputs"]) == 1

    @respx.mock
    async def test_inpaint_image_wait_returns_structured_result(self, tmp_path):
        client = ComfyUIClient(base_url="http://test:8188")
        audit = AuditLogger(audit_file=tmp_path / "audit.log")
        limiter = RateLimiter(max_per_minute=60)
        inspector = WorkflowInspector(mode="audit", dangerous_nodes=[], allowed_nodes=[])
        sanitizer = PathSanitizer(allowed_extensions=[".png", ".jpg", ".webp"])
        progress = WebSocketProgress(client, timeout=10.0)

        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "inp-wait-1"})
        )

        async def fake_wait(prompt_id: str, *, client_id: str | None = None):
            return ProgressState(
                prompt_id=prompt_id,
                status="completed",
                elapsed_seconds=15.0,
                outputs=[{"node_id": "9", "filename": "inpainted.png", "subfolder": "output"}],
            )

        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer, progress=progress
        )
        with unittest.mock.patch.object(progress, "wait_for_completion", side_effect=fake_wait):
            result = await tools["comfyui_inpaint_image"](
                image="scene.png", mask="mask.png", prompt="a blue sky", wait=True
            )

        assert result["prompt_id"] == "inp-wait-1"
        assert result["status"] == "completed"
        assert result["elapsed_seconds"] == 15.0
        assert len(result["outputs"]) == 1

    # --- _validate_image_filename (sanitizer required) ---

    async def test_sanitizer_blocks_path_traversal(self, tmp_path):
        """PathSanitizer blocks path traversal in image filenames."""
        client = ComfyUIClient(base_url="http://test:8188")
        audit = AuditLogger(audit_file=tmp_path / "audit.log")
        limiter = RateLimiter(max_per_minute=60)
        inspector = WorkflowInspector(mode="audit", dangerous_nodes=[], allowed_nodes=[])
        sanitizer = PathSanitizer(allowed_extensions=[".png", ".jpg", ".webp", ".pth"])
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        with pytest.raises(PathValidationError, match="traversal"):
            await tools["comfyui_transform_image"](image="../evil.png", prompt="p")

    async def test_sanitizer_blocks_null_byte(self, tmp_path):
        client = ComfyUIClient(base_url="http://test:8188")
        audit = AuditLogger(audit_file=tmp_path / "audit.log")
        limiter = RateLimiter(max_per_minute=60)
        inspector = WorkflowInspector(mode="audit", dangerous_nodes=[], allowed_nodes=[])
        sanitizer = PathSanitizer(allowed_extensions=[".png", ".jpg", ".webp", ".pth"])
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        with pytest.raises(PathValidationError, match="null"):
            await tools["comfyui_transform_image"](image="evil\x00.png", prompt="p")


class TestPolicyEnforcement:
    """Policy decisions are evaluated and audited on the submission path."""

    @staticmethod
    def _read_audit(tmp_path):
        path = tmp_path / "audit.log"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]

    @staticmethod
    def _engine(*, denied=None, approval=None, mode="enforce", paid=False, allowed=None):
        from comfyui_mcp.policy import PolicyEngine, PolicyProfile

        return PolicyEngine(
            {
                "default": PolicyProfile(
                    name="strict",
                    mode=mode,
                    allowed_nodes=list(allowed or []),
                    denied_nodes=list(denied or []),
                    require_approval_nodes=list(approval or []),
                    allow_paid_nodes=paid,
                )
            }
        )

    @pytest.mark.parametrize(
        "tool_name,kwargs",
        [
            (
                "comfyui_run_workflow",
                {"workflow": json.dumps({"1": {"class_type": "DeniedNode", "inputs": {}}})},
            ),
            (
                "comfyui_run_workflow_stream",
                {"workflow": json.dumps({"1": {"class_type": "DeniedNode", "inputs": {}}})},
            ),
            ("comfyui_generate_image", {"prompt": "a cat"}),
            ("comfyui_transform_image", {"image": "input.png", "prompt": "a cat"}),
            (
                "comfyui_inpaint_image",
                {"image": "input.png", "mask": "mask.png", "prompt": "a cat"},
            ),
            ("comfyui_upscale_image", {"image": "input.png"}),
        ],
        ids=[
            "run_workflow",
            "run_workflow_stream",
            "generate_image",
            "transform_image",
            "inpaint_image",
            "upscale_image",
        ],
    )
    async def test_deny_blocks_before_post_prompt_for_every_tool(
        self, tmp_path, components, tool_name, kwargs
    ):
        from fastmcp.exceptions import ToolError

        client, audit, limiter, inspector, sanitizer = components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "never"})
        )
        engine = self._engine(denied=["DeniedNode", "KSampler", "UpscaleModelLoader"])
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp,
            client,
            audit,
            limiter,
            inspector,
            sanitizer=sanitizer,
            policy_engine=engine,
        )

        with pytest.raises(ToolError, match="denied by policy"):
            await tools[tool_name](**kwargs)

        assert not respx.calls, f"{tool_name} reached POST /prompt despite deny"
        records = [r for r in self._read_audit(tmp_path) if r.get("action") == "policy_decision"]
        assert len(records) == 1
        extra = records[0]["extra"]
        assert extra["decision"] == "deny"
        assert extra["profile"] == "strict"
        assert extra["rule"].startswith("denied_node:")

    @respx.mock
    async def test_allow_is_audited_with_profile_and_rule(self, tmp_path, components):
        client, audit, limiter, inspector, sanitizer = components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "ok-001"})
        )
        engine = self._engine()
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp,
            client,
            audit,
            limiter,
            inspector,
            sanitizer=sanitizer,
            policy_engine=engine,
        )
        result = await tools["comfyui_run_workflow"](
            workflow=json.dumps({"1": {"class_type": "KSampler", "inputs": {}}})
        )
        assert result["status"] == "submitted"
        records = [r for r in self._read_audit(tmp_path) if r.get("action") == "policy_decision"]
        assert len(records) == 1
        extra = records[0]["extra"]
        assert extra["decision"] == "allow"
        assert extra["profile"] == "strict"
        assert extra["rule"] == "default_allow"

    async def test_spend_budget_denial_names_paid_node_rule(self, tmp_path, components):
        from fastmcp.exceptions import ToolError

        client, audit, limiter, inspector, sanitizer = components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "never"})
        )
        engine = self._engine()  # allow_paid_nodes=False
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp,
            client,
            audit,
            limiter,
            inspector,
            sanitizer=sanitizer,
            policy_engine=engine,
        )
        workflow = {"1": {"class_type": "OpenAIDalle2", "inputs": {"prompt": "a cat"}}}
        with pytest.raises(ToolError, match="denied by policy"):
            await tools["comfyui_run_workflow"](workflow=json.dumps(workflow))
        assert not respx.calls
        records = [r for r in self._read_audit(tmp_path) if r.get("action") == "policy_decision"]
        assert records[0]["extra"]["rule"] == "paid_node:OpenAIDalle2"

    @respx.mock
    async def test_require_approval_fails_closed_without_ctx(self, tmp_path, components):
        """AC2: no elicitation channel means no submission, and the error names
        the pending approval id so the operator can act on it."""
        from fastmcp.exceptions import ToolError

        client, audit, limiter, inspector, sanitizer = components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "never"})
        )
        engine = self._engine(approval=["KSampler"])
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp,
            client,
            audit,
            limiter,
            inspector,
            sanitizer=sanitizer,
            policy_engine=engine,
        )

        with pytest.raises(ToolError, match="requires human approval") as excinfo:
            await tools["comfyui_generate_image"](prompt="a cat")

        assert not respx.calls
        assert "approval id" in str(excinfo.value)
        records = self._read_audit(tmp_path)
        decisions = [r for r in records if r.get("action") == "policy_decision"]
        assert len(decisions) == 1
        assert decisions[0]["extra"]["decision"] == "require_approval"
        assert decisions[0]["extra"]["rule"] == "require_approval_node:KSampler"
        # The pending approval and the fail-closed outcome are audited
        # separately; the policy_decision record remains the single decision.
        requested = [r for r in records if r.get("action") == "approval_requested"]
        unavailable = [r for r in records if r.get("action") == "approval_unavailable"]
        assert len(requested) == 1
        assert len(unavailable) == 1
        assert unavailable[0]["extra"]["status"] == "pending"

    @respx.mock
    async def test_require_approval_accepted_proceeds(self, tmp_path, components):
        """AC2: an explicit approval within the timeout lets the submission
        reach POST /prompt exactly once."""
        from fastmcp.server.elicitation import AcceptedElicitation

        from comfyui_mcp.approvals import ApprovalStore

        client, audit, limiter, inspector, sanitizer = components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "approval-ok"})
        )
        store = ApprovalStore()
        engine = self._engine(approval=["KSampler"])
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp,
            client,
            audit,
            limiter,
            inspector,
            sanitizer=sanitizer,
            policy_engine=engine,
            approval_store=store,
        )
        ctx = unittest.mock.AsyncMock()
        ctx.elicit = unittest.mock.AsyncMock(return_value=AcceptedElicitation(data=True))

        result = await tools["comfyui_generate_image"](prompt="a cat", ctx=ctx)

        assert result["status"] == "submitted"
        assert result["prompt_id"] == "approval-ok"
        ctx.elicit.assert_awaited_once()
        records = self._read_audit(tmp_path)
        assert len([r for r in records if r.get("action") == "policy_decision"]) == 1
        granted = [r for r in records if r.get("action") == "approval_granted"]
        assert len(granted) == 1
        assert granted[0]["extra"]["status"] == "approved"
        assert granted[0]["extra"]["profile"] == "strict"
        assert store.get(granted[0]["extra"]["approval_id"]).status == "approved"

    @respx.mock
    async def test_require_approval_declined_submits_nothing(self, tmp_path, components):
        """AC2: a human denial leaves nothing submitted."""
        from fastmcp.exceptions import ToolError
        from fastmcp.server.elicitation import DeclinedElicitation

        from comfyui_mcp.approvals import ApprovalStore

        client, audit, limiter, inspector, sanitizer = components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "never"})
        )
        store = ApprovalStore()
        engine = self._engine(approval=["KSampler"])
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp,
            client,
            audit,
            limiter,
            inspector,
            sanitizer=sanitizer,
            policy_engine=engine,
            approval_store=store,
        )
        ctx = unittest.mock.AsyncMock()
        ctx.elicit = unittest.mock.AsyncMock(return_value=DeclinedElicitation())

        with pytest.raises(ToolError, match="not approved"):
            await tools["comfyui_generate_image"](prompt="a cat", ctx=ctx)

        assert not respx.calls
        assert len(store) == 1
        records = self._read_audit(tmp_path)
        denied = [r for r in records if r.get("action") == "approval_denied"]
        assert len(denied) == 1
        assert denied[0]["extra"]["status"] == "denied"
        assert store.get(denied[0]["extra"]["approval_id"]).status == "denied"

    @respx.mock
    async def test_require_approval_denied_after_expiry_fails_closed(self, tmp_path, components):
        """A denial that can no longer be resolved is treated like expiry."""
        from datetime import UTC, datetime, timedelta

        from fastmcp.exceptions import ToolError
        from fastmcp.server.elicitation import DeclinedElicitation

        from comfyui_mcp.approvals import ApprovalStore

        class _Clock:
            def __init__(self) -> None:
                self.now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)

            def __call__(self) -> datetime:
                return self.now

        client, audit, limiter, inspector, sanitizer = components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "never"})
        )
        clock = _Clock()
        store = ApprovalStore(ttl_seconds=5, clock=clock)
        engine = self._engine(approval=["KSampler"])
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp,
            client,
            audit,
            limiter,
            inspector,
            sanitizer=sanitizer,
            policy_engine=engine,
            approval_store=store,
            approval_timeout=5,
        )
        ctx = unittest.mock.AsyncMock()

        async def _decline_after_expiry(*args, **kwargs):
            clock.now += timedelta(seconds=10)
            return DeclinedElicitation()

        ctx.elicit = unittest.mock.AsyncMock(side_effect=_decline_after_expiry)

        with pytest.raises(ToolError, match="expired"):
            await tools["comfyui_generate_image"](prompt="a cat", ctx=ctx)

        assert not respx.calls
        records = self._read_audit(tmp_path)
        expired = [r for r in records if r.get("action") == "approval_expired"]
        assert len(expired) == 1
        assert expired[0]["extra"]["reason"] == "expired"
        assert expired[0]["extra"]["rule"] == "require_approval_node:KSampler"
        assert not [r for r in records if r.get("action") == "approval_denied"]

    @respx.mock
    async def test_require_approval_denied_unknown_id_fails_closed(self, tmp_path, components):
        """A missing approval on the deny path is a fail-closed expiry, not a crash."""
        from fastmcp.exceptions import ToolError
        from fastmcp.server.elicitation import DeclinedElicitation

        from comfyui_mcp.approvals import ApprovalStore, UnknownApprovalError

        client, audit, limiter, inspector, sanitizer = components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "never"})
        )
        store = ApprovalStore()
        engine = self._engine(approval=["KSampler"])
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp,
            client,
            audit,
            limiter,
            inspector,
            sanitizer=sanitizer,
            policy_engine=engine,
            approval_store=store,
        )
        ctx = unittest.mock.AsyncMock()
        ctx.elicit = unittest.mock.AsyncMock(return_value=DeclinedElicitation())

        with (
            unittest.mock.patch.object(
                store,
                "resolve",
                side_effect=UnknownApprovalError("gone"),
            ),
            pytest.raises(ToolError, match="expired"),
        ):
            await tools["comfyui_generate_image"](prompt="a cat", ctx=ctx)

        assert not respx.calls
        records = self._read_audit(tmp_path)
        expired = [r for r in records if r.get("action") == "approval_expired"]
        assert len(expired) == 1

    @respx.mock
    async def test_require_approval_accepted_false_is_a_denial(self, tmp_path, components):
        """AC2: an accepted elicitation with data=False is not approval."""
        from fastmcp.exceptions import ToolError
        from fastmcp.server.elicitation import AcceptedElicitation

        client, audit, limiter, inspector, sanitizer = components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "never"})
        )
        engine = self._engine(approval=["KSampler"])
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp,
            client,
            audit,
            limiter,
            inspector,
            sanitizer=sanitizer,
            policy_engine=engine,
        )
        ctx = unittest.mock.AsyncMock()
        ctx.elicit = unittest.mock.AsyncMock(return_value=AcceptedElicitation(data=False))

        with pytest.raises(ToolError, match="not approved"):
            await tools["comfyui_generate_image"](prompt="a cat", ctx=ctx)

        assert not respx.calls

    @respx.mock
    async def test_require_approval_timeout_fails_closed(self, tmp_path, components):
        """AC2: a timeout is a denial, not an approval."""
        import asyncio

        from fastmcp.exceptions import ToolError

        from comfyui_mcp.approvals import ApprovalStore

        client, audit, limiter, inspector, sanitizer = components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "never"})
        )
        store = ApprovalStore()
        engine = self._engine(approval=["KSampler"])
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp,
            client,
            audit,
            limiter,
            inspector,
            sanitizer=sanitizer,
            policy_engine=engine,
            approval_store=store,
            approval_timeout=0.01,
        )
        ctx = unittest.mock.AsyncMock()

        async def _slow_elicit(*args, **kwargs):
            await asyncio.sleep(10)

        ctx.elicit = unittest.mock.AsyncMock(side_effect=_slow_elicit)

        with pytest.raises(ToolError, match="expired"):
            await tools["comfyui_generate_image"](prompt="a cat", ctx=ctx)

        assert not respx.calls
        records = self._read_audit(tmp_path)
        expired = [r for r in records if r.get("action") == "approval_expired"]
        assert len(expired) == 1
        assert expired[0]["extra"]["status"] == "expired"
        assert expired[0]["extra"]["reason"] == "timeout"

    @respx.mock
    async def test_audit_mode_downgrades_deny_like_legacy_config(self, tmp_path, components):
        client, audit, limiter, inspector, sanitizer = components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "legacy-001"})
        )
        engine = self._engine(denied=["KSampler"], mode="audit")
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp,
            client,
            audit,
            limiter,
            inspector,
            sanitizer=sanitizer,
            policy_engine=engine,
        )
        result = await tools["comfyui_run_workflow"](
            workflow=json.dumps({"1": {"class_type": "KSampler", "inputs": {}}})
        )
        assert result["status"] == "submitted"
        records = [r for r in self._read_audit(tmp_path) if r.get("action") == "policy_decision"]
        extra = records[0]["extra"]
        assert extra["decision"] == "allow"
        assert extra["rule"] == "denied_node:KSampler"

    @respx.mock
    async def test_policy_audit_redacts_sensitive_arguments(self, tmp_path, components):
        client, audit, limiter, inspector, sanitizer = components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "redact-001"})
        )
        engine = self._engine()
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp,
            client,
            audit,
            limiter,
            inspector,
            sanitizer=sanitizer,
            policy_engine=engine,
        )
        workflow = {
            "1": {
                "class_type": "KSampler",
                "inputs": {"api_key": "sk-live-secret", "token": "tok-secret", "steps": 20},
            }
        }
        await tools["comfyui_run_workflow"](workflow=json.dumps(workflow))

        raw = (tmp_path / "audit.log").read_text()
        assert "sk-live-secret" not in raw
        assert "tok-secret" not in raw
        records = [r for r in self._read_audit(tmp_path) if r.get("action") == "policy_decision"]
        inputs = records[0]["extra"]["arguments"]["workflow"]["1"]["inputs"]
        assert "api_key" not in inputs
        assert "token" not in inputs
        assert inputs["steps"] == 20

    @respx.mock
    async def test_no_engine_preserves_existing_behavior(self, tmp_path, components):
        client, audit, limiter, inspector, sanitizer = components
        respx.post("http://test:8188/prompt").mock(
            return_value=httpx.Response(200, json={"prompt_id": "plain-001"})
        )
        mcp = FastMCP("test")
        tools = register_generation_tools(
            mcp, client, audit, limiter, inspector, sanitizer=sanitizer
        )
        result = await tools["comfyui_run_workflow"](
            workflow=json.dumps({"1": {"class_type": "KSampler", "inputs": {}}})
        )
        assert result["status"] == "submitted"
        assert not [r for r in self._read_audit(tmp_path) if r.get("action") == "policy_decision"]
