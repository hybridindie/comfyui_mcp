---
type: reference
title: "The audit log"
description: "Schema, redaction rules, and the queries worth keeping."
created: 2026-10-06
updated: 2026-11-27
---

# The audit log

All tool invocations are logged as JSON lines to `~/.comfyui-mcp/audit.log`
(configurable via `logging.audit_file` / `COMFYUI_AUDIT_FILE`).

## Rotation

The file rotates at `logging.max_bytes` (default 10 MiB) and keeps
`logging.backup_count` files (default 5) as `audit.log.1` … `audit.log.N`.
Records are appended atomically under a lock; rotation refuses to run through
a symlinked backup path. Set `max_bytes: 0` to disable rotation, or
`backup_count: 0` to truncate instead of keeping history.

## Schema

Every line is one JSON object. Two kinds of records:

**Entry records** — one per tool call, written by `SecurityMiddleware`:

```json
{
  "timestamp": "2026-10-06T14:30:00+00:00",
  "tool": "comfyui_generate_image",
  "action": "called",
  "params": { "prompt": "a yellow apple", "model": "sd_xl_base_1.0.safetensors" }
}
```

**Lifecycle records** — written by tools as work progresses:

```json
{ "tool": "comfyui_run_workflow", "action": "submitted",  "prompt_id": "b0f6...e21", "nodes_used": ["KSolver"] }
{ "tool": "comfyui_run_workflow", "action": "completed",  "prompt_id": "b0f6...e21" }
{ "tool": "comfyui_run_workflow", "action": "inspected",  "nodes_used": ["KSampler"], "warnings": [] }
{ "tool": "comfyui_upload_image", "action": "upload_rejected", "reason": "..." }
{ "tool": "comfyui_update_settings", "action": "settings_updated" }
```

**Policy decisions** — one per evaluated workflow submission:

```json
{
  "tool": "comfyui_run_workflow",
  "action": "policy_decision",
  "nodes_used": ["KSampler", "FluxProUltraImageNode"],
  "extra": {
    "decision": "require_approval",
    "profile": "locked-down",
    "rule": "require_approval_node:FluxProUltraImageNode",
    "warnings": ["node type 'FluxProUltraImageNode' requires approval by profile 'locked-down'"]
  }
}
```

**Approval lifecycle** — written by the submission path when a decision is
`require_approval`:

```json
{ "action": "approval_requested",  "extra": { "approval_id": "…", "profile": "locked-down", "tool": "comfyui_run_workflow", "expires_at": "…", "rule": "…" } }
{ "action": "approval_granted",    "extra": { "approval_id": "…", "profile": "locked-down", "tool": "comfyui_run_workflow", "rule": "…" } }
{ "action": "approval_denied",     "extra": { "approval_id": "…", "reason": "decline" } }
{ "action": "approval_expired",    "extra": { "approval_id": "…", "reason": "timeout" } }
{ "action": "approval_unavailable","extra": { "approval_id": "…" } }
```

`approval_requested` is written before the human is asked.
`approval_granted` is written only after an explicit in-time approval; the
submission proceeds after it. `approval_denied`, `approval_expired`, and
`approval_unavailable` all mean nothing was submitted.

The server's startup capability snapshot is recorded once per server run
(`action: "server_features"`) so runs against capability-differing ComfyUI
servers are distinguishable after the fact.

## Hash chain

New records carry three extra fields:

| Field | Meaning |
|-------|---------|
| `seq` | 1-based position in the chain |
| `prev_hash` | The previous record's `hash`; empty on the first chained record |
| `hash` | SHA-256 of the record's canonical JSON with `hash` excluded |

Because each record commits to its predecessor, editing a record, deleting one,
or reordering lines breaks the link. Records written before chaining was
introduced have none of these fields and are accepted as a legacy prefix; the
first chained record after them restarts at `seq: 1` with an empty `prev_hash`.
Redaction happens before hashing, so a redacted record still verifies.

The chain detects tampering in the file, not truncation of the tail: an
attacker who deletes the last N records leaves a shorter but internally valid
chain. Anchor the head hash somewhere else if you need that guarantee.

## Verifying the log

```bash
uv run python scripts/verify_audit.py                      # default ~/.comfyui-mcp/audit.log
uv run python scripts/verify_audit.py /path/to/audit.log
COMFYUI_AUDIT_FILE=/path/to/audit.log uv run python scripts/verify_audit.py
```

The verifier reads the JSONL file, recomputes each record's hash, and checks
that every `prev_hash` links to the record before it. It never rewrites the
log.

| Exit code | Meaning |
|-----------|---------|
| `0` | Chain valid (or only a legacy prefix, which has nothing to verify) |
| `1` | Invalid — the first broken line and reason are printed (malformed JSON, hash mismatch, deleted predecessor, sequence gap, reordered legacy record) |
| `2` | The log could not be read (missing file or I/O error) |

## Redaction

Sensitive fields — `token`, `password`, `secret`, `api_key`,
`authorization` — are redacted before the record is written, at both the
middleware (argument redaction) and logger (payload redaction) layers.

## Turning the log into a policy

`scripts/policy_init.py` reads this file and produces a reviewable
`security.allowed_nodes` fragment: it counts `nodes_used` per inspected
workflow, excludes dangerous and policy-denied nodes, and flags allowlist
entries that were never observed. `--apply` writes the result (keeping a
`.bak`); nothing changes until `security.mode` is `enforce`.

```bash
uv run python scripts/policy_init.py
uv run python scripts/policy_init.py --apply
```

## Useful queries

```bash
# Watch it in real time
tail -f ~/.comfyui-mcp/audit.log | python -m json.tool

# Find all workflows that used dangerous nodes
grep '"warnings":\[' ~/.comfyui-mcp/audit.log | grep -v '"warnings":\[\]'

# Everything a session submitted
grep '"action":"submitted"' ~/.comfyui-mcp/audit.log

# Policy decisions: denials and approval requirements
grep '"action":"policy_decision"' ~/.comfyui-mcp/audit.log | grep -E '"decision":"(deny|require_approval)"'

# Approval outcomes
grep -E '"action":"approval_(requested|granted|denied|expired|unavailable)"' ~/.comfyui-mcp/audit.log

# Verify the chain after copying the log somewhere safe
uv run python scripts/verify_audit.py ~/.comfyui-mcp/audit.log

# Upload rejections (sanitizer or size enforcement)
grep '"action":"upload_rejected"' ~/.comfyui-mcp/audit.log

# Confirm a tool was never called
grep '"tool":"comfyui_update_settings"' ~/.comfyui-mcp/audit.log
```

The log is the "what did the agent actually do?" ground truth — grep it
before trusting a recap. Also see [enforce mode](./security-enforce-mode.md)
for the elicitation-recorded decisions and the
[threat model](./security-threat-model.md) for what the log does not prove.
