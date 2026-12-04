"""Tests for structural workflow diffing (#285, AC3 and AC5)."""

from __future__ import annotations

import copy

from comfyui_mcp.workflow.diff import diff_workflows


def api_workflow() -> dict:
    """A small API-format graph used by the diff tests."""
    return {
        "3": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["4", 0],
                "positive": ["6", 0],
                "negative": ["7", 0],
                "latent_image": ["5", 0],
                "seed": 42,
                "steps": 20,
                "cfg": 7.5,
                "sampler_name": "euler",
                "scheduler": "normal",
                "denoise": 1.0,
            },
        },
        "4": {
            "class_type": "CheckpointLoaderSimple",
            "inputs": {"ckpt_name": "sd_xl.safetensors"},
        },
        "5": {
            "class_type": "EmptyLatentImage",
            "inputs": {"width": 512, "height": 512, "batch_size": 1},
        },
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "a cat", "clip": ["4", 1]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"text": "blurry", "clip": ["4", 1]}},
        "8": {
            "class_type": "SaveImage",
            "inputs": {"filename_prefix": "ComfyUI", "images": ["3", 0]},
        },
    }


def _widget(name: str, link: int | None = None) -> dict:
    return {"name": name, "type": "*", "widget": {"name": name}, "link": link}


def _link(name: str, link: int, type_: str) -> dict:
    return {"name": name, "type": type_, "link": link}


def ui_workflow() -> dict:
    return {
        "last_node_id": 8,
        "last_link_id": 7,
        "nodes": [
            {
                "id": 3,
                "type": "KSampler",
                "inputs": [
                    _link("model", 1, "MODEL"),
                    _link("positive", 2, "CONDITIONING"),
                    _link("negative", 3, "CONDITIONING"),
                    _link("latent_image", 4, "LATENT"),
                    _widget("seed"),
                    _widget("steps"),
                    _widget("cfg"),
                    _widget("sampler_name"),
                    _widget("scheduler"),
                    _widget("denoise"),
                ],
                "widgets_values": [42, 20, 7.5, "euler", "normal", 1.0],
            },
            {
                "id": 4,
                "type": "CheckpointLoaderSimple",
                "inputs": [_widget("ckpt_name")],
                "widgets_values": ["sd_xl.safetensors"],
            },
            {
                "id": 5,
                "type": "EmptyLatentImage",
                "inputs": [_widget("width"), _widget("height"), _widget("batch_size")],
                "widgets_values": [512, 512, 1],
            },
            {
                "id": 6,
                "type": "CLIPTextEncode",
                "inputs": [_link("clip", 6, "CLIP"), _widget("text")],
                "widgets_values": ["a cat"],
            },
            {
                "id": 7,
                "type": "CLIPTextEncode",
                "inputs": [_link("clip", 7, "CLIP"), _widget("text")],
                "widgets_values": ["blurry"],
            },
            {
                "id": 8,
                "type": "SaveImage",
                "inputs": [_link("images", 5, "IMAGE"), _widget("filename_prefix")],
                "widgets_values": ["ComfyUI"],
            },
        ],
        "links": [
            [1, 4, 0, 3, 0, "MODEL"],
            [2, 6, 0, 3, 1, "CONDITIONING"],
            [3, 7, 0, 3, 2, "CONDITIONING"],
            [4, 5, 0, 3, 3, "LATENT"],
            [5, 3, 0, 8, 0, "IMAGE"],
            [6, 4, 1, 6, 0, "CLIP"],
            [7, 4, 1, 7, 0, "CLIP"],
        ],
        "groups": [],
        "config": {},
        "extra": {"ds": {"scale": 1.0, "offset": [0, 0]}},
        "version": 0.4,
    }


class TestNoFalsePositives:
    def test_identical_workflows_have_no_changes(self):
        diff = diff_workflows(api_workflow(), api_workflow())

        assert diff == {
            "added_nodes": [],
            "removed_nodes": [],
            "changed_inputs": [],
            "changed_links": [],
            "has_changes": False,
        }

    def test_key_and_node_order_do_not_matter(self):
        left = api_workflow()
        right = api_workflow()
        right = {node_id: right[node_id] for node_id in reversed(list(right))}
        for node in right.values():
            node["inputs"] = {field: node["inputs"][field] for field in reversed(node["inputs"])}

        diff = diff_workflows(left, right)

        assert diff["has_changes"] is False

    def test_untouched_nodes_never_appear(self):
        right = copy.deepcopy(api_workflow())
        right["3"]["inputs"]["seed"] = 7

        diff = diff_workflows(api_workflow(), right)

        assert [change["node_id"] for change in diff["changed_inputs"]] == ["3"]
        assert diff["added_nodes"] == []
        assert diff["removed_nodes"] == []
        assert diff["changed_links"] == []

    def test_comparing_a_workflow_with_itself_mutates_neither(self):
        workflow = api_workflow()
        before = copy.deepcopy(workflow)

        diff_workflows(workflow, workflow)

        assert workflow == before

    def test_diff_needs_no_live_client(self):
        # Both documents are plain snapshots; no client argument exists.
        diff = diff_workflows(
            {"1": {"class_type": "A", "inputs": {}}}, {"1": {"class_type": "A", "inputs": {}}}
        )

        assert diff["has_changes"] is False


class TestNodes:
    def test_added_and_removed_nodes_report_ids_and_classes(self):
        left = api_workflow()
        right = api_workflow()
        del right["7"]
        right["9"] = {"class_type": "Note", "inputs": {"text": "hello"}}

        diff = diff_workflows(left, right)

        assert diff["removed_nodes"] == [
            {"node_id": "7", "path": [], "class_type": "CLIPTextEncode"}
        ]
        assert diff["added_nodes"] == [{"node_id": "9", "path": [], "class_type": "Note"}]
        # Inputs of added/removed nodes are not reported a second time.
        assert diff["changed_inputs"] == []
        assert diff["changed_links"] == []

    def test_node_with_no_inputs_is_still_detected(self):
        right = api_workflow()
        right["10"] = {"class_type": "PrimitiveNode", "inputs": {}}

        diff = diff_workflows(api_workflow(), right)

        assert diff["added_nodes"] == [{"node_id": "10", "path": [], "class_type": "PrimitiveNode"}]

    def test_reused_id_with_new_class_is_remove_plus_add(self):
        right = copy.deepcopy(api_workflow())
        right["7"] = {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["4", 1]}}

        diff = diff_workflows(api_workflow(), right)

        assert [node["node_id"] for node in diff["removed_nodes"]] == ["7"]
        assert [node["node_id"] for node in diff["added_nodes"]] == ["7"]
        assert diff["changed_inputs"] == []
        assert diff["changed_links"] == []


class TestInputs:
    def test_changed_value_is_addressed_by_node_and_field(self):
        right = copy.deepcopy(api_workflow())
        right["3"]["inputs"]["seed"] = 7
        right["6"]["inputs"]["text"] = "a dog"

        diff = diff_workflows(api_workflow(), right)

        assert diff["changed_inputs"] == [
            {
                "node_id": "3",
                "field": "seed",
                "path": [],
                "class_type": "KSampler",
                "old": 42,
                "new": 7,
                "old_present": True,
                "new_present": True,
            },
            {
                "node_id": "6",
                "field": "text",
                "path": [],
                "class_type": "CLIPTextEncode",
                "old": "a cat",
                "new": "a dog",
                "old_present": True,
                "new_present": True,
            },
        ]

    def test_added_field_on_shared_node_is_reported(self):
        left = copy.deepcopy(api_workflow())
        del left["5"]["inputs"]["batch_size"]
        right = copy.deepcopy(api_workflow())
        right["5"]["inputs"]["batch_size"] = 4

        diff = diff_workflows(left, right)

        assert diff["changed_inputs"] == [
            {
                "node_id": "5",
                "field": "batch_size",
                "path": [],
                "class_type": "EmptyLatentImage",
                "old": None,
                "new": 4,
                "old_present": False,
                "new_present": True,
            }
        ]

    def test_boolean_is_not_equal_to_integer(self):
        left = {"1": {"class_type": "Toggle", "inputs": {"on": 1}}}
        right = {"1": {"class_type": "Toggle", "inputs": {"on": True}}}

        diff = diff_workflows(left, right)

        assert len(diff["changed_inputs"]) == 1
        assert diff["changed_inputs"][0]["old"] == 1
        assert diff["changed_inputs"][0]["new"] is True

    def test_nested_boolean_is_not_equal_to_integer(self):
        left = {"1": {"class_type": "Toggle", "inputs": {"on": [1]}}}
        right = {"1": {"class_type": "Toggle", "inputs": {"on": [True]}}}

        diff = diff_workflows(left, right)

        assert len(diff["changed_inputs"]) == 1
        assert diff["changed_inputs"][0]["old"] == [1]
        assert diff["changed_inputs"][0]["new"] == [True]

    def test_nested_list_and_dict_payload_changes_are_detected(self):
        left = {"1": {"class_type": "Payload", "inputs": {"data": {"a": [1, {"b": 2}]}}}}
        right = {"1": {"class_type": "Payload", "inputs": {"data": {"a": [1, {"b": 3}]}}}}

        diff = diff_workflows(left, right)

        assert len(diff["changed_inputs"]) == 1
        assert diff["changed_inputs"][0]["field"] == "data"

    def test_equal_nested_payloads_are_not_a_change(self):
        left = {"1": {"class_type": "Payload", "inputs": {"data": {"a": [1, {"b": 2}]}}}}
        right = copy.deepcopy(left)

        assert diff_workflows(left, right)["has_changes"] is False


class TestLinks:
    def test_changed_link_source_is_reported_by_node_id(self):
        left = api_workflow()
        right = copy.deepcopy(left)
        right["3"]["inputs"]["positive"] = ["8", 0]

        diff = diff_workflows(left, right)

        assert diff["changed_inputs"] == []
        assert diff["changed_links"] == [
            {
                "node_id": "3",
                "field": "positive",
                "path": [],
                "class_type": "KSampler",
                "old": ["6", 0],
                "new": ["8", 0],
                "old_link": {"node_id": "6", "slot": 0},
                "new_link": {"node_id": "8", "slot": 0},
                "old_present": True,
                "new_present": True,
            }
        ]

    def test_link_replaced_by_value_is_reported_as_a_link_change(self):
        left = api_workflow()
        right = copy.deepcopy(left)
        right["8"]["inputs"]["images"] = None

        diff = diff_workflows(left, right)

        assert diff["changed_inputs"] == []
        (change,) = diff["changed_links"]
        assert change["old_link"] == {"node_id": "3", "slot": 0}
        assert change["new_link"] is None
        assert change["new"] is None
        assert change["new_present"] is True

    def test_ui_link_id_reordering_is_not_a_change(self):
        left = ui_workflow()
        right = copy.deepcopy(left)

        remap = {
            1: 101,
            2: 102,
            3: 103,
            4: 104,
            5: 105,
            6: 106,
            7: 107,
        }
        for entry in right["links"]:
            entry[0] = remap[entry[0]]
        for node in right["nodes"]:
            for entry in node["inputs"]:
                if entry.get("link") is not None:
                    entry["link"] = remap[entry["link"]]

        assert diff_workflows(left, right)["has_changes"] is False

    def test_ui_link_retarget_is_reported_with_origin_node(self):
        left = ui_workflow()
        right = copy.deepcopy(left)
        # Node 3's positive input (link id 2) now originates at node 7 slot 0.
        right["links"][1] = [2, 7, 0, 3, 1, "CONDITIONING"]

        diff = diff_workflows(left, right)

        (change,) = diff["changed_links"]
        assert change["node_id"] == "3"
        assert change["field"] == "positive"
        assert change["old_link"] == {"node_id": "6", "slot": 0}
        assert change["new_link"] == {"node_id": "7", "slot": 0}

    def test_distinct_malformed_ui_links_are_reported(self):
        def workflow_with(link_value):
            return {
                "nodes": [
                    {
                        "id": 1,
                        "type": "Note",
                        "inputs": [{"name": "text", "type": "*", "link": link_value}],
                        "widgets_values": [],
                    }
                ],
                "links": [],
            }

        left = workflow_with("malformed-a")
        right = workflow_with("malformed-b")

        diff = diff_workflows(left, right)

        (change,) = diff["changed_links"]
        assert change["old_link"] == {"node_id": None, "slot": None, "raw": "malformed-a"}
        assert change["new_link"] == {"node_id": None, "slot": None, "raw": "malformed-b"}

    def test_same_malformed_ui_link_is_not_a_change(self):
        def workflow_with(link_value):
            return {
                "nodes": [
                    {
                        "id": 1,
                        "type": "Note",
                        "inputs": [{"name": "text", "type": "*", "link": link_value}],
                        "widgets_values": [],
                    }
                ],
                "links": [],
            }

        left = workflow_with("malformed-a")
        right = workflow_with("malformed-a")

        assert diff_workflows(left, right)["has_changes"] is False


class TestUiWidgets:
    def test_ui_widget_value_change(self):
        right = copy.deepcopy(ui_workflow())
        right["nodes"][0]["widgets_values"][0] = 7

        diff = diff_workflows(ui_workflow(), right)

        assert diff["changed_inputs"] == [
            {
                "node_id": "3",
                "field": "seed",
                "path": [],
                "class_type": "KSampler",
                "old": 42,
                "new": 7,
                "old_present": True,
                "new_present": True,
            }
        ]
        assert diff["changed_links"] == []


class TestSubgraphs:
    def _nested(self) -> dict:
        return {
            "105": {
                "class_type": "WorkflowSubgraph",
                "inputs": {
                    "subgraph": {
                        "11": {"class_type": "CLIPTextEncode", "inputs": {"text": "a cat"}}
                    }
                },
            },
            "8": {"class_type": "SaveImage", "inputs": {"images": ["105:11", 0]}},
        }

    def test_interior_changes_are_addressed_with_the_instance_path(self):
        left = self._nested()
        right = copy.deepcopy(left)
        right["105"]["inputs"]["subgraph"]["11"]["inputs"]["text"] = "a dog"

        diff = diff_workflows(left, right)

        assert diff["changed_inputs"] == [
            {
                "node_id": "105:11",
                "field": "text",
                "path": ["105"],
                "class_type": "CLIPTextEncode",
                "old": "a cat",
                "new": "a dog",
                "old_present": True,
                "new_present": True,
            }
        ]

    def test_interior_nodes_are_diffed_by_qualified_id(self):
        left = self._nested()
        right = copy.deepcopy(left)
        del right["105"]["inputs"]["subgraph"]["11"]

        diff = diff_workflows(left, right)

        assert diff["removed_nodes"] == [
            {"node_id": "105:11", "path": ["105"], "class_type": "CLIPTextEncode"}
        ]
