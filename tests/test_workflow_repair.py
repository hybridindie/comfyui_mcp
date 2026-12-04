"""Tests for allowlisted workflow repair (#285, AC4 and AC5)."""

from __future__ import annotations

import copy

import pytest

from comfyui_mcp.workflow.repair import repair_workflow
from comfyui_mcp.workflow.validation import input_default, required_inputs


def object_info() -> dict:
    return {
        "KSampler": {
            "input": {
                "required": {
                    "seed": ["INT", {"default": 0}],
                    "steps": ["INT", {"default": 20}],
                    "cfg": ["FLOAT", {"default": 7.0}],
                },
                "optional": {},
            }
        },
        "CheckpointLoaderSimple": {
            "input": {
                "required": {
                    "ckpt_name": [["sd_xl.safetensors"], {"default": "sd_xl.safetensors"}]
                },
            }
        },
        "EmptyLatentImage": {
            "input": {
                "required": {
                    "width": ["INT", {"default": 512}],
                    "height": ["INT", {"default": 512}],
                }
            }
        },
        "NoDefaultNode": {"input": {"required": {"seed": ["INT", {}]}}},
        "OldLoader": {"input": {"required": {}}},
        "NewLoader": {"input": {"required": {}}},
    }


def workflow() -> dict:
    return {
        "3": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["4", 0],
                "latent_image": ["5", 0],
                "steps": 20,
                "cfg": 7.5,
            },
        },
        "4": {
            "class_type": "CheckpointLoaderSimple",
            "inputs": {"ckpt_name": "sd_xl.safetensors"},
        },
        "5": {
            "class_type": "EmptyLatentImage",
            "inputs": {"width": 512, "height": 512},
        },
    }


# ---------------------------------------------------------------------------
# missing_required_input
# ---------------------------------------------------------------------------


def test_missing_required_input_applies_advertised_default() -> None:
    wf = workflow()
    original = copy.deepcopy(wf)
    verdict = {"valid": True, "errors": [], "warnings": []}
    seen: list[dict] = []

    result = repair_workflow(
        wf,
        {"valid": False, "errors": ["Node '3': missing input 'seed'"]},
        [{"code": "missing_required_input", "node_id": "3", "field": "seed"}],
        object_info=object_info(),
        validator=lambda doc: seen.append(doc) or verdict,
    )

    assert result["workflow"]["3"]["inputs"]["seed"] == 0
    assert wf == original, "caller workflow must not be mutated"
    assert result["applied"] == [
        {"code": "missing_required_input", "node_id": "3", "field": "seed", "old": None, "new": 0}
    ]
    assert result["unfixable"] == []
    assert result["validation"] is verdict
    assert seen and seen[0] is result["workflow"]
    assert result["diff"]["changed_inputs"] == [
        {"node_id": "3", "field": "seed", "old": None, "new": 0}
    ]
    assert result["diff"]["added_nodes"] == []
    assert result["diff"]["removed_nodes"] == []


def test_incoming_validation_is_recorded_as_provenance() -> None:
    incoming = {"valid": False, "errors": ["Node '3': missing input 'seed'"]}
    verdict = {"valid": True, "errors": [], "warnings": []}

    result = repair_workflow(
        workflow(),
        incoming,
        [{"code": "missing_required_input", "node_id": "3", "field": "seed"}],
        object_info=object_info(),
        validator=lambda doc: verdict,
    )

    assert result["input_validation"] == incoming
    assert result["validation"] is verdict
    assert result["input_validation"] is not result["validation"]


def test_missing_required_input_without_advertised_default_is_unfixable() -> None:
    wf = {"1": {"class_type": "NoDefaultNode", "inputs": {}}}
    result = repair_workflow(
        wf,
        None,
        [{"code": "missing_required_input", "node_id": "1", "field": "seed"}],
        object_info=object_info(),
    )

    assert result["workflow"] == wf
    assert result["applied"] == []
    assert result["unfixable"][0]["reason"] == "'NoDefaultNode.seed' has no advertised default"


def test_missing_required_input_rejects_field_that_is_not_required() -> None:
    result = repair_workflow(
        workflow(),
        None,
        [{"code": "missing_required_input", "node_id": "3", "field": "not_a_field"}],
        object_info=object_info(),
    )
    assert result["applied"] == []
    assert "not a required input" in result["unfixable"][0]["reason"]


def test_missing_required_input_rejects_field_that_already_exists() -> None:
    result = repair_workflow(
        workflow(),
        None,
        [{"code": "missing_required_input", "node_id": "3", "field": "steps"}],
        object_info=object_info(),
    )
    assert result["applied"] == []
    assert result["unfixable"][0]["reason"] == "input 'steps' is already present"


# ---------------------------------------------------------------------------
# dangling_link
# ---------------------------------------------------------------------------


def test_dangling_link_removed_and_default_restored() -> None:
    wf = workflow()
    wf["4"]["inputs"]["ckpt_name"] = ["99", 0]

    result = repair_workflow(
        wf,
        None,
        [{"code": "dangling_link", "node_id": "4", "field": "ckpt_name"}],
        object_info=object_info(),
    )

    assert result["workflow"]["4"]["inputs"]["ckpt_name"] == "sd_xl.safetensors"
    assert result["applied"] == [
        {
            "code": "dangling_link",
            "node_id": "4",
            "field": "ckpt_name",
            "old": ["99", 0],
            "new": "sd_xl.safetensors",
        }
    ]
    assert result["diff"]["changed_links"] == [
        {
            "node_id": "4",
            "field": "ckpt_name",
            "old": ["99", 0],
            "new": "sd_xl.safetensors",
        }
    ]


def test_changed_inputs_and_changed_links_are_independent_objects() -> None:
    wf = workflow()
    wf["4"]["inputs"]["ckpt_name"] = ["99", 0]

    result = repair_workflow(
        wf,
        None,
        [{"code": "dangling_link", "node_id": "4", "field": "ckpt_name"}],
        object_info=object_info(),
    )

    changed_input = result["diff"]["changed_inputs"][0]
    changed_link = result["diff"]["changed_links"][0]
    assert changed_input == changed_link

    changed_input["field"] = "mutated"
    assert changed_link["field"] == "ckpt_name"


def test_link_to_existing_node_is_not_dangling() -> None:
    result = repair_workflow(
        workflow(),
        None,
        [{"code": "dangling_link", "node_id": "3", "field": "latent_image"}],
        object_info=object_info(),
    )
    assert result["applied"] == []
    assert "exists, so the link is not dangling" in result["unfixable"][0]["reason"]


def test_dangling_link_without_default_is_unfixable() -> None:
    wf = {"1": {"class_type": "NoDefaultNode", "inputs": {"seed": ["99", 0]}}}
    result = repair_workflow(
        wf,
        None,
        [{"code": "dangling_link", "node_id": "1", "field": "seed"}],
        object_info=object_info(),
    )
    assert result["workflow"] == wf
    assert result["unfixable"][0]["reason"].endswith("no advertised default to restore")


def test_dangling_link_requires_a_link_value() -> None:
    result = repair_workflow(
        workflow(),
        None,
        [{"code": "dangling_link", "node_id": "3", "field": "steps"}],
        object_info=object_info(),
    )
    assert result["applied"] == []
    assert result["unfixable"][0]["reason"] == "input 'steps' is not a link"


# ---------------------------------------------------------------------------
# node_replacement
# ---------------------------------------------------------------------------


def test_node_replacement_applies_when_it_matches_the_server_map() -> None:
    wf = {"1": {"class_type": "OldLoader", "inputs": {}}}
    result = repair_workflow(
        wf,
        None,
        [{"code": "node_replacement", "node_id": "1", "replacement": "NewLoader"}],
        node_replacements={"OldLoader": "NewLoader"},
    )
    assert result["workflow"]["1"]["class_type"] == "NewLoader"
    assert wf["1"]["class_type"] == "OldLoader"
    assert result["applied"][0]["old"] == "OldLoader"
    assert result["applied"][0]["new"] == "NewLoader"
    assert result["diff"]["changed_class_types"] == [
        {"node_id": "1", "old": "OldLoader", "new": "NewLoader"}
    ]


def test_node_replacement_that_disagrees_with_the_server_map_is_unfixable() -> None:
    wf = {"1": {"class_type": "OldLoader", "inputs": {}}}
    result = repair_workflow(
        wf,
        None,
        [{"code": "node_replacement", "node_id": "1", "replacement": "NewLoader"}],
        node_replacements={"OldLoader": "SomethingElse"},
    )
    assert result["workflow"] == wf
    assert result["applied"] == []
    assert "server replacement map" in result["unfixable"][0]["reason"]


def test_node_replacement_without_explicit_replacement_is_unfixable() -> None:
    result = repair_workflow(
        workflow(),
        None,
        [{"code": "node_replacement", "node_id": "4"}],
    )
    assert result["applied"] == []
    assert result["unfixable"][0]["reason"] == "fix requires a 'replacement' class_type"


# ---------------------------------------------------------------------------
# Allowlist, addressing, and no-op behaviour
# ---------------------------------------------------------------------------


def test_unknown_fix_code_is_reported_not_guessed() -> None:
    wf = workflow()
    result = repair_workflow(
        wf,
        None,
        [{"code": "delete_everything", "node_id": "3", "field": "steps"}],
        object_info=object_info(),
    )
    assert result["workflow"] == wf
    assert result["applied"] == []
    assert result["unfixable"][0]["code"] == "delete_everything"
    assert result["unfixable"][0]["reason"] == "unknown fix code 'delete_everything'"


def test_malformed_fix_is_reported_not_applied() -> None:
    result = repair_workflow(workflow(), None, [42], object_info=object_info())  # type: ignore[list-item]
    assert result["applied"] == []
    assert result["unfixable"][0]["reason"] == "fix must be a mapping"


def test_missing_node_is_unfixable() -> None:
    result = repair_workflow(
        workflow(),
        None,
        [{"code": "missing_required_input", "node_id": "999", "field": "seed"}],
        object_info=object_info(),
    )
    assert result["applied"] == []
    assert result["unfixable"][0]["reason"] == "node '999' not found"


def test_flattened_subgraph_node_is_addressed_by_qualified_id() -> None:
    wf = {"105:11": {"class_type": "KSampler", "inputs": {"steps": 20}}}
    result = repair_workflow(
        wf,
        None,
        [{"code": "missing_required_input", "node_id": "11", "path": ["105"], "field": "seed"}],
        object_info=object_info(),
    )
    assert result["workflow"]["105:11"]["inputs"]["seed"] == 0
    assert result["applied"][0]["node_id"] == "105:11"


def test_no_fixes_returns_a_deep_copy_with_an_empty_diff() -> None:
    wf = workflow()
    result = repair_workflow(wf, None, [], object_info=object_info())
    assert result["workflow"] == wf
    assert result["workflow"] is not wf
    assert result["workflow"]["3"] is not wf["3"]
    assert result["diff"] == {
        "added_nodes": [],
        "removed_nodes": [],
        "changed_inputs": [],
        "changed_links": [],
        "changed_class_types": [],
    }
    assert result["validation"] is None


def test_repair_works_offline_from_object_info_alone() -> None:
    """AC5: no client is accepted or needed anywhere in the repair path."""
    result = repair_workflow(
        workflow(),
        {"valid": False},
        [{"code": "missing_required_input", "node_id": "3", "field": "seed"}],
        object_info=object_info(),
    )
    assert result["validation"] is None
    assert result["workflow"]["3"]["inputs"]["seed"] == 0


# ---------------------------------------------------------------------------
# validation helpers
# ---------------------------------------------------------------------------


def test_required_inputs_exposes_the_snapshot_specs() -> None:
    required = required_inputs("KSampler", object_info())
    assert set(required) == {"seed", "steps", "cfg"}
    assert required["seed"][1]["default"] == 0
    assert required_inputs("Unknown", object_info()) == {}
    assert required_inputs("KSampler", None) == {}


def test_input_default_reads_required_and_optional_fields() -> None:
    info = object_info()
    info["OptionalNode"] = {"input": {"optional": {"scale": ["FLOAT", {"default": 1.5}]}}}
    assert input_default("KSampler", "seed", info) == (True, 0)
    assert input_default("OptionalNode", "scale", info) == (True, 1.5)
    assert input_default("NoDefaultNode", "seed", info) == (False, None)
    assert input_default("KSampler", "nope", info) == (False, None)


@pytest.mark.parametrize("snapshot", [None, {}])
def test_input_default_handles_missing_snapshot(snapshot: dict | None) -> None:
    assert input_default("KSampler", "seed", snapshot) == (False, None)
