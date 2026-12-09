# Changelog

All notable changes to **comfyui-mcp-secure** are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [2.4.1] — 2026-12-09

Registry metadata patch. No runtime changes.

### Added

- Official MCP Registry listing *(#227)*: `server.json` publishes this PyPI
  package as `io.github.hybridindie/comfyui-mcp-secure`; the release workflow
  publishes the listing with GitHub OIDC after PyPI succeeds. The README
  carries the `mcp-name` ownership token the registry checks against the PyPI
  description.

## [2.4.0] — 2026-12-09

**Policy and reach.** Enforce mode becomes an operator policy layer: named
profiles decide allow / deny / require-approval before submission, a human
approval gate fails closed, and the audit log is hash-chained and verifiable.
The same release adds authenticated multi-target routing, workflow
slots/diff/repair with UI-export conversion, media upload and output, bounded
batches, a doctor command, and a creator/developer split in the docs.

### Added

- Governed execution profiles *(#271, #289–#292)*: named `security.profiles`
  with allow / deny / require-approval rules, a human approval gate before
  `POST /prompt`, hash-chained audit records with `scripts/verify_audit.py`, and
  `comfyui_list_policy_decisions`.
- Authenticated multi-target gateway *(#277, #293–#297)*: named `targets` with
  bearer/basic auth, per-target policy profiles, a pooled client per target,
  session-stable target selection, `comfyui_select_target`,
  `comfyui_list_targets`, and the `comfyui://targets` resource.
- Workflow authoring and repair *(#283, #298–#301)*: canonical slot addresses
  for API and UI exports, `comfyui_list_workflow_slots`,
  `comfyui_set_workflow_slots`, `comfyui_diff_workflows`, and
  `comfyui_repair_workflow` with allowlisted fixes and fresh validation.
- Media output retrieval *(#228)*: `comfyui_get_output` fetches video,
  audio, image, or GIF outputs by URL (default), ComfyUI-relative path, or an
  inline data URI for small allow-listed media. Inline is capped at 8 MiB and
  falls back to a URL for oversized or active/unknown content types; read-only
  output names bypass the upload extension allow-list but keep traversal
  checks.
- Video/audio uploads *(#264)*: `comfyui_upload_media` accepts base64 media for
  VHS/AnimateDiff, video-to-video, and audio-driven workflows. It uses a
  separate `security.allowed_media_extensions` allowlist (empty disables it),
  sends the real content type instead of `image/png`, and applies the same
  traversal, size, rate-limit, and audit controls. `comfyui_upload_image` stays
  image/JSON-only.
- Bounded batch generation *(#229)*: `comfyui_generate_batch` renders a
  prompt x seed matrix (max 8 variants) with one rate-limit token, returns a
  prompt id per variant, and reports partial failures without hiding the
  successful submissions.
- MCP resources for outputs and jobs *(#231)*: `comfyui://outputs` lists
  recent history files (newest first, bounded to 100) and `comfyui://jobs`
  returns queue ids plus a recent-history summary (bounded to 20). Both use the
  read-only limiter and audit record.
- Doctor diagnostics *(#226, #259)*: config, audit-path, transport/auth,
  ComfyUI, `/features`, Manager, and Model-Manager checks with pass/warn/fail
  and a next step for each failure. Run `comfyui-mcp-doctor` from an installed
  package (`scripts/doctor.py` in a checkout); `--json` for automation.
- Skills: `edit`, `batch`, `security-review`, and `connect` recipes for the
  common image-edit, matrix, security-onboarding, and client-setup flows.
- `scripts/policy_init.py` *(#230)*: turns the audit log into a reviewable
  `security.allowed_nodes` allowlist, counting each workflow once, excluding
  dangerous and policy-denied nodes, and flagging allowlist entries that were
  never observed. `--apply` writes the config and keeps a `.bak`.
- Tool-surface profile *(#212)*: `tools.profile: "core"` exposes the 26-tool
  generation/jobs/files/discovery loop and hides history, settings, downloads,
  node packs, subgraphs, presets, and other niche tools. Hidden tools are not
  listed and a direct call returns `NotFoundError`; prompts and resources are
  unaffected. `full` remains the default.
- Declarative workflow policy *(#211)*: `security.policy` adds `deny_nodes`,
  `warn_nodes`, `on_warning` (`elicit` | `block` | `allow`), `max_nodes`, and
  `allowed_model_folders`. Hard rules block in enforce mode and warn in audit
  mode; `on_warning: block` makes enforce usable unattended. Unknown keys are
  rejected at startup, subgraph nodes count toward the cap, and the fired rule
  is named in the warning and the audit record's `policy` snapshot.
- Sessionless-protocol elicitation *(#210)*: enforce-mode gates on 2026-07-28+
  connections return an `InputRequiredResult` with a boolean approval request
  and read the answer from `ctx.input_responses`, because `ctx.elicit()` has no
  back-channel there. Handshake connections are unchanged; both eras fail
  closed on decline.
- Audit log rotation and retention *(#208)*: `logging.max_bytes` (default
  10 MiB) and `logging.backup_count` (default 5) rotate `audit.log` through
  `audit.log.1` … `audit.log.N`. Rotation is atomic under the existing lock
  and refuses a symlinked backup path; `max_bytes: 0` disables it.
- Enforce-mode elicitation gates on `comfyui_install_custom_node`,
  `comfyui_uninstall_custom_node`, `comfyui_update_custom_node`, and
  `comfyui_update_settings` *(#205)*. A decline, a cancel, or a missing
  elicitation channel raises `ConsentDeniedError` and never reaches ComfyUI.
  Audit mode keeps the previous non-blocking behavior.
- `security/consent.py` — shared `require_confirmation()` helper and
  `ConsentDeniedError`. The audit trail records `eliciting_confirmation`,
  `confirmation_unavailable`, `confirmed`, and `elicitation_declined`.
- `scripts/compat_probe.py` and the nightly **ComfyUI compatibility** workflow
  *(#209)*: read-only endpoint checks plus a model-free
  `/prompt` → `/api/jobs` → `/history` → `/view` round trip against upstream
  `master`, so API drift fails a scheduled job instead of reaching users.
- Bearer-token auth for the Streamable HTTP transport *(#207)*:
  `transport.remote.auth.tokens` maps identity labels to environment variable
  names, non-loopback binds are refused without auth, the identity label is
  written to the audit trail, and per-identity rate-limit buckets keep clients
  from sharing a quota. Startup fails closed if auth is enabled but no token
  variable is set.

### Changed

- CI builds the VitePress docs on every PR (same build as the Pages
  deploy), so a broken page or dead nav/sidebar link fails before merge. The
  deploy workflow now installs from the lockfile with `npm ci`.
- Documented bearer-auth client setup for Claude Code/Desktop, Cursor, and
  OpenCode, plus an authenticated HTTP Docker Compose example.
- Agent tooling: track the OpenCode plugin runtime manifest and lockfile, and
  pin the TasksExtension capability key in the background-task tests.
- `register_node_tools()` and `register_settings_tools()` now take the
  security `mode` so the gates follow `security.mode`.
- **Agent harness** — rules moved from `.opencode/rules/` to `.claude/rules/`
  (indexed from `AGENTS.md`) and a Claude Code harness (`CLAUDE.md`,
  `.claude/`) added alongside OpenCode, rendered from genesis (stacks
  `python`, `mcp`). No change to the server.

### Fixed

- Offline enrichment against a named target *(#309)*: `TargetRequestError` now
  subclasses `httpx.RequestError`, so `summarize_workflow`,
  `analyze_workflow`, `validate_workflow`, and other best-effort paths degrade
  with a warning when the default target is unreachable instead of failing the
  whole call.
- Upload errors reach the client *(#307)*: `comfyui_upload_image`,
  `comfyui_upload_media` and `comfyui_upload_mask` now raise `ToolError` for
  failures the caller can fix (bad filename or extension, payload too large,
  invalid base64, ComfyUI refusing the upload, ComfyUI unreachable), so the
  message survives `mask_error_details` instead of arriving as "Error calling
  tool". ComfyUI refusals report the HTTP status only, never the response
  body; unexpected exceptions stay masked.
- Rate-limit categories now resolve for registered `comfyui_*` names *(#238)*.
  The middleware looked up the map with the prefixed tool name while the map
  was keyed by the unprefixed name, so every tool fell back to the read bucket;
  the generation, workflow, and file limits now apply as configured.
- Workflow inspection now re-inspects the effective graph after ComfyUI's
  server-side node replacements *(#206)*. For every candidate in
  `/node_replacements`, the inspector rewrites the `class_type`, remaps the
  submitted inputs (`old_id` → `new_id`, plus `set_value` constants), and scans
  the result — so a benign node cannot become a dangerous one after vetting.
  Flags replacement targets absent from `/object_info` as uninspectable, and
  deduplicates repeated warnings.

### Documentation

- Creator/developer split and a first-class **Why this server** page *(#313)*:
  per-track navigation and sidebars, a developer landing page, a consolidated
  official-server comparison with a decision guide and current remote/UI-export
  facts, and a creator/operator split on the home page and guides index.
- Creator track and skills reference *(#255)*: a plain-language **For creators**
  section (agent setup, first session, generate, edit, batch, custom workflows,
  models) and a **Skills** page covering the twelve `skills/` recipes and their
  install paths. The site nav and home page now lead with the creator track.
- Docs accuracy pass *(#256–#258, #260, #261)*: correct the `get_image` return
  shape and the `wait` default, scope the enforce-mode allowlist to a non-empty
  `allowed_nodes`, state which tools preflight a model, note the tools hidden by
  `tools.profile: "core"`, and add a video/audio outputs guide with the inline
  cap and upload limits.


## [2.3.0] — 2026-10-06

Additive minor release. Adds partial execution targets, loop-structure
validation, upload size enforcement, and a security fix for inline content
types. Migrates off the FastMCP 4 beta to stable 4.0.11.

### Added

- **Partial execution targets** *(#112)* — `comfyui_run_workflow` and
  `comfyui_run_workflow_stream` accept an optional `partial_execution_targets`
  list (native upstream partial execution). Node IDs are validated locally
  before submit and threaded through the submit envelope; empty lists are
  rejected and the request body omits the key entirely when unset, so the
  historical wire shape is unchanged.
- **Loop-structure validation for Generic Loops** *(#180)* — the workflow
  validator now ports ComfyUI's server-side loop pairing/escape/accumulate
  rules (`comfy_execution.validation.validate_loops`), catching orphaned
  `StartLoop`/`EndLoop` graphs that previously passed validation silently.
  Detects `loop_end_without_start`, `loop_start_without_end`,
  `ambiguous_loop_nesting`, `loop_escape`, and `loop_accumulate_from_body`;
  boundaries are detected via `object_info` loop metadata when the server
  exposes it, with core class_types as fallback. Zero cost when no loop
  nodes are present.
- **`max_upload_size` enforcement in `comfyui_upload_image`** *(#178)* —
  fetches the server's `/features` limit before posting `/upload/image`,
  returning a precise local `ValueError` naming the byte budget instead of
  an opaque HTTP 413. Falls back to the config limit when `/features` is
  absent, and skips the check when the key isn't reported. Rejections are
  audit-logged as `upload_rejected`. `/features` responses are cached with a
  5-minute TTL (never caching failures).
- **Server capability flags documented + recorded at startup** *(#179)* —
  the `comfyui_get_server_features` docstring documents the `/features` keys
  worth reasoning about (`assets`, `node_replacements`, `max_upload_size`,
  `supports_model_type_tags`, Manager v4). `_lifespan` records the fetched
  features dict once into the audit trail (`action=server_features`) so runs
  against capability-differing servers are distinguishable; failures are
  debug-logged and non-fatal.

### Fixed

- **Content-type allow-list for images inlined from `/view`** *(#177)* —
  upstream ComfyUI forces renderable/active content types (HTML, JS, CSS,
  SVG, XML) to download instead of rendering inline
  (GHSA-779p-m5rp-r4h4). Our `comfyui_get_image` relayed whatever
  content type the server sent straight into a renderable `data:` URI,
  making this MCP server the XSS relay upstream had just closed. It now
  allow-lists raster `image/*` only (blocking `image/svg+xml`, an active
  XML document type), rejects missing/unknown content types by default,
  and audit-logs rejections (`action=content_type_rejected`). The
  client no longer substitutes a synthetic `image/png` when the header is
  missing. The `response_format=url` path is unchanged.
- **V3-schema `object_info` link parsing** *(#114)* — V3 payloads with
  `DynamicCombo` values like `["simple", {...}]` were misclassified as node
  links, breaking cycle detection and mermaid rendering. `_is_link` now
  matches upstream `graph_utils.is_link` (slot must be int/float), with the
  fix centralized across analyze, cycle-check, `remove_node`, and mermaid
  summarize via a shared `_link_source` helper.

### Changed

- **fastmcp 4.0.0b3 → stable 4.0.11** *(#176)* — off the beta onto the
  stable 4.x line (`fastmcp[tasks]>=4.0.11,<5`). Also bumped dev
  dependencies: mypy 1.19.1 → 2.4.0 (no issues across all 37 source
  files), openai 2.36.0 → 3.24.0 (inspect-ai verified compatible; floor
  now `>=3.1.0`), plus `inspect-ai>=0.3.276`.
- **Model Manager URL rename** — upstream repo moved; docs and
  `ModelManagerDetector` updated from `hayden-fr` → `hayden-cn` (#179).

### Security

- **Content-type allow-list for inline `/view` images** (see *Fixed*,
  #177) — closes an XSS-relay path by never inlining non-raster content
  types from the ComfyUI server.

## [2.2.0] — 2026-08-29

### Added

- **Server-side node replacement warnings** — the workflow inspector now
  fetches ComfyUI's `/node_replacements` map and warns when a submitted
  `class_type` will be silently rewritten server-side before validation.
  This narrows (but does not fully close) the gap where the inspector vets
  the pre-submission graph but the server replaces nodes after inspection —
  what executes may still differ from what was vetted. The warning surfaces
  every replacement candidate for a replaced `class_type` (not just the
  first), and recurses into subgraphs. The residual known limitation is
  that audit-mode inspection does not re-inspect the post-replacement graph;
  the warning is the mitigation. Warnings are emitted in both
  `validate_workflow` and `_submit_workflow` (generation tools) (#111).
- **`/global_subgraphs` endpoints** — `comfyui_list_subgraphs` lists
  reusable subgraph templates (custom-node + blueprint subgraphs) from
  `GET /global_subgraphs`; `comfyui_get_subgraph` fetches a single
  subgraph's JSON (node map) from `GET /global_subgraphs/{id}` for
  inspection or insertion. New `insert_subgraph` operation in
  `workflow/operations.py` embeds a subgraph node map into a workflow,
  with the inspector recursing into it (#110). Depends on the inspector
  subgraph recursion from #110 (#144).
- **Subgraph inspection** — the workflow inspector now recurses into
  subgraph nodes (class_type containing `subgraph`) when the nested node map
  is embedded inline, so dangerous nodes and suspicious inputs inside
  subgraphs are detected. When a subgraph reference has no inline node map,
  a `"contains unexpanded subgraph — cannot fully inspect"` warning is
  emitted so callers know inspection is incomplete (#110).
- **First-party cloud API nodes flagged** — `_DEFAULT_DANGEROUS_NODES` now
  includes all 135 first-party ComfyUI cloud API node class_types across 16
  vendors (BFL, Gemini, Ideogram, Kling, Luma, Minimax, Moonvalley, OpenAI,
  Pika, PixVerse, Recraft, Rodin, Runway, Stability AI, Tripo, Veo2/Veo3).
  These nodes send user prompts/images to paid third-party services from the
  ComfyUI host, incurring real monetary cost — they now trigger warnings
  by default (#109).
- **`/experiment/models` metadata + preview** —
  `comfyui_list_models_detailed` lists models in a folder with file
  metadata (`name`, `pathIndex`, `modified`, `created`, `size`) from
  `/experiment/models/{folder}`; `comfyui_get_model_preview` fetches a
  model's preview image via `/experiment/models/preview/...` (returns
  base64 image data + mime type, or `{"available": false}` on 404) (#143).
- **`/settings` read/write** — `comfyui_get_settings` reads ComfyUI server
  settings (sampler defaults, UI prefs, feature flags) from `GET /settings`;
  `comfyui_update_settings` merges new settings via `POST /settings`
  (audit-logged; mutating). A `comfyui://settings` resource exposes the
  read-only view (#142).
- **Native `/api/jobs/{id}/cancel` + batch cancel** — `comfyui_cancel_job`
  now uses the native state-agnostic jobs-cancel endpoint (server classifies
  running/pending/terminal) and falls back to the legacy `/queue` delete on
  404 (older ComfyUI). New `comfyui_cancel_jobs` tool batch-cancels by
  `job_ids` via `/api/jobs/cancel` (#141).
- **`ctx.report_progress` + `ctx.read_resource` in generation tools** —
  `run_workflow_stream` reports step/total as MCP progress notifications
  (clients get live updates instead of polling `get_progress`); `generate_image`
  preflights the named model via the `comfyui://models/checkpoints` resource
  and fails fast (no `/prompt` round-trip) when the model is absent.
  Direct/test callers (ctx=None) keep the pre-existing behavior (#140).
- **Built-in FastMCP 4 middleware wired** alongside `SecurityMiddleware` —
  `ResponseCachingMiddleware` (caches read-only tools + the 4 `comfyui://`
  resources, 30s TTL), `ResponseLimitingMiddleware` (caps
  `list_nodes`/`list_models`/`get_history` payloads at 500KB),
  `PingMiddleware` (keeps long-lived HTTP connections alive),
  `StructuredLoggingMiddleware` (ops/observability, `include_payloads=False`)
  (#139).
- **`SecurityMiddleware` covers resources and prompts** — added
  `on_read_resource` and `on_get_prompt` hooks so the middleware enforces
  rate-limit + entry-audit for all three component types, not just tools.
  Closes the gap where resources/prompts had no middleware coverage and no
  test guardrail (#136).
- **Resources** (`resources.py`) — read-only ComfyUI state the LLM can
  browse by URI without a tool call: `comfyui://models/{folder}`,
  `comfyui://nodes/installed`, `comfyui://queue`, `comfyui://system`.
  Templated resources inherit FastMCP 4's built-in path-traversal screening
  (#124, #130).
- **Prompts** (`prompts.py`) — reusable workflow-template recipes
  (`txt2img_prompt`, `img2img_prompt`, `inpaint_prompt`, `upscale_prompt`)
  returning a plain string auto-wrapped as a user message (#124, #130).
- **`SecurityMiddleware`** (`middleware.py`) — centralizes rate-limit
  checks + entry audit logging across every tool call via the FastMCP 4
  `on_call_tool` hook. Sensitive tool arguments are redacted before the
  audit record is written. `mask_error_details=True` on the server
  constructor masks internal exception tracebacks from clients (#125,
  #131).
- **Dependency injection** (`dependencies.py`) — `Depends()` providers
  for the `client`/`audit`/`inspector`/`limiter` singletons
  (`configure_dependencies()` at startup). `tools/history_di.py` is the
  canonical DI module — the factory `history.py` was deleted (#126, #132,
  #138). Per-file `B008` ruff ignore for the `Depends()`-in-default idiom.
- **Elicitation gate** — enforce-mode workflows with dangerous-node or
  suspicious-input warnings now `ctx.elicit()` the user for confirmation
  before submission. Decline/cancel raises `WorkflowBlockedError` without
  calling `post_prompt`. Direct/test callers without a `Context` keep the
  pre-existing behavior (#127, #133).
- **Background tasks** (optional) — `TasksExtension` (Docket-backed) for
  long-running workflows over the HTTP transport. Disabled by default;
  `tasks.enabled` config + `COMFYUI_TASKS_ENABLED`/
  `COMFYUI_TASKS_BACKEND_URL` env overrides. In-memory (`memory://`) or
  Redis (`redis://host:port/db`) backends (#128, #134).

### Changed

- **Dropped redundant in-tool limiter/audit boilerplate** — 43
  `limiter.check()` and 22 `audit.async_log(action="called")` calls removed
  from tool bodies now that `SecurityMiddleware` enforces them. The 41
  lifecycle audit logs (`submitted`, `completed`, `inspected`, etc.) stay.
  Invariant tests strengthened from closure-presence to
  middleware-invocation (prove enforcement fires, not just capture) (#137).
- **Migrated to FastMCP 4 beta** (`fastmcp[tasks]==4.0.0b1`, built on MCP SDK
  v2). The server now imports `FastMCP` from `fastmcp` instead of the
  `mcp.server.fastmcp` bundle bundled in `mcp` v1. `ToolAnnotations` field
  arguments converted from camelCase to snake_case (`readOnlyHint` →
  `read_only_hint`, etc.). `host`/`port` transport settings moved from the
  `FastMCP()` constructor to `mcp.run()`; the streamable-HTTP transport is
  now named `"http"` internally (#123, #129).
- **Consolidated `CLAUDE.md` into `AGENTS.md`** — single harness-agnostic
  entry point, no more Claude Code coupling. All live references in tests,
  the review subagent, and rules updated (#123, #129).
- **Updated `.opencode/rules/`** to permit the cleaner architecture the
  migration unlocks: security rules 3/4 accept middleware enforcement as
  an alternative to in-tool calls; architecture rule 11 accepts
  module-level `Depends()`-decorated functions alongside the
  `register_*_tools()` factory; tools.md checklist rewritten for dual
  enforcement paths and DI; testing rule 19 covers both enforcement paths
  (#123, #129).

### Removed

- **`CLAUDE.md`** — consolidated into `AGENTS.md` (no more Claude Code
  coupling). The path-scoped `.opencode/rules/` files are the source of
  truth (#123, #129).
- **Claude Code plugin** — `.claude-plugin/`, `.claude/`, `.mcp.json`, and the
  `hooks/` directory (Claude `PostToolUse` security-warning hook) removed.
  Security warnings already surface in the MCP tool response envelope
  (`warnings` array), so no behavior is lost; the agent reads them from the
  tool output directly.
- **GitHub Copilot instructions** — `.github/copilot-instructions.md` and
  `.github/instructions/` removed.

### Added (agent tooling)

- **`.opencode/`** — `opencode.json` (wires `context7` + `graphify` MCP
  servers, `review` subagent, `/preflight` command, graphify plugin,
  `watcher.ignore`), `rules/` (security, architecture, tools, testing,
  workflow, enforcement, graphify), `agents/review.md`, `commands/preflight.md`,
  `hooks/check-no-skipped-tests.sh`, `plugins/graphify.js`. The `graphify` MCP
  server (`python -m graphify.serve graphify-out/graph.json --transport stdio`)
  exposes `query_graph`, `get_node`, `get_neighbors`, `get_community`,
  `god_nodes`, `graph_stats`, and `shortest_path` for live agent queries
  against the knowledge graph.
- **`AGENTS.md`** — harness-agnostic entry point indexing the grounding rules.
- **`scripts/graphify.sh`** — wrapper that sources `.env` (LLM backend) and
  picks the pinned interpreter before invoking the graphify CLI.
- **`scripts/hooks/`** — graphify git hooks (`post-commit`/`post-merge`
  auto-refresh of the knowledge graph structure; `install.sh` to activate).
- **`.env.example`** — opencode opt-ins (`OPENCODE_ENABLE_EXA`,
  `OPENCODE_EXPERIMENTAL_LSP_TOOL`) and the graphify LLM backend config
  (MLflow AI Gateway primary, local ollama fallback).

### Changed (v2.2.0 session)

- **Type tightening across the codebase** — `typing.Any` reduced from 173
  to 142 occurrences. `ctx: Any` → `Context | None` in generation tools;
  `value: Any` → `object` in inspector/generation (preserves isinstance
  narrowing); `paginate()` made generic with new `PaginationEnvelope[T]`
  TypedDict (7 tool signatures tightened); new `Workflow`/`WorkflowNode`
  TypedDicts replace ~30 `dict[str, Any]` across workflow modules; new
  `tool_types.py` with 10 per-tool result TypedDicts
  (`CancelJobsResult`, `NodeAuditResult`, `ModelPreviewResult`, etc.).
  Remaining `Any` are genuine API pass-throughs and open schemas.
- **fastmcp 4.0.0b1 → 4.0.0b3** — brings `Depends`/`CallArgument`
  enhancements, Python 3.14 compat, audience pinning for Google OAuth,
  cryptography 50.0.0. Transitive: `uncalled-for 0.4.0`, `pydocket 0.24.1`.
- **Dependency floor bumps** — `websockets>=16.0`, `pytest>=9.0.0`,
  `pytest-asyncio>=1.0.0` to match `uv.lock` (major drift from old floors).
- **Docker artifacts moved to `deploy/docker/`** — `Dockerfile` and
  `docker-compose.yml` relocated from repo root for consistency with
  `deploy/k8s/`. Build context stays at repo root; `.dockerignore` remains
  at context root (Docker requirement). GitHub workflow and README updated.
- **Dockerfile Python version fixed** — `python:3.14-slim` →
  `python:3.12-slim` (CI uses 3.12, `.python-version` is 3.12,
  `requires-python >=3.12`).
- **opencode config fixed** — graphify MCP server command was a broken
  hardcoded Linux path; now portable `python3 -m graphify.serve` with
  relative graph.json path.
- **GitHub Actions bumps** — `astral-sh/setup-uv 9.0.0`,
  `docker/login-action 4.6.0`, `docker/build-push-action 7.3.0`,
  `docker/setup-buildx-action 4.2.0`, `pypa/gh-action-pypi-publish 1.14.2`.

### Removed (v2.2.0 session)

- **Stale artifacts** — `.git.broken-backup/`, `.worktrees/tool-prefix/`,
  `dist/` (v0.1.1 + v0.1.5 build artifacts), `.benchmarks/` (empty),
  stale eval report snapshots (`evals/*-report-*.md` untracked from git).
- **Stale gitignore entries** — `docs/superpowers/` (directory doesn't
  exist), `CLAUDE.md` reference in `.gitignore` comment (→ `AGENTS.md`).
- **Stale `.dockerignore` entry** — `docs` (directory doesn't exist).

## [2.1.0] — 2026-05-12

Additive minor release. Adds `comfyui_analyze_workflow`, replaces the bespoke
Ollama eval runner with an Inspect AI Task module, and introduces a Phase 5
live-execution eval. No breaking changes since 2.0.0.

### Added

- **`comfyui_analyze_workflow`** — new tool returning the workflow's structured
  analysis as a dict (`node_count`, `class_types`, `flow`, `models`,
  `parameters`, `pipeline`, `prompt_nodes`, `negative_nodes`). Use this when
  you want to read fields like `pipeline` programmatically; use
  `comfyui_summarize_workflow` for the human-readable text/Mermaid rendering
  (#83).
- **Inspect AI eval harness** — `evals/comfyui_mcp_task.py` defines the
  Phase 4 evaluation as an [Inspect AI](https://inspect.aisi.org.uk/) `Task`.
  Runs via `uv run inspect eval evals/comfyui_mcp_task.py --model
  <provider>/<name>`. Supports multi-model `eval-set` runs in one command
  and produces `.eval` logs viewable in `inspect view` (#84).
- **`comfyui_mcp_phase5` task** — second `@task` in the same module covering
  5 agentic questions: submission + status verification, validation
  rejection, state passing via `prompt_id`, recovery from intentionally
  broken workflows, and reading structured outputs. Targets verified
  against a live ComfyUI server before commit. Smoke result against
  `gpt-oss:120b-cloud`: 5/5 in 32 seconds with organic recovery flows
  (#85).
- **`inspect-ai>=0.3.200`** + **`openai`** dev dependencies (the latter is
  required by Inspect AI's Ollama provider, which uses the OpenAI SDK
  against Ollama's OpenAI-compatible API) (#84).
- **JSONL eval datasets** at `evals/2026-05-11-comfyui-mcp-v1.jsonl` and
  `evals/2026-05-12-comfyui-mcp-phase5.jsonl` — Inspect AI `Sample` format
  (one `{id, input, target}` per line) (#84, #85).

### Changed

- **`comfyui_create_workflow` `params` default** *(non-breaking)* — `"{}"` →
  `""`. The empty string is now treated as "no overrides", so callers no
  longer have to pass the literal `"{}"` JSON string. `"{}"` continues to
  work for back-compat. Non-empty, non-JSON inputs still raise. Flagged
  by Phase 4 eval agents as friction (#83).
- **Workflow-tool docstrings** — `comfyui_modify_workflow` now enumerates
  every operation's per-op JSON shape inline (no more trial-and-error on
  `input_name` vs `from_node` etc.). `comfyui_validate_workflow` spells
  out the per-key shape of the result dict including which conditions
  are blocking vs non-blocking. `comfyui_get_model_presets` and
  `comfyui_get_prompting_guide` get required/optional markers and named
  return-field shapes (#83).
- **`comfyui_create_workflow` / `comfyui_modify_workflow` size-check error
  messages** — were "Workflow JSON exceeds maximum size" when the check
  was on the `params` (resp. `operations`) string. Now correctly say
  "params JSON" / "operations JSON" (#83).

### Removed

- **`scripts/run_eval_ollama.py`** — the bespoke Ollama eval runner shipped
  in 2.0.0 has been removed in favor of the Inspect AI Task module. The
  new harness replaces the custom agent loop with `react()`, the custom
  XML/last-line response extraction with the stock `match(location="end")`
  scorer, and the markdown reports with structured `.eval` logs. The 2.0.0
  CHANGELOG entry below is retained as a historical record of what shipped
  in that release (#84).
- **`evals/2026-05-11-comfyui-mcp-v1.xml`** — replaced by the JSONL
  dataset (#84).

### Internal

- **Eval-driven tool description improvements** — the changes in #83 were
  motivated by Phase 4 eval feedback from `gpt-oss:120b-cloud` and
  `qwen3-coder:480b-cloud` flagging specific friction points around
  required/optional markers, opaque operation schemas, and the
  `params="{}"` default.
- **Phase 4 eval cross-model run** — via the new harness:
  `qwen3-coder:480b-cloud` 10/10 in ~6 min and `gpt-oss:120b-cloud` 10/10
  in ~1 min (vs the old runner's 8/10 in ~47 min on qwen3). The accuracy
  gap is partly the more forgiving `match(location="end", ignore_case=True,
  numeric=True)` scorer and partly the TDI changes propagating through.
  Phase 4 is saturated for cloud models; Phase 5 was added for that
  reason.
- **`react(submit=False)`** — both Phase 4 and Phase 5 tasks pass
  `submit=False` to `react()` so the solver's `submit()` tool call
  doesn't leak into the final assistant text, which `match(location="end")`
  would otherwise see as trailing junk (caught by qwen3:8b on Phase 4 q3
  during multi-model testing).
- **Plan archive** — `docs/superpowers/plans/2026-05-11-tool-description-improvements.md`,
  `2026-05-11-inspect-ai-eval-port.md`, `2026-05-12-phase5-live-eval.md`.

## [2.0.0] — 2026-05-11

Major release. Adopts ComfyUI's unified `/api/jobs` job-tracking endpoints, harmonizes
return shapes across workflow-submitting tools, and tightens parameter naming. The
**breaking** entries below require call-site updates for MCP clients that consumed
this server's tools as strings or that passed the renamed parameters by keyword.

Covers every change since the previous published release ([1.0.1]).

### Added

- **`comfyui_list_jobs`** — paginated cross-cut view of running, queued, and historical
  jobs, with filtering by `status` / `workflow_id` and sorting. Backed by ComfyUI's
  unified `/api/jobs` endpoint (#69).
- **Targeted interrupt** — `comfyui_interrupt` now accepts an optional `prompt_id`
  so callers can interrupt a specific running prompt instead of always doing a
  global interrupt (#69). Closes a multi-user safety footgun.
- **`comfyui_get_image` thumbnail support** — new `preview_format` (`webp` /
  `jpeg`) and `preview_quality` (1-100) parameters request server-side re-encoded
  thumbnails via `/view?preview=…;…`. Returning a 90 KB webp instead of a multi-MB
  PNG is a real bandwidth/context-window win for LLM clients (#72).
- **Upload destination controls** — `comfyui_upload_image` and `comfyui_upload_mask`
  gain `destination` (`Literal["input", "output", "temp"]`, default `input`) and
  `overwrite` (bool, default `False`) parameters. Restricted via `Literal` and
  validated again at the client layer for defense-in-depth (#72, #74).
- **`client.get_history` offset kwarg** — server-side `/history?offset=N` paging
  via the client API (the tool layer adopted it in 2.0.0 too, see _Changed_) (#72).
- **Phase 4 evaluation suite** — 10 static-only questions exercising the MCP's
  built-in templates, prompting guides, model presets, and validator/summarizer
  behavior. Reproducible by anyone with the MCP server running (#75).
- **Ollama eval runner** — `scripts/run_eval_ollama.py` mirrors the upstream
  Anthropic eval harness but targets Ollama (including `*-cloud` models). Adds a
  one-shot prompt-format nudge and a last-line fallback extractor to handle OSS
  models that don't reliably emit `<response>` XML tags (#75).
- **`LimitField` / `OffsetField` type aliases** — shared `Annotated[int, Field(...)]`
  aliases in `pagination.py` so list tools advertise pagination constraints in
  their JSON schema (#70).

### Changed

- **Unified wait-envelope** *(breaking)* — `comfyui_run_workflow`,
  `comfyui_run_workflow_stream`, `comfyui_generate_image`, `comfyui_transform_image`,
  `comfyui_inpaint_image`, and `comfyui_upscale_image` now all return a uniform
  `dict[str, Any]` regardless of `wait`/`stream` mode. The envelope has `status`
  (one of `submitted` / `completed` / `interrupted` / `error` / `timeout`),
  `prompt_id`, optional `warnings`, plus `outputs` / `elapsed_seconds` / `step` /
  `total_steps` etc. when `wait=True`, and `events` when streaming. Callers that
  parsed the return as a string (`wait=False` legacy path) or via `json.loads()`
  (`wait=True` legacy path) must update to read fields directly off the dict (#79).
- **`comfyui_get_job` response shape** *(breaking)* — was the legacy `/history`
  envelope `{prompt_id: {…}}`; now returns the flat unified job object from
  `/api/jobs/{id}`, including queued and running jobs (which the old endpoint
  couldn't see). Callers must read fields directly off the returned dict (#69).
- **List-tool response shapes** *(breaking)* — `comfyui_list_extensions`,
  `comfyui_list_model_folders`, and `comfyui_list_workflows` now return the
  standard pagination envelope `{items, total, offset, limit, has_more}` instead
  of bare lists or raw dicts. `comfyui_list_workflows` additionally flattens the
  upstream `dict[package, list[template]]` into `items: [{package, templates}]`.
  Callers must read `result["items"]` rather than indexing the response directly
  (#70).
- **`comfyui_get_history` envelope** *(breaking)* — now uses server-side
  `/history?offset=N` paging instead of fetching up to 1000 entries and slicing
  client-side. Envelope adds `count` (items in this page) and `total: int | None`
  (set only when the true count is provable: `offset + count` on the last page,
  `0` for an empty history at `offset=0`, `None` when paging is active or has
  paged past the end). The previous 1000-entry ceiling is gone (#78). Callers
  must handle `total: None`; use `has_more` as the canonical end-of-history signal.
- **`id` → `node_id` parameter rename** *(breaking)* — `comfyui_install_custom_node`,
  `comfyui_uninstall_custom_node`, and `comfyui_update_custom_node` now accept
  `node_id` instead of `id`. Drops the `# noqa: A002` builtin-shadow markers and
  adds `Field` constraints (`min_length=1, max_length=200`). The wire-level field
  sent to the ComfyUI Manager API is unchanged. MCP callers passing `id=` as a
  keyword must update; positional calls are unaffected (#70).
- **`format` → `output_format` parameter rename** *(breaking)* — `comfyui_summarize_workflow`
  now accepts `output_format` instead of `format`, with values restricted to
  `text` or `mermaid` via a Pydantic `Literal`. MCP callers passing `format=`
  as a keyword must update (#70).
- **`comfyui_get_progress` now sources job data from `/api/jobs/{id}`** instead of
  `/history/{prompt_id}` + `/queue`, matching `comfyui_get_job`. Adds a status
  mapping (`pending` → `queued`, `in_progress` → `running`, `completed` →
  `completed`, `failed` → `error`, `cancelled` → `interrupted`). The pre-flight
  check in the WebSocket-wait path also uses the unified endpoint now. `cancelled`
  → `interrupted` was previously unreachable via the legacy code path (#76).
- **`preflight_history` event renamed to `preflight_terminal`** *(minor breaking
  for stream consumers)* — the marker event in `comfyui_run_workflow_stream`'s
  output that signals "the job was already terminal before the WebSocket attached"
  used the old endpoint name. Renamed to describe what was detected (#80).
- **`limit` parameter constraints surfaced in JSON schema** — list tools now
  advertise `ge=1, le=100` via `Annotated[..., Field(...)]`, satisfying
  CLAUDE.md rule 13 (3+ params should use Field) (#70, #74).
- **Defense-in-depth on `destination` enum** — `comfyui_upload_image` /
  `comfyui_upload_mask` validate `destination` at both the FastMCP/Pydantic
  boundary and the client layer's runtime check (#72, #74).
- **Pre-commit `ruff` pinned to `v0.15.12`** (was `v0.8.6`) — aligns with the
  ruff version that `uv sync` installs in the venv, eliminating spurious
  reformat diffs (#71).

### Fixed

- **`analyze_workflow` crash on `txt2vid_*` templates** — the analyzer's
  `display_name` fallback only kicked in when the upstream `object_info` key was
  *absent*, not when it was explicitly `None`. ComfyUI returns
  `{"display_name": None}` for some nodes (e.g. `SaveAnimatedWEBP`), which
  propagated into the flow list and crashed `' -> '.join(flow_parts)` with
  `sequence item N: expected str instance, NoneType found`. Now falls back to
  `class_type` for any falsy `display_name`. Surfaced by the Phase 4 eval
  drafting work (#75).
- **`comfyui_get_history` pagination total bug** — silently capped at 100 and
  reported that cap as `total`, hiding the existence of older entries (#70).
- **`comfyui_validate_workflow` docstring** lied about return shape (claimed
  JSON string; actually returns a dict) (#70).
- **`_VALID_JOB_STATUSES` allowlist missing `cancelled`** — callers passing
  `status=["cancelled"]` to `client.get_jobs` or `comfyui_list_jobs` hit a
  spurious client-side `ValueError` even though ComfyUI's `JobStatus.ALL`
  includes `cancelled`. Now in sync with upstream (#77).
- **`_submit_workflow` missing `prompt_id` no longer silently fabricated** —
  an empty/missing/non-string `prompt_id` in the upstream response now raises
  `RuntimeError` and audit-logs the response payload, rather than returning a
  successful-looking envelope with `prompt_id="unknown"` (#79).
- **`wait=True` with `progress=None` now fails fast** — previously the wait
  branch was silently skipped, returning a `submitted` envelope and breaking the
  `wait` contract. Matches the existing `stream_events` check (#79).
- **HTTP-polling fallback's terminal-status set** — `_poll_until_complete` only
  broke on `completed`/`error`. A cancelled job during WS-fallback polling would
  loop until timeout and surface as `status='timeout'` instead of `'interrupted'`.
  Now includes `interrupted` in the terminal set (#76).
- **PR review-comment fixes** along the way — `tmp_path: Any` → `tmp_path: Path`
  in `test_security_invariants.py`'s `all_tools` fixture; `httpx.AsyncClient`
  cleanup in the same fixture; misnamed `test_get_jobs_rejects_negative_limit`
  that actually tested `limit=0`; `_validate_node_id` error messages aligned
  with the renamed parameter (#71, #77).

### Removed

- **`ComfyUIClient.get_history_item`** — dead code after `comfyui_get_progress`
  was migrated to `/api/jobs/{id}` in #76. No production callers remained (#76).
- **`_format_warnings` helper** — was used to build the human-readable warning
  blurb appended to the old `wait=False` string return. With the unified dict
  envelope, warnings live in `result["warnings"]` directly (#79).

### Security

- No security-impact changes beyond the defense-in-depth `destination` enum
  validation listed under *Changed* above.

### Internal

- New `evals/` directory with the Phase 4 evaluation file and Ollama-runner
  reports (gpt-oss-120b baseline: 40% raw, 80% with one-shot prompt-format
  nudge + last-line fallback extractor).
- Plan archive at `docs/superpowers/plans/` for the major refactor PRs.

## [1.0.1] — 2026-04-03

### Fixed

- **`comfyui_upload_mask`** — used the wrong multipart field name and was
  missing the `original_ref` payload that ComfyUI's `/upload/mask` requires,
  causing uploads to fail.

## [1.0.0] — 2026-04-02

Last 1.x line release prior to the 2.0.0 cut. See git history (`git log v1.0.0`)
for changes leading up to this tag.

[2.4.1]: https://github.com/hybridindie/comfyui_mcp/releases/tag/v2.4.1
[2.4.0]: https://github.com/hybridindie/comfyui_mcp/releases/tag/v2.4.0
[2.3.0]: https://github.com/hybridindie/comfyui_mcp/releases/tag/v2.3.0
[2.2.0]: https://github.com/hybridindie/comfyui_mcp/releases/tag/v2.2.0
[2.1.0]: https://github.com/hybridindie/comfyui_mcp/releases/tag/v2.1.0
[2.0.0]: https://github.com/hybridindie/comfyui_mcp/releases/tag/v2.0.0
[1.0.1]: https://github.com/hybridindie/comfyui_mcp/releases/tag/v1.0.1
[1.0.0]: https://github.com/hybridindie/comfyui_mcp/releases/tag/v1.0.0
