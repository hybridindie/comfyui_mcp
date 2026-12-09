---
type: reference
title: "Server & middleware"
description: "The FastMCP 4 server, the middleware stack, dependency injection, and how registration works."
created: 2026-10-06
updated: 2026-12-04
---

# Server & middleware

## Entry point

`server.py` builds everything in `_build_server()`, which returns
`tuple[FastMCP, Settings, TargetRouter, httpx.AsyncClient]` — the module
objects are built once and reused. Transports: stdio by default;
Streamable HTTP when `transport.remote.enabled` (host/port go to `mcp.run()`,
not the constructor — a FastMCP 4 change).

At startup, the server lifespan fetches the ComfyUI `/features` dict once
and records it into the audit trail (`action: "server_features"`) so
runs against capability-differing servers are distinguishable. Failures are
debug-logged and non-fatal.

## The middleware stack

`SecurityMiddleware` is the custom one (rate limit + entry audit via the
FastMCP 4 `on_call_tool` hook, sensitive arguments redacted). Alongside it,
built-in FastMCP 4 middleware covers cross-cutting behavior:

| Middleware | Purpose |
|---|---|
| `SecurityMiddleware` (custom) | Per-call rate-limit check + entry audit record, args redacted |
| `TargetRoutingMiddleware` (custom) | Binds the calling session's selected target for the request |
| `PolicyMiddleware` (custom) | Publishes the active policy engine and target profile to request state |
| `ResponseCachingMiddleware` | Caches read-only tools + resources, 30s TTL; omitted when multiple targets are configured |
| `ResponseLimitingMiddleware` | Caps `list_nodes` / `list_models` / `get_history` payloads at 500KB |
| `PingMiddleware` | Keeps long-lived HTTP connections alive |
| `StructuredLoggingMiddleware` | Ops/observability logging, `include_payloads=False` (the AuditLogger redacts) |

Error details are masked at the constructor
(`mask_error_details=True`): clients see only `ToolError` messages the
server chose to send, not tracebacks.

## Cross-cutting enforcement: in-tool or middleware

The security invariants (rate limiting, audit logging) must hold for every
tool call — but *where* is a module decision. Tools may call
`limiter.check()` / `audit.async_log()` themselves, or rely on the
middleware. The invariant tests assert enforcement fires either way; the
middleware now carries the entry records, tool bodies keep lifecycle
records (`submitted`, `completed`, `upload_rejected`, ...). When an audit
record must exist is part of the contract, not an implementation detail.

## Dependency injection

`dependencies.py` exposes `Depends()` providers for the singletons —
`client`, `client_pool`, `policy_engine`, `audit`, `inspector`, `limiter` —
configured at startup.
`Depends()` parameters are auto-excluded from the MCP tool schema and
resolved at runtime. Two registration patterns coexist:

- Factory: `register_*_tools()` functions return `dict[str, Any]` mapping
  tool names to callables (tests invoke them directly)
- DI: module-level `@mcp.tool()` functions with `Depends()` parameters

Both are pinned by invariant tests; the DI version of `get_history`
(`tools/history_di.py`) is the canonical example of the second pattern.

## Targets, routing, and policy

`TargetRegistry` (`targets.py`) validates the configured targets; `TargetClientPool`
(`client.py`) owns one `ComfyUIClient` per target; `TargetRouter`
(`target_router.py`) resolves the calling session's selection and transparently
delegates the client surface. `TargetRoutingMiddleware` binds the session key
(HTTP `mcp-session-id`, or a constant for stdio), and `PolicyMiddleware`
publishes the selected target's `policy_profile` for the generation gate.

## Registration surfaces

One server instance registers all four component kinds:

- 63 tools across 11 modules under `tools/`
- 7 resources (`resources.py`) plus the templated `comfyui://models/{folder}`
  URI — browsing URIs with path-traversal screening
- 4 prompts (`prompts.py`) — workflow recipes
- optional `TasksExtension` when `tasks.enabled`
