"""Convert ComfyUI UI-export workflows to the API prompt format.

The UI export (``nodes``/``links``/``widgets_values``) is what the ComfyUI
frontend saves; ``POST /prompt`` and the validator expect the API format
(``{node_id: {class_type, inputs}}``).  This module is the one-way bridge used
by the run and validate tools.

Scope and limits:

- Flat UI exports are supported, including Reroute nodes and PrimitiveNode
  values.
- UI subgraph instances are rejected with a clear error. Expand the subgraph or
  export the API prompt instead; the slot/diff/repair layer can still inspect
  them.
- Muted nodes are skipped with a warning. Bypassed nodes are rejected because
  ComfyUI's bypass semantics cannot be represented in the API prompt.
- Widget values need names. The UI export's ``inputs`` markers are used first;
  when they do not name every widget, pass an ``object_info`` snapshot so the
  fields can be recovered from the node schema.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from comfyui_mcp.workflow.slots import (
    _subgraph_index,
    _ui_input_entries,
    _ui_widget_fields,
    _ui_widget_names,
    detect_format,
)
from comfyui_mcp.workflow.types import Workflow

_PRIMITIVE_INPUT_TYPES = frozenset({"INT", "FLOAT", "STRING", "BOOLEAN", "COMBO"})
_CONTROL_VALUES = frozenset({"fixed", "randomize", "increment", "decrement"})
_NON_EXECUTABLE_TYPES = frozenset({"Note", "MarkdownNote", "Reroute", "PrimitiveNode"})


def widget_names_from_object_info(object_info: Mapping[str, Any]) -> dict[str, list[str]]:
    """Derive ordered widget field names from an ``object_info`` snapshot."""
    names: dict[str, list[str]] = {}
    for class_type, info in object_info.items():
        if not isinstance(info, Mapping):
            continue
        inputs = info.get("input")
        if not isinstance(inputs, Mapping):
            continue
        ordered: list[str] = []
        for section in ("required", "optional"):
            block = inputs.get(section)
            if not isinstance(block, Mapping):
                continue
            for field, spec in block.items():
                if _is_widget_spec(spec):
                    ordered.append(str(field))
        if ordered:
            names[str(class_type)] = ordered
    return names


def _is_widget_spec(spec: Any) -> bool:
    if not isinstance(spec, (list, tuple)) or not spec:
        return False
    type_ = spec[0]
    if isinstance(type_, list):
        # Combo: a list of allowed values.
        return True
    if isinstance(type_, str):
        return type_ in _PRIMITIVE_INPUT_TYPES
    return False


def ui_to_api(
    workflow: Mapping[str, Any],
    *,
    object_info: Mapping[str, Any] | None = None,
) -> tuple[Workflow, list[str]]:
    """Convert a UI export to an API-format workflow.

    Returns ``(api_workflow, warnings)``.  Raises ``ValueError`` for formats or
    nodes that cannot be represented faithfully.
    """
    if detect_format(workflow) == "api":
        return dict(workflow), []  # type: ignore[return-value]

    widget_names = widget_names_from_object_info(object_info or {})
    nodes = workflow.get("nodes")
    if not isinstance(nodes, list):
        raise ValueError("UI workflow has no 'nodes' list")

    subgraphs = _subgraph_index(workflow)
    node_map = _ui_node_map(nodes)
    links = _link_index(workflow.get("links"))
    warnings: list[str] = []
    api: dict[str, Any] = {}

    for node in nodes:
        if not isinstance(node, Mapping):
            continue
        node_type = str(node.get("type", ""))
        if node_type in _NON_EXECUTABLE_TYPES:
            continue
        if node_type in subgraphs:
            raise ValueError(
                f"UI subgraph instance {node.get('id')!r} ({node_type}) cannot be converted "
                "to an API prompt; export the API format or expand the subgraph first"
            )

        mode = node.get("mode")
        if mode == 2:
            warnings.append(f"skipped muted node {node.get('id')!r} ({node_type})")
            continue
        if mode == 4:
            raise ValueError(
                f"UI node {node.get('id')!r} ({node_type}) is bypassed; "
                "bypass semantics cannot be represented in the API prompt"
            )

        node_id = str(node.get("id", ""))
        if not node_id:
            raise ValueError("UI node has no id")
        if not node_type:
            raise ValueError(f"UI node {node_id!r} has no type")

        inputs: dict[str, Any] = {}
        linked_fields = set()

        for entry in _ui_input_entries(node):
            link_id = entry.get("link")
            if link_id is None:
                continue
            field = str(entry.get("name", ""))
            resolved = _resolve_link(link_id, node_map, links, set())
            if resolved is None:
                raise ValueError(
                    f"UI node {node_id!r} input {field!r} references missing link {link_id!r}"
                )
            kind, value = resolved
            if kind == "link":
                inputs[field] = value
            else:
                inputs[field] = value
            linked_fields.add(field)

        values = node.get("widgets_values")
        if isinstance(values, Mapping):
            for field, value in values.items():
                if str(field) not in linked_fields:
                    inputs[str(field)] = value
        elif isinstance(values, list) and values:
            names = _ui_widget_names(node, widget_names)
            if names is None:
                raise ValueError(
                    f"cannot map widgets for UI node {node_id!r} ({node_type}); "
                    "no widget names in the export and no object_info schema was supplied"
                )
            fields = _ui_widget_fields(node, widget_names)
            if len(fields) != len(values):
                values, fields = _trim_control_values(values, fields)
            if len(fields) != len(values):
                raise ValueError(
                    f"widget/value mismatch for UI node {node_id!r} ({node_type}): "
                    f"{len(fields)} named fields but {len(values)} values"
                )
            for field, index in fields:
                if field not in linked_fields:
                    inputs[field] = values[index]

        api[node_id] = {
            "class_type": node_type,
            "inputs": inputs,
        }

    if not api:
        raise ValueError("UI workflow produced no executable nodes")
    return api, warnings


def _trim_control_values(
    values: list[Any], fields: list[tuple[str, int]]
) -> tuple[list[Any], list[tuple[str, int]]]:
    """Drop a UI ``control_after_generate`` value that has no API field."""
    if len(values) == len(fields) + 1:
        # The extra value is normally the control widget immediately after a
        # seed-like field; accept it only when it looks like a control token.
        for index, value in enumerate(values):
            if isinstance(value, str) and value in _CONTROL_VALUES:
                trimmed = values[:index] + values[index + 1 :]
                remapped = [(field, i if i < index else i - 1) for field, i in fields]
                return trimmed, remapped
    return values, fields


def _ui_node_map(nodes: list[Any]) -> dict[str, Mapping[str, Any]]:
    out: dict[str, Mapping[str, Any]] = {}
    for node in nodes:
        if isinstance(node, Mapping) and node.get("id") is not None:
            out[str(node["id"])] = node
    return out


def _link_index(links: Any) -> dict[str, tuple[str, int]]:
    out: dict[str, tuple[str, int]] = {}
    if not isinstance(links, list):
        return out
    for entry in links:
        if isinstance(entry, (list, tuple)) and len(entry) >= 3:
            out[str(entry[0])] = (str(entry[1]), int(entry[2]))
        elif isinstance(entry, Mapping) and "id" in entry:
            out[str(entry["id"])] = (
                str(entry.get("origin_id")),
                int(entry.get("origin_slot", 0)),
            )
    return out


def _resolve_link(
    link_id: Any,
    nodes: Mapping[str, Mapping[str, Any]],
    links: Mapping[str, tuple[str, int]],
    seen: set[str],
) -> tuple[str, Any] | None:
    key = str(link_id)
    if key in seen:
        raise ValueError(f"UI link cycle at link {key}")
    seen.add(key)
    origin = links.get(key)
    if origin is None:
        return None
    origin_id, origin_slot = origin
    node = nodes.get(origin_id)
    if node is None:
        return None
    node_type = str(node.get("type", ""))
    if node_type == "Reroute":
        for entry in _ui_input_entries(node):
            inner = entry.get("link")
            if inner is not None:
                return _resolve_link(inner, nodes, links, seen)
        return None
    if node_type == "PrimitiveNode":
        values = node.get("widgets_values")
        if isinstance(values, list) and values:
            return "value", values[0]
        if isinstance(values, Mapping) and values:
            return "value", next(iter(values.values()))
        return None
    return "link", [origin_id, origin_slot]
