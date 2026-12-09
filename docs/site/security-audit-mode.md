---
type: concept
title: "Audit mode"
description: "The default mode — every workflow inspected and logged, nothing blocked."
created: 2026-10-06
updated: 2026-10-06
---

# Audit mode

The default. Every workflow is inspected and logged, but nothing is blocked.
Use it during development to understand what nodes your workflows actually
use.

```yaml
security:
  mode: "audit"
```

## What the tool response looks like

When a dangerous node is detected, warnings ride along in the response:

```text
Workflow submitted. prompt_id: abc123

⚠️ Warnings detected:
  - Dangerous node type: ExecutePython
  - Suspicious input in node 5 (ExecutePython), field 'code'
```

The structured form is a `warnings` array on the result dict — the same
warnings the MCP instructions tell the LLM to relay to the user before
proceeding. That relay is best-effort by design; enforcing it is what
[enforce mode](./security-enforce-mode.md) is for.

## What the audit log looks like

```json
{
  "timestamp": "2026-02-25T14:30:00+00:00",
  "tool": "run_workflow",
  "action": "inspected",
  "nodes_used": ["KSampler", "CLIPTextEncode", "VAEDecode", "SaveImage"],
  "warnings": []
}
```

Every submission also gets a `policy_decision` record. In audit mode a policy
rule that would deny or require approval is downgraded to `allow` with a
warning, so the log still tells you what enforce mode would have done without
blocking anything:

```json
{
  "tool": "comfyui_run_workflow",
  "action": "policy_decision",
  "nodes_used": ["KSampler", "ExecutePython"],
  "extra": {
    "decision": "allow",
    "profile": "default",
    "rule": "denied_node:ExecutePython",
    "warnings": ["node type 'ExecutePython' is denied by profile 'default'",
                 "audit mode: denied_node:ExecutePython would deny for comfyui_run_workflow; not blocking"]
  }
}
```

Because audit mode never returns `require_approval`, it never creates a pending
approval: the `approval_*` lifecycle records belong to enforce-mode profiles.
Review the recorded decisions with `comfyui_list_policy_decisions` (filter by
profile, tool, or decision) instead of parsing raw JSONL.

Every tool call also gets a `called` entry record from the
`SecurityMiddleware`; tools add lifecycle records (`submitted`,
`completed`, `inspected`, ...). See [the audit log](./security-audit-log.md)
for the record shapes, the hash chain, and the `scripts/verify_audit.py`
verifier.

## Building your dangerous-node list

`comfyui_audit_dangerous_nodes` scans all installed nodes and classifies
them:

```text
comfyui_audit_dangerous_nodes() → {
  "total_nodes": 456,
  "dangerous": {
    "count": 12,
    "nodes": [
      { "class": "ExecutePython", "reason": "Name matches pattern: \\bexec\\b" },
      { "class": "RunPython",     "reason": "Name matches pattern: \\brunpython\\b" },
      { "class": "ShellCommand",  "reason": "Name matches pattern: \\bshell\\b" }
    ]
  },
  "suspicious": { ... }
}
```

Feed these into your config — they're appended to the built-in default list
(~150 confirmed nodes grouped by code-execution / network / filesystem
threat categories):

```yaml
security:
  mode: "audit"
  dangerous_nodes:
    - "ExecutePython"      # from audit_dangerous_nodes
    - "RunPython"
    - "ShellCommand"
```

This is the intended migration path: audit first, watch the warnings,
then move to [enforce mode](./security-enforce-mode.md) with a real allowlist.
