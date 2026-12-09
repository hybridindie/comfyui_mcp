---
type: concept
title: "How it compares"
description: "comfyui-mcp-secure vs raw ComfyUI HTTP, vs a thin community wrapper, and vs the ComfyUI UI — and when you do not need this server."
created: 2026-10-06
updated: 2026-12-09
---

# How it compares

For the first-party local server from Comfy, see
[Why this server](./why-this-server.md) — that page covers the official
`comfy-mcp`, the trust-model difference, licensing, and when to run both.
This page covers the other options.

## vs giving the agent raw ComfyUI HTTP

| | Raw ComfyUI API | comfyui-mcp-secure |
|---|---|---|
| Dangerous endpoints (`/userdata`, `/free`, `/users`) | Exposed | Never proxied (test-enforced) |
| Workflow safety | Trusts the client | Inspected server-side; policy profiles evaluate allow / deny / require-approval before submission |
| Paths | Raw trust | Sanitized (traversal/null-byte/encoded/extension) |
| Request volume | Unlimited | Token-bucket per category |
| API knowledge the agent needs | Full — every endpoint, every quirk | 63 documented tools with typed results |
| Model-Manager envelope quirks | Yours to handle | Normalized in the client |
| Progress | Raw WebSocket protocol | Typed progress events + notifications |
| Audit integrity | Whatever you build | Hash-chained JSONL + verifier |

## vs a thin community ComfyUI MCP wrapper

Most wrappers map endpoints 1:1 and leave workflow safety, policy, and audit
to the caller. The difference here is **what the server decides before it
calls ComfyUI**: API surface *selection* is a security decision with tests
enforcing it, the inspector is workflow-aware (it parses graphs and warns on
`ExecutePython`-class nodes and suspicious inputs), and a policy profile can
deny or pause a submission rather than forwarding it.

A wrapper is a reasonable choice when you control every client, the ComfyUI
instance is single-user, and you want the thinnest possible layer. It is the
wrong choice when a prompt-injected agent is one of the callers.

## vs the ComfyUI UI itself

Orthogonal. The UI is for humans hand-authoring — keep using it. The MCP
server is for agents acting on your behalf: batch generation, workflow
iteration driven by conversation, auditing what the agent did. Both talk to
the same ComfyUI instance; both can be open at once.

## When you *don't* need this

- You never point an LLM at ComfyUI — use the UI.
- You only drive a trusted local workstation and do not need policy, audit,
  or remote transport — the official
  [`comfy-mcp`](https://github.com/Comfy-Org/comfy-mcp) is the better default.
- You already have a full application layer in front of ComfyUI with its own
  auth and audit — this server's security work would duplicate it.
- You want a multi-user SaaS gateway — this is single-tenant; one process per
  tenant. Named targets and `comfyui_select_target` switch instances, but
  session selection is not multi-tenant isolation.

## The security posture in one paragraph

Server-side, test-pinned enforcement: rate limiting + entry audit on every
call by middleware, path sanitization on every file op, workflow inspection
with a curated dangerous-node list of ~150 real nodes plus pattern matching,
four endpoints never proxied, elicitation-based human confirmation, operator
profiles that evaluate every submission, a bounded approval gate, and a
hash-chained log verifiable with `scripts/verify_audit.py`. The
[security model](./security-model.md) details each control; the
[threat model](./security-threat-model.md) states the assumptions openly.
