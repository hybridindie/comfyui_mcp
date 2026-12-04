"""Session target selection tools.

``comfyui_select_target`` lets the caller pin the ComfyUI instance used by
subsequent tool calls in the same MCP session. Selection is validated against
the :class:`~comfyui_mcp.targets.TargetRegistry`; an unknown name returns a
structured error (with the valid names) and leaves the previous selection
unchanged.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastmcp import Context, FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from comfyui_mcp.target_router import TargetRouter, UnknownTargetError, derive_session_key


def _session_key(ctx: Context | None) -> str:
    """The transport-stable key for the calling session (never ``None``)."""
    return derive_session_key(ctx)


def register_target_tools(mcp: FastMCP, router: TargetRouter) -> dict[str, Any]:
    """Register target-selection tools and return their callables for tests."""

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    async def comfyui_select_target(
        name: Annotated[
            str,
            Field(description="Configured target name to use for this session"),
        ],
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Select the ComfyUI target used by this session's future tool calls.

        The selection is scoped to the current MCP session and validated
        against the configured targets. Selecting an unknown name returns a
        structured error listing the valid targets; the session keeps its
        previous selection.

        Args:
            name: Target name as configured on the server.
        """
        session_key = _session_key(ctx)

        try:
            target = router.select(session_key, name)
        except UnknownTargetError as exc:
            return exc.as_dict()

        return {
            "ok": True,
            "selected": name,
            "url": target.url,
            "is_default": name == router.default_name,
            "valid_targets": router.names(),
        }

    return {"comfyui_select_target": comfyui_select_target}
