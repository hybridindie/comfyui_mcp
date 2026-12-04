"""Shared workflow graph types used across templates, operations, and validation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, TypedDict

# A node input value is either a scalar (str/int/float/bool), a connection
# reference [source_node_id, output_index], or a nested dict (e.g. subgraph
# node maps embedded under the "subgraph" key).
NodeInputValue = str | int | float | bool | list[str | int] | dict[str, Any]

# The current value carried by a slot. API workflows use a link reference
# [source_node_id, output_index]; UI exports use a numeric link id. Widgets may
# hold any JSON value.
SlotValue = str | int | float | bool | None | list[Any] | dict[str, Any]


@dataclass(frozen=True, slots=True)
class WorkflowAddress:
    """A stable address for one editable input in a workflow.

    ``path`` holds the subgraph instance node ids from the outermost graph to
    the graph containing the slot, so an interior node ``11`` of the subgraph
    instance ``105`` has ``node_id="11"``, ``path=("105",)`` and a qualified id
    of ``105:11``.  ``format`` records whether the address was discovered in an
    API-format graph or a UI export; both formats use the same address shape.
    """

    node_id: str
    field: str
    path: tuple[str, ...] = ()
    format: Literal["api", "ui"] = "api"

    def qualified_id(self) -> str:
        """Return the ``105:11``-style id for this address."""
        return ":".join((*self.path, self.node_id))

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable view of the address."""
        return {
            "node_id": self.node_id,
            "field": self.field,
            "path": list(self.path),
            "format": self.format,
            "qualified_id": self.qualified_id(),
        }


class Slot(TypedDict):
    """One editable input discovered by :func:`list_slots`."""

    address: WorkflowAddress
    class_type: str
    value: SlotValue
    value_type: str
    is_link: bool


class WorkflowNode(TypedDict, total=False):
    """A single node in a ComfyUI workflow graph.

    ComfyUI's native API JSON format: each node is keyed by its string ID and
    contains a ``class_type`` (the node type name) and ``inputs`` (a dict of
    input name -> value, where value is either a scalar or a ``[node_id, output_index]``
    connection reference).
    """

    class_type: str
    inputs: dict[str, NodeInputValue]


# A ComfyUI workflow is a dict of node_id -> node data.
Workflow = dict[str, WorkflowNode]
