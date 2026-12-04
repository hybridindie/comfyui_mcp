"""Session target selection tools.

``comfyui_select_target`` lets the caller pin the ComfyUI instance used by
subsequent tool calls in the same MCP session. Selection is validated against
the :class:`~comfyui_mcp.targets.TargetRegistry`; an unknown name returns a
structured error (with the valid names) and leaves the previous selection
unchanged.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastmcp import Context, FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from comfyui_mcp.health import check_target
from comfyui_mcp.target_router import TargetRouter, UnknownTargetError, derive_session_key

# A listing must stay responsive even when one configured instance hangs, so
# each health probe is bounded well below the clients' normal read timeouts.
_HEALTH_TIMEOUT_SECONDS = 2.0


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

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    async def comfyui_list_targets(
        include_health: Annotated[
            bool,
            Field(description="Probe each target's /system_stats for health (slower)"),
        ] = False,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """List every configured ComfyUI target and the current session selection.

        The inventory is built from the registry's public view: name, URL,
        whether credentials are present, TLS verification, policy profile and
        whether the target is the default. Credential values (token, username,
        password) are never included. With ``include_health`` each target is
        probed in parallel with a short timeout; a down target is reported
        unhealthy with its error while the others are still reported.

        Args:
            include_health: Probe each target's ``/system_stats`` endpoint.
        """
        session_key = _session_key(ctx)
        selected = router.current_name(session_key)

        targets: list[dict[str, Any]] = []
        for entry in router.registry.public_view():
            item = dict(entry)
            item["selected"] = entry["name"] == selected
            targets.append(item)

        if include_health:
            health = await asyncio.gather(
                *(
                    check_target(router.pool.get(item["name"]), _HEALTH_TIMEOUT_SECONDS)
                    for item in targets
                )
            )
            for item, result in zip(targets, health, strict=True):
                item["health"] = result

        return {
            "ok": True,
            "selected": selected,
            "default": router.default_name,
            "targets": targets,
        }

    return {
        "comfyui_select_target": comfyui_select_target,
        "comfyui_list_targets": comfyui_list_targets,
    }
