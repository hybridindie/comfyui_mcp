"""Canonical slot addressing for API-format and UI-export workflows.

The address layer here gives every editable input one stable name without
converting a UI export into an API graph (or the reverse).  API workflows keep
their ``{node_id: {class_type, inputs}}`` shape; UI exports keep their
``nodes``/``links``/``definitions`` shape.  Links are only classified, never
rewritten, and edits always return a deep copy.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Literal, TypedDict

from comfyui_mcp.workflow.types import Slot, SlotValue, WorkflowAddress
from comfyui_mcp.workflow.validation import _is_link

WorkflowFormat = Literal["api", "ui"]

# Guard against malicious or malformed self-referencing subgraph definitions.
MAX_SUBGRAPH_DEPTH = 32

# Optional class_type -> ordered widget field names.  A UI export only names
# widgets that were converted to inputs; unlinked widgets are positional.  When
# a schema is available (e.g. from object_info) callers can supply it so the
# same field names as the API format are used.
WidgetNames = Mapping[str, Sequence[str]]

_API_SUBGRAPH_KEYS = ("subgraph", "nodes", "graph")


class SlotChange(TypedDict):
    """One address whose value changed during :func:`apply_overrides`."""

    address: WorkflowAddress
    class_type: str
    old: SlotValue
    new: SlotValue


class Diff(TypedDict):
    """The set of changes produced by :func:`apply_overrides`."""

    changes: list[SlotChange]
    count: int


def detect_format(workflow: Mapping[str, Any]) -> WorkflowFormat:
    """Return ``"ui"`` for a UI export and ``"api"`` for an API-format graph."""
    nodes = workflow.get("nodes")
    return "ui" if isinstance(nodes, list) else "api"


def list_slots(
    workflow: Mapping[str, Any],
    *,
    widget_names: WidgetNames | None = None,
) -> list[Slot]:
    """List every editable input in ``workflow``.

    API-format graphs and UI exports produce the same
    :class:`~comfyui_mcp.workflow.types.WorkflowAddress` shape.  Interior nodes
    of a subgraph are qualified with the instance node id (``105:11``).  The
    input workflow is never mutated.

    UI exports only name widgets that were converted to inputs; unnamed widgets
    get a stable ``widgets_values.<index>`` field.  Pass ``widget_names`` (a
    ``class_type -> ordered field names`` map, e.g. built from ``object_info``)
    to recover the API field names for those widgets.
    """
    fmt = detect_format(workflow)
    slots: list[Slot] = []
    if fmt == "ui":
        _list_ui(workflow, (), widget_names, slots, 0)
    else:
        _list_api(_api_node_map(workflow), (), slots, 0)
    return slots


def apply_overrides(
    workflow: Mapping[str, Any],
    overrides: Iterable[Mapping[str, Any] | tuple[Any, Any]],
    *,
    widget_names: WidgetNames | None = None,
) -> tuple[dict[str, Any], Diff]:
    """Apply typed overrides to a deep copy of ``workflow``.

    Each override is either ``{"address": <address>, "value": <value>}`` or a
    ``(address, value)`` pair.  An address is a
    :class:`~comfyui_mcp.workflow.types.WorkflowAddress` or a mapping with
    ``node_id``/``field`` and optional ``path``/``format`` (``qualified_id`` may
    be used instead of ``node_id`` + ``path``).

    Return ``(new_workflow, diff)``.  The input is left untouched; an invalid
    override raises before anything is returned and names the bad address.
    Link inputs are read-only: they are reported as links, not overridden.
    """
    fmt = detect_format(workflow)
    new_workflow = copy.deepcopy(dict(workflow))
    changes: list[SlotChange] = []

    for override in overrides:
        address, value = _parse_override(override, fmt)
        if fmt == "ui":
            node = _resolve_ui_node(new_workflow, address)
            class_type = str(node.get("type", ""))
            old = _set_ui_value(node, address, value, widget_names)
        else:
            node = _resolve_api_node(new_workflow, address)
            class_type = str(node.get("class_type", ""))
            old = _set_api_value(node, address, value)

        changes.append(
            {
                "address": address,
                "class_type": class_type,
                "old": old,
                "new": value,
            }
        )

    return new_workflow, {"changes": changes, "count": len(changes)}


# ---------------------------------------------------------------------------
# Value helpers
# ---------------------------------------------------------------------------


def _address_label(address: WorkflowAddress) -> str:
    """Human-readable label used in override errors."""
    return f"{address.qualified_id()}:{address.field}"


def _raw_address_label(address: Mapping[str, Any]) -> str:
    """Best-effort label for an address mapping that failed to coerce."""
    node_id = address.get("node_id")
    if node_id is None:
        node_id = address.get("qualified_id")
    field = address.get("field")
    if node_id is not None and field is not None:
        return f"{node_id}:{field}"
    return repr(dict(address))


def _value_type(value: Any) -> str:
    """Return a JSON-ish type name for a slot value."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _make_slot(
    address: WorkflowAddress,
    class_type: str,
    value: SlotValue,
    *,
    is_link: bool,
) -> Slot:
    return {
        "address": address,
        "class_type": class_type,
        "value": value,
        "value_type": "link" if is_link else _value_type(value),
        "is_link": is_link,
    }


# ---------------------------------------------------------------------------
# API-format adapter
# ---------------------------------------------------------------------------


def _api_node_map(graph: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """The node entries of an API graph (ignoring top-level metadata keys)."""
    return {
        str(node_id): node
        for node_id, node in graph.items()
        if isinstance(node, dict) and "class_type" in node
    }


def _looks_like_node_map(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and bool(value)
        and all(isinstance(node, dict) and "class_type" in node for node in value.values())
    )


def _nested_api_subgraph(node: Mapping[str, Any]) -> dict[str, Any] | None:
    """The inline node map of an API subgraph wrapper, if any."""
    class_type = node.get("class_type")
    if not isinstance(class_type, str) or "subgraph" not in class_type.lower():
        return None
    inputs = node.get("inputs")
    if not isinstance(inputs, dict):
        return None
    for key in _API_SUBGRAPH_KEYS:
        value = inputs.get(key)
        if _looks_like_node_map(value):
            return value
    for value in inputs.values():
        if _looks_like_node_map(value):
            return value
    return None


def _list_api(
    nodes: Mapping[str, dict[str, Any]],
    path: tuple[str, ...],
    slots: list[Slot],
    depth: int,
) -> None:
    for node_id, node in nodes.items():
        class_type = str(node.get("class_type", ""))
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            inputs = {}

        nested = _nested_api_subgraph(node)
        for field, value in inputs.items():
            if nested is not None and value is nested:
                # The inline subgraph body is graph structure, not a slot.
                continue
            is_link = _is_link(value)
            slots.append(
                _make_slot(
                    WorkflowAddress(
                        node_id=str(node_id),
                        field=str(field),
                        path=path,
                        format="api",
                    ),
                    class_type,
                    value,
                    is_link=is_link,
                )
            )

        if nested is not None and depth < MAX_SUBGRAPH_DEPTH:
            body = _api_node_map(nested)
            if body:
                _list_api(body, (*path, str(node_id)), slots, depth + 1)


def _resolve_api_node(workflow: Mapping[str, Any], address: WorkflowAddress) -> dict[str, Any]:
    nodes = _api_node_map(workflow)
    # Flattened subgraph prompts key interior nodes by their qualified id
    # ("105:11") at the top level, so the whole id is a node key rather than a
    # path step.
    flat = nodes.get(address.qualified_id())
    if flat is not None:
        return flat
    for step in address.path:
        node = nodes.get(step)
        if node is None:
            raise ValueError(f"Unknown address {_address_label(address)}: node '{step}' not found")
        nested = _nested_api_subgraph(node)
        if nested is None:
            raise ValueError(
                f"Unknown address {_address_label(address)}: node '{step}' has no subgraph"
            )
        nodes = _api_node_map(nested)

    node = nodes.get(address.node_id)
    if node is None:
        raise ValueError(
            f"Unknown address {_address_label(address)}: node '{address.node_id}' not found"
        )
    return node


def _set_api_value(node: dict[str, Any], address: WorkflowAddress, value: Any) -> SlotValue:
    inputs = node.get("inputs")
    if not isinstance(inputs, dict):
        raise ValueError(f"Unknown address {_address_label(address)}: node has no inputs")
    if address.field not in inputs:
        raise ValueError(f"Unknown address {_address_label(address)}: no such field")
    old = inputs[address.field]
    if _is_link(old):
        raise ValueError(
            f"Address {_address_label(address)} is a link input and cannot be overridden"
        )
    inputs[address.field] = value
    return old


# ---------------------------------------------------------------------------
# UI-export adapter
# ---------------------------------------------------------------------------


def _subgraph_index(workflow: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Map subgraph instance types (dict key and definition id) to definitions."""
    definitions = workflow.get("definitions")
    if not isinstance(definitions, dict):
        return {}
    subgraphs = definitions.get("subgraphs")
    entries: list[tuple[str | None, Any]] = []
    if isinstance(subgraphs, list):
        entries = [(None, entry) for entry in subgraphs]
    elif isinstance(subgraphs, dict):
        entries = [(str(key), entry) for key, entry in subgraphs.items()]

    index: dict[str, dict[str, Any]] = {}
    for key, entry in entries:
        if not isinstance(entry, dict):
            continue
        subgraph_id = entry.get("id")
        # Alias only by the definitions key / id: a subgraph name is not an
        # instance type, and matching it would confuse a real node class that
        # happens to share the name with a subgraph instance.
        for alias in (key, subgraph_id):
            if isinstance(alias, str) and alias:
                index.setdefault(alias, entry)
        for alias in (key, subgraph_id):
            if isinstance(alias, int):
                index.setdefault(str(alias), entry)
    return index


def _ui_input_entries(node: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    inputs = node.get("inputs")
    if not isinstance(inputs, list):
        return []
    return [entry for entry in inputs if isinstance(entry, dict)]


def _marker_names(node: Mapping[str, Any]) -> list[str]:
    """Widget names exposed by the node's input list, in export order."""
    names: list[str] = []
    for entry in _ui_input_entries(node):
        widget = entry.get("widget")
        if isinstance(widget, dict) or widget is True:
            name = widget.get("name") if isinstance(widget, dict) else entry.get("name")
            names.append(str(name or entry.get("name") or ""))
    return names


def _ui_widget_names(node: Mapping[str, Any], widget_names: WidgetNames | None) -> list[str] | None:
    """Ordered widget field names for a UI node, or ``None`` when unknown."""
    class_type = str(node.get("type", ""))
    if widget_names is not None and class_type in widget_names:
        return [str(name) for name in widget_names[class_type]]

    embedded = node.get("widget_names")
    if isinstance(embedded, list):
        return [str(name) for name in embedded]

    values = node.get("widgets_values")
    if isinstance(values, list):
        names = _marker_names(node)
        # Markers only map to values one-to-one in exports that name every
        # widget; otherwise the widget order is not recoverable from the file.
        if names and len(names) == len(values):
            return names
    return None


def _ui_widget_fields(
    node: Mapping[str, Any], widget_names: WidgetNames | None
) -> list[tuple[str, int]]:
    """``(field, widgets_values index)`` pairs for the node's widgets."""
    values = node.get("widgets_values")
    if not isinstance(values, list):
        return []

    names = _ui_widget_names(node, widget_names)
    linked = {
        str(entry.get("name")) for entry in _ui_input_entries(node) if entry.get("link") is not None
    }
    fields: list[tuple[str, int]] = []
    for index, _value in enumerate(values):
        name = (
            names[index] if names is not None and index < len(names) else f"widgets_values.{index}"
        )
        if name in linked:
            # A widget turned into a connected input is addressed by its link.
            continue
        fields.append((name, index))
    return fields


def _list_ui_node(
    node: Mapping[str, Any],
    path: tuple[str, ...],
    widget_names: WidgetNames | None,
    slots: list[Slot],
) -> None:
    class_type = str(node.get("type", ""))
    node_id = str(node.get("id", ""))

    for entry in _ui_input_entries(node):
        link = entry.get("link")
        if link is None:
            continue
        slots.append(
            _make_slot(
                WorkflowAddress(
                    node_id=node_id,
                    field=str(entry.get("name", "")),
                    path=path,
                    format="ui",
                ),
                class_type,
                link,
                is_link=True,
            )
        )

    values = node.get("widgets_values")
    if isinstance(values, dict):
        for field, value in values.items():
            slots.append(
                _make_slot(
                    WorkflowAddress(
                        node_id=node_id,
                        field=str(field),
                        path=path,
                        format="ui",
                    ),
                    class_type,
                    value,
                    is_link=False,
                )
            )
    elif isinstance(values, list):
        for field, index in _ui_widget_fields(node, widget_names):
            slots.append(
                _make_slot(
                    WorkflowAddress(
                        node_id=node_id,
                        field=field,
                        path=path,
                        format="ui",
                    ),
                    class_type,
                    values[index],
                    is_link=False,
                )
            )


def _list_ui(
    workflow: Mapping[str, Any],
    path: tuple[str, ...],
    widget_names: WidgetNames | None,
    slots: list[Slot],
    depth: int,
) -> None:
    _list_ui_container(
        workflow, path, widget_names, slots, frozenset(), depth, _subgraph_index(workflow)
    )


def _list_ui_container(
    container: Mapping[str, Any],
    path: tuple[str, ...],
    widget_names: WidgetNames | None,
    slots: list[Slot],
    seen: frozenset[str],
    depth: int,
    subgraphs: Mapping[str, dict[str, Any]],
) -> None:
    nodes = container.get("nodes")
    if not isinstance(nodes, list):
        return

    for node in nodes:
        if not isinstance(node, dict):
            continue
        _list_ui_node(node, path, widget_names, slots)

        subgraph = _subgraph_lookup(node, subgraphs)
        if subgraph is None or depth >= MAX_SUBGRAPH_DEPTH:
            continue
        name = str(node.get("id", "")) if node.get("id") is not None else node.get("type")
        subgraph_key = str(subgraph.get("id") or subgraph.get("name") or name or "")
        if subgraph_key in seen:
            continue
        _list_ui_container(
            subgraph,
            (*path, str(node.get("id", ""))),
            widget_names,
            slots,
            seen | {subgraph_key},
            depth + 1,
            subgraphs,
        )


def _subgraph_lookup(
    node: Mapping[str, Any], subgraphs: Mapping[str, dict[str, Any]]
) -> dict[str, Any] | None:
    """The definition behind a subgraph instance node, if it is one."""
    node_type = node.get("type")
    if isinstance(node_type, str):
        return subgraphs.get(node_type)
    if isinstance(node_type, int):
        return subgraphs.get(str(node_type))
    return None


def _resolve_ui_node(workflow: Mapping[str, Any], address: WorkflowAddress) -> dict[str, Any]:
    subgraphs = _subgraph_index(workflow)
    container: Mapping[str, Any] = workflow
    for step in address.path:
        node = _find_ui_node(container, step)
        if node is None:
            raise ValueError(f"Unknown address {_address_label(address)}: node '{step}' not found")
        subgraph = _subgraph_lookup(node, subgraphs)
        if subgraph is None:
            raise ValueError(
                f"Unknown address {_address_label(address)}: node '{step}' has no subgraph"
            )
        container = subgraph

    node = _find_ui_node(container, address.node_id)
    if node is None:
        raise ValueError(
            f"Unknown address {_address_label(address)}: node '{address.node_id}' not found"
        )
    return node


def _find_ui_node(container: Mapping[str, Any], node_id: str) -> dict[str, Any] | None:
    nodes = container.get("nodes")
    if not isinstance(nodes, list):
        return None
    for node in nodes:
        if isinstance(node, dict) and str(node.get("id", "")) == node_id:
            return node
    return None


def _set_ui_value(
    node: dict[str, Any],
    address: WorkflowAddress,
    value: Any,
    widget_names: WidgetNames | None,
) -> SlotValue:
    for entry in _ui_input_entries(node):
        if str(entry.get("name", "")) == address.field and entry.get("link") is not None:
            raise ValueError(
                f"Address {_address_label(address)} is a link input and cannot be overridden"
            )

    values = node.get("widgets_values")
    if isinstance(values, dict):
        if address.field not in values:
            raise ValueError(f"Unknown address {_address_label(address)}: no such field")
        old = values[address.field]
        values[address.field] = value
        return old

    if not isinstance(values, list):
        raise ValueError(f"Unknown address {_address_label(address)}: node has no widget values")

    for field, index in _ui_widget_fields(node, widget_names):
        if field == address.field:
            old = values[index]
            values[index] = value
            return old

    raise ValueError(f"Unknown address {_address_label(address)}: no such field")


# ---------------------------------------------------------------------------
# Overrides
# ---------------------------------------------------------------------------


def _parse_override(
    override: Mapping[str, Any] | tuple[Any, Any], fmt: WorkflowFormat
) -> tuple[WorkflowAddress, Any]:
    if isinstance(override, Mapping):
        if "address" not in override:
            raise ValueError("override requires an 'address' key")
        address = _coerce_address(override["address"], fmt)
        unknown = sorted(set(override) - {"address", "value"})
        if unknown:
            raise ValueError(
                f"Invalid override for {_address_label(address)}: unknown keys {unknown}"
            )
        if "value" not in override:
            raise ValueError(f"Override for {_address_label(address)} is missing 'value'")
        return address, override["value"]
    if isinstance(override, (tuple, list)) and len(override) == 2:
        address, value = override
        return _coerce_address(address, fmt), value
    raise TypeError("override must be a mapping or an (address, value) pair")


def _coerce_address(address: Any, fmt: WorkflowFormat) -> WorkflowAddress:
    if isinstance(address, WorkflowAddress):
        return WorkflowAddress(
            node_id=str(address.node_id),
            field=str(address.field),
            path=tuple(str(part) for part in address.path),
            format=fmt,
        )
    if not isinstance(address, Mapping):
        raise TypeError("address must be a WorkflowAddress or a mapping")

    path = address.get("path")
    path_parts: tuple[str, ...]
    if path is None:
        path_parts = ()
    elif isinstance(path, str):
        path_parts = tuple(part for part in path.split(":") if part)
    elif isinstance(path, (list, tuple)):
        path_parts = tuple(str(part) for part in path)
    else:
        raise ValueError(
            f"Invalid address {_raw_address_label(address)}: "
            f"path must be a string, list, or tuple, not {_value_type(path)}"
        )

    node_id = address.get("node_id")
    if node_id is None and "qualified_id" in address:
        qualified = str(address["qualified_id"]).split(":")
        node_id = qualified[-1]
        if not path_parts:
            path_parts = tuple(qualified[:-1])

    field = address.get("field")
    if node_id is None or field is None:
        raise ValueError("address requires node_id (or qualified_id) and field")
    return WorkflowAddress(
        node_id=str(node_id),
        field=str(field),
        path=path_parts,
        format=fmt,
    )
