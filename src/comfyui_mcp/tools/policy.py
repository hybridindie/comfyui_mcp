"""Read-only tool for reviewing recorded policy decisions.

The submission path writes one ``policy_decision`` audit record per evaluated
workflow (see ``tools/generation.py``). This module exposes those records to
operators without making them parse raw JSONL: it filters by profile, tool, and
decision, and paginates the matching records in audit order (oldest first).

Reading goes through :func:`comfyui_mcp.audit.read_records` so memory stays
bounded and malformed lines are skipped consistently with the rest of the
audit tooling.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Literal

from fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from comfyui_mcp.audit import AuditLogger, read_records

# Keep the scan window bounded per read; a filtered listing walks the file in
# these chunks so a large audit log never loads into memory at once.
_SCAN_BATCH = 1000

_DECISION_VALUES = ("allow", "deny", "require_approval")


def _audit_path(audit: AuditLogger, explicit: str | Path | None) -> Path:
    """Resolve the audit file the tool should read.

    Prefer the explicitly wired path; fall back to the logger's configured file
    so direct callers (tests, embedding) work without extra plumbing.
    """
    if explicit is not None:
        return Path(explicit).expanduser()
    configured = getattr(audit, "_audit_file", None)
    if configured is None:
        raise RuntimeError("policy listing requires an audit file path")
    return Path(configured)


def _matches(
    record: dict[str, Any],
    *,
    profile: str | None,
    tool: str | None,
    decision: str | None,
) -> bool:
    if record.get("action") != "policy_decision":
        return False
    extra = record.get("extra")
    if not isinstance(extra, dict):
        return False
    if profile is not None and extra.get("profile") != profile:
        return False
    if tool is not None and record.get("tool") != tool:
        return False
    return not (decision is not None and extra.get("decision") != decision)


def _project(record: dict[str, Any]) -> dict[str, Any]:
    """Return the review fields for one policy decision record."""
    raw_extra = record.get("extra")
    extra: dict[str, Any] = raw_extra if isinstance(raw_extra, dict) else {}
    return {
        "timestamp": record.get("timestamp", ""),
        "tool": record.get("tool", ""),
        "profile": extra.get("profile", ""),
        "action": record.get("action", ""),
        "decision": extra.get("decision", ""),
        "rule": extra.get("rule", ""),
    }


def register_policy_tools(
    mcp: FastMCP,
    audit: AuditLogger,
    *,
    audit_path: str | Path | None = None,
) -> dict[str, Any]:
    """Register the policy review tools and return their callables for tests."""
    path = _audit_path(audit, audit_path)

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    async def comfyui_list_policy_decisions(
        profile: Annotated[
            str | None,
            Field(description="Only return decisions made under this profile name"),
        ] = None,
        tool: Annotated[
            str | None,
            Field(description="Only return decisions for this tool (e.g. run_workflow)"),
        ] = None,
        decision: Annotated[
            Literal["allow", "deny", "require_approval"] | None,
            Field(description="Only return decisions with this outcome"),
        ] = None,
        limit: Annotated[
            int,
            Field(description="Maximum decisions to return", ge=1, le=500),
        ] = 50,
        offset: Annotated[
            int,
            Field(description="Number of matching decisions to skip", ge=0),
        ] = 0,
    ) -> dict[str, Any]:
        """List recorded policy decisions with optional filters.

        Returns each decision's timestamp, tool, profile, audit action, decision
        outcome (allow/deny/require_approval), and the deciding rule. Matching
        records are returned in audit order (oldest first) and paginated with
        ``limit``/``offset``; ``has_more`` reports whether another page exists.

        Args:
            profile: Filter by policy profile name.
            tool: Filter by the tool that produced the decision.
            decision: Filter by outcome.
            limit: Page size (1-500).
            offset: Number of matching decisions to skip.
        """
        # Literal is enforced by pydantic at the MCP boundary, but direct
        # callers bypass validation. Reject unknown values explicitly.
        if decision is not None and decision not in _DECISION_VALUES:
            raise ValueError(f"decision must be one of {', '.join(_DECISION_VALUES)}")
        if limit < 1 or limit > 500:
            raise ValueError("limit must be between 1 and 500")
        if offset < 0:
            raise ValueError("offset must be >= 0")

        target = limit + 1  # one extra row tells us whether another page exists
        page: list[dict[str, Any]] = []
        skip = offset
        scan_offset = 0

        while True:
            records = read_records(path, limit=_SCAN_BATCH, offset=scan_offset)
            if not records:
                break
            scan_offset += len(records)
            for record in records:
                if not _matches(record, profile=profile, tool=tool, decision=decision):
                    continue
                if skip:
                    skip -= 1
                    continue
                page.append(_project(record))
                if len(page) >= target:
                    break
            if len(page) >= target or len(records) < _SCAN_BATCH:
                break

        has_more = len(page) > limit
        decisions = page[:limit]

        return {
            "decisions": decisions,
            "count": len(decisions),
            "limit": limit,
            "offset": offset,
            "has_more": has_more,
        }

    tool_fns = {"comfyui_list_policy_decisions": comfyui_list_policy_decisions}
    return tool_fns
