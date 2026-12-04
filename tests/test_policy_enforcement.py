"""Enforcement tests for the S2 policy wiring (issue #273).

Covers the wiring track:
  - ``PolicyEngine`` is built from ``security.profiles`` and handed to the
    generation registration (AC1, AC5).
  - ``get_policy_engine`` resolves the DI singleton.
  - ``PolicyMiddleware`` publishes the active profile to every tool call and
    audits decisions with sensitive arguments redacted (AC1, AC6).

The submission track evaluates the workflow inside ``_submit_workflow``; these
tests exercise the pieces this track owns without depending on that signature.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path

import pytest

import comfyui_mcp.tools.generation as generation_mod
from comfyui_mcp.audit import AuditLogger
from comfyui_mcp.client import ComfyUIClient
from comfyui_mcp.config import ComfyUISettings, LoggingSettings, SecuritySettings, Settings
from comfyui_mcp.dependencies import (
    configure_dependencies,
    get_policy_engine,
    reset_dependencies,
)
from comfyui_mcp.middleware import (
    PolicyMiddleware,
    SecurityMiddleware,
    build_middleware_stack,
)
from comfyui_mcp.policy import PolicyEngine, PolicyProfile
from comfyui_mcp.security.inspector import WorkflowInspector
from comfyui_mcp.security.model_checker import ModelChecker
from comfyui_mcp.security.rate_limit import RateLimiter
from comfyui_mcp.security.sanitizer import PathSanitizer


def _settings(**security: object) -> Settings:
    return Settings(
        comfyui=ComfyUISettings(url="http://test:8188"),
        security=SecuritySettings(**security),
        logging=LoggingSettings(),
    )


def _read_audit_lines(audit_file: Path) -> list[dict]:
    if not audit_file.exists():
        return []
    return [json.loads(line) for line in audit_file.read_text().strip().splitlines() if line]


def _rate_limiters() -> dict[str, RateLimiter]:
    return {
        "read": RateLimiter(max_per_minute=60),
        "workflow": RateLimiter(max_per_minute=10),
        "generation": RateLimiter(max_per_minute=10),
        "file": RateLimiter(max_per_minute=30),
    }


# The submission track adds ``policy_engine`` to register_generation_tools. When
# this track is verified on its own (before integration) that keyword does not
# exist yet, so register a tolerant shim to let ``_build_server`` run. Once the
# tracks are merged the shim is skipped.
if "policy_engine" not in inspect.signature(generation_mod.register_generation_tools).parameters:
    _real_register_generation_tools = generation_mod.register_generation_tools

    def _compat_register_generation_tools(*args, **kwargs):
        kwargs.pop("policy_engine", None)
        return _real_register_generation_tools(*args, **kwargs)

    generation_mod.register_generation_tools = _compat_register_generation_tools

import comfyui_mcp.server as server_mod  # noqa: E402  (must follow the shim)


class TestCreatePolicyEngine:
    def test_legacy_config_synthesises_audit_default_profile(self):
        """AC5: no profiles block -> the default profile keeps old behaviour."""
        engine = server_mod._create_policy_engine(_settings())

        decision = engine.evaluate(["KSampler", "SaveImage"], "run_workflow")

        assert decision.decision == "allow"
        assert decision.profile == "default"
        assert decision.rule == "default_allow"

    def test_explicit_enforce_profile_is_used_as_default(self):
        settings = _settings(
            profiles={
                "strict": PolicyProfile(name="strict", mode="enforce", denied_nodes=["Terminal"])
            },
            default_profile="strict",
        )

        engine = server_mod._create_policy_engine(settings)
        decision = engine.evaluate(["Terminal"], "run_workflow")

        assert decision.decision == "deny"
        assert decision.profile == "strict"
        assert decision.rule == "denied_node:Terminal"

    def test_engine_rejects_unknown_default_profile(self):
        with pytest.raises(ValueError, match="default_profile"):
            PolicyEngine({"strict": PolicyProfile(name="strict")}, default_profile="missing")


class TestDependencyProvider:
    def test_get_policy_engine_returns_configured_engine_and_resets(self, tmp_path):
        engine = PolicyEngine({"default": PolicyProfile(name="default")})
        configure_dependencies(
            client=ComfyUIClient(base_url="http://test:8188"),
            audit=AuditLogger(audit_file=tmp_path / "audit.log"),
            inspector=WorkflowInspector(mode="audit", dangerous_nodes=[]),
            sanitizer=PathSanitizer(allowed_extensions=[".png"]),
            model_checker=ModelChecker(),
            read_limiter=RateLimiter(60),
            workflow_limiter=RateLimiter(10),
            generation_limiter=RateLimiter(10),
            file_limiter=RateLimiter(30),
            policy_engine=engine,
        )
        try:
            assert get_policy_engine() is engine
        finally:
            reset_dependencies()

        with pytest.raises(RuntimeError, match="Dependencies not configured"):
            get_policy_engine()


class TestBuildServerWiring:
    def test_build_server_passes_policy_engine_to_generation(self, monkeypatch):
        """AC1: the server hands the settings-derived engine to the tools."""
        settings = _settings(
            profiles={
                "strict": PolicyProfile(name="strict", mode="enforce", denied_nodes=["Terminal"])
            },
            default_profile="strict",
        )
        captured: dict[str, object] = {}
        original = server_mod.register_generation_tools

        def _recording_register(*args, **kwargs):
            captured["policy_engine"] = kwargs.get("policy_engine")
            return original(*args, **kwargs)

        monkeypatch.setattr(server_mod, "register_generation_tools", _recording_register)

        server_mod._build_server(settings)

        engine = captured["policy_engine"]
        assert isinstance(engine, PolicyEngine)
        decision = engine.evaluate(["Terminal"], "run_workflow")
        assert decision.profile == "strict"
        assert decision.rule == "denied_node:Terminal"

    def test_build_server_adds_policy_middleware(self):
        server, *_ = server_mod._build_server(_settings())

        stack = getattr(server, "_middleware", None) or getattr(server, "middleware", None)
        assert stack is not None, "Could not locate middleware list on FastMCP server"
        policy_index = next(i for i, mw in enumerate(stack) if isinstance(mw, PolicyMiddleware))
        security_index = next(i for i, mw in enumerate(stack) if isinstance(mw, SecurityMiddleware))
        # SecurityMiddleware still runs first (rate limit + entry audit), then
        # the policy middleware publishes the active profile.
        assert security_index < policy_index


class TestPolicyMiddlewareStack:
    def test_stack_omits_policy_middleware_without_engine(self, tmp_path):
        stack = build_middleware_stack(
            audit=AuditLogger(audit_file=tmp_path / "audit.log"),
            rate_limiters=_rate_limiters(),
            tool_categories={},
        )
        assert not any(isinstance(mw, PolicyMiddleware) for mw in stack)

    async def test_active_profile_reachable_from_tool(self, tmp_path):
        engine = PolicyEngine(
            {"strict": PolicyProfile(name="strict", mode="enforce")},
            default_profile="strict",
        )
        middleware = PolicyMiddleware(
            audit=AuditLogger(audit_file=tmp_path / "audit.log"),
            policy_engine=engine,
            default_profile="strict",
        )
        state: dict[str, object] = {}

        class _FakeFastMCPContext:
            async def set_state(self, key, value, *, serializable=True):
                state[key] = value

        class _FakeMiddlewareContext:
            fastmcp_context = _FakeFastMCPContext()
            message = type("Message", (), {"name": "comfyui_get_queue", "arguments": {}})()

        calls = 0

        async def call_next(context):
            nonlocal calls
            calls += 1
            return "ok"

        result = await middleware.on_call_tool(_FakeMiddlewareContext(), call_next)

        assert result == "ok"
        assert calls == 1
        assert state[PolicyMiddleware.PROFILE_STATE_KEY] == "strict"
        assert state[PolicyMiddleware.ENGINE_STATE_KEY] is engine


class TestPolicyDecisionAudit:
    async def test_decision_audit_redacts_sensitive_arguments(self, tmp_path):
        """AC6: a token/API key in the tool arguments never reaches the log."""
        audit_file = tmp_path / "audit.log"
        engine = PolicyEngine(
            {"strict": PolicyProfile(name="strict", mode="enforce", denied_nodes=["Terminal"])},
            default_profile="strict",
        )
        middleware = PolicyMiddleware(
            audit=AuditLogger(audit_file=audit_file),
            policy_engine=engine,
            default_profile="strict",
        )
        decision = engine.evaluate(["Terminal"], "comfyui_run_workflow")

        await middleware.audit_decision(
            tool="comfyui_run_workflow",
            decision=decision,
            arguments={
                "workflow": '{"1": {"class_type": "Terminal"}}',
                "api_key": "sk-live-secret",
                "auth": {"access_token": "tok-secret", "user": "alice"},
            },
        )

        records = _read_audit_lines(audit_file)
        policy_records = [r for r in records if r["action"] == "policy_decision"]
        assert len(policy_records) == 1
        record = policy_records[0]
        assert record["tool"] == "comfyui_run_workflow"
        assert record["nodes_used"] == ["Terminal"]
        extra = record["extra"]
        assert extra["decision"] == "deny"
        assert extra["profile"] == "strict"
        assert extra["rule"] == "denied_node:Terminal"
        assert extra["arguments"] == {
            "workflow": '{"1": {"class_type": "Terminal"}}',
            "auth": {"user": "alice"},
        }
        # The secret values never appear anywhere in the serialised record.
        assert "sk-live-secret" not in json.dumps(record)
        assert "tok-secret" not in json.dumps(record)


class TestSettingsIntegration:
    def test_settings_profiles_round_trip_into_engine(self, tmp_path):
        """AC1: a profile with allowed and denied node classes decides."""
        config_file = tmp_path / "config.yaml"
        config_file.write_text(
            """
security:
  mode: audit
  default_profile: prod
  profiles:
    prod:
      mode: enforce
      allowed_nodes: [KSampler, SaveImage]
      denied_nodes: [Terminal]
""",
            encoding="utf-8",
        )
        from comfyui_mcp.config import load_settings

        settings = load_settings(config_file)
        engine = server_mod._create_policy_engine(settings)

        denied = engine.evaluate(["KSampler", "Terminal"], "comfyui_run_workflow")
        allowed = engine.evaluate(["KSampler", "SaveImage"], "comfyui_run_workflow")

        assert (denied.decision, denied.profile, denied.rule) == (
            "deny",
            "prod",
            "denied_node:Terminal",
        )
        assert (allowed.decision, allowed.rule) == ("allow", "default_allow")
