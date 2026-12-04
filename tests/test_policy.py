"""Tests for deterministic policy profile evaluation."""

import pytest

from comfyui_mcp.policy import PolicyEngine, PolicyProfile


class TestPolicyEngine:
    def test_allowed_node_returns_allow_with_rule(self):
        profile = PolicyProfile(
            name="prod",
            mode="enforce",
            allowed_nodes=["KSampler", "SaveImage"],
        )

        decision = PolicyEngine().evaluate(["KSampler"], "comfyui_run_workflow", profile)

        assert decision.decision == "allow"
        assert decision.profile == "prod"
        assert decision.rule == "default_allow"
        assert decision.node_types == ["KSampler"]
        assert decision.warnings == []

    def test_denied_node_returns_deny_and_names_rule(self):
        profile = PolicyProfile(
            name="prod",
            mode="enforce",
            allowed_nodes=["KSampler"],
            denied_nodes=["Terminal"],
        )

        decision = PolicyEngine().evaluate(
            ["KSampler", "Terminal"], "comfyui_run_workflow", profile
        )

        assert decision.decision == "deny"
        assert decision.rule == "denied_node:Terminal"
        assert decision.profile == "prod"
        assert decision.node_types == ["KSampler", "Terminal"]
        assert any("Terminal" in warning for warning in decision.warnings)

    def test_approval_node_returns_require_approval_and_names_rule(self):
        profile = PolicyProfile(
            name="reviewed",
            mode="enforce",
            allow_paid_nodes=True,
            require_approval_nodes=["OpenAIDalle3"],
        )

        decision = PolicyEngine().evaluate(["OpenAIDalle3"], "comfyui_generate_image", profile)

        assert decision.decision == "require_approval"
        assert decision.rule == "require_approval_node:OpenAIDalle3"
        assert decision.profile == "reviewed"

    def test_node_outside_allowlist_returns_deny(self):
        profile = PolicyProfile(
            name="prod",
            mode="enforce",
            allowed_nodes=["KSampler"],
        )

        decision = PolicyEngine().evaluate(
            ["KSampler", "SaveImage"], "comfyui_run_workflow", profile
        )

        assert decision.decision == "deny"
        assert decision.rule == "not_allowed_node:SaveImage"

    def test_empty_allowlist_allows_all_except_denied(self):
        profile = PolicyProfile(name="open", mode="enforce", denied_nodes=["Terminal"])

        decision = PolicyEngine().evaluate(
            ["KSampler", "SaveImage"], "comfyui_run_workflow", profile
        )

        assert decision.decision == "allow"
        assert decision.rule == "default_allow"

    def test_paid_node_denied_when_profile_disallows_paid(self):
        profile = PolicyProfile(name="no-spend", mode="enforce", allow_paid_nodes=False)

        decision = PolicyEngine().evaluate(["OpenAIDalle3"], "comfyui_generate_image", profile)

        assert decision.decision == "deny"
        assert decision.rule == "paid_node:OpenAIDalle3"
        assert any("spend" in warning for warning in decision.warnings)

    def test_paid_node_allowed_when_profile_allows_paid(self):
        profile = PolicyProfile(name="spend-ok", mode="enforce", allow_paid_nodes=True)

        decision = PolicyEngine().evaluate(["OpenAIDalle3"], "comfyui_generate_image", profile)

        assert decision.decision == "allow"
        assert decision.rule == "default_allow"

    def test_deny_rule_takes_precedence_over_approval(self):
        profile = PolicyProfile(
            name="prod",
            mode="enforce",
            allow_paid_nodes=True,
            denied_nodes=["Terminal"],
            require_approval_nodes=["Terminal"],
        )

        decision = PolicyEngine().evaluate(["Terminal"], "comfyui_run_workflow", profile)

        assert decision.decision == "deny"
        assert decision.rule == "denied_node:Terminal"

    def test_audit_mode_downgrades_deny_but_keeps_rule(self):
        profile = PolicyProfile(
            name="legacy",
            mode="audit",
            allowed_nodes=["KSampler"],
            denied_nodes=["Terminal"],
        )

        decision = PolicyEngine().evaluate(["Terminal"], "comfyui_run_workflow", profile)

        assert decision.decision == "allow"
        assert decision.rule == "denied_node:Terminal"
        assert any("audit mode" in warning for warning in decision.warnings)

    def test_node_types_are_deduplicated_in_order(self):
        profile = PolicyProfile(name="prod", mode="enforce")

        decision = PolicyEngine().evaluate(
            ["KSampler", "KSampler", "SaveImage"], "comfyui_run_workflow", profile
        )

        assert decision.node_types == ["KSampler", "SaveImage"]


class TestPolicyEngineDefaultProfile:
    def test_engine_resolves_default_profile_when_omitted(self):
        profile = PolicyProfile(name="locked", mode="enforce", allowed_nodes=["KSampler"])
        engine = PolicyEngine({"locked": profile}, default_profile="locked")

        decision = engine.evaluate(["SaveImage"], "comfyui_run_workflow")

        assert decision.profile == "locked"
        assert decision.decision == "deny"
        assert decision.rule == "not_allowed_node:SaveImage"

    def test_engine_rejects_unknown_default_profile(self):
        profile = PolicyProfile(name="locked", mode="enforce")

        with pytest.raises(ValueError, match="default_profile"):
            PolicyEngine({"locked": profile}, default_profile="missing")


class TestPolicyProfileValidation:
    def test_max_upload_size_must_be_positive(self):
        with pytest.raises(ValueError):
            PolicyProfile(name="bad", max_upload_size_mb=0)

    def test_max_upload_size_is_bounded(self):
        with pytest.raises(ValueError):
            PolicyProfile(name="bad", max_upload_size_mb=501)
