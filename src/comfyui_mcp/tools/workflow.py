"""Workflow composition tools: create, modify, validate, analyze."""

from __future__ import annotations

import contextlib
import json
from typing import Any, cast

import httpx
from fastmcp import FastMCP
from mcp.types import ToolAnnotations

from comfyui_mcp.audit import AuditLogger
from comfyui_mcp.client import ComfyUIClient
from comfyui_mcp.dependencies import get_workflow_limiter
from comfyui_mcp.security.inspector import WorkflowInspector
from comfyui_mcp.security.rate_limit import RateLimiter
from comfyui_mcp.security.sanitizer import PathSanitizer, PathValidationError
from comfyui_mcp.workflow.convert import ui_to_api as _ui_to_api
from comfyui_mcp.workflow.diff import diff_workflows as _diff_workflows
from comfyui_mcp.workflow.operations import apply_operations
from comfyui_mcp.workflow.repair import repair_workflow as _repair_workflow
from comfyui_mcp.workflow.slots import apply_overrides as _apply_overrides
from comfyui_mcp.workflow.slots import detect_format as _detect_format
from comfyui_mcp.workflow.slots import list_slots as _list_slots
from comfyui_mcp.workflow.templates import create_from_template
from comfyui_mcp.workflow.types import Slot, Workflow, WorkflowAddress
from comfyui_mcp.workflow.validation import analyze_workflow as _analyze_workflow
from comfyui_mcp.workflow.validation import validate_workflow as _validate_workflow

_MAX_WORKFLOW_JSON_BYTES = 10 * 1024 * 1024  # 10 MB


async def _as_api_workflow(workflow: Workflow, client: ComfyUIClient) -> tuple[Workflow, list[str]]:
    """Convert a UI export to API format, or pass an API graph through."""
    if _detect_format(workflow) == "api":
        return workflow, []
    object_info: dict[str, Any] | None = None
    with contextlib.suppress(httpx.HTTPError, OSError):
        object_info = await client.get_object_info()
    return _ui_to_api(workflow, object_info=object_info)


_PATH_LIKE_TEMPLATE_PARAMS = {
    "model",
    "model_name",
    "motion_module",
    "controlnet_model",
    "ipadapter_model",
    "clip_vision_model",
    "lora_name",
    "face_restore_model",
    "image",
    "mask",
}


def _sanitize_template_params(
    param_dict: dict[str, Any], sanitizer: PathSanitizer
) -> dict[str, Any]:
    """Sanitize filename-like template params to block traversal/null-byte inputs."""
    sanitized = dict(param_dict)
    for key in _PATH_LIKE_TEMPLATE_PARAMS:
        value = sanitized.get(key)
        if isinstance(value, str):
            sanitized[key] = sanitizer.validate_path_segment(value, label=key)
    return sanitized


def _guard_json_size(raw: str, label: str) -> None:
    if len(raw.encode("utf-8")) > _MAX_WORKFLOW_JSON_BYTES:
        raise ValueError(f"{label} JSON exceeds maximum size ({_MAX_WORKFLOW_JSON_BYTES} bytes)")


def _load_json(raw: str, label: str) -> Any:
    _guard_json_size(raw, label)
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"Invalid JSON {label}: {e}") from e


def _load_workflow(raw: str, label: str = "workflow") -> Workflow:
    payload = _load_json(raw, label)
    if not isinstance(payload, dict):
        raise ValueError("Workflow must be a JSON object (API graph or UI export)")
    return cast(Workflow, payload)


def _load_optional_object(raw: str, label: str) -> dict[str, Any] | None:
    if not raw.strip():
        return None
    payload = _load_json(raw, label)
    if payload is None:
        return None
    if not isinstance(payload, dict):
        raise ValueError(f"{label} must be a JSON object")
    return payload


def _parse_slot_overrides(raw: str) -> list[dict[str, Any]]:
    """Parse the ``overrides`` argument into ``apply_overrides`` inputs.

    Accepts the documented object form (``"<node_id>:<field>"`` or
    ``"<path>:<node_id>:<field>"`` -> value) and, as an escape hatch, the array
    form understood by :func:`apply_overrides` (address objects + values).
    """
    payload = _load_json(raw, "overrides")
    if isinstance(payload, list):
        if not all(isinstance(item, dict) for item in payload):
            raise ValueError(
                "Overrides must be an object of address -> value or an array of objects"
            )
        return payload
    if not isinstance(payload, dict):
        raise ValueError("Overrides must be an object of address -> value or an array of objects")

    overrides: list[dict[str, Any]] = []
    for key, value in payload.items():
        if not isinstance(key, str):
            raise ValueError("Override addresses must be strings")
        parts = key.split(":")
        if len(parts) < 2 or any(not part for part in parts):
            raise ValueError(
                f"Invalid override address '{key}': expected '<node_id>:<field>' "
                "or '<path>:<node_id>:<field>'"
            )
        overrides.append(
            {
                "address": {
                    "node_id": parts[-2],
                    "field": parts[-1],
                    "path": parts[:-2],
                },
                "value": value,
            }
        )
    return overrides


def _parse_fix_list(raw: str) -> list[dict[str, Any]]:
    payload = _load_json(raw, "fixes")
    if not isinstance(payload, list) or not all(isinstance(item, dict) for item in payload):
        raise ValueError("Fixes must be a JSON array of fix objects")
    return payload


def _slot_matches(address: WorkflowAddress, node: str) -> bool:
    """True when ``node`` names this slot's node or one of its subgraph instances."""
    return node == address.qualified_id() or node == address.node_id or node in address.path


def _slot_view(slot: Slot) -> dict[str, Any]:
    address = slot["address"]
    return {
        "address": address.as_dict(),
        "node_id": address.node_id,
        "qualified_id": address.qualified_id(),
        "field": address.field,
        "class_type": slot["class_type"],
        "value": slot["value"],
        "value_type": slot["value_type"],
        "is_link": slot["is_link"],
    }


def register_workflow_tools(
    mcp: FastMCP,
    client: ComfyUIClient,
    audit: AuditLogger,
    limiter: RateLimiter,
    inspector: WorkflowInspector,
    sanitizer: PathSanitizer,
    *,
    workflow_limiter: RateLimiter | None = None,
) -> dict[str, Any]:
    """Register workflow composition tools.

    ``limiter`` is the read-only bucket.  Mutating slot/repair calls use
    ``workflow_limiter`` when supplied; otherwise they resolve the workflow
    limiter from the DI singletons and fall back to ``limiter`` when those have
    not been configured (e.g. in a unit test that registers tools directly).
    """
    tool_fns: dict[str, Any] = {}

    def _check_workflow_limit(tool_name: str) -> None:
        if workflow_limiter is not None:
            workflow_limiter.check(tool_name)
            return
        try:
            resolved = get_workflow_limiter()
        except RuntimeError:
            resolved = limiter
        resolved.check(tool_name)

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    async def comfyui_create_workflow(template: str, params: str = "") -> dict[str, Any]:
        """Create a ComfyUI workflow from a template with optional parameter overrides.

        Available templates: ``txt2img``, ``img2img``, ``upscale``, ``inpaint``,
        ``txt2vid_animatediff``, ``txt2vid_wan``, ``controlnet_canny``,
        ``controlnet_depth``, ``controlnet_openpose``, ``ip_adapter``,
        ``lora_stack``, ``face_restore``, ``flux_txt2img``, ``sdxl_txt2img``.

        Args:
            template (required): Template name from the list above.
            params (optional): JSON string of parameter overrides. Defaults to
                an empty string, meaning "use template defaults". Pass either
                ``""`` or ``"{}"`` for no overrides. Common keys:
                ``prompt``, ``negative_prompt``, ``width``, ``height``,
                ``steps``, ``cfg``, ``model``, ``denoise``, ``controlnet_model``,
                ``control_strength``, ``lora_name``, ``lora_strength``.

        Example:
            ``comfyui_create_workflow(template="txt2img",
            params='{"prompt": "a sunset", "width": 768, "steps": 30}')``
        """
        if len(params.encode("utf-8")) > _MAX_WORKFLOW_JSON_BYTES:
            raise ValueError(f"params JSON exceeds maximum size ({_MAX_WORKFLOW_JSON_BYTES} bytes)")

        # Empty string is the natural "no overrides" form. Treat it as {} so
        # callers don't have to pass the literal '{}'.
        if not params.strip():
            param_dict: dict[str, Any] = {}
        else:
            try:
                param_dict = json.loads(params)
            except json.JSONDecodeError as e:
                raise ValueError(f"Invalid JSON params: {e}") from e

            if not isinstance(param_dict, dict):
                raise ValueError('params must be a JSON object (e.g. {"key": "value"})')

        try:
            clean_params = _sanitize_template_params(param_dict, sanitizer)
        except PathValidationError as e:
            raise ValueError(str(e)) from e

        wf = create_from_template(template, clean_params)
        await audit.async_log(
            tool="create_workflow",
            action="created",
            extra={"template": template, "node_count": len(wf)},
        )
        return wf

    tool_fns["comfyui_create_workflow"] = comfyui_create_workflow

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    async def comfyui_modify_workflow(workflow: str, operations: str) -> dict[str, Any]:
        """Apply batch operations to a ComfyUI workflow.

        Operations execute sequentially in array order. If any operation fails,
        the call raises ``ValueError`` and the input workflow is left
        unmodified (atomic — operations are applied to a deep copy).

        Args:
            workflow (required): JSON string of the workflow to modify.
            operations (required): JSON string of an array of operation objects.

        Operation reference:

        - ``add_node`` — append a new node. Fields:
          ``{"op": "add_node", "class_type": "<NodeType>",
             "node_id": "<id>" (optional, auto-assigned if omitted),
             "inputs": {...} (optional default inputs)}``
        - ``remove_node`` — drop a node. Fields:
          ``{"op": "remove_node", "node_id": "<id>"}``
        - ``set_input`` — set or replace a single input value. Fields:
          ``{"op": "set_input", "node_id": "<id>",
             "input_name": "<key>", "value": <any>}``
        - ``connect`` — wire one node's output into another's input. Fields:
          ``{"op": "connect", "from_node": "<id>", "from_output": <int>,
             "to_node": "<id>", "to_input": "<key>"}``
        - ``disconnect`` — clear an existing input connection. Fields:
          ``{"op": "disconnect", "node_id": "<id>", "input_name": "<key>"}``

        Example:
            ``operations='[{"op": "set_input", "node_id": "3",
            "input_name": "steps", "value": 50},
            {"op": "add_node", "class_type": "LoraLoader"}]'``
        """
        if len(workflow.encode("utf-8")) > _MAX_WORKFLOW_JSON_BYTES:
            raise ValueError(
                f"Workflow JSON exceeds maximum size ({_MAX_WORKFLOW_JSON_BYTES} bytes)"
            )
        try:
            wf = json.loads(workflow)
        except json.JSONDecodeError as e:
            raise ValueError(f"Invalid JSON workflow: {e}") from e

        if not isinstance(wf, dict):
            raise ValueError("Workflow must be a JSON object keyed by node IDs")
        wf = cast(Workflow, wf)

        if len(operations.encode("utf-8")) > _MAX_WORKFLOW_JSON_BYTES:
            raise ValueError(
                f"operations JSON exceeds maximum size ({_MAX_WORKFLOW_JSON_BYTES} bytes)"
            )
        try:
            ops = json.loads(operations)
        except json.JSONDecodeError as e:
            raise ValueError(f"Invalid JSON operations: {e}") from e

        if not isinstance(ops, list) or not all(isinstance(op, dict) for op in ops):
            raise ValueError("Operations must be a JSON array of operation objects")

        result = apply_operations(wf, ops)
        await audit.async_log(
            tool="modify_workflow",
            action="modified",
            extra={"operations": len(ops), "node_count": len(result)},
        )
        return result

    tool_fns["comfyui_modify_workflow"] = comfyui_modify_workflow

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        )
    )
    async def comfyui_analyze_workflow(workflow: str) -> dict[str, Any]:
        """Analyze a ComfyUI workflow and return its structured shape.

        Unlike ``comfyui_summarize_workflow`` (which formats a human-readable
        text or Mermaid summary), this tool returns the raw analysis as a dict
        so callers can read individual fields directly without parsing prose.

        Args:
            workflow (required): JSON string of the workflow to analyze. The
                workflow JSON is a dict keyed by node ID; each value has
                ``class_type`` and ``inputs``.

        Returns:
            Dict with keys:

            - ``node_count`` (int): number of nodes in the workflow.
            - ``class_types`` (list[str]): every ``class_type`` in topological
              order.
            - ``flow`` (list[dict]): per-node info — ``node_id``, ``class_type``,
              ``display_name``, ``inputs`` — in topological order.
            - ``models`` (list[dict]): single-field loader values, e.g.
              ``[{"name": "v1-5-pruned.safetensors", "type": "checkpoints"}]``.
            - ``parameters`` (dict): flat key/value of common sampler/latent
              parameters extracted from the graph (``steps``, ``cfg``, ``width``,
              ``height``, etc.).
            - ``pipeline`` (str): coarse type — one of ``txt2img``,
              ``img2img``, ``upscale``, ``img2img -> upscale``,
              ``txt2img -> upscale``, or ``unknown``.
            - ``prompt_nodes`` (list[str]): ids of ``CLIPTextEncode`` nodes
              that are NOT wired into any sampler's ``negative`` input
              (the analyzer treats every non-negative CLIPTextEncode as
              a positive prompt — it does not separately verify that it
              is wired into a sampler's positive input).
            - ``negative_nodes`` (list[str]): ids of ``CLIPTextEncode`` nodes
              wired into a sampler's ``negative`` input.

        Display-name enrichment is best-effort via ComfyUI's ``/object_info``
        endpoint; if the server is unreachable, ``display_name`` falls back to
        the bare ``class_type``.
        """
        if len(workflow.encode("utf-8")) > _MAX_WORKFLOW_JSON_BYTES:
            raise ValueError(
                f"Workflow JSON exceeds maximum size ({_MAX_WORKFLOW_JSON_BYTES} bytes)"
            )
        try:
            wf = json.loads(workflow)
        except json.JSONDecodeError as e:
            raise ValueError(f"Invalid JSON workflow: {e}") from e

        if not isinstance(wf, dict):
            raise ValueError("Workflow must be a JSON object keyed by node IDs")
        wf = cast(Workflow, wf)

        # Best-effort enrichment from /object_info — analyzer handles None.
        object_info: dict[str, Any] | None = None
        with contextlib.suppress(httpx.HTTPError, OSError):
            object_info = await client.get_object_info()

        result = dict(_analyze_workflow(wf, object_info))
        await audit.async_log(
            tool="analyze_workflow",
            action="analyzed",
            extra={"node_count": result["node_count"], "pipeline": result["pipeline"]},
        )
        return result

    tool_fns["comfyui_analyze_workflow"] = comfyui_analyze_workflow

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        )
    )
    async def comfyui_validate_workflow(workflow: str) -> dict[str, Any]:
        """Validate a ComfyUI workflow for structural correctness and security.

        Checks: node structure, connection references, installed node types,
        available models, dangerous nodes, and suspicious inputs.

        Args:
            workflow (required): JSON string of the workflow to validate. API
                format is preferred; a UI export is converted with the live
                object_info schema.

        Returns:
            Dict with keys:

            - ``valid`` (bool): True only if there are zero entries in ``errors``.
            - ``errors`` (list[str]): blocking issues — invalid structure,
              connections that reference nonexistent nodes, ``class_type``
              not installed on the connected server, missing required
              inputs, security blocks, etc. Each entry is a human-readable
              string identifying the offending node id and what's wrong.
            - ``warnings`` (list[str]): non-blocking concerns — missing model
              files, dangerous node names, suspicious input patterns
              (e.g. ``__import__``), or a server-unreachable note when the
              installed-class_type check has to be skipped.
            - ``node_count`` (int): number of nodes in the workflow.
            - ``pipeline`` (str): coarse type — one of ``txt2img``,
              ``img2img``, ``upscale``, ``img2img -> upscale``,
              ``txt2img -> upscale``, or ``unknown``. (For the full
              structural breakdown, use ``comfyui_analyze_workflow``.)
        """
        if len(workflow.encode("utf-8")) > _MAX_WORKFLOW_JSON_BYTES:
            raise ValueError(
                f"Workflow JSON exceeds maximum size ({_MAX_WORKFLOW_JSON_BYTES} bytes)"
            )
        try:
            wf = json.loads(workflow)
        except json.JSONDecodeError as e:
            raise ValueError(f"Invalid JSON workflow: {e}") from e

        if not isinstance(wf, dict):
            raise ValueError("Workflow must be a JSON object keyed by node IDs")
        source_format = _detect_format(wf)
        wf = cast(Workflow, wf)
        wf, format_warnings = await _as_api_workflow(wf, client)

        result = await _validate_workflow(wf, client, inspector)
        if format_warnings:
            result["warnings"].extend(format_warnings)
        result["source_format"] = source_format
        await audit.async_log(
            tool="validate_workflow",
            action="validated",
            extra={
                "valid": result["valid"],
                "error_count": len(result["errors"]),
                "warning_count": len(result["warnings"]),
            },
        )
        return result

    tool_fns["comfyui_validate_workflow"] = comfyui_validate_workflow

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    async def comfyui_list_workflow_slots(workflow: str, node: str = "") -> dict[str, Any]:
        """List every editable slot in an API-format or UI-export workflow.

        A slot is one input value with a stable address: the node id, the field
        name, and (for subgraph interiors) the instance path. Links are reported
        with ``is_link=True`` and ``value_type="link"`` so callers know they are
        wiring, not a value that can be overridden.

        Args:
            workflow (required): Workflow JSON — either an API graph
                (``{node_id: {class_type, inputs}}``) or a UI export
                (``{"nodes": [...], "links": [...]}``).
            node (optional): Narrow to one node id, one qualified id
                (``"105:11"``), or one subgraph instance id (``"105"``).
                Defaults to an empty string, meaning every node.

        Returns:
            Dict with keys:

            - ``format`` (str): ``"api"`` or ``"ui"``.
            - ``count`` (int): number of slots returned.
            - ``slots`` (list[dict]): each entry has ``address`` (``node_id``,
              ``field``, ``path``, ``format``, ``qualified_id``), ``node_id``,
              ``qualified_id``, ``field``, ``class_type``, ``value``,
              ``value_type``, and ``is_link``.
        """
        limiter.check("list_workflow_slots")
        wf = _load_workflow(workflow)
        fmt = _detect_format(wf)
        slots = _list_slots(wf)
        if node:
            slots = [slot for slot in slots if _slot_matches(slot["address"], node)]
        views = [_slot_view(slot) for slot in slots]

        await audit.async_log(
            tool="list_workflow_slots",
            action="listed",
            extra={"count": len(views), "node": node, "format": fmt},
        )
        return {"format": fmt, "count": len(views), "slots": views}

    tool_fns["comfyui_list_workflow_slots"] = comfyui_list_workflow_slots

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    async def comfyui_set_workflow_slots(workflow: str, overrides: str) -> dict[str, Any]:
        """Set slot values by address and return the edited workflow plus a diff.

        The input workflow is never mutated: the edited document is a deep copy,
        so a failed override raises before any result is returned.

        Args:
            workflow (required): Workflow JSON (API graph or UI export).
            overrides (required): JSON object mapping an address to a new value.
                An address is ``"<node_id>:<field>"`` (for example
                ``"3:steps"``) or ``"<instance>:<node_id>:<field>"`` for a
                subgraph interior (for example ``"105:11:seed"``). As an escape
                hatch, a JSON array of
                ``{"address": {"node_id", "field", "path"?}, "value": ...}``
                objects is also accepted. Link inputs cannot be overridden.

        Returns:
            Dict with keys:

            - ``workflow`` (dict): the edited workflow (same format as input).
            - ``diff`` (dict): ``changes`` (address, class_type, old, new) and
              ``count``.
            - ``validation`` (dict): the fresh ``comfyui_validate_workflow``
              verdict for the edited document.

        Raises:
            ValueError: invalid JSON/shape, or an unknown/link address. The
                message names the offending address (``"3:steps"``).
        """
        _check_workflow_limit("set_workflow_slots")
        wf = _load_workflow(workflow)
        parsed_overrides = _parse_slot_overrides(overrides)

        # apply_overrides works on a deep copy and raises before returning on a
        # bad address, so the caller's document is never partially edited.
        new_wf, diff = _apply_overrides(wf, parsed_overrides)
        validation = await _validate_workflow(new_wf, client, inspector)

        await audit.async_log(
            tool="set_workflow_slots",
            action="modified",
            extra={
                "overrides": len(parsed_overrides),
                "count": diff["count"],
                "valid": validation["valid"],
            },
        )
        return {"workflow": new_wf, "diff": diff, "validation": validation}

    tool_fns["comfyui_set_workflow_slots"] = comfyui_set_workflow_slots

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    async def comfyui_diff_workflows(left: str, right: str) -> dict[str, Any]:
        """Return the structural difference between two workflows.

        Both arguments may be API graphs or UI exports. Nodes are matched by
        (qualified) node id; changed inputs and link wiring are reported
        separately so a seed change is distinguishable from a rewire.

        Args:
            left (required): Baseline workflow JSON.
            right (required): Comparison workflow JSON.

        Returns:
            Dict with keys ``added_nodes``, ``removed_nodes``,
            ``changed_inputs`` (node_id, field, path, class_type, old, new,
            old_present, new_present), ``changed_links`` (the same fields plus
            normalised ``old_link``/``new_link`` endpoints), and ``has_changes``.
        """
        limiter.check("diff_workflows")
        left_wf = _load_workflow(left, "left workflow")
        right_wf = _load_workflow(right, "right workflow")

        diff = _diff_workflows(left_wf, right_wf)
        result: dict[str, Any] = {
            "added_nodes": diff["added_nodes"],
            "removed_nodes": diff["removed_nodes"],
            "changed_inputs": diff["changed_inputs"],
            "changed_links": diff["changed_links"],
            "has_changes": diff["has_changes"],
        }
        await audit.async_log(
            tool="diff_workflows",
            action="diffed",
            extra={
                "added": len(diff["added_nodes"]),
                "removed": len(diff["removed_nodes"]),
                "changed_inputs": len(diff["changed_inputs"]),
                "changed_links": len(diff["changed_links"]),
            },
        )
        return result

    tool_fns["comfyui_diff_workflows"] = comfyui_diff_workflows

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    async def comfyui_repair_workflow(workflow: str, validation: str, fixes: str) -> dict[str, Any]:
        """Apply an explicit, allowlisted fix list to a workflow.

        Repair never redesigns the graph: every change must be named by the
        caller and use a supported fix code (``missing_required_input``,
        ``dangling_link``, or ``node_replacement``). Unknown or unsafe fixes are
        reported under ``unfixable`` instead of being guessed at. The returned
        workflow is a deep copy; the input is never mutated.

        Missing/restored values come from a live ``object_info`` snapshot when
        the server is reachable; offline, a fix that needs a default becomes
        ``unfixable``. ``node_replacement`` is checked against the server's
        replacement map when one is advertised.

        Args:
            workflow (required): Workflow JSON (API graph).
            validation (required): JSON validation report (accepted for
                provenance; pass ``""`` or ``"null"`` when there is none).
            fixes (required): JSON array of fix objects, each with ``code`` and
                ``node_id`` (or ``qualified_id``/``path``), plus ``field`` for
                input fixes or ``replacement`` for a class-type fix.

        Returns:
            Dict with keys ``workflow`` (repaired copy), ``applied``,
            ``unfixable``, ``diff`` (structural diff from the input), and
            ``validation`` (a fresh ``comfyui_validate_workflow`` verdict).
        """
        _check_workflow_limit("repair_workflow")
        wf = _load_workflow(workflow)
        report = _load_optional_object(validation, "validation")
        fix_list = _parse_fix_list(fixes)

        object_info: dict[str, Any] | None = None
        node_replacements: dict[str, Any] | None = None
        with contextlib.suppress(httpx.HTTPError, OSError):
            object_info = await client.get_object_info()
        with contextlib.suppress(httpx.HTTPError, OSError):
            node_replacements = await client.get_node_replacements()

        result = _repair_workflow(
            wf,
            report,
            fix_list,
            object_info=object_info,
            node_replacements=node_replacements,
        )
        fresh_validation = await _validate_workflow(
            cast(Workflow, result["workflow"]), client, inspector
        )
        repaired: dict[str, Any] = {
            "workflow": result["workflow"],
            "applied": result["applied"],
            "unfixable": result["unfixable"],
            "diff": result["diff"],
            "validation": fresh_validation,
        }

        await audit.async_log(
            tool="repair_workflow",
            action="repaired",
            extra={
                "applied": len(result["applied"]),
                "unfixable": len(result["unfixable"]),
                "valid": fresh_validation["valid"],
            },
        )
        return repaired

    tool_fns["comfyui_repair_workflow"] = comfyui_repair_workflow

    return tool_fns
