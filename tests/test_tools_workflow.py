"""Tests for workflow composition MCP tools."""

from __future__ import annotations

import copy
import inspect
import json

import httpx
import pytest
import respx
from fastmcp import FastMCP

import comfyui_mcp.tools.workflow as workflow_tools
from comfyui_mcp.audit import AuditLogger
from comfyui_mcp.client import ComfyUIClient
from comfyui_mcp.security.inspector import WorkflowInspector
from comfyui_mcp.security.rate_limit import RateLimiter
from comfyui_mcp.security.sanitizer import PathSanitizer
from comfyui_mcp.tools.workflow import register_workflow_tools
from tests.test_workflow_slots import ui_workflow


@pytest.fixture
def components(tmp_path):
    client = ComfyUIClient(base_url="http://test:8188")
    audit = AuditLogger(audit_file=tmp_path / "audit.log")
    limiter = RateLimiter(max_per_minute=60)
    inspector = WorkflowInspector(mode="audit", dangerous_nodes=["EvalNode"], allowed_nodes=[])
    sanitizer = PathSanitizer(
        allowed_extensions=[
            ".png",
            ".jpg",
            ".jpeg",
            ".webp",
            ".gif",
            ".json",
            ".safetensors",
            ".ckpt",
            ".pth",
            ".pt",
            ".onnx",
            ".bin",
            ".gguf",
            ".patch",
        ]
    )
    return client, audit, limiter, inspector, sanitizer


class TestCreateWorkflow:
    async def test_creates_txt2img(self, components):
        client, audit, limiter, inspector, sanitizer = components
        mcp = FastMCP("test")
        tools = register_workflow_tools(mcp, client, audit, limiter, inspector, sanitizer)
        result = await tools["comfyui_create_workflow"](template="txt2img")
        class_types = {v["class_type"] for v in result.values()}
        assert "KSampler" in class_types
        assert "CheckpointLoaderSimple" in class_types

    async def test_creates_with_params(self, components):
        client, audit, limiter, inspector, sanitizer = components
        mcp = FastMCP("test")
        tools = register_workflow_tools(mcp, client, audit, limiter, inspector, sanitizer)
        params = json.dumps({"prompt": "a dog", "steps": 30})
        result = await tools["comfyui_create_workflow"](template="txt2img", params=params)
        sampler = next(v for v in result.values() if v["class_type"] == "KSampler")
        assert sampler["inputs"]["steps"] == 30

    async def test_creates_expanded_template(self, components):
        client, audit, limiter, inspector, sanitizer = components
        mcp = FastMCP("test")
        tools = register_workflow_tools(mcp, client, audit, limiter, inspector, sanitizer)
        params = json.dumps({"control_strength": 0.8})
        result = await tools["comfyui_create_workflow"](template="controlnet_canny", params=params)
        class_types = {v["class_type"] for v in result.values()}
        assert "ControlNetApplyAdvanced" in class_types
        control_apply = next(
            v for v in result.values() if v["class_type"] == "ControlNetApplyAdvanced"
        )
        assert control_apply["inputs"]["strength"] == 0.8

    async def test_invalid_template_raises(self, components):
        client, audit, limiter, inspector, sanitizer = components
        mcp = FastMCP("test")
        tools = register_workflow_tools(mcp, client, audit, limiter, inspector, sanitizer)
        with pytest.raises(ValueError, match="Unknown template"):
            await tools["comfyui_create_workflow"](template="nonexistent")

    async def test_audit_log_written(self, components):
        client, audit, limiter, inspector, sanitizer = components
        mcp = FastMCP("test")
        tools = register_workflow_tools(mcp, client, audit, limiter, inspector, sanitizer)
        await tools["comfyui_create_workflow"](template="txt2img")
        log_lines = audit._audit_file.read_text().strip().split("\n")
        entries = [json.loads(line) for line in log_lines]
        assert any(e["tool"] == "create_workflow" for e in entries)

    async def test_rejects_path_traversal_param(self, components):
        client, audit, limiter, inspector, sanitizer = components
        mcp = FastMCP("test")
        tools = register_workflow_tools(mcp, client, audit, limiter, inspector, sanitizer)
        params = json.dumps({"controlnet_model": "../evil.safetensors"})
        with pytest.raises(ValueError, match=r"path separator|path traversal"):
            await tools["comfyui_create_workflow"](template="controlnet_canny", params=params)


class TestModifyWorkflow:
    async def test_adds_node(self, components):
        client, audit, limiter, inspector, sanitizer = components
        mcp = FastMCP("test")
        tools = register_workflow_tools(mcp, client, audit, limiter, inspector, sanitizer)
        wf = json.dumps({"1": {"class_type": "KSampler", "inputs": {}}})
        ops = json.dumps([{"op": "add_node", "class_type": "SaveImage"}])
        result = await tools["comfyui_modify_workflow"](workflow=wf, operations=ops)
        assert "2" in result

    async def test_invalid_workflow_json_raises(self, components):
        client, audit, limiter, inspector, sanitizer = components
        mcp = FastMCP("test")
        tools = register_workflow_tools(mcp, client, audit, limiter, inspector, sanitizer)
        ops = json.dumps([{"op": "add_node", "class_type": "SaveImage"}])
        with pytest.raises(ValueError, match="Invalid JSON"):
            await tools["comfyui_modify_workflow"](workflow="not json", operations=ops)

    async def test_invalid_operations_json_raises(self, components):
        client, audit, limiter, inspector, sanitizer = components
        mcp = FastMCP("test")
        tools = register_workflow_tools(mcp, client, audit, limiter, inspector, sanitizer)
        wf = json.dumps({"1": {"class_type": "KSampler", "inputs": {}}})
        with pytest.raises(ValueError, match="Invalid JSON"):
            await tools["comfyui_modify_workflow"](workflow=wf, operations="not json")


class TestValidateWorkflow:
    @respx.mock
    async def test_valid_workflow(self, components):
        client, audit, limiter, inspector, sanitizer = components
        respx.get("http://test:8188/node_replacements").mock(
            return_value=httpx.Response(200, json={})
        )
        respx.get("http://test:8188/object_info").mock(
            return_value=httpx.Response(
                200,
                json={
                    "KSampler": {"display_name": "KSampler", "input": {"required": {}}},
                },
            )
        )
        mcp = FastMCP("test")
        tools = register_workflow_tools(mcp, client, audit, limiter, inspector, sanitizer)
        wf = json.dumps({"1": {"class_type": "KSampler", "inputs": {}}})
        result = await tools["comfyui_validate_workflow"](workflow=wf)
        assert result["valid"] is True

    @respx.mock
    async def test_ui_export_is_converted_and_validated(self, components):
        client, audit, limiter, inspector, sanitizer = components
        classes = [
            "KSampler",
            "CheckpointLoaderSimple",
            "EmptyLatentImage",
            "CLIPTextEncode",
            "SaveImage",
        ]
        respx.get("http://test:8188/object_info").mock(
            return_value=httpx.Response(
                200,
                json={
                    class_type: {"display_name": class_type, "input": {"required": {}}}
                    for class_type in classes
                },
            )
        )
        respx.get("http://test:8188/models/checkpoints").mock(
            return_value=httpx.Response(200, json=["sd_xl.safetensors"])
        )
        respx.get("http://test:8188/node_replacements").mock(
            return_value=httpx.Response(200, json={})
        )
        mcp = FastMCP("test")
        tools = register_workflow_tools(mcp, client, audit, limiter, inspector, sanitizer)

        result = await tools["comfyui_validate_workflow"](workflow=json.dumps(ui_workflow()))

        assert result["source_format"] == "ui"
        assert result["node_count"] == 6
        assert result["valid"] is True

    async def test_invalid_json_raises(self, components):
        client, audit, limiter, inspector, sanitizer = components
        mcp = FastMCP("test")
        tools = register_workflow_tools(mcp, client, audit, limiter, inspector, sanitizer)
        with pytest.raises(ValueError, match="Invalid JSON"):
            await tools["comfyui_validate_workflow"](workflow="not json")


class TestIntegration:
    @respx.mock
    async def test_create_modify_validate_roundtrip(self, components):
        client, audit, limiter, inspector, sanitizer = components
        respx.get("http://test:8188/node_replacements").mock(
            return_value=httpx.Response(200, json={})
        )
        respx.get("http://test:8188/object_info").mock(side_effect=httpx.ConnectError("offline"))
        mcp = FastMCP("test")
        tools = register_workflow_tools(mcp, client, audit, limiter, inspector, sanitizer)

        # Create
        created = await tools["comfyui_create_workflow"](
            template="txt2img", params=json.dumps({"prompt": "a cat"})
        )

        # Modify — add a LoRA loader
        ops = json.dumps(
            [
                {
                    "op": "add_node",
                    "node_id": "20",
                    "class_type": "LoraLoader",
                    "inputs": {"lora_name": "detail.safetensors"},
                },
            ]
        )
        modified = await tools["comfyui_modify_workflow"](
            workflow=json.dumps(created), operations=ops
        )
        assert "20" in modified

        # Validate
        validated = await tools["comfyui_validate_workflow"](workflow=json.dumps(modified))
        assert validated["node_count"] == len(modified)


class TestAnalyzeWorkflow:
    @respx.mock
    async def test_returns_structured_analysis(self, components):
        client, audit, limiter, inspector, sanitizer = components
        respx.get("http://test:8188/object_info").mock(return_value=httpx.Response(200, json={}))
        mcp = FastMCP("test")
        tools = register_workflow_tools(mcp, client, audit, limiter, inspector, sanitizer)
        workflow = {
            "1": {"class_type": "EmptyLatentImage", "inputs": {"width": 768, "height": 512}},
            "2": {"class_type": "KSampler", "inputs": {"steps": 30, "latent_image": ["1", 0]}},
            "3": {"class_type": "SaveImage", "inputs": {"images": ["2", 0]}},
        }
        result = await tools["comfyui_analyze_workflow"](workflow=json.dumps(workflow))
        assert result["node_count"] == 3
        assert result["pipeline"] == "txt2img"
        assert result["parameters"]["width"] == 768
        assert result["parameters"]["height"] == 512
        assert result["parameters"]["steps"] == 30
        assert "EmptyLatentImage" in result["class_types"]
        assert "KSampler" in result["class_types"]

    @respx.mock
    async def test_pipeline_field_directly_readable(self, components):
        """Regression: qwen3-coder's eval failure on Q3 was caused by parsing the
        Pipeline: line from comfyui_summarize_workflow's text output and only
        catching the first segment ('img2img'). The new tool exposes pipeline
        as a structured field so this failure mode is gone."""
        client, audit, limiter, inspector, sanitizer = components
        respx.get("http://test:8188/object_info").mock(return_value=httpx.Response(200, json={}))
        mcp = FastMCP("test")
        tools = register_workflow_tools(mcp, client, audit, limiter, inspector, sanitizer)
        workflow = {
            "1": {"class_type": "LoadImage", "inputs": {"image": "in.png"}},
            "2": {"class_type": "ImageUpscaleWithModel", "inputs": {"image": ["1", 0]}},
        }
        result = await tools["comfyui_analyze_workflow"](workflow=json.dumps(workflow))
        assert result["pipeline"] == "img2img -> upscale"

    async def test_rejects_invalid_json(self, components):
        client, audit, limiter, inspector, sanitizer = components
        mcp = FastMCP("test")
        tools = register_workflow_tools(mcp, client, audit, limiter, inspector, sanitizer)
        with pytest.raises(ValueError, match="Invalid JSON workflow"):
            await tools["comfyui_analyze_workflow"](workflow="not json")

    async def test_rejects_non_dict(self, components):
        client, audit, limiter, inspector, sanitizer = components
        mcp = FastMCP("test")
        tools = register_workflow_tools(mcp, client, audit, limiter, inspector, sanitizer)
        with pytest.raises(ValueError, match="must be a JSON object"):
            await tools["comfyui_analyze_workflow"](workflow="[1, 2, 3]")

    @respx.mock
    async def test_falls_back_when_object_info_unreachable(self, components):
        """If the server is down or returns an error, analysis still works for
        the structural fields (just without display_name enrichment)."""
        client, audit, limiter, inspector, sanitizer = components
        respx.get("http://test:8188/object_info").mock(
            return_value=httpx.Response(500, json={"error": "boom"})
        )
        mcp = FastMCP("test")
        tools = register_workflow_tools(mcp, client, audit, limiter, inspector, sanitizer)
        workflow = {
            "1": {"class_type": "EmptyLatentImage", "inputs": {"width": 512, "height": 512}},
            "2": {"class_type": "KSampler", "inputs": {"latent_image": ["1", 0]}},
            "3": {"class_type": "SaveImage", "inputs": {"images": ["2", 0]}},
        }
        result = await tools["comfyui_analyze_workflow"](workflow=json.dumps(workflow))
        assert result["pipeline"] == "txt2img"
        assert result["node_count"] == 3


class TestCreateWorkflowParamsDefault:
    """The params parameter should accept an empty string as 'no overrides',
    not just the literal '{}'. Real eval data showed agents tripped on this."""

    @respx.mock
    async def test_empty_string_means_no_overrides(self, components):
        client, audit, limiter, inspector, sanitizer = components
        mcp = FastMCP("test")
        tools = register_workflow_tools(mcp, client, audit, limiter, inspector, sanitizer)
        result = await tools["comfyui_create_workflow"](template="txt2img", params="")
        assert isinstance(result, dict)
        class_types = {n["class_type"] for n in result.values() if isinstance(n, dict)}
        assert "KSampler" in class_types

    @respx.mock
    async def test_empty_object_string_still_works(self, components):
        """Back-compat: '{}' still means no overrides too."""
        client, audit, limiter, inspector, sanitizer = components
        mcp = FastMCP("test")
        tools = register_workflow_tools(mcp, client, audit, limiter, inspector, sanitizer)
        result = await tools["comfyui_create_workflow"](template="txt2img", params="{}")
        assert isinstance(result, dict)

    @respx.mock
    async def test_omitting_params_works(self, components):
        """Calling without the params kwarg uses the default of no overrides."""
        client, audit, limiter, inspector, sanitizer = components
        mcp = FastMCP("test")
        tools = register_workflow_tools(mcp, client, audit, limiter, inspector, sanitizer)
        result = await tools["comfyui_create_workflow"](template="txt2img")
        assert isinstance(result, dict)

    async def test_invalid_json_still_rejected(self, components):
        """Non-empty, non-JSON inputs still raise."""
        client, audit, limiter, inspector, sanitizer = components
        mcp = FastMCP("test")
        tools = register_workflow_tools(mcp, client, audit, limiter, inspector, sanitizer)
        with pytest.raises(ValueError, match="Invalid JSON params"):
            await tools["comfyui_create_workflow"](template="txt2img", params="not json")


# ---------------------------------------------------------------------------
# Slot, diff, and repair tools
# ---------------------------------------------------------------------------

API_WORKFLOW = {
    "1": {
        "class_type": "KSampler",
        "inputs": {"steps": 20, "cfg": 7.5, "seed": 42, "latent_image": ["2", 0]},
    },
    "2": {"class_type": "EmptyLatentImage", "inputs": {"width": 512, "height": 512}},
}

UI_WORKFLOW = {
    "nodes": [
        {
            "id": 1,
            "type": "KSampler",
            "inputs": [{"name": "latent_image", "link": 3}],
            "widgets_values": [20, 7.5],
        }
    ],
    "links": [[3, 2, 0, 1, 0, "LATENT"]],
}


def _register(components, *, workflow_limiter=None):
    client, audit, limiter, inspector, sanitizer = components
    mcp = FastMCP("test")
    return register_workflow_tools(
        mcp,
        client,
        audit,
        limiter,
        inspector,
        sanitizer,
        workflow_limiter=workflow_limiter,
    )


class _RecordingLimiter:
    """Stand-in limiter that records which tool names it was asked to admit."""

    def __init__(self):
        self.calls: list[str] = []

    def check(self, tool_name: str) -> None:
        self.calls.append(tool_name)


class TestListWorkflowSlots:
    async def test_api_workflow_returns_addresses_values_and_types(self, components):
        tools = _register(components)
        result = await tools["comfyui_list_workflow_slots"](workflow=json.dumps(API_WORKFLOW))

        assert result["format"] == "api"
        assert result["count"] == len(result["slots"])
        assert result["count"] == 6

        steps = next(s for s in result["slots"] if s["node_id"] == "1" and s["field"] == "steps")
        assert steps["value"] == 20
        assert steps["value_type"] == "integer"
        assert steps["class_type"] == "KSampler"
        assert steps["address"]["node_id"] == "1"
        assert steps["address"]["field"] == "steps"
        assert steps["address"]["qualified_id"] == "1"
        assert steps["address"]["format"] == "api"

        link = next(
            s for s in result["slots"] if s["node_id"] == "1" and s["field"] == "latent_image"
        )
        assert link["is_link"] is True
        assert link["value_type"] == "link"
        assert link["value"] == ["2", 0]

    async def test_ui_export_returns_widgets_and_links(self, components):
        tools = _register(components)
        result = await tools["comfyui_list_workflow_slots"](workflow=json.dumps(UI_WORKFLOW))

        assert result["format"] == "ui"
        fields = {(s["node_id"], s["field"]): s for s in result["slots"]}
        assert fields[("1", "widgets_values.0")]["value"] == 20
        assert fields[("1", "widgets_values.0")]["value_type"] == "integer"
        assert fields[("1", "widgets_values.1")]["value"] == 7.5
        assert fields[("1", "widgets_values.1")]["value_type"] == "number"
        assert fields[("1", "latent_image")]["is_link"] is True
        assert fields[("1", "latent_image")]["value"] == 3
        assert fields[("1", "latent_image")]["address"]["format"] == "ui"

    async def test_node_filter_narrows_to_one_node(self, components):
        tools = _register(components)
        result = await tools["comfyui_list_workflow_slots"](
            workflow=json.dumps(API_WORKFLOW), node="2"
        )
        assert result["count"] == 2
        assert {s["node_id"] for s in result["slots"]} == {"2"}

    async def test_invalid_json_raises(self, components):
        tools = _register(components)
        with pytest.raises(ValueError, match="Invalid JSON workflow"):
            await tools["comfyui_list_workflow_slots"](workflow="not json")


class TestSetWorkflowSlots:
    @respx.mock
    async def test_object_overrides_return_workflow_diff_and_validation(self, components):
        respx.get("http://test:8188/object_info").mock(
            return_value=httpx.Response(
                200,
                json={
                    "KSampler": {"display_name": "KSampler", "input": {"required": {}}},
                    "EmptyLatentImage": {"input": {"required": {}}},
                },
            )
        )
        respx.get("http://test:8188/node_replacements").mock(
            return_value=httpx.Response(200, json={})
        )
        tools = _register(components)

        result = await tools["comfyui_set_workflow_slots"](
            workflow=json.dumps(API_WORKFLOW),
            overrides=json.dumps({"1:steps": 50, "2:width": 768}),
        )

        assert result["workflow"]["1"]["inputs"]["steps"] == 50
        assert result["workflow"]["2"]["inputs"]["width"] == 768
        assert result["diff"]["count"] == 2
        changed = {c["address"].field: c for c in result["diff"]["changes"]}
        assert changed["steps"]["old"] == 20
        assert changed["steps"]["new"] == 50
        assert changed["width"]["old"] == 512
        assert changed["width"]["new"] == 768
        assert result["validation"]["valid"] is True
        assert result["validation"]["node_count"] == 2

    async def test_array_overrides_are_accepted(self, components):
        tools = _register(components)
        overrides = json.dumps([{"address": {"node_id": "1", "field": "cfg"}, "value": 9.0}])
        result = await tools["comfyui_set_workflow_slots"](
            workflow=json.dumps(API_WORKFLOW), overrides=overrides
        )
        assert result["workflow"]["1"]["inputs"]["cfg"] == 9.0

    @respx.mock
    async def test_invalid_address_errors_by_name_without_mutating_input(self, components):
        respx.get("http://test:8188/object_info").mock(return_value=httpx.Response(200, json={}))
        respx.get("http://test:8188/node_replacements").mock(
            return_value=httpx.Response(200, json={})
        )
        tools = _register(components)
        wf_json = json.dumps(API_WORKFLOW)
        before = json.loads(wf_json)

        with pytest.raises(ValueError, match="1:no_such_field"):
            await tools["comfyui_set_workflow_slots"](
                workflow=wf_json,
                overrides=json.dumps({"1:steps": 30, "1:no_such_field": 1}),
            )

        # The JSON argument the caller passed is untouched, and no partial
        # result was returned for the valid first override.
        assert json.loads(wf_json) == before

    async def test_invalid_overrides_json_raises(self, components):
        tools = _register(components)
        with pytest.raises(ValueError, match="Invalid JSON overrides"):
            await tools["comfyui_set_workflow_slots"](
                workflow=json.dumps(API_WORKFLOW), overrides="not json"
            )


class TestDiffWorkflows:
    async def test_returns_structural_diff(self, components):
        tools = _register(components)
        right = copy.deepcopy(API_WORKFLOW)
        right["1"]["inputs"]["steps"] = 30
        del right["2"]
        right["3"] = {"class_type": "SaveImage", "inputs": {"images": ["1", 0]}}

        result = await tools["comfyui_diff_workflows"](
            left=json.dumps(API_WORKFLOW), right=json.dumps(right)
        )

        assert result["has_changes"] is True
        assert [n["node_id"] for n in result["removed_nodes"]] == ["2"]
        assert [n["node_id"] for n in result["added_nodes"]] == ["3"]
        changed = {(c["node_id"], c["field"]): c for c in result["changed_inputs"]}
        assert changed[("1", "steps")]["old"] == 20
        assert changed[("1", "steps")]["new"] == 30

    async def test_identical_workflows_report_no_changes(self, components):
        tools = _register(components)
        result = await tools["comfyui_diff_workflows"](
            left=json.dumps(API_WORKFLOW), right=json.dumps(API_WORKFLOW)
        )
        assert result["has_changes"] is False
        assert result["changed_inputs"] == []
        assert result["changed_links"] == []

    async def test_invalid_json_raises(self, components):
        tools = _register(components)
        with pytest.raises(ValueError, match="Invalid JSON right workflow"):
            await tools["comfyui_diff_workflows"](left=json.dumps(API_WORKFLOW), right="not json")


class TestRepairWorkflow:
    @respx.mock
    async def test_applies_allowed_fix_and_returns_fresh_validation(self, components):
        respx.get("http://test:8188/object_info").mock(
            return_value=httpx.Response(
                200,
                json={
                    "KSampler": {
                        "display_name": "KSampler",
                        "input": {"required": {"steps": ["INT", {"default": 20}]}},
                    }
                },
            )
        )
        respx.get("http://test:8188/node_replacements").mock(
            return_value=httpx.Response(200, json={})
        )
        tools = _register(components)
        workflow = {"1": {"class_type": "KSampler", "inputs": {}}}

        result = await tools["comfyui_repair_workflow"](
            workflow=json.dumps(workflow),
            validation=json.dumps({"valid": False, "errors": ["missing steps"]}),
            fixes=json.dumps(
                [{"code": "missing_required_input", "node_id": "1", "field": "steps"}]
            ),
        )

        assert result["workflow"]["1"]["inputs"]["steps"] == 20
        assert [f["code"] for f in result["applied"]] == ["missing_required_input"]
        assert result["unfixable"] == []
        assert any(
            c["node_id"] == "1" and c["field"] == "steps" for c in result["diff"]["changed_inputs"]
        )
        assert result["validation"]["node_count"] == 1
        assert result["validation"]["valid"] is True

    @respx.mock
    async def test_unknown_fix_is_reported_unfixable(self, components):
        respx.get("http://test:8188/object_info").mock(
            return_value=httpx.Response(
                200,
                json={
                    "KSampler": {"display_name": "KSampler", "input": {"required": {}}},
                },
            )
        )
        respx.get("http://test:8188/node_replacements").mock(
            return_value=httpx.Response(200, json={})
        )
        tools = _register(components)
        workflow = {"1": {"class_type": "KSampler", "inputs": {"steps": 20}}}

        result = await tools["comfyui_repair_workflow"](
            workflow=json.dumps(workflow),
            validation=json.dumps({"valid": True, "errors": []}),
            fixes=json.dumps([{"code": "delete_everything", "node_id": "1"}]),
        )

        assert result["applied"] == []
        assert result["unfixable"][0]["code"] == "delete_everything"
        assert "unknown fix code" in result["unfixable"][0]["reason"]

    async def test_invalid_fixes_json_raises(self, components):
        tools = _register(components)
        with pytest.raises(ValueError, match="Invalid JSON fixes"):
            await tools["comfyui_repair_workflow"](
                workflow=json.dumps(API_WORKFLOW),
                validation=json.dumps({"valid": True}),
                fixes="not json",
            )


class TestWorkflowToolGuards:
    async def test_list_rejects_oversized_workflow(self, components, monkeypatch):
        monkeypatch.setattr(workflow_tools, "_MAX_WORKFLOW_JSON_BYTES", 10)
        tools = _register(components)
        with pytest.raises(ValueError, match="exceeds maximum size"):
            await tools["comfyui_list_workflow_slots"](workflow=json.dumps(API_WORKFLOW))

    async def test_set_rejects_oversized_overrides(self, components, monkeypatch):
        monkeypatch.setattr(workflow_tools, "_MAX_WORKFLOW_JSON_BYTES", 10)
        tools = _register(components)
        with pytest.raises(ValueError, match="exceeds maximum size"):
            await tools["comfyui_set_workflow_slots"](
                workflow=json.dumps(API_WORKFLOW), overrides=json.dumps({"1:steps": 50})
            )

    async def test_diff_rejects_oversized_right(self, components, monkeypatch):
        monkeypatch.setattr(workflow_tools, "_MAX_WORKFLOW_JSON_BYTES", 10)
        tools = _register(components)
        with pytest.raises(ValueError, match="exceeds maximum size"):
            await tools["comfyui_diff_workflows"](left="{}", right=json.dumps(API_WORKFLOW))

    async def test_repair_rejects_oversized_fixes(self, components, monkeypatch):
        monkeypatch.setattr(workflow_tools, "_MAX_WORKFLOW_JSON_BYTES", 10)
        tools = _register(components)
        with pytest.raises(ValueError, match="exceeds maximum size"):
            await tools["comfyui_repair_workflow"](
                workflow="{}",
                validation="{}",
                fixes=json.dumps([{"code": "missing_required_input"}]),
            )

    @respx.mock
    async def test_each_tool_writes_an_audit_entry(self, components):
        respx.get("http://test:8188/object_info").mock(
            return_value=httpx.Response(
                200,
                json={
                    "KSampler": {"display_name": "KSampler", "input": {"required": {}}},
                    "EmptyLatentImage": {"input": {"required": {}}},
                },
            )
        )
        respx.get("http://test:8188/node_replacements").mock(
            return_value=httpx.Response(200, json={})
        )
        audit = components[1]
        tools = _register(components)

        await tools["comfyui_list_workflow_slots"](workflow=json.dumps(API_WORKFLOW))
        await tools["comfyui_diff_workflows"](
            left=json.dumps(API_WORKFLOW), right=json.dumps(API_WORKFLOW)
        )
        await tools["comfyui_set_workflow_slots"](
            workflow=json.dumps(API_WORKFLOW), overrides=json.dumps({"1:steps": 50})
        )
        await tools["comfyui_repair_workflow"](
            workflow=json.dumps(API_WORKFLOW),
            validation=json.dumps({"valid": True, "errors": []}),
            fixes=json.dumps([]),
        )

        entries = [json.loads(line) for line in audit._audit_file.read_text().strip().split("\n")]
        logged = {e["tool"] for e in entries}
        assert {
            "list_workflow_slots",
            "diff_workflows",
            "set_workflow_slots",
            "repair_workflow",
        } <= logged

    @respx.mock
    async def test_read_tools_use_read_limiter_and_mutations_use_workflow_limiter(self, components):
        respx.get("http://test:8188/object_info").mock(
            return_value=httpx.Response(
                200,
                json={
                    "KSampler": {"display_name": "KSampler", "input": {"required": {}}},
                    "EmptyLatentImage": {"input": {"required": {}}},
                },
            )
        )
        respx.get("http://test:8188/node_replacements").mock(
            return_value=httpx.Response(200, json={})
        )
        client, audit, _unused, inspector, sanitizer = components
        read = _RecordingLimiter()
        workflow = _RecordingLimiter()
        mcp = FastMCP("test")
        tools = register_workflow_tools(
            mcp,
            client,
            audit,
            read,
            inspector,
            sanitizer,
            workflow_limiter=workflow,
        )

        await tools["comfyui_list_workflow_slots"](workflow=json.dumps(API_WORKFLOW))
        await tools["comfyui_diff_workflows"](
            left=json.dumps(API_WORKFLOW), right=json.dumps(API_WORKFLOW)
        )
        assert read.calls == ["list_workflow_slots", "diff_workflows"]
        assert workflow.calls == []

        await tools["comfyui_set_workflow_slots"](
            workflow=json.dumps(API_WORKFLOW), overrides=json.dumps({"1:steps": 50})
        )
        await tools["comfyui_repair_workflow"](
            workflow=json.dumps(API_WORKFLOW),
            validation=json.dumps({"valid": True, "errors": []}),
            fixes=json.dumps([]),
        )
        assert workflow.calls == ["set_workflow_slots", "repair_workflow"]

    async def test_tools_do_not_duplicate_modify_workflow(self, components):
        tools = _register(components)
        new_tools = [
            "comfyui_list_workflow_slots",
            "comfyui_set_workflow_slots",
            "comfyui_diff_workflows",
            "comfyui_repair_workflow",
        ]
        for name in new_tools:
            assert name in tools
            assert tools[name] is not tools["comfyui_modify_workflow"]

        # The slot/edit tools take addresses, not a node-operation array.
        assert "overrides" in inspect.signature(tools["comfyui_set_workflow_slots"]).parameters
        assert "operations" not in inspect.signature(tools["comfyui_set_workflow_slots"]).parameters
        assert "left" in inspect.signature(tools["comfyui_diff_workflows"]).parameters
        assert "fixes" in inspect.signature(tools["comfyui_repair_workflow"]).parameters
