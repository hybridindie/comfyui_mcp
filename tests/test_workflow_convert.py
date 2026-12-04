"""Tests for UI-export -> API prompt conversion (#306)."""

from __future__ import annotations

import pytest

from comfyui_mcp.workflow.convert import ui_to_api
from tests.test_workflow_slots import api_workflow, ui_workflow


class TestUiToApi:
    def test_flat_ui_export_matches_api_graph(self):
        converted, warnings = ui_to_api(ui_workflow())

        assert converted == api_workflow()
        assert warnings == []

    def test_api_graph_passes_through(self):
        original = api_workflow()

        converted, warnings = ui_to_api(original)

        assert converted == original
        assert warnings == []

    def test_reroute_and_primitive_are_resolved(self):
        workflow = ui_workflow()
        # Insert a Reroute between the checkpoint CLIP output and node 6.
        workflow["nodes"].append(
            {
                "id": 9,
                "type": "Reroute",
                "inputs": [{"name": "", "type": "*", "link": 6}],
                "outputs": [{"name": "", "type": "CLIP", "links": [8]}],
            }
        )
        workflow["links"].append([8, 9, 0, 6, 0, "CLIP"])

        converted, warnings = ui_to_api(workflow)

        assert converted["6"]["inputs"]["clip"] == ["4", 1]
        assert warnings == []

    def test_muted_node_is_skipped_with_warning(self):
        workflow = ui_workflow()
        workflow["nodes"][-1]["mode"] = 2  # SaveImage

        converted, warnings = ui_to_api(workflow)

        assert "8" not in converted
        assert any("muted node" in warning for warning in warnings)

    def test_bypassed_node_is_rejected(self):
        workflow = ui_workflow()
        workflow["nodes"][-1]["mode"] = 4

        with pytest.raises(ValueError, match="bypassed"):
            ui_to_api(workflow)

    def test_ui_subgraph_is_rejected_with_clear_error(self):
        workflow = ui_workflow()
        workflow["definitions"] = {
            "subgraphs": [
                {
                    "id": "8e2b4d1c-0000-4000-8000-000000000001",
                    "name": "inner",
                    "nodes": [],
                    "links": [],
                }
            ]
        }
        workflow["nodes"].append(
            {
                "id": 10,
                "type": "8e2b4d1c-0000-4000-8000-000000000001",
                "inputs": [],
                "outputs": [],
                "widgets_values": [],
            }
        )

        with pytest.raises(ValueError, match="subgraph"):
            ui_to_api(workflow)
