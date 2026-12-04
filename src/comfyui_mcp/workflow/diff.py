"""Structural diff between two ComfyUI workflows.

The diff is expressed over the S1 address layer (:mod:`comfyui_mcp.workflow.slots`):
every change names the node id (qualified for subgraph interiors), the field, and
the old/new value.  Widget values and links are reported separately so an agent
can tell "the seed changed" from "the sampler now reads from another node".

Both API-format graphs and UI exports are supported.  For a UI export the raw
value of a link is an export-local integer, so links are normalised to their
origin ``(node_id, slot)`` before comparison; re-ordering a UI export's link ids
therefore does not produce false positives.

The function is pure and offline: it only reads the two documents it is given and
never mutates them or contacts a server.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, NotRequired, TypedDict

from comfyui_mcp.workflow.slots import (
    MAX_SUBGRAPH_DEPTH,
    _api_node_map,
    _nested_api_subgraph,
    _subgraph_index,
    _subgraph_lookup,
    list_slots,
)
from comfyui_mcp.workflow.types import Slot, SlotValue


class LinkRef(TypedDict):
    """A normalised link endpoint: which node output a field reads."""

    node_id: str | None
    slot: int | float | None
    raw: NotRequired[Any]


class NodeChange(TypedDict):
    """A node present in only one of the two workflows."""

    node_id: str
    path: list[str]
    class_type: str


class InputChange(TypedDict):
    """A non-link input value that differs between the two workflows."""

    node_id: str
    field: str
    path: list[str]
    class_type: str
    old: SlotValue
    new: SlotValue
    old_present: bool
    new_present: bool


class LinkChange(TypedDict):
    """A field whose link wiring, or link-vs-value nature, differs."""

    node_id: str
    field: str
    path: list[str]
    class_type: str
    old: SlotValue
    new: SlotValue
    old_link: LinkRef | None
    new_link: LinkRef | None
    old_present: bool
    new_present: bool


class WorkflowDiff(TypedDict):
    """The structural difference between two workflows."""

    added_nodes: list[NodeChange]
    removed_nodes: list[NodeChange]
    changed_inputs: list[InputChange]
    changed_links: list[LinkChange]
    has_changes: bool


def diff_workflows(left: Mapping[str, Any], right: Mapping[str, Any]) -> WorkflowDiff:
    """Return the structural difference between ``left`` and ``right``.

    Nodes are matched by their (qualified) node id; an id that changes its
    ``class_type`` is reported as one removal plus one addition.  Inputs are only
    compared for nodes present on both sides, so an added or removed node does
    not also spray its every input into ``changed_inputs``/``changed_links``.

    Key and node order are irrelevant.  Neither argument is mutated.
    """
    left_nodes = _node_map(left)
    right_nodes = _node_map(right)

    removed_ids = set(left_nodes) - set(right_nodes)
    added_ids = set(right_nodes) - set(left_nodes)
    # A reused id with a different class is not the same node.
    for node_id in set(left_nodes) & set(right_nodes):
        if left_nodes[node_id] != right_nodes[node_id]:
            removed_ids.add(node_id)
            added_ids.add(node_id)

    removed_nodes = [_node_change(node_id, left_nodes[node_id]) for node_id in sorted(removed_ids)]
    added_nodes = [_node_change(node_id, right_nodes[node_id]) for node_id in sorted(added_ids)]

    shared_ids = (set(left_nodes) & set(right_nodes)) - removed_ids
    left_slots = _slot_map(left)
    right_slots = _slot_map(right)

    changed_inputs: list[InputChange] = []
    changed_links: list[LinkChange] = []

    for node_id, field in sorted(set(left_slots) | set(right_slots)):
        if node_id not in shared_ids:
            continue
        old_slot = left_slots.get((node_id, field))
        new_slot = right_slots.get((node_id, field))
        if old_slot is None and new_slot is None:
            continue

        old_is_link = bool(old_slot and old_slot["is_link"])
        new_is_link = bool(new_slot and new_slot["is_link"])
        address = (old_slot or new_slot)["address"]  # type: ignore[index]
        # Prefer the side that exists; both always share the same address shape.
        path = list(address.path)
        class_type = (old_slot or new_slot)["class_type"]  # type: ignore[index]

        old_value: SlotValue = old_slot["value"] if old_slot else None
        new_value: SlotValue = new_slot["value"] if new_slot else None

        if old_is_link or new_is_link:
            old_ref = _link_ref(old_slot, left, path) if old_is_link else None
            new_ref = _link_ref(new_slot, right, path) if new_is_link else None
            if old_ref == new_ref and old_is_link == new_is_link:
                continue
            changed_links.append(
                {
                    "node_id": node_id,
                    "field": field,
                    "path": path,
                    "class_type": class_type,
                    "old": old_value,
                    "new": new_value,
                    "old_link": old_ref,
                    "new_link": new_ref,
                    "old_present": old_slot is not None,
                    "new_present": new_slot is not None,
                }
            )
            continue

        if old_slot is not None and new_slot is not None and _value_equal(old_value, new_value):
            continue
        changed_inputs.append(
            {
                "node_id": node_id,
                "field": field,
                "path": path,
                "class_type": class_type,
                "old": old_value,
                "new": new_value,
                "old_present": old_slot is not None,
                "new_present": new_slot is not None,
            }
        )

    has_changes = bool(added_nodes or removed_nodes or changed_inputs or changed_links)
    return {
        "added_nodes": added_nodes,
        "removed_nodes": removed_nodes,
        "changed_inputs": changed_inputs,
        "changed_links": changed_links,
        "has_changes": has_changes,
    }


# ---------------------------------------------------------------------------
# Node inventory
# ---------------------------------------------------------------------------


def _node_map(workflow: Mapping[str, Any]) -> dict[str, str]:
    """Map every (qualified) node id in ``workflow`` to its ``class_type``."""
    nodes: dict[str, str] = {}
    if isinstance(workflow.get("nodes"), list):
        _collect_ui_nodes(
            workflow,
            (),
            _subgraph_index(workflow),
            frozenset(),
            0,
            nodes,
        )
    else:
        _collect_api_nodes(_api_node_map(workflow), (), 0, nodes)
    return nodes


def _collect_api_nodes(
    nodes: Mapping[str, dict[str, Any]], path: tuple[str, ...], depth: int, out: dict[str, str]
) -> None:
    for node_id, node in nodes.items():
        qualified = ":".join((*path, str(node_id)))
        out[qualified] = str(node.get("class_type", ""))
        nested = _nested_api_subgraph(node)
        if nested is not None and depth < MAX_SUBGRAPH_DEPTH:
            body = _api_node_map(nested)
            if body:
                _collect_api_nodes(body, (*path, str(node_id)), depth + 1, out)


def _collect_ui_nodes(
    container: Mapping[str, Any],
    path: tuple[str, ...],
    subgraphs: Mapping[str, dict[str, Any]],
    seen: frozenset[str],
    depth: int,
    out: dict[str, str],
) -> None:
    raw_nodes = container.get("nodes")
    if not isinstance(raw_nodes, list):
        return
    for node in raw_nodes:
        if not isinstance(node, dict):
            continue
        node_id = str(node.get("id", ""))
        qualified = ":".join((*path, node_id))
        out[qualified] = str(node.get("type", ""))

        subgraph = _subgraph_lookup(node, subgraphs)
        if subgraph is None or depth >= MAX_SUBGRAPH_DEPTH:
            continue
        key = str(subgraph.get("id") or subgraph.get("name") or node_id)
        if key in seen:
            continue
        _collect_ui_nodes(subgraph, (*path, node_id), subgraphs, seen | {key}, depth + 1, out)


def _node_change(node_id: str, class_type: str) -> NodeChange:
    path = node_id.split(":")[:-1] if ":" in node_id else []
    return {"node_id": node_id, "path": list(path), "class_type": class_type}


# ---------------------------------------------------------------------------
# Slot and link helpers
# ---------------------------------------------------------------------------


def _slot_map(workflow: Mapping[str, Any]) -> dict[tuple[str, str], Slot]:
    """Key every editable slot by ``(qualified node id, field)``."""
    slots: dict[tuple[str, str], Slot] = {}
    for slot in list_slots(workflow):
        key = (slot["address"].qualified_id(), slot["address"].field)
        # A flattened API prompt may surface the same interior node both as a
        # top-level qualified key and inside a subgraph body; they agree.
        slots.setdefault(key, slot)
    return slots


def _link_ref(slot: Slot | None, workflow: Mapping[str, Any], path: list[str]) -> LinkRef | None:
    """Normalise a link slot to the origin node/slot it reads from.

    API links are already ``[node_id, output_slot]``.  UI links are export-local
    integer ids resolved through the container's ``links`` table.  A malformed or
    unresolved link is reported with ``node_id``/``slot`` set to ``None``.
    """
    if slot is None or not slot["is_link"]:
        return None
    value = slot["value"]
    if isinstance(value, list) and len(value) == 2:
        source, out_slot = value
        if (
            isinstance(source, str)
            and isinstance(out_slot, (int, float))
            and not isinstance(out_slot, bool)
        ):
            return {"node_id": source, "slot": out_slot}
    if isinstance(value, int) and not isinstance(value, bool):
        resolved = _ui_link_index(workflow).get((tuple(path), value))
        if resolved is not None:
            return resolved
        return {"node_id": None, "slot": value}
    # Carry the raw malformed value so two distinct bad links do not collapse
    # into the same sentinel and hide a real rewiring.
    return {"node_id": None, "slot": None, "raw": value}


def _ui_link_index(
    workflow: Mapping[str, Any],
) -> dict[tuple[tuple[str, ...], int], LinkRef]:
    """Map ``(container path, link id)`` to the origin endpoint of a UI link."""
    index: dict[tuple[tuple[str, ...], int], LinkRef] = {}
    if not isinstance(workflow.get("nodes"), list):
        return index
    _collect_ui_links(workflow, (), _subgraph_index(workflow), frozenset(), 0, index)
    return index


def _collect_ui_links(
    container: Mapping[str, Any],
    path: tuple[str, ...],
    subgraphs: Mapping[str, dict[str, Any]],
    seen: frozenset[str],
    depth: int,
    out: dict[tuple[tuple[str, ...], int], LinkRef],
) -> None:
    raw_links = container.get("links")
    if isinstance(raw_links, list):
        for entry in raw_links:
            if not isinstance(entry, list) or len(entry) < 3:
                continue
            link_id, origin_id, origin_slot = entry[0], entry[1], entry[2]
            if isinstance(link_id, int) and not isinstance(link_id, bool):
                out.setdefault(
                    (path, link_id),
                    {"node_id": str(origin_id), "slot": origin_slot},
                )

    raw_nodes = container.get("nodes")
    if not isinstance(raw_nodes, list):
        return
    for node in raw_nodes:
        if not isinstance(node, dict):
            continue
        subgraph = _subgraph_lookup(node, subgraphs)
        if subgraph is None or depth >= MAX_SUBGRAPH_DEPTH:
            continue
        node_id = str(node.get("id", ""))
        key = str(subgraph.get("id") or subgraph.get("name") or node_id)
        if key in seen:
            continue
        _collect_ui_links(subgraph, (*path, node_id), subgraphs, seen | {key}, depth + 1, out)


def _value_equal(left: SlotValue, right: SlotValue) -> bool:
    """JSON-ish equality that keeps booleans distinct from 0/1 at every depth."""
    if isinstance(left, bool) != isinstance(right, bool):
        return False
    if isinstance(left, list):
        if not isinstance(right, list) or len(left) != len(right):
            return False
        return all(_value_equal(item, other) for item, other in zip(left, right, strict=True))
    if isinstance(left, dict):
        if not isinstance(right, dict) or left.keys() != right.keys():
            return False
        return all(_value_equal(left[key], right[key]) for key in left)
    return left == right
