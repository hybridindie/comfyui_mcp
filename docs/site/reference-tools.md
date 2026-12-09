---
type: reference
title: "Tools"
description: "All 63 comfyui_* tools, grouped by module, with parameters and return shapes."
created: 2026-10-06
updated: 2026-12-04
---

# Tools

All 63 tools. Generation/workflow/job tools return a uniform envelope
(`status`, `prompt_id`, `outputs`, ...) — see the
[workflow pipeline](./architecture/workflow-pipeline.md). List tools return
the pagination envelope `{items, total, offset, limit, has_more}`.

## Targets

| Tool | Description |
|------|-------------|
| `comfyui_select_target` | Pin the target used by subsequent tool calls in this MCP session. Validated against the configured targets. An unknown name returns `{ok: false, error: "unknown_target", valid_targets: [...]}` and leaves the previous selection unchanged. Success returns `{ok, selected, url, is_default, valid_targets}`. |
| `comfyui_list_targets` | List every configured target and the current session selection. Each entry carries `name`, `url`, `auth_type`, `has_credentials`, `tls_verify`, `timeout_connect`, `timeout_read`, `policy_profile`, `is_default`, and `selected`; credential values are never included. `include_health=True` probes each target's `/system_stats` in parallel with a short (2 s) timeout and adds a per-target `health` result — one unreachable target does not fail the listing. |

### Session scope and selection

- Selection is **per MCP session**, resolved from the transport: the
  `mcp-session-id` header for Streamable HTTP, and one shared selection for
  stdio (one client per process). The selection persists across calls until the
  session changes it.
- There is **no per-call target override**. `comfyui_select_target` is the only
  way to change which instance a session uses; every other tool routes through
  the session's current target.
- The selected target's `policy_profile` (or `security.default_profile` when
  the target does not set one) is what evaluates workflow submissions.
- Selection is **not multi-tenant isolation**. All sessions share the process,
  audit log, and rate limiters, and target credentials are outbound to
  ComfyUI — they do not authenticate MCP clients. Use one process per tenant
  behind authenticated TLS.

### `comfyui://targets` resource

The read-only `comfyui://targets` resource returns the same secret-free
inventory as `comfyui_list_targets` — `selected`, `default`, and one entry per
target — without probing health, so browsing it never issues a network request.
The resource reports the registry default as `selected`; use
`comfyui_list_targets` for the calling session's selection.

## Generation & workflows

| Tool | Description |
|------|-------------|
| `comfyui_generate_image` | Text-to-image using a built-in workflow. Params: prompt, negative_prompt, width, height, steps, cfg, model. Set `wait=True` to block until complete and return outputs. Preflights the named model and fails fast (no `/prompt` round-trip) when absent. |
| `comfyui_generate_batch` | Generate a bounded prompt/seed matrix (max 8 variants) with one rate-limit token; returns prompt ids and per-variant errors. Fetch with `comfyui_get_image` after polling progress. |
| `comfyui_transform_image` | Image-to-image transformation. Params: image (filename), prompt, negative_prompt, strength (0.0–1.0), steps, cfg, model. Input must be uploaded via `comfyui_upload_image` first. |
| `comfyui_inpaint_image` | Inpaint masked regions of an image. Params: image, mask (filenames), prompt, negative_prompt, strength, steps, cfg, model. Both files must be uploaded first. |
| `comfyui_upscale_image` | Upscale an image using a model-based upscaler. Params: image (filename), upscale_model (default: `RealESRGAN_x4plus.pth`). |
| `comfyui_run_workflow` | Submit a workflow in API format or as a UI export. UI exports are converted with the live `object_info` schema before inspection. Set `wait=True` to block until complete. `partial_execution_targets` (optional node-ID list) re-runs just those nodes, serving the rest from the server's execution cache. |
| `comfyui_run_workflow_stream` | Submit a workflow in API format or as a UI export and capture ComfyUI websocket stream events (`progress`, `executing`, `executed`, ...) until terminal status, returning events plus final outputs/status. Also accepts `partial_execution_targets`. |
| `comfyui_summarize_workflow` | Summarize a workflow's structure, data flow, models, and parameters. `output_format="text"` (default) or `"mermaid"` for diagram markup. |
| `comfyui_create_workflow` | Create a workflow from 14 built-in templates: txt2img/img2img/upscale/inpaint, txt2vid_animatediff/txt2vid_wan, controlnet_canny/depth/openpose, ip_adapter, lora_stack, face_restore, flux_txt2img, sdxl_txt2img. |
| `comfyui_modify_workflow` | Apply batch operations (`add_node`, `remove_node`, `set_input`, `connect`, `disconnect`) to a workflow. |
| `comfyui_analyze_workflow` | Structured analysis as a dict (`node_count`, `class_types`, `flow`, `models`, `parameters`, `pipeline`, `prompt_nodes`, `negative_nodes`). Read `pipeline` programmatically; use `summarize_workflow` for human/Mermaid rendering. |
| `comfyui_validate_workflow` | Validate structure, server compatibility, security, and loop integrity. Accepts API format or a UI export (converted first) and returns `source_format`. |
| `comfyui_list_workflow_slots` | List every editable slot with a stable address (read-only). Accepts API-format (`{node_id: {class_type, inputs}}`) or UI-export (`{nodes, links, definitions}`) JSON. Optional `node` narrows to one node id, one qualified id (`"105:11"`), or one subgraph instance id (`"105"`). Returns `{format: "api"\|"ui", count, slots}`; each slot has `address` (`node_id`, `field`, `path`, `format`, `qualified_id`), `class_type`, `value`, `value_type`, and `is_link`. Links are reported with `is_link=true` and `value_type="link"`. |
| `comfyui_set_workflow_slots` | Set slot values by address and return the edited workflow plus a diff and a fresh validation verdict (mutating, rate-limited as a workflow call). `overrides` is a JSON object mapping `"<node_id>:<field>"` (e.g. `"3:steps"`) or `"<instance>:<node_id>:<field>"` (e.g. `"105:11:seed"`) to a value; a JSON array of `{address, value}` objects is accepted as an escape hatch. Works on a deep copy; link inputs cannot be overridden. Returns `{workflow, diff: {changes, count}, validation}` where each change names the address, `class_type`, `old`, and `new`. |
| `comfyui_diff_workflows` | Structural diff of two workflows (read-only). Both `left` and `right` may be API graphs or UI exports; nodes are matched by qualified id and links are normalised to their origin endpoint before comparison. Returns `{added_nodes, removed_nodes, changed_inputs, changed_links, has_changes}`. Input and link changes are separate, so a seed edit is distinguishable from a rewire; a `class_type` change appears as a removal plus an addition. |
| `comfyui_repair_workflow` | Apply an explicit, allowlisted fix list to an API-format workflow (mutating, rate-limited as a workflow call). `fixes` is a JSON array of `{code, node_id\|qualified_id\|path, field?\|replacement?}` objects. Allowlisted codes: `missing_required_input` (restores the `object_info` default), `dangling_link` (replaces a link to a missing node with the field default), and `node_replacement` (optional `replacement` class_type, checked against `/node_replacements` when advertised). Returns `{workflow, applied, unfixable, diff, validation}`; unknown or unsafe fixes land in `unfixable` with a reason, missing defaults make a fix unfixable offline, and `validation` is a fresh verdict on the repaired document. `validation` input is accepted for provenance (`""`/`"null"` when absent). |

#### Slot addresses and repair classes

An address is `{node_id, field, path, format, qualified_id}`. `node_id` and
`field` name the input; `path` holds subgraph instance ids from the outermost
graph inward; `qualified_id` joins them (`105:11`). The string forms are
`"<node_id>:<field>"` and `"<instance>:<node_id>:<field>"`. API graphs and UI
exports share the address shape, and edits always return a deep copy.

Repair never redesigns the graph. Every change must be named by the caller and
use one of the three allowlisted codes above; anything else is reported under
`unfixable`, not guessed at. Every slot/repair mutation returns a structural
diff and a fresh validation of the edited document — a verdict from before the
change is not reused.

## Job management

| Tool | Description |
|------|-------------|
| `comfyui_get_queue` | Current execution queue state. |
| `comfyui_list_jobs` | List jobs across queue + history with status filter, sorting, pagination. |
| `comfyui_get_job` | Look up a single job (queued/running/finished) by `prompt_id`. |
| `comfyui_cancel_job` | Cancel a running or queued job. Uses the native `/api/jobs/{id}/cancel` endpoint, falls back to the legacy `/queue` delete on 404 (older ComfyUI). |
| `comfyui_cancel_jobs` | Batch-cancel one or more jobs by `prompt_id` via `/api/jobs/cancel`. |
| `comfyui_interrupt` | Interrupt the running workflow (global, or targeted via optional `prompt_id`). |
| `comfyui_get_queue_status` | Detailed queue status including running and pending prompts. |
| `comfyui_clear_queue` | Clear pending and/or running items from the queue. |
| `comfyui_get_progress` | Execution progress by `prompt_id`: status, queue position, outputs. |

## Discovery

| Tool | Description |
|------|-------------|
| `comfyui_list_models` | List available models by folder (checkpoints, loras, vae, ...). |
| `comfyui_list_models_detailed` | List models with file metadata (name, `pathIndex`, `modified`, `created`, `size`) from `/experiment/models/{folder}`. Provides the `pathIndex` for preview lookups. |
| `comfyui_get_model_preview` | Fetch a model's preview image. Returns base64 data + mime type, or `{"available": false}` on 404. |
| `comfyui_list_nodes` | List all available node types. |
| `comfyui_get_node_info` | Detailed info for a specific node type. |
| `comfyui_list_workflows` | List saved workflow templates. |
| `comfyui_list_extensions` | List available ComfyUI extensions. |
| `comfyui_get_server_features` | Server features from `/features` — see [capability flags](reference-server-features.md). |
| `comfyui_list_model_folders` | List available model folder types. |
| `comfyui_get_model_metadata` | Metadata for a specific model file. |
| `comfyui_audit_dangerous_nodes` | Scan all installed nodes; returns dangerous/suspicious ones with reasons. The input to building your allowlist/dangerous list. |
| `comfyui_list_subgraphs` | List reusable subgraph templates from `/global_subgraphs`. |
| `comfyui_get_subgraph` | Fetch one subgraph's JSON (node map) for inspection or insertion. |
| `comfyui_get_system_info` | Sanitized GPU VRAM, queue depth, ComfyUI version (whitelist-filtered from `/system_stats`). |
| `comfyui_get_settings` | Read ComfyUI server settings (sampler defaults, UI prefs, feature flags). |
| `comfyui_update_settings` | Merge new settings into the server config via `POST /settings` (audit-logged; mutating). |

## Custom node management

> Requires ComfyUI-Manager — bundled with current ComfyUI releases behind
> `--enable-manager` (verified on v0.46.3), or the standalone plugin on older
> installs. Without it these tools return a helpful error.

| Tool | Description |
|------|-------------|
| `comfyui_search_custom_nodes` | Search the ComfyUI Manager registry by name/description/author. |
| `comfyui_install_custom_node` | Queue install for a custom node pack by `node_id`; optional restart and post-install security audit. |
| `comfyui_uninstall_custom_node` | Queue uninstall by `node_id`; optional restart. |
| `comfyui_update_custom_node` | Queue update by `node_id`; optional restart and post-update security audit. |
| `comfyui_get_custom_node_status` | Custom node queue status (pending/running/completed). |

## History

| Tool | Description |
|------|-------------|
| `comfyui_get_history` | Browse execution history (read-only). Server-side paging via `limit` (1–100, default 25) and `offset`. Returns `{items, count, offset, limit, has_more, total}`; `total` is only set on the last page (upstream exposes no count). |

## Policy & audit

| Tool | Description |
|------|-------------|
| `comfyui_list_policy_decisions` | List recorded `policy_decision` records (read-only). Filters: `profile` (profile name), `tool` (e.g. `comfyui_run_workflow`), `decision` (`allow`/`deny`/`require_approval`). Pagination uses `limit` (1–500, default 50) and `offset`; the result is `{decisions, count, limit, offset, has_more}` in audit order (oldest first). Each decision carries `timestamp`, `tool`, `profile`, `action`, `decision`, and the deciding `rule`. |

## Model search & download

> Requires [ComfyUI-Model-Manager](https://github.com/hayden-cn/ComfyUI-Model-Manager)
> for download tools (lazy-detected — helpful error if missing).
> `comfyui_search_models` works without it.

| Tool | Description |
|------|-------------|
| `comfyui_search_models` | Search HuggingFace or CivitAI for models. Returns name, download URL, size, stats. |
| `comfyui_download_model` | Download a model via ComfyUI-Model-Manager. URL domain and extension validated. |
| `comfyui_get_download_tasks` | Check status of active model downloads (progress, speed, status). |
| `comfyui_cancel_download` | Cancel or clean up a model download task. Doubles as cleanup: completed tasks stay as `status: "pause", progress: 100` upstream. |
| `comfyui_get_model_presets` | Recommended sampler/scheduler/steps/CFG defaults for a model family. |
| `comfyui_get_prompting_guide` | Model-family prompt engineering tips and negative-prompt guidance. |

## File operations

| Tool | Description |
|------|-------------|
| `comfyui_upload_image` | Upload a base64 image. Raster/JSON extension allowlist (`security.allowed_extensions`); path-sanitized; size enforced against server `max_upload_size`. Params: filename, image_data, subfolder, `destination="input"\|"output"\|"temp"` (default input), `overwrite` (default False — ComfyUI auto-renames duplicates). |
| `comfyui_upload_media` | Upload base64 video/audio for video-to-video, audio, VHS, and AnimateDiff workflows. Uses `security.allowed_media_extensions`, sends the real media content type, and applies the same traversal/size checks as image uploads. Params: filename, media_data, subfolder, `destination`, `overwrite`. Files are stored, not transcoded. |
| `comfyui_get_image` | Download a generated image. `response_format="data_uri"` (default) returns a **plain `data:image/...;base64,...` string** of the full image — **raster `image/*` allow-listed** (SVG/unknown/missing content types rejected); `response_format="url"` returns a direct `/view` URL. Optional `preview_format="webp"\|"jpeg"` + `preview_quality=1-100` for server-rendered thumbnails. Optional `base_url_override`. Path-sanitized. Use `comfyui_get_output` for video/audio. |
| `comfyui_get_output` | Retrieve a video, audio, image, or GIF output. `response_format="url"` (default) returns a `/view` link; `"path"` returns the ComfyUI-relative path; `"inline"` returns a data URI for small, allow-listed media (≤8 MiB) and falls back to a URL otherwise. Path-sanitized. |
| `comfyui_list_outputs` | List generated output filenames from history. |
| `comfyui_upload_mask` | Upload a mask image. Path-sanitized. Params: filename, mask_data, original_image, subfolder, original_subfolder, `destination`, `overwrite`. |
| `comfyui_get_workflow_from_image` | Extract embedded workflow and prompt metadata from a ComfyUI-generated PNG. |
