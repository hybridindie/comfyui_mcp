"""Allowlisted workflow repair over an explicit fix list.

Repair never redesigns a graph: every change is named by the caller and must be
one of a small set of safe fix classes.  Missing defaults are looked up in an
``object_info`` snapshot, so repair works offline without a live client.

The returned document is always a deep copy; the caller's workflow is never
mutated.  A failed or unknown fix is reported as ``unfixable`` rather than
guessed at, and the result carries a structural diff plus a fresh validation
verdict when a validator is supplied.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterable, Mapping
from typing import Any, TypedDict

from comfyui_mcp.workflow.validation import (
    _is_link,
    _link_source,
    input_default,
    required_inputs,
)

# Fix classes this module is allowed to apply.  Any other code is reported as
# unfixable; the allowlist is the safety boundary, not a suggestion.
FIX_CODES = frozenset({"missing_required_input", "dangling_link", "node_replacement"})


class AppliedFix(TypedDict):
    """One fix that changed the workflow."""

    code: str
    node_id: str
    field: str | None
    old: Any
    new: Any


class UnfixableFix(TypedDict):
    """One fix that was not applied, with the reason it was refused."""

    code: str
    node_id: str | None
    field: str | None
    reason: str


class RepairResult(TypedDict):
    """Structured result from :func:`repair_workflow`."""

    workflow: dict[str, Any]
    applied: list[AppliedFix]
    unfixable: list[UnfixableFix]
    diff: dict[str, Any]
    validation: dict[str, Any] | None
    input_validation: dict[str, Any] | None


def repair_workflow(
    workflow: Mapping[str, Any],
    validation: Mapping[str, Any] | None,
    fixes: Iterable[Mapping[str, Any]],
    *,
    object_info: dict[str, Any] | None = None,
    node_replacements: Mapping[str, Any] | None = None,
    validator: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> RepairResult:
    """Apply the allowlisted ``fixes`` and return a fresh document.

    Each fix is a mapping with a ``code`` (one of :data:`FIX_CODES`), a
    ``node_id`` (or ``qualified_id``/``path`` for a flattened subgraph node),
    and the fields the code needs:

    ``missing_required_input``
        ``field`` names a required input the node omits.  The value is the
        default advertised by ``object_info``; no default means unfixable.
    ``dangling_link``
        ``field`` currently holds a link to a node that is not in the graph.
        The link is replaced by the field's advertised default.
    ``node_replacement``
        ``replacement`` (or ``value``) names the new ``class_type``.  When
        ``node_replacements`` (the server replacement map) is supplied, the
        pair must match it.

    ``validation`` is accepted for provenance and returned unchanged under
    ``input_validation``.  ``validator`` is an optional synchronous callable run
    on the repaired document; its verdict is returned under ``validation``.  No
    live client is required at any point.
    """
    original = copy.deepcopy(dict(workflow))
    new_workflow = copy.deepcopy(dict(workflow))
    applied: list[AppliedFix] = []
    unfixable: list[UnfixableFix] = []

    for fix in fixes:
        if not isinstance(fix, Mapping):
            unfixable.append(
                {
                    "code": "<invalid>",
                    "node_id": None,
                    "field": None,
                    "reason": "fix must be a mapping",
                }
            )
            continue

        code = fix.get("code", fix.get("type"))
        code_name = str(code) if isinstance(code, str) and code else "<missing>"
        node_key, node_id = _fix_node(fix)
        field = fix.get("field")
        field_name = str(field) if isinstance(field, str) else None
        base: UnfixableFix = {
            "code": code_name,
            "node_id": node_id,
            "field": field_name,
            "reason": "",
        }

        if code_name not in FIX_CODES:
            base["reason"] = f"unknown fix code '{code_name}'"
            unfixable.append(base)
            continue

        node = _resolve_node(new_workflow, node_key)
        if node is None or node_id is None:
            base["reason"] = f"node '{node_id}' not found"
            unfixable.append(base)
            continue

        if code_name == "missing_required_input":
            applied_fix, refusal = _apply_missing_required_input(
                node, node_id, field_name, object_info
            )
        elif code_name == "dangling_link":
            applied_fix, refusal = _apply_dangling_link(
                new_workflow, node, node_id, field_name, object_info
            )
        else:
            applied_fix, refusal = _apply_node_replacement(node, node_id, fix, node_replacements)

        if applied_fix is None:
            base["reason"] = refusal
            unfixable.append(base)
        else:
            applied.append(applied_fix)

    validation_result = validator(new_workflow) if validator is not None else None
    return {
        "workflow": new_workflow,
        "applied": applied,
        "unfixable": unfixable,
        "diff": _diff_workflows(original, new_workflow),
        "validation": validation_result,
        "input_validation": dict(validation) if validation is not None else None,
    }


# ---------------------------------------------------------------------------
# Fix application
# ---------------------------------------------------------------------------


def _apply_missing_required_input(
    node: dict[str, Any],
    node_id: str,
    field: str | None,
    object_info: dict[str, Any] | None,
) -> tuple[AppliedFix | None, str]:
    if field is None:
        return None, "fix requires a 'field'"
    inputs = node.get("inputs")
    if not isinstance(inputs, dict):
        return None, "node has no inputs mapping"
    class_type = str(node.get("class_type", ""))
    if field in inputs:
        return None, f"input '{field}' is already present"
    required = required_inputs(class_type, object_info)
    if field not in required:
        return None, (
            f"'{field}' is not a required input of '{class_type}' in the object_info snapshot"
        )
    found, default = input_default(class_type, field, object_info)
    if not found:
        return None, f"'{class_type}.{field}' has no advertised default"
    inputs[field] = default
    return {
        "code": "missing_required_input",
        "node_id": node_id,
        "field": field,
        "old": None,
        "new": default,
    }, ""


def _apply_dangling_link(
    workflow: dict[str, Any],
    node: dict[str, Any],
    node_id: str,
    field: str | None,
    object_info: dict[str, Any] | None,
) -> tuple[AppliedFix | None, str]:
    if field is None:
        return None, "fix requires a 'field'"
    inputs = node.get("inputs")
    if not isinstance(inputs, dict):
        return None, "node has no inputs mapping"
    if field not in inputs:
        return None, f"input '{field}' is not present"
    old = inputs[field]
    if not _is_link(old):
        return None, f"input '{field}' is not a link"
    source = _link_source(old)
    if source is not None and source in workflow:
        return None, f"link target '{source}' exists, so the link is not dangling"
    class_type = str(node.get("class_type", ""))
    found, default = input_default(class_type, field, object_info)
    if not found:
        return None, f"'{class_type}.{field}' has no advertised default to restore"
    inputs[field] = default
    return {
        "code": "dangling_link",
        "node_id": node_id,
        "field": field,
        "old": old,
        "new": default,
    }, ""


def _apply_node_replacement(
    node: dict[str, Any],
    node_id: str,
    fix: Mapping[str, Any],
    node_replacements: Mapping[str, Any] | None,
) -> tuple[AppliedFix | None, str]:
    replacement = fix.get("replacement", fix.get("value"))
    if not isinstance(replacement, str) or not replacement:
        return None, "fix requires a 'replacement' class_type"
    old = str(node.get("class_type", ""))
    if old == replacement:
        return None, f"node already uses class_type '{replacement}'"
    if node_replacements is not None:
        expected = node_replacements.get(old)
        if expected != replacement:
            return None, (f"server replacement map does not map '{old}' to '{replacement}'")
    node["class_type"] = replacement
    return {
        "code": "node_replacement",
        "node_id": node_id,
        "field": None,
        "old": old,
        "new": replacement,
    }, ""


# ---------------------------------------------------------------------------
# Address helpers
# ---------------------------------------------------------------------------


def _fix_node(fix: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """Return ``(workflow_key, display_id)`` for a fix's node address."""
    path_value = fix.get("path", ())
    if isinstance(path_value, str):
        path = tuple(part for part in path_value.split(":") if part)
    elif isinstance(path_value, (list, tuple)):
        path = tuple(str(part) for part in path_value)
    else:
        path = ()

    qualified = fix.get("qualified_id")
    if isinstance(qualified, str) and qualified:
        return qualified, qualified

    node_id = fix.get("node_id")
    if not isinstance(node_id, str) or not node_id:
        return None, None
    key = ":".join((*path, node_id))
    return key, key


def _resolve_node(
    workflow: dict[str, Any],
    node_key: str | None,
) -> dict[str, Any] | None:
    """Resolve a top-level or flattened-subgraph node entry.

    Flattened prompts key interior nodes by their qualified id (``105:11``) at
    the top level; that is the only subgraph form repair addresses.
    """
    if node_key is None:
        return None
    node = workflow.get(node_key)
    if isinstance(node, dict) and "class_type" in node:
        return node
    return None


# ---------------------------------------------------------------------------
# Diff
# ---------------------------------------------------------------------------


def _diff_workflows(left: Mapping[str, Any], right: Mapping[str, Any]) -> dict[str, Any]:
    """Structural diff between the input and repaired documents.

    Mirrors the story's diff shape (added/removed nodes, changed inputs and
    links by node id) and additionally reports changed class_types so a
    ``node_replacement`` fix is visible even when no input changed.
    """
    left_nodes = _node_map(left)
    right_nodes = _node_map(right)

    added = sorted(set(right_nodes) - set(left_nodes))
    removed = sorted(set(left_nodes) - set(right_nodes))
    changed_inputs: list[dict[str, Any]] = []
    changed_links: list[dict[str, Any]] = []
    changed_class_types: list[dict[str, Any]] = []

    for node_id in sorted(set(left_nodes) & set(right_nodes)):
        old_node = left_nodes[node_id]
        new_node = right_nodes[node_id]
        old_class = old_node.get("class_type")
        new_class = new_node.get("class_type")
        if old_class != new_class:
            changed_class_types.append({"node_id": node_id, "old": old_class, "new": new_class})

        old_inputs = _input_map(old_node)
        new_inputs = _input_map(new_node)
        for field in sorted(set(old_inputs) | set(new_inputs)):
            old = old_inputs.get(field)
            new = new_inputs.get(field)
            if old == new:
                continue
            change = {"node_id": node_id, "field": field, "old": old, "new": new}
            changed_inputs.append(change)
            if _is_link(old) or _is_link(new):
                # The same shape is reported in both lists, but they must be
                # independent objects so mutating one does not affect the other.
                changed_links.append(dict(change))

    return {
        "added_nodes": added,
        "removed_nodes": removed,
        "changed_inputs": changed_inputs,
        "changed_links": changed_links,
        "changed_class_types": changed_class_types,
    }


def _node_map(workflow: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        str(node_id): node
        for node_id, node in workflow.items()
        if isinstance(node, dict) and "class_type" in node
    }


def _input_map(node: Mapping[str, Any]) -> dict[str, Any]:
    inputs = node.get("inputs")
    return dict(inputs) if isinstance(inputs, dict) else {}
