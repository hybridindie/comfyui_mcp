"""Generation tools: image generation, workflow execution, and summarization."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import random
from typing import Annotated, Any, Literal

import httpx
from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from comfyui_mcp.approvals import (
    DEFAULT_APPROVAL_TIMEOUT_SECONDS,
    ApprovalExpiredError,
    ApprovalStore,
    UnknownApprovalError,
)
from comfyui_mcp.audit import AuditLogger
from comfyui_mcp.client import ComfyUIClient
from comfyui_mcp.policy import POLICY_PROFILE_STATE_KEY, PolicyEngine, PolicyProfile
from comfyui_mcp.progress import WebSocketProgress
from comfyui_mcp.security.consent import read_approval, request_approval, uses_input_required
from comfyui_mcp.security.inspector import (
    WorkflowBlockedError,
    WorkflowInspector,
    uses_server_replacement,
)
from comfyui_mcp.security.model_checker import ModelChecker
from comfyui_mcp.security.rate_limit import RateLimiter
from comfyui_mcp.security.sanitizer import PathSanitizer
from comfyui_mcp.workflow.convert import ui_to_api as _ui_to_api
from comfyui_mcp.workflow.slots import detect_format as _detect_format
from comfyui_mcp.workflow.templates import create_from_template as _create_from_template
from comfyui_mcp.workflow.types import Workflow
from comfyui_mcp.workflow.validation import INPUT_NODE_TYPES as _INPUT_NODE_TYPES
from comfyui_mcp.workflow.validation import SAMPLER_NODE_TYPES as _SAMPLER_NODE_TYPES
from comfyui_mcp.workflow.validation import WorkflowAnalysis, _link_source
from comfyui_mcp.workflow.validation import analyze_workflow as _analyze_workflow

MAX_WIDTH = 4096
MAX_HEIGHT = 4096
MIN_DIMENSION = 64

_MAX_WORKFLOW_JSON_BYTES = 10 * 1024 * 1024  # 10 MB
_MAX_BATCH_SIZE = 8


def _validate_steps(steps: int) -> None:
    if steps < 1 or steps > 100:
        raise ValueError("steps must be between 1 and 100")


def _validate_cfg(cfg: float) -> None:
    if cfg < 1.0 or cfg > 30.0:
        raise ValueError("cfg must be between 1.0 and 30.0")


def _validate_strength(strength: float) -> None:
    if not 0.0 <= strength <= 1.0:
        raise ValueError("strength must be between 0.0 and 1.0")


# -- Annotated field types for Pydantic schema generation --
# These provide JSON schema constraints (ge, le, etc.) and descriptions
# that MCP clients use for tool parameter documentation and validation.
# Manual validators above are kept for direct-call safety (e.g. tests).

StepsField = Annotated[int, Field(description="Number of sampling steps", ge=1, le=100)]
CfgField = Annotated[
    float,
    Field(description="Classifier-free guidance scale", ge=1.0, le=30.0),
]
StrengthField = Annotated[
    float,
    Field(description="How much to deviate from the input image", ge=0.0, le=1.0),
]
WidthField = Annotated[
    int,
    Field(description="Image width in pixels", ge=MIN_DIMENSION, le=MAX_WIDTH),
]
HeightField = Annotated[
    int,
    Field(description="Image height in pixels", ge=MIN_DIMENSION, le=MAX_HEIGHT),
]
ImageFileField = Annotated[
    str,
    Field(description="Filename of the image in ComfyUI's input directory"),
]
ModelNameField = Annotated[
    str,
    Field(description="Checkpoint model name (leave empty for default)"),
]
NegativePromptField = Annotated[str, Field(description="What to avoid in the output")]
WaitField = Annotated[
    bool,
    Field(description="If True, block until complete and return result"),
]


def _validate_workflow_json(raw: str) -> Workflow:
    """Parse and validate workflow JSON string."""
    if len(raw.encode("utf-8")) > _MAX_WORKFLOW_JSON_BYTES:
        raise ValueError(f"Workflow JSON exceeds maximum size ({_MAX_WORKFLOW_JSON_BYTES} bytes)")
    try:
        wf = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"Invalid JSON workflow: {e}") from e
    if not isinstance(wf, dict):
        raise ValueError("Workflow JSON must be a JSON object at the top level")
    return wf  # type: ignore[return-value]  # JSON object; runtime checks in callers


def _validate_image_filename(filename: str, sanitizer: PathSanitizer) -> str:
    """Validate an image filename for use in workflow tools."""
    return sanitizer.validate_filename(filename)


async def _validate_model_via_resource(
    *,
    folder: str,
    model: str,
    ctx: Context | None,
) -> None:
    """Preflight: confirm a named model exists by reading the comfyui://models
    resource (#140). Reuses the resource layer instead of calling
    client.get_models directly. Fails fast (ValueError) when the model is
    absent — no /prompt round-trip. When ctx is None (direct/test callers),
    skip the check (keep the pre-existing behavior).
    """
    if ctx is None or not model:
        return None
    result = await ctx.read_resource(f"comfyui://models/{folder}")
    models: list[str] = []
    for content in getattr(result, "contents", []) or []:
        raw = getattr(content, "content", None)
        if isinstance(raw, str):
            try:
                payload = json.loads(raw)
                if isinstance(payload, dict) and "models" in payload:
                    models = list(payload["models"])
                    break
            except json.JSONDecodeError:
                continue
    if model not in models:
        raise ValueError(
            f"Model '{model}' not found in folder '{folder}' "
            f"(available: {len(models)} models). Use comfyui_list_models or the "
            f"comfyui://models/{folder} resource to discover available models."
        )
    return None


async def _active_policy_profile(
    ctx: Context | None,
    policy_engine: PolicyEngine | None,
) -> PolicyProfile | None:
    """The profile published for the currently-selected target, if any.

    PolicyMiddleware runs before the tool body and stores the selected
    target's ``policy_profile`` in the request-scoped state. Direct callers
    (``ctx=None``) and tests keep the engine's default profile.
    """
    if ctx is None or policy_engine is None:
        return None
    try:
        profile_name = await ctx.get_state(POLICY_PROFILE_STATE_KEY)
    except Exception:
        return None
    if not profile_name:
        return None
    return policy_engine.profile_for(str(profile_name))


async def _to_api_workflow(
    workflow: Workflow,
    client: ComfyUIClient,
) -> tuple[Workflow, list[str]]:
    """Convert a UI export to API format, or return an API graph unchanged."""
    if _detect_format(workflow) == "api":
        return workflow, []
    object_info: dict[str, Any] | None = None
    with contextlib.suppress(httpx.HTTPError, OSError):
        object_info = await client.get_object_info()
    api, warnings = _ui_to_api(workflow, object_info=object_info)
    return api, warnings


async def _submit_workflow(
    *,
    wf: dict[str, Any],
    tool_name: str,
    success_message: str,
    wait: bool,
    client: ComfyUIClient,
    audit: AuditLogger,
    inspector: WorkflowInspector,
    progress: WebSocketProgress | None,
    stream_events: bool = False,
    model_checker: ModelChecker | None = None,
    inspect_extra: dict[str, Any] | None = None,
    ctx: Context | None = None,
    partial_execution_targets: list[str] | None = None,
    policy_engine: PolicyEngine | None = None,
    policy_arguments: dict[str, Any] | None = None,
    approval_store: ApprovalStore | None = None,
    approval_timeout: float = DEFAULT_APPROVAL_TIMEOUT_SECONDS,
    format_warnings: list[str] | None = None,
) -> dict[str, Any]:
    """Inspect, submit, and optionally wait for a workflow.

    Returns a unified envelope regardless of wait/stream mode:

        {
            "status": "submitted" | "completed" | "interrupted" | "error" | "timeout",
            "prompt_id": "<uuid>",
            "warnings": [...]              # only when inspector produced warnings
            # The following appear only when wait=True or stream_events=True:
            "outputs": [...],
            "elapsed_seconds": float,
            "step" / "total_steps" / ...   # from ProgressState.to_dict() when set
            "events": [...]                # only stream_events=True
        }

    ``success_message`` is preserved in the audit log but no longer surfaces in
    the return value — callers consume structured fields.

    Elicitation gate (Phase 5): when ``ctx`` is provided and the inspector is
    in enforce mode with warnings, the user is asked to confirm before
    submission. A decline/cancel or an accept with data=False raises
    WorkflowBlockedError without calling post_prompt. When ``ctx`` is None
    (direct/test callers), the pre-existing behavior is preserved —
    WorkflowBlockedError is raised immediately in enforce mode with warnings.
    """
    # Fetch server-side node replacement map (#111). The server rewrites
    # class_types before validation, so what executes may differ from what we
    # vet. Warn for any submitted class_type that has a replacement.
    node_replacements: dict[str, Any] | None = None
    with contextlib.suppress(httpx.HTTPError, OSError):
        node_replacements = await client.get_node_replacements()
    known_node_types: set[str] | None = None
    if node_replacements and uses_server_replacement(wf, node_replacements):
        # Only needed to flag replacement targets that are not installed. The
        # object_info payload is large, so fetch it only when a replacement
        # actually applies (and it is cached client-side for 5 minutes).
        with contextlib.suppress(httpx.HTTPError, OSError):
            known_node_types = set((await client.get_object_info()).keys())
    inspection = inspector.inspect(
        wf,
        node_replacements=node_replacements,
        known_node_types=known_node_types,
    )
    if model_checker is not None:
        model_warnings = await model_checker.check_models(wf, client)
        if model_warnings:
            inspection.warnings.extend(model_warnings)
            if inspector.mode == "enforce" and not ctx:
                raise WorkflowBlockedError(f"Workflow blocked — missing models: {model_warnings}")

    log_kwargs: dict[str, Any] = {
        "tool": tool_name,
        "action": "inspected",
        "nodes_used": inspection.nodes_used,
        "warnings": inspection.warnings,
    }
    extra = dict(inspect_extra or {})
    if inspector.policy.is_configured:
        extra["policy"] = inspector.policy.describe()
    if extra:
        log_kwargs["extra"] = extra
    if model_checker is not None:
        log_kwargs["status"] = "allowed"
    await audit.async_log(**log_kwargs)

    # Policy gate: decide allow / deny / require_approval from the inspected node
    # types before any submission reaches POST /prompt. The decision (including
    # the profile and deciding rule) is audited; tool arguments are redacted by
    # the AuditLogger. A deny raises ToolError before the request is sent.
    if policy_engine is not None:
        active_profile = await _active_policy_profile(ctx, policy_engine)
        decision = policy_engine.evaluate(inspection.nodes_used, tool_name, profile=active_profile)
        policy_extra: dict[str, Any] = {
            "decision": decision.decision,
            "profile": decision.profile,
            "rule": decision.rule,
            "arguments": dict(policy_arguments or {}),
        }
        if decision.warnings:
            policy_extra["warnings"] = list(decision.warnings)
        await audit.async_log(
            tool=tool_name,
            action="policy_decision",
            nodes_used=inspection.nodes_used,
            extra=policy_extra,
        )
        if decision.decision == "deny":
            raise ToolError(
                f"Workflow denied by policy profile {decision.profile!r}: {decision.rule}"
            )
        if decision.decision == "require_approval":
            # Policy approval gate: the agent cannot resolve this itself. Create
            # a bounded pending approval, ask the human through the same
            # elicitation channel the inspector gate uses, and let the
            # submission proceed only on an explicit in-time approval. Denial,
            # expiry, or a client that cannot elicit all fail closed before
            # POST /prompt.
            store = approval_store if approval_store is not None else ApprovalStore()
            approval = store.create(
                profile=decision.profile,
                tool=tool_name,
                ttl_seconds=approval_timeout,
            )
            await audit.async_log(
                tool=tool_name,
                action="approval_requested",
                extra={
                    **approval.to_dict(),
                    "rule": decision.rule,
                    "warnings": list(decision.warnings),
                },
            )
            elicit = getattr(ctx, "elicit", None) if ctx is not None else None
            if not callable(elicit):
                await audit.async_log(
                    tool=tool_name,
                    action="approval_unavailable",
                    extra=approval.to_dict(),
                )
                raise ToolError(
                    f"Workflow requires human approval by profile "
                    f"{decision.profile!r} ({decision.rule}), but this client "
                    f"cannot elicit a human decision. Nothing was submitted. "
                    f"Pending approval id {approval.approval_id} was not approved; "
                    f"ask the operator to approve from a client that supports "
                    f"elicitation and resubmit."
                )
            try:
                elicit_result = await asyncio.wait_for(
                    elicit(
                        message=(
                            f"Workflow submission for {tool_name} requires approval "
                            f"by policy profile {decision.profile!r} "
                            f"({decision.rule}). Approve this run?"
                        ),
                        response_type=bool,
                    ),
                    timeout=approval_timeout,
                )
            except TimeoutError:
                store.force_expire(approval.approval_id)
                await audit.async_log(
                    tool=tool_name,
                    action="approval_expired",
                    extra={
                        **approval.to_dict(),
                        "reason": "timeout",
                        "rule": decision.rule,
                    },
                )
                raise ToolError(
                    f"Workflow blocked — approval id {approval.approval_id} "
                    f"expired before a human responded. Nothing was submitted."
                ) from None
            action = getattr(elicit_result, "action", None)
            accepted = action == "accept"
            data = getattr(elicit_result, "data", None) if accepted else None
            if not (accepted and data is True):
                try:
                    store.resolve(approval.approval_id, approved=False)
                except (ApprovalExpiredError, UnknownApprovalError):
                    # Mirror the accept path: the approval can no longer be
                    # resolved (expired or lost from the store). Fail closed
                    # with the same structured audit record and error instead
                    # of leaking a raw KeyError/RuntimeError to the caller.
                    await audit.async_log(
                        tool=tool_name,
                        action="approval_expired",
                        extra={
                            **approval.to_dict(),
                            "reason": "expired",
                            "rule": decision.rule,
                        },
                    )
                    raise ToolError(
                        f"Workflow blocked — approval id {approval.approval_id} "
                        f"expired before it could be applied. Nothing was submitted."
                    ) from None
                await audit.async_log(
                    tool=tool_name,
                    action="approval_denied",
                    extra={
                        **approval.to_dict(),
                        "reason": action or "no_explicit_approval",
                        "rule": decision.rule,
                    },
                )
                raise ToolError(
                    f"Workflow blocked — approval id {approval.approval_id} was "
                    f"not approved (profile {decision.profile!r}, {decision.rule}). "
                    f"Nothing was submitted."
                )
            try:
                store.resolve(approval.approval_id, approved=True)
            except (ApprovalExpiredError, UnknownApprovalError):
                await audit.async_log(
                    tool=tool_name,
                    action="approval_expired",
                    extra={
                        **approval.to_dict(),
                        "reason": "expired",
                        "rule": decision.rule,
                    },
                )
                raise ToolError(
                    f"Workflow blocked — approval id {approval.approval_id} "
                    f"expired before it could be applied. Nothing was submitted."
                ) from None
            await audit.async_log(
                tool=tool_name,
                action="approval_granted",
                extra={**approval.to_dict(), "rule": decision.rule},
            )

    # Elicitation gate (Phase 5): in enforce mode with warnings, ask the user
    # to confirm before submitting. Only fires when ctx is provided (a live
    # MCP request). Direct/test callers (ctx=None) keep the pre-existing
    # behavior — WorkflowBlockedError is raised below for enforce + warnings.

    # Enforce-mode warning policy. Hard policy violations (deny_nodes,
    # max_nodes, model folders) already raised inside inspect(); this gate
    # decides what a remaining warning means.
    if inspection.warnings and inspector.mode == "enforce":
        if inspector.on_warning == "allow":
            await audit.async_log(
                tool=tool_name,
                action="policy_allowed",
                extra={"warnings": inspection.warnings},
            )
        elif inspector.on_warning == "block":
            await audit.async_log(
                tool=tool_name,
                action="policy_blocked",
                extra={"warnings": inspection.warnings},
            )
            raise WorkflowBlockedError(
                "Workflow blocked by policy — warnings: " + "; ".join(inspection.warnings)
            )
        else:
            prompt = (
                f"Workflow has {len(inspection.warnings)} warning(s) in enforce mode: "
                f"{inspection.warnings}. Proceed with submission?"
            )
            if ctx is not None:
                if uses_input_required(ctx):
                    if ctx.input_responses is None:
                        await audit.async_log(
                            tool=tool_name,
                            action="eliciting_confirmation",
                            extra={
                                "warnings": inspection.warnings,
                                "channel": "input_required",
                            },
                        )
                        # The SDK passes an InputRequiredResult through even when
                        # the tool is annotated with its normal return shape.
                        return request_approval(prompt)  # type: ignore[return-value]
                    if not read_approval(ctx):
                        await audit.async_log(
                            tool=tool_name,
                            action="elicitation_declined",
                            extra={
                                "warnings": inspection.warnings,
                                "channel": "input_required",
                            },
                        )
                        raise WorkflowBlockedError(
                            f"Workflow blocked by user — dangerous nodes: {inspection.warnings}"
                        )
                    await audit.async_log(
                        tool=tool_name,
                        action="confirmed",
                        extra={
                            "warnings": inspection.warnings,
                            "channel": "input_required",
                        },
                    )
                else:
                    await audit.async_log(
                        tool=tool_name,
                        action="eliciting_confirmation",
                        extra={"warnings": inspection.warnings},
                    )
                    elicit_result = await ctx.elicit(
                        message=prompt,
                        response_type=bool,
                    )
                    action = getattr(elicit_result, "action", None)
                    accepted = action == "accept"
                    data = getattr(elicit_result, "data", None) if accepted else None
                    if not (accepted and data is True):
                        await audit.async_log(
                            tool=tool_name,
                            action="elicitation_declined",
                            extra={"action": action, "warnings": inspection.warnings},
                        )
                        raise WorkflowBlockedError(
                            f"Workflow blocked by user — dangerous nodes: {inspection.warnings}"
                        )
            else:
                raise WorkflowBlockedError(
                    f"Workflow blocked — dangerous nodes: {inspection.warnings}"
                )

    # Fail fast if the caller asked us to wait but no progress tracker is
    # wired in — otherwise we'd silently return a submitted envelope and the
    # `wait` parameter would be a lie.
    if (wait or stream_events) and progress is None:
        raise RuntimeError("Progress tracking is not configured")

    should_use_ws = wait or stream_events
    ws_client_id = progress.new_client_id() if should_use_ws and progress is not None else None
    response = await client.post_prompt(
        wf,
        client_id=ws_client_id,
        partial_execution_targets=partial_execution_targets,
    )
    prompt_id_raw = response.get("prompt_id")
    if not isinstance(prompt_id_raw, str) or not prompt_id_raw:
        # An empty / missing / non-string prompt_id means the upstream POST
        # didn't actually queue the job — surfacing a fabricated "unknown"
        # would create an envelope that looks successful but can't be tracked.
        await audit.async_log(
            tool=tool_name,
            action="missing_prompt_id",
            extra={"response": response},
        )
        raise RuntimeError(f"ComfyUI /prompt response did not include a prompt_id: {response!r}")
    prompt_id = prompt_id_raw
    await audit.async_log(
        tool=tool_name,
        action="submitted",
        prompt_id=prompt_id,
        extra={"success_message": success_message},
    )

    def _attach_warnings(envelope: dict[str, Any]) -> dict[str, Any]:
        warnings = list(inspection.warnings)
        warnings.extend(format_warnings or [])
        if warnings:
            envelope["warnings"] = warnings
        return envelope

    if stream_events:
        # progress is guaranteed non-None by the early check above; the assert
        # lets mypy narrow the Optional type.
        assert progress is not None
        state, events = await progress.wait_for_completion_with_events(
            prompt_id,
            client_id=ws_client_id,
        )
        # #140: report progress as MCP notifications when a Context is available.
        # Each progress event in the stream surfaces to the client live instead
        # of requiring it to poll get_progress. Direct callers (ctx=None) skip.
        if ctx is not None:
            for event in events:
                if isinstance(event, dict) and event.get("type") == "progress":
                    data = event.get("data", {}) or {}
                    step = data.get("value")
                    total = data.get("max")
                    if isinstance(step, (int, float)) and isinstance(total, (int, float)):
                        await ctx.report_progress(float(step), float(total))
            if state.step is not None and state.total_steps is not None:
                await ctx.report_progress(float(state.step), float(state.total_steps))
        await audit.async_log(
            tool=tool_name,
            action="stream_completed",
            prompt_id=prompt_id,
            extra={"status": state.status, "elapsed": state.elapsed_seconds, "events": len(events)},
        )
        envelope = state.to_dict()
        envelope["events"] = events
        return _attach_warnings(envelope)

    if wait:
        assert progress is not None
        state = await progress.wait_for_completion(prompt_id, client_id=ws_client_id)
        await audit.async_log(
            tool=tool_name,
            action="completed",
            prompt_id=prompt_id,
            extra={"status": state.status, "elapsed": state.elapsed_seconds},
        )
        envelope = state.to_dict()
        return _attach_warnings(envelope)

    return _attach_warnings({"status": "submitted", "prompt_id": prompt_id})


# Default txt2img workflow — uses standard ComfyUI nodes
_DEFAULT_TXT2IMG: dict[str, dict[str, Any]] = {
    "3": {
        "class_type": "KSampler",
        "inputs": {
            "seed": 0,
            "steps": 20,
            "cfg": 7.0,
            "sampler_name": "euler",
            "scheduler": "normal",
            "denoise": 1.0,
            "model": ["4", 0],
            "positive": ["6", 0],
            "negative": ["7", 0],
            "latent_image": ["5", 0],
        },
    },
    "4": {
        "class_type": "CheckpointLoaderSimple",
        "inputs": {"ckpt_name": "v1-5-pruned-emaonly.safetensors"},
    },
    "5": {
        "class_type": "EmptyLatentImage",
        "inputs": {"width": 512, "height": 512, "batch_size": 1},
    },
    "6": {
        "class_type": "CLIPTextEncode",
        "inputs": {"text": "", "clip": ["4", 1]},
    },
    "7": {
        "class_type": "CLIPTextEncode",
        "inputs": {"text": "bad quality, blurry", "clip": ["4", 1]},
    },
    "8": {
        "class_type": "VAEDecode",
        "inputs": {"samples": ["3", 0], "vae": ["4", 2]},
    },
    "9": {
        "class_type": "SaveImage",
        "inputs": {"filename_prefix": "comfyui-mcp", "images": ["8", 0]},
    },
}


def _build_txt2img_workflow(
    prompt: str,
    negative_prompt: str = "bad quality, blurry",
    width: int = 512,
    height: int = 512,
    steps: int = 20,
    cfg: float = 7.0,
    model: str = "",
) -> dict:
    """Build a txt2img workflow from parameters."""
    wf = copy.deepcopy(_DEFAULT_TXT2IMG)
    wf["6"]["inputs"]["text"] = prompt
    wf["7"]["inputs"]["text"] = negative_prompt
    wf["5"]["inputs"]["width"] = width
    wf["5"]["inputs"]["height"] = height
    wf["3"]["inputs"]["steps"] = steps
    wf["3"]["inputs"]["cfg"] = cfg
    if model:
        wf["4"]["inputs"]["ckpt_name"] = model
    return wf


def _format_summary(analysis: WorkflowAnalysis) -> str:
    """Format an analysis dict into a human-readable summary."""
    lines: list[str] = []

    node_count = analysis["node_count"]
    node_word = "node" if node_count == 1 else "nodes"
    lines.append(f"Workflow: {node_count} {node_word}")
    lines.append(f"Pipeline: {analysis['pipeline']}")

    if analysis["models"]:
        model_strs = [f"{m['name']} ({m['type']})" for m in analysis["models"]]
        lines.append(f"Models: {', '.join(model_strs)}")

    if analysis["flow"]:
        flow_parts: list[str] = []
        for node in analysis["flow"]:
            label = node["display_name"]
            # Add key inline params for specific node types
            ct = node["class_type"]
            inputs = node["inputs"]
            if ct == "EmptyLatentImage" and "width" in inputs and "height" in inputs:
                label += f"({inputs['width']}x{inputs['height']})"
            elif ct in _SAMPLER_NODE_TYPES:
                params = []
                if "steps" in inputs:
                    params.append(f"steps={inputs['steps']}")
                if "cfg" in inputs:
                    params.append(f"cfg={inputs['cfg']}")
                if params:
                    label += f"({', '.join(params)})"
            flow_parts.append(label)
        lines.append(f"Flow: {' -> '.join(flow_parts)}")

    for node_id in analysis["prompt_nodes"]:
        lines.append(f"Prompt: node {node_id} (CLIPTextEncode)")
    for node_id in analysis["negative_nodes"]:
        lines.append(f"Negative: node {node_id} (CLIPTextEncode)")

    if analysis["parameters"]:
        param_strs = [f"{k}={v}" for k, v in analysis["parameters"].items()]
        lines.append(f"Parameters: {', '.join(param_strs)}")

    return "\n".join(lines)


def _escape_mermaid_text(value: object) -> str:
    """Escape text used in Mermaid node labels.

    HTML-escapes special characters so that user-controlled workflow values
    (model names, prompt text, etc.) cannot inject markup or break Mermaid
    diagrams in renderers that parse label content as HTML.
    The order matters: '&' must be replaced before '<'/'>' to avoid
    double-escaping.
    """
    text = str(value)
    text = text.replace("&", "&amp;")
    text = text.replace("<", "&lt;")
    text = text.replace(">", "&gt;")
    text = text.replace('"', "&#34;")
    return text.replace("\n", " ")


def _classify_node_style(class_type: str) -> str:
    """Map class types to Mermaid style categories."""
    if class_type in _SAMPLER_NODE_TYPES:
        return "sampler"
    if class_type in {"SaveImage", "PreviewImage", "SaveAnimatedWEBP", "SaveVideo"}:
        return "output"
    if "Encode" in class_type or class_type.endswith("Encoder"):
        return "encoder"
    if class_type in _INPUT_NODE_TYPES or "Loader" in class_type:
        return "loader"
    return "default"


def _format_node_subtitle(node: dict[str, Any]) -> str:
    """Build compact node subtitle with key parameters for diagram readability."""
    ct = node["class_type"]
    inputs = node["inputs"]
    if ct in {"CheckpointLoaderSimple", "CheckpointLoader"} and "ckpt_name" in inputs:
        return _escape_mermaid_text(inputs["ckpt_name"])
    if ct == "EmptyLatentImage" and "width" in inputs and "height" in inputs:
        return f"{inputs['width']}x{inputs['height']}"
    if ct in _SAMPLER_NODE_TYPES:
        parts: list[str] = []
        if "steps" in inputs:
            parts.append(f"steps={inputs['steps']}")
        if "cfg" in inputs:
            parts.append(f"cfg={inputs['cfg']}")
        return ", ".join(parts)
    if ct == "CLIPTextEncode" and "text" in inputs:
        text = _escape_mermaid_text(inputs["text"])
        return text if len(text) <= 48 else f"{text[:45]}..."
    return ""


def _edge_label_for_input(input_name: str) -> str:
    """Map ComfyUI input names to readable Mermaid edge labels."""
    mapping = {
        "model": "MODEL",
        "clip": "CLIP",
        "vae": "VAE",
        "positive": "CONDITIONING",
        "negative": "CONDITIONING",
        "latent_image": "LATENT",
        "samples": "LATENT",
        "image": "IMAGE",
        "images": "IMAGE",
    }
    return mapping.get(input_name, input_name.upper())


def _format_mermaid(analysis: WorkflowAnalysis) -> str:
    """Format an analysis dict as a Mermaid flowchart."""
    lines: list[str] = ["flowchart LR"]

    styles: dict[str, str] = {}
    for node in analysis["flow"]:
        node_id = node["node_id"]
        graph_id = f"n{node_id}"
        title = _escape_mermaid_text(node["display_name"])
        subtitle = _format_node_subtitle(node)
        label = f"{title}<br/>{subtitle}" if subtitle else title
        lines.append(f'    {graph_id}["{label}"]')
        styles[graph_id] = _classify_node_style(node["class_type"])

    node_ids = {n["node_id"] for n in analysis["flow"]}
    for node in analysis["flow"]:
        child_graph_id = f"n{node['node_id']}"
        for input_name, value in node["inputs"].items():
            parent_id = _link_source(value)
            if parent_id and parent_id in node_ids:
                parent_graph_id = f"n{parent_id}"
                label = _edge_label_for_input(input_name)
                lines.append(f"    {parent_graph_id} -->|{label}| {child_graph_id}")

    lines.extend(
        [
            "    classDef loader fill:#d9ebff,stroke:#1d4e89,color:#0b2239;",
            "    classDef sampler fill:#d8f3dc,stroke:#2d6a4f,color:#0b2818;",
            "    classDef encoder fill:#fde2c5,stroke:#b96a00,color:#3d2400;",
            "    classDef output fill:#ffd8d8,stroke:#a4161a,color:#3b090a;",
            "    classDef default fill:#eef1f4,stroke:#6b7280,color:#111827;",
        ]
    )
    for graph_id, style in styles.items():
        lines.append(f"    class {graph_id} {style};")

    return "\n".join(lines)


def register_generation_tools(
    mcp: FastMCP,
    client: ComfyUIClient,
    audit: AuditLogger,
    limiter: RateLimiter,
    inspector: WorkflowInspector,
    *,
    read_limiter: RateLimiter | None = None,
    progress: WebSocketProgress | None = None,
    model_checker: ModelChecker | None = None,
    sanitizer: PathSanitizer,
    policy_engine: PolicyEngine | None = None,
    approval_store: ApprovalStore | None = None,
    approval_timeout: float = DEFAULT_APPROVAL_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Register generation tools."""
    tool_fns: dict[str, Any] = {}
    # One store per server instance so pending approvals are bounded and
    # measurable across calls; tests may inject their own store/clock.
    store = approval_store if approval_store is not None else ApprovalStore()

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=True,
        )
    )
    async def comfyui_run_workflow(
        workflow: str,
        wait: bool = False,
        partial_execution_targets: Annotated[
            list[str] | None,
            Field(
                description=(
                    "Optional node IDs to (re)execute; everything not listed is served "
                    "from ComfyUI's execution cache — use for cheap iterative re-runs "
                    "after tweaking a subset of nodes. Node IDs come from the workflow "
                    "JSON keys. Older servers without partial-execution support will "
                    "reject this; omit it for full runs."
                ),
            ),
        ] = None,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Submit an arbitrary ComfyUI workflow for execution.

        See also: comfyui_run_workflow_stream for a streaming variant that emits
        per-node progress events while the workflow executes.

        Args:
            workflow: JSON string of a ComfyUI workflow. API format is preferred;
                      a UI export is converted with the live object_info schema.
            wait: If True, block until execution completes and return structured result
                  with status, outputs, and elapsed time. If False (default), return
                  immediately with just the prompt_id.
        """
        wf = _validate_workflow_json(workflow)
        wf, format_warnings = await _to_api_workflow(wf, client)
        if partial_execution_targets:
            unknown = [nid for nid in partial_execution_targets if nid not in wf]
            if unknown:
                raise ValueError(f"partial_execution_targets reference unknown node IDs: {unknown}")

        return await _submit_workflow(
            wf=wf,
            tool_name="run_workflow",
            success_message="Workflow submitted.",
            wait=wait,
            client=client,
            audit=audit,
            inspector=inspector,
            progress=progress,
            stream_events=False,
            model_checker=model_checker,
            ctx=ctx,
            partial_execution_targets=partial_execution_targets,
            policy_engine=policy_engine,
            approval_store=store,
            approval_timeout=approval_timeout,
            policy_arguments={"workflow": wf},
            format_warnings=format_warnings,
        )

    tool_fns["comfyui_run_workflow"] = comfyui_run_workflow

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=True,
        )
    )
    async def comfyui_run_workflow_stream(
        workflow: str,
        partial_execution_targets: Annotated[
            list[str] | None,
            Field(
                description=(
                    "Optional node IDs to (re)execute; the rest is served from "
                    "ComfyUI's execution cache (partial execution). Omit for full runs."
                ),
            ),
        ] = None,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Submit a ComfyUI workflow and return websocket stream events plus final status.

        Uses ComfyUI's websocket stream endpoint internally to capture per-event
        execution updates (for example, `progress`, `executing`, `executed`).
        Events are filtered by `prompt_id` when that field is present in the
        websocket payload.

        See also: comfyui_run_workflow for a non-streaming variant. Use this
        streaming version when you need real-time per-node progress events
        (intended for tooling that surfaces progress to a user); use the
        non-streaming variant for fire-and-forget submission or when you only
        need the final result.

        Args:
            workflow: JSON string of a ComfyUI workflow. API format is preferred;
                      a UI export is converted with the live object_info schema.
        """
        wf = _validate_workflow_json(workflow)
        wf, format_warnings = await _to_api_workflow(wf, client)
        if partial_execution_targets:
            unknown = [nid for nid in partial_execution_targets if nid not in wf]
            if unknown:
                raise ValueError(f"partial_execution_targets reference unknown node IDs: {unknown}")

        return await _submit_workflow(
            wf=wf,
            tool_name="run_workflow_stream",
            success_message="Workflow stream started.",
            wait=False,
            client=client,
            audit=audit,
            inspector=inspector,
            progress=progress,
            stream_events=True,
            model_checker=model_checker,
            ctx=ctx,
            partial_execution_targets=partial_execution_targets,
            policy_engine=policy_engine,
            approval_store=store,
            approval_timeout=approval_timeout,
            policy_arguments={"workflow": wf},
            format_warnings=format_warnings,
        )

    tool_fns["comfyui_run_workflow_stream"] = comfyui_run_workflow_stream

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=True,
        )
    )
    async def comfyui_generate_image(
        prompt: Annotated[str, Field(description="Text description of the image")],
        negative_prompt: NegativePromptField = "bad quality, blurry",
        width: WidthField = 512,
        height: HeightField = 512,
        steps: StepsField = 20,
        cfg: CfgField = 7.0,
        model: ModelNameField = "",
        wait: WaitField = False,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Generate an image from a text prompt using a default txt2img workflow."""
        if not MIN_DIMENSION <= width <= MAX_WIDTH:
            raise ValueError(f"width must be between {MIN_DIMENSION} and {MAX_WIDTH}")
        if not MIN_DIMENSION <= height <= MAX_HEIGHT:
            raise ValueError(f"height must be between {MIN_DIMENSION} and {MAX_HEIGHT}")
        _validate_steps(steps)
        _validate_cfg(cfg)

        # #140: preflight the model via the comfyui://models resource when a
        # Context is available — fail fast (no /prompt round-trip) if the model
        # is absent. Skipped for direct/test callers (ctx=None).
        if model:
            await _validate_model_via_resource(folder="checkpoints", model=model, ctx=ctx)

        wf = _build_txt2img_workflow(prompt, negative_prompt, width, height, steps, cfg, model)

        return await _submit_workflow(
            wf=wf,
            tool_name="generate_image",
            success_message="Image generation started.",
            wait=wait,
            client=client,
            audit=audit,
            inspector=inspector,
            progress=progress,
            stream_events=False,
            model_checker=model_checker,
            inspect_extra={"prompt": prompt, "width": width, "height": height},
            ctx=ctx,
            policy_engine=policy_engine,
            approval_store=store,
            approval_timeout=approval_timeout,
            policy_arguments={
                "prompt": prompt,
                "negative_prompt": negative_prompt,
                "width": width,
                "height": height,
                "steps": steps,
                "cfg": cfg,
                "model": model,
            },
        )

    tool_fns["comfyui_generate_image"] = comfyui_generate_image

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=True,
        )
    )
    async def comfyui_generate_batch(
        prompts: Annotated[
            list[str],
            Field(
                min_length=1,
                max_length=_MAX_BATCH_SIZE,
                description="Prompts to render. Each becomes one variant, or one row "
                "of a prompt x seed matrix when `seeds` is provided.",
            ),
        ],
        seeds: Annotated[
            list[int] | None,
            Field(
                default=None,
                max_length=_MAX_BATCH_SIZE,
                description="Optional seeds. When set, the batch is prompts x seeds; "
                "when omitted, each prompt gets one random seed.",
            ),
        ] = None,
        negative_prompt: NegativePromptField = "bad quality, blurry",
        width: WidthField = 512,
        height: HeightField = 512,
        steps: StepsField = 20,
        cfg: CfgField = 7.0,
        model: ModelNameField = "",
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Generate a bounded prompt/seed matrix with one default txt2img workflow each.

        Submits asynchronously and returns the prompt ids, so the caller can poll
        `comfyui_get_progress`/`comfyui_list_jobs` and fetch with
        `comfyui_get_image`. Capped at 8 variants per call; the generation rate
        limit counts the batch as one call, so submit another batch only after
        this one finishes.
        """
        if not MIN_DIMENSION <= width <= MAX_WIDTH:
            raise ValueError(f"width must be between {MIN_DIMENSION} and {MAX_WIDTH}")
        if not MIN_DIMENSION <= height <= MAX_HEIGHT:
            raise ValueError(f"height must be between {MIN_DIMENSION} and {MAX_HEIGHT}")
        _validate_steps(steps)
        _validate_cfg(cfg)

        cleaned = [prompt.strip() for prompt in prompts]
        if any(not prompt for prompt in cleaned):
            raise ValueError("prompts must be non-empty strings")
        if seeds is not None:
            if not seeds:
                raise ValueError("seeds must be non-empty when provided")
            if any(seed < 0 for seed in seeds):
                raise ValueError("seeds must be >= 0")

        if seeds is None:
            rng = random.SystemRandom()
            pairs = [(prompt, rng.randint(0, 2**31 - 1)) for prompt in cleaned]
        else:
            pairs = [(prompt, seed) for prompt in cleaned for seed in seeds]
        if len(pairs) > _MAX_BATCH_SIZE:
            raise ValueError(
                f"batch size {len(pairs)} exceeds the limit of {_MAX_BATCH_SIZE} variants"
            )

        if model:
            await _validate_model_via_resource(folder="checkpoints", model=model, ctx=ctx)

        variants: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        for prompt, seed in pairs:
            wf = _build_txt2img_workflow(prompt, negative_prompt, width, height, steps, cfg, model)
            wf["3"]["inputs"]["seed"] = seed
            try:
                result = await _submit_workflow(
                    wf=wf,
                    tool_name="generate_batch",
                    success_message="Batch image generation started.",
                    wait=False,
                    client=client,
                    audit=audit,
                    inspector=inspector,
                    progress=progress,
                    stream_events=False,
                    model_checker=model_checker,
                    inspect_extra={"prompt": prompt, "seed": seed, "batch": True},
                    ctx=ctx,
                )
            except WorkflowBlockedError as exc:
                errors.append({"prompt": prompt, "seed": seed, "error": f"blocked: {exc}"})
                break
            except Exception as exc:
                errors.append(
                    {"prompt": prompt, "seed": seed, "error": f"{type(exc).__name__}: {exc}"}
                )
                continue
            variant = {
                "prompt": prompt,
                "seed": seed,
                "prompt_id": result.get("prompt_id"),
                "status": result.get("status"),
            }
            if result.get("warnings"):
                variant["warnings"] = result["warnings"]
            variants.append(variant)

        status = "submitted" if not errors else ("partial" if variants else "error")
        await audit.async_log(
            tool="generate_batch",
            action="batch_completed",
            extra={"count": len(variants), "errors": len(errors)},
        )
        return {
            "status": status,
            "count": len(variants),
            "variants": variants,
            "errors": errors,
        }

    tool_fns["comfyui_generate_batch"] = comfyui_generate_batch

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        )
    )
    async def comfyui_summarize_workflow(
        workflow: Annotated[
            str,
            Field(
                description="JSON string of a ComfyUI workflow (API format). "
                "Each top-level key is a node ID, each value has 'class_type' and 'inputs'.",
            ),
        ],
        output_format: Annotated[
            Literal["text", "mermaid"],
            Field(
                default="text",
                description="Output format: 'text' (human-readable summary) or "
                "'mermaid' (Mermaid flowchart markup).",
            ),
        ] = "text",
    ) -> str:
        """Summarize a ComfyUI workflow's structure, data flow, and key parameters.

        Parses the workflow graph, extracts models, parameters, and execution flow.
        Enriches with display names from the ComfyUI server when available.
        """
        # Defense-in-depth: pydantic enforces Literal at the FastMCP boundary,
        # but direct Python callers (including tests) bypass that. Keep the
        # runtime check.
        normalized_format = output_format.lower().strip() if isinstance(output_format, str) else ""
        if normalized_format not in {"text", "mermaid"}:
            raise ValueError('output_format must be either "text" or "mermaid"')

        try:
            wf = json.loads(workflow)
        except json.JSONDecodeError as e:
            raise ValueError(f"Invalid JSON workflow: {e}") from e

        if not isinstance(wf, dict):
            raise ValueError("Workflow must be a JSON object keyed by node IDs")

        # Best-effort API enrichment
        object_info: dict[str, Any] | None = None
        with contextlib.suppress(httpx.HTTPError, OSError):
            object_info = await client.get_object_info()

        analysis = _analyze_workflow(wf, object_info)
        await audit.async_log(
            tool="summarize_workflow",
            action="summarized",
            extra={
                "node_count": analysis["node_count"],
                "pipeline": analysis["pipeline"],
                "output_format": normalized_format,
            },
        )
        if normalized_format == "mermaid":
            return _format_mermaid(analysis)
        return _format_summary(analysis)

    tool_fns["comfyui_summarize_workflow"] = comfyui_summarize_workflow

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=True,
        )
    )
    async def comfyui_transform_image(
        image: ImageFileField,
        prompt: Annotated[str, Field(description="Text description guiding the transformation")],
        negative_prompt: NegativePromptField = "bad quality, blurry",
        strength: StrengthField = 0.75,
        steps: StepsField = 20,
        cfg: CfgField = 7.0,
        model: ModelNameField = "",
        wait: WaitField = False,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Transform an existing image using a text prompt (img2img).

        The input image must already be uploaded to ComfyUI via comfyui_upload_image.
        """
        _validate_strength(strength)
        _validate_steps(steps)
        _validate_cfg(cfg)

        clean_image = _validate_image_filename(image, sanitizer)

        params: dict[str, Any] = {
            "image": clean_image,
            "prompt": prompt,
            "negative_prompt": negative_prompt,
            "denoise": strength,
            "steps": steps,
            "cfg": cfg,
        }
        if model:
            params["model"] = model

        wf = _create_from_template("img2img", params)

        return await _submit_workflow(
            wf=wf,
            tool_name="transform_image",
            success_message="Image transformation started.",
            wait=wait,
            client=client,
            audit=audit,
            inspector=inspector,
            progress=progress,
            stream_events=False,
            inspect_extra={"image": clean_image, "prompt": prompt, "strength": strength},
            ctx=ctx,
            policy_engine=policy_engine,
            approval_store=store,
            approval_timeout=approval_timeout,
            policy_arguments={
                "image": clean_image,
                "prompt": prompt,
                "negative_prompt": negative_prompt,
                "strength": strength,
                "steps": steps,
                "cfg": cfg,
                "model": model,
            },
        )

    tool_fns["comfyui_transform_image"] = comfyui_transform_image

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=True,
        )
    )
    async def comfyui_inpaint_image(
        image: ImageFileField,
        mask: Annotated[str, Field(description="Mask image filename (white=inpaint, black=keep)")],
        prompt: Annotated[str, Field(description="Text description for the inpainted region")],
        negative_prompt: NegativePromptField = "bad quality, blurry",
        strength: StrengthField = 0.8,
        steps: StepsField = 20,
        cfg: CfgField = 7.0,
        model: ModelNameField = "",
        wait: WaitField = False,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Inpaint regions of an image using a mask and text prompt.

        Both the input image and mask must already be uploaded via
        comfyui_upload_image/comfyui_upload_mask.
        White regions in the mask indicate areas to regenerate.
        """
        _validate_strength(strength)
        _validate_steps(steps)
        _validate_cfg(cfg)

        clean_image = _validate_image_filename(image, sanitizer)
        clean_mask = _validate_image_filename(mask, sanitizer)

        params: dict[str, Any] = {
            "image": clean_image,
            "mask": clean_mask,
            "prompt": prompt,
            "negative_prompt": negative_prompt,
            "denoise": strength,
            "steps": steps,
            "cfg": cfg,
        }
        if model:
            params["model"] = model

        wf = _create_from_template("inpaint", params)

        return await _submit_workflow(
            wf=wf,
            tool_name="inpaint_image",
            success_message="Inpainting started.",
            wait=wait,
            client=client,
            audit=audit,
            inspector=inspector,
            progress=progress,
            stream_events=False,
            inspect_extra={"image": clean_image, "mask": clean_mask, "prompt": prompt},
            ctx=ctx,
            policy_engine=policy_engine,
            approval_store=store,
            approval_timeout=approval_timeout,
            policy_arguments={
                "image": clean_image,
                "mask": clean_mask,
                "prompt": prompt,
                "negative_prompt": negative_prompt,
                "strength": strength,
                "steps": steps,
                "cfg": cfg,
                "model": model,
            },
        )

    tool_fns["comfyui_inpaint_image"] = comfyui_inpaint_image

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=True,
        )
    )
    async def comfyui_upscale_image(
        image: ImageFileField,
        upscale_model: Annotated[
            str,
            Field(
                description="Name of the upscale model file. "
                "Use comfyui_list_models with folder='upscale_models' "
                "to see available models."
            ),
        ] = "RealESRGAN_x4plus.pth",
        wait: WaitField = False,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Upscale an image using a model-based upscaler.

        The input image must already be uploaded to ComfyUI via comfyui_upload_image.
        The scale factor is determined by the upscale model (e.g. RealESRGAN_x4plus = 4x).
        """
        clean_image = _validate_image_filename(image, sanitizer)

        wf = _create_from_template("upscale", {"image": clean_image, "model_name": upscale_model})

        return await _submit_workflow(
            wf=wf,
            tool_name="upscale_image",
            success_message="Upscaling started.",
            wait=wait,
            client=client,
            audit=audit,
            inspector=inspector,
            progress=progress,
            stream_events=False,
            inspect_extra={"image": clean_image, "upscale_model": upscale_model},
            ctx=ctx,
            policy_engine=policy_engine,
            approval_store=store,
            approval_timeout=approval_timeout,
            policy_arguments={"image": clean_image, "upscale_model": upscale_model},
        )

    tool_fns["comfyui_upscale_image"] = comfyui_upscale_image

    return tool_fns
