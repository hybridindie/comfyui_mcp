---
type: concept
title: "The security model"
description: "The server-side controls, how they compose, and where enforcement lives."
created: 2026-10-06
updated: 2026-12-04
---

# The security model

Every control lives in the server process, where no MCP client can disable
it. The controls compose into one pipeline.

## The controls

| Control | Module | What it does |
|---|---|---|
| Workflow Inspector | `security/inspector.py` | Parses workflow JSON before submission: dangerous nodes, suspicious inputs, server-side replacements, subgraph recursion, and the optional declarative policy (`security.policy`) |
| Policy Profiles | `policy.py` | Evaluates every submission against the target's profile: allow / deny / require-approval, paid-node and allowlist rules |
| Approval Gate | `approvals.py`, `tools/generation.py` | A require-approval decision pauses before `POST /prompt` and waits for human elicitation; denial or expiry fails closed |
| Target Credentials | `targets.py`, `client.py` | Per-target bearer/basic auth with secret-free public views and redacted errors |
| Hash-chained Audit | `audit.py`, `scripts/verify_audit.py` | Each record links to its predecessor; edits or deletions are detectable |
| Path Sanitizer | `security/sanitizer.py` | Validates every filename/subfolder/URL segment: traversal, null bytes, control chars, extension allowlist |
| Rate Limiter | `security/rate_limit.py` | Token-bucket per category: workflow 10/min, generation 10/min, file_ops 30/min, read_only 60/min |
| Audit Logger | `audit.py` | One structured JSON line per call, sensitive fields redacted |
| Blocked endpoints | `client.py` (by omission) | `/userdata`, `/free`, `/users`, `/history` POST are never proxied — enforced by tests |
| Elicitation gate | generation tools | Enforce mode: the tool pauses and asks the user before submitting a flagged workflow |

Transport auth is separate from those controls: when
`transport.remote.auth.enabled` is on, the Streamable HTTP listener requires a
static bearer token, refuses a non-loopback bind without one, records the
identity label in the audit trail, and gives each identity its own rate-limit
buckets (`security/auth.py`).

Cross-cutting plumbing: `SecurityMiddleware` (FastMCP 4 `on_call_tool` hook)
applies rate limiting and the entry audit record to **every** tool call,
with sensitive arguments redacted before the record is written.

## How they compose on one call

A `comfyui_upload_image` call passes through, in order:

```text
SecurityMiddleware   → rate-limit check (file_ops bucket) + entry audit record
  Path Sanitizer     → filename/subfolder validated, extension allowlisted
  server features    → max_upload_size fetched (5-min TTL cache), enforced locally
  ComfyUIClient      → the only code that touches httpx
Audit Logger         → result/audit entries (e.g. upload_rejected)
```

A `comfyui_run_workflow` call adds the inspector, the policy profile decision,
and (for require-approval profiles) the human approval gate before
submission, then writes the decision into the hash-chained audit trail.

## Enforcement is test-pinned

The invariants are enforced by `tests/test_blocked_endpoints.py` and
`tests/test_security_invariants.py`:

- every tool is rate-limited (in-tool or middleware) — asserted, not assumed
- every tool is audit-logged (in-tool or middleware)
- every file tool sanitizes
- every workflow submit inspects
- blocked endpoints never appear in `client.py`

A new tool that skips a control fails CI. The guarantee has the same status
as a type check.

## What the model does not cover

The inspector is **static** analysis against a known-node list plus name
patterns. It cannot catch:

- unknown obfuscated custom nodes
- a compromised ComfyUI installation itself
- social engineering of the user through the conversation (that's what
  enforce mode's hard allowlist is for)

Run ComfyUI in a container if the host matters. Full detail in the
[threat model](./security-threat-model.md).
