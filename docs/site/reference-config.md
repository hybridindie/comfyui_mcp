---
type: reference
title: "Configuration"
description: "Every config.yaml field with its default — comfyui, targets, security, rate_limits, model_search, logging, transport, tasks."
created: 2026-10-06
updated: 2026-11-27
---

# Configuration

Config file: `~/.comfyui-mcp/config.yaml` (path override: none — this is
fixed). Every field below is read somewhere; unused fields are removed by
policy (dead config is a bug here).

```yaml
comfyui:
  url: "http://127.0.0.1:8188"   # ComfyUI server URL
  external_url: null               # Optional public URL for get_image URL responses
                                   # If unset, URL responses use comfyui.url
  tls_verify: true                 # TLS certificate verification
  timeout_connect: 30              # Connection timeout (seconds)
  timeout_read: 300                # Read timeout (seconds)

targets_default: "default"         # Target a session starts on; must be a key in targets

targets:                           # Optional named ComfyUI instances (omit for legacy single-URL)
  default:                         # Synthesised from `comfyui` above when targets is omitted.
    url: "http://127.0.0.1:8188"
    tls_verify: true
    timeout_connect: 30
    timeout_read: 300
    policy_profile: "default"      # Key in security.profiles
    auth:
      type: "none"                 # "none" | "bearer" | "basic"
      # token: ""                  # bearer
      # username: ""               # basic
      # password: ""               # basic

security:
  mode: "audit"                    # "audit" (log only) or "enforce" (block unapproved)
  policy:                          # Optional declarative policy
    deny_nodes: []                 # Hard block in enforce, warning in audit
    warn_nodes: []                 # Extra class types to warn on
    on_warning: "elicit"           # elicit | block | allow
    max_nodes: 0                   # 0 disables the cap
    allowed_model_folders: []      # [] allows every model folder
  allowed_nodes: []                # Enforce mode: only these nodes can run
  dangerous_nodes: []              # Appended to the built-in default list (~150 nodes).
                                   # Always flagged in audit log / enforcement.
                                   # Full built-in list: config.py _DEFAULT_DANGEROUS_NODES
  default_profile: "default"       # Profile bound to the implicit default target
  profiles:                        # Named policy profiles (see below)
    default:
      mode: "audit"
      allowed_nodes: []
      denied_nodes: []
      require_approval_nodes: []
      allow_paid_nodes: true
      max_upload_size_mb: 50
  max_upload_size_mb: 50
  allowed_extensions:
    - ".png"
    - ".jpg"
    - ".jpeg"
    - ".webp"
    - ".gif"
    - ".json"
  allowed_media_extensions:        # comfyui_upload_media only; empty disables it
    - ".mp4"
    - ".webm"
    - ".mov"
    - ".mkv"
    - ".avi"
    - ".m4v"
    - ".mpg"
    - ".mpeg"
    - ".mp3"
    - ".wav"
    - ".flac"
    - ".ogg"
    - ".m4a"
    - ".aac"
    - ".opus"

rate_limits:                       # Requests per minute per category
  workflow: 10
  generation: 10
  file_ops: 30
  read_only: 60

model_search:
  huggingface_token: ""            # Optional; needed for gated/private HF models
  civitai_api_key: ""              # Optional; needed for auth-only CivitAI access
  max_search_results: 10

logging:
  audit_file: "~/.comfyui-mcp/audit.log"
  max_bytes: 10485760            # rotate at 10 MiB; 0 disables
  backup_count: 5                # audit.log.1 … audit.log.5

transport:
  remote:
    enabled: false                 # true → Streamable HTTP instead of stdio
    host: "127.0.0.1"
    port: 8080
    allow_unauthenticated: false   # refused for non-loopback binds
    auth:
      enabled: false
      tokens:                      # identity label → token env var name
        operator: COMFYUI_MCP_HTTP_TOKEN

tools:                             # Tool-surface profile
  profile: "full"                  # "full" or "core"

tasks:                             # Optional background tasks (FastMCP 4 TasksExtension)
  enabled: false
  backend_url: "memory://"         # or "redis://localhost:6379/0"
```

## Field notes

- `targets` — the named ComfyUI instances this server can reach. Each entry is
  a `TargetConfig` (see [Named targets and authentication](#named-targets-and-authentication)).
  When the map is omitted, the legacy `comfyui` block is synthesised as one
  target named `default`. When the map is present, each entry defines its own
  connection and the legacy `comfyui` URL/TLS/timeout values are not used to
  build targets (environment overrides still apply to the default target).
- `targets_default` — the target a session uses until it calls
  `comfyui_select_target`. It must name a key in `targets`; the server refuses
  to start otherwise. With the legacy shorthand it is fixed to `default`.
- `security.mode` — see [audit mode](./security-audit-mode.md) and
  [enforce mode](./security-enforce-mode.md). The default is audit.
- `security.allowed_extensions` — the upload allowlist for
  `comfyui_upload_image`, `comfyui_upload_mask`, and mask JSON. Raster images
  and `.json` only by default.
- `security.allowed_media_extensions` — the separate allowlist for
  `comfyui_upload_media` (video/audio). An empty list disables media uploads
  rather than falling back to the image list.
- `security.allowed_nodes` — only consulted in enforce mode, and only when
  non-empty. Nodes outside it are hard-blocked before elicitation; an empty
  list skips the allowlist check.
- `security.policy` — declarative rules for enforce mode. `deny_nodes`,
  `max_nodes`, and `allowed_model_folders` hard-block in enforce mode and warn
  in audit mode; `on_warning` decides what a remaining warning means
  (`elicit`/`block`/`allow`). Unknown keys are rejected at startup. See
  [enforce mode](./security-enforce-mode.md#declarative-policy).
- `security.profiles` — named policies, each with `mode`, `allowed_nodes`,
  `denied_nodes`, `require_approval_nodes`, `allow_paid_nodes`, and
  `max_upload_size_mb`. A workflow submission is evaluated against the profile
  selected by `security.default_profile`; the decision (`allow`, `deny`, or
  `require_approval`) and the deciding rule are written to the audit log.
  Precedence is denied node → paid node → approval node → allowlist → allow.
  An empty `allowed_nodes` means "no allowlist restriction"; an empty
  `denied_nodes` / `require_approval_nodes` means the rule does not fire.
- `security.default_profile` — the fallback profile for any target that does not
  set its own `policy_profile` (including the implicit legacy target). It must
  name a key in `security.profiles`; the server refuses to start otherwise. The
  map key and a profile's `name` must match.
- `security.dangerous_nodes` — *additional* entries; the built-in default
  list always applies. Get candidates via `comfyui_audit_dangerous_nodes`.
- `security.max_upload_size_mb` — local cap; also cross-checked against the
  server's reported `max_upload_size` when `/features` exposes it (the
  stricter of the two applies, when both are known).
- `logging.max_bytes` / `logging.backup_count` — size-based audit rotation;
  `max_bytes: 0` disables it, `backup_count: 0` truncates instead of keeping
  history. Rotation refuses a symlinked backup path.
- `comfyui.external_url` — for deployments where the ComfyUI host is
  reachable from the client's browser/sandbox only via a different URL.
- `transport.remote.*` — Streamable HTTP mode. A non-loopback `host` is
  refused unless `auth.enabled` or `allow_unauthenticated` is set; prefer the
  former.
- `transport.remote.auth.tokens` — maps an identity label to the *environment
  variable name* holding that identity's bearer token. The token is read at
  startup and never written to config; the label lands in the audit log and
  scopes per-identity rate limits. Startup fails closed if no configured
  variable is set. OIDC/TLS stay at the reverse proxy.
- `tools.profile` — `full` (default) exposes every tool; `core` exposes the
  generation, jobs, files, and discovery loop (26 tools) and hides the rest.
  Hidden tools are neither listed nor callable by name. Prompts/resources are
  unaffected.
- `tasks.*` — off by default; see [background tasks](./architecture/tasks.md).

## Named targets and authentication

Each entry under `targets` is one ComfyUI instance:

| Field | Meaning |
|-------|---------|
| `name` | Optional; when set it must equal the map key. Tools and resources address the key. |
| `url` | `http://` or `https://` with a host. A URL carrying `user:password@` is rejected — put credentials in `auth`. |
| `auth.type` | `none` (default), `bearer`, or `basic`. |
| `auth.token` | Bearer token, sent as `Authorization: Bearer <token>`. Required for `bearer` at request time. |
| `auth.username` / `auth.password` | Basic-auth credentials, sent as `Authorization: Basic <base64>`. `username` is required; `password` may be empty. |
| `tls_verify` | Verify the target's TLS certificate (default `true`). Disabling it logs a warning. |
| `timeout_connect` / `timeout_read` | Per-target timeouts in seconds (defaults `30` / `300`). |
| `policy_profile` | Policy profile evaluated for submissions to this target. It must name a key in `security.profiles`; an unknown name falls back to `security.default_profile`. |

Authentication is **outbound** to ComfyUI. It is not authentication of MCP
clients: the server still expects an authenticated TLS reverse proxy in front
of the HTTP transport, and target selection is not a tenancy boundary.

Credentials are held only on the target object. `comfyui_list_targets` and the
`comfyui://targets` resource expose `auth_type` and `has_credentials` — never
the token, username, or password. Model errors hide input values, and the audit
log redacts credential headers.

### Legacy single-URL synthesis

A config with no `targets` block is materialised as one target named `default`
using the `comfyui` block's `url`, `tls_verify`, `timeout_connect`, and
`timeout_read`. An empty legacy URL falls back to `http://127.0.0.1:8188`, and
`targets_default` is fixed to `default`. Existing configs therefore need no
change:

```yaml
comfyui:
  url: "https://gpu-server:8188"
```

To add authentication or a second instance, migrate to an explicit map:

```yaml
targets_default: "default"
targets:
  default:
    url: "https://gpu-server:8188"
    policy_profile: "default"
    auth:
      type: "bearer"
      token: "REPLACE_ME"
```

Target credentials are config-file only in this release — there is no
per-target environment override for `auth.token`, `auth.username`, or
`auth.password`. Restrict the config file's permissions accordingly.

The legacy `comfyui.url` must not contain credentials either; a URL with
userinfo fails validation. Put them under `auth` instead.

### `COMFYUI_URL` precedence

`COMFYUI_URL` overrides the **default target's** URL even when `targets` is
explicit — the same rule that applied to `comfyui.url`. `COMFYUI_TLS_VERIFY`,
`COMFYUI_TIMEOUT_CONNECT`, and `COMFYUI_TIMEOUT_READ` follow the same pattern
for the default target. Non-default targets are never modified by the legacy
environment variables, so a multi-target deployment can tune the default
instance from the environment without disturbing the others.

## Policy profiles and legacy migration

`security.profiles` is a map of named policies. This minimal example keeps an
audit-only default and adds an enforced profile that blocks code-execution and
shell nodes, requires approval for paid cloud nodes, and otherwise allows any
node:

```yaml
security:
  default_profile: "default"
  profiles:
    default:
      mode: "audit"
      allow_paid_nodes: true
    locked-down:
      mode: "enforce"
      denied_nodes: ["ExecutePython", "Terminal", "KY_Eval_Python"]
      require_approval_nodes: ["FluxProUltraImageNode", "OpenAIDalle3"]
      allow_paid_nodes: false
```

- **Audit mode still records the would-be decision.** A `deny` or
  `require_approval` rule is downgraded to `allow` with a warning in the audit
  record, so an audit profile never blocks and never creates a pending
  approval.
- **Enforce mode blocks or asks.** A `deny` raises before `POST /prompt`. A
  `require_approval` creates a pending approval and asks the human; see
  [enforce mode](./security-enforce-mode.md) for the elicitation details.
- **`allow_paid_nodes`** controls the first-party ComfyUI cloud API nodes
  (OpenAI, Gemini, Kling, Veo, and the rest). It defaults to `false` for an
  explicit profile; the synthesised legacy profile sets it to `true` so
  existing installations do not start denying paid nodes.

### Legacy migration

A configuration with no `security.profiles` block keeps working unchanged. The
server synthesises one profile named `default` from the legacy fields:

- `mode` comes from `security.mode`
- `allowed_nodes` comes from `security.allowed_nodes`
- `max_upload_size_mb` comes from the global value
- `allow_paid_nodes` is set to `true` (legacy configs never denied paid nodes
  on that basis)

To migrate, copy the legacy `mode` / `allowed_nodes` values into
`profiles.default` and keep `default_profile: "default"`, then add named
profiles for other targets. Once `profiles` is present, the global `mode` and
`allowed_nodes` no longer decide policy; `dangerous_nodes`,
`max_upload_size_mb`, and the extension lists stay global.

A profile also carries `max_upload_size_mb`; upload enforcement in this release
reads the global `security.max_upload_size_mb`, not the per-profile value.

## Approval flow and timeout

When the active profile returns `require_approval`, the server:

1. records an `approval_requested` audit entry with a generated approval id,
   the profile, tool, and expiry;
2. asks the human through MCP elicitation;
3. proceeds only on an explicit in-time `true`. It records
   `approval_granted` and then submits. A decline records `approval_denied`; a
   client that cannot elicit records `approval_unavailable`; an expiry records
   `approval_expired`. All non-granted paths fail closed — nothing reaches
   `POST /prompt`.

The approval timeout is `DEFAULT_APPROVAL_TIMEOUT_SECONDS` (300 seconds) and
can be passed as `approval_timeout` when the generation tools are registered;
it is not a YAML field in this release. Pending approvals are process-local and
do not survive a restart — the decision and its outcome remain in the audit
log. Review decisions with `comfyui_list_policy_decisions`.

Environment variables override any of these — see
[env vars](reference-env-vars.md).
