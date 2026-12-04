"""Tests for canonical workflow slot addressing (#284, AC1 and AC6)."""

from __future__ import annotations

import copy

import pytest

from comfyui_mcp.workflow import diff as diff_module
from comfyui_mcp.workflow.slots import (
    MAX_SUBGRAPH_DEPTH,
    apply_overrides,
    detect_format,
    list_slots,
)
from comfyui_mcp.workflow.types import WorkflowAddress


def api_workflow() -> dict:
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
        "6": {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": "a cat", "clip": ["4", 1]},
        },
        "7": {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": "blurry", "clip": ["4", 1]},
        },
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
    """A UI export naming every widget (as the modern frontend does)."""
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


def _by_address(slots):
    return {(slot["address"].qualified_id(), slot["address"].field): slot for slot in slots}


class TestFormatDetection:
    def test_api_and_ui_detected(self):
        assert detect_format(api_workflow()) == "api"
        assert detect_format(ui_workflow()) == "ui"


class TestApiListing:
    def test_each_editable_input_has_address_value_and_type(self):
        slots = _by_address(list_slots(api_workflow()))

        text = slots[("6", "text")]
        assert text["class_type"] == "CLIPTextEncode"
        assert text["value"] == "a cat"
        assert text["value_type"] == "string"
        assert text["is_link"] is False
        assert text["address"] == WorkflowAddress(node_id="6", field="text", path=(), format="api")

        cfg = slots[("3", "cfg")]
        assert cfg["value"] == 7.5
        assert cfg["value_type"] == "number"

    def test_link_inputs_are_marked(self):
        slots = _by_address(list_slots(api_workflow()))

        clip = slots[("6", "clip")]
        assert clip["is_link"] is True
        assert clip["value_type"] == "link"
        assert clip["value"] == ["4", 1]

    def test_listing_does_not_mutate_input(self):
        workflow = api_workflow()
        before = copy.deepcopy(workflow)
        list_slots(workflow)
        assert workflow == before


class TestUiListing:
    def test_ui_matches_api_addresses(self):
        api_slots = _by_address(list_slots(api_workflow()))
        ui_slots = _by_address(list_slots(ui_workflow()))

        assert set(api_slots) == set(ui_slots)
        for key, api_slot in api_slots.items():
            ui_slot = ui_slots[key]
            assert ui_slot["class_type"] == api_slot["class_type"]
            assert ui_slot["is_link"] is api_slot["is_link"]
            if not api_slot["is_link"]:
                assert ui_slot["value"] == api_slot["value"]
                assert ui_slot["value_type"] == api_slot["value_type"]

    def test_ui_links_are_marked(self):
        slots = _by_address(list_slots(ui_workflow()))
        model = slots[("3", "model")]
        assert model["is_link"] is True
        assert model["value"] == 1  # the export's raw link id
        assert model["value_type"] == "link"

    def test_unnamed_widgets_get_stable_positional_fields(self):
        workflow = ui_workflow()
        ksampler = next(node for node in workflow["nodes"] if node["id"] == 3)
        # Real exports only name widgets that were converted to inputs.
        ksampler["inputs"] = [entry for entry in ksampler["inputs"] if "widget" not in entry]

        slots = _by_address(list_slots(workflow))
        assert slots[("3", "widgets_values.0")]["value"] == 42
        assert slots[("3", "widgets_values.1")]["value"] == 20
        # Linked sockets keep their names.
        assert slots[("3", "model")]["is_link"] is True


class TestCopyOnWrite:
    def test_api_override_edits_copy_only(self):
        workflow = api_workflow()
        before = copy.deepcopy(workflow)

        result, diff = apply_overrides(
            workflow,
            [{"address": {"node_id": "6", "field": "text"}, "value": "a dog"}],
        )

        assert workflow == before
        assert result is not workflow
        assert result["6"]["inputs"]["text"] == "a dog"
        assert diff["count"] == 1
        change = diff["changes"][0]
        assert change["old"] == "a cat"
        assert change["new"] == "a dog"
        assert change["address"].qualified_id() == "6"

    def test_ui_override_edits_widget_and_keeps_links(self):
        workflow = ui_workflow()
        before = copy.deepcopy(workflow)

        result, diff = apply_overrides(
            workflow,
            [(WorkflowAddress(node_id="6", field="text", format="ui"), "a dog")],
        )

        assert workflow == before
        assert result["nodes"][3]["widgets_values"] == ["a dog"]
        assert result["links"] == workflow["links"]
        assert diff["changes"][0]["old"] == "a cat"
        assert diff["changes"][0]["new"] == "a dog"

    def test_positional_ui_override_with_schema(self):
        workflow = ui_workflow()
        ksampler = next(node for node in workflow["nodes"] if node["id"] == 3)
        ksampler["inputs"] = [entry for entry in ksampler["inputs"] if "widget" not in entry]

        result, _ = apply_overrides(
            workflow,
            [{"address": {"node_id": "3", "field": "steps"}, "value": 30}],
            widget_names={
                "KSampler": ["seed", "steps", "cfg", "sampler_name", "scheduler", "denoise"]
            },
        )

        assert result["nodes"][0]["widgets_values"][1] == 30


class TestInvalidOverrides:
    def test_unknown_field_is_named_and_input_untouched(self):
        workflow = api_workflow()
        before = copy.deepcopy(workflow)

        with pytest.raises(ValueError, match="6:nope"):
            apply_overrides(
                workflow,
                [{"address": {"node_id": "6", "field": "nope"}, "value": "x"}],
            )

        assert workflow == before

    def test_link_input_cannot_be_overridden(self):
        workflow = api_workflow()
        before = copy.deepcopy(workflow)

        with pytest.raises(ValueError, match="link input"):
            apply_overrides(
                workflow,
                [{"address": {"node_id": "6", "field": "clip"}, "value": "x"}],
            )

        assert workflow == before

    def test_mapping_override_requires_value(self):
        workflow = api_workflow()
        before = copy.deepcopy(workflow)

        with pytest.raises(ValueError, match="6:text"):
            apply_overrides(
                workflow,
                [{"address": {"node_id": "6", "field": "text"}}],
            )

        assert workflow == before

    def test_mapping_override_rejects_unknown_keys(self):
        workflow = api_workflow()
        before = copy.deepcopy(workflow)

        with pytest.raises(ValueError, match="6:text"):
            apply_overrides(
                workflow,
                [{"address": {"node_id": "6", "field": "text"}, "value": "x", "bogus": 1}],
            )

        assert workflow == before

    @pytest.mark.parametrize("path", [123, {"nested": "path"}, 1.5])
    def test_malformed_path_is_rejected_and_names_the_address(self, path):
        workflow = api_workflow()
        before = copy.deepcopy(workflow)

        with pytest.raises(ValueError, match=r"6:text.*path must be"):
            apply_overrides(
                workflow,
                [{"address": {"node_id": "6", "field": "text", "path": path}, "value": "x"}],
            )

        assert workflow == before

    def test_none_path_is_treated_as_no_path(self):
        workflow = api_workflow()

        result, diff = apply_overrides(
            workflow,
            [{"address": {"node_id": "6", "field": "text", "path": None}, "value": "a dog"}],
        )

        assert result["6"]["inputs"]["text"] == "a dog"
        assert diff["changes"][0]["address"].path == ()


def test_diff_reuses_the_public_subgraph_depth_constant():
    assert diff_module.MAX_SUBGRAPH_DEPTH is MAX_SUBGRAPH_DEPTH


def subgraph_ui_workflow() -> dict:
    return {
        "nodes": [
            {
                "id": 105,
                "type": "sg-uuid",
                "inputs": [],
                "widgets_values": [],
            }
        ],
        "links": [],
        "definitions": {
            "subgraphs": [
                {
                    "id": "sg-uuid",
                    "name": "Prompt Macro",
                    "nodes": [
                        {
                            "id": 11,
                            "type": "CLIPTextEncode",
                            "inputs": [
                                _link("clip", 9, "CLIP"),
                                _widget("text"),
                            ],
                            "widgets_values": ["hello"],
                        }
                    ],
                    "links": [[9, 1, 0, 11, 0, "CLIP"]],
                }
            ]
        },
    }


class TestSubgraphs:
    def test_interior_slots_use_qualified_ids(self):
        slots = list_slots(subgraph_ui_workflow())
        qualified = {slot["address"].qualified_id() for slot in slots}

        assert "105:11" in qualified
        text = next(
            slot
            for slot in slots
            if slot["address"].qualified_id() == "105:11" and slot["address"].field == "text"
        )
        assert text["value"] == "hello"
        assert text["address"].path == ("105",)
        assert text["address"].node_id == "11"

    def test_definitions_block_unchanged_by_listing(self):
        workflow = subgraph_ui_workflow()
        before = copy.deepcopy(workflow["definitions"])

        list_slots(workflow)

        assert workflow["definitions"] == before

    def test_subgraph_override_round_trips(self):
        workflow = subgraph_ui_workflow()
        before = copy.deepcopy(workflow)

        result, diff = apply_overrides(
            workflow,
            [{"address": {"qualified_id": "105:11", "field": "text"}, "value": "bye"}],
        )

        assert workflow == before
        changed = result["definitions"]["subgraphs"][0]["nodes"][0]
        assert changed["widgets_values"] == ["bye"]
        assert result["definitions"]["subgraphs"][0]["id"] == "sg-uuid"
        assert diff["changes"][0]["address"].qualified_id() == "105:11"

    def test_api_inline_subgraph_is_qualified(self):
        workflow = {
            "105": {
                "class_type": "Subgraph",
                "inputs": {
                    "subgraph": {"11": {"class_type": "CLIPTextEncode", "inputs": {"text": "hi"}}}
                },
            }
        }

        slots = _by_address(list_slots(workflow))
        assert ("105:11", "text") in slots
        assert ("105", "subgraph") not in slots

        result, _ = apply_overrides(
            workflow,
            [{"address": {"qualified_id": "105:11", "field": "text"}, "value": "bye"}],
        )
        assert result["105"]["inputs"]["subgraph"]["11"]["inputs"]["text"] == "bye"
        assert workflow["105"]["inputs"]["subgraph"]["11"]["inputs"]["text"] == "hi"

    def test_flattened_api_subgraph_addressed_by_qualified_id(self):
        workflow = {
            "105:11": {
                "class_type": "CLIPTextEncode",
                "inputs": {"text": "hi"},
            }
        }
        before = copy.deepcopy(workflow)

        slots = _by_address(list_slots(workflow))
        assert ("105:11", "text") in slots

        result, diff = apply_overrides(
            workflow,
            [{"address": {"qualified_id": "105:11", "field": "text"}, "value": "bye"}],
        )

        assert workflow == before
        assert result["105:11"]["inputs"]["text"] == "bye"
        assert diff["changes"][0]["address"].qualified_id() == "105:11"

    def test_subgraph_name_colliding_with_node_type_is_not_an_instance(self):
        workflow = {
            "nodes": [
                {
                    "id": 3,
                    "type": "KSampler",
                    "inputs": [_widget("seed")],
                    "widgets_values": [42],
                },
                {"id": 105, "type": "sg-uuid", "inputs": [], "widgets_values": []},
            ],
            "links": [],
            "definitions": {
                "subgraphs": [
                    {
                        "id": "sg-uuid",
                        "name": "KSampler",
                        "nodes": [
                            {
                                "id": 11,
                                "type": "CLIPTextEncode",
                                "inputs": [_widget("text")],
                                "widgets_values": ["hello"],
                            }
                        ],
                        "links": [],
                    }
                ]
            },
        }

        qualified = {slot["address"].qualified_id() for slot in list_slots(workflow)}

        # The real KSampler node is not a subgraph instance even though a
        # subgraph is named "KSampler"; only the actual instance recurses.
        assert "3:11" not in qualified
        assert "105:11" in qualified
