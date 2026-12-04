"""ComfyUI MCP Server entry point."""

from __future__ import annotations

import contextlib
import functools
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import cast

import httpx
from fastmcp import FastMCP

from comfyui_mcp.approvals import ApprovalStore
from comfyui_mcp.audit import AuditLogger
from comfyui_mcp.client import ComfyUIClient, TargetClientPool
from comfyui_mcp.config import ModelSearchSettings, Settings, load_settings
from comfyui_mcp.dependencies import configure_dependencies
from comfyui_mcp.middleware import build_middleware_stack
from comfyui_mcp.model_manager import ModelManagerDetector
from comfyui_mcp.node_manager import ComfyUIManagerDetector
from comfyui_mcp.policy import PolicyEngine
from comfyui_mcp.progress import WebSocketProgress
from comfyui_mcp.prompts import register_prompts
from comfyui_mcp.resources import register_resources
from comfyui_mcp.security.auth import StaticBearerAuth, resolve_bearer_tokens
from comfyui_mcp.security.download_validator import DownloadValidator
from comfyui_mcp.security.inspector import WorkflowInspector, WorkflowPolicy
from comfyui_mcp.security.model_checker import ModelChecker
from comfyui_mcp.security.node_auditor import NodeAuditor
from comfyui_mcp.security.rate_limit import RateLimiter
from comfyui_mcp.security.sanitizer import PathSanitizer
from comfyui_mcp.target_router import TargetRouter
from comfyui_mcp.tools import history_di
from comfyui_mcp.tools.discovery import register_discovery_tools
from comfyui_mcp.tools.files import register_file_tools
from comfyui_mcp.tools.generation import register_generation_tools
from comfyui_mcp.tools.jobs import register_job_tools
from comfyui_mcp.tools.models import register_model_tools
from comfyui_mcp.tools.nodes import register_node_tools
from comfyui_mcp.tools.policy import register_policy_tools
from comfyui_mcp.tools.settings import register_settings_tools
from comfyui_mcp.tools.targets import register_target_tools
from comfyui_mcp.tools.workflow import register_workflow_tools


def _select_image_view_base_url(settings: Settings) -> str:
    """Choose image view link base URL with explicit fallback precedence."""
    external_url = settings.comfyui.external_url
    if external_url:
        return external_url

    comfyui_url = settings.comfyui.url
    if comfyui_url:
        return comfyui_url

    return "http://127.0.0.1:8188"


def _create_audit_logger(settings: Settings) -> AuditLogger:
    """Create and configure the audit logger."""
    audit_path = Path(settings.logging.audit_file).expanduser()
    return AuditLogger(
        audit_file=audit_path,
        max_bytes=settings.logging.max_bytes,
        backup_count=settings.logging.backup_count,
    )


def _create_workflow_inspector(settings: Settings) -> WorkflowInspector:
    """Create and configure the workflow inspector."""
    policy = settings.security.policy
    return WorkflowInspector(
        mode=settings.security.mode,
        dangerous_nodes=settings.security.dangerous_nodes,
        allowed_nodes=settings.security.allowed_nodes,
        policy=WorkflowPolicy(
            deny_nodes=frozenset(policy.deny_nodes),
            warn_nodes=frozenset(policy.warn_nodes),
            on_warning=policy.on_warning,
            max_nodes=policy.max_nodes,
            allowed_model_folders=frozenset(policy.allowed_model_folders),
        ),
    )


def _create_path_sanitizer(settings: Settings) -> PathSanitizer:
    """Create and configure the path sanitizer."""
    return PathSanitizer(
        allowed_extensions=settings.security.allowed_extensions,
        max_size_mb=settings.security.max_upload_size_mb,
        allowed_media_extensions=settings.security.allowed_media_extensions,
    )


def _create_policy_engine(settings: Settings) -> PolicyEngine:
    """Build the policy engine from the configured security profiles.

    ``SecuritySettings`` materialises a legacy ``default`` profile when the
    config has no ``profiles`` block, so an existing configuration keeps its
    previous behaviour (AC5).
    """
    return PolicyEngine(
        profiles=settings.security.profiles,
        default_profile=settings.security.default_profile,
    )


def _create_rate_limiters(settings: Settings) -> dict[str, RateLimiter]:
    """Create rate limiters for each category."""
    return {
        "workflow": RateLimiter(max_per_minute=settings.rate_limits.workflow),
        "generation": RateLimiter(max_per_minute=settings.rate_limits.generation),
        "file": RateLimiter(max_per_minute=settings.rate_limits.file_ops),
        "read": RateLimiter(max_per_minute=settings.rate_limits.read_only),
    }


def _build_auth_provider(settings: Settings) -> StaticBearerAuth | None:
    """Build the HTTP bearer-token provider, or ``None`` when auth is off.

    Fails closed: enabling auth without any of the configured token environment
    variables set is a configuration error, not an unauthenticated server.
    """
    remote = settings.transport.remote
    if not remote.enabled or not remote.auth.enabled:
        return None

    tokens = resolve_bearer_tokens(remote.auth.tokens)
    if not tokens:
        names = ", ".join(sorted(remote.auth.tokens.values()))
        raise RuntimeError(
            "transport.remote.auth.enabled is true but none of the configured "
            f"token environment variables are set ({names})"
        )
    return StaticBearerAuth(tokens)


# Core profile (issue #212): the generation, jobs, files, and discovery loop.
# Everything else is hidden — not listed and not callable by name. Keep this
# list small; a new tool is not in the core profile unless added here.
_CORE_TOOL_NAMES: frozenset[str] = frozenset(
    {
        # generation & workflow
        "comfyui_generate_image",
        "comfyui_run_workflow",
        "comfyui_run_workflow_stream",
        "comfyui_transform_image",
        "comfyui_inpaint_image",
        "comfyui_upscale_image",
        "comfyui_validate_workflow",
        "comfyui_create_workflow",
        "comfyui_modify_workflow",
        "comfyui_summarize_workflow",
        "comfyui_analyze_workflow",
        # jobs
        "comfyui_get_queue",
        "comfyui_get_job",
        "comfyui_get_progress",
        "comfyui_list_jobs",
        "comfyui_cancel_job",
        # files
        "comfyui_upload_image",
        "comfyui_upload_media",
        "comfyui_upload_mask",
        "comfyui_get_image",
        "comfyui_list_outputs",
        # discovery & system
        "comfyui_list_models",
        "comfyui_list_nodes",
        "comfyui_get_node_info",
        "comfyui_get_server_features",
        "comfyui_get_system_info",
    }
)


def _apply_tool_profile(server: FastMCP, profile: str) -> None:
    """Hide everything outside the core profile (issue #212).

    ``disable()`` + a later ``enable()`` is FastMCP's visibility model: hidden
    tools disappear from ``tools/list`` and raise ``NotFoundError`` on a direct
    call, so "hidden" is a real surface reduction, not a UI hint.
    """
    if profile != "core":
        return
    server.disable(components={"tool"})
    server.enable(names=set(_CORE_TOOL_NAMES), components={"tool"})


# Tool-name -> rate-limit category. Mirrors the per-register_*_tools() limiter
# argument wiring so the SecurityMiddleware enforces the same per-category
# limits without the in-tool limiter.check() boilerplate. Tools not listed
# default to "read" (the least-privileged bucket) in the middleware.
_TOOL_CATEGORIES: dict[str, str] = {
    # generation tools (rate_limits.generation)
    "run_workflow": "generation",
    "run_workflow_stream": "generation",
    "generate_image": "generation",
    "generate_batch": "generation",
    "transform_image": "generation",
    "inpaint_image": "generation",
    "upscale_image": "generation",
    "summarize_workflow": "read",  # uses read_limiter in generation.py
    # file tools (rate_limits.file_ops)
    "upload_image": "file",
    "upload_media": "file",
    "get_image": "file",
    "get_output": "file",
    "list_outputs": "file",
    "upload_mask": "file",
    "get_workflow_from_image": "file",
    # model tools — file ops use file, reads use read
    "download_model": "file",
    "cancel_download": "file",
    "search_models": "read",
    "get_download_tasks": "read",
    # node tools — install/uninstall/update use workflow, reads use read
    "install_custom_node": "workflow",
    "uninstall_custom_node": "workflow",
    "update_custom_node": "workflow",
    "search_custom_nodes": "read",
    "get_custom_node_status": "read",
    # job tools — mutating queue ops use workflow, reads use read
    "cancel_job": "workflow",
    "cancel_jobs": "workflow",
    "interrupt": "workflow",
    "clear_queue": "workflow",
    "get_queue": "read",
    "get_queue_status": "read",
    "get_job": "read",
    "get_progress": "read",
    # discovery / history / workflow tools all use read
    "list_models": "read",
    "list_models_detailed": "read",
    "get_model_preview": "read",
    "list_nodes": "read",
    "get_node_info": "read",
    "list_workflows": "read",
    "list_extensions": "read",
    "get_server_features": "read",
    "get_settings": "read",
    "update_settings": "workflow",
    "list_model_folders": "read",
    "get_model_metadata": "read",
    "audit_dangerous_nodes": "read",
    "get_system_info": "read",
    "get_model_presets": "read",
    "get_prompting_guide": "read",
    "get_history": "read",
    "comfyui_select_target": "read",
    "list_policy_decisions": "read",
    "create_workflow": "read",
    "modify_workflow": "read",
    "analyze_workflow": "read",
    "validate_workflow": "read",
}


def _register_all_tools(
    server: FastMCP,
    client: ComfyUIClient,
    audit: AuditLogger,
    rate_limiters: dict[str, RateLimiter],
    image_view_base_url: str | None,
    inspector: WorkflowInspector,
    sanitizer: PathSanitizer,
    node_auditor: NodeAuditor,
    progress: WebSocketProgress,
    detector: ModelManagerDetector,
    model_sanitizer: PathSanitizer,
    download_validator: DownloadValidator,
    model_checker: ModelChecker,
    model_search_settings: ModelSearchSettings,
    search_http: httpx.AsyncClient,
    node_manager: ComfyUIManagerDetector,
    policy_engine: PolicyEngine | None = None,
    audit_path: Path | None = None,
) -> None:
    """Register all MCP tool groups with their dependencies."""
    register_discovery_tools(server, client, audit, rate_limiters["read"], sanitizer, node_auditor)
    # Phase 4: history tool uses the DI version (module-level decorated fn
    # with Depends()). The factory version stays for test_security_invariants
    # closure checks until the full migration lands.
    history_di.register(server)
    register_job_tools(
        server,
        client,
        audit,
        rate_limiters["workflow"],
        read_limiter=rate_limiters["read"],
        progress=progress,
    )
    register_file_tools(
        server,
        client,
        audit,
        rate_limiters["file"],
        sanitizer,
        image_view_base_url=image_view_base_url,
    )
    register_generation_tools(
        server,
        client,
        audit,
        rate_limiters["generation"],
        inspector,
        read_limiter=rate_limiters["read"],
        progress=progress,
        model_checker=model_checker,
        sanitizer=sanitizer,
        policy_engine=policy_engine,
        approval_store=ApprovalStore(),
    )
    register_policy_tools(server, audit, audit_path=audit_path)
    register_workflow_tools(server, client, audit, rate_limiters["read"], inspector, sanitizer)
    register_model_tools(
        mcp=server,
        client=client,
        audit=audit,
        read_limiter=rate_limiters["read"],
        file_limiter=rate_limiters["file"],
        sanitizer=model_sanitizer,
        detector=detector,
        validator=download_validator,
        search_settings=model_search_settings,
        search_http=search_http,
    )
    register_node_tools(
        mcp=server,
        client=client,
        audit=audit,
        wf_limiter=rate_limiters["workflow"],
        read_limiter=rate_limiters["read"],
        node_manager=node_manager,
        node_auditor=node_auditor,
        mode=inspector.mode,
    )
    register_settings_tools(
        server, client, audit, rate_limiters["read"], sanitizer, mode=inspector.mode
    )
    # Resources and prompts use the read-only limiter — they mirror discovery
    # tools' cross-cutting concerns (rate limit + audit) but expose state as
    # URIs the LLM can browse without a tool call.
    register_resources(server, client, audit, rate_limiters["read"], sanitizer)
    register_prompts(server, client, audit, rate_limiters["read"], sanitizer)


def _build_server(
    settings: Settings | None = None,
) -> tuple[FastMCP, Settings, TargetRouter, httpx.AsyncClient]:
    """Build and configure the MCP server with all tools registered."""
    if settings is None:
        settings = load_settings()

    auth_provider = _build_auth_provider(settings)

    # One lazily-created client per configured target. The router forwards
    # every client attribute/method to the client selected by the calling
    # session (defaulting to ``targets_default``), so tools are unchanged.
    client_pool = TargetClientPool(settings.target_registry)
    router = TargetRouter(pool=client_pool)
    # The router proxies every client attribute, so it can stand in anywhere a
    # ComfyUIClient is expected.
    client = cast(ComfyUIClient, router)
    audit = _create_audit_logger(settings)
    inspector = _create_workflow_inspector(settings)
    sanitizer = _create_path_sanitizer(settings)
    node_auditor = NodeAuditor()
    rate_limiters = _create_rate_limiters(settings)
    policy_engine = _create_policy_engine(settings)

    # Node management dependencies
    node_manager = ComfyUIManagerDetector(client)

    # Model tools dependencies
    detector = ModelManagerDetector(client)
    model_sanitizer = PathSanitizer(
        allowed_extensions=settings.security.allowed_model_extensions,
        max_size_mb=settings.security.max_upload_size_mb,
    )
    download_validator = DownloadValidator(
        allowed_domains=settings.security.allowed_download_domains,
        allowed_extensions=settings.security.allowed_model_extensions,
    )
    model_checker = ModelChecker()
    search_http = httpx.AsyncClient(timeout=httpx.Timeout(connect=10, read=30, write=10, pool=10))

    # Phase 4: populate the DI provider slots so module-level decorated tools
    # (history_di, and future DI migrations) can resolve their dependencies via
    # Depends(). The factory-based tools still receive the same singletons
    # positionally through register_*_tools() — both patterns coexist.
    configure_dependencies(
        client=client,
        audit=audit,
        inspector=inspector,
        sanitizer=sanitizer,
        model_checker=model_checker,
        read_limiter=rate_limiters["read"],
        workflow_limiter=rate_limiters["workflow"],
        generation_limiter=rate_limiters["generation"],
        file_limiter=rate_limiters["file"],
        policy_engine=policy_engine,
        client_pool=client_pool,
    )

    server_kwargs: dict = {
        "name": "ComfyUI",
        "instructions": (
            "Secure MCP server for generating images and managing workflows via ComfyUI. "
            "Use generate_image for quick text-to-image, or run_workflow for custom workflows. "
            "Use list_models and list_nodes to discover available resources. "
            "IMPORTANT: Before running custom workflows with run_workflow, always check the "
            "response "
            "for warnings about dangerous nodes or suspicious inputs. If warnings are present, "
            "inform the user and ask for confirmation before proceeding with execution. "
            "If ComfyUI is local and the user needs launch/stop/update, logs, or node-pack "
            "lifecycle, prefer the `comfy` CLI; this server is for policy, audit, and "
            "URL-based access."
        ),
        "lifespan": functools.partial(
            _lifespan,
            audit=audit,
            pool=client_pool,
            client=client_pool.default(),
            search_http=search_http,
        ),
        # Phase 3: mask internal error details from clients — only ToolError
        # messages (which we control) include details. Generic exceptions get
        # a masked message rather than an internal traceback.
        "mask_error_details": True,
    }

    # Phase 6: when background tasks are enabled, pass tasks=True so async
    # tools are task-capable. Per the FastMCP 4 docs, the server-wide flag
    # enables task support for every async tool; individual tools can still
    # opt out with task=False. The TasksExtension is registered below after
    # the server is built (it needs the server instance). All our tools are
    # async, so the sync-tool caveat does not apply.
    if settings.tasks.enabled:
        server_kwargs["tasks"] = True

    if auth_provider is not None:
        server_kwargs["auth"] = auth_provider

    # FastMCP 4 moved host/port off the FastMCP() constructor to run()/http_app(),
    # so they no longer belong in server_kwargs. main() passes them to mcp.run().
    server = FastMCP(**server_kwargs)

    progress = WebSocketProgress(
        client,
        timeout=float(settings.comfyui.timeout_read),
        tls_verify=settings.comfyui.tls_verify,
    )
    _register_all_tools(
        server,
        client,
        audit,
        rate_limiters,
        _select_image_view_base_url(settings),
        inspector,
        sanitizer,
        node_auditor,
        progress,
        detector=detector,
        model_sanitizer=model_sanitizer,
        download_validator=download_validator,
        model_checker=model_checker,
        model_search_settings=settings.model_search,
        search_http=search_http,
        node_manager=node_manager,
        policy_engine=policy_engine,
        audit_path=Path(settings.logging.audit_file).expanduser(),
    )
    register_target_tools(server, router)

    _apply_tool_profile(server, settings.tools.profile)

    # Phase 3: wire the middleware stack. SecurityMiddleware centralizes rate
    # limiting (security rule 3) and entry audit logging (rule 4) so the
    # per-tool limiter.check() + audit.async_log(action="called") boilerplate
    # can be dropped. Tools keep their domain-specific lifecycle audit logs.
    for mw in build_middleware_stack(
        audit=audit,
        rate_limiters=rate_limiters,
        tool_categories=_TOOL_CATEGORIES,
        policy_engine=policy_engine,
        default_profile=settings.security.default_profile,
        target_router=router,
    ):
        server.add_middleware(mw)

    # Phase 6: register the TasksExtension when background tasks are enabled.
    # The extension backs @mcp.tool(task=True) / tasks=True with Docket
    # (in-memory by default; redis:// for horizontal scaling). It must be
    # added after the server is built and after task-capable tools register.
    if settings.tasks.enabled:
        from fastmcp_tasks import TasksExtension

        server.add_extension(TasksExtension(url=settings.tasks.backend_url))

    return server, settings, router, search_http


@contextlib.asynccontextmanager
async def _lifespan(
    app: FastMCP,
    *,
    audit: AuditLogger | None = None,
    pool: TargetClientPool | None = None,
    client: ComfyUIClient | None = None,
    search_http: httpx.AsyncClient | None = None,
) -> AsyncIterator[None]:
    """Manage async resource lifecycle for the MCP server.

    On startup, record the ComfyUI server's feature flags once into the audit
    trail (action=server_features) so runs against capability-differing
    servers are distinguishable in the audit log. Failures are non-fatal:
    the server still serves tools when /features is unreachable.

    On shutdown, close every per-target client in the pool plus the model
    search client. A missing bound argument falls back to the module-level
    singletons so direct ``_lifespan(None)`` calls keep working.
    """
    startup_client = client if client is not None else globals().get("_client")
    try:
        if audit is not None and startup_client is not None:
            try:
                features = await startup_client.get_features()
                await audit.async_log(
                    tool="server", action="server_features", extra={"features": features}
                )
            except Exception as exc:
                # Older/unreachable servers don't expose /features — startup proceeds.
                logging.getLogger(__name__).debug(
                    "Feature flags unavailable at startup (non-fatal): %s", exc
                )
        yield
    finally:
        if pool is not None:
            with contextlib.suppress(Exception):
                await pool.aclose()
        if startup_client is not None:
            with contextlib.suppress(Exception):
                await startup_client.close()
        http_client = search_http if search_http is not None else globals().get("_search_http")
        if http_client is not None:
            with contextlib.suppress(Exception):
                await http_client.aclose()


# Module-level server instance for import and CLI use
mcp, _settings, _client, _search_http = _build_server()


def main() -> None:
    """Run the MCP server."""
    if _settings.transport.remote.enabled:
        # FastMCP 4 calls the streamable-HTTP transport "http" (not
        # "streamable-http"), and host/port now live on run() not the constructor.
        mcp.run(
            transport="http",
            host=_settings.transport.remote.host,
            port=_settings.transport.remote.port,
        )
    else:
        mcp.run()


if __name__ == "__main__":
    main()
