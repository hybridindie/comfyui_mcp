---
type: concept
title: "Why this server"
description: "How comfyui-mcp-secure differs from Comfy's official local comfy-mcp — who each is for, what it enforces, and when to run both."
created: 2026-12-09
updated: 2026-12-09
---

# Why this server

ComfyUI has an official local MCP server,
[`comfy-mcp`](https://github.com/Comfy-Org/comfy-mcp). It is a careful
convenience layer for a ComfyUI on your own machine: it wraps `comfy-cli`,
asks the user to confirm risky actions at the call site, and gives an agent
the widest first-party surface. (The hosted **Comfy Cloud MCP** is a different product — remote
OAuth, Comfy Cloud GPUs, and billing — and is not the comparison here.)

This server solves a different problem: **it is the policy and audit layer for
a ComfyUI you share, expose, or embed.** The question it answers is not "can
the agent call ComfyUI?" but "was this workflow allowed to run, and can you
prove what ran afterwards?"

Both are legitimate. Pick by trust model, not feature count.

## The difference in one sentence

The official server **asks the user to confirm risky actions at the call
site**; this server **evaluates an operator-defined policy before
`POST /prompt`**, can require a human approval, and writes a hash-chained
record of every decision.

## Side by side

| | Official [`comfy-mcp`](https://github.com/Comfy-Org/comfy-mcp) | comfyui-mcp-secure |
|---|---|---|
| **Trust model** | Trusts the local install; consent prompts at the call site for risky actions | Operator-defined policy evaluated server-side before submission |
| **Policy** | No durable operator policy | Named `security.profiles`: allow / deny / require-approval for node classes, paid cloud nodes, and model folders |
| **Approval** | Consent prompt at call time | Enforce profiles can require a bounded human approval; denial or expiry fails closed |
| **Workflow inspection** | Structural validation only; arbitrary execution is a documented accepted capability | ~150 dangerous node classes plus input patterns, subgraph recursion, server-side replacement checks, and policy |
| **Audit** | Opt-in debug/failure log | JSONL audit log, hash-chained (`seq` / `prev_hash` / `hash`), with `scripts/verify_audit.py` |
| **Paths** | Argument-hygiene guards; not a filesystem sandbox | Every filename, subfolder, and URL segment sanitized (traversal, null bytes, encoded tricks, extension allowlist) |
| **Rate limiting** | No per-tool throttling | Token bucket per category: workflow, generation, file ops, reads |
| **Transport** | `stdio` only, launched by the client | `stdio` or Streamable HTTP, with static bearer auth for remote binds |
| **Connectivity** | One ComfyUI per process, addressed by `COMFYUI_URL` (local or remote) | Named `targets`, each with its own URL, TLS/timeouts, policy profile, and optional bearer/basic auth; `comfyui_select_target` switches per MCP session |
| **Surface** | 42 tools; lifecycle, template gallery, slots, partner models, credit spend; no resources or prompts | 63 tools, 7 resources, 4 prompts; no lifecycle management or partner/cloud generation |
| **Runtime** | `comfy-cli` plus a ComfyUI workspace | A reachable ComfyUI; no `comfy-cli` |
| **License** | AGPL-3.0-or-later or commercial | MIT |

Both support API-format workflows and UI exports, both validate graphs, and
both are single-tenant per process. Neither is a sandbox: the operator still
runs ComfyUI in a container or behind a proxy for defense in depth.

## Choose the official server when …

- **You are on one workstation with a trusted local install.** It is the
  first-party default and absorbs ComfyUI and `comfy-cli` churn for you.
- **You want the widest surface with the least setup.** Launch/stop/update,
  version switching, the template gallery, slot editing, graph routing,
  partner models, and credit-spend consent have no equivalent here.
- **Consent prompts are enough.** If nobody but you can reach the server, a
  per-call prompt is a reasonable control.

## Choose this server when …

- **ComfyUI is not local to the client.** You need Streamable HTTP, auth on a
  non-loopback bind, and a server a remote agent can reach.
- **An operator must define what may run.** You need durable allow/deny/
  require-approval rules, not a prompt the agent can talk around.
- **"What did the agent run at 14:02?" must have an answer.** The audit log is
  structured, redacted, hash-chained, and verifiable.
- **You front several ComfyUI instances.** Named targets carry their own URL,
  credentials, and policy profile; the session picks one.
- **You embed the server in a proprietary product.** MIT versus
  AGPL-or-commercial is a licensing decision, not a preference.
- **You want resources and prompts**, not only tools.

## Running both

They register under different names and do not conflict. A common split:

- official `comfy-mcp` for lifecycle, gallery templates, and partner models;
- this server for anything that needs policy, approval, audit, or remote
  access.

Point both at the same ComfyUI; the UI can stay open too.

## What this server is not

Not a ComfyUI replacement, not a sandbox, and not multi-tenant. The
[What & why](./what-why.md) page covers the design rationale and the limits;
the [threat model](./security-threat-model.md) states the assumptions openly.

---

**Next:** [For creators](./for-creators.md) if you just want images, or
[For developers](./for-developers.md) if you run the server.
