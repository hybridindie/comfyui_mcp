"""Tests for the in-memory approval store and the policy decision listing tool."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastmcp import FastMCP

from comfyui_mcp.approvals import (
    ApprovalAlreadyResolvedError,
    ApprovalExpiredError,
    ApprovalStore,
    UnknownApprovalError,
)
from comfyui_mcp.audit import AuditLogger
from comfyui_mcp.tools.policy import register_policy_tools


class _Clock:
    """A controllable clock for deterministic expiry tests."""

    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class TestApprovalStore:
    def test_create_is_pending(self):
        clock = _Clock()
        store = ApprovalStore(ttl_seconds=60, clock=clock)

        approval = store.create(profile="strict", tool="run_workflow")

        assert approval.status == "pending"
        assert approval.profile == "strict"
        assert approval.tool == "run_workflow"
        assert approval.approval_id
        assert approval.created_at == clock.now
        assert approval.expires_at == clock.now + timedelta(seconds=60)
        assert store.get(approval.approval_id) is approval

    def test_resolve_approved(self):
        store = ApprovalStore(clock=_Clock())
        approval = store.create(profile="strict", tool="generate_image")

        resolved = store.resolve(approval.approval_id, approved=True)

        assert resolved.status == "approved"
        assert store.get(approval.approval_id).status == "approved"

    def test_resolve_denied(self):
        store = ApprovalStore(clock=_Clock())
        approval = store.create(profile="strict", tool="generate_image")

        resolved = store.resolve(approval.approval_id, approved=False)

        assert resolved.status == "denied"

    def test_resolve_twice_is_rejected(self):
        store = ApprovalStore(clock=_Clock())
        approval = store.create(profile="strict", tool="run_workflow")
        store.resolve(approval.approval_id, approved=True)

        with pytest.raises(ApprovalAlreadyResolvedError):
            store.resolve(approval.approval_id, approved=False)

    def test_expire_marks_pending_past_ttl(self):
        clock = _Clock()
        store = ApprovalStore(ttl_seconds=30, clock=clock)
        approval = store.create(profile="strict", tool="run_workflow")

        clock.advance(29)
        assert store.expire() == []
        assert store.get(approval.approval_id).status == "pending"

        clock.advance(1)
        expired = store.expire()

        assert [record.approval_id for record in expired] == [approval.approval_id]
        assert approval.status == "expired"
        assert store.expire() == []  # idempotent

    def test_get_expires_lazily(self):
        clock = _Clock()
        store = ApprovalStore(ttl_seconds=5, clock=clock)
        approval = store.create(profile="strict", tool="run_workflow")

        clock.advance(6)

        assert store.get(approval.approval_id).status == "expired"

    def test_resolve_expired_is_rejected(self):
        clock = _Clock()
        store = ApprovalStore(ttl_seconds=5, clock=clock)
        approval = store.create(profile="strict", tool="run_workflow")
        clock.advance(6)

        with pytest.raises(ApprovalExpiredError):
            store.resolve(approval.approval_id, approved=True)

    def test_unknown_approval_id(self):
        store = ApprovalStore(clock=_Clock())

        assert store.get("does-not-exist") is None
        with pytest.raises(UnknownApprovalError):
            store.resolve("does-not-exist", approved=True)

    def test_store_is_bounded(self):
        clock = _Clock()
        store = ApprovalStore(ttl_seconds=60, max_pending=2, clock=clock)
        first = store.create(profile="strict", tool="run_workflow")
        clock.advance(1)
        second = store.create(profile="strict", tool="run_workflow")
        clock.advance(1)
        third = store.create(profile="strict", tool="run_workflow")

        assert first.status == "expired"
        assert store.get(first.approval_id) is None
        assert len(store) == 2
        assert store.get(second.approval_id) is not None
        assert store.get(third.approval_id) is not None

    def test_per_create_ttl_overrides_default(self):
        clock = _Clock()
        store = ApprovalStore(ttl_seconds=300, clock=clock)

        approval = store.create(profile="strict", tool="run_workflow", ttl_seconds=10)

        assert approval.expires_at == clock.now + timedelta(seconds=10)

    def test_invalid_construction(self):
        with pytest.raises(ValueError):
            ApprovalStore(ttl_seconds=0)
        with pytest.raises(ValueError):
            ApprovalStore(max_pending=0)
        store = ApprovalStore(clock=_Clock())
        with pytest.raises(ValueError):
            store.create(profile="strict", tool="run_workflow", ttl_seconds=0)

    def test_invalid_ttl_does_not_evict_existing(self):
        clock = _Clock()
        store = ApprovalStore(ttl_seconds=60, max_pending=1, clock=clock)
        first = store.create(profile="strict", tool="run_workflow")

        with pytest.raises(ValueError):
            store.create(profile="strict", tool="generate_image", ttl_seconds=-1)

        assert store.get(first.approval_id).status == "pending"
        assert len(store) == 1


class TestListPolicyDecisions:
    """AC4: recorded policy decisions are filterable and paginated."""

    @staticmethod
    def _seed(tmp_path) -> AuditLogger:
        audit = AuditLogger(audit_file=tmp_path / "audit.log")
        audit.log(
            tool="run_workflow",
            action="inspected",
            nodes_used=["KSampler"],
        )
        audit.log(
            tool="run_workflow",
            action="policy_decision",
            nodes_used=["KSampler"],
            extra={
                "decision": "allow",
                "profile": "default",
                "rule": "default_allow",
                "arguments": {},
            },
        )
        audit.log(
            tool="generate_image",
            action="policy_decision",
            nodes_used=["KSampler"],
            extra={
                "decision": "deny",
                "profile": "strict",
                "rule": "denied_node:KSampler",
                "arguments": {},
            },
        )
        audit.log(
            tool="run_workflow",
            action="policy_decision",
            nodes_used=["Terminal"],
            extra={
                "decision": "require_approval",
                "profile": "strict",
                "rule": "require_approval_node:Terminal",
                "arguments": {},
            },
        )
        audit.log(
            tool="run_workflow",
            action="policy_decision",
            nodes_used=["KSampler"],
            extra={
                "decision": "allow",
                "profile": "strict",
                "rule": "default_allow",
                "arguments": {},
            },
        )
        return audit

    @staticmethod
    def _tool(tmp_path):
        audit = TestListPolicyDecisions._seed(tmp_path)
        mcp = FastMCP("test")
        tools = register_policy_tools(mcp, audit, audit_path=tmp_path / "audit.log")
        return tools["comfyui_list_policy_decisions"]

    async def test_lists_decisions_with_review_fields(self, tmp_path):
        tool = self._tool(tmp_path)

        result = await tool()

        assert result["count"] == 4
        assert result["has_more"] is False
        assert result["limit"] == 50
        assert result["offset"] == 0
        first = result["decisions"][0]
        assert set(first) == {
            "timestamp",
            "tool",
            "profile",
            "action",
            "decision",
            "rule",
        }
        assert first["tool"] == "run_workflow"
        assert first["profile"] == "default"
        assert first["action"] == "policy_decision"
        assert first["decision"] == "allow"
        assert first["rule"] == "default_allow"
        assert first["timestamp"]

    async def test_filters_by_profile(self, tmp_path):
        tool = self._tool(tmp_path)

        result = await tool(profile="strict")

        assert result["count"] == 3
        assert {d["profile"] for d in result["decisions"]} == {"strict"}

    async def test_filters_by_tool(self, tmp_path):
        tool = self._tool(tmp_path)

        result = await tool(tool="generate_image")

        assert result["count"] == 1
        assert result["decisions"][0]["decision"] == "deny"

    async def test_filters_by_decision(self, tmp_path):
        tool = self._tool(tmp_path)

        result = await tool(decision="allow")

        assert result["count"] == 2
        assert {d["decision"] for d in result["decisions"]} == {"allow"}

    async def test_combined_filters(self, tmp_path):
        tool = self._tool(tmp_path)

        result = await tool(profile="strict", tool="run_workflow", decision="allow")

        assert result["count"] == 1
        assert result["decisions"][0]["rule"] == "default_allow"

    async def test_pagination(self, tmp_path):
        tool = self._tool(tmp_path)

        first = await tool(limit=2, offset=0)
        second = await tool(limit=2, offset=2)
        beyond = await tool(limit=2, offset=4)

        assert first["count"] == 2
        assert first["has_more"] is True
        assert second["count"] == 2
        assert second["has_more"] is False
        assert beyond["count"] == 0
        assert beyond["has_more"] is False
        combined = first["decisions"] + second["decisions"]
        assert len(combined) == 4
        assert len({d["timestamp"] + d["rule"] + d["tool"] for d in combined}) == 4

    async def test_has_more_exact_page_boundary(self, tmp_path):
        tool = self._tool(tmp_path)

        result = await tool(limit=4, offset=0)

        assert result["count"] == 4
        assert result["has_more"] is False

    async def test_empty_when_no_records(self, tmp_path):
        audit = AuditLogger(audit_file=tmp_path / "audit.log")
        mcp = FastMCP("test")
        tools = register_policy_tools(mcp, audit, audit_path=tmp_path / "audit.log")

        result = await tools["comfyui_list_policy_decisions"]()

        assert result == {
            "decisions": [],
            "count": 0,
            "limit": 50,
            "offset": 0,
            "has_more": False,
        }

    async def test_unknown_decision_rejected(self, tmp_path):
        tool = self._tool(tmp_path)

        with pytest.raises(ValueError, match="decision must be one of"):
            await tool(decision="maybe")

    async def test_invalid_pagination_rejected(self, tmp_path):
        tool = self._tool(tmp_path)

        with pytest.raises(ValueError, match="limit"):
            await tool(limit=0)
        with pytest.raises(ValueError, match="offset"):
            await tool(offset=-1)


class TestPolicyToolRegistration:
    async def test_build_server_registers_listing_tool(self, tmp_path):
        from comfyui_mcp.config import ComfyUISettings, LoggingSettings, Settings
        from comfyui_mcp.server import _build_server

        settings = Settings(
            comfyui=ComfyUISettings(url="http://test:8188"),
            logging=LoggingSettings(audit_file=str(tmp_path / "audit.log")),
        )

        server, *_ = _build_server(settings)

        tools = await server.list_tools()
        names = {tool.name for tool in tools}
        assert "comfyui_list_policy_decisions" in names
